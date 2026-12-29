"""Opt-in local comparison of three drafting strategies, independent of automation."""

import argparse
import contextlib
import hashlib
import io
import json
import random
import re
import shutil
import time
from datetime import date
from pathlib import Path
from uuid import uuid4

import yaml
from pypdf import PdfReader

from .coverage import contains_keyword
from .data import (
    CV,
    CV_SECTIONS,
    RESTRICTED_MARKER,
    SOURCE_MARKER,
    ApplyError,
    Contact,
    Draft,
    Letter,
    Match,
    Observation,
    Offer,
    Profile,
    Review,
    SkillGroup,
    TailoredEntry,
    load,
    load_yaml,
    save,
)
from .editorial import validate_letter_body
from .models import Models, Routing
from .render import cv_entry_fields, render
from .selection import shortlist_evidence
from .sources import collect
from .workflow import Application, Run, profile_hash


def development_opening(root, index):
    """Use only the body opening of a development reference, locally. Never read a holdout PDF."""
    manifest = root / ".private/experiments/benchmark-cases.yaml"
    cases = yaml.safe_load(manifest.read_text())["cases"]
    selected = [c for c in cases if c["split"] == "development"][index]
    corpus = (root / ".private/cv_letter_offer_pairings").resolve()
    path = (corpus / selected["reference_letter"]).resolve()
    if not path.is_relative_to(corpus) or path.suffix.lower() != ".pdf":
        raise ApplyError("Choose a local development reference PDF.")
    text = PdfReader(path).pages[0].extract_text()
    greeting = re.search(r"(?im)^(?:sehr geehrt|liebe|hallo|dear)[^\n]{0,100},\s*", text)
    if not greeting:
        raise ApplyError("Could not isolate the reference opening.")
    body = text[greeting.end() :].split("\n\n")[0]
    return re.split(r"(?<=[.!?])\s+", " ".join(body.split()), maxsplit=2)[:2]


def simple_cv(profile, evidence, ranked):
    """Reorder/drop bullets by evidence rank. Keep documented wording and scope."""

    def match(ref):
        return Match(text=SOURCE_MARKER.sub("", evidence[ref]["text"]).strip(), evidence_ids=[ref])

    sections = {}
    for section, cap in zip(CV_SECTIONS, (5, 3, 3, 3)):
        entries = []
        for entry in getattr(profile, section):
            if entry.id not in evidence:
                continue
            refs = [
                key
                for key in ranked
                if evidence[key].get("entry_id") == entry.id
                and set(evidence[key]["source_types"]) <= {"S", "Z"}
                and len(evidence[key]["text"]) <= 850
            ]
            if refs or entry.id in ranked or section in {"roles", "education"}:
                entries.append(TailoredEntry(id=entry.id, bullets=[match(ref) for ref in refs[:3]]))
        sections[section] = entries[:cap]
    motto = next((k for k in ranked if evidence[k]["section"] == "goals"), None)
    if not motto:
        raise ApplyError("The simplified strategy needs a documented interest.")
    skills = [SkillGroup(**match(k).model_dump()) for k in ranked if evidence[k]["section"] == "skills"][:6]
    return CV(
        summary=match(motto),
        headline=None,
        availability=match("profile-availability") if "profile-availability" in evidence else None,
        skills=skills,
        **sections,
    )


def alternative(models, profile, contact, offer, posting, folder, strategy, style, run):
    evidence = profile.evidence(application_only=True)
    ranked = shortlist_evidence(offer, evidence).evidence_ids
    ranked = list(dict.fromkeys(ranked + [k for k, v in evidence.items() if v["section"] == "goals"][:2]))
    entries = {
        s: {x.id: cv_entry_fields(x, evidence.keys()) for x in getattr(profile, s) if x.id in evidence}
        for s in CV_SECTIONS
    }
    context = {"posting": posting, "facts": {k: evidence[k] for k in ranked}, "entries": entries}
    prompt = (
        "Write a natural persuasive letter body without greeting or sign-off. Start with a concrete task, "
        "illustrate one meaningful example, avoid repetition. Only facts justify personal claims. "
        "Cite their exact keys in evidence_ids. The posting has source_id angebot. "
        "Keep facts within their original contexts. Never invent outcomes or availability."
    )

    def check(draft):
        letter = draft.paragraphs() if isinstance(draft, Letter) else draft.letter
        validate_letter_body(letter, run.language)
        if RESTRICTED_MARKER.search(draft.model_dump_json()):
            raise ApplyError("Remove restricted markers and material.")
        for paragraph in letter:
            if set(paragraph.evidence_ids) - set(ranked) or set(paragraph.source_ids) - {"angebot"}:
                raise ApplyError("Use only provided evidence IDs and angebot as the posting source.")
        if isinstance(draft, Draft):
            cv = draft.cv
            for item in (cv.summary, cv.headline, cv.availability, *cv.skills):
                if item and set(item.evidence_ids) - set(ranked):
                    raise ApplyError("Use only provided evidence IDs.")
            for section in CV_SECTIONS:
                for entry in getattr(cv, section):
                    if entry.id not in entries[section]:
                        raise ApplyError("Use CV entry IDs from the correct section.")
                    for bullet in entry.bullets:
                        for ref in bullet.evidence_ids:
                            if ref not in ranked or entry.id not in (
                                ref,
                                evidence[ref].get("entry_id"),
                                *evidence[ref].get("entry_ids", []),
                            ):
                                raise ApplyError("Use only evidence from the cited entry.")

    if strategy == "simple":
        cv = simple_cv(profile, evidence, ranked)
        letter = models.ask(Letter, prompt, context, language=run.language, validate=check)
        draft = Draft(cv=cv, letter=letter.paragraphs())
    else:
        context["style_only"] = style
        prompt += (
            " Write the CV directly, opening with a one-line personal motto. Keep relevant entry IDs "
            "and use job terminology only where supported. The example is style only, never evidence."
        )
        draft = models.ask(Draft, prompt, context, language=run.language, validate=check)
    save(folder / "draft.json", draft)
    render(
        models.root,
        folder,
        run,
        contact,
        offer,
        draft,
        cv_entries=entries,
        references=set(evidence) | {"angebot"},
    )
    return draft


