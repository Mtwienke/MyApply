import re
from collections.abc import Sequence

from .data import ApplyError, LetterParagraph

ANACISION_STYLE = {
    "use": (
        "Aus den Anacision-Referenzen abgeleiteter redaktioneller Maßstab. "
        "Die Beispiele zeigen nur Stil und Aufbau. Sie sind keine Profilbelege, "
        "dürfen nicht übernommen werden und sagen nichts über die Zielstelle aus."
    ),
    "letter": (
        "Die Motivation beginnt mit einer konkreten Frage oder einem Problem, das die Person "
        "interessiert und das in der Ausschreibung eine Rolle spielt. Die Hauptabsätze zeigen "
        "jeweils eine Erfahrung in Zusammenhang: Was war die Aufgabe, wie ist die Person "
        "vorgegangen und welche Frage oder Erkenntnis verbindet das mit der neuen Stelle? "
        "Der Ausblick führt die Erfahrungen beim neuen Arbeitgeber zusammen. "
        "Beispiel für den Einstieg: «Mich interessiert, bei welchen konkreten Problemen eine "
        "Methode weiterhilft und woran man erkennt, ob ihre Ergebnisse verlässlich sind.»"
    ),
    "cv": (
        "Die wichtigsten Stationen haben jeweils zwei bis drei inhaltlich verschiedene Stichpunkte. "
        "Ein Stichpunkt beginnt mit der konkreten Tätigkeit und nennt den Gegenstand und bei Bedarf "
        "Methode oder Ergebnis. Beispiel: «Testfälle für einen internen Ablauf erstellt und die "
        "Fehlerursachen anhand reproduzierbarer Eingaben untersucht.» Ausbildung, Kenntnisse und "
        "Projekte ergänzen dieses Bild, statt dieselben Aussagen zu wiederholen."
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


def letter_frame_counts(text: str, language="de") -> tuple[int, int]:
    greeting, closing = (EN_GREETING, EN_CLOSING) if language == "en" else (GREETING_LINE, CLOSING_LINE)
    return len(greeting.findall(text)), len(closing.findall(text))


def validate_letter_body(paragraphs: Sequence[LetterParagraph], language="de") -> None:
    sentences = set()
    for paragraph in paragraphs:
        if any(letter_frame_counts(paragraph.text, language)):
            raise ApplyError("Der Briefkörper darf keine Anrede oder Grußformel enthalten; Typst setzt beides.")
        if "\n" in paragraph.text or "\r" in paragraph.text:
            raise ApplyError("Gib pro Textfeld genau einen Absatz ohne Zeilenumbrüche zurück.")
        for sentence in re.split(r"(?<=[.!?])\s+", paragraph.text):
            words = tuple(re.findall(r"\w+", sentence.casefold()))
            if len(words) >= 5 and words in sentences:
                raise ApplyError("Ein Satz erscheint mehrfach im Brief. Gib jedem Absatz eine eigene Aussage.")
            if words:
                sentences.add(words)
