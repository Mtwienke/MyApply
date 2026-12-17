"""Conservative bilingual screening. No model output can lift a hard constraint."""
import math
import re
from datetime import date

from ..skills import SKILLS
from .store import digest

VERSION = "rules-3"
STUDENT = r"\b(?:werkstudent\w*|working[ _-]?student\w*|student assistant|studentische\w* hilfskraft)\b"
PART = r"\b(?:teilzeit\w*|part[ _-]?time)\b"
FULL = r"\b(?:vollzeit\w*|full[ _-]?time)\b"
INTERN = r"\b(?:internship|praktikum)\b"
PREFERRED = r"preferred|ideally|idealerweise|optional|von vorteil|wünschenswert|a plus|nice to have"
REQUIRED = r"required|must|mandatory|at least|minimum|mindestens|erforderlich|vorausgesetzt|zwingend|benötig"
HOURS = (r"(?<![\d.,])(\d{1,2})(?:\s*(?:-|–|bis|to)\s*(\d{1,2}))?\s*"
         r"(?:wochenstunden|hours?|hrs?|stunden|std\.?|h)\s*(?:/|pro |per |a )?(?:week|woche|wk)?\b")
YEARS = r"(\d{1,2})\+?\s*(?:years?|jahre?n?)\s*(?:of\s+)?(professional experience|experience|berufserfahrung|erfahrung)"
COUNTRIES = {"DE": "Germany|Deutschland", "AT": "Austria|Österreich", "CH": "Switzerland|Schweiz",
             "US": "USA|United States|U[.]S[.]", "GB": "United Kingdom|UK", "FR": "France|Frankreich",
             "NL": "Netherlands|Niederlande", "CA": "Canada|Kanada", "IN": "India|Indien",
             "ES": "Spain|Spanien", "PL": "Poland|Polen"}
LANGUAGES = {"German": "German|Deutsch", "English": "English|Englisch", "French": "French|Französisch",
             "Spanish": "Spanish|Spanisch"}


def has(pattern, text):
    return bool(re.search(pattern, text, re.I))


def mentions(text, term):
    return has(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text)


def evidence_index(profile, candidate=None):
    evidence = {}
    for kind, terms in profile.qualifications.items():
        for i, term in enumerate(terms):
            evidence[f"search.{kind}.{i}"] = (kind, term)
    if candidate is not None:
        if not candidate.verified:
            raise ValueError("Verify the career profile before matching.")
        kinds = {"roles": "professional", "education": "academic", "projects": "project",
                 "skills": "transferable", "engagement": "transferable"}
        for key, fact in candidate.evidence(application_only=True).items():
            if fact["section"] in kinds:
                evidence[key] = (kinds[fact["section"]], fact["text"])
    return evidence


def qualify(text, profile, evidence):
    skills = dict.fromkeys([*SKILLS, *(t for group in profile.qualifications.values() for t in group)])
    result = {}
    for skill in skills:
        if not mentions(text, skill):
            continue
        links = [{"id": ref, "kind": kind} for ref, (kind, fact) in evidence.items()
                 if any(mentions(fact, alias) for alias in profile.aliases(skill))]
        result[skill] = links
    if not result or not evidence:
        return None, result
    credit = {"learning": .35, "theoretical": .6, "transferable": .8}
    score = sum(max((credit.get(x["kind"], 1) for x in refs), default=0) for refs in result.values())
    return round(100 * score / len(result)), result


def distance_km(place, job):
    points = place.latitude, place.longitude, job.latitude, job.longitude
    if None in points:
        return None
    a, b, x, y = map(math.radians, points)
    h = math.sin((x - a) / 2)**2 + math.cos(a) * math.cos(x) * math.sin((y - b) / 2)**2
    return 12742 * math.asin(min(1, math.sqrt(h)))


