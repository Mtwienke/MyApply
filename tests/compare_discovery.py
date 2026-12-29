"""Read-only, deterministic historical comparison. No provider, cache or drafting calls."""

import argparse
import json
import sqlite3
import statistics
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

from myapply.data import Profile, load_yaml
from myapply.discovery.enrichment import assessment
from myapply.discovery.matching import evidence_index, priority
from myapply.discovery.profile import load_search
from myapply.discovery.providers import Vacancy
from myapply.discovery.store import Ledger


def describe(values):
    return {
        k: round(v, 2)
        for k, v in (
            ("min", min(values)),
            ("median", statistics.median(values)),
            ("mean", statistics.mean(values)),
            ("max", max(values)),
        )
    }


def compare(root, search_path, candidate_path, size):
    profile = load_search(search_path)
    candidate = load_yaml(candidate_path, Profile)
    groups = {}
    with closing(
        sqlite3.connect(
            (root / ".private/discovery/ledger.sqlite3").resolve().as_uri() + "?mode=ro", uri=True
        )
    ) as db:
        rows = db.execute(
            """SELECT j.id, min(h.provider), j.data FROM jobs j JOIN hits h ON h.job=j.id
                             JOIN runs r ON r.id=h.run WHERE r.profile=? GROUP BY j.id ORDER BY j.id""",
            (profile.name,),
        )
        for key, source, data in rows:
            group = "employer" if ":" in source else source
            groups.setdefault(group, []).append((key, data))
        latest = db.execute(
            """SELECT j.id, j.data FROM jobs j JOIN hits h ON h.job=j.id
                               WHERE h.provider='workingstudentjobs' AND h.run=(
                                 SELECT r.id FROM runs r JOIN hits x ON x.run=r.id
                                 WHERE r.profile=? AND x.provider='workingstudentjobs'
                                 ORDER BY r.started DESC LIMIT 1)
                               ORDER BY j.id LIMIT ?""",
            (profile.name, size * 2 // 5),
        ).fetchall()
    # Include the target student inventory as well as a cross-source background sample.
    sample = list(latest)
    selected = {k for k, _ in latest}
    for i in range(max(map(len, groups.values()), default=0)):
        sample.extend(
            group[i] for group in groups.values() if i < len(group) and group[i][0] not in selected
        )
        if len(sample) >= size:
            break
    jobs = {k: Vacancy.model_validate_json(data) for k, data in sample[:size]}
    if not jobs:
        raise ValueError("No historical vacancies for this search")
    timings, results, ranks = {}, {}, {}
    for mode in ("legacy", "enhanced"):
        profile.matching.mode = mode
        start = time.perf_counter()
        evidence = evidence_index(profile, candidate, root=root)
        ledger = Ledger(root / ".private/discovery/ledger.sqlite3", read_only=True)
        with closing(ledger.db):
            results[mode] = {k: assessment(ledger, k, j, profile, evidence) for k, j in jobs.items()}
        timings[mode] = round(time.perf_counter() - start, 3)
        ranks[mode] = sorted(
            jobs,
            key=lambda k: (
                *priority(results[mode][k]),
                jobs[k].title.casefold(),
                jobs[k].company.casefold(),
                k,
            ),
        )
    old, new = results.values()
    before, after = ranks.values()
    shifts = sorted(((before.index(k) - i, k) for i, k in enumerate(after)), reverse=True)

    def example(pair):
        diff, key = pair
        return dict(
            id=key,
            title=jobs[key].title,
            places=diff,
            legacy=old[key]["score"],
            enhanced=new[key]["score"],
            eligibility=new[key]["eligibility"],
            dimensions=new[key]["dimensions"],
        )

    return dict(
        n=len(jobs),
        eligibility=dict(Counter(r["eligibility"] for r in old.values())),
        scores={m: describe([r["score"] for r in rows.values()]) for m, rows in results.items()},
        coverage={m: describe([r["coverage"] for r in rows.values()]) for m, rows in results.items()},
        seconds=timings,
        legacy_shortlisted=sum(x["shortlist"] for x in old.values()),
        enhanced_shortlisted=sum(x["shortlist"] for x in new.values()),
        changed_hard_failures=sum(bool(old[k]["reasons"]) != bool(new[k]["reasons"]) for k in jobs),
        delta=describe([new[k]["score"] - old[k]["score"] for k in jobs]),
        top20_overlap=len(set(before[:20]) & set(after[:20])),
        entering=[k for k in after[:20] if k not in before[:20]],
        leaving=[k for k in before[:20] if k not in after[:20]],
        strongest_up=list(map(example, shifts[:3])),
        strongest_down=list(map(example, shifts[-3:])),
        activity_observed=sum(bool(x["comparison"]["activity_fit"]["signals"]) for x in new.values()),
        qualification_observed=sum(bool(x["comparison"]["competencies"]) for x in new.values()),
        growth_observed=sum(bool(x["comparison"]["development_fit"]["signals"]) for x in new.values()),
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, default=Path.cwd())
    cli.add_argument("--search", type=Path, required=True)
    cli.add_argument("--candidate", type=Path, required=True)
    cli.add_argument("--size", type=int, default=100)
    args = cli.parse_args()
    print(
        json.dumps(compare(args.root, args.search, args.candidate, args.size), indent=2, ensure_ascii=False)
    )
