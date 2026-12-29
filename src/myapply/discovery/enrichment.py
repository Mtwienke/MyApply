"""Reversible vacancy associations. Material never changes the source record or opening status."""

import json
import re
import time
from collections import Counter, defaultdict
from datetime import datetime
from urllib.parse import urlsplit

from .. import access
from ..automation.store import canonical_url
from ..skills import SKILLS
from . import registry
from .description import LEVELS, VERSION, quality
from .employers import FEEDS, identity
from .matching import evaluate
from .providers import Vacancy
from .scoring import recommendation
from .store import digest
from .verification import closed, normalized

STRUCTURED = (
    "location",
    "mode",
    "hours",
    "employment",
    "start",
    "deadline",
    "department",
    "reference",
    "seniority",
    "experience",
    "country_code",
)


def title_key(title):
    title = re.sub(r"\b(?:[mwdfox](?:[/|*][mwdfox]){1,3}|all genders)\b", "", title, flags=re.I)
    title = re.sub(
        r"\b(?:werkstudent(?:\*?in(?:nen)?)?|werkstudierende\w*|working[ -]student)\b",
        "working student",
        title,
        flags=re.I,
    )
    return normalized(
        re.sub(
            r"\b(?:studentische\w* hilfskraft|student assistant)\b",
            "student assistant",
            title.replace("_", " "),
            flags=re.I,
        )
    )


def document(db, org, job, method, observed, days, *, source_job="", linked_job="", feed="", fields=None):
    url = job.employer_url or job.url
    access.check(url)
    data = {
        "title": job.title,
        "description": job.description[:24000],
        **{k: getattr(job, k) for k in STRUCTURED},
        "published": job.published,
        "fields": fields or {},
        "company": job.company,
    }
    fingerprint = digest(data)
    key = digest(org, url, method, fingerprint, linked_job, VERSION)
    db.execute(
        """INSERT INTO employer_documents VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET retrieved=max(retrieved,excluded.retrieved),
        expires=max(expires,excluded.expires)""",
        (
            key,
            org,
            url,
            method,
            feed,
            linked_job,
            source_job,
            observed,
            observed + 86400 * days,
            fingerprint,
            json.dumps(data),
            json.dumps(quality(job.description)),
            VERSION,
        ),
    )
    return key


def synchronize(ledger, settings):
    db = ledger.db
    rows = db.execute("""SELECT s.rowid,s.* FROM sources s LEFT JOIN org_jobs o USING(provider,external_id)
        WHERE o.quality IS NULL OR o.seen IS NOT s.last_seen OR o.source_row IS NOT s.rowid""").fetchall()
    with access.human_only(registry.forbidden(db)):
        for row in rows:
            job = Vacancy.model_validate_json(row["data"])
            org = registry.observe(db, row, job)
            provider = row["provider"]
            if org and provider.partition(":")[0] in FEEDS:
                url = job.employer_url or job.url
                if url != job.apply_url and access.permitted(url):
                    document(
                        db,
                        org,
                        job,
                        "ledger",
                        datetime.fromisoformat(row["last_seen"]).timestamp(),
                        settings.freshness_days,
                        source_job=row["job"],
                        feed=provider,
                    )
        # Verification stores a copy of the input vacancy with an employer URL, not
        # the employer's posting text. Reuse its identity evidence, never that copy's body.
        db.execute("""INSERT OR IGNORE INTO org_sites
            SELECT o.org,'posting:'||s.job,t.url,t.feed,t.platform,'verified_posting',1
            FROM org_jobs s JOIN org_sites t ON t.org=s.org AND t.kind='posting:'||s.job
            JOIN org_jobs o ON o.job=s.job AND o.org!=s.org
            WHERE s.provider='confirmed'""")


def targets(ledger, keys=None):
    """Prefer the original board observation for enrichment, even for an already deduplicated job."""
    for row in ledger.db.execute("""SELECT s.*,o.org,j.status FROM sources s LEFT JOIN org_jobs o USING(provider,external_id)
        JOIN jobs j ON s.job=j.id ORDER BY s.job,(s.provider='workingstudentjobs') DESC,
        (instr(s.provider,':')=0) DESC,s.last_seen DESC"""):
        if keys is None or row["job"] in keys:
            yield row


