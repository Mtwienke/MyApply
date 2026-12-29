"""Reproduce local enrichment and four scoring configurations on a disposable ledger."""

import argparse
import json
import sqlite3
import statistics
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path

from myapply.data import Profile, atomic_write, load_yaml
from myapply.discovery import enrich_run, enrichment, registry
from myapply.discovery.matching import assess, evidence_index
from myapply.discovery.profile import load_search
from myapply.discovery.providers import Vacancy
from myapply.discovery.store import Ledger


def evaluate(root, search_path, candidate_path, output):
    profile = load_search(search_path)
    profile.enrichment.mode = "active"
    profile.matching.mode = "shadow"
    evidence = evidence_index(profile, load_yaml(candidate_path, Profile), root=root)
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "snapshot.sqlite3"
        source = (root / ".private/discovery/ledger.sqlite3").resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(source, uri=True)) as src, closing(sqlite3.connect(target)) as dst:
            src.backup(dst)
        ledger = Ledger(target)
        with closing(ledger.db) as db:
            local = enrich_run.execute(ledger, profile)
            unresolved = registry.unresolved(db)
            output.mkdir(mode=0o700, parents=True, exist_ok=True)
            atomic_write(
                output / "unresolved-employers.json", json.dumps(unresolved, ensure_ascii=False, indent=2)
            )
            configs = {k: {"scores": [], "coverage": [], "shortlist": set()} for k in "ABCD"}
            detections = {"original": Counter(), "effective": Counter()}
            board = db.execute("""SELECT count(*), count(DISTINCT j.org), count(DISTINCT o.normalized)
                                  FROM org_jobs j JOIN organizations o ON o.id=j.org
                                  WHERE j.provider='workingstudentjobs'""").fetchone()
            board_ids = {
                row[0] for row in db.execute("SELECT job FROM sources WHERE provider='workingstudentjobs'")
            }
            board_activity = Counter()
            board_improved = 0
            examples = []
            improved = Counter()
            for row in db.execute("SELECT id,status,queue_id,data FROM jobs ORDER BY id"):
                key = row["id"]
                base = Vacancy.model_validate_json(row["data"])
                original = assess(base, profile, evidence)
                merged, info = enrichment.effective(ledger, key, base, profile.enrichment)
                effective = original
                if info:
                    board_improved += key in board_ids
                    improved[info["before"] + " -> " + info["after"]] += 1
                    effective = enrichment.assessment(ledger, key, base, profile, evidence)
                    examples.append(
                        dict(
                            job=key,
                            title=base.title,
                            original=base.description[:400],
                            evidence=info["extracted"]["description"][:600],
                            provenance=effective.get("enrichment"),
                        )
                    )
                feedback = db.execute(
                    "SELECT decision FROM feedback WHERE profile=? AND job=? ORDER BY rowid DESC LIMIT 1",
                    (profile.name, key),
                ).fetchone()
                visible = (
                    not row["queue_id"]
                    and row["status"] not in {"closed", "possibly_closed"}
                    and not (feedback and feedback[0] == "dismiss")
                )
                for label, result, modes in (("original", original, "AB"), ("effective", effective, "CD")):
                    comparison = result["comparison"]
                    if key in board_ids and comparison["activity_fit"]["signals"]:
                        board_activity[label] += 1
                    detections[label].update(
                        competencies=len(comparison["competencies"]),
                        activity=len(comparison["activity_fit"]["signals"]),
                        development=len(comparison["development_fit"]["signals"]),
                    )
                    for mode, scoring in zip(modes, ("legacy", "enhanced")):
                        matched = comparison[scoring]
                        configs[mode]["scores"].append(matched["score"])
                        configs[mode]["coverage"].append(matched["coverage"])
                        if matched["shortlist"] and visible and not result["reasons"]:
                            configs[mode]["shortlist"].add(key)
            changes = {
                a + b: len(configs[a]["shortlist"] ^ configs[b]["shortlist"]) for a, b in ("AC", "BD", "AB")
            }
            for cfg in configs.values():
                cfg.update(
                    scores=round(statistics.mean(cfg["scores"]), 2),
                    coverage=round(statistics.mean(cfg["coverage"]), 2),
                    shortlist=len(cfg["shortlist"]),
                )
            report = dict(
                total=db.execute("SELECT count(*) FROM jobs").fetchone()[0],
                local=local,
                employers=db.execute("SELECT count(*) FROM organizations").fetchone()[0],
                distinct_normalized_names=db.execute(
                    "SELECT count(DISTINCT normalized) FROM organizations"
                ).fetchone()[0],
                known=db.execute("SELECT count(DISTINCT org) FROM org_sites WHERE trusted").fetchone()[0],
                unresolved=len(unresolved),
                improvements=improved,
                detections=detections,
                configurations=configs,
                shortlist_symmetric_difference=changes,
            )
            report["workingstudentjobs"] = dict(
                observations=board[0],
                employers=board[1],
                normalized_names=board[2],
                improved=board_improved,
                with_activity={k: board_activity[k] for k in detections},
            )
            report["examples"] = examples[:10]
            atomic_write(output / "evaluation.json", json.dumps(report, indent=2))
            return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, default=Path.cwd())
    cli.add_argument("--search", type=Path, required=True)
    cli.add_argument("--candidate", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    print(json.dumps(evaluate(args.root, args.search, args.candidate, args.output), indent=2))
