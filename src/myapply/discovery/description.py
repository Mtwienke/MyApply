"""Offline evidence of useful vacancy text, independent of candidate preferences."""

import re
from collections import Counter

from .stellenpilot.text import strip_html

VERSION = "employer-text-1"
LEVELS = ("missing", "metadata", "keywords", "summary", "partial", "substantive")
DUTY = re.compile(
    r"\b(?:you (?:will|own|build)|du (?:wirst|entwickelst|analysierst)|develop\w*|implement\w*|"
    r"maintain|design|build|analy[sz]\w*|support|coordinate|prepare|test|document|"
    r"entwickel\w*|erstell\w*|konzipier\w*|prüf\w*|gestalt\w*|betreu\w*|unterstütz\w*|planst)\b",
    re.I,
)
TASKS = re.compile(
    r"^(?:(?:your|deine|ihre) )?(?:tasks|responsibilities|what you.ll do|aufgaben|tätigkeiten)\b", re.I
)
QUAL = re.compile(
    r"^(?:(?:your|dein|ihr) )?(?:profil|anforderungen|qualifications|requirements|das bringst du)\b", re.I
)
OTHER = re.compile(
    r"^(?:about us|our mission|our company|who we are|we (?:are|develop|build|design)\b|"
    r"über uns|unser unternehmen|wir (?:sind|entwickeln|bauen)|benefits|wir bieten|"
    r"equal opportunity|privacy policy)",
    re.I,
)


def quality(text, provider=""):
    clean = strip_html(text) if re.search(r"<[a-zA-Z/]", text) else text
    lines = [line.strip(" •-\t") for line in re.split(r"\n|(?<=[.!?])\s+", clean)]
    unique = list(dict.fromkeys(x for x in lines if x))
    section = ""
    duties = qualifications = sentences = 0
    for line in unique:
        if TASKS.match(line):
            section = "tasks"
        elif QUAL.match(line):
            section = "qualifications"
        elif OTHER.match(line):
            section = "other"
        elif section == "other" and re.match(r"(?:you will|you'll|du wirst|sie werden)\b", line, re.I):
            section = "tasks"
        words = re.findall(r"\w+", line)
        if len(words) >= 4 and section != "other":
            sentences += 1
            duties += bool((section == "tasks" or DUTY.search(line)) and section != "qualifications")
            qualifications += bool(
                section == "qualifications"
                or re.search(
                    r"\b(?:required|experience with|kenntnisse|erfahrung mit|vorausgesetzt)\b", line, re.I
                )
            )
    counts = dict(
        distinct_lines=len(unique),
        duties=duties,
        qualifications=qualifications,
        meaningful_clauses=sentences,
        characters=sum(map(len, unique)),
    )
    reasons = []
    if not unique:
        level = "missing"
    elif provider == "workingstudentjobs" or all(
        re.match(
            r"^(?:location|standort|arbeitgeber|company|salary|gehalt|employment|arbeitszeit|field|skills)\s*:",
            x,
            re.I,
        )
        for x in unique
    ):
        level = "metadata"
        reasons.append("structured listing fields without the posting body")
    elif duties >= 3 or duties >= 1 and qualifications and sentences >= 3:
        level = "substantive"
    elif duties or qualifications:
        level = "partial"
    elif not sentences or len(unique) == 1 and not re.search(r"[.!?]", unique[0]) and "," in unique[0]:
        level = "keywords" if not any(OTHER.match(x) for x in unique) else "summary"
    else:
        level = "summary"
    reasons.append(f"{duties} distinct duty clauses; {qualifications} qualification clauses")
    if Counter(lines).most_common(1)[0][1] > 1:
        reasons.append("repeated passages counted once")
    return dict(level=level, sufficient=level == "substantive", reasons=reasons, **counts)
