"""Excerpt-based activity and growth fit. Unobserved groups retain their budget."""

import re

from .competencies import negated, normalize, phrases

TASK_HEADING = re.compile(
    r"^(?:your |deine |ihre )?(?:tasks|responsibilities|aufgaben|tätigkeiten|"
    r"what you.ll do|what you will do|was du machst|das machst du|role\b)",
    re.I,
)
OTHER = re.compile(
    r"^(?:about us|about the company|who we are|we are\b|our company|our mission|"
    r"we specialize|unser unternehmen|über uns|wir sind|"
    r"equal opportunity|privacy policy|datenschutz|requirements|qualifications|qualifikation|"
    r"anforderungen|dein profil|your profile|nice.to.have|what you bring|das bringst du)",
    re.I,
)
BENEFIT = re.compile(
    r"^(?:benefits|what we offer|wir bieten|was wir bieten|das bieten wir|deine vorteile)", re.I
)
ACTION = re.compile(
    r"\b(?:you will|you.ll|du|sie werden|your (?:work|focus)|dein\w* (?:schwerpunkt|arbeit))\b|"
    r"^(?:develop|design|build|gather|implement|analyse|analyze|translate|work|lead|"
    r"maintain|identify|assess|evaluate|perform|conduct)\s",
    re.I,
)
PRIMARY = re.compile(
    r"\b(?:main(?:ly)?|primary|primarily|predominantly|exclusively|mostly|"
    r"schwerpunkt|überwiegend|hauptsächlich|ausschließlich)\b"
)
INCIDENTAL = re.compile(r"\b(?:occasionally|occasional|sometimes|gelegentlich|bei bedarf)\b")


def passages(description):
    tasks, growth = [], []
    section = "unknown"
    for line in description.splitlines():
        line = line.strip(" \t•*-")
        for clause in re.split(r"(?<=[\w)])\.(?:\s+|$)|[;!?]", line):
            if TASK_HEADING.match(clause):
                if section == "unknown":
                    tasks.clear()
                section = "tasks"
            elif BENEFIT.match(clause):
                section = "benefits"
            elif OTHER.match(clause):
                section = "other"
            if section == "tasks" or section == "unknown" and ACTION.search(clause):
                tasks.append(clause)
            if section != "other":
                growth.append(clause)
    return tasks, growth


def signals(groups, excerpts, *, used=()):
    observations = []
    score = coverage = 0.0
    budget = sum(group.weight for group in groups.values())
    for label, group in groups.items():
        strongest = {}
        seen = set()
        for direction, terms in (("positive", group.positive), ("negative", group.negative)):
            if not terms:
                continue
            pattern = phrases(tuple(normalize(t) for t in terms))
            for excerpt in excerpts:
                text = normalize(excerpt)
                for match in pattern.finditer(text):
                    if (excerpt, match[0]) in used or negated(text, *match.span()):
                        continue
                    key = (direction, excerpt, match[0])
                    if key in seen:
                        continue
                    seen.add(key)
                    # Frequency belongs to the activity it qualifies, not to the whole ad.
                    prefix = re.split(r"[,;]|\b(?:but|aber)\b", text[: match.start()])[-1]
                    primary = list(PRIMARY.finditer(prefix))
                    incidental = list(INCIDENTAL.finditer(prefix))
                    emphasis = bool(
                        primary and (not incidental or primary[-1].start() > incidental[-1].start())
                    )
                    strength = 1 if emphasis else 0.2 if incidental else 0.7
                    # A minor conflict should not classify the whole role as repetitive.
                    if direction == "negative" and not emphasis:
                        strength *= 0.6
                    record = dict(
                        group=label,
                        direction=direction,
                        term=match[0],
                        excerpt=excerpt,
                        strength=round(strength, 2),
                    )
                    observations.append(record)
                    strongest[direction] = max(record["strength"], strongest.get(direction, 0))
        # Retain all distinct excerpts for inspection; only the strongest on each side scores.
        if strongest:
            score += group.weight * (strongest.get("positive", 0) - strongest.get("negative", 0))
            coverage += group.weight * max(strongest.values())
    return dict(
        fit=round(score / budget, 4) if observations else None,
        coverage=round(coverage / budget, 4) if observations else 0,
        signals=observations,
    )
