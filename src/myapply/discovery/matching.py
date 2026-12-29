"""Conservative bilingual screening. No model output can lift a hard constraint."""

import re
from datetime import date
from pathlib import Path

from . import scoring
from .competencies import EvidenceIndex, prepare
from .enhanced import compare
from .location import location_fit
from .scoring import has, mentions
from .stellenpilot.text import strip_html
from .store import digest

VERSION = "signed-points-3+competencies-1"
WORKING = r"\b(?:werkstud(?:ent|ierend)\w*|working[ _-]?students?)\b"
ASSISTANT = r"\b(?:student[ _-]assistant\w*|studentische\w* hilfskr(?:aft|äfte)|hiwi\w*|shk)\b"
STUDENT = WORKING + "|" + ASSISTANT
PART = r"\b(?:teilzeit\w*|part[ _-]?time)\b"
FULL = r"\b(?:vollzeit\w*|full[ _-]?time|voll- (?:oder|und) teilzeit|full-? (?:or|and) part[ -]?time)\b"
INTERN = r"\b(?:intern(?:ship)?|praktikum|praktikant\w*)\b"
THESIS = r"\b(?:(?:abschluss|master|bachelor|diplom)[ -]?arbeit\w*|thesis)\b"
ROLE_TYPES = (
    ("working_student", "student", WORKING),
    ("student_assistant", "student", ASSISTANT),
    ("thesis", "thesis", THESIS),
    ("internship", "internship", INTERN),
)
PREFERRED = r"preferred|ideally|idealerweise|optional|von vorteil|wünschenswert|a plus|nice to have"
REQUIRED = (
    r"required|must|mandatory|at least|minimum|mindestens|erforderlich|vorausgesetzt|"
    r"verbindliche voraussetzung|zwingend|benötig"
)
HOURS = (
    r"(?<![\d.,])(\d{1,2})(?:\s*(?:-|–|bis|to)\s*(\d{1,2}))?\]?\s*"
    r"(?:wochenstunden|hours?|hrs?|stunden|std\.?|h)\s*(?:/|pro |per |a )?(?:week|woche|wk)?\b"
)
YEARS = r"(\d{1,2})\+?\s*(?:years?|jahre?n?)\s*(?:of\s+)?(professional experience|experience|berufserfahrung|erfahrung)"
LANGUAGES = {
    "German": "German|Deutsch",
    "English": "English|Englisch",
    "French": "French|Französisch",
    "Spanish": "Spanish|Spanisch",
}
MONTHS = (
    "januar|january",
    "februar|february",
    "märz|march",
    "april",
    "mai|may",
    "juni|june",
    "juli|july",
    "august",
    "september",
    "oktober|october",
    "november",
    "dezember|december",
)


def start_date(line):
    if not has(r"start|beginn|eintritt|\bab\b|\bfrom\b", line):
        return None
    try:
        if iso := re.search(r"\b\d{4}-\d\d-\d\d\b", line):
            return date.fromisoformat(iso[0])
        if numeric := re.search(r"\b(\d\d?)\.(\d\d?)\.(\d{4})\b", line):
            return date(int(numeric[3]), int(numeric[2]), int(numeric[1]))
        for month, names in enumerate(MONTHS, 1):
            if named := re.search(
                r"\b(?:(\d\d?)\.?\s+)?(?:" + names + r")\s+(\d{4})\b", line, re.IGNORECASE
            ):
                return date(int(named[2]), month, int(named[1] or 1))
    except ValueError:
        return None
    return None


def weekly_range(value):
    """Keep unknown bounds open instead of treating a minimum as fixed hours."""
    number = r"(\d{1,2}(?:\.\d+)?)"
    if match := re.fullmatch(r"<=" + number, value):
        return None, float(match[1])
    if match := re.fullmatch(number + r"\+", value):
        return float(match[1]), None
    if match := re.fullmatch(number + r"(?:\s*[-–]\s*" + number + r")?", value):
        return float(match[1]), float(match[2] or match[1])
    return None


def evidence_index(profile, candidate=None, *, root=None):
    evidence = EvidenceIndex()
    for kind, terms in profile.qualifications.items():
        for i, term in enumerate(terms):
            evidence[f"search.{kind}.{i}"] = (kind, term)
    if candidate is not None:
        if not candidate.verified:
            raise ValueError("Verify the career profile before matching.")
        kinds = {
            "roles": "professional",
            "education": "academic",
            "projects": "project",
            "skills": "transferable",
            "engagement": "transferable",
        }
        for key, fact in candidate.evidence(application_only=True).items():
            if fact["section"] in kinds:
                evidence[key] = (kinds[fact["section"]], fact["text"])
    if profile.matching.mode != "legacy":
        prepare(evidence, profile, candidate, root or Path.cwd())
    return evidence


def positive_match(pattern, text):
    for found in re.finditer(pattern, text, re.IGNORECASE):
        if not has(r"(?:no|not|kein\w*)\s*$", text[max(0, found.start() - 12) : found.start()]):
            return found
    return None


