"""Separate regular attendance from remote permission and occasional travel."""

import math
import re

from .scoring import has, mentions

COUNTRIES = {
    "DE": "Germany|Deutschland(?:s|weit)?",
    "AT": "Austria|Österreich",
    "CH": "Switzerland|Schweiz",
    "US": "USA|United States|U[.]S[.]",
    "GB": "United Kingdom|UK",
    "FR": "France|Frankreich",
    "NL": "Netherlands|Niederlande",
    "CA": "Canada|Kanada",
    "IN": "India|Indien",
    "ES": "Spain|Spanien",
    "PL": "Poland|Polen",
}
REMOTE = r"\b(?:remote|home[ -]?office)\b"
ATTENDANCE = (
    r"regular (?:office )?attendance|regularly.{0,35}(?:office|on.site)|"
    r"(?:must|required to).{0,35}(?:at|to|from|in) (?:our |the )?\w* ?office|"
    r"regelmäßig\w*.{0,35}(?:präsenz|anwesenheit|vor ort|büro)|präsenzpflicht|"
    r"(?:days?|tage?) (?:per |a |pro |in der )?(?:week|woche).{0,30}(?:office|büro|vor ort|on.site)|"
    r"(?:office|büro|vor ort|on.site).{0,30}(?:days?|tage?) (?:per |a |pro |in der )?(?:week|woche)"
)
TRAVEL = (
    r"travel required|occasional (?:travel|visits|trips)|dienstreisen|kundenreisen|"
    r"vor-ort-termine|reisebereitschaft"
)
OFFICE_CITY = re.compile(
    r"(?i:(?:attendance at |work from |in |to |at )(?:our |the )?(?=[A-ZÄÖÜ][\w-]+ office)|"
    r"(?:on[ -]?site|vor ort|präsenz(?:pflicht)?|office|büro|"
    r"hybrid) in |(?:arbeitsort|standort|location):\s*)([A-ZÄÖÜ][\w-]+)"
)


def distance_km(place, job):
    points = place.latitude, place.longitude, job.latitude, job.longitude
    if None in points:
        return None
    a, b, x, y = map(math.radians, points)
    h = math.sin((x - a) / 2) ** 2 + math.cos(a) * math.cos(x) * math.sin((y - b) / 2) ** 2
    return 12742 * math.asin(min(1, math.sqrt(h)))


def commute(job, location, places):
    """Use coordinates when supplied. For city-only boards use the configured local towns."""
    distances = [(place, distance_km(place, job)) for place in places]
    if distances and all(km is not None and km > place.radius_km for place, km in distances):
        # A board can geocode the wrong town. Only an exact, explicitly
        # configured place name warrants review of out-of-range coordinates.
        if any(
            location.casefold() == city.casefold()
            for place in places
            for city in [place.city, *place.nearby_cities]
        ):
            return "conflict"
        return "outside"
    if any(mentions(location, place.city) for place in places):
        return "local"
    if any(km is not None and km <= place.radius_km for place, km in distances):
        return "nearby"
    if any(
        km is None and any(mentions(location, city) for city in place.nearby_cities)
        for place, km in distances
    ):
        return "nearby"
    vague = r"remote(?: job)?|home[ -]?office|hybrid|worldwide|europe|deutschlandweit|nationwide|anywhere|unknown"
    if not location or re.fullmatch(vague, location, re.IGNORECASE):
        return "unknown"
    return "outside"


def remote_countries(job, text, note):
    supplied = {code.upper() for code in job.countries}
    for code in sorted(supplied):
        note("country", code, code, "mandatory")
    countries = set(supplied)
    restrictions = [supplied] if supplied else []
    for line in [job.location, *re.split(r"[\n;!?]|\.\s+", text)]:
        if line != job.location and not has(REMOTE + r"|based in|reside|wohnort|work from|nur aus", line):
            continue
        codes = {
            code
            for code, names in COUNTRIES.items()
            if has(r"\b(?:" + names + r")\b", line) or re.search(r"\b" + code + r"\b", line)
        }
        if not codes:
            continue
        countries.update(codes)
        required = line == job.location or has(
            r"^(?:location|arbeitsort|standort):|only|restricted to|"
            r"must (?:live|be based|reside)|nur (?:in|aus)|remote (?:within|in|from|aus)",
            line,
        )
        if required:
            # Alternatives in one clause are allowed together. Each separate
            # restriction must permit the candidate's country.
            restrictions.append(codes)
        for code in sorted(codes):
            note("country", code, line, "mandatory" if required else "unspecified")
    return countries, restrictions


