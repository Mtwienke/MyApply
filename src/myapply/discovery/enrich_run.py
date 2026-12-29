"""Bounded enrichment work queue, separate from verification and application handoff."""

import json
import time
from collections import Counter
from itertools import islice
from urllib.parse import urlsplit

import httpx

from .. import access
from ..data import JobIssue
from . import enrichment, registry
from .acquisition import API, CAREERS, Network, career_links, extract
from .description import VERSION, quality
from .employers import recognize
from .providers import Failure, Vacancy
from .store import digest


def cached(ledger, key, settings, operation):
    db = ledger.db
    now = time.time()
    row = db.execute("SELECT * FROM enrichment_cache WHERE key=?", (key,)).fetchone()
    if row and row["until"] > now:
        with db:
            db.execute("UPDATE enrichment_cache SET hits=hits+1 WHERE key=?", (key,))
        return "cached"
    try:
        operation()
        reason = "success"
    except (Failure, JobIssue, httpx.HTTPError, ValueError, UnicodeError, RecursionError, KeyError) as exc:
        reason = (
            str(exc)
            if isinstance(exc, Failure)
            else exc.code
            if isinstance(exc, JobIssue)
            else type(exc).__name__
        )
    failures = 0 if reason == "success" else 1 + (row["failures"] if row else 0)
    ttl = (
        settings.freshness_days * 86400
        if not failures
        else min(7 * 86400, settings.negative_hours * 3600 * 2 ** min(5, failures - 1))
    )
    with db:
        db.execute(
            """INSERT INTO enrichment_cache VALUES(?,?,?,?,0) ON CONFLICT(key) DO UPDATE SET
            until=excluded.until,failures=excluded.failures,reason=excluded.reason""",
            (key, now + ttl, failures, reason),
        )
    return reason


def inspect_page(network, ledger, item, job, url, linked, settings):
    final = url

    def invalidate():
        with ledger.db:
            ledger.db.execute(
                """UPDATE employer_documents SET expires=min(expires,?) WHERE org=?
                AND (url IN (?,?) OR (linked_job=? AND method IN ('html','json-ld','browser')))""",
                (time.time(), item["org"], url, final, item["id"] if linked else None),
            )

    try:
        final, body, _ = network.get(url)
        title, description, fields, method = extract(final, body)
    except Failure as exc:
        if str(exc) == "posting_expired":
            invalidate()
        raise
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in {404, 410}:
            invalidate()
        raise
    # An empty JS application shell is distinct from a denial/challenge. Only an
    # explicitly allowed host may render, never to recover from an HTTP error.
    if (
        not quality(description)["duties"]
        and not fields
        and "script" in body.lower()
        and any(marker in body.lower() for marker in ('id="root"', 'id="__next"', "requires javascript"))
    ):
        try:
            rendered = network.render(final, body)
        except (Failure, JobIssue):
            raise
        except Exception:
            raise Failure("browser_failed") from None
        title, description, fields, _ = extract(final, rendered)
        method = "browser"
    if enrichment.title_key(title) != enrichment.title_key(job.title):
        invalidate()
        raise Failure("posting_title_mismatch")
    if (
        fields.get("company")
        and not ledger.db.execute(
            "SELECT 1 FROM org_names WHERE org=? AND normalized=?",
            (item["org"], registry.name_key(fields["company"])),
        ).fetchone()
    ):
        invalidate()
        raise Failure("posting_employer_mismatch")
    if not description:
        raise Failure("description_missing")
    data = {k: fields[k] for k in enrichment.STRUCTURED if k in fields}
    # Only independently obtained employer values go into an employer document.
    employer_job = Vacancy(
        external_id=item["id"], company=job.company, title=title, description=description, url=final, **data
    )
    with ledger.db:
        enrichment.document(
            ledger.db,
            item["org"],
            employer_job,
            method,
            time.time(),
            settings.freshness_days,
            linked_job=item["id"] if linked else "",
            fields=fields,
        )


def discover_sites(network, ledger, org, url, profile, jobs):
    db, settings = ledger.db, profile.enrichment
    pending = [(url, 0)]
    seen = set()
    while pending:
        page, depth = pending.pop(0)
        if page in seen:
            continue
        seen.add(page)
        final, body, _ = network.get(page)
        for dest, label in islice(career_links(final, body), 150):
            feed = recognize(dest)
            if feed or registry.platform(dest) or CAREERS.search(label):
                same = urlsplit(dest).hostname == urlsplit(url).hostname
                if feed or registry.platform(dest) or same:
                    with db:
                        registry.site(db, org, "careers", dest, "verified_corporate_link", True)
                        if feed and profile.expansion != "off":
                            ledger.watch(
                                feed,
                                active=profile.expansion == "monitor",
                                profile=profile.name,
                                suggestion=True,
                            )
                    if same and not feed and depth < settings.depth and len(pending) + len(seen) < 8:
                        pending.append((dest, depth + 1))
            if enrichment.title_key(label) in jobs and urlsplit(dest).hostname == urlsplit(final).hostname:
                # This is an independent posting candidate, not confirmation of identity.
                with db:
                    registry.site(
                        db, org, "candidate:" + enrichment.title_key(label), dest, "career_index", True
                    )


