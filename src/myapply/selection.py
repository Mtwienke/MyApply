import math
import re
import unicodedata
from collections import Counter

from .data import SOURCE_MARKER, Offer, Selection

SHORTLIST_LIMIT = 24
STOP_WORDS = frozenset(
    {
        "aber",
        "all",
        "als",
        "am",
        "an",
        "auch",
        "auf",
        "aus",
        "bei",
        "bis",
        "das",
        "dass",
        "dein",
        "deine",
        "dem",
        "den",
        "der",
        "des",
        "die",
        "dir",
        "du",
        "durch",
        "ein",
        "eine",
        "einem",
        "einen",
        "einer",
        "eines",
        "er",
        "es",
        "fur",
        "hat",
        "im",
        "in",
        "ist",
        "mit",
        "nach",
        "oder",
        "sich",
        "sie",
        "sind",
        "sowie",
        "uber",
        "um",
        "und",
        "uns",
        "unter",
        "von",
        "vor",
        "was",
        "wir",
        "zu",
        "zur",
        "zum",
        "the",
        "and",
        "with",
        "for",
        "from",
        "our",
        "you",
        "your",
        "will",
        "are",
        "this",
        "that",
        "have",
        "about",
        "can",
        "their",
        "within",
        "kann",
        "konnen",
        "mindestens",
        "maximal",
        "must",
        "least",
    }
)
WORD = re.compile(r"[^\W_]+[+#]*")
EDUCATION_TERMS = ("stud", "semester", "bachelor", "master", "degree", "universit", "hochschul", "student")
LANGUAGE_TERMS = ("deutsch", "englisch", "german", "english", "sprachkennt", "language")
GENERIC_PROJECT_TERMS = frozenset(
    {
        "arbeit",
        "arbeiten",
        "aufgabe",
        "aufgaben",
        "beispiel",
        "entwicklung",
        "erfahrung",
        "erfahrungen",
        "interesse",
        "kenntnisse",
        "praxis",
        "praktisch",
        "praktische",
        "projekt",
        "projekte",
        "projekten",
        "software",
        "studium",
        "technik",
        "technisch",
        "technische",
        "team",
    }
)
PROJECT_ACTIONS = (
    "abgestimmt",
    "analys",
    "aufbereitet",
    "aufgebaut",
    "ausgewertet",
    "definiert",
    "durchgefuhrt",
    "eingefuhrt",
    "entworfen",
    "entwickelt",
    "erstellt",
    "evaluiert",
    "experiment",
    "generiert",
    "getestet",
    "implementier",
    "koordiniert",
    "modelliert",
    "organisiert",
    "programmiert",
    "untersucht",
    "verarbeit",
    "built",
    "created",
    "deployed",
    "designed",
    "developed",
    "implemented",
    "tested",
)
CV_ACTIONS = PROJECT_ACTIONS + (
    "anwendung",
    "bugfix",
    "dokumentier",
    "entwicklung",
    "erfass",
    "forder",
    "planung",
    "pflege",
    "pipeline",
    "programmier",
    "protokoll",
    "tagesordn",
    "testen",
    "vernetz",
)
# A posting may name the responsibility while the profile describes the work that supports it.
# These matches are transferable evidence, not proof of the advertised responsibility.
WORK_ACTIVITIES = (
    (
        ("projektmanagement", "projektkoordination", "ansprech", "stakeholder", "abstimm", "coordination"),
        (
            "koordini",
            "koordina",
            "abstimm",
            "vermittl",
            "beteilig",
            "schnittstell",
            "ansprech",
            "stakeholder",
        ),
    ),
    (
        (
            "projektmanagement",
            "projektplanung",
            "entscheidungsvorlag",
            "sitzung",
            "meeting",
            "documentation",
        ),
        (
            "sitzungsagend",
            "agend",
            "tagesordn",
            "sitzungsprotokoll",
            "protokoll",
            "dokumentier",
            "dokumentat",
            "vereinbarung",
            "minutes",
        ),
    ),
    (
        ("bericht", "managementbericht", "report", "kennzahl", "dashboard", "entscheidungsvorlag"),
        (
            "bericht",
            "report",
            "ubersicht",
            "excel",
            "datenerfass",
            "datenaufbereit",
            "kennzahl",
            "dashboard",
        ),
    ),
    (
        ("prozessablauf", "geschaftsprozess", "prozessdokument", "prozesseinf", "handover", "workflow"),
        (
            "tagesordn",
            "sitzungsagend",
            "agend",
            "sitzungsprotokoll",
            "protokoll",
            "ubergab",
            "dokumentier",
            "minutes",
            "handover",
        ),
    ),
    (
        ("automatis", "automat", "standardsoftware", "deployment"),
        ("pipeline", "automatisier", "deployment"),
    ),
    (
        ("entscheidungsvorlag", "entscheidungsgrundlag", "entscheidungshilf", "decision"),
        ("szenari", "simulat", "experiment", "vorhersag", "modellier", "evaluiert", "forecast"),
    ),
)