def audit(folder, draft, evidence, targets):
    from .claim_review import audit_draft

    checks = audit_draft(draft.cv, draft.letter, evidence)
    (folder / "claims.json").write_text(json.dumps(checks, ensure_ascii=False, indent=2))
    metrics = {"flags": sum(c["state"] not in {"linked", "style"} for c in checks)}
    for doc in ("lebenslauf", "motivationsschreiben"):
        pages = PdfReader(folder / (doc + ".pdf")).pages
        text = "\n".join(p.extract_text() for p in pages)
        words = re.findall(r"\w+", text.lower())
        phrases = list(zip(words, words[1:], words[2:], words[3:]))
        metrics[doc] = dict(
            pages=len(pages),
            words=len(words),
            repeated_fourgrams=len(phrases) - len(set(phrases)),
            exact=sum(contains_keyword(text, t) for t in targets),
            targets=len(targets),
        )
    return metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="qwen3:8b")
    parser.add_argument(
        "--development", type=int, help="zero-based development letter index for direct style"
    )
    parser.add_argument("--case", type=Path, default=Path("examples"))
    parser.add_argument("--company", default="Fiktivdaten GmbH")
    parser.add_argument("--title", default="Werkstudent Prozessautomatisierung")
    parser.add_argument("--lang", choices=["de", "en"], default="de")
    parser.add_argument("--targets", nargs="+", default=["Python", "CSV", "Prozessautomatisierung"])
    args = parser.parse_args()
    root = Path.cwd()
    profile = load_yaml(args.case / "profile.yaml", Profile)
    if not profile.verified:
        raise ApplyError("A verified profile is required.")
    contact = load_yaml(args.case / "contact.yaml", Contact)
    posting = (args.case / "job-offer.txt").read_text()
    style = development_opening(root, args.development) if args.development is not None else []
    folder = root / "output" / "discovery-experiments" / uuid4().hex[:12]
    folder.mkdir(mode=0o700, parents=True)
    print(folder, flush=True)
    run = Run(
        routing=Routing(mode="local", ollama_model=args.model),
        date=date.today(),
        language=args.lang,
        profile_hash=profile_hash(profile),
    )
    sources, _ = collect("https://example.org/offline", offer_text=posting)
    offer = Offer(
        is_job_posting=True,
        company=args.company,
        title=args.title,
        employer=[],
        requirements=[],
        tasks=[
            Observation(text=posting[i : i + 800], source_ids=["angebot"], inferred=False)
            for i in range(0, len(posting), 800)
            if posting[i : i + 800].strip()
        ],
        unknowns=[],
    )
    report = dict(
        model=args.model,
        profile_hash=run.profile_hash,
        style=bool(style),
        posting_hash=hashlib.sha256(posting.encode()).hexdigest(),
        results={},
    )
    successes = []
    for strategy in ("existing", "simple", "direct"):
        dest = folder / strategy
        dest.mkdir()
        models = Models(root, run.routing, contact)
        start = time.monotonic()
        result = {}
        try:
            if strategy == "existing":
                save(dest / "run.json", run)
                save(dest / "sources.json", sources)
                app = Application(root, dest, run, profile, contact)
                app.models = models
                with contextlib.redirect_stdout(io.StringIO()):
                    app.process(approve=True)
                draft = load(dest / "application-review.json", Review).draft
            else:
                draft = alternative(models, profile, contact, offer, posting, dest, strategy, style, run)
            result = audit(dest, draft, profile.evidence(application_only=True), args.targets)
            successes.append(strategy)
        except (ApplyError, ValueError, OSError) as exc:
            result = {"error": type(exc).__name__}
        result.update(seconds=round(time.monotonic() - start, 2), usage=models.local_usage)
        report["results"][strategy] = result
        print(strategy, result, flush=True)
        (folder / "report.json").write_text(json.dumps(report, indent=2))
    key = {}
    for doc in ("lebenslauf", "motivationsschreiben"):
        random.SystemRandom().shuffle(successes)
        key[doc] = dict(zip("ABC", successes))
        for letter, name in key[doc].items():
            shutil.copyfile(folder / name / (doc + ".pdf"), folder / f"{doc}-{letter}.pdf")
    (folder / "key.json").write_text(json.dumps(key, indent=2))
    rubric = (
        "document,label,preference,accuracy,relevance,writing,naturalness,specificity,"
        "persuasion,requirements,notes\n"
    )
    for doc, labels in key.items():
        rubric += "".join(f"{doc},{label},,,,,,,,,\n" for label in labels)
    (folder / "ratings.csv").write_text(rubric)
    return int(len(successes) < 3)


if __name__ == "__main__":
    raise SystemExit(main())