def fetch_feeds(ledger, profile, network, org, sites, attempted):
    results = Counter()
    db = ledger.db
    for s in sites:
        feed = s["feed"]
        if not feed or s["kind"] != "careers" or feed in attempted:
            continue
        active = db.execute("SELECT active,profile FROM employers WHERE feed=?", (feed,)).fetchone()
        if active and (not active[0] or active[1] not in {None, profile.name}):
            continue
        attempted.add(feed)

        def collect():
            postings = network.feed(feed)
            with db:
                for j in postings:
                    if j.url != j.apply_url and access.permitted(j.url):
                        enrichment.document(
                            db, org, j, "api", time.time(), profile.enrichment.freshness_days, feed=feed
                        )

        results[cached(ledger, "feed:" + feed, profile.enrichment, collect)] += 1
    return results


def remote(ledger, profile, items, *, network=None, search=None):
    settings, db = profile.enrichment, ledger.db
    if settings.mode not in {"shadow", "active"} or not settings.daily_requests:
        return {}
    network = network or Network(ledger, settings)
    outcomes = Counter()
    groups = {}
    attempted = set()
    for item in items:
        groups.setdefault(item["org"], []).append(item)
    try:
        for org, group in groups.items():
            state = db.execute("SELECT decision,retry FROM organizations WHERE id=?", (org,)).fetchone()
            if not state or state["decision"] == "rejected" or state["retry"] > time.time():
                continue
            results = Counter()
            jobs = {i["id"]: enrichment.original(ledger, i["id"])[0] for i in group}
            titles = {enrichment.title_key(j.title) for j in jobs.values()}
            sites = db.execute(
                "SELECT * FROM org_sites WHERE org=? AND trusted ORDER BY provenance='manual' DESC", (org,)
            ).fetchall()
            results.update(fetch_feeds(ledger, profile, network, org, sites, attempted))
            with db:
                for item in group:
                    enrichment.associate(ledger, item, settings)
            missing = [
                i for i in group if not enrichment.effective(ledger, i["id"], jobs[i["id"]], settings)[1]
            ]
            if not sites and search is not None and missing:
                name = db.execute("SELECT name FROM organizations WHERE id=?", (org,)).fetchone()[0]

                def suggest():
                    urls = search.suggest(name, lambda url: json.loads(network.get(url, API)[1]))
                    with db:
                        for u in urls[:3]:
                            registry.site(db, org, "corporate", u, "search_suggestion", False)

                results[cached(ledger, "search:" + org, settings, suggest)] += 1
            for s in sites if missing else ():
                if s["kind"] not in {"corporate", "careers"} or s["feed"] or registry.platform(s["url"]):
                    continue
                results[
                    cached(
                        ledger,
                        "index:" + digest(org, s["url"], sorted(titles)),
                        settings,
                        lambda: discover_sites(network, ledger, org, s["url"], profile, titles),
                    )
                ] += 1
            sites = db.execute("SELECT * FROM org_sites WHERE org=? AND trusted", (org,)).fetchall()
            results.update(fetch_feeds(ledger, profile, network, org, sites, attempted))
            for item in missing:
                job = jobs[item["id"]]
                # Consult the newly fetched batch before spending a page request.
                with db:
                    enrichment.associate(ledger, item, settings)
                if enrichment.effective(ledger, item["id"], job, settings)[1]:
                    continue
                for s in sites:
                    linked = s["kind"] == "posting:" + item["id"]
                    if not linked and s["kind"] != "candidate:" + enrichment.title_key(job.title):
                        continue
                    results[
                        cached(
                            ledger,
                            "page:" + digest(org, s["url"], item["id"] if linked else "", VERSION),
                            settings,
                            lambda: inspect_page(network, ledger, item, job, s["url"], linked, settings),
                        )
                    ] += 1
            outcomes.update(results)
            failures = sum(n for k, n in results.items() if k not in {"success", "cached"})
            now = time.time()
            retry = now + settings.negative_hours * 3600
            with db:
                db.execute(
                    """UPDATE organizations SET attempted=?,retry=?,failures=CASE WHEN ? THEN failures+1
                               ELSE 0 END WHERE id=?""",
                    (now, retry if failures else 0, failures, org),
                )
                for item in group:
                    db.execute(
                        "INSERT OR REPLACE INTO enrichment_work VALUES(?,?,?,?,?)",
                        (
                            item["id"],
                            item["stamp"],
                            now,
                            retry,
                            json.dumps(results or {"manual_review": 1}),
                        ),
                    )
    finally:
        network.close()
    return dict(outcomes)


