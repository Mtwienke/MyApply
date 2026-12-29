import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    ValidationError,
    model_validator,
)


class ApplyError(Exception):
    """An error that can be shown at the command line."""


class InvalidModelOutput(ApplyError):
    """The provider returned output that failed schema or content validation."""


class JobIssue(ApplyError):
    """A safe, actionable error for the automation tracker."""

    def __init__(self, code: str, message: str, *, needs_input=False, retryable=False):
        super().__init__(message)
        self.code = code
        self.needs_input = needs_input
        self.retryable = retryable


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)


def public_web_url(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in ("https", "http") or not parts.hostname or parts.username is not None:
        raise ValueError("expected an absolute HTTP(S) URL without credentials")
    return value


Short = Annotated[str, StringConstraints(min_length=1, max_length=250)]
Detail = Annotated[str, StringConstraints(min_length=1, max_length=850)]
ProfileText = Annotated[str, StringConstraints(min_length=1, max_length=4000)]
Ref = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
WebURL = Annotated[str, AfterValidator(public_web_url)]
SOURCE_NOTE = r"(?:[ \t]*:[^\]\r\n]*)?"
SOURCE_MARKER = re.compile(rf"\[(Z|S|D|I|O|INTERN){SOURCE_NOTE}\]")
RESTRICTED_MARKER = re.compile(rf"\[(?:O|INTERN){SOURCE_NOTE}\]")


def source_types(text: str) -> list[str]:
    # Untagged entries in the user-maintained profile are self-reported.
    return list(dict.fromkeys(SOURCE_MARKER.findall(text))) or ["S"]


def verbatim_evidence(text: str) -> bool:
    """Only print unqualified profile fields verbatim when their provenance allows it."""
    return set(source_types(text)) <= {"Z", "S"}


class Fact(Record):
    id: Ref
    text: ProfileText


class Link(Record):
    label: Short
    url: WebURL


class Contact(Record):
    name: Short
    email: Annotated[str, StringConstraints(pattern=r"^[^@\s]+@[^@\s]+$")] | None = None
    links: list[Link] = Field(default_factory=list)
    photo: Short | None = None


class Entry(Record):
    id: Ref
    title: Short
    organization: Short | None = None
    period: Short | None = None
    facts: list[Fact] = Field(default_factory=list)
    links: list[Link] = Field(default_factory=list)

    def context(self) -> str:
        return " · ".join(filter(None, (self.title, self.organization, self.period)))


class Profile(Record):
    verified: StrictBool = False
    headline: Short | None = None
    availability: Short | None = None
    roles: list[Entry] = Field(default_factory=list)
    education: list[Entry] = Field(default_factory=list)
    skills: list[Fact] = Field(default_factory=list)
    projects: list[Entry] = Field(default_factory=list)
    engagement: list[Entry] = Field(default_factory=list)
    goals: list[Fact] = Field(default_factory=list)
    skill_entries: dict[Ref, list[Ref]] = Field(default_factory=dict)
    letter_supporting_only: list[Ref] = Field(default_factory=list)

    def evidence(self, *, application_only=False) -> dict[str, dict[str, str | list[str]]]:
        evidence = {}
        entry_ids = set()

        def add(ref, section, text, **metadata):
            if not application_only or not RESTRICTED_MARKER.search(text):
                evidence[ref] = {
                    "section": section,
                    "text": text,
                    "source_types": source_types(text),
                    **metadata,
                }

        for section in ("roles", "education", "projects", "engagement"):
            for entry in getattr(self, section):
                context = entry.context()
                if application_only and not verbatim_evidence(context):
                    continue
                entry_ids.add(entry.id)
                add(entry.id, section, context)
                for fact in entry.facts:
                    add(fact.id, section, fact.text, context=context, entry_id=entry.id)
        for skill in self.skills:
            linked = [ref for ref in self.skill_entries.get(skill.id, ()) if ref in entry_ids]
            add(skill.id, "skills", skill.text, **({"entry_ids": linked} if linked else {}))
        for goal in self.goals:
            add(goal.id, "goals", goal.text)
        if self.headline:
            add("profile-headline", "headline", self.headline)
        if self.availability:
            add("profile-availability", "availability", self.availability)
        return evidence

    @model_validator(mode="after")
    def unique_evidence(self):
        entries = self.roles + self.education + self.projects + self.engagement
        expected = len(entries) + sum(len(entry.facts) for entry in entries)
        expected += len(self.skills) + len(self.goals)
        if len(self.evidence()) != expected + bool(self.headline) + bool(self.availability):
            raise ValueError("every entry and fact must have a unique ID")
        if not expected:
            raise ValueError("the profile needs at least one career fact or entry")
        known_skills = {skill.id for skill in self.skills}
        known_entries = {entry.id for entry in entries}
        for skill_id, links in self.skill_entries.items():
            if skill_id not in known_skills or not links or not set(links) <= known_entries:
                raise ValueError("skill_entries must map a skill ID to one or more existing entry IDs")
            if len(links) != len(set(links)):
                raise ValueError("skill_entries must not contain duplicate entry IDs")
        background = set(self.letter_supporting_only)
        if background and (
            len(background) != len(self.letter_supporting_only)
            or not background <= self.evidence(application_only=True).keys()
        ):
            raise ValueError("letter_supporting_only must contain unique application evidence IDs")
        return self


class Source(Record):
    id: Ref
    kind: Literal["posting", "official", "review"]
    url: WebURL
    text: Annotated[str, StringConstraints(min_length=1, max_length=24000)]


class Sources(Record):
    sources: list[Source] = Field(min_length=1)
    warnings: list[str] = Field(default_factory=list)


class Observation(Record):
    text: Detail
    source_ids: list[Ref] = Field(min_length=1)
    inferred: bool


class Offer(Record):
    is_job_posting: bool
    company: Short
    title: Short
    tasks: list[Observation]
    requirements: list[Observation]
    employer: list[Observation]
    unknowns: list[Short]


class AutomatedOffer(Offer):
    document_language: Literal["de", "en", "unclear", "other"]
    application_instructions: list[Observation]
    document_blocker: Short | None


class CVCandidate(Record):
    id: Ref
    description: Detail
    language: Literal["de", "en"]
    evidence_ids: list[Ref] = Field(min_length=1, max_length=30)
    pdf: Short
    sha256: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class CVChoice(Record):
    candidate_id: Ref | None
    reason: Detail


class Selection(Record):
    evidence_ids: list[Ref] = Field(min_length=1, max_length=24)


class Match(Record):
    text: Detail
    evidence_ids: list[Ref] = Field(min_length=1)


class PostingKeyword(Record):
    term: Annotated[str, StringConstraints(min_length=1, max_length=100, pattern=r"^[^\r\n`]+$")]
    priority: Literal["required", "preferred", "task"]
    placement: Literal["cv", "letter", "both", "review"]
    use: Literal["experience", "role_context", "review"]
    evidence_ids: list[Ref] = Field(max_length=5)
    reason: Short
    exact_term: Short | None = None

    @model_validator(mode="after")
    def valid_placement(self):
        if self.use == "experience":
            if not self.evidence_ids or self.placement == "review":
                raise ValueError("experience requires evidence and a document placement")
        elif self.use == "role_context" and self.placement != "letter":
            raise ValueError("role context belongs in the letter")
        elif self.use == "review" and self.placement != "review":
            raise ValueError("review-only terms cannot be assigned to a document")
        return self


class Fit(Record):
    strengths: list[Match]
    transferable: list[Match]
    gaps: list[Detail]
    keywords: list[PostingKeyword] = Field(default_factory=list, max_length=24)


class AutomatedFit(Fit):
    suitability: Literal["strong", "partial", "weak", "uncertain"]
    rationale: Detail
    questions: list[Detail]


class Strategy(Record):
    story: Detail
    priorities: list[Match]
    handle_gaps: list[Detail]
    letter_angle: Detail


class LetterParagraph(Record):
    text: Annotated[str, StringConstraints(min_length=1, max_length=1100)]
    evidence_ids: list[Ref]
    source_ids: list[Ref]


class Letter(Record):
    opening: LetterParagraph
    examples: list[LetterParagraph] = Field(max_length=4)
    ending: LetterParagraph
    availability: LetterParagraph | None = None

    def paragraphs(self) -> list[LetterParagraph]:
        body = [self.opening, *self.examples, self.ending]
        return [*body, self.availability] if self.availability else body


class TailoredEntry(Record):
    id: Ref
    bullets: list[Match] = Field(max_length=3)


class SkillGroup(Match):
    # Older saved CVs have a flat list of skills without category labels.
    category: (
        Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[^:\r\n]+$")] | None
    ) = None


CV_SECTIONS = ("roles", "education", "projects", "engagement")


class CV(Record):
    summary: Match
    headline: Match | None
    availability: Match | None
    roles: list[TailoredEntry] = Field(max_length=5)
    education: list[TailoredEntry] = Field(max_length=3)
    skills: list[SkillGroup] = Field(max_length=6)
    projects: list[TailoredEntry] = Field(max_length=3)
    engagement: list[TailoredEntry] = Field(max_length=3)
    portfolio_focus: Literal["projects", "engagement"] = "projects"


class Draft(Record):
    cv: CV
    letter: list[LetterParagraph] = Field(min_length=2, max_length=7)


class Review(Record):
    draft: Draft
    changes: list[Detail]
    concerns: list[Detail]


class CVReview(Record):
    cv: CV
    changes: list[Detail]
    concerns: list[Detail]


class LetterReview(Record):
    letter: Letter
    changes: list[Detail]
    concerns: list[Detail]


class LetterPlan(Record):
    task: Short
    opening_focus: Short
    motivation: Match | None
    example: Match | None
    supporting_examples: list[Match] = Field(max_length=1)
    connection: Short
    constraints: list[Short] = Field(max_length=3)
    required_evidence_ids: list[Ref] = Field(max_length=5)


def load_yaml(path: Path, schema: type[Record]):
    try:
        return schema.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        raise ApplyError(f"Missing {path}. See the README for setup.") from None
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" near line {mark.line + 1}" if mark else ""
        raise ApplyError(f"Invalid YAML in {path}{where}.") from None
    except ValidationError as exc:
        raise ApplyError(f"Invalid {path.name}: {exc}") from None


def atomic_write(path: Path, text: str) -> None:
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(text)
            file.flush()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def save(path: Path, record: Record) -> None:
    atomic_write(path, record.model_dump_json(indent=2) + "\n")


def load(path: Path, schema: type[Record]):
    try:
        return schema.model_validate_json(path.read_bytes())
    except ValidationError:
        raise ApplyError(f"Invalid checkpoint: {path}") from None


def slug(value: str) -> str:
    value = value.lower().translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}))
    return re.sub(r"[^a-z0-9]+", "-", value).strip("-")[:55].rstrip("-")
