"""Signed discovery points. None means unobserved, distinct from an observed neutral fit."""

import re

from ..skills import SKILLS
from .profile import Weights

MAX_POINTS = Weights().model_dump()
STUDENT_POINTS = {
    "working_student": 40,
    "student_assistant": 20,
    "part_time": 0,
    "part_time_possible": -10,
    "internship": -20,
    "thesis": -20,
    "full_time": -40,
}


def has(pattern, text):
    return bool(re.search(pattern, text, re.IGNORECASE))


def mentions(text, term):
    return has(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text)


def employment_points(kind, types, profile):
    desired = profile.mandatory.employment
    if kind in profile.employment_points:
        return profile.employment_points[kind]
    if not desired or not kind:
        return None
    if "student" in desired:
        return STUDENT_POINTS[kind]
    return 40 if types.intersection(desired) else -40


def role_text(job, description):
    """Keep responsibilities separate from qualifications, company and benefits sections."""
    tasks, skills = [], []
    section = "tasks"
    found_tasks = False
    for line in description.splitlines():
        line = line.strip(" \t•*-")
        if has(
            r"^(?:(?:deine?|ihre|your|the|our)\s+)?(?:aufgaben|tätigkeiten|responsibilities|"
            r"mission|what you.ll do|what you will do|was dich erwartet|das machst du|"
            r"das erwartet dich|dein aufgabengebiet|role\b|dabei übernimmst du)",
            line,
        ):
            if not found_tasks:
                # Company introductions before a task heading have no bearing on the work.
                tasks.clear()
                if section == "tasks":
                    skills.clear()
                found_tasks = True
            section = "tasks"
        elif has(
            r"^(?:(?:dein|ihr|your|the)\s+)?(?:profil|qualifikation|qualifications|requirements|"
            r"anforderungen|das bringst du|what you bring|what we.re looking for|nice.to.have)",
            line,
        ):
            section = "skills"
        elif has(
            r"^(?:about (?:us|the (?:team|company))|who we are|we are\b|über uns|wir sind\b|"
            r"zum unternehmen|was wir (?:dir |ihnen )?bieten|das bieten wir|wir bieten|"
            r"why join|what we offer|benefits|deine vorteile|equal opportunity|find jobs in|"
            r"(?:data )?privacy (?:notice|policy|statement)|data protection (?:notice|policy)|"
            r"datenschutzhinweise|informationen zum datenschutz)",
            line,
        ):
            section = "other"
        if section == "tasks":
            tasks.append(line)
        if section != "other":
            skills.append(line)
    return "\n".join([job.title, *tasks]), "\n".join([job.title, *skills])


def interests(text, profile):
    p = profile.preferences
    tiers = {
        **dict.fromkeys(p.industries + profile.keywords, 5),
        **dict.fromkeys(profile.exploratory, 10),
        **dict.fromkeys(p.interests, 25),
        **profile.interest_points,
    }
    hits = {
        alias: value
        for term, value in tiers.items()
        for alias in profile.aliases(term)
        if mentions(text, alias)
    }
    if not hits:
        return None, []
    # A specific mismatch outweighs incidental tools/industry, but a core task takes precedence.
    best, worst = max(hits.values()), min(hits.values())
    score = worst if worst < 0 and best <= 10 else best
    return score, [term for term, value in hits.items() if value == score]


def study_match(fields, profile, evidence):
    """Alternative degree subjects can establish at most one academic match."""
    offered = {field.replace("_", " ").casefold() for field in fields}
    if offered:
        for term in [*profile.skill_terms, *profile.qualifications.get("academic", [])]:
            aliases = profile.aliases(term)
            if not any(alias.casefold() in offered for alias in aliases):
                continue
            links = [
                {"id": ref, "kind": kind}
                for ref, (kind, fact) in evidence.items()
                if kind == "academic" and any(mentions(fact, alias) for alias in aliases)
            ]
            if links:
                return {term: links}
    return {}


def transferable_matches(tasks, profile, evidence):
    """An adjacent experience can strengthen fit without satisfying a required skill."""
    matches = {}
    for label, rule in profile.transferable.items():
        if not any(mentions(tasks, alias) for term in rule.roles for alias in profile.aliases(term)):
            continue
        links = [
            {"id": ref, "kind": kind}
            for ref, (kind, fact) in evidence.items()
            if kind not in {"learning", "theoretical"}
            and any(mentions(fact, word) for word in rule.evidence)
        ]
        if links:
            matches[label] = links
    return matches


