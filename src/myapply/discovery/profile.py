"""Validated search intent and reproducible first-page plans."""

import re
from datetime import date, timedelta
from itertools import zip_longest
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from ..data import Record, Ref, Short, load_yaml
from .providers import Limits

Country = Annotated[str, StringConstraints(to_upper=True, pattern=r"^[a-zA-Z]{2}$")]


class Location(Record):
    city: Short
    radius_km: int = Field(40, ge=0, le=500)
    latitude: float | None = Field(None, ge=-90, le=90)
    longitude: float | None = Field(None, ge=-180, le=180)
    nearby_cities: list[Short] = Field(default_factory=list)


class Requirements(Record):
    employment: list[Literal["student", "part_time", "full_time", "internship"]] = []
    max_hours: float | None = Field(None, gt=0)
    professional_years: float | None = Field(None, ge=0)
    countries: list[Country] = []
    languages: list[Short] = []
    remote_only: bool = False
    local_or_remote: bool = False
    earliest_start: date | None = None
    exclude: list[Short] = []
    required_terms: list[Short] = []


class Preferences(Record):
    hours: float | None = Field(None, gt=0)
    start: date | None = None
    seniority: list[Short] = []
    interests: list[Short] = []
    industries: list[Short] = []
    characteristics: list[Short] = []
    development: list[Short] = []
    locations: list[Location] = []
    remote: bool = True
    hybrid: bool = True


class Transferable(Record):
    roles: list[Short] = Field(min_length=1)
    evidence: list[Short] = Field(min_length=1)


class Weights(Record):
    employment: float = Field(40, ge=0, allow_inf_nan=False)
    interests: float = Field(25, ge=0, allow_inf_nan=False)
    qualification: float = Field(15, ge=0, allow_inf_nan=False)
    location: float = Field(10, ge=0, allow_inf_nan=False)
    conditions: float = Field(5, ge=0, allow_inf_nan=False)
    development: float = Field(5, ge=0, allow_inf_nan=False)


class EnhancedWeights(Weights):
    qualification: float = Field(25, ge=0, allow_inf_nan=False)
    activity_fit: float = Field(25, ge=0, allow_inf_nan=False)
    development: float = Field(15, ge=0, allow_inf_nan=False)
    interests: float = Field(10, ge=0, allow_inf_nan=False)
    conditions: float = Field(10, ge=0, allow_inf_nan=False)
    employment: float = Field(5, ge=0, allow_inf_nan=False)


class SignalGroup(Record):
    weight: float = Field(gt=0, allow_inf_nan=False)
    positive: list[Short] = []
    negative: list[Short] = []


class MatchingSettings(Record):
    mode: Literal["legacy", "shadow", "enhanced"] = "legacy"
    inventory: Short | None = None
    aliases: dict[Short, list[Short]] = {}
    evidence_terms: dict[Ref, list[Short]] = {}
    activity: dict[Short, SignalGroup] = {}
    development: dict[Short, SignalGroup] = {}
    weights: EnhancedWeights = EnhancedWeights()

    @model_validator(mode="after")
    def valid_budget(self):
        if not sum(self.weights.model_dump().values()):
            raise ValueError("Choose a positive enhanced weight.")
        return self


class EnrichmentSettings(Record):
    mode: Literal["off", "local", "shadow", "active"] = "off"
    # Exact hosts whose terms have been reviewed. Empty means no external requests.
    hosts: list[Short] = []
    daily_requests: int = Field(0, ge=0, le=500)
    domain_requests: int = Field(5, ge=0, le=50)
    interval_seconds: int = Field(5, ge=1, le=3600)
    response_bytes: int = Field(1_000_000, ge=1024, le=2_500_000)
    retries: int = Field(1, ge=0, le=3)
    depth: int = Field(1, ge=0, le=3)
    freshness_days: int = Field(7, ge=1, le=30)
    negative_hours: int = Field(24, ge=1, le=168)
    daily_browser_pages: int = Field(0, ge=0, le=20)
    max_concurrent_requests: int = Field(1, ge=0, le=1)
    max_concurrent_pages: int = Field(1, ge=0, le=1)
    browser_hosts: list[Short] = []
    browser_timeout_ms: int = Field(8000, ge=500, le=30000)


EmploymentKind = Literal[
    "working_student",
    "student_assistant",
    "part_time",
    "part_time_possible",
    "internship",
    "thesis",
    "full_time",
]