def plan(ledger, profile, keys=None):
    rows = {}
    counts = Counter()
    for row in targets(ledger, keys):
        key = row["job"]
        if key in rows:
            continue
        job = Vacancy.model_validate_json(row["data"])
        q = quality(job.description, row["provider"])
        stale = row["status"] in {"possibly_closed", "closed"} or bool(closed(job))
        countries = set(profile.mandatory.countries)
        outside = bool(countries and job.country_code and job.country_code not in countries)
        hours = re.match(r"^(\d+(?:\.\d+)?)", job.hours)
        too_many = bool(
            hours and profile.mandatory.max_hours and float(hours[1]) > profile.mandatory.max_hours
        )
        rows[key] = dict(
            id=key,
            org=row["org"],
            provider=row["provider"],
            quality=q["level"],
            stale=stale,
            obvious_conflict=outside or too_many,
            seen=row["last_seen"],
        )
        counts[row["org"]] += 1
    # Interleave employers rather than letting one large known tenant consume the budget.
    groups = defaultdict(list)
    for r in sorted(
        rows.values(),
        key=lambda x: (
            x["stale"],
            x["obvious_conflict"],
            LEVELS.index(x["quality"]),
            -datetime.fromisoformat(x["seen"]).timestamp(),
            x["id"],
        ),
    ):
        groups[r["org"]].append(r)
    ordered = sorted(
        groups, key=lambda g: (groups[g][0]["stale"], groups[g][0]["obvious_conflict"], -counts[g], g or "")
    )
    return [
        groups[g][i] for i in range(max(counts.values(), default=0)) for g in ordered if i < len(groups[g])
    ]


def original(ledger, key, provider=None):
    row = ledger.db.execute(
        """SELECT s.data,o.org,s.provider FROM sources s JOIN org_jobs o USING(provider,external_id)
        WHERE s.job=? AND (? IS NULL OR s.provider=?) ORDER BY (s.provider='workingstudentjobs') DESC,
        (instr(s.provider,':')=0) DESC,s.last_seen DESC LIMIT 1""",
        (key, provider, provider),
    ).fetchone()
    return (Vacancy.model_validate_json(row[0]), row[1], row[2]) if row else (ledger.get(key)[1], None, "")


def candidates(db, org, now):
    return db.execute(
        """SELECT d.* FROM employer_documents d JOIN organizations o ON o.id=d.org
        WHERE o.decision!='rejected' AND d.version=? AND d.expires>? AND (
        d.org=? OR d.org IN (SELECT b.org FROM org_names a JOIN org_names b USING(normalized)
                          WHERE a.org=?)
        OR d.feed IN (SELECT feed FROM org_sites WHERE org=? AND trusted=1))
        AND NOT EXISTS(SELECT 1 FROM employer_documents n WHERE n.org=d.org AND n.url=d.url
             AND n.method=d.method AND n.retrieved>d.retrieved)
        AND NOT EXISTS(SELECT 1 FROM jobs WHERE id=d.source_job AND status IN ('closed','possibly_closed'))""",
        (VERSION, now, org, org, org),
    ).fetchall()


def association(job, key, doc, trusted_feeds):
    data = json.loads(doc["data"])
    if title_key(job.title) != title_key(data["title"]):
        return "none", "different role or specialization"
    if doc["linked_job"] and doc["linked_job"] != key:
        return "none", "different confirmed vacancy"
    if doc["linked_job"] == key:
        return "confirmed", "independently confirmed vacancy URL and matching role"
    original_ids = {
        identity(u) for u in (job.employer_url, job.url) if u and u != job.apply_url and identity(u)
    }
    employer_id = identity(doc["url"])
    if employer_id and original_ids and employer_id not in original_ids:
        return "none", "different tenant-specific posting identifiers"
    for url in (job.employer_url, job.url):
        if not url or url == job.apply_url or not access.permitted(url):
            continue
        if identity(url) and identity(url) == identity(doc["url"]):
            return "confirmed", "same tenant-specific posting identifier and role"
        parts = urlsplit(url).path.strip("/").split("/")
        if len(parts) >= 2 and canonical_url(url) == canonical_url(doc["url"]):
            return "confirmed", "same specific posting URL and role"
    aligned = set()
    for field in ("department", "location", "mode", "employment", "seniority", "country_code"):
        a, b = getattr(job, field), data.get(field)
        if a and b and title_key(a) != title_key(b):
            return "none", "different " + field
        if a and b:
            aligned.add(field)
    if job.reference and data["reference"]:
        if job.reference != data["reference"]:
            return "none", "different recruitment references"
        if doc["feed"] in trusted_feeds:
            return "confirmed", "same recruitment reference at verified employer feed and same role"
    corroboration = []
    if job.published and data["published"]:
        try:
            gap = abs(
                (
                    datetime.fromisoformat(job.published[:10])
                    - datetime.fromisoformat(data["published"][:10])
                ).days
            )
            if gap <= 3:
                corroboration.append("publication within three days")
        except ValueError:
            pass
    overlap = [
        s
        for s in SKILLS
        if all(
            re.search(r"(?<!\w)" + re.escape(s) + r"(?!\w)", text, re.I)
            for text in (job.description, data["description"])
        )
    ]
    if overlap:
        corroboration.append("shared advertised skills: " + ", ".join(overlap))
    if (
        doc["feed"] in trusted_feeds
        and "location" in aligned
        and ("department" in aligned or "employment" in aligned and corroboration)
    ):
        return "confirmed", "verified employer feed, matching role and " + ", ".join(sorted(aligned)) + (
            "; " + "; ".join(corroboration) if corroboration else ""
        )
    return "possible", "; ".join(
        ["similar employer and role; independent posting identifier needed", *corroboration]
    )


