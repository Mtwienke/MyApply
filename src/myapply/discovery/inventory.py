"""Local classification data. Only the matching vocabulary leaves this loader."""

from datetime import date
from typing import Literal
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from ..data import Record, Ref, Short, WebURL


class Competency(Record):
    id: Ref
    de: Short
    en: Short
    skill_family: Short
    context: Literal["professional", "academic", "project", "research", "transferable", "voluntary"]
    evidence: str | None = None
    profile_refs: list[Ref] = Field(min_length=1)
    requires_patch: bool = False
    esco_relation: Literal["close", "related", "unmapped"] = "unmapped"
    esco_label_en: Short | None = None
    esco_uri: WebURL | None = None
    source_url: WebURL | None = None
    esco_link_source: WebURL | None = None

    @model_validator(mode="after")
    def mapping(self):
        if self.esco_relation == "unmapped":
            if any((self.esco_label_en, self.esco_uri, self.esco_link_source, self.source_url)):
                raise ValueError(f"{self.id}: unmapped competency has ESCO metadata")
        else:
            if not self.esco_label_en or not self.esco_uri:
                raise ValueError(f"{self.id}: mapped competency needs a skill URI and label")
            prefix = self.esco_uri.split("://", 1)[1]
            if not prefix.startswith("data.europa.eu/esco/skill/"):
                raise ValueError(f"{self.id}: expected an ESCO skill URI")
            UUID(prefix.removeprefix("data.europa.eu/esco/skill/"))
            if self.source_url:
                linked = parse_qs(urlsplit(self.source_url).query).get("uri")
                if linked and linked != [self.esco_uri]:
                    raise ValueError(f"{self.id}: source URL identifies a different ESCO concept")
        return self


class Inventory(Record):
    as_of: date | None = None
    notes: str | None = None
    skills: list[Competency]
    # Opaque, private annotations. Preserve their complete structure; never use as claims.
    work_preferences: dict[str, JsonValue] | None = None
    interview_notes: dict[str, JsonValue] | None = None
    matching_strategy: dict[str, JsonValue] | None = None

    @model_validator(mode="after")
    def unique(self):
        if len({s.id for s in self.skills}) != len(self.skills):
            raise ValueError("Duplicate competency IDs")
        families = {s.skill_family for s in self.skills}
        if len({f.casefold() for f in families}) != len(families):
            raise ValueError("Use consistent names for competency families")
        return self

    def check_references(self, candidate):
        if not candidate or not candidate.verified:
            raise ValueError("A competency inventory needs a verified --candidate profile")
        known = candidate.evidence().keys()
        missing = [f"{s.id}: {r}" for s in self.skills for r in s.profile_refs if r not in known]
        if missing:
            raise ValueError("Unresolved inventory references: " + ", ".join(missing))