class Search(Record):
    name: Ref
    matching: MatchingSettings = MatchingSettings()
    enrichment: EnrichmentSettings = EnrichmentSettings()
    mandatory: Requirements = Requirements()
    preferences: Preferences = Preferences()
    exploratory: list[Short] = []
    keywords: list[Short] = []
    synonyms: dict[Short, list[Short]] = {}
    employment_points: dict[EmploymentKind, Annotated[int, Field(ge=-40, le=40)]] = Field(
        default_factory=dict
    )
    interest_points: dict[Short, Annotated[int, Field(ge=-25, le=25)]] = Field(default_factory=dict)
    skill_terms: list[Short] = Field(default_factory=list)
    transferable: dict[Short, Transferable] = Field(default_factory=dict)
    qualifications: dict[
        Literal[
            "professional", "academic", "research", "project", "transferable", "theoretical", "learning"
        ],
        list[Short],
    ] = {}
    weights: Weights = Weights()
    include_uncertain: bool = True
    min_score: float = Field(20, ge=-100, le=100)
    max_age_days: int = Field(14, ge=1, le=365)
    providers: dict[str, Limits] = {}
    expansion: Literal["off", "suggest", "monitor"] = "suggest"
    employer_limit: int = Field(10, ge=1, le=250)
    priority_employers: list[Short] = []
    review_limit: int = Field(0, ge=0, le=50)

    @model_validator(mode="after")
    def consistent(self):
        if not sum(self.weights.model_dump().values()):
            raise ValueError("Choose a positive weight.")
        m, p = self.mandatory, self.preferences
        if m.local_or_remote and not p.locations:
            raise ValueError("Local or remote matching needs at least one location.")
        if m.local_or_remote and not p.remote:
            raise ValueError("Local or remote matching requires remote work to be enabled.")
        if p.hours and m.max_hours and p.hours > m.max_hours:
            raise ValueError("Preferred hours exceed maximum.")
        if p.start and m.earliest_start and p.start < m.earliest_start:
            raise ValueError("Preferred start precedes availability.")
        return self

    def aliases(self, term):
        return [term, *self.synonyms.get(term, [])]


EMPLOYMENT = {
    "student": ["Werkstudent", "Working Student", "Student Assistant", "Studentische Hilfskraft"],
    "part_time": ["Teilzeit", "Part-time"],
    "full_time": ["Vollzeit", "Full-time"],
    "internship": ["Praktikum", "Internship"],
}


def load_search(path: Path):
    profile = load_yaml(path, Search)
    sidecar = path.with_suffix(".enrichment.yaml")
    if sidecar.exists():
        profile.enrichment = load_yaml(sidecar, EnrichmentSettings)
    return profile


def interleave(groups):
    return [x for row in zip_longest(*groups) for x in row if x is not None]


def terms(profile):
    p = profile.preferences
    groups = [
        interleave([EMPLOYMENT[k] for k in profile.mandatory.employment]),
        p.interests,
        profile.exploratory,
        profile.keywords,
        p.industries,
        p.seniority,
    ]
    primary = interleave(groups)
    return list(dict.fromkeys(interleave([profile.aliases(x) for x in primary])))


def plan(name, profile, offset=0, *, today=None, last_success=None):
    """The offset counts started queries, independent of how many pages they produced."""
    m, p = profile.mandatory, profile.preferences
    countries = m.countries
    remote = p.remote or m.remote_only
    places = [] if m.remote_only else p.locations
    age = profile.max_age_days
    if name in {"arbeitnow", "remotive"}:
        queries = [{}]
    elif name == "workingstudentjobs":
        # Walk the active inventory in each relevant scope on every due run.
        # An older job can still be open, or appear after a limited first pass.
        supported = {"student": "working_student", "internship": "internship"}
        types = [value for kind, value in supported.items() if kind in m.employment]
        base = {"type": types[0]} if len(types) == 1 else {}
        queries = [dict(base, remote="remote")] if remote else []
        if places:
            cities = list(
                dict.fromkeys(city for place in places for city in [place.city, *place.nearby_cities])
            )
            local = dict(base, cities=cities)
            if remote:
                local["remote"] = "onsite,hybrid"
            queries.append(local)
        if not (m.remote_only or m.local_or_remote):
            # Keep the incremental nationwide fallback for unrestricted searches.
            since = (today or date.today()) - timedelta(days=age)
            if last_success:
                since = max(since, last_success - timedelta(days=3))
            queries.append(dict(base, since=since.isoformat()))
    elif name == "jobicy":
        regions = {"DE": "germany", "AT": "austria", "CH": "switzerland", "US": "usa", "GB": "uk"}
        # One traversal per pass. Rotate between regional and broad remote coverage.
        regions_to_search = [{"geo": regions[c]} for c in countries if c in regions] + [{}]
        queries = [regions_to_search[offset % len(regions_to_search)]]
    elif name == "theirstack":
        base = {"posted_at_max_age_days": age}
        if countries:
            base["job_country_code_or"] = countries
        queries = []
        for i, term in enumerate(terms(profile) or [""]):
            q = dict(base)
            if term:
                q["job_description_pattern_or"] = ["(?i)" + re.escape(term)]
            if m.remote_only or remote and i % 2:
                q["workplace_types_or"] = ["remote"]
            queries.append(q)
    elif name in {"adzuna", "arbeitsagentur"}:
        if name == "adzuna" and not countries:
            return []
        scopes = []
        if name == "adzuna":
            for country in countries:
                scopes.extend(
                    dict(country=country.lower(), where=x.city, distance=x.radius_km) for x in places
                )
                if remote:
                    scopes.append(dict(country=country.lower(), what_and="remote"))
                if not places and not m.remote_only:
                    scopes.append(dict(country=country.lower()))
            keywords = [{"what": t, "max_days_old": age} for t in terms(profile) or [""]]
        else:
            scopes = [dict(wo=x.city, umkreis=x.radius_km) for x in places]
            if remote:
                scopes.append({"arbeitszeit": "ho"})
            if not places and not m.remote_only:
                scopes.append({})
            keywords = [{"was": t, "veroeffentlichtseit": age} for t in terms(profile) or [""]]
        # Rotate geography as well as subject before revisiting either.
        queries = [
            dict(q, **scopes[(i + j) % len(scopes)])
            for j in range(len(scopes))
            for i, q in enumerate(keywords)
        ]
    else:
        raise ValueError("Unknown board")
    offset %= len(queries)
    return queries[offset:] + queries[:offset]
