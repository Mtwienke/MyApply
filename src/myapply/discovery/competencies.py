"""Prepare a private, deterministic vocabulary once per search, not once per ad."""

import hashlib
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache

from ..data import SOURCE_MARKER, Profile, load_yaml
from ..skills import SKILLS
from .inventory import Inventory
from .store import digest

DASHES = str.maketrans({"–": "-", "‑": "-", "‐": "-"})


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().translate(DASHES).split())


@lru_cache(maxsize=2048)
def phrases(terms):
    words = sorted(set(terms), key=lambda s: (-len(s), s))
    return re.compile(r"(?<![\w+#])(?:" + "|".join(re.escape(s) for s in words) + r")(?![\w+#]|&\w)")


def negated(text, start, end):
    before = text[:start].rsplit(",", 1)[-1]
    after = text[end:].split(",", 1)[0]
    return bool(
        re.search(
            r"\b(?:no|not(?! only)|without|kein\w*|ohne|nicht(?! nur)|don.t|do not)\s+"
            r"(?:(?:prior|previous|professional|experience|knowledge|of|with|in|any|"
            r"kenntnisse|erfahrung|mit|in|vorherige|proficient|expertise|do|perform|use)\s+){0,5}$",
            before,
        )
        or re.match(
            r"\s+(?:(?:experience|kenntnisse|erfahrung)\s+)?(?:is |sind |ist )?"
            r"(?:not (?:required|needed)|nicht (?:nötig|erforderlich))\b",
            after,
        )
    )


@dataclass(frozen=True)
class Term:
    competency: str
    label: str
    relation: str
    refs: tuple
    context: str


SECTIONS = {
    "roles": "professional",
    "education": "academic",
    "projects": "project",
    "engagement": "voluntary",
    "skills": "skill",
}
TECH = (*SKILLS, "C#", ".NET", "JavaScript", "TypeScript", "React", "R")


def relevant_mention(text, hit):
    if negated(text, *hit.span()):
        return False
    # "Excel in this role" is not spreadsheet experience.
    return hit[0] != "excel" or not re.match(r"\s+(?:at|in|based on|as|when)\b", text[hit.end() :])


def corroborates(pattern, text):
    for hit in pattern.finditer(text):
        aspiration = re.search(
            r"\b(?:want to learn|interested in(?: learning)?|would like to learn|"
            r"möchte|interesse an|wunsch nach)\s*$",
            text[: hit.start()],
        )
        if not aspiration and relevant_mention(text, hit):
            return True
    return False


def provenance(fact):
    return "documented" if "Z" in fact["source_types"] else "self_reported"


class EvidenceIndex(dict):
    """The dict is the legacy evidence interface. The prepared vocabulary is discovery-only."""

    catalog = None
    fingerprint = None