def associate(ledger, item, settings):
    key, db = item["id"], ledger.db
    job, org, provider = original(ledger, key, item["provider"])
    db.execute("DELETE FROM vacancy_links WHERE job=?", (key,))
    if item["stale"] or item["quality"] == "substantive" or not org:
        return "skipped"
    if db.execute("SELECT decision FROM organizations WHERE id=?", (org,)).fetchone()[0] == "rejected":
        return "skipped"
    trusted = {
        r[0]
        for r in db.execute(
            """SELECT feed FROM org_sites WHERE org=? AND trusted AND feed IS NOT NULL
                                           AND kind='careers'""",
            (org,),
        )
    }
    found = []
    now = time.time()
    for doc in candidates(db, org, now):
        if doc["feed"] == provider and doc["method"] == "ledger":
            continue  # One feed's distinct records are separate openings, not independent evidence.
        if doc["retrieved"] + settings.freshness_days * 86400 <= now:
            continue
        decision, reason = association(job, key, doc, trusted)
        review = db.execute(
            "SELECT decision FROM link_reviews WHERE job=? AND doc=?", (key, doc["id"])
        ).fetchone()
        if review:
            decision, reason = review[0], "manual association review"
        if decision != "none":
            found.append((doc, decision, reason))
    plausible = {
        canonical_url(doc["url"]) for doc, decision, _ in found if decision in {"confirmed", "possible"}
    }
    confirmed = set()
    fingerprint = digest(job.model_dump(), VERSION)
    for doc, decision, reason in found:
        if len(plausible) > 1 and reason.startswith("verified employer feed,"):
            decision, reason = "possible", "multiple independently plausible postings"
        if decision == "confirmed":
            confirmed.add(canonical_url(doc["url"]))
        db.execute(
            "INSERT INTO vacancy_links VALUES(?,?,?,?,?)", (key, doc["id"], decision, reason, fingerprint)
        )
    if len(confirmed) > 1:
        db.execute(
            """UPDATE vacancy_links SET decision='possible',reason='conflicting confirmed identifiers'
                      WHERE job=? AND decision='confirmed'""",
            (key,),
        )
        return "possible"
    if len(confirmed) == 1:
        return "confirmed"
    return "possible" if any(decision != "rejected" for _, decision, _ in found) else "none"