def qualify(text, profile, evidence, required_lines, issues, study, transferable):
    terms = [
        *SKILLS,
        *profile.skill_terms,
        *(t for group in profile.qualifications.values() for t in group),
    ]
    result, missing = dict(study), []
    for skill in dict.fromkeys(terms):
        aliases = profile.aliases(skill)
        required = any(mentions(line, alias) for line in required_lines for alias in aliases)
        if not required and not any(mentions(text, alias) for alias in aliases):
            continue
        links = [
            {"id": ref, "kind": kind}
            for ref, (kind, fact) in evidence.items()
            if any(mentions(fact, alias) for alias in aliases)
        ]
        result[skill] = links
        if evidence and not links and required:
            missing.append(skill)
    if "professional_experience" in issues or len(missing) > 1:
        points = -15
    elif missing or "seniority_mismatch" in issues:
        points = -10
    elif not (result or transferable) or not evidence:
        points = None
    else:
        # A lone tool is limited evidence. Avoid treating a long list of unverified
        # optional technologies as proof that the applicant is unqualified.
        credit = {"learning": 0.35, "theoretical": 0.6, "transferable": 0.8}
        matched = sum(max((credit.get(x["kind"], 1) for x in refs), default=0) for refs in result.values())
        # All adjacent experience together is worth at most one transferable skill.
        matched += 0.8 * bool(transferable)
        fraction = matched / (len(result) + bool(transferable))
        if matched >= 2.5 and fraction >= 0.8:
            points = 15
        elif matched >= 1.5 and fraction >= 0.5:
            points = 10
        else:
            points = 5 if matched else None
    return points, result, missing


def development(text, profile, benefits=()):
    terms = profile.preferences.development
    if not terms:
        return None, []
    negative = re.search(
        r"\b(?:keine? (?:übernahme\w*|weiterbildung\w*)|no (?:prospect of |"
        r"opportunity for )?(?:extension|progression|career development))\b",
        text,
        re.IGNORECASE,
    )
    if negative:
        return -5, [negative[0]]
    labels = ["mentoring" if b == "mentor" else b.replace("_", " ") for b in benefits]
    text = "\n".join([text, *labels])
    hits = [alias for term in terms for alias in profile.aliases(term) if mentions(text, alias)]
    if not hits:
        return None, []
    strong = any(
        has(r"übernahme|thesis|arbeit\b|festanstellung|permanent position|career development", t)
        for t in hits
    )
    return 5 if strong else 2, hits


def conditions(hours, when, profile):
    m, p = profile.mandatory, profile.preferences
    hours_fit = start_fit = None
    if hours and (p.hours or m.max_hours):
        minimum, maximum = p.hours or 0, m.max_hours or p.hours
        overlap = any(
            (low is None or low <= maximum) and (high is None or high >= minimum) for low, high in hours
        )
        hours_fit = 3 if overlap else -3
    if when and p.start:
        start_fit = 2 if (when.year, when.month) == (p.start.year, p.start.month) else -2
    return {"hours": hours_fit, "start": start_fit}


def totals(weights, conditions, **values):
    """Scale against the complete configured budget, even with sparse postings."""
    observed = sum(limit for key, limit in (("hours", 3), ("start", 2)) if conditions[key] is not None)
    values["conditions"] = sum(v or 0 for v in conditions.values()) if observed else None
    budget = weights.model_dump()
    total = sum(budget.values())
    dimensions = {}
    coverage = 0
    for key, weight in budget.items():
        value = values[key]
        if value is None:
            dimensions[key] = None
            continue
        coverage += weight * (observed / 5 if key == "conditions" else 1)
        dimensions[key] = round(100 * weight / total * value / MAX_POINTS[key], 1)
    score = round(sum(value or 0 for value in dimensions.values()), 1)
    return dimensions, max(-100, min(100, score)), round(100 * coverage / total, 1)


def recommendation(score, eligibility):
    if eligibility == "ineligible":
        return "excluded"
    for threshold, label in (
        (80, "excellent"),
        (60, "strong"),
        (40, "worth_reviewing"),
        (20, "exploratory"),
    ):
        if score >= threshold:
            return label
    return "low"