def prepare(index, search, candidate, root):
    inventory = None
    if path := search.matching.inventory:
        raw = (root / path).read_bytes()
        inventory = Inventory.model_validate_json(raw)
        if candidate is None and (root / ".private/profile.yaml").is_file():
            candidate = load_yaml(root / ".private/profile.yaml", Profile)
        inventory.check_references(candidate)
        unknown = search.matching.evidence_terms.keys() - {s.id for s in inventory.skills}
        if unknown:
            raise ValueError("Unknown evidence_terms competency IDs: " + ", ".join(sorted(unknown)))
        index.fingerprint = hashlib.sha256(raw).hexdigest()
    facts = candidate.evidence(application_only=True) if candidate else {}
    eligible = {
        r: f for r, f in facts.items() if f["section"] in SECTIONS and set(f["source_types"]) <= {"Z", "S"}
    }
    aliases = defaultdict(list)
    for config in (search.synonyms, search.matching.aliases):
        for label, terms in config.items():
            aliases[normalize(label)].extend(terms)

    vocabulary = {}

    def add(key, label, labels, adjacent, refs, context):
        names = {normalize(x) for x in labels}
        for name in sorted(names):
            names.update(normalize(x) for x in aliases[name])
        # A reviewed paraphrase can corroborate an eligible fact, but isn't a vacancy alias.
        evidence_terms = phrases(
            tuple(sorted(names | {normalize(s) for s in search.matching.evidence_terms.get(key, [])}))
        )
        support = []
        for ref, fact in eligible.items():
            if refs is not None and ref not in refs and fact.get("entry_id") not in refs:
                continue
            text = normalize(SOURCE_MARKER.sub("", fact["text"]))
            if not corroborates(evidence_terms, text):
                continue
            kind = SECTIONS[fact["section"]]
            if kind == "skill":
                kind = context or "skill"
                linked = {eligible[r]["section"] for r in fact.get("entry_ids", []) if r in eligible}
                if (
                    kind == "professional"
                    and "roles" not in linked
                    and not re.search(
                        r"\b(?:professionell\w*|beruflich\w*|professional experience)\b", text
                    )
                ):
                    kind = "skill"
            entry_text = normalize(fact.get("context", "") + " " + fact["text"])
            if kind == "project" and (
                context == "academic"
                or re.search(
                    r"\b(?:academic project|semesterprojekt|bachelorarbeit|masterarbeit|thesis)\b",
                    entry_text,
                )
            ):
                kind = "academic_project"
            elif kind == "project" and context == "research":
                kind = "research_project"
            if kind in {"skill", "research", "project", "academic"} and re.search(
                r"\b(?:coursework|im studium|vorlesung|lehrveranstaltungen?|theoretical|theoretisch\w*)\b",
                text,
            ):
                kind = "academic"
            support.append((ref, kind, provenance(fact)))
        for name in sorted(names):
            relation = "DIRECT" if name == normalize(label) else "EQUIVALENT"
            vocabulary.setdefault(name, []).append(Term(key, label, relation, tuple(support), context))
        if adjacent and normalize(adjacent) not in names:
            vocabulary.setdefault(normalize(adjacent), []).append(
                Term(key, label, "TRANSFERABLE", tuple(support), context)
            )

    for skill in inventory.skills if inventory else ():
        labels = [skill.en, skill.de]
        # Parenthesized acronyms such as "(MILP)" are labels, not parent categories.
        labels.extend(re.findall(r"\(([A-Z][A-Z0-9+#]{1,9})\)", skill.en))
        if skill.esco_relation == "close":
            labels.append(skill.esco_label_en)
        add(
            skill.id,
            skill.en,
            labels,
            skill.esco_label_en if skill.esco_relation == "related" else None,
            set(skill.profile_refs),
            skill.context,
        )
    for label in dict.fromkeys(
        [
            *TECH,
            *search.skill_terms,
            *search.matching.aliases,
            *(s for terms in search.qualifications.values() for s in terms),
        ]
    ):
        if normalize(label) not in vocabulary:
            add(label, label, [label], None, None, "")
    for label, rule in search.transferable.items():
        pattern = phrases(tuple(normalize(s) for s in rule.evidence))
        refs = []
        for ref, fact in eligible.items():
            text = normalize(SOURCE_MARKER.sub("", fact["text"]))
            if corroborates(pattern, text):
                refs.append((ref, SECTIONS[fact["section"]], provenance(fact)))
        for role in rule.roles:
            for name in search.aliases(role):
                vocabulary.setdefault(normalize(name), []).append(
                    Term(label, label, "TRANSFERABLE", tuple(refs), "transferable")
                )
    index.catalog = vocabulary, phrases(tuple(sorted(vocabulary)))
    # Section/entry linkage and provenance can change without altering legacy text.
    index.fingerprint = digest(
        index.fingerprint, eligible, {k: [vars(t) for t in v] for k, v in vocabulary.items()}
    )


MANDATORY = re.compile(
    r"\b(?:must(?:-have)?|required|mandatory|minimum|at least|mindestens|zwingend|"
    r"erforderlich|vorausgesetzt|berufserfahrung|voraussetzung)\b"
)
OPTIONAL = re.compile(
    r"\b(?:nice[- ]to[- ]have|optional|preferred|ideally|idealerweise|wünschenswert|"
    r"von vorteil|a plus|bonus)\b"
)
YEARS = re.compile(
    r"\b(?:\d+\+?|several|multiple|mehrere|mehrjährige\w*)\s*(?:years?|jahre\w*)?\s*"
    r"(?:of |an )?(?:professional |industry |berufs)?(?:experience|erfahrung)\b|"
    r"\b\d+\+?\s*(?:years?|jahre\w*)\b"
)
REASON = {
    "UNCONFIRMED": "No corroborating eligible fact for this requirement.",
    "ACADEMIC": "Coursework or academic project; professional practice is not established.",
    "TRANSFERABLE": "Adjacent evidence; the exact requirement is not demonstrated.",
    "EQUIVALENT": "An alternative term is supported by the linked career evidence.",
    "DIRECT": "The named skill is supported by the linked career evidence.",
}
CREDIT = {"DIRECT": 1, "EQUIVALENT": 1, "TRANSFERABLE": 0.3, "ACADEMIC": 0.5, "UNCONFIRMED": 0}
LEVEL = {"unspecified": 0, "optional": 1, "mandatory": 2}
CONTEXT_ORDER = (
    "professional",
    "project",
    "research_project",
    "voluntary",
    "skill",
    "research",
    "transferable",
    "academic_project",
    "academic",
)