def assess(job, profile, evidence=None):
    m, p = profile.mandatory, profile.preferences
    text = "\n".join((job.title, job.description, job.employment, job.seniority,
                      job.mode, job.hours, job.experience))
    requirements, reject, review = [], [], []

    def note(field, value, quote, level="unspecified", confidence="high"):
        requirements.append(dict(field=field, value=value, quote=quote, source=job.url,
                                 level=level, confidence=confidence))

    def hits(terms):
        return [alias for term in terms for alias in profile.aliases(term) if mentions(text, alias)]

    types = set()
    denied_part_time = has(r"teilzeit (?:ist )?nicht möglich|part.time (?:is )?not (?:available|possible)", text)
    for kind, pattern in (("student", STUDENT), ("part_time", PART), ("full_time", FULL), ("internship", INTERN)):
        for found in re.finditer(pattern, text, re.I):
            before = text[max(0, found.start()-10):found.start()]
            if has(r"(?:no|not|kein\w*)\s*$", before):
                continue
            if kind == "part_time" and denied_part_time:
                continue
            types.add(kind)
            note("employment", kind, found[0])
            break
    if m.employment and not types.intersection(m.employment):
        if "full_time" in types and (denied_part_time or has(r"(?:only|nur|ausschließlich)\s+(?:in )?" + FULL + "|" + FULL +
                                        r"\s*(?:only|zwingend)|no part.time|keine teilzeit", text)):
            reject.append("full_time_only")
        elif types and job.employment and not has(PART + "|" + STUDENT, text) and has(FULL, job.employment):
            reject.append("structured_full_time")
        else:
            review.append("employment_unspecified_or_incompatible")
    if "full_time" in types and len(types) > 1:
        review.append("mixed_employment")
    seniority = re.search(STUDENT + r"|\b(?:junior|senior|lead|principal|entry.level|berufseinsteiger\w*)\b", text, re.I)
    if seniority:
        note("seniority", seniority[0], seniority[0])
        if has("senior|lead|principal", seniority[0]) and p.seniority and not hits(p.seniority):
            review.append("seniority_mismatch")
    elif p.seniority or m.employment:
        review.append("seniority_unknown")

    hours = []
    if job.hours.isdecimal() and len(job.hours) <= 2:
        hours.append((int(job.hours), int(job.hours)))
        note("hours", list(hours[0]), job.hours, "mandatory")
    countries = {c.upper() for c in job.countries}
    for code in sorted(countries):
        note("country", code, code, "mandatory")
    restricted = bool(job.countries)
    remote = bool(countries) or has(r"\bremote\b|homeoffice|home office", text + "\n" + job.location)
    hybrid = has("hybrid", text)
    if has(r"no remote|kein homeoffice|onsite only|on-site only|nur vor ort", text):
        remote = False
        if m.remote_only:
            reject.append("onsite_only")
    elif m.remote_only and not remote:
        review.append("remote_unclear")
    when = None
    for line in re.split(r"[\n;!?]|(?<!\d)\.(?:\s+|$)", text + "\n" + job.location):
        if not line.strip():
            continue
        preferred = has(PREFERRED, line)
        required = has(REQUIRED, line)
        level = "preferred" if preferred else "mandatory" if required else "unspecified"
        for h in re.finditer(HOURS, line, re.I):
            if has("per day|pro tag|per month|pro monat|urlaub|training|response time", line):
                continue
            low, high = int(h[1]), int(h[2] or h[1])
            upper = has("up to|bis zu|maximal", line[:h.start()])
            weekly = has("week|woche|/wk", line) or bool(job.hours and line == job.hours)
            minimum = 0 if upper else low
            note("hours", [minimum, high], line, "preferred" if preferred else "mandatory" if weekly else level,
                 "high" if weekly else "medium")
            if weekly and not preferred:
                if low > high:
                    review.append("conflicting_hours")
                else:
                    hours.append((minimum, high))
        for exp in re.finditer(YEARS, line, re.I):
            years = int(exp[1])
            professional = has("professional|berufs", exp[2])
            note("professional_years" if professional else "experience_years", years, line, level)
            if not preferred and (m.professional_years is None or years > m.professional_years):
                if professional and required and m.professional_years is not None:
                    reject.append("professional_experience")
                else:
                    review.append("experience_unclear")
        if remote and (line == job.location or has(r"remote|based in|reside|wohnort|work from|nur aus", line)):
            for code, names in COUNTRIES.items():
                if has(r"\b(?:" + names + r")\b", line) or re.search(r"\b" + code + r"\b", line):
                    countries.add(code)
                    restricted |= has("only|restricted to|must (?:live|be based|reside)|nur (?:in|aus)|remote within", line)
                    note("country", code, line, "mandatory" if has("only|nur|must", line) else "unspecified")
        for lang, names in LANGUAGES.items():
            if has(r"\b(?:" + names + r")\b", line):
                note("language", lang, line, level)
                if m.languages and required and not preferred and not any(has(names, x) for x in m.languages):
                    review.append("language_requirement")
        if has("start|beginn|eintritt", line) and (d := re.search(r"\d{4}-\d\d-\d\d", line)):
            try:
                when = date.fromisoformat(d[0])
            except ValueError:
                continue
            note("start", d[0], line, level)
            if m.earliest_start and when < m.earliest_start:
                (reject if required and not preferred else review).append("early_start")

    if m.max_hours:
        if not hours:
            review.append("hours_unknown")
        elif all(low > m.max_hours for low, _ in hours):
            (review if len(types) > 1 and "full_time" in types else reject).append("hours_above_maximum")
        elif any(low > m.max_hours for low, _ in hours):
            review.append("conflicting_hours")
    compatible = bool(countries.intersection(m.countries))
    if job.countries and compatible and not set(c.upper() for c in job.countries).intersection(m.countries):
        review.append("conflicting_remote_country")
        compatible = False
        restricted = False
    if remote and m.countries and not compatible:
        if countries and restricted:
            reject.append("remote_country")
        else:
            review.append("remote_country_unclear")
    for term in m.exclude:
        if matches := hits([term]):
            reject.append("excluded:" + term)
            note("excluded", term, matches[0], "mandatory")
    for term in m.required_terms:
        if not hits([term]):
            review.append("missing_evidence:" + term)

    qual, skills = qualify(text, profile, evidence if evidence is not None else evidence_index(profile))
    domains, secondary = hits(p.interests), hits(profile.exploratory + p.industries + profile.keywords)
    interests = 100 if domains else 72 if secondary else None
    if interests is None and job.description and (p.interests or profile.exploratory or p.industries or profile.keywords):
        interests = 0
    nearby = any(mentions(job.location, x.city) or (
        (distance := distance_km(x, job)) is not None and distance <= x.radius_km) for x in p.locations)
    place = None
    if remote and p.remote and (compatible or not m.countries):
        place = 100
    elif nearby:
        place = 100 if not hybrid or p.hybrid else 65
    elif job.location and p.locations and not remote:
        place = 15 if not hybrid else 35
        review.append("commute_unconfirmed")
    growth = hits(p.development)
    benefits = hits(p.characteristics + p.seniority)
    conditions = [100] if benefits else []
    if p.hours and hours:
        gap = min(max(low - p.hours, p.hours - high, 0) for low, high in hours)
        conditions.append(max(0, 100 - 5 * gap))
    if when and p.start:
        conditions.append(max(0, 100 - abs((when - p.start).days)))
    values = dict(qualification=qual, interests=interests, location=place,
                  development=100 if growth else None,
                  conditions=round(sum(conditions) / len(conditions)) if conditions else None)
    weights = profile.weights.model_dump()
    known = sum(weights[k] for k, v in values.items() if v is not None)
    score = round(sum(weights[k]*v for k, v in values.items() if v is not None) / known, 1) if known else None
    eligibility = "ineligible" if reject else "uncertain" if review else "eligible"
    return dict(eligibility=eligibility, reasons=sorted(set(reject)), review=sorted(set(review)),
                requirements=requirements, qualification=skills, dimensions=values, score=score,
                support=dict(interests=domains + secondary, development=growth, conditions=benefits,
                             location=job.location, countries=sorted(countries)),
                shortlist=eligibility != "ineligible" and (profile.include_uncertain or not review)
                and score is not None and score >= profile.min_score)


def evaluate(ledger, job, profile, evidence):
    key = digest(VERSION, job.model_dump(), profile.model_dump(), evidence)
    return ledger.cached(key, lambda: assess(job, profile, evidence))


def priority(result):
    """Prefer demonstrated compatibility without excluding exploratory matches."""
    concerns = {"commute_unconfirmed", "seniority_mismatch", "employment_unspecified_or_incompatible", "remote_country_unclear",
                "hours_above_maximum", "conflicting_hours"}
    return (result["eligibility"] == "ineligible", len(concerns.intersection(result["review"])),
            -(result["score"] or 0))
