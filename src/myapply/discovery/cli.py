"""Review from the MyApply CLI. Never publish search results to the tracker automatically."""

import argparse
import fcntl
import json
import os
import sqlite3
import sys
from pathlib import Path
from uuid import uuid4

import httpx

from .. import access
from ..automation.config import Settings
from ..automation.store import Submission, canonical_url, timestamp
from ..cli import _routing
from ..data import ApplyError, Profile, load_yaml
from ..models import Models
from . import enrich_run, enrichment, registry
from .employers import starter
from .engine import REGISTRY, run, shortlist, tasks
from .matching import evidence_index
from .profile import load_search
from .providers import Vacancy
from .report import export_shortlist
from .semantic import review
from .store import Ledger
from .verification import employer_page, verify


def parser():
    cli = argparse.ArgumentParser(prog="myapply discover")
    cli.add_argument("--root", type=Path, default=Path.cwd())
    cli.add_argument("--search", type=Path, help="search YAML, default .private/search.yaml")
    cli.add_argument("--candidate", type=Path, help="optional verified MyApply profile for local scoring")
    cli.add_argument(
        "--scoring", choices=("legacy", "shadow", "enhanced"), help="override this invocation's ranking"
    )
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("providers", "starter", "history", "metrics"):
        commands.add_parser(name)
    org = commands.add_parser("employers").add_subparsers(dest="action")
    org.add_parser("unresolved")
    org.add_parser("export").add_argument("file", type=Path)
    org.add_parser("import").add_argument("file", type=Path)
    confirm = org.add_parser("confirm")
    confirm.add_argument("id")
    confirm.add_argument("--corporate", action="append", default=[])
    confirm.add_argument("--careers", action="append", default=[])
    org.add_parser("reject").add_argument("id")
    enrich = commands.add_parser("enrich").add_subparsers(dest="action", required=True)
    for name in ("plan", "run", "status", "show", "compare", "confirm", "reject"):
        action = enrich.add_parser(name)
        if name in {"plan", "run", "compare"}:
            action.add_argument("--limit", type=int, default=20)
        if name in {"plan", "run"}:
            action.add_argument(
                "--id", dest="job_ids", action="append", help="restrict to this vacancy (repeatable)"
            )
        if name == "run":
            action.add_argument("--local-only", action="store_true")
        if name in {"show", "confirm", "reject"}:
            action.add_argument("id")
        if name in {"confirm", "reject"}:
            action.add_argument("document")
    for name in ("run", "plan"):
        command = commands.add_parser(name)
        command.add_argument("--only", choices=REGISTRY)
        command.add_argument(
            "--refresh", action="store_true", help="ignore local freshness, respect provider cooldown"
        )
    watch = commands.add_parser("watch")
    watch.add_argument("feed")
    watch.add_argument(
        "--scan", action="store_true", help="suggest ATS feeds linked from a public careers page"
    )
    watch.add_argument("--priority", type=int, default=0)
    watch.add_argument("--profile", help="restrict this feed to one search name")
    watch.add_argument("--disable", action="store_true")
    listing = commands.add_parser("shortlist")
    listing.add_argument("--run-id")
    listing.add_argument("--all", action="store_true")
    listing.add_argument(
        "--limit", type=int, help="maximum results (default: 20 in JSON, all matches in HTML)"
    )
    listing.add_argument("--html", action="store_true", help="write a private, linked shortlist")
    listing.add_argument("--review", action="store_true", help="opt into advisory model calls")
    listing.add_argument("--mode", choices=["local", "fullcloud", "codex"], default="local")
    listing.add_argument("--provider", choices=["openai", "anthropic"])
    listing.add_argument("--model")
    listing.add_argument("--ollama-model")
    commands.add_parser("import").add_argument("vacancy", type=Path, help="one JSON Vacancy")
    for name in ("show", "verify", "feedback", "approve"):
        command = commands.add_parser(name)
        command.add_argument("id")
        if name in {"verify", "approve"}:
            command.add_argument("--employer-url", help="confirm a specific original employer posting")
        if name == "feedback":
            command.add_argument("decision", choices=["save", "dismiss", "reset"])
    return cli