def _terms(text: str) -> set[str]:
    folded = unicodedata.normalize("NFKD", text.casefold())
    folded = "".join(char for char in folded if not unicodedata.combining(char))
    return {word for word in WORD.findall(folded) if len(word) >= 2 and not word.isdecimal()} - STOP_WORDS


def coverage_candidates(criteria, evidence, shortlisted, *, limit=24):
    """Look across the profile for a small, separate set of candidates for each criterion."""
    terms_by_id = {
        ref: _terms(SOURCE_MARKER.sub("", item["text"])) - GENERIC_PROJECT_TERMS
        for ref, item in evidence.items()
        if set(item["source_types"]) <= {"Z", "S"}
    }
    frequency = Counter(term for terms in terms_by_id.values() for term in terms)
    added = {}
    for criterion in sorted(criteria, key=lambda criterion: criterion.priority != "required"):
        terms = _terms(criterion.text)
        scores = {
            ref: sum(1 / frequency[term] for term in sorted(terms & candidate))
            for ref, candidate in terms_by_id.items()
        }
        ranked = sorted(
            scores, key=lambda ref: (scores[ref], "Z" in evidence[ref]["source_types"]), reverse=True
        )
        for ref in ranked[:2]:
            if scores[ref] and ref not in shortlisted:
                added[ref] = evidence[ref]
                if len(added) == limit:
                    return added
    return added


def cv_portfolio(evidence: dict, job_evidence: dict) -> dict[str, list[str]]:
    """Choose small work samples for the CV independently of job-keyword overlap."""
    projects: dict[str, list[str]] = {}
    for ref, item in evidence.items():
        if item["section"] != "projects" or "entry_id" not in item:
            continue
        if not set(item["source_types"]) <= {"Z", "S"}:
            continue
        terms = _terms(SOURCE_MARKER.sub("", item["text"]))
        if any(term.startswith(PROJECT_ACTIONS) for term in terms):
            projects.setdefault(item["entry_id"], []).append(ref)

    def rank(entry_id):
        refs = projects[entry_id]
        direct = entry_id in job_evidence or any(ref in job_evidence for ref in refs)
        return direct, min(len(refs), 3), sum("Z" in evidence[ref]["source_types"] for ref in refs)

    selected = sorted(projects, key=rank, reverse=True)[:3]
    return {
        entry_id: sorted(
            projects[entry_id],
            key=lambda ref: (ref in job_evidence, "Z" in evidence[ref]["source_types"]),
            reverse=True,
        )[:3]
        for entry_id in selected
    }


def cv_entry_details(evidence: dict, job_evidence: dict) -> dict[str, list[str]]:
    """Keep enough concrete context to describe the shortlisted roles and activities."""
    entries = {}
    shortlisted = {item.get("entry_id", ref) for ref, item in job_evidence.items()}
    for ref, item in evidence.items():
        if item["section"] not in ("roles", "education", "engagement") or "entry_id" not in item:
            continue
        if not set(item["source_types"]) <= {"Z", "S"}:
            continue
        terms = _terms(SOURCE_MARKER.sub("", item["text"]))
        actions = sum(term.startswith(CV_ACTIONS) for term in terms)
        if actions or item["section"] == "education" and item["entry_id"] in shortlisted:
            entries.setdefault(item["entry_id"], []).append((ref, actions))

    def rank(entry_id):
        refs = entries[entry_id]
        documented = sum("Z" in evidence[ref]["source_types"] for ref, _ in refs)
        return entry_id in shortlisted, min(documented, 3), min(len(refs), 4)

    chosen = {}
    for section, limit in (("roles", 4), ("education", 3), ("engagement", 3)):
        candidates = sorted(
            (ref for ref in entries if evidence[ref]["section"] == section),
            key=rank,
            reverse=True,
        )[:limit]
        for entry_id in candidates:
            refs = sorted(
                entries[entry_id],
                key=lambda pair: (
                    "Z" in evidence[pair[0]]["source_types"],
                    pair[1],
                    pair[0] in job_evidence,
                ),
                reverse=True,
            )
            chosen[entry_id] = [ref for ref, _ in refs[: 5 if section == "roles" else 3]]
    return chosen


