"""Offline, hand-labeled synthetic ads. Run from the repository root."""

import json
import math
import time

from stellenpilot_baseline import keyword_score

from myapply.discovery.matching import assess, priority
from myapply.discovery.profile import Search
from myapply.discovery.providers import Vacancy

SEARCH = Search(
    name="benchmark",
    mandatory=dict(
        employment=["student", "part_time"], max_hours=20, countries=["DE"], professional_years=1
    ),
    preferences=dict(
        hours=16,
        interests=[
            "Optimization",
            "Energy",
            "Decision Science",
            "Machine Learning",
            "Simulation",
            "Operations Research",
        ],
        seniority=["Junior"],
        locations=[dict(city="Essen")],
    ),
    synonyms={
        "Optimization": ["Optimierung", "Energieoptimierung", "mathematische Modellierung"],
        "Energy": ["Stromnetz", "Energiehandel"],
    },
    exploratory=["Automation", "Data Engineering", "Prozessoptimierung"],
    qualifications={"academic": ["Python", "SQL", "Optimization"], "project": ["Machine Learning"]},
)
# title, description, eligibility, human relevance grade (0-3)
CASES = [
    ("Senior Analyst", "Full-time only. SQL, Python and Machine Learning.", "ineligible", 0),
    ("Student Assistant – Decision Science", "Simulation with Python. 16 hours per week.", "eligible", 3),
    (
        "Werkstudent Energieoptimierung",
        "Stromnetz und Optimierung. 15-20 Stunden pro Woche.",
        "eligible",
        3,
    ),
    (
        "Working Student – Applied Machine Learning",
        "Python, SQL. Remote Germany. 20 h/week.",
        "eligible",
        3,
    ),
    (
        "Junior Optimization Engineer – Part-time",
        "16 hours/week. 3 years of professional experience preferred.",
        "eligible",
        3,
    ),
    ("Werkstudent mathematische Modellierung", "Simulation, 18 Wochenstunden.", "eligible", 3),
    (
        "Werkstudent Digitalisierung und Prozessoptimierung",
        "Automation und SQL. 16 Stunden pro Woche.",
        "eligible",
        2,
    ),
    ("Working Student Sales", "Cold calls and phone sales. 20 hours/week.", "eligible", 0),
    (
        "Junior Data Engineering",
        "Part-time. Remote USA only. Python, SQL, Machine Learning. 15 h/week.",
        "ineligible",
        0,
    ),
    ("Junior Developer", "Python SQL Machine Learning. Full time only.", "ineligible", 0),
    (
        "Junior Energy Analyst",
        "Part time, Python. Minimum 4 years of professional experience required. 16 hours/week.",
        "ineligible",
        0,
    ),
    ("Werkstudent Simulation", "Mindestens 30 Stunden pro Woche. Python.", "ineligible", 0),
    ("Dispatch Fellow", "Part time, operations research and scheduling.", "uncertain", 2),
    ("Junior Simulation", "Vollzeit, Teilzeit möglich. 15 Stunden pro Woche.", "uncertain", 2),
    ("Working Student – Optimization", "Remote worldwide, 15 hours per week.", "uncertain", 2),
    ("Werkstudent Energiehandel", "SQL. Idealerweise 2 Jahre Berufserfahrung.", "uncertain", 3),
    ("Junior SEO", "Full time only. Python and SQL.", "ineligible", 0),
    ("Teilzeit im Verkauf", "Flexible Kasse und Warenannahme.", "uncertain", 0),
    ("Werkstudent HR", "SQL und Python im Recruiting. 18 Stunden pro Woche.", "eligible", 0),
    ("Associate", "Plan routes and allocate trucks using integer programming.", "uncertain", 2),
    ("Intern Marketing", "Assist with events.", "uncertain", 0),
    (
        "Junior Simulation",
        "Teilzeit. Mindestens 5 Jahre Berufserfahrung. 18 Wochenstunden.",
        "ineligible",
        0,
    ),
    ("Analyst", "Remote, must be based in Canada. Energy.", "ineligible", 0),
    ("Werkstudent Data Engineering", "Python, SQL, 15-20 Stunden pro Woche.", "eligible", 2),
]


def vacancy(i):
    title, desc, *_ = CASES[i]
    return Vacancy(external_id=str(i), title=title, description=desc, url=f"https://example.org/{i}")


def metrics(scores, picks, *, order=None):
    grades = [x[-1] for x in CASES]
    positives = sum(bool(g) for g in grades)
    tp = sum(p and g > 0 for p, g in zip(picks, grades))
    ranked = order if order is not None else sorted(range(len(scores)), key=lambda i: -scores[i])
    ordered = [grades[i] for i in ranked]

    def dcg(values):
        return sum((2**g - 1) / math.log2(i + 2) for i, g in enumerate(values[:10]))

    return dict(
        precision=tp / max(1, sum(picks)),
        recall=tp / positives,
        false_rejection=1 - tp / positives,
        false_acceptance=(sum(picks) - tp) / (len(grades) - positives),
        p5=sum(x > 0 for x in ordered[:5]) / 5,
        p10=sum(x > 0 for x in ordered[:10]) / 10,
        ndcg10=dcg(ordered) / dcg(sorted(grades, reverse=True)),
        misses=[i for i, g in enumerate(grades) if g and not picks[i]],
        false_positives=[i for i, g in enumerate(grades) if not g and picks[i]],
    )


def benchmark():
    jobs = [vacancy(i) for i in range(len(CASES))]
    t = time.perf_counter()
    baseline = [keyword_score(j.model_dump(), {"skills": SEARCH.qualifications})["match"] for j in jobs]
    middle = time.perf_counter()
    results = [assess(j, SEARCH) for j in jobs]
    end = time.perf_counter()
    ranked = sorted(range(len(results)), key=lambda i: priority(results[i]))
    current = metrics([r["score"] for r in results], [r["shortlist"] for r in results], order=ranked)
    truth = [x[2] for x in CASES]
    predicted = [r["eligibility"] for r in results]
    matched = [a for a, b in zip(truth, predicted) if a == b]
    current.update(
        accuracy=len(matched) / len(truth),
        uncertainty_recall=matched.count("uncertain") / truth.count("uncertain"),
        uncertainty_precision=matched.count("uncertain") / max(1, predicted.count("uncertain")),
    )
    return dict(
        n=len(jobs),
        original70=metrics(baseline, [s >= 70 for s in baseline]),
        original55=metrics(baseline, [s >= 55 for s in baseline]),
        myapply=current,
        threshold=SEARCH.min_score,
        milliseconds=[round(1000 * (x - y), 2) for x, y in ((middle, t), (end, middle))],
        ai_calls=0,
        ai_cost=0,
    )


if __name__ == "__main__":
    print(json.dumps(benchmark(), indent=2))
