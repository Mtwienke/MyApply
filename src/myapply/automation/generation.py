import json
import re
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import Field, StringConstraints
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from ..cli import _configured_model, _private_data
from ..data import (
    RESTRICTED_MARKER,
    ApplyError,
    AutomatedOffer,
    CVCandidate,
    CVChoice,
    JobIssue,
    Record,
    Source,
    Sources,
    atomic_write,
    load,
    load_yaml,
    save,
)
from ..editorial import letter_frame_counts
from ..models import Routing
from ..sources import MAX_TEXT, extract_posting
from ..workflow import Application, Run, profile_hash
from .store import Outcome, output_dir, timestamp
from .worker import MAX_PDF_BYTES, PDF_FILES, REQUIRED_FILES, file_hash


class Snapshot(Record):
    original_url: str
    resolved_url: str
    retrieved_at: datetime
    method: Literal["manual", "json-ld", "html", "text"]
    text: Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEXT)]
    truncated: bool


class Inventory(Record):
    cvs: list[CVCandidate] = Field(max_length=8)


def _snapshot(root, folder, job, *, doh):
    path = folder / ".posting.json"
    if path.exists():
        return load(path, Snapshot)
    if job["input_version"] > 1:
        previous = root / output_dir(job, input_version=job["input_version"] - 1) / path.name
        if previous.is_file() and (previous.parent / "complete").is_file():
            saved = load(previous, Snapshot)
            manual_text = saved.text if saved.method == "manual" else None
            if saved.original_url == job["url"] and job["manual_text"] == manual_text:
                save(path, saved)
                return saved
    posting = extract_posting(job["url"], offer_text=job["manual_text"], doh=doh)
    snapshot = Snapshot(
        original_url=posting.original_url,
        resolved_url=posting.page.url,
        retrieved_at=posting.retrieved_at,
        method=posting.page.method,
        text=posting.page.text[:MAX_TEXT],
        truncated=len(posting.page.text) > MAX_TEXT,
    )
    save(path, snapshot)
    return snapshot


def _fenced(text):
    fence = "`" * max(3, max((len(run) + 1 for run in re.findall(r"`+", text)), default=0))
    return f"{fence}\n{text.strip()}\n{fence}\n"


