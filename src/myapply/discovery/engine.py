"""Plan on the main thread, fetch independent origins concurrently, serialize ledger writes."""

import json
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timezone
from statistics import median
from uuid import uuid4

from .. import access
from ..automation.store import timestamp
from . import enrichment
from .boards import BOARDS
from .employers import FEEDS, entry
from .matching import priority
from .profile import plan
from .providers import Batch, Limits, retrieve

REGISTRY = {**BOARDS, **FEEDS}


@dataclass
class Task:
    source: str
    name: str
    queries: list[dict]
    limits: Limits
    offset: int = 0


def budget(ledger, name, limits, now):
    """Count all completed profiles against the same local account allowance (UTC)."""
    if limits.daily_requests is None and limits.monthly_credits is None:
        return limits
    day = timestamp(now)[:10]
    requests, credits = 0, 0
    for row in ledger.db.execute("SELECT started,report FROM runs WHERE started>=?", (day[:7],)):
        source = json.loads(row["report"]).get("sources", {}).get(name, {})
        credits += source.get("credits_reserved", 0)
        if row["started"].startswith(day):
            requests += source.get("requests", 0)
    available = limits.model_copy()
    if limits.daily_requests is not None:
        available.requests = min(limits.requests, limits.daily_requests - requests)
    if limits.monthly_credits is not None:
        available.credits = min(limits.credits, limits.monthly_credits - credits)
    return available if min(available.requests, available.credits) > 0 else None


def tasks(ledger, profile, only=None, refresh=False):
    configured = profile.providers
    if set(configured) - REGISTRY.keys():
        raise ValueError("Unknown provider in search file. See providers.")
    if only and (only not in configured or not configured[only].enabled):
        raise ValueError("Requested provider is not enabled in the search file.")
    enabled = {k for k, v in configured.items() if v.enabled and (not only or k == only)}
    schedule = {
        r["provider"]: r
        for r in ledger.db.execute("SELECT * FROM schedules WHERE profile=?", (profile.name,))
    }
    now = time.time()
    skipped, todo = {}, []

    def due(source, name):
        prev = schedule.get(source)
        last = ledger.db.execute(
            """SELECT max(attempted),max(retry_at) FROM schedules
                                  WHERE provider=? OR provider LIKE ?""",
            (source, name + ":%"),
        ).fetchone()
        minimum = REGISTRY[name].minimum_minutes * 60
        if (last[1] or 0) > now or minimum and last[0] and now - last[0] < minimum:
            skipped[source] = "cooldown"
        elif not refresh and prev and now - prev["attempted"] < 60 * configured[name].interval_minutes:
            status = json.loads(prev["report"])["status"]
            skipped[source] = "cached" if status in {"success", "limited"} else "previous_" + status
        else:
            return True

    for name in configured:
        if name not in enabled or name not in BOARDS or not due(name, name):
            continue
        prior = schedule.get(name)
        offset = prior["offset"] if prior else 0
        since = date.fromisoformat(prior["last_success"][:10]) if prior and prior["last_success"] else None
        queries = plan(name, profile, offset, last_success=since)
        limits = budget(ledger, name, configured[name], now)
        if limits:
            todo.append(Task(name, name, queries, limits, offset))
        else:
            skipped[name] = "budget_exhausted"

    def order(row):
        prev = schedule.get(row["feed"])
        priority = row["priority"] + int(entry(row["feed"])[1] in profile.priority_employers)
        return (prev["attempted"] if prev else 0, -priority, row["feed"])

    feeds = ledger.db.execute(
        "SELECT * FROM employers WHERE active AND (profile IS NULL OR profile=?)", (profile.name,)
    )
    remaining = profile.employer_limit
    for row in sorted(feeds, key=order):
        key = row["feed"]
        name, tenant = entry(key)
        if name in enabled and due(key, name):
            if remaining:
                todo.append(Task(key, name, [{"tenant": tenant}], configured[name]))
                remaining -= 1
            else:
                skipped[key] = "employer_limit"
    return todo, skipped


def fetch_group(group, fetch, human_urls):
    results = {}
    for task in group:
        provider = REGISTRY[task.name]
        if results:
            if any(r.retry_at for r in results.values()):
                results[task.source] = Batch(errors=["rate_limited_group"])
                continue
            time.sleep(provider.delay)
        try:
            with access.human_only(human_urls):
                results[task.source] = fetch(provider, task.queries, task.limits)
        except Exception as exc:
            # Final isolation boundary for a new adapter. Exception text may include a URL/key.
            results[task.source] = Batch(errors=["adapter_" + type(exc).__name__])
    return results


def save_result(ledger, profile, task, batch, started):
    last = timestamp() if batch.status in {"success", "limited"} else None
    ledger.db.execute(
        """
        INSERT INTO schedules VALUES(?,?,?,?,?,?,?) ON CONFLICT(profile,provider) DO UPDATE SET
          attempted=excluded.attempted, last_success=coalesce(excluded.last_success,last_success),
          offset=excluded.offset, retry_at=excluded.retry_at, report=excluded.report
    """,
        (
            profile.name,
            task.source,
            started,
            last,
            task.offset + batch.queries,
            batch.retry_at,
            json.dumps(batch.report()),
        ),
    )
    if last:
        ledger.db.execute("UPDATE employers SET last_success=? WHERE feed=?", (last, task.source))