def execute(ledger, profile, *, keys=None, limit=None, local_only=True, network=None, search=None):
    if profile.enrichment.mode == "off":
        return {"status": "disabled"}
    with ledger.db:
        enrichment.synchronize(ledger, profile.enrichment)
    items = enrichment.plan(ledger, profile, keys)
    targets = [i for i in items if not i["stale"] and i["quality"] != "substantive"]
    if limit is not None:
        # A second bounded run should cover new jobs before repeating yesterday's work.
        checked = {r["job"]: r for r in ledger.db.execute("SELECT * FROM enrichment_checks")}
        targets.sort(
            key=lambda i: (
                checked[i["id"]]["checked"]
                if i["id"] in checked and i["seen"] == checked[i["id"]]["seen"]
                else 0
            )
        )
    external = (
        not local_only
        and profile.enrichment.mode in {"shadow", "active"}
        and profile.enrichment.daily_requests
    )
    if external:
        sites = {}
        for r in ledger.db.execute("SELECT * FROM org_sites ORDER BY org,url,kind"):
            sites.setdefault(r["org"], []).append(tuple(r))
        site_versions = {org: digest(rows) for org, rows in sites.items()}
        previous = {r["job"]: r for r in ledger.db.execute("SELECT * FROM enrichment_work")}
        for item in targets:
            item["stamp"] = digest(
                item["seen"], site_versions.get(item["org"]), profile.enrichment.model_dump(), VERSION
            )
        targets = [
            i
            for i in targets
            if i["org"]
            and not (
                i["id"] in previous
                and previous[i["id"]]["stamp"] == i["stamp"]
                and previous[i["id"]]["retry"] > time.time()
            )
        ]
    targets = targets[:limit]
    with ledger.db:
        decisions = {i["id"]: enrichment.associate(ledger, i, profile.enrichment) for i in targets}
    outcomes = {}
    if external:
        needed = [
            i
            for i in targets
            if decisions[i["id"]] != "confirmed"
            or not enrichment.effective(ledger, i["id"], ledger.get(i["id"])[1], profile.enrichment)[1]
        ]
        with access.human_only(registry.forbidden(ledger.db)):
            outcomes = remote(ledger, profile, needed, network=network, search=search)
        with ledger.db:
            decisions = {i["id"]: enrichment.associate(ledger, i, profile.enrichment) for i in targets}
    with ledger.db:
        ledger.db.executemany(
            "INSERT OR REPLACE INTO enrichment_checks VALUES(?,?,?,?)",
            [(i["id"], i["seen"], time.time(), decisions[i["id"]]) for i in targets],
        )
    return dict(
        vacancies=len(items),
        quality=dict(Counter(i["quality"] for i in items)),
        inspected=len(targets),
        associations=dict(Counter(decisions.values())),
        acquisition=outcomes,
    )


def details(ledger, key, settings):
    base = ledger.get(key)[1]
    original, _, provider = enrichment.original(ledger, key)
    work = ledger.db.execute(
        "SELECT attempted,retry,reason FROM enrichment_work WHERE job=?", (key,)
    ).fetchone()
    local = ledger.db.execute(
        "SELECT checked,decision FROM enrichment_checks WHERE job=?", (key,)
    ).fetchone()
    links = ledger.db.execute(
        """SELECT l.doc,l.decision,l.reason,d.method,d.url,d.retrieved,d.expires,d.hash,d.version,
        d.quality,d.data FROM vacancy_links l JOIN employer_documents d ON d.id=l.doc WHERE l.job=?""",
        (key,),
    )
    return dict(
        id=key,
        local_check=dict(local) if local else None,
        last_attempt=dict(work) if work else None,
        original_quality=quality(original.description, provider),
        effective=enrichment.effective(ledger, key, base, settings)[1],
        associations=[
            dict(dict(r), data=json.loads(r["data"]), quality=json.loads(r["quality"])) for r in links
        ],
    )


def status(ledger, profile):
    db = ledger.db
    rows = enrichment.plan(ledger, profile)
    start = time.time() // 86400 * 86400
    used = db.execute("SELECT count(*) FROM enrichment_requests WHERE at>=?", (start,)).fetchone()[0]
    domains = Counter(
        urlsplit(url).hostname
        for _, url in db.execute("""SELECT DISTINCT l.job,d.url
            FROM vacancy_links l JOIN employer_documents d ON l.doc=d.id WHERE l.decision='confirmed'""")
    )
    return dict(
        vacancies=len(rows),
        requiring_enrichment=sum(not i["stale"] and i["quality"] != "substantive" for i in rows),
        unresolved=len(registry.unresolved(db)),
        remaining_requests=max(0, profile.enrichment.daily_requests - used),
        associations=dict(
            db.execute("SELECT decision,count(DISTINCT job) FROM vacancy_links GROUP BY decision")
        ),
        local_checks=dict(db.execute("SELECT decision,count(*) FROM enrichment_checks GROUP BY decision")),
        methods=dict(
            db.execute("""SELECT method,count(DISTINCT job) FROM employer_documents d JOIN
                    vacancy_links l ON l.doc=d.id WHERE decision='confirmed' GROUP BY method""")
        ),
        failures=dict(
            db.execute("SELECT reason,count(*) FROM enrichment_cache WHERE failures>0 GROUP BY reason")
        ),
        useful_domains=dict(domains.most_common(10)),
        cache_hits=db.execute("SELECT coalesce(sum(hits),0) FROM enrichment_cache").fetchone()[0],
    )