def _save_posting(folder, job, snapshot):
    metadata = snapshot.model_dump(mode="json", exclude={"text"})
    metadata.update(job_id=job["id"], tracker_company=job["company"], tracker_position=job["position"])
    atomic_write(folder / "job-metadata.json", json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
    atomic_write(
        folder / "job-offer.md", "# Job posting — untrusted source text\n\n" + _fenced(snapshot.text)
    )
    warnings = [f"Quellentext auf {MAX_TEXT} Zeichen gekürzt."] if snapshot.truncated else []
    sources = Sources(
        sources=[Source(id="angebot", kind="posting", url=snapshot.resolved_url, text=snapshot.text)],
        warnings=warnings,
    )
    save(folder / "sources.json", sources)


def _candidates(root, profile):
    manifest = root / ".private" / "cvs.yaml"
    if not manifest.exists():
        return {}
    try:
        inventory = load_yaml(manifest, Inventory)
        base = manifest.parent.resolve() / "cvs"
        valid = profile.evidence(application_only=True)
        result = {}
        for candidate in inventory.cvs:
            path = (base / candidate.pdf).resolve()
            if (
                candidate.id in result
                or not set(candidate.evidence_ids) <= valid.keys()
                or RESTRICTED_MARKER.search(candidate.description)
                or not path.is_relative_to(base)
                or path.suffix.lower() != ".pdf"
                or not path.is_file()
                or path.stat().st_size > MAX_PDF_BYTES
                or file_hash(path) != candidate.sha256
            ):
                raise ValueError("Invalid CV inventory entry")
            result[candidate.id] = (candidate, path)
        return result
    except (OSError, ApplyError, ValueError):
        raise JobIssue(
            "cv_inventory",
            "Check .private/cvs.yaml, its verified evidence IDs, and the PDF checksums.",
            needs_input=True,
        ) from None


def _run_application(root, folder, job, codex_timeout):
    try:
        profile, contact = _private_data(root)
        model = _configured_model(root, "codex")
    except (ApplyError, OSError, ValueError):
        raise JobIssue(
            "private_configuration",
            "Check the verified private profile, contact file, and model settings.",
            needs_input=True,
        ) from None
    path = folder / "run.json"
    if path.exists():
        run = load(path, Run)
        if run.profile_hash != profile_hash(profile):
            raise JobIssue(
                "profile_changed",
                "The verified profile changed. Retry this job to use the current profile.",
                needs_input=True,
            )
    else:
        run = Run(
            routing=Routing(mode="codex", ollama_model="unused", cloud_model=model),
            language="de",
            profile_hash=profile_hash(profile),
            date=date.today(),
        )
        save(path, run)
    Application(root, folder, run, profile, contact, codex_timeout=codex_timeout).process(
        automated=True,
        language_hint=job["language"],
        reusable_cvs=_candidates(root, profile),
    )


def _write_review(folder):
    offer = load(folder / "offer.json", AutomatedOffer)
    choice = load(folder / "cv-selection.json", CVChoice)
    run = load(folder / "run.json", Run)
    fit = (folder / "fit.md").read_text(encoding="utf-8").partition("\n\n")[2]
    quality = (folder / "quality.md").read_text(encoding="utf-8").partition("## Änderungen\n")[2]
    quality = quality.partition("## Umfang")[0]
    instructions = (
        "\n".join(f"- {item.text}" for item in offer.application_instructions)
        or "- Keine besonderen Hinweise."
    )
    questions = "\n".join(f"- {item}" for item in offer.unknowns) or "- Keine weiteren Fragen."
    instructions_and_questions = f"{instructions}\n{questions}"
    cv = (
        f"`{choice.candidate_id}` unverändert kopiert."
        if choice.candidate_id
        else "Aus dem Profil neu zugeschnitten."
    )
    atomic_write(
        folder / "match-analysis.md",
        "# Bewerbungsentwurf zur Prüfung\n\n"
        f"## Stelle und Sprache\n{_fenced(f'{offer.title} · {offer.company} · {run.language}')}\n"
        f"## Anforderungsabgleich\n{_fenced(fit)}\n"
        f"## Lebenslauf\n{cv}\n{_fenced(choice.reason)}\n"
        f"## Bewerbungsmodalitäten und Rückfragen\n{_fenced(instructions_and_questions)}\n"
        f"## Änderungen und Prüfpunkte\n{_fenced(quality)}\n"
        "Weitere Einzelheiten und interne Bezüge: `quality.md`. Kein Versand erfolgt.\n",
    )


def _validate(folder):
    try:
        for name in REQUIRED_FILES:
            if not (folder / name).is_file() or not (folder / name).stat().st_size:
                raise ValueError("Missing or empty artifact")
        language = load(folder / "run.json", Run).language
        pdfs = {}
        for name in PDF_FILES:
            path = folder / name
            size = path.stat().st_size
            if size > MAX_PDF_BYTES:
                raise ValueError("Oversized PDF")
            doc = PdfReader(path, strict=True)
            if doc.is_encrypted or not 1 <= len(doc.pages) <= 10:
                raise ValueError("Encrypted or unexpected PDF page count")
            text = "\n".join(page.extract_text() or "" for page in doc.pages)
            if not text.strip() or RESTRICTED_MARKER.search(text):
                raise ValueError("Text missing or contains restricted marks")
            if name == "motivationsschreiben.pdf" and letter_frame_counts(text, language) != (1, 1):
                raise ValueError("Invalid letter structure")
            pdfs[name] = {"pages": len(doc.pages), "bytes": size, "sha256": file_hash(path)}
        manifest = {
            "valid": True,
            "validated_at": timestamp(),
            "language": language,
            "pdfs": pdfs,
            "review": "match-analysis.md",
        }
        atomic_write(folder / "validation.json", json.dumps(manifest, indent=2) + "\n")
    except (OSError, ValueError, PyPdfError):
        raise JobIssue(
            "validation_failed", "A required output is missing, unreadable, or failed document checks."
        ) from None


def generate(root, folder, job, codex_timeout, *, doh=False):
    from ..access import workspace

    with workspace(root):
        return _generate(root, folder, job, codex_timeout, doh=doh)


def _generate(root, folder, job, codex_timeout, *, doh=False):
    def log(event, **details):
        with (folder / "generation.log").open("a", encoding="utf-8") as file:
            file.write(
                json.dumps(
                    {"timestamp": timestamp(), "event": event, "attempt": job["attempts"], **details}
                )
                + "\n"
            )

    try:
        log("extraction_started")
        if re.fullmatch(r"discovery-[0-9a-f]{16}", job["source_id"] or ""):
            from ..discovery.providers import Vacancy
            from ..discovery.verification import verify

            current = Vacancy(
                external_id=job["id"], title=job["position"], url=job["url"], employer_url=job["url"]
            )
            state, reason = verify(current, doh=doh)
            log("discovery_reverified", state=state, reason=reason)
            if state != "verified_open":
                raise JobIssue(
                    "verification_required",
                    "Confirm the current employer posting before drafting.",
                    needs_input=True,
                )
        snapshot = _snapshot(root, folder, job, doh=doh)
        _save_posting(folder, job, snapshot)
        log("posting_saved", method=snapshot.method)
        log("generation_started")
        _run_application(root, folder, job, codex_timeout)
        _write_review(folder)
        _validate(folder)
        log("validation_passed")
        return Outcome()
    except JobIssue as exc:
        message = str(exc)
        if exc.code == "compilation_failed":
            message = "A document did not compile or could not be read. Check the Typst installation and local drafts."
        outcome = Outcome(
            code=exc.code, message=message, needs_input=exc.needs_input, retryable=exc.retryable
        )
    except ApplyError:
        outcome = Outcome(
            code="generation_invalid",
            message="A generation stage could not produce a valid result. See the saved checkpoints.",
        )
    except (OSError, ValueError):
        outcome = Outcome(
            code="local_files", message="Could not read or write the local application workspace."
        )
    log("attempt_failed", code=outcome.code)
    atomic_write(
        folder / "validation.json", json.dumps({"valid": False, "error_code": outcome.code}) + "\n"
    )
    return outcome