def run(ledger, profile, evidence, *, only=None, refresh=False, fetch=retrieve, scheduled_day=None):
    started = time.time()
    todo, skipped = tasks(ledger, profile, only, refresh)
    if not todo:
        return {"status": "skipped", "skipped": skipped, "queries": 0}
    groups = defaultdict(list)
    for task in todo:
        groups[task.name].append(task)
    batches = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        human_urls = access.recorded(ledger.db)
        futures = [pool.submit(fetch_group, group, fetch, human_urls) for group in groups.values()]
        for future in futures:
            batches.update(future.result())

    key = uuid4().hex[:16]
    seen, new, by_source, reports = set(), set(), {}, {}
    human_urls.extend(j.apply_url for batch in batches.values() for j in batch.jobs if j.apply_url)
    with ledger.db, access.human_only(human_urls):
        for task in todo:
            source = task.source
            batch = batches[source]
            ids = set()
            for item in batch.jobs:
                job_id, created = ledger.record(source, item, expansion=profile.expansion)
                if created:
                    new.add(job_id)
                ids.add(job_id)
            if task.name in FEEDS:
                ledger.reconcile(source, ids, batch)
            ledger.db.executemany("INSERT INTO hits VALUES(?,?,?)", [(key, i, source) for i in ids])
            save_result(ledger, profile, task, batch, started)
            reports[source] = dict(batch.report(), unique=len(ids), marginal=len(ids - seen))
            by_source[source] = ids
            seen.update(ids)
        if profile.enrichment.mode != "off":
            # Local, transaction-safe stage. External work is consumed explicitly by
            # `enrich run`, outside the all-or-nothing provider ingest transaction.
            enrichment.synchronize(ledger, profile.enrichment)
            for item in enrichment.plan(ledger, profile, seen):
                enrichment.associate(ledger, item, profile.enrichment)
        relevant, verified = set(), set()
        for job_id in sorted(seen):
            row, job = ledger.get(job_id)
            if enrichment.assessment(ledger, job_id, job, profile, evidence)["shortlist"]:
                relevant.add(job_id)
            if row["status"] == "verified_open":
                verified.add(job_id)
        for source, ids in by_source.items():
            delays = []
            for item in batches[source].jobs:
                if item.published:
                    try:
                        published = datetime.fromisoformat(item.published)
                        if published.tzinfo is None:
                            published = published.replace(tzinfo=timezone.utc)
                        if published.timestamp() <= started:
                            delays.append(round((started - published.timestamp()) / 3600, 1))
                    except (ValueError, OverflowError, OSError):
                        pass
            reports[source]["median_listing_age_hours"] = median(delays) if delays else None
            reports[source]["new"] = len(ids & new)
            reports[source]["shortlisted"] = len(ids & relevant)
            reports[source]["verified_open"] = len(ids & verified)
        totals = {
            k: sum(r[k] for r in reports.values())
            for k in ("requests", "retrieved", "queries", "credits_reserved")
        }
        failures = sum(bool(b.errors) for b in batches.values())
        status = "success"
        if failures:
            status = "failed" if all(b.status == "failed" for b in batches.values()) else "partial"
        elif any(b.pending for b in batches.values()):
            status = "limited"
        report = dict(
            id=key,
            started=timestamp(started),
            status=status,
            sources=reports,
            skipped=skipped,
            **totals,
            verified_fraction=len(verified) / len(seen) if seen else None,
            unique=len(seen),
            new=len(new),
            shortlisted=len(relevant),
            verified_open=len(verified),
            duplicate_rate=1 - len(seen) / totals["retrieved"] if seen else 0,
            seconds=round(time.time() - started, 3),
        )
        if scheduled_day:
            report["scheduled_day"] = scheduled_day
        ledger.db.execute(
            "INSERT INTO runs VALUES(?,?,?,?)", (key, profile.name, timestamp(started), json.dumps(report))
        )
    return report


def shortlist(ledger, profile, evidence, *, run_id=None, include_all=False):
    ids = ledger.db.execute(
        """
        SELECT DISTINCT h.job FROM hits h JOIN runs r ON r.id=h.run
        WHERE r.profile=? AND ((? IS NULL AND r.started>=?) OR r.id=?)
    """,
        (profile.name, run_id, timestamp(time.time() - 86400 * profile.max_age_days), run_id),
    ).fetchall()
    results = []
    for (key,) in ids:
        row, job = ledger.get(key)
        feedback = ledger.db.execute(
            "SELECT decision FROM feedback WHERE job=? AND profile=? ORDER BY rowid DESC",
            (key, profile.name),
        ).fetchone()
        decision = feedback[0] if feedback else None
        match = enrichment.assessment(ledger, key, job, profile, evidence)
        if not include_all and (
            not match["shortlist"]
            or decision == "dismiss"
            or row["queue_id"]
            or row["status"] in {"possibly_closed", "closed"}
        ):
            continue
        results.append(
            {
                "id": key,
                "title": job.title,
                "company": job.company,
                "location": job.location,
                "status": row["status"],
                "sources": ledger.sources(key),
                "feedback": decision,
                "queue_id": row["queue_id"],
                "interests": match["support"]["interests"],
                **({"comparison": match["comparison"]} if "comparison" in match else {}),
                **({"enrichment": match["enrichment"]} if "enrichment" in match else {}),
                **{
                    field: match[field]
                    for field in (
                        "score",
                        "eligibility",
                        "coverage",
                        "recommendation",
                        "support",
                        "dimensions",
                        "reasons",
                        "review",
                    )
                },
            }
        )
    return sorted(
        results, key=lambda x: (*priority(x), x["title"].casefold(), x["company"].casefold(), x["id"])
    )