def _include_linked_role_details(relevant, priority, evidence, terms_by_id):
    """Keep concrete role records that explain a shortlisted, explicitly linked skill."""
    linked_skills = [ref for ref in relevant if evidence[ref].get("entry_ids")]
    protected = set(priority) | set(linked_skills)
    for ref in linked_skills:
        skill_terms = terms_by_id[ref] - GENERIC_PROJECT_TERMS
        candidates = []
        for detail, item in evidence.items():
            if item.get("entry_id") not in evidence[ref]["entry_ids"] or detail in relevant:
                continue
            sources = set(item.get("source_types", ["S"]))
            if not sources <= {"S", "Z"}:
                continue
            overlap = len(skill_terms & terms_by_id[detail])
            if overlap:
                candidates.append((detail, ("Z" in sources, overlap)))
        candidates.sort(key=lambda candidate: candidate[1], reverse=True)

        for detail, _ in candidates[:2]:
            if len(relevant) >= SHORTLIST_LIMIT:
                displaced = next((item for item in reversed(relevant) if item not in protected), None)
                if displaced is None:
                    return
                relevant.remove(displaced)
            relevant.insert(relevant.index(ref) + 1, detail)
            protected.add(detail)


def shortlist_evidence(offer: Offer, evidence: dict) -> Selection:
    """Rank verified-profile excerpts against the posting without a model call."""
    task_terms = _terms(" ".join(item.text for item in offer.tasks))
    requirement_terms = _terms(" ".join(item.text for item in offer.requirements))
    title_terms = _terms(offer.title)
    query = task_terms | requirement_terms | title_terms
    terms_by_id = {ref: _terms(SOURCE_MARKER.sub("", item["text"])) for ref, item in evidence.items()}
    frequencies = Counter(term for terms in terms_by_id.values() for term in terms)
    weights = {
        term: math.log1p(len(evidence) / frequencies[term])
        * (1.3 if term in task_terms or term in title_terms else 1)
        for term in query
        if frequencies[term]
    }

    def score(ref):
        shared = terms_by_id[ref] & weights.keys()
        if evidence[ref]["section"] == "projects":
            shared -= GENERIC_PROJECT_TERMS
        return sum(weights[term] for term in sorted(shared))

    scores = {ref: score(ref) for ref in evidence}
    ranked = sorted(scores, key=scores.__getitem__, reverse=True)
    relevant = []
    if any(term.startswith(EDUCATION_TERMS) for term in query):
        education = [
            ref
            for ref in ranked
            if evidence[ref]["section"] == "education" and not evidence[ref].get("entry_id")
        ]
        relevant.extend(education[:2])
    if any(term.startswith(LANGUAGE_TERMS) for term in task_terms | requirement_terms):
        languages = [
            ref
            for ref in ranked
            if evidence[ref]["section"] == "skills"
            and any(term.startswith(LANGUAGE_TERMS) for term in terms_by_id[ref])
        ]
        relevant.extend(languages[:3])
    if "profile-availability" in evidence:
        relevant.append("profile-availability")

    for offer_prefixes, evidence_prefixes in WORK_ACTIVITIES:
        if not any(term.startswith(offer_prefixes) for term in task_terms | title_terms):
            continue
        candidates = []
        for ref, item in evidence.items():
            if item["section"] not in ("roles", "engagement", "projects") or not item.get("entry_id"):
                continue
            source_types = set(item.get("source_types", ["S"]))
            if not source_types <= {"S", "Z"}:
                continue
            matches = sum(term.startswith(evidence_prefixes) for term in terms_by_id[ref])
            if matches:
                candidates.append((ref, (matches, "Z" in source_types, scores[ref])))
        candidates.sort(key=lambda candidate: candidate[1], reverse=True)
        by_entry = {}
        for ref, _ in candidates:
            by_entry.setdefault(evidence[ref].get("entry_id", ref), ref)
        relevant.extend(ref for ref in list(by_entry.values())[:2] if ref not in relevant)

    priority = tuple(relevant)
    goals = 0
    for ref in ranked:
        if len(relevant) == SHORTLIST_LIMIT or scores[ref] == 0:
            break
        if ref in relevant:
            continue
        if evidence[ref]["section"] == "goals":
            if goals >= 4:
                continue
            goals += 1
        relevant.append(ref)
    if not relevant or relevant == ["profile-availability"]:
        # Sparse postings may have no shared terms. Use a small baseline of concrete experience.
        baseline = [
            ref
            for ref, item in evidence.items()
            if item["section"] in ("roles", "education", "engagement", "skills")
        ]
        relevant.extend(ref for ref in (baseline or list(evidence))[:6] if ref not in relevant)
    _include_linked_role_details(relevant, priority, evidence, terms_by_id)
    return Selection(evidence_ids=relevant)