def handoff(client, job, key, url):
    submission = Submission(
        url=url,
        source_id="discovery-" + key,
        company=job.company[:250] or None,
        position=job.title,
        location=job.location[:250] or None,
        remote=job.mode or None,
    )
    response = client.post("/jobs", json=submission.model_dump())
    response.raise_for_status()
    row = response.json()
    if canonical_url(row["job_url"]) != canonical_url(url):
        raise ApplyError("Queue ID already refers to another posting. Inspect the queue.")
    if row["automation_status"] == "NEW":
        response = client.post(f"/jobs/{row['job_id']}/approve", json={})
        response.raise_for_status()
        row = response.json()
    return {k: row[k] for k in ("job_id", "automation_status")}


def feedback_metrics(db, profile):
    """Count the latest explicit decisions on distinct jobs per contributing feed."""
    rows = db.execute(
        """
        WITH reviews AS (
          SELECT job,decision FROM feedback WHERE rowid IN
            (SELECT max(rowid) FROM feedback WHERE profile=? GROUP BY job)
        ), contributions AS (
          SELECT DISTINCT provider,job FROM hits JOIN runs ON hits.run=runs.id WHERE profile=?
        )
        SELECT provider,count(*) AS vacancies,
               sum(CASE WHEN decision='save' THEN 1 ELSE 0 END) AS saved,
               sum(CASE WHEN decision='dismiss' THEN 1 ELSE 0 END) AS dismissed
        FROM contributions LEFT JOIN reviews USING(job) GROUP BY provider ORDER BY provider
    """,
        (profile, profile),
    )
    return [dict(row) for row in rows]


