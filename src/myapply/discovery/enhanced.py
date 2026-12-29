"""Build a parallel assessment, leaving the legacy ranking intact in shadow mode."""

from . import preference_fit, scoring
from .competencies import CREDIT, requirements
from .profile import SignalGroup


def qualification(matches):
    if not matches:
        return None, 0
    credit = {}
    gaps = set()
    for match in matches:
        key = match["competency_id"]
        if match["level"] == "mandatory" and not match["supported"]:
            gaps.add(key)
        value = CREDIT[match["match_type"]]
        if match["review"] and match["match_type"] in {"DIRECT", "EQUIVALENT"}:
            value = 0
        credit[key] = max(value, credit.get(key, 0))
    # One named tool does not demonstrate the whole job. Missing mandatory evidence
    # caps the dimension independently of the count of positive/optional matches.
    coverage = sum(v > 0 for v in credit.values()) / max(3, len(credit))
    value = sum(credit.values()) / max(3, len(credit))
    if gaps:
        value = min(value, -0.4 if len(gaps) == 1 else -0.8)
    return (value if any(credit.values()) or gaps else None), coverage


def compare(result, job, description, skill_text, profile, evidence, raw):
    config = profile.matching
    matches = requirements("\n".join((skill_text, job.experience)), evidence.catalog)
    qual, qual_coverage = qualification(matches)
    tasks, growth = preference_fit.passages(description)
    activity = preference_fit.signals(config.activity, tasks)
    used = {(s["excerpt"], s["term"]) for s in activity["signals"]}
    growth_groups = config.development
    if not growth_groups and profile.preferences.development:
        terms = [term for name in profile.preferences.development for term in profile.aliases(name)]
        growth_groups = {"development": SignalGroup(weight=1, positive=terms)}
    development = preference_fit.signals(growth_groups, growth + list(job.benefits), used=used)
    values = {k: v / scoring.MAX_POINTS[k] if v is not None else None for k, v in raw.items()}
    values.update(qualification=qual, activity_fit=activity["fit"], development=development["fit"])
    conditions = result["support"]["conditions"]
    values["conditions"] = (
        sum(v or 0 for v in conditions.values()) / 5
        if any(v is not None for v in conditions.values())
        else None
    )
    weights = config.weights.model_dump()
    total = sum(weights.values())
    dimensions = {
        k: round(v * weights[k] * 100 / total, 1) if v is not None else None for k, v in values.items()
    }
    fractions = {k: float(v is not None) for k, v in values.items()}
    fractions.update(
        qualification=qual_coverage,
        activity_fit=activity["coverage"],
        conditions=(3 * (conditions["hours"] is not None) + 2 * (conditions["start"] is not None)) / 5,
    )
    fractions["development"] = development["coverage"]
    score = max(-100, min(100, round(sum(v or 0 for v in dimensions.values()), 1)))
    coverage = round(sum(fractions[k] * v for k, v in weights.items()) * 100 / total, 1)
    missing = [m["term"] for m in matches if m["level"] == "mandatory" and not m["supported"]]
    optional = [m["term"] for m in matches if m["level"] == "optional" and m["review"]]
    questions = [f"What level of hands-on experience is needed for {term}?" for term in missing]
    conflicts = [m["term"] for m in matches if "conflicting_excerpt" in m]
    questions.extend(f"Is {term} mandatory or waived?" for term in conflicts)
    if activity["coverage"] < 0.4:
        questions.append("What tasks take up most of a typical week?")
    if any(s["direction"] == "negative" for s in activity["signals"]):
        questions.append("How much time is spent on the potentially conflicting activities?")
    if not development["signals"]:
        questions.append("What learning opportunities or changes in responsibility are expected?")
    legacy = {
        key: result[key]
        for key in (
            "score",
            "coverage",
            "dimensions",
            "eligibility",
            "review",
            "recommendation",
            "shortlist",
        )
    }
    review = sorted(
        (set(legacy["review"]) - {"required_skill_unconfirmed"})
        | ({"required_competency_unconfirmed"} if missing else set())
        | ({"conflicting_competency_requirement"} if conflicts else set())
    )
    eligibility = "ineligible" if result["reasons"] else "uncertain" if review else "eligible"
    enhanced = dict(
        score=score,
        coverage=coverage,
        dimensions=dimensions,
        review=review,
        eligibility=eligibility,
        recommendation=scoring.recommendation(score, eligibility),
        shortlist=eligibility != "ineligible"
        and (profile.include_uncertain or not review)
        and score >= profile.min_score,
    )
    result["comparison"] = dict(
        mode=config.mode,
        legacy=legacy,
        enhanced=enhanced,
        delta=round(score - legacy["score"], 1),
        competencies=matches,
        missing_mandatory=missing,
        unconfirmed_optional=optional,
        activity_fit=activity,
        development_fit=development,
        coverage_by_dimension=fractions,
        questions=questions,
    )
    if config.mode == "enhanced":
        result.update(enhanced)
    return result
