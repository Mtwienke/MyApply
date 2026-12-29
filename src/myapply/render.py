import json
import re
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .data import (
    CV_SECTIONS,
    RESTRICTED_MARKER,
    SOURCE_MARKER,
    ApplyError,
    JobIssue,
    atomic_write,
    verbatim_evidence,
)
from .editorial import letter_frame_counts

LABELS = {
    "de": {
        "cv": "Lebenslauf",
        "letter": "Motivationsschreiben",
        "roles": "Berufserfahrung",
        "education": "Studium",
        "skills": "Kenntnisse",
        "projects": "Ausgewählte Projekte",
        "engagement": "Verantwortung und Engagement",
        "availability": "Verfügbarkeit",
        "photo": "Bewerbungsfoto",
        "subject": "Bewerbung als {title}",
        "greeting": "Sehr geehrtes Recruiting-Team,",
        "closing": "Mit freundlichen Grüßen",
        "recipient": "Recruiting-Team",
        "date": "%d.%m.%Y",
    },
    "en": {
        "cv": "CV",
        "letter": "Motivation letter",
        "roles": "Experience",
        "education": "Education",
        "skills": "Skills",
        "projects": "Selected projects",
        "engagement": "Other responsibilities",
        "availability": "Availability",
        "photo": "Applicant photograph",
        "subject": "Application for {title}",
        "greeting": "Dear Hiring Team,",
        "closing": "Kind regards",
        "recipient": "Hiring Team",
        "date": "%d %B %Y",
    },
}


def _links(links, clean):
    return [
        {"label": clean(item.label), "url": item.url}
        for item in links
        if verbatim_evidence(item.label) and not SOURCE_MARKER.search(item.url)
    ]


def _final_text(value, references):
    if value is None:
        return None
    if RESTRICTED_MARKER.search(value):
        raise ApplyError(
            "Application text contains an [INTERN] or [O] annotation; review it before export."
        )

    def remove_reference(match):
        text = match[1] or match[2]
        refs = {part.strip().strip("`") for part in re.split("[,;]", text)}
        allowed = references | {"Z", "S", "D", "I", "O", "INTERN"} if match[1] else references
        if not refs <= allowed:
            return match[0]
        if refs & {"O", "INTERN"}:
            raise ApplyError(
                "Application text contains an [INTERN] or [O] annotation; review it before export."
            )
        return ""

    value = SOURCE_MARKER.sub("", value)
    value = re.sub(r"\[([^\[\]\n]+)\]|`([^`\n]+)`", remove_reference, value)
    value = re.sub(r" {2,}", " ", value).strip()
    return re.sub(r" +([.,;:!?])", r"\1", value)


PERIOD_SOURCE = re.compile(r"\(\s*(?:(?:Anfang|Ende)\s+)?laut\b[^)]*\)", re.IGNORECASE)
PERIOD_NOTE = re.compile(
    r"\b(?:offen|nicht belegt|nicht bekannt|noch (?:prüfen|erfragen|zu klären))\b", re.IGNORECASE
)


def cv_entry_fields(entry, references):
    def clean(value):
        return _final_text(value, references)

    period = clean(entry.period)
    if period:
        parts = re.split(r"\s*;\s*|,\s+(?=genau)", PERIOD_SOURCE.sub("", period))
        period = "; ".join(part.strip() for part in parts if part.strip() and not PERIOD_NOTE.search(part))
    return {
        "title": clean(entry.title),
        "organization": clean(entry.organization),
        "period": period or None,
        "links": _links(entry.links, clean),
    }


def cv_content(cv, entries, references, *, include_link_urls=False):
    """Assemble the same CV text for the reviewer and Typst."""

    def text(claim):
        return _final_text(claim.text, references) if claim else None

    content = {
        "headline": text(cv.headline),
        "availability": text(cv.availability),
        "summary": text(cv.summary),
        "skills": [
            {"category": _final_text(skill.category, references), "text": text(skill)}
            for skill in cv.skills
        ],
        "portfolio_focus": cv.portfolio_focus,
    }
    for section in CV_SECTIONS:
        selected = {item.id: item for item in getattr(cv, section)}
        content[section] = []
        order = selected if section in ("projects", "engagement") else entries[section]
        for entry_id in order:
            if entry_id not in selected or entry_id not in entries[section]:
                continue
            fields = entries[section][entry_id]
            links = fields["links"]
            if not include_link_urls:
                links = [{"label": link["label"]} for link in links]
            content[section].append(
                {
                    **fields,
                    "links": links,
                    "bullets": [text(bullet) for bullet in selected[entry_id].bullets],
                }
            )
    work_samples = content["projects"] + content["engagement"]
    content["separate_portfolio_page"] = (
        len(content["roles"]) + len(content["education"]) >= 3
        and len(work_samples) >= 2
        and sum(len(entry["bullets"]) for entry in work_samples) >= 4
    )
    return content


