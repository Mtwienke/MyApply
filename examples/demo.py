"""Build a synthetic shortlist and two example documents, without a model or network."""

import argparse
import os
import shutil
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from myapply.data import CV_SECTIONS, Contact, Draft, Offer, Profile, load_yaml
from myapply.discovery.engine import shortlist
from myapply.discovery.matching import evidence_index
from myapply.discovery.profile import load_search
from myapply.discovery.providers import Vacancy
from myapply.discovery.report import write_shortlist
from myapply.discovery.store import Ledger
from myapply.models import Routing
from myapply.render import cv_entry_fields, render
from myapply.workflow import Run, profile_hash

EXAMPLES = Path(__file__).resolve().parent
ROOT = EXAMPLES.parent
DAY = date(2026, 1, 15)
PDFS = ("lebenslauf.pdf", "motivationsschreiben.pdf")


def build_demo(destination, *, render_documents=False):
    profile = load_yaml(EXAMPLES / "profile.yaml", Profile)
    search = load_search(EXAMPLES / "competency-search.yaml")
    search.matching.inventory = str(EXAMPLES / "skills.json")
    jobs = [
        Vacancy.model_validate(row) for row in yaml.safe_load((EXAMPLES / "vacancies.yaml").read_text())
    ]
    target = next(job for job in jobs if job.external_id == "process")
    target.description = (EXAMPLES / "job-offer.txt").read_text()

    destination.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination) as tmp:
        stage = Path(tmp)
        ledger = Ledger(stage / "demo.sqlite3")
        with closing(ledger.db):
            ledger.db.execute(
                "INSERT INTO runs VALUES(?,?,?,?)", ("demo", search.name, DAY.isoformat(), "{}")
            )
            for job in jobs:
                key, _ = ledger.record("Synthetic posting", job)
                ledger.db.execute("INSERT INTO hits VALUES(?,?,?)", ("demo", key, "Synthetic posting"))
            evidence = evidence_index(search, profile, root=stage)

            def rows(settings):
                result = shortlist(ledger, settings, evidence, run_id="demo", include_all=True)
                for item in result:
                    # The temporary ledger is discarded; show stable fixture IDs for review.
                    item["id"] = item["sources"][0]["external_id"]
                return result

            enhanced = search.model_copy(deep=True)
            enhanced.matching.mode = "enhanced"
            other = rows(enhanced)
            report = write_shortlist(
                stage, search, rows(search), day=DAY.isoformat(), alternate=(other, len(other))
            )

        if render_documents:
            contact = load_yaml(EXAMPLES / "contact.yaml", Contact)
            draft = load_yaml(EXAMPLES / "application-draft.yaml", Draft)
            refs = set(profile.evidence(application_only=True))
            entries = {
                section: {e.id: cv_entry_fields(e, refs) for e in getattr(profile, section) if e.id in refs}
                for section in CV_SECTIONS
            }
            offer = Offer(
                is_job_posting=True,
                company=target.company,
                title=target.title,
                tasks=[],
                requirements=[],
                employer=[],
                unknowns=[],
            )
            run = Run(
                language="de",
                date=DAY,
                profile_hash=profile_hash(profile),
                routing=Routing(mode="local", ollama_model="unused"),
            )
            render(stage, stage, run, contact, offer, draft, cv_entries=entries, references=refs)
        else:
            for name in PDFS:
                shutil.copyfile(ROOT / "docs/assets" / name, stage / name)
        Path(report["latest"]).replace(destination / "shortlist.html")
        for name in PDFS:
            (stage / name).replace(destination / name)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--render", action="store_true", help="recompile the fixture PDFs with Typst 0.14+")
    args = cli.parse_args()
    if args.render:
        os.environ["SOURCE_DATE_EPOCH"] = "1768435200"  # Fixed PDF metadata for this standalone demo.
    output = ROOT / "output/demo"
    build_demo(output, render_documents=args.render)
    for filename in ("shortlist.html", *PDFS):
        print((output / filename).as_uri())