def role_sources(job, description):
    yield from (job.title, job.employment, job.seniority)
    for line in description.splitlines():
        if has(r"experience as|erfahrung als|internally|\bintern\b", line):
            continue
        if has(
            r"^(?:" + STUDENT + r"|internship|praktikum|masterarbeit|bachelorarbeit)|"
            r"\b(?:suchen|gesucht|einstellung als|hiring|looking for|join us as|position as|as a |als )",
            line,
        ):
            yield line


def employment(job, description, text, note):
    denied = has(r"teilzeit (?:ist )?nicht möglich|part.time (?:is )?not (?:available|possible)", text)
    types = set()
    for kind, pattern in (("part_time", PART), ("full_time", FULL)):
        if denied and kind == "part_time":
            continue
        if found := positive_match(pattern, text):
            types.add(kind)
            note("employment", kind, found[0])
    # A specific title overrides a coarse board tag. Benefits, prior experience
    # and references to other team members are not offers of student employment.
    for source in role_sources(job, description):
        for kind, group, pattern in ROLE_TYPES:
            if found := positive_match(pattern, source):
                types.add(group)
                note("employment", group, found[0])
                return kind, types, denied
    kind = None
    if "part_time" in types:
        possible = has(
            r"(?:teilzeit|part[ _-]?time) (?:ist |is )?(?:auch |also )?(?:möglich|possible|"
            r"optional|negotiable|nach absprache)",
            text,
        )
        kind = "part_time_possible" if possible or "full_time" in types else "part_time"
    elif "full_time" in types:
        kind = "full_time"
    return kind, types, denied


