import re
import unicodedata
from collections import Counter
from typing import Literal

from pydantic import Field

from .data import Detail, Match, Record, Ref, verbatim_evidence


class Criterion(Record):
    id: Ref
    kind: Literal["task", "requirement", "company", "keyword"]
    priority: Literal["required", "preferred", "task", "company", "unspecified"]
    text: Detail
    source_ids: list[Ref]


class EvidenceMatch(Match):
    relation: Literal["direct", "transferable"]


class CoverageRow(Record):
    criterion_id: Ref
    matches: list[EvidenceMatch] = Field(max_length=3)
    gap: Detail | None


class PlannedCVEntry(Record):
    entry_id: Ref
    evidence_ids: list[Ref] = Field(max_length=4)


class ApplicationPlan(Record):
    coverage: list[CoverageRow]
    cv_entries: list[PlannedCVEntry] = Field(max_length=14)
    letter_examples: list[Match] = Field(max_length=3)


def criteria_for(offer, keywords):
    criteria = []
    for kind, observations in (
        ("task", offer.tasks),
        ("requirement", offer.requirements),
        ("company", offer.employer),
    ):
        for index, item in enumerate(observations, 1):
            priority = kind
            if kind == "requirement":
                prefix = item.text.casefold()
                priority = (
                    "required"
                    if prefix.startswith(("muss", "required", "must-have", "essential"))
                    else (
                        "preferred"
                        if prefix.startswith(("kann", "preferred", "nice-to-have", "desirable"))
                        else "unspecified"
                    )
                )
            criteria.append(
                Criterion(
                    id=f"{kind}-{index}",
                    kind=kind,
                    priority=priority,
                    text=item.text,
                    source_ids=item.source_ids,
                )
            )
    for index, item in enumerate(keywords, 1):
        criteria.append(
            Criterion(
                id=f"keyword-{index}",
                kind="keyword",
                priority=item["priority"],
                text=item["term"],
                source_ids=["angebot"],
            )
        )
    return criteria


def keyword_text(value):
    value = unicodedata.normalize("NFKC", value).casefold().replace("\u00ad", "")
    return " ".join(value.split())


def contains_keyword(text, keyword):
    return bool(re.search(rf"(?<![\w+#]){re.escape(keyword_text(keyword))}(?![\w+#])", keyword_text(text)))


def possible_german_inflection(text, keyword):
    words = keyword_text(keyword).split()
    if not 2 <= len(words) <= 5 or not all(word.isalpha() for word in words):
        return False
    endings = ("", "e", "em", "en", "er", "es", "n", "s")
    alternatives = []
    for word in words:
        variants = {word}
        for ending in endings:
            if ending and word.endswith(ending) and len(word) - len(ending) >= 5:
                stem = word.removesuffix(ending)
                variants.update(stem + suffix for suffix in endings)
        alternatives.append(r"(?:" + "|".join(sorted(variants)) + ")")
    return bool(re.search(r"(?<!\w)" + r"\s+".join(alternatives) + r"(?!\w)", keyword_text(text)))


def resolved_keywords(keywords, plan):
    """Keep the original term, then base its document use on the broader assessment."""
    rows = {row.criterion_id: row for row in plan.coverage}
    result = []
    for index, keyword in enumerate(keywords, 1):
        row = rows[f"keyword-{index}"]
        direct = next((match for match in row.matches if match.relation == "direct"), None)
        if keyword["use"] == "role_context":
            result.append({**keyword, "evidence_ids": []})
        elif direct:
            placement = keyword["placement"] if keyword["use"] == "experience" else "cv"
            result.append(
                {
                    **keyword,
                    "use": "experience",
                    "placement": placement,
                    "evidence_ids": direct.evidence_ids,
                    "reason": direct.text,
                }
            )
        else:
            result.append(
                {
                    **keyword,
                    "use": "review",
                    "placement": "review",
                    "evidence_ids": [],
                    "reason": row.gap or keyword["reason"],
                }
            )
    return result


def compact_keyword(value):
    return bool(re.fullmatch(r"[\w+#./-]+(?: [\w+#./-]+){0,3}", value))


def keyword_placements(keyword):
    return {"cv", "letter"} if keyword["placement"] == "both" else {keyword["placement"]}


def plan_exact_keywords(keywords, evidence):
    """Set literal targets before writing while retaining the verbatim ad phrases for audit."""
    result = [{**item, "exact_term": None, "exact_in": []} for item in keywords]
    for document, limit in (("cv", 4), ("letter", 2)):
        eligible = [
            (index, item) for index, item in enumerate(keywords) if document in keyword_placements(item)
        ]

        def supported(item, term):
            if item["use"] == "role_context":
                return True
            return any(
                contains_keyword(evidence[ref][field], term)
                for ref in item["evidence_ids"]
                if ref in evidence and verbatim_evidence(evidence[ref]["text"])
                for field in ("text", "context")
                if field in evidence[ref]
            )

        selected = [
            (index, term)
            for index, item in eligible
            if (term := item.get("exact_term")) and supported(item, term)
        ]
        if not selected:
            # A saved fit may predate exact_term. Prefer a compact, demonstrably supported token.
            for index, item in eligible:
                original = item["term"]
                if item["use"] == "experience":
                    choices = [
                        original,
                        *sorted(re.findall(r"[\w+#.-]{5,}", original), key=len, reverse=True),
                    ]
                    term = next(
                        (
                            choice
                            for choice in choices
                            if compact_keyword(choice) and supported(item, choice)
                        ),
                        None,
                    )
                else:
                    term = (
                        original
                        if (
                            compact_keyword(original)
                            and 2 <= len(original.split()) <= 3
                            and "zu" not in keyword_text(original).split()
                        )
                        else None
                    )
                if term:
                    selected.append((index, term))
            preferred_use = "experience" if document == "cv" else "role_context"
            selected = sorted(
                selected,
                key=lambda pair: (
                    keywords[pair[0]]["use"] != preferred_use,
                    document == "letter" and not pair[1].split()[-1][0].isupper(),
                    keywords[pair[0]]["priority"] != "required",
                ),
            )[:1]
        seen = set()
        for index, term in selected:
            normalized = keyword_text(term)
            if normalized in seen:
                continue
            seen.add(normalized)
            result[index]["exact_term"] = term
            result[index]["exact_in"].append(document)
            if len(seen) == limit:
                break
    return result


def keywords_in(text, keywords):
    return {item["term"] for item in keywords if contains_keyword(text, item["term"])}


def repeated_starts(paragraphs):
    """A narrow comparison signal for edits, not a prose validity rule."""
    text = " ".join(item.text for item in paragraphs)
    sentences = re.split(r"(?<=[.!?])\s+", text)
    starts = [words[0].casefold() for part in sentences if len(words := re.findall(r"\w+", part)) >= 5]
    return Counter(left for left, right in zip(starts, starts[1:]) if left == right)