def clauses(text):
    section = "unspecified"
    for line in text.splitlines():
        heading = normalize(line.partition(":")[0]).strip(" :•-")
        if re.fullmatch(
            r"(?:your |deine |ihre )?(?:requirements|qualifications|anforderungen|must.haves?|"
            r"qualifikationen|das bringst du mit|nice.to.haves?|preferred qualifications)",
            heading,
        ):
            section = "optional" if OPTIONAL.search(heading) else "mandatory"
            line = line.partition(":")[2]
        # A qualifier after a list applies to the whole list. Split before a new
        # clause only when the earlier one already has its own qualifier.
        for sentence in re.split(r"[;\n!?]|(?<=[\w)])\.(?=\s|$)|\s+(?:but|aber)\s+", line, flags=re.I):
            pieces = re.split(r"(,\s*|\s+(?:and|und)\s+)", sentence, flags=re.I)
            part = pieces[0]
            for separator, piece in zip(pieces[1::2], pieces[2::2]):
                own_level = MANDATORY.search(normalize(part)) or OPTIONAL.search(normalize(part))
                next_level = MANDATORY.search(normalize(piece)) or OPTIONAL.search(normalize(piece))
                if own_level and next_level:
                    yield section, part.strip(" \t•:;")
                    part = piece
                else:
                    part += separator + piece
            yield section, part.strip(" \t•:;")


def assess_term(term, name, original, value, level):
    refs = sorted(term.refs, key=lambda x: (CONTEXT_ORDER.index(x[1]), x[2] != "documented", x[0]))
    contexts = {c for _, c, _ in refs}
    kind = term.relation
    if not refs:
        kind = "UNCONFIRMED"
    elif kind != "TRANSFERABLE" and contexts <= {"academic", "academic_project"}:
        kind = "ACADEMIC"
    elif term.context == "transferable" and not contexts.intersection(
        {"professional", "voluntary", "project"}
    ):
        kind = "TRANSFERABLE"

    professional = re.search(r"\b(?:professional|commercial|berufs)\w*", value)
    insufficient = YEARS.search(value) or professional and "professional" not in contexts
    academic_request = re.search(
        r"\b(?:coursework|academic exposure|studienkenntnisse|grundkenntnisse|grundlagen)\b", value
    )
    supported = bool(kind in {"DIRECT", "EQUIVALENT"} or kind == "ACADEMIC" and academic_request)
    reason = REASON[kind]
    if insufficient:
        reason += " Required professional context or duration is not established."
        supported = False
    if re.search(r"\b(?:expert.level|advanced proficiency|certified|zertifiziert\w*)\b", value):
        reason += " Verify the specified level or credential separately."
        supported = False
    return dict(
        competency=term.label,
        competency_id=term.competency,
        term=name,
        excerpt=original,
        level=level,
        match_type=kind,
        terminology=term.relation,
        classification_context=term.context or None,
        strongest_ref=refs[0][0] if refs else None,
        evidence=[{"id": r, "context": c, "provenance": p} for r, c, p in refs],
        supported=supported,
        explanation=reason,
        review=not supported,
    )


def requirement_priority(item):
    # Retain the strictest requirement, not an easier duplicate mention.
    return LEVEL[item["level"]], item["review"], CREDIT[item["match_type"]]


def requirements(text, catalog):
    vocab, pattern = catalog
    found, waived = {}, {}
    for section, original in clauses(text):
        value = normalize(original)
        level = (
            "optional" if OPTIONAL.search(value) else "mandatory" if MANDATORY.search(value) else section
        )
        negative = re.search(r"\b(?:not (?:required|needed)|nicht (?:nötig|erforderlich))$", value)
        for hit in pattern.finditer(value):
            if negative or negated(value, *hit.span()):
                for term in vocab[hit[0]]:
                    waived[term.competency] = original
                continue
            if not relevant_mention(value, hit):
                continue
            candidates = [assess_term(term, hit[0], original, value, level) for term in vocab[hit[0]]]
            best = max(
                candidates,
                key=lambda x: (x["supported"], CREDIT[x["match_type"]], x["terminology"] != "TRANSFERABLE"),
            )
            key = (best["competency_id"], hit[0] if best["terminology"] == "TRANSFERABLE" else "")
            if key not in found or requirement_priority(best) > requirement_priority(found[key]):
                found[key] = best
    for (key, _), item in found.items():
        if key in waived and item["level"] == "mandatory":
            item.update(review=True, conflicting_excerpt=waived[key])
    return list(found.values())
