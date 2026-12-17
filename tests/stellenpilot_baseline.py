"""Unmodified keyword scoring functions from Stellenpilot v1.0.0, see THIRD_PARTY_NOTICES.md."""
import re
from functools import lru_cache

# Tools and skills commonly named in data job ads. Used for keyword scoring and gap tags.
VOCAB = [
    "Python", "SQL", "PySpark", "Spark", "Scala", "Java", "dbt", "Airflow", "Dagster", "Prefect",
    "Kafka", "Flink", "Snowflake", "BigQuery", "Redshift", "Databricks", "Delta Lake", "Iceberg",
    "AWS", "Azure", "GCP", "S3", "Glue", "Athena", "Lambda", "Azure Data Factory", "Synapse", "Fabric",
    "Docker", "Kubernetes", "Terraform", "Git", "CI/CD", "Linux", "Pandas", "NumPy", "scikit-learn",
    "TensorFlow", "PyTorch", "Power BI", "Tableau", "Looker", "Excel", "SAP", "PostgreSQL", "MySQL",
    "MongoDB", "NoSQL", "ETL", "ELT", "Data Modeling", "Machine Learning", "Statistics", "A/B Testing",
]
# Tool names that are also ordinary words ("I excel at", "spark interest") match case sensitively.
CASE_SENSITIVE = {"Excel", "Glue", "Fabric", "Spark", "Lambda", "Git", "Looker", "Statistics", "Athena", "Prefect", "Iceberg", "Flink"}
RE_CACHE = {v: re.compile(rf"(?<![\w/]){re.escape(v)}(?![\w/])", 0 if v in CASE_SENSITIVE else re.I) for v in VOCAB}


def is_learning_group(name: str) -> bool:
    """Skill groups named like 'Learning' (or the German 'Lernen') hold skills you are learning, not experience."""
    return "learn" in name.lower() or "lern" in name.lower()


def learning_items(profile: dict) -> list[str]:
    return [i for g, items in (profile.get("skills") or {}).items() if is_learning_group(g) for i in items]


def profile_text(profile: dict, include_learning: bool = True) -> str:
    """The profile as plain text. With include_learning=False it holds only real experience,
    which is what the truth guard and keyword scoring compare against."""
    p = profile.get("person") or {}
    summary = profile.get("summary") or p.get("summary") or ""
    lines = [f"Name: {p.get('name', '')}", f"Location: {p.get('location', '')}",
             f"Languages: {', '.join(p.get('languages') or [])}", f"Summary: {summary}"]
    for group, items in (profile.get("skills") or {}).items():
        if is_learning_group(group):
            if include_learning:
                lines.append(f"Currently learning, no work experience yet: {', '.join(items)}")
        else:
            lines.append(f"Skills, {group}: {', '.join(items)}")
    for e in (profile.get("experience") or []):
        lines.append(f"Experience: {e.get('title')} at {e.get('company')} ({e.get('dates')}): " + " ".join(e.get("bullets") or []))
    for pr in (profile.get("projects") or []):
        lines.append(f"Project: {pr.get('name')}: " + " ".join(pr.get("bullets") or []))
    for ed in (profile.get("education") or []):
        lines.append(f"Education: {ed.get('degree')}, {ed.get('school')} ({ed.get('dates')})")
    return "\n".join(lines)


@lru_cache(maxsize=4096)  # ponytail: bounded by count, not bytes; a few MB of ad text at most
def _mentioned(text: str) -> frozenset[str]:
    """The VOCAB tools a text names. Cached: /api/state rescores the same ads on every refresh."""
    return frozenset(v for v, rx in RE_CACHE.items() if rx.search(text or ""))


def skill_overlap(job: dict, profile: dict) -> tuple[list[str], list[str]]:
    """The tools the ad names that the profile has, and the ones it does not.

    The count decides the keyword score; the lists are shown in the dashboard, so the
    person can see which tools were counted and which ones they are missing.
    """
    have = _mentioned(profile_text(profile, include_learning=False))
    want = _mentioned(job["title"] + "\n" + job["description"])
    return sorted(want & have), sorted(want - have)


def keyword_score(job: dict, profile: dict) -> dict:
    """No-LLM fallback: share of tools named in the ad that the profile also has."""
    overlap, missing = skill_overlap(job, profile)
    # Ads that name few tools give weak evidence, so divide by at least 3.
    base = 35 + int(45 * len(overlap) / max(len(overlap) + len(missing), 3))
    title = job["title"].lower()
    if any(w in title for w in ("werkstudent", "working student", "junior", "student")):
        base += 10
    if any(w in title for w in ("senior", "lead", "principal")):
        base -= 25
    match = max(0, min(100, base))
    return {
        "match": match,
        "fit": "Strong" if match >= 75 else "Possible" if match >= 55 else "Stretch",
        "why": f"Keyword match: {', '.join(overlap) or 'few tools named'}.",
        "gaps": ", ".join(missing[:5]) or "",
        "gap_tags": missing[:4],
        "skills": overlap,
    }
