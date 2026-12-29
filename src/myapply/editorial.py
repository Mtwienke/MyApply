import re
from collections.abc import Sequence
from typing import Annotated, Literal

from pydantic import Field

from .coverage import contains_keyword, keyword_text
from .data import ApplyError, Detail, Letter, LetterParagraph, LetterPlan, Record

Grade = Annotated[int, Field(ge=0, le=2)]


class LetterOption(Record):
    plan: LetterPlan
    role_fit: Grade
    substance: Grade
    concrete_evidence: Grade
    motivation_fit: Grade
    rationale: Detail

    @property
    def score(self) -> int:
        return 2 * self.role_fit + self.substance + self.concrete_evidence + self.motivation_fit


class LetterOptions(Record):
    options: list[LetterOption] = Field(min_length=1, max_length=3)


class EditorialFinding(Record):
    quote: Detail
    problem: Detail
    correction: Detail


class EditorialCritique(Record):
    decision: Literal["keep", "edit", "replan", "restart"]
    findings: list[EditorialFinding] = Field(max_length=5)


class EditorialComparison(Record):
    preference: Literal["a", "b", "tie"]
    reason: Detail


class LetterProse(Record):
    body: list[LetterParagraph] = Field(min_length=2, max_length=6)


class LetterProseComparison(EditorialComparison):
    content_preserved: bool


def verify_critique(critique: EditorialCritique, visible_text: str) -> None:
    if critique.decision != "keep" and not critique.findings:
        raise ApplyError("Begründe die Entscheidung mit einem wörtlichen Zitat aus dem Entwurf.")
    visible = keyword_text(visible_text)
    for finding in critique.findings:
        if keyword_text(finding.quote) not in visible:
            raise ApplyError("Zitiere die betreffende Stelle exakt aus dem Entwurf.")


ANACISION_STYLE = {
    "use": (
        "Aus den Anacision-Referenzen abgeleiteter redaktioneller Maßstab. "
        "Die Beispiele zeigen nur Stil und Aufbau. Sie sind keine Profilbelege, "
        "dürfen nicht übernommen werden und sagen nichts über die Zielstelle aus."
    ),
    "letter": (
        "Die Anacision-Referenz entwickelt einen Gedanken über den ganzen Brief. Auf die "
        "Frage nach der Verlässlichkeit einer Methode folgt ein Beispiel dafür, was die Person "
        "selbst überprüft hat und weshalb gerade diese Frage sie interessiert. Daraus ergibt sich "
        "der Bezug zum praktischen Einsatz. Übertrage diesen Zusammenhang auf die aktuelle Stelle. "
        "Eine Frage als Einstieg ist möglich. Formuliere in einfachen, konkreten Sätzen."
    ),
    "cv": (
        "Die wichtigsten Stationen haben jeweils zwei bis drei inhaltlich verschiedene Stichpunkte. "
        "Ein Stichpunkt beginnt mit der konkreten Tätigkeit und nennt den Gegenstand und bei Bedarf "
        "Methode oder Ergebnis. Beispiel: «Testfälle für einen internen Ablauf erstellt und die "
        "Fehlerursachen anhand reproduzierbarer Eingaben untersucht.» Der Leitsatz zeigt die "
        "persönliche fachliche Ausrichtung. Die Kenntnisse stehen in beschrifteten Gruppen, "
        "zum Beispiel «Datenbanken» mit «SQL-Grundkenntnisse (Studium)»."
    ),
}

GREETING_LINE = re.compile(
    r"^[ \t]*(?:\*{1,2})?(?:sehr[ \t]+geehrt\w*\b|"
    r"lieb(?:e|er|es)[ \t]+(?:frau\b|herrn?\b|[\w-]*team\b)|(?:guten[ \t]+tag|hallo)\b)",
    re.IGNORECASE | re.MULTILINE,
)
CLOSING_LINE = re.compile(
    r"(?:^[ \t]*|(?<=[.!?])[ \t]+)(?:\*{1,2})?(?:mit[ \t]+(?:freundlichen|besten|herzlichen)[ \t]+gr[üu](?:ß|ss)en"
    r"|mit[ \t]+freundlichem[ \t]+gru(?:ß|ss)|(?:beste|viele|freundliche|herzliche|liebe)[ \t]+gr[üu](?:ß|ss)e)\b",
    re.IGNORECASE | re.MULTILINE,
)
EN_GREETING = re.compile(r"^[ \t]*(?:dear[ \t]+|to whom it may concern\b)", re.IGNORECASE | re.MULTILINE)
EN_CLOSING = re.compile(
    r"(?:^[ \t]*|(?<=[.!?])[ \t]+)(?:kind regards|best regards|sincerely|yours (?:faithfully|sincerely))\b",
    re.IGNORECASE | re.MULTILINE,
)
WORKING_HOURS = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:wochenstunden|stunden pro woche|hours (?:per|a) week)\b", re.I
)
SENTENCE_BREAK = re.compile(r"(?<=[^\W\d_]{2}[.!?])\s+(?=[^\W\d_])")


def letter_surface_issues(letter: Letter, title: str) -> list[str]:
    text = " ".join(paragraph.text for paragraph in letter.paragraphs())
    issues = []
    if len(title.split()) >= 3 and contains_keyword(text, title):
        issues.append("Die vollständige Stellenbezeichnung steht bereits im Betreff.")
    if len(WORKING_HOURS.findall(text)) > 1:
        issues.append("Nenne die Wochenstunden einmal in einem einzigen Satz unter availability.")
    previous = set()
    for sentence in SENTENCE_BREAK.split(text):
        modals = set(re.findall(r"\b(?:möchte ich|ich möchte|i would like to)\b", sentence.casefold()))
        concepts = {"möchte" if "möchte" in modal else modal for modal in modals}
        if previous & concepts:
            issues.append("Formuliere die aufeinanderfolgenden Sätze mit «möchte» oder «would like to» um.")
            break
        previous = concepts
    return issues


def letter_frame_counts(text: str, language="de") -> tuple[int, int]:
    greeting, closing = (EN_GREETING, EN_CLOSING) if language == "en" else (GREETING_LINE, CLOSING_LINE)
    return len(greeting.findall(text)), len(closing.findall(text))


def validate_letter_body(paragraphs: Sequence[LetterParagraph], language="de") -> None:
    sentences = set()
    for paragraph in paragraphs:
        if any(letter_frame_counts(paragraph.text, language)):
            raise ApplyError(
                "Der Briefkörper darf keine Anrede oder Grußformel enthalten; Typst setzt beides."
            )
        if "\n" in paragraph.text or "\r" in paragraph.text:
            raise ApplyError("Gib pro Textfeld genau einen Absatz ohne Zeilenumbrüche zurück.")
        for sentence in re.split(r"(?<=[.!?])\s+", paragraph.text):
            words = tuple(re.findall(r"\w+", sentence.casefold()))
            if len(words) >= 5 and words in sentences:
                raise ApplyError(
                    "Ein Satz erscheint mehrfach im Brief. Gib jedem Absatz eine eigene Aussage."
                )
            if words:
                sentences.add(words)
