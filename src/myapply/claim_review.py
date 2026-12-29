"""Conservative review prompts for cited claims. A link is not proof of entailment."""

import re

from .coverage import contains_keyword as mentions
from .data import CV_SECTIONS
from .skills import SKILLS

PRO = r"professional(?:ly)?|berufserfahrung|beruflich|im beruf|employed"
STUDY = r"thesis|bachelorarbeit|masterarbeit|studium|coursework"
SCOPE = r"\b(?:led|managed|responsible for|leitete|verantwortete|führung|führte ein team)\b"
DEGREE = r"graduated|earned|abgeschlossen|abschluss erworben"
RESEARCH = r"research|forschung"
DURATION = (
    r"\b(\d+|one|two|three|four|five|ein|zwei|drei|vier|fünf)\s+(years?|months?|jahre?n?|monate?n?)\b"
)
LANGUAGES = [r"\b(english|englisch)\b", r"\b(german|deutsch)\b", r"\b(french|französisch)\b"]
LEVEL = r"\b(?:[abc][12]|fluent|native|fließend|verhandlungssicher)\b"
NUMBER = r"(?<!\w)\d+(?:[.,]\d+)?%?"
ACTION = (
    r"\b(?:used|built|developed|implemented|created|worked|entwickelt|umgesetzt|eingesetzt|gearbeitet)\b"
)


def classify(text, refs, evidence):
    def has(pattern, value):
        return bool(re.search(pattern, value, re.I))

    cited = [evidence[k] for k in refs if k in evidence]
    facts = [" ".join((f.get("context", ""), f["text"])) for f in cited]
    terms = [t for t in SKILLS if mentions(text, t)]
    if not has("|".join((PRO, SCOPE, DEGREE, RESEARCH, NUMBER, ACTION, DURATION, LEVEL)), text):
        if not terms or has("möchte|would like|interessiert|keen to|einarbeiten", text):
            return "style", []
    if not facts or len(cited) != len(refs):
        return "unsupported", ["missing_evidence"]
    reasons = []
    if has(PRO, text):
        facts = [fact for fact, source in zip(facts, cited) if source["section"] == "roles"]
        if not facts:
            return "unsupported", ["professional_scope"]
    if has(STUDY, text) and not any(has(STUDY, f) for f in facts):
        reasons.append("academic_scope")
    for term in terms:
        if not any(mentions(f, term) for f in facts):
            reasons.append("skill")
    for pattern, reason in [
        (SCOPE, "responsibility"),
        (DEGREE, "degree_completion"),
        (RESEARCH, "research"),
    ]:
        if has(pattern, text) and not any(has(pattern, f) for f in facts):
            reasons.append(reason)
    for match in re.finditer(DURATION, text, re.I):
        if not any(
            match[0].lower() in f.lower() and all(mentions(f, term) for term in terms) for f in facts
        ):
            reasons.append("duration")
    for num in re.findall(NUMBER, text):
        if not any(num in re.findall(NUMBER, f) for f in facts):
            reasons.append("date" if re.fullmatch("20[0-9]{2}", num) else "number")
    for language in LANGUAGES:
        for clause in re.split(r"[,;]", text):
            if not has(language, clause):
                continue
            levels = {
                x.lower()
                for fact in facts
                for part in re.split(r"[,;]", fact)
                if has(language, part)
                for x in re.findall(LEVEL, part, re.I)
            }
            for level in re.findall(LEVEL, clause, re.I):
                if level.lower() not in levels:
                    if levels:
                        return "contradiction", ["language_level"]
                    reasons.append("language_level")
    if "degree_completion" in reasons and any(has("laufend|in progress|ongoing", f) for f in facts):
        return "contradiction", reasons
    if reasons:
        return "unsupported", sorted(set(reasons))
    if has(ACTION, text) and (not terms or not any(all(mentions(f, t) for t in terms) for f in facts)):
        return "ambiguous", ["check_task_context"]
    return "linked", []


def audit_draft(cv, paragraphs, evidence):
    claims = []

    def add(label, claim):
        if claim:
            state, reasons = classify(claim.text, claim.evidence_ids, evidence)
            claims.append(dict(field=label, evidence=claim.evidence_ids, state=state, reasons=reasons))

    if cv:
        for i, item in enumerate([cv.summary, cv.headline, cv.availability, *cv.skills]):
            add(f"cv.field.{i}", item)
        for section in CV_SECTIONS:
            for entry in getattr(cv, section):
                for i, bullet in enumerate(entry.bullets):
                    add(f"cv.{entry.id}.{i}", bullet)
    for i, paragraph in enumerate(paragraphs):
        add(f"letter.{i}", paragraph)
    return claims