def location_fit(job, profile, text, note, reject, review):
    m, p = profile.mandatory, profile.preferences
    workplace = text + "\n" + job.location
    attendance = has(
        ATTENDANCE, re.sub(r"\b(?:no|keine?) (?:" + ATTENDANCE + ")", "", workplace, flags=re.IGNORECASE)
    )
    onsite = has(
        r"no remote|kein homeoffice|on[ -]?site only|nur vor ort|remote (?:is )?not possible", workplace
    )
    hybrid = has(r"\bhybrid\b|(?:partly|partially|teilweise) remote", workplace)
    optional_hybrid = has(r"(?:oder (?:auch )?|or )hybrid", workplace)
    travel = has(TRAVEL, text)
    partial = not travel and has(r"(?:mostly|überwiegend) remote", workplace)
    fully = has(r"(?:100\s*%|fully|completely|vollständig|komplett)\s*(?:im )?" + REMOTE, workplace)
    remote = bool(job.countries) or has(REMOTE, workplace)
    if job.remote_days_max is not None:
        note("remote_days_max", job.remote_days_max, str(job.remote_days_max))
        if job.remote_days_max == 0:
            onsite = True
    cities = list(OFFICE_CITY.finditer(text))
    city = next(
        (match for match in cities if not has("location:|arbeitsort:|standort:", match[0])),
        cities[0] if cities else None,
    )
    location = (
        city[1] if city and (attendance or not job.location or has(REMOTE, job.location)) else job.location
    )
    proximity = commute(job, location, p.locations)
    if city and location == city[1]:
        note("workplace", location, city[0])

    # A home-office benefit or a board's remote flag cannot waive mandatory attendance.
    physical = (
        attendance
        or onsite
        or partial
        or has(r"on[ _-]?site|hybrid", job.mode)
        or (hybrid and not fully and not optional_hybrid)
    )
    if m.remote_only:
        if physical:
            reject.append("onsite_only")
        elif not remote:
            review.append("remote_unclear")

    countries = set()
    if remote and not physical:
        countries, restrictions = remote_countries(job, text, note)
        allowed = set(m.countries)
        compatible = not allowed or bool(countries & allowed)
        if allowed and any(not allowed.intersection(codes) for codes in restrictions):
            reject.append("remote_country")
            return -10, "remote_country", countries
        if not compatible:
            review.append("remote_country_unclear")
        explicit = (
            fully
            or bool(job.countries)
            or has(REMOTE, job.mode + " " + job.location + " " + job.title)
            or has(
                r"\bremote (?:role |position |work )?(?:in |from |within |aus |innerhalb )?"
                r"(?:germany|deutschland|DE\b)",
                text,
            )
        )
        if p.remote and explicit:
            if job.remote_days_max is not None and job.remote_days_max < 5:
                # The cap might cover a student's entire week. Check attendance.
                review.append("remote_days_limited")
                return None, "remote_days_limited", countries
            if not compatible:
                return None, "remote_country_unclear", countries
            if travel:
                review.append("travel_required")
                return -5, "travel_required", countries
            return 10, "remote", countries
    if p.locations:
        if location.upper() in m.countries or any(
            re.fullmatch(COUNTRIES.get(code, code), location, re.IGNORECASE) for code in m.countries
        ):
            proximity = "unknown"
        if hybrid and not p.hybrid and proximity in {"local", "nearby"}:
            review.append("hybrid_work")
            return -5, "hybrid_work", countries
        if proximity == "local":
            return 10, "local", countries
        if proximity == "nearby":
            return 5, "nearby", countries
        if proximity == "conflict":
            review.append("city_coordinates_conflict")
            return None, "city_coordinates_conflict", countries
        if proximity == "outside":
            if m.local_or_remote:
                reject.append("outside_commute")
            else:
                review.append("commute_unconfirmed")
            return -10, "outside_commute", countries
        if m.local_or_remote:
            review.append("location_unknown")
    return None, "unknown", countries
