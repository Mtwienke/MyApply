import shutil
import unittest
from contextlib import redirect_stdout
from datetime import date
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from pypdf import PdfReader

from myapply.data import (
    ApplyError,
    Contact,
    Draft,
    LetterParagraph,
    Offer,
    Profile,
    Selection,
    Source,
    Sources,
    save,
)
from myapply.editorial import letter_frame_counts, validate_letter_body
from myapply.models import Models, Routing
from myapply.selection import shortlist_evidence
from myapply.workflow import (
    Application,
    Run,
    _review_letter_minimum,
    _verify_claim,
    profile_hash,
)


class EvidenceRulesTest(unittest.TestCase):
    def setUp(self):
        self.profile = Profile.model_validate({
            "verified": True,
            "headline": "[S] Softwareentwicklerin",
            "availability": "[INTERN] Private availability",
            "roles": [
                {"id": "role", "title": "[Z] Werkstudentin", "period": "2022–2024 (laut bisherigem CV)",
                 "facts": [{"id": "proof", "text": "[Z: Referenz, S. 2] SQL-Berichte erstellt."}]},
                {"id": "trainee", "title": "Frühere Ausbildungstätigkeit", "period": "2020–2021"},
                {"id": "internship", "title": "Schulpraktikum"},
                {"id": "tutoring", "title": "Private Nachhilfe"},
            ],
            "education": [{"id": "study", "title": "Informatik", "facts": [
                {"id": "degree", "text": "[Z] Bachelorabschluss"},
                {"id": "private-mixed", "text": "[Z] Öffentlicher Teil [INTERN] Vertrauliches Detail"},
                {"id": "open", "text": "[O: noch prüfen] Offener Abschluss"},
                {"id": "interpretation", "text": "[I] Spekulative Qualifikation"},
                {"id": "secondary", "text": "[D] Sekundäre Einschätzung"},
            ]}],
            "skills": [{"id": "sql", "text": "[Z: Referenz] SQL; Rohnotiz noch erfragen."}, {"id": "git", "text": "Git"}],
            "skill_entries": {"sql": ["role"]},
            "goals": [{"id": "long-note", "text": "[INTERN] " + "Längere Notiz. " * 70}],
        })

    def test_application_evidence_retains_types_and_excludes_restricted_entries(self):
        evidence = self.profile.evidence(application_only=True)
        self.assertEqual(evidence["proof"]["source_types"], ["Z"])
        self.assertEqual(evidence["git"]["source_types"], ["S"])
        self.assertEqual(evidence["sql"]["entry_ids"], ["role"])
        self.assertNotIn("entry_ids", evidence["git"])
        self.assertEqual(evidence["interpretation"]["source_types"], ["I"])
        self.assertEqual(evidence["secondary"]["source_types"], ["D"])
        for ref in ("private-mixed", "open", "profile-availability", "long-note"):
            self.assertIn(ref, self.profile.evidence())
            self.assertNotIn(ref, evidence)

    def test_cloud_only_receives_eligible_selected_evidence(self):
        calls = []

        def request(_models, provider, _model, _key, prompt, schema):
            stage = schema["title"]
            calls.append((stage, provider))
            self.assertNotIn("Vertrauliches Detail", prompt)
            self.assertNotIn("Offener Abschluss", prompt)
            if stage == "Selection":
                self.assertIn("Sekundäre Einschätzung", prompt)
                return {"evidence_ids": ["proof"]}
            self.assertNotIn("Sekundäre Einschätzung", prompt)
            self.assertIn("SQL-Berichte erstellt.", prompt)
            return {"strengths": [], "transferable": [], "gaps": []}

        with TemporaryDirectory() as temporary, patch.object(Models, "_request", request), redirect_stdout(StringIO()):
            folder = Path(temporary)
            (folder / ".keys").write_text("OPENAI_API_KEY=dummy\n", encoding="utf-8")
            (folder / "strategy.md").write_text("SQL priorisieren.\n", encoding="utf-8")
            run = Run(routing=Routing(mode="cloud", ollama_model="mock", provider="openai", cloud_model="mock"),
                      language="de", profile_hash=profile_hash(self.profile), date=date.today())
            application = Application(folder, folder, run, self.profile, Contact(name="Erika Beispiel"))
            offer = Offer(is_job_posting=True, company="Musterfirma", title="Analyst",
                          tasks=[], requirements=[], employer=[], unknowns=[])
            context = application._plan(offer)
            self.assertEqual(list(context["evidence"]), ["proof"])
            self.assertEqual(calls, [("Selection", "ollama"), ("Fit", "openai")])

    def test_large_local_profile_shortlists_after_approval_and_reuses_selection(self):
        extra_facts = [{"id": f"extra-{i}", "text": "Zusätzlicher Profilbeleg."} for i in range(50)]
        profile = Profile.model_validate({**self.profile.model_dump(), "goals": extra_facts})
        evidence = profile.evidence(application_only=True)
        context = {"evidence": evidence}

        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            folder = Path(temporary)
            run = Run(routing=Routing(mode="local", ollama_model="mock"), language="de",
                      profile_hash=profile_hash(profile), date=date.today())
            application = Application(folder, folder, run, profile, Contact(name="Erika Beispiel"))
            with patch.object(application.models, "ask", return_value=Selection(evidence_ids=["proof"])) as ask:
                available = application._limit_local_draft(context, "SQL priorisieren.")
                self.assertEqual(available, {"proof": evidence["proof"]})
                self.assertEqual(ask.call_args.args[2]["strategy"], "SQL priorisieren.")
                self.assertEqual(application._limit_local_draft(context, "SQL priorisieren."), available)
                self.assertEqual(ask.call_count, 1)

    def test_ollama_generation_has_an_output_limit(self):
        def post(_client, url, *, headers, json):
            self.assertEqual(json["options"]["num_predict"], 4096)
            return httpx.Response(200, request=httpx.Request("POST", url), json={"done_reason": "length"})

        model = Models(Path.cwd(), Routing(mode="local", ollama_model="mock"))
        with patch.object(httpx.Client, "post", post), self.assertRaisesRegex(ApplyError, "output limit"):
            model.ask(Selection, "IDs auswählen.", {})

    def test_codex_shortlist_skips_projects_with_only_generic_overlap(self):
        offer = Offer.model_validate({
            "is_job_posting": True, "company": "Musterfirma", "title": "Projektmanagement",
            "tasks": [{"text": "In einem Team Terminpläne und Projektberichte erstellen sowie praktische Erfahrung einbringen.",
                       "source_ids": ["angebot"], "inferred": False}],
            "requirements": [], "employer": [], "unknowns": [],
        })
        evidence = {
            "grid": {"section": "projects", "text": "Praktische Erfahrung mit einem Stromnetz sowie Testdatensätzen."},
            "report": {"section": "projects", "text": "Projektberichte für eine Einführung erstellt."},
            "role": {"section": "roles", "text": "Terminpläne abgestimmt."},
        }
        selection = shortlist_evidence(offer, evidence)
        self.assertEqual(set(selection.evidence_ids), {"report", "role"})

    def test_codex_shortlist_finds_management_experience_described_as_concrete_tasks(self):
        offer = Offer.model_validate({
            "is_job_posting": True, "company": "Musterfirma", "title": "Projektmanagement",
            "tasks": [{"text": "Standardisierte Managementberichte erstellen und als Ansprechperson fungieren.",
                       "source_ids": ["angebot"], "inferred": False}],
            "requirements": [], "employer": [], "unknowns": [],
        })
        evidence = {
            "agenda": {"section": "roles", "entry_id": "office", "source_types": ["Z"],
                       "text": "Sitzungsagenden vorbereitet und Vereinbarungen protokolliert."},
            "liaison": {"section": "roles", "entry_id": "office", "source_types": ["S"],
                        "text": "Zwischen Beteiligten vermittelt und Übergaben koordiniert."},
            "spreadsheet": {"section": "roles", "entry_id": "office", "source_types": ["Z"],
                            "text": "Excel-basierte Übersichten gepflegt und Daten erfasst."},
            "interpretation": {"section": "roles", "entry_id": "office", "source_types": ["I"],
                               "text": "Denkbar wären Sitzungsagenden, Protokolle und Excel-Übersichten."},
            **{f"general-{number}": {"section": "goals", "text": "Interesse an Projektmanagement."}
               for number in range(25)},
        }
        selection = set(shortlist_evidence(offer, evidence).evidence_ids)
        self.assertTrue({"agenda", "liaison", "spreadsheet"} <= selection)
        self.assertNotIn("interpretation", selection)

    def test_codex_shortlist_keeps_details_from_the_role_linked_to_a_skill(self):
        offer = Offer.model_validate({
            "is_job_posting": True, "company": "Musterfirma", "title": "IT-Projektarbeit",
            "tasks": [{"text": "Neue IT-Funktionen einführen und Abläufe automatisieren.",
                       "source_ids": ["angebot"], "inferred": False}],
            "requirements": [], "employer": [], "unknowns": [],
        })
        evidence = {
            "build": {"section": "skills", "entry_ids": ["developer"],
                      "text": "IT-Funktionen unterstützt; Erfahrung mit Build-Tools."},
            "specific": {"section": "roles", "entry_id": "developer", "source_types": ["Z"],
                         "text": "Applikationen der internen Build-Tools entwickelt und getestet."},
            "other-role": {"section": "roles", "entry_id": "other", "source_types": ["Z"],
                           "text": "Diverse Build-Tools entwickelt."},
            **{f"other-{number}": {"section": "skills", "text": "Erfahrung mit IT-Funktionen."}
               for number in range(25)},
        }
        selection = set(shortlist_evidence(offer, evidence).evidence_ids)
        self.assertEqual(len(selection), 24)
        self.assertTrue({"build", "specific"} <= selection)
        self.assertNotIn("other-role", selection)

    def test_letter_review_can_remove_repetition_below_the_target(self):
        paragraph = LetterParagraph(text="Wort " * 148, evidence_ids=[], source_ids=[])
        self.assertEqual(_review_letter_minimum([paragraph, paragraph]), 252)
        self.assertEqual(_review_letter_minimum([paragraph]), 126)

    def test_letter_body_rejects_sign_offs_and_exact_repetitions(self):
        body = LetterParagraph(text="Ich stelle den Ablauf im Projektteam vor.", evidence_ids=[], source_ids=[])
        sign_off = body.model_copy(update={"text": f"{body.text} Mit freundlichen Grüßen"})
        with self.assertRaisesRegex(ApplyError, "Anrede oder Grußformel"):
            validate_letter_body([sign_off])
        with self.assertRaisesRegex(ApplyError, "mehrfach"):
            validate_letter_body([body, body.model_copy(update={"text": body.text.upper()})])

    @unittest.skipUnless(shutil.which("typst"), "Typst is required for the PDF regression test")
    def test_draft_review_and_pdf_obey_evidence_rules(self):
        profile = Profile.model_validate({
            **self.profile.model_dump(),
            "projects": [{"id": "sample", "title": "Eigenes Simulationsprojekt", "facts": [
                {"id": "sample-proof", "text": "[S] Eine Simulationsumgebung in Python entwickelt."},
                {"id": "sample-private", "text": "[INTERN] Internes Projektmaterial"},
            ]}],
        })
        match = {"text": "SQL-Berichte erstellt [Z] [proof].", "evidence_ids": ["proof"]}
        draft = Draft.model_validate({
            "cv": {
                "summary": match, "headline": None, "availability": None,
                "roles": [{"id": "trainee", "bullets": []},
                          {"id": "role", "bullets": [match, {"text": "Mit SQL gearbeitet.", "evidence_ids": ["sql"]}]},
                          {"id": "tutoring", "bullets": []}],
                "education": [{"id": "study", "bullets": [{"text": "Bachelorabschluss", "evidence_ids": ["degree"]}]}],
                "skills": [{"text": "SQL", "evidence_ids": ["sql"]}],
                "projects": [{"id": "sample", "bullets": [
                    {"text": "Eine Simulationsumgebung in Python entwickelt.", "evidence_ids": ["sample-proof"]},
                ]}],
                "engagement": [],
            },
            "letter": [
                {"text": "ich habe SQL-Berichte erstellt [Z; proof, angebot].",
                 "evidence_ids": ["proof"], "source_ids": ["angebot"]},
                {"text": "Die Auswertungen zeigen, welche Zahlen im Monatsvergleich voneinander abweichen.",
                 "evidence_ids": ["proof"], "source_ids": []},
                {"text": "Ich freue mich darauf, im Gespräch mehr über Ihre Projekte zu erfahren.",
                 "evidence_ids": [], "source_ids": []},
            ],
        })
        reviewed = draft.model_copy(deep=True)
        reviewed.cv.roles.pop()
        paragraphs = [paragraph.model_dump() for paragraph in draft.letter]
        letter_draft = {"opening": paragraphs[0], "examples": paragraphs[1:-1], "ending": paragraphs[-1]}
        calls = []

        def request(_models, provider, _model, _key, prompt, schema):
            stage = schema["title"]
            calls.append(stage)
            self.assertEqual(provider, "codex")
            for value in ("Vertrauliches Detail", "Offener Abschluss", "Private availability",
                          "Private strategy note", "Internes Projektmaterial"):
                self.assertNotIn(value, prompt)
            if stage not in ("Fit", "LetterEditNotes"):
                self.assertIn("jede Teilaussage einzeln", prompt)
                self.assertIn('"source_types": ["Z"]', prompt)
                self.assertIn('"source_types": ["I"]', prompt)
                self.assertIn('"source_types": ["D"]', prompt)
                self.assertIn('"editorial_reference"', prompt)
            if stage in ("CV", "CVReview"):
                self.assertIn('"role": ["proof", "role", "sql"]', prompt)
                self.assertIn('"trainee": ["trainee"]', prompt)
                self.assertIn('"portfolio_projects": {"sample": ["sample-proof"]}', prompt)
            else:
                self.assertNotIn("sample-proof", prompt)
            if stage == "CVReview":
                self.assertIn('"cv_render_preview":', prompt)
                self.assertIn('"period": "2022–2024"', prompt)
                self.assertIn("jede überarbeitete oder neue Formulierung erneut", prompt)
            if stage == "Letter":
                self.assertIn("zusammenhängende, persönliche Prosa", prompt)
                if calls.count("Letter") == 1:
                    return {**letter_draft, "opening": {**paragraphs[0], "text": "Sehr geehrte Damen und Herren,"}}
                self.assertIn("Der Briefkörper darf keine Anrede", prompt)
            if stage == "LetterReview":
                self.assertIn("Was erfährt der Leser hier zum ersten Mal?", prompt)
                self.assertIn("Absatzübergang prüfen", prompt)
                if calls.count("LetterReview") == 1:
                    return {
                        "letter": {**letter_draft, "ending": {**paragraphs[-1], "text": "Danke."}},
                        "changes": [],
                        "concerns": [],
                    }
                self.assertIn("Der Brief ist nach der Prüfung zu kurz", prompt)
            return {
                "Fit": {"strengths": [], "transferable": [], "gaps": []},
                "CV": draft.cv.model_dump(),
                "CVReview": {"cv": reviewed.cv.model_dump(), "changes": [], "concerns": []},
                "Letter": letter_draft,
                "LetterEditNotes": {"repetitions": [], "flow": ["Absatzübergang prüfen"]},
                "LetterReview": {"letter": letter_draft, "changes": [], "concerns": []},
            }[stage]

        with TemporaryDirectory() as temporary, patch.object(Models, "_request", request), redirect_stdout(StringIO()):
            folder = Path(temporary)
            save(folder / "sources.json", Sources(sources=[
                Source(id="angebot", kind="posting", url="https://example.com/job", text="SQL-Berichte erstellen."),
            ]))
            save(folder / "selection.json", Selection(evidence_ids=[
                ref for ref, item in profile.evidence(application_only=True).items() if item["section"] != "projects"
            ]))
            (folder / "strategy.md").write_text(
                "Berichtserfahrung betonen.\n\n[INTERN] Private strategy note", encoding="utf-8",
            )
            (folder / "offer.json").write_text(Offer.model_validate({
                "is_job_posting": True, "company": "Musterfirma", "title": "Analyst",
                "tasks": [{"text": "SQL-Berichte erstellen", "source_ids": ["angebot"], "inferred": False}],
                "requirements": [], "employer": [], "unknowns": [],
            }).model_dump_json(), encoding="utf-8")
            run = Run(routing=Routing(mode="codex", ollama_model="mock"), language="de",
                      profile_hash=profile_hash(profile), date=date.today())
            application = Application(folder, folder, run, profile, Contact(name="Erika Beispiel"))
            application.process(approve=True)
            self.assertEqual(calls, [
                "Fit", "CV", "CVReview", "Letter", "Letter", "LetterEditNotes", "LetterReview", "LetterReview",
            ])
            cv, letter = (
                "\n".join(page.extract_text() for page in PdfReader(folder / name).pages)
                for name in ("lebenslauf.pdf", "motivationsschreiben.pdf")
            )
            self.assertIn("Bachelorabschluss", cv)
            self.assertIn("2022–2024", cv)
            self.assertIn("Mit SQL gearbeitet.", cv)
            self.assertIn("Eigenes Simulationsprojekt", cv)
            self.assertNotIn("Simulationsprojekt", letter)
            self.assertLess(cv.index("Werkstudentin"), cv.index("Frühere Ausbildungstätigkeit"))
            self.assertIn("SQL-Berichte erstellt.", letter)
            self.assertIn("Ich freue mich darauf", letter)
            self.assertEqual(letter_frame_counts(letter), (1, 1))
            for value in ("Vertrauliches Detail", "Spekulative Qualifikation", "Sekundäre Einschätzung",
                          "Offener Abschluss", "Private availability", "[S]", "[Z]", "[proof", "[angebot]",
                          "[Z:", "noch erfragen", "laut bisherigem CV", "Schulpraktikum", "Private Nachhilfe"):
                self.assertNotIn(value, cv + letter)
            self.assertIn("[Z] [proof]", (folder / "application-review.json").read_text(encoding="utf-8"))
            self.assertIn("`proof` [Z]", (folder / "quality.md").read_text(encoding="utf-8"))
            self.assertIn("Richtwert: 300–340", (folder / "quality.md").read_text(encoding="utf-8"))

            draft.cv.summary.text = "[INTERN] nicht für den Versand"
            with self.assertRaisesRegex(ApplyError, r"\[INTERN\]"):
                _verify_claim(draft.cv.summary, {"proof", "sql"}, "CV-Profiltext")
            draft.cv.summary.evidence_ids = ["private-mixed"]
            with self.assertRaisesRegex(ApplyError, "ungültige Zuordnung"):
                _verify_claim(draft.cv.summary, {"proof", "sql"}, "CV-Profiltext")