def assess(job, profile, evidence=None):
    m, p = profile.mandatory, profile.preferences
    description = (
        strip_html(job.description) if has(r"</(?:p|li|div|span)>", job.description) else job.description
    )
    text = f"{job.title}\n{description}\n{job.employment}\n{job.seniority}\n{job.mode}\n{job.hours}\n{job.experience}"
    requirements, reject, review = [], [], []

    def note(field, value, quote, level="unspecified", confidence="high"):
        requirements.append(
            {
                "field": field,
                "value": value,
                "quote": quote,
                "source": job.url,
                "level": level,
                "confidence": confidence,
            }
        )

    def hits(terms):
        return [alias for term in terms for alias in profile.aliases(term) if mentions(text, alias)]

    kind, types, denied_part_time = employment(job, description, text, note)
    full_only = denied_part_time or has(
        r"(?:only|nur|ausschließlich)\s+(?:in )?"
        + FULL
        + "|"
        + FULL
        + r"\s*(?:only|zwingend)|no part.time|keine teilzeit",
        text,
    )
    if m.employment and "full_time" not in m.employment and "full_time" in types and full_only:
        reject.append("full_time_only")
    elif m.employment and not types.intersection(m.employment):
        if types and job.employment and not has(PART + "|" + STUDENT, text) and has(FULL, job.employment):
            reject.append("structured_full_time")
        else:
            review.append("employment_unspecified_or_incompatible")
    if "full_time" in types and len(types) > 1:
        review.append("mixed_employment")
    position = f"{job.title}\n{job.seniority}\n{job.employment}"
    seniority = re.search(
        STUDENT + r"|\b(?:junior|senior|lead|principal|entry.level|berufseinsteiger\w*|"
        r"berufserfahren\w*|experienced|teamleitung)\b",
        position,
        re.IGNORECASE,
    )
    if not seniority and "student" in types:
        seniority = re.search(STUDENT, text, re.IGNORECASE)
    if seniority:
        note("seniority", seniority[0], seniority[0])
        if (
            has("senior|lead|principal|berufserfahren|experienced|teamleitung", seniority[0])
            and p.seniority
            and not any(mentions(position, term) for term in p.seniority)
        ):
            review.append("seniority_mismatch")
    elif p.seniority or m.employment:
        review.append("seniority_unknown")

    hours = []
    if bounds := weekly_range(job.hours):
        note("hours", list(bounds), job.hours, "mandatory")
        if None not in bounds and bounds[0] > bounds[1]:
            review.append("conflicting_hours")
        else:
            hours.append(bounds)
    place, location_fit_reason, countries = location_fit(job, profile, text, note, reject, review)
    when = None
    required_lines = []
    for line in re.split(r"[\n;!?]|(?<!\d)(?<!Std)\.(?:\s+|$)", text + "\n" + job.location):
        if not line.strip():
            continue
        preferred = has(PREFERRED, line)
        required = has(REQUIRED, line)
        level = "preferred" if preferred else "mandatory" if required else "unspecified"
        if level == "mandatory":
            required_lines.append(line)
        for h in re.finditer(HOURS, line, re.IGNORECASE):
            if has("per day|pro tag|per month|pro monat|urlaub|training|response time", line):
                continue
            low, high = int(h[1]), int(h[2] or h[1])
            upper = has("up to|bis zu|maximal", line[: h.start()])
            weekly = has("week|woche|/wk", line) or bool(job.hours and line == job.hours)
            minimum = 0 if upper else low
            note(
                "hours",
                [minimum, high],
                line,
                "preferred" if preferred else "mandatory" if weekly else level,
                "high" if weekly else "medium",
            )
            if weekly and not preferred:
                if low > high:
                    review.append("conflicting_hours")
                else:
                    hours.append((minimum, high))
        for exp in re.finditer(YEARS, line, re.IGNORECASE):
            years = int(exp[1])
            professional = has("professional|berufs", exp[2])
            note("professional_years" if professional else "experience_years", years, line, level)
            if not preferred and (m.professional_years is None or years > m.professional_years):
                if professional and required and m.professional_years is not None:
                    reject.append("professional_experience")
                else:
                    review.append("experience_unclear")
        for lang, names in LANGUAGES.items():
            if has(r"\b(?:" + names + r")\b", line):
                note("language", lang, line, level)
                if (
                    m.languages
                    and required
                    and not preferred
                    and not any(has(names, x) for x in m.languages)
                ):
                    review.append("language_requirement")
        if parsed := start_date(line):
            when = parsed
            note("start", when.isoformat(), line, level)
            if m.earliest_start and when < m.earliest_start:
                (reject if required and not preferred else review).append("early_start")

    start = when.isoformat() if when else None
    if job.start and not when:
        # A month or ASAP is not a mandatory first-of-month start date.
        if job.start == "asap":
            start = job.start
            if m.earliest_start:
                review.append("start_asap")
        else:
            monthly = bool(re.fullmatch(r"\d{4}-\d\d", job.start))
            try:
                when = date.fromisoformat(job.start + ("-01" if monthly else ""))
                start = job.start
                if m.earliest_start and when < m.earliest_start:
                    review.append("early_start")
            except ValueError:
                review.append("start_unclear")
        if start:
            note("start", start, job.start)

    if m.max_hours:
        if not hours:
            review.append("hours_unknown")
        elif all(low is not None and low > m.max_hours for low, _ in hours):
            mixed = len(types) > 1 and "full_time" in types
            mandatory = job.hours or any(has(HOURS, line) for line in required_lines)
            (review if mixed and not mandatory else reject).append("hours_above_maximum")
        elif any(low is not None and low > m.max_hours for low, _ in hours):
            review.append("conflicting_hours")
    for term in m.exclude:
        if matches := hits([term]):
            reject.append("excluded:" + term)
            note("excluded", term, matches[0], "mandatory")
    for term in m.required_terms:
        if not hits([term]):
            review.append("missing_evidence:" + term)

    tasks, skill_text = scoring.role_text(job, description)
    interests, domains = scoring.interests(tasks, profile)
    if evidence is None:
        evidence = evidence_index(profile)
    study = scoring.study_match(job.study_fields, profile, evidence)
    transferable = scoring.transferable_matches(tasks, profile, evidence)
    qual, skills, missing = scoring.qualify(
        skill_text, profile, evidence, required_lines, reject + review, study, transferable
    )
    if missing:
        review.append("required_skill_unconfirmed")
    growth, opportunities = scoring.development(description, profile, job.benefits)
    conditions = scoring.conditions(hours, when, profile)
    raw = dict(
        employment=scoring.employment_points(kind, types, profile),
        interests=interests,
        qualification=qual,
        location=place,
        development=growth,
    )
    dimensions, score, coverage = scoring.totals(profile.weights, conditions, **raw)
    eligibility = "ineligible" if reject else "uncertain" if review else "eligible"
    result = {
        "eligibility": eligibility,
        "reasons": sorted(set(reject)),
        "review": sorted(set(review)),
        "requirements": requirements,
        "qualification": skills,
        "dimensions": dimensions,
        "score": score,
        "coverage": coverage,
        "recommendation": scoring.recommendation(score, eligibility),
        "support": {
            "employment": kind,
            "interests": domains,
            "development": opportunities,
            "conditions": conditions,
            "missing_required": missing,
            "location": job.location,
            "location_fit": location_fit_reason,
            "countries": sorted(countries),
            "study_field": next(iter(study), None),
            "transferable": transferable,
            "matched_skills": [skill for skill, refs in skills.items() if refs and skill not in study],
            "unconfirmed_skills": [
                skill for skill, refs in skills.items() if not refs and skill not in missing
            ],
            "hours": [list(pair) for pair in dict.fromkeys(hours)],
            "start": start,
        },
        "shortlist": not reject
        and (profile.include_uncertain or not review)
        and score >= profile.min_score,
    }
    if profile.matching.mode != "legacy":
        if getattr(evidence, "catalog", None) is None:
            evidence = evidence_index(profile)
        return compare(result, job, description, skill_text.partition("\n")[2], profile, evidence, raw)
    return result


def evaluate(ledger, job, profile, evidence):
    key = digest(
        VERSION, job.model_dump(), profile.model_dump(), evidence, getattr(evidence, "fingerprint", None)
    )
    return ledger.cached(key, lambda: assess(job, profile, evidence))


def priority(result):
    """Keep hard failures last, then rank by points and use evidence to resolve ties."""
    return (
        result["eligibility"] == "ineligible",
        -result["score"],
        -result["coverage"],
        len(result["review"]),
    )