def dispatch(args, ledger):
    command = args.command
    db = ledger.db
    if command == "providers":
        states = [dict(x) for x in db.execute("SELECT * FROM schedules")]
        for state in states:
            state["report"] = json.loads(state["report"])
        return dict(providers={k: v.capabilities() for k, v in REGISTRY.items()}, schedules=states)
    if command == "employers" and not args.action:
        return [dict(row) for row in db.execute("SELECT * FROM employers ORDER BY priority DESC,feed")]
    if command == "watch":
        if args.scan:
            from .employers import scan

            with access.human_only(registry.forbidden(db)):
                feeds = scan(args.feed, doh=os.getenv("MYAPPLY_DNS") == "cloudflare")
            return {
                "suggestions": [
                    ledger.watch(key, args.priority, False, args.profile, suggestion=True) for key in feeds
                ]
            }
        return {"feed": ledger.watch(args.feed, args.priority, not args.disable, args.profile)}
    if command == "starter":
        for key in starter():
            ledger.watch(key, suggestion=True)
        return {"employers": db.execute("SELECT count(*) FROM employers").fetchone()[0]}
    profile = load_search(args.search or args.root / ".private/search.yaml")
    if args.scoring:
        profile.matching.mode = args.scoring
    if command == "employers":
        enrichment.synchronize(ledger, profile.enrichment)
        if args.action in {"export", "unresolved"}:
            rows = registry.unresolved(db)
            if args.action == "export":
                from ..data import atomic_write

                atomic_write(args.file, json.dumps(rows, indent=2, ensure_ascii=False))
                return {"file": str(args.file), "count": len(rows)}
            return rows
        if args.action == "reject":
            if not db.execute(
                "UPDATE organizations SET decision='rejected' WHERE id=?", (args.id,)
            ).rowcount:
                raise ValueError("Unknown employer ID")
            return {"rejected": args.id}
        if args.action == "confirm":
            records = [registry.EmployerInput(id=args.id, corporate=args.corporate, careers=args.careers)]
        else:
            records = registry.import_records(json.loads(args.file.read_text()))
        with access.human_only(registry.forbidden(db)):
            for record in records:
                registry.confirm(db, record, profile.expansion, profile.name)
        return {"confirmed": len(records)}
    if command == "enrich":
        if getattr(args, "limit", 1) < 1:
            raise ValueError("Limit must be positive")
        if args.action == "run":
            if profile.enrichment.mode == "off":
                return {"status": "disabled"}
            return enrich_run.execute(
                ledger,
                profile,
                keys=set(args.job_ids) if args.job_ids else None,
                limit=args.limit,
                local_only=args.local_only,
            )
        if args.action == "show":
            return enrich_run.details(ledger, args.id, profile.enrichment)
        if args.action == "status":
            enrichment.synchronize(ledger, profile.enrichment)
            return enrich_run.status(ledger, profile)
        if args.action in {"confirm", "reject"}:
            link = db.execute(
                "SELECT 1 FROM vacancy_links WHERE job=? AND doc=?", (args.id, args.document)
            ).fetchone()
            if not link:
                raise ValueError("Review an existing association from enrich show first.")
            decision = "confirmed" if args.action == "confirm" else "rejected"
            db.execute(
                "INSERT OR REPLACE INTO link_reviews VALUES(?,?,?)", (args.id, args.document, decision)
            )
            for item in enrichment.plan(ledger, profile, {args.id}):
                enrichment.associate(ledger, item, profile.enrichment)
            return {"decision": decision}
        if args.action == "plan":
            enrichment.synchronize(ledger, profile.enrichment)
            rows = enrichment.plan(ledger, profile, set(args.job_ids) if args.job_ids else None)
            return {
                "total": len(rows),
                "targets": [r for r in rows if not r["stale"] and r["quality"] != "substantive"][
                    : args.limit
                ],
            }
    if command == "metrics":
        return feedback_metrics(db, profile.name)
    if command == "history":
        return [
            json.loads(r[0])
            for r in db.execute(
                "SELECT report FROM runs WHERE profile=? ORDER BY rowid DESC LIMIT 20", (profile.name,)
            )
        ]
    if command == "plan":
        todo, skipped = tasks(ledger, profile, args.only, args.refresh)
        return dict(skipped=skipped, queries={t.source: t.queries[: t.limits.requests] for t in todo})
    if command == "import":
        job = Vacancy.model_validate_json(args.vacancy.read_text(encoding="utf-8"))
        key, created = ledger.record("manual", job, expansion=profile.expansion)
        run_id = uuid4().hex[:16]
        db.execute("INSERT INTO hits VALUES(?,?,?)", (run_id, key, "manual"))
        db.execute(
            "INSERT INTO runs VALUES(?,?,?,?)",
            (run_id, profile.name, timestamp(), json.dumps({"manual": key, "id": run_id})),
        )
        return {"id": key, "new": created}
    if command == "enrich" and args.action == "compare":
        profile.matching.mode = "shadow"
        profile.enrichment.mode = "active"
    candidate = load_yaml(args.candidate, Profile) if args.candidate else None
    evidence = evidence_index(profile, candidate, root=args.root)
    if command == "enrich" and args.action == "compare":
        from .matching import evaluate

        ids = db.execute(
            """SELECT id FROM jobs ORDER BY EXISTS
            (SELECT 1 FROM vacancy_links WHERE job=jobs.id AND decision='confirmed') DESC,id LIMIT ?""",
            (args.limit,),
        )
        comparison = []
        for (key,) in ids:
            job = ledger.get(key)[1]
            baseline = evaluate(ledger, job, profile, evidence)
            enriched = enrichment.assessment(ledger, key, job, profile, evidence)
            comparison.append(
                dict(
                    id=key,
                    original=baseline["comparison"],
                    enriched=enriched["comparison"],
                    provenance=enriched.get("enrichment"),
                )
            )
        return comparison
    if command == "run":
        return run(ledger, profile, evidence, only=args.only, refresh=args.refresh)
    if command == "shortlist":
        results = shortlist(ledger, profile, evidence, run_id=args.run_id, include_all=args.all)
        total = len(results)
        limit = max(0, args.limit) if args.limit is not None else None
        results = results[: 20 if limit is None and not args.html else limit]
        if args.review and profile.review_limit:
            models = Models(args.root, _routing(args))
            for item in [x for x in results if x["eligibility"] != "ineligible"][: profile.review_limit]:
                try:
                    item["advisory"] = review(ledger, ledger.get(item["id"])[1], profile, models)
                except (ApplyError, httpx.HTTPError):
                    item["advisory"] = {"error": "review_failed"}
        if args.html:
            return export_shortlist(
                args.root,
                ledger,
                profile,
                candidate,
                results,
                total=total,
                run_id=args.run_id,
                include_all=args.all,
                limit=limit,
            )
        return results

    row, job = ledger.get(args.id)
    if command == "feedback":
        db.execute(
            "INSERT INTO feedback VALUES(?,?,?,?)", (profile.name, args.id, timestamp(), args.decision)
        )
        return {"decision": args.decision}
    assessment = enrichment.assessment(ledger, args.id, job, profile, evidence)
    if command == "show":
        checks = [
            dict(r) for r in db.execute("SELECT * FROM checks WHERE job=? ORDER BY rowid DESC", (args.id,))
        ]
        return dict(
            job=job.model_dump(),
            sources=ledger.sources(args.id),
            checks=checks,
            match=assessment,
            first_seen=row["first_seen"],
            last_seen=row["last_seen"],
            status=row["status"],
            verified=row["verified"],
            queue_id=row["queue_id"],
        )
    if args.employer_url:
        job = Vacancy.model_validate(dict(job.model_dump(), employer_url=args.employer_url))
    db.commit()  # Scoring may have filled the cache. Release the writer before verification.
    with access.human_only(registry.forbidden(db)):
        status, reason = verify(job, doh=os.getenv("MYAPPLY_DNS") == "cloudflare")
    ledger.check(args.id, status, reason)
    if status == "verified_open" and args.employer_url:
        ledger.record(
            "confirmed", job.model_copy(update={"external_id": args.id}), expansion=profile.expansion
        )
    db.commit()
    if command == "verify":
        return dict(status=status, reason=reason)
    if status != "verified_open" or assessment["eligibility"] == "ineligible":
        raise ApplyError(
            f"Draft blocked ({status}, {assessment['eligibility']}). Inspect the posting and evidence."
        )
    settings = Settings.from_env()
    if settings.root != args.root:
        raise ApplyError("Match --root to the local MYAPPLY_ROOT workspace.")
    with httpx.Client(
        base_url=f"http://127.0.0.1:{settings.port}",
        trust_env=False,
        headers={"Authorization": "Bearer " + settings.token},
    ) as client:
        result = handoff(client, job, args.id, employer_page(job))
    db.execute("UPDATE jobs SET queue_id=? WHERE id=?", (result["job_id"], args.id))
    return result


def main(argv):
    args = parser().parse_args(argv)
    args.root = args.root.expanduser().resolve()
    directory = args.root / ".private/discovery"
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (directory / "run.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            ledger = Ledger(directory / "ledger.sqlite3")
            try:
                with ledger.db:
                    result = dispatch(args, ledger)
            finally:
                ledger.db.close()
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return int(
            isinstance(result, dict)
            and result.get("status") in {"failed", "partial", "verification_failed"}
        )
    except BlockingIOError:
        print("Another discovery operation holds the workspace lock.", file=sys.stderr)
    except httpx.HTTPError:
        print("Queue handoff failed. Check service, token and queue state.", file=sys.stderr)
    except (ApplyError, ValueError, OSError, sqlite3.Error) as exc:
        print(f"MyApply discovery: {exc}", file=sys.stderr)
    return 1