def _photo_path(root, filename):
    private = (root / ".private").resolve()
    photo = (private / filename).resolve()
    if not photo.is_relative_to(private) or not photo.is_file():
        raise ApplyError("The configured CV photo must exist inside .private.")
    if photo.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
        raise ApplyError("Use a JPEG, PNG, or WebP CV photo.")
    return photo


def render(
    root,
    folder,
    run,
    contact,
    offer,
    draft,
    *,
    cv_entries,
    references,
    reusable_pdf=None,
    letter=None,
    keep_sources=False,
):
    typst = shutil.which("typst")
    if not typst:
        raise JobIssue(
            "typst_unavailable", "Typst was not found. Check PATH before retrying.", needs_input=True
        )
    labels = LABELS[run.language]

    def clean(value):
        return _final_text(value, references)

    photo = _photo_path(root, contact.photo) if contact.photo and not reusable_pdf else None
    cv_data = (
        {"headline": None}
        if reusable_pdf
        else cv_content(draft.cv, cv_entries, references, include_link_urls=True)
    )
    data = {
        "lang": run.language,
        "labels": labels,
        "name": clean(contact.name),
        "email": contact.email,
        "links": _links(contact.links, clean),
        "photo": f"photo{photo.suffix.lower()}" if photo else None,
        **cv_data,
        "company": clean(offer.company),
        "subject": labels["subject"].format(title=clean(offer.title)),
        "date": run.date.strftime(labels["date"]),
        "paragraphs": [clean(item.text) for item in (draft.letter if draft else letter)],
    }

    notes = []
    with TemporaryDirectory(prefix=".render-", dir=folder) as directory:
        staging = Path(directory)
        templates = files("myapply").joinpath("templates")
        if photo:
            shutil.copyfile(photo, staging / data["photo"])
        atomic_write(staging / "data.json", json.dumps(data, ensure_ascii=False))
        (staging / "common.typ").write_bytes(templates.joinpath("common.typ").read_bytes())
        documents = (("lebenslauf", labels["cv"], 2), ("motivationsschreiben", labels["letter"], 1))
        for stem, label, target_pages in documents:
            source = f"{stem}.typ"
            target = f"{stem}.pdf"
            try:
                if stem == "lebenslauf" and reusable_pdf:
                    shutil.copyfile(reusable_pdf, staging / target)
                else:
                    (staging / source).write_bytes(templates.joinpath(source).read_bytes())
                    command = [typst, "compile", "--root", ".", "--ignore-system-fonts", source, target]
                    subprocess.run(
                        command, cwd=staging, capture_output=True, text=True, timeout=60, check=True
                    )
                pdf = PdfReader(staging / target)
                pages = len(pdf.pages)
                if stem == "motivationsschreiben":
                    text = "\n".join(page.extract_text() or "" for page in pdf.pages)
                    if letter_frame_counts(text, run.language) != (1, 1):
                        raise ApplyError(
                            "The rendered letter must contain exactly one greeting and one sign-off."
                        )
            except subprocess.CalledProcessError as exc:
                raise JobIssue(
                    "compilation_failed", f"Typst could not render {label}:\n{exc.stderr.strip()}"
                ) from None
            except (OSError, subprocess.TimeoutExpired, PdfReadError):
                raise JobIssue(
                    "compilation_failed", f"Could not finish rendering and checking {label}."
                ) from None
            if pages > target_pages:
                notes.append(f"{label}: {pages} Seiten (Ziel: höchstens {target_pages}). Layout prüfen.")
        for stem, _, _ in documents:
            (staging / f"{stem}.pdf").replace(folder / f"{stem}.pdf")
        if keep_sources:
            sources = folder / "typst"
            sources.mkdir(mode=0o700, exist_ok=True)
            for path in staging.iterdir():
                path.replace(sources / path.name)
    return notes
