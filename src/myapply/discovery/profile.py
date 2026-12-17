"""Validated search intent and reproducible first-page plans."""
import re
from datetime import date, timedelta
from itertools import zip_longest
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from ..data import Record, Ref, Short
from .providers import Limits

Country = Annotated[str, StringConstraints(to_upper=True, pattern=r"^[a-zA-Z]{2}$")]


class Location(Record):
    city: Short
    radius_km: int = Field(40, ge=0, le=500)
    latitude: float | None = Field(None, ge=-90, le=90)
    longitude: float | None = Field(None, ge=-180, le=180)


class Requirements(Record):
    employment: list[Literal["student", "part_time", "full_time", "internship"]] = []
    max_hours: float | None = Field(None, gt=0)
    professional_years: float | None = Field(None, ge=0)
    countries: list[Country] = []
    languages: list[Short] = []
    remote_only: bool = False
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


class Weights(Record):
    qualification: float = Field(30, ge=0)
    interests: float = Field(30, ge=0)
    location: float = Field(20, ge=0)
    development: float = Field(10, ge=0)
    conditions: float = Field(10, ge=0)


class Search(Record):
    name: Ref
    mandatory: Requirements = Requirements()
    preferences: Preferences = Preferences()
    exploratory: list[Short] = []
    keywords: list[Short] = []
    synonyms: dict[Short, list[Short]] = {}
    qualifications: dict[Literal["professional", "academic", "research", "project", "transferable",
                                 "theoretical", "learning"], list[Short]] = {}
    weights: Weights = Weights()
    include_uncertain: bool = True
    min_score: float = Field(55, ge=0, le=100)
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
        if p.hours and m.max_hours and p.hours > m.max_hours:
            raise ValueError("Preferred hours exceed maximum.")
        if p.start and m.earliest_start and p.start < m.earliest_start:
            raise ValueError("Preferred start precedes availability.")
        return self

    def aliases(self, term):
        return [term, *self.synonyms.get(term, [])]


EMPLOYMENT = {"student": ["Werkstudent", "Working Student", "Student Assistant", "Studentische Hilfskraft"],
              "part_time": ["Teilzeit", "Part-time"], "full_time": ["Vollzeit", "Full-time"],
              "internship": ["Praktikum", "Internship"]}


def interleave(groups):
    return [x for row in zip_longest(*groups) for x in row if x is not None]


def terms(profile):
    p = profile.preferences
    groups = [interleave([EMPLOYMENT[k] for k in profile.mandatory.employment]), p.interests,
              profile.exploratory, profile.keywords, p.industries, p.seniority]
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
        since = (today or date.today()) - timedelta(days=age)
        if last_success:
            since = max(since, last_success - timedelta(days=3))
        base = {"since": since.isoformat()}
        queries = [dict(base, city=x.city.lower().replace(" ", "-")) for x in places] + [base]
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
                scopes.extend(dict(country=country.lower(), where=x.city, distance=x.radius_km) for x in places)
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
        queries = [dict(q, **scopes[(i + j) % len(scopes)]) for j in range(len(scopes))
                   for i, q in enumerate(keywords)]
    else:
        raise ValueError("Unknown board")
    offset %= len(queries)
    return queries[offset:] + queries[:offset]