def effective(ledger, key, base, settings):
    if settings.mode == "off":
        return base, None
    db = ledger.db
    if (
        ledger.read_only
        and not db.execute("SELECT 1 FROM sqlite_master WHERE name='vacancy_links'").fetchone()
    ):
        return base, None
    records = db.execute(
        """SELECT d.*,l.reason,l.base_hash FROM vacancy_links l JOIN employer_documents d ON d.id=l.doc
        JOIN organizations o ON o.id=d.org WHERE l.job=? AND l.decision='confirmed' AND d.expires>?
        AND d.version=? AND o.decision!='rejected' AND NOT EXISTS(SELECT 1 FROM employer_documents n
            WHERE n.org=d.org AND n.url=d.url AND n.method=d.method AND n.retrieved>d.retrieved)
        AND NOT EXISTS(SELECT 1 FROM jobs j WHERE
        j.id IN (l.job,d.source_job) AND j.status IN ('closed','possibly_closed'))
        ORDER BY d.retrieved DESC""",
        (key, time.time(), VERSION),
    ).fetchall()
    if not records:
        return base, None
    job, org, provider = original(ledger, key)
    if (
        closed(job)
        or db.execute("SELECT decision FROM organizations WHERE id=?", (org,)).fetchone()[0] == "rejected"
    ):
        return base, None
    before = quality(job.description, provider)
    if before["sufficient"]:
        return base, None
    for doc in records:
        if (
            doc["base_hash"] != digest(job.model_dump(), VERSION)
            or doc["retrieved"] + settings.freshness_days * 86400 <= time.time()
        ):
            continue
        after = json.loads(doc["quality"])
        if after["level"] not in {"partial", "substantive"} or LEVELS.index(after["level"]) <= LEVELS.index(
            before["level"]
        ):
            continue
        data = json.loads(doc["data"])
        fields = {k: data[k] for k in STRUCTURED if data[k] and not getattr(job, k)}
        conflicts = [
            k
            for k in STRUCTURED
            if data[k] and getattr(job, k) and normalized(data[k]) != normalized(getattr(job, k))
        ]
        fields["description"] = data["description"] + "\n" + job.description
        proposed = job.model_copy(update=fields)
        if closed(proposed) or closed(job.model_copy(update={"deadline": data["deadline"]})):
            continue
        return proposed, dict(
            method=doc["method"],
            source=doc["url"],
            document=doc["id"],
            before=before["level"],
            after=after["level"],
            reason=doc["reason"],
            conflicts=conflicts,
            extracted=data,
        )
    return base, None


def assessment(ledger, key, job, profile, evidence):
    base = evaluate(ledger, job, profile, evidence)
    merged, info = effective(ledger, key, job, profile.enrichment)
    if not info:
        return base
    result = evaluate(ledger, merged, profile, evidence)
    # Evaluate the employer conditions independently too: preferred aggregate fields
    # must not conceal a higher employer minimum, or vice versa.
    employer = Vacancy(
        external_id=key,
        url=info["source"],
        title=info["extracted"]["title"],
        description=info["extracted"]["description"],
        **{k: info["extracted"][k] for k in STRUCTURED},
    )
    employer_result = evaluate(ledger, employer, profile, evidence)
    source_job = original(ledger, key)[0]
    source_result = evaluate(ledger, source_job, profile, evidence) if source_job != job else base
    blockers = sorted(
        set(base["reasons"] + source_result["reasons"] + result["reasons"] + employer_result["reasons"])
    )
    conflicts = {"enrichment_conflict:" + k for k in info["conflicts"]}
    if set(base["support"]["missing_required"]) != set(result["support"]["missing_required"]):
        conflicts.add("enrichment_requirements_changed")

    def guarded(combined):
        review = set(combined["review"]) | conflicts
        eligibility = "ineligible" if blockers else "uncertain" if review else "eligible"
        return dict(
            combined,
            eligibility=eligibility,
            review=sorted(review),
            recommendation=recommendation(combined["score"], eligibility),
            shortlist=not blockers
            and (not review or profile.include_uncertain)
            and combined["score"] >= profile.min_score,
        )

    result = dict(guarded(result), reasons=blockers)
    # Attribute excerpts to the original source that actually contains the passage.
    employer_quotes = {r["quote"] for r in employer_result["requirements"]}
    original_quotes = {r["quote"] for r in source_result["requirements"]}
    result["requirements"] = [
        dict(r, source=info["source"]) if r["quote"] in employer_quotes - original_quotes else r
        for r in result["requirements"]
    ]
    if "comparison" in result:
        comparison = dict(result["comparison"])
        for model in ("legacy", "enhanced"):
            comparison[model] = guarded(comparison[model])
        result["comparison"] = comparison
    summary = {k: v for k, v in info.items() if k != "extracted"}
    summary.update(
        original_score=base["score"],
        enriched_score=result["score"],
        eligibility=result["eligibility"],
        review=result["review"],
        mode=profile.enrichment.mode,
    )
    if "comparison" in result:
        summary["scores"] = {
            name: {model: data["comparison"][model]["score"] for model in ("legacy", "enhanced")}
            for name, data in (("original", base), ("enriched", result))
        }
    return dict(base if profile.enrichment.mode == "shadow" else result, enrichment=summary)
