import json
import shutil
import unittest
from contextlib import redirect_stdout
from datetime import date
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from pydantic import ValidationError
from pypdf import PdfReader

from myapply.coverage import contains_keyword, plan_exact_keywords, possible_german_inflection
from myapply.data import (
    ApplyError,
    Contact,
    Draft,
    Letter,
    LetterParagraph,
    LetterReview,
    Offer,
    PostingKeyword,
    Profile,
    Selection,
    Source,
    Sources,
    save,
)
from myapply.editorial import letter_frame_counts, letter_surface_issues, validate_letter_body
from myapply.models import Models, Routing
from myapply.selection import shortlist_evidence
from myapply.workflow import (
    Application,
    Run,
    _verify_claim,
    profile_hash,
)


class EvidenceRulesTest(unittest.TestCase):
    def setUp(self):
        self.profile = Profile.model_validate(
            {
                "verified": True,
                "headline": "[S] Softwareentwicklerin",
                "availability": "[INTERN] Private availability",
                "roles": [
                    {
                        "id": "role",
                        "title": "[Z] Werkstudentin",
                        "period": "2022–2024 (laut bisherigem CV)",
                        "facts": [{"id": "proof", "text": "[Z: Referenz, S. 2] SQL-Berichte erstellt."}],
                    },
                    {"id": "trainee", "title": "Frühere Ausbildungstätigkeit", "period": "2020–2021"},
                    {"id": "internship", "title": "Schulpraktikum"},
                    {"id": "tutoring", "title": "Private Nachhilfe"},
                ],
                "education": [
                    {
                        "id": "study",
                        "title": "Informatik",
                        "facts": [
                            {"id": "degree", "text": "[Z] Bachelorabschluss"},
                            {
                                "id": "private-mixed",
                                "text": "[Z] Öffentlicher Teil [INTERN] Vertrauliches Detail",
                            },
                            {"id": "open", "text": "[O: noch prüfen] Offener Abschluss"},
                            {"id": "interpretation", "text": "[I] Spekulative Qualifikation"},
                            {"id": "secondary", "text": "[D] Sekundäre Einschätzung"},
                        ],
                    }
                ],
                "skills": [
                    {"id": "sql", "text": "[Z: Referenz] SQL; Rohnotiz noch erfragen."},
                    {"id": "git", "text": "Git"},
                ],
                "skill_entries": {"sql": ["role"]},
                "goals": [{"id": "long-note", "text": "[INTERN] " + "Längere Notiz. " * 70}],
            }
        )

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
        keyword = {
            "term": "SQL-Berichte",
            "priority": "task",
            "placement": "cv",
            "use": "experience",
            "evidence_ids": ["proof"],
            "reason": "Belegte Aufgabe im CV nennen.",
        }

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
            self.assertIn("keywords", schema["required"])
            if calls.count(("Fit", "openai")) == 1:
                return {
                    "strengths": [],
                    "transferable": [],
                    "gaps": [],
                    "keywords": [{**keyword, "term": "QL"}],
                }
            self.assertIn("Verwende für Stichwörter den Wortlaut aus posting_text", prompt)
            return {"strengths": [], "transferable": [], "gaps": [], "keywords": [keyword]}

        with (
            TemporaryDirectory() as temporary,
            patch.object(Models, "_request", request),
            redirect_stdout(StringIO()),
        ):
            folder = Path(temporary)
            (folder / ".keys").write_text("OPENAI_API_KEY=dummy\n", encoding="utf-8")
            (folder / "strategy.md").write_text("SQL priorisieren.\n", encoding="utf-8")
            run = Run(
                routing=Routing(mode="cloud", ollama_model="mock", provider="openai", cloud_model="mock"),
                language="de",
                profile_hash=profile_hash(self.profile),
                date=date.today(),
            )
            application = Application(folder, folder, run, self.profile, Contact(name="Erika Beispiel"))
            offer = Offer(
                is_job_posting=True,
                company="Musterfirma",
                title="Analyst",
                tasks=[],
                requirements=[],
                employer=[],
                unknowns=[],
            )
            context = application._plan(offer, "Hier erstellen Sie SQL-Berichte.")
            self.assertEqual(list(context["evidence"]), ["proof"])
            self.assertEqual(context["keywords"], [{**keyword, "exact_term": None}])
            self.assertEqual(calls, [("Selection", "ollama"), ("Fit", "openai"), ("Fit", "openai")])

    def test_keywords_require_evidence_for_candidate_claims(self):
        keyword = {
            "term": "Python",
            "priority": "required",
            "placement": "cv",
            "use": "experience",
            "evidence_ids": [],
            "reason": "Kenntnisse nennen.",
        }
        with self.assertRaisesRegex(ValidationError, "experience requires evidence"):
            PostingKeyword.model_validate(keyword)
        with self.assertRaisesRegex(ValidationError, "role context belongs in the letter"):
            PostingKeyword.model_validate({**keyword, "use": "role_context"})

    def test_large_local_profile_shortlists_after_approval_and_reuses_selection(self):
        extra_facts = [{"id": f"extra-{i}", "text": "Zusätzlicher Profilbeleg."} for i in range(50)]
        profile = Profile.model_validate({**self.profile.model_dump(), "goals": extra_facts})
        evidence = profile.evidence(application_only=True)
        context = {"evidence": evidence}

        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            folder = Path(temporary)
            run = Run(
                routing=Routing(mode="local", ollama_model="mock"),
                language="de",
                profile_hash=profile_hash(profile),
                date=date.today(),
            )
            application = Application(folder, folder, run, profile, Contact(name="Erika Beispiel"))
            with patch.object(
                application.models, "ask", return_value=Selection(evidence_ids=["proof"])
            ) as ask:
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
        offer = Offer.model_validate(
            {
                "is_job_posting": True,
                "company": "Musterfirma",
                "title": "Projektmanagement",
                "tasks": [
                    {
                        "text": "In einem Team Terminpläne und Projektberichte erstellen sowie praktische Erfahrung einbringen.",
                        "source_ids": ["angebot"],
                        "inferred": False,
                    }
                ],
                "requirements": [],
                "employer": [],
                "unknowns": [],
            }
        )
        evidence = {
            "grid": {
                "section": "projects",
                "text": "Praktische Erfahrung mit einem Stromnetz sowie Testdatensätzen.",
            },
            "report": {"section": "projects", "text": "Projektberichte für eine Einführung erstellt."},
            "role": {"section": "roles", "text": "Terminpläne abgestimmt."},
        }
        selection = shortlist_evidence(offer, evidence)
        self.assertEqual(set(selection.evidence_ids), {"report", "role"})

    def test_codex_shortlist_finds_management_experience_described_as_concrete_tasks(self):
        offer = Offer.model_validate(
            {
                "is_job_posting": True,
                "company": "Musterfirma",
                "title": "Projektmanagement",
                "tasks": [
                    {
                        "text": "Standardisierte Managementberichte erstellen und als Ansprechperson fungieren.",
                        "source_ids": ["angebot"],
                        "inferred": False,
                    }
                ],
                "requirements": [],
                "employer": [],
                "unknowns": [],
            }
        )
        evidence = {
            "agenda": {
                "section": "roles",
                "entry_id": "office",
                "source_types": ["Z"],
                "text": "Sitzungsagenden vorbereitet und Vereinbarungen protokolliert.",
            },
            "liaison": {
                "section": "roles",
                "entry_id": "office",
                "source_types": ["S"],
                "text": "Zwischen Beteiligten vermittelt und Übergaben koordiniert.",
            },
            "spreadsheet": {
                "section": "roles",
                "entry_id": "office",
                "source_types": ["Z"],
                "text": "Excel-basierte Übersichten gepflegt und Daten erfasst.",
            },
            "interpretation": {
                "section": "roles",
                "entry_id": "office",
                "source_types": ["I"],
                "text": "Denkbar wären Sitzungsagenden, Protokolle und Excel-Übersichten.",
            },
            **{
                f"general-{number}": {"section": "goals", "text": "Interesse an Projektmanagement."}
                for number in range(25)
            },
        }
        selection = set(shortlist_evidence(offer, evidence).evidence_ids)
        self.assertTrue({"agenda", "liaison", "spreadsheet"} <= selection)
        self.assertNotIn("interpretation", selection)

    def test_codex_shortlist_keeps_details_from_the_role_linked_to_a_skill(self):
        offer = Offer.model_validate(
            {
                "is_job_posting": True,
                "company": "Musterfirma",
                "title": "IT-Projektarbeit",
                "tasks": [
                    {
                        "text": "Neue IT-Funktionen einführen und Abläufe automatisieren.",
                        "source_ids": ["angebot"],
                        "inferred": False,
                    }
                ],
                "requirements": [],
                "employer": [],
                "unknowns": [],
            }
        )
        evidence = {
            "build": {
                "section": "skills",
                "entry_ids": ["developer"],
                "text": "IT-Funktionen unterstützt; Erfahrung mit Build-Tools.",
            },
            "specific": {
                "section": "roles",
                "entry_id": "developer",
                "source_types": ["Z"],
                "text": "Applikationen der internen Build-Tools entwickelt und getestet.",
            },
            "other-role": {
                "section": "roles",
                "entry_id": "other",
                "source_types": ["Z"],
                "text": "Diverse Build-Tools entwickelt.",
            },
            **{
                f"other-{number}": {"section": "skills", "text": "Erfahrung mit IT-Funktionen."}
                for number in range(25)
            },
        }
        selection = set(shortlist_evidence(offer, evidence).evidence_ids)
        self.assertEqual(len(selection), 24)
        self.assertTrue({"build", "specific"} <= selection)
        self.assertNotIn("other-role", selection)

    def test_shortlist_finds_process_work_and_projects_without_shared_keywords(self):
        offer = Offer.model_validate(
            {
                "is_job_posting": True,
                "company": "Musterfirma",
                "title": "Werkstudent Wirtschaftsinformatik",
                "tasks": [
                    {
                        "text": "Prozessabläufe systematisieren und Entscheidungsvorlagen erstellen.",
                        "source_ids": ["angebot"],
                        "inferred": False,
                    },
                ],
                "requirements": [],
                "employer": [],
                "unknowns": [],
            }
        )
        evidence = {
            "agenda": {
                "section": "roles",
                "entry_id": "office",
                "source_types": ["Z"],
                "text": "Sitzungsagenden abgestimmt und Ergebnisse protokolliert.",
            },
            "handover": {
                "section": "engagement",
                "entry_id": "club",
                "source_types": ["S"],
                "text": "Feste Tagesordnung eingeführt und Sitzungsprotokolle zugänglich gemacht.",
            },
            "simulation": {
                "section": "projects",
                "entry_id": "experiment",
                "source_types": ["S"],
                "text": "Eigene Simulation für mehrere Szenarien aufgebaut.",
            },
            **{
                f"other-{number}": {"section": "roles", "text": "Wirtschaftsinformatik"}
                for number in range(25)
            },
        }
        selected = shortlist_evidence(offer, evidence).evidence_ids
        self.assertEqual(len(selected), 24)
        self.assertTrue({"agenda", "handover", "simulation"} <= set(selected))

    def test_letter_body_rejects_sign_offs_and_exact_repetitions(self):
        body = LetterParagraph(
            text="Ich stelle den Ablauf im Projektteam vor.", evidence_ids=[], source_ids=[]
        )
        sign_off = body.model_copy(update={"text": f"{body.text} Mit freundlichen Grüßen"})
        with self.assertRaisesRegex(ApplyError, "Anrede oder Grußformel"):
            validate_letter_body([sign_off])
        with self.assertRaisesRegex(ApplyError, "mehrfach"):
            validate_letter_body([body, body.model_copy(update={"text": body.text.upper()})])

    def test_letter_flags_surface_regressions_and_keyword_inflections(self):
        letter = Letter.model_validate(
            {
                "opening": {
                    "text": "Die Stelle Werkstudent für interne Prozesse interessiert mich.",
                    "evidence_ids": [],
                    "source_ids": [],
                },
                "examples": [
                    {"text": "Ich habe eine Routine strukturiert.", "evidence_ids": [], "source_ids": []}
                ],
                "ending": {
                    "text": "Ich möchte Abläufe dokumentieren. Mit dem Team möchte ich die Lösung erproben. "
                    "Ich kann 15–20 Wochenstunden arbeiten. 15 Stunden pro Woche passen mir am besten.",
                    "evidence_ids": [],
                    "source_ids": [],
                },
            }
        )
        self.assertEqual(len(letter_surface_issues(letter, "Werkstudent für interne Prozesse")), 3)
        self.assertFalse(contains_keyword("digitale Geschäftsprozesse", "digitalen Geschäftsprozessen"))
        self.assertTrue(
            possible_german_inflection("digitale Geschäftsprozesse", "digitalen Geschäftsprozessen")
        )
        self.assertFalse(
            possible_german_inflection("digitale Medien und Lernprozesse", "digitalen Geschäftsprozessen")
        )

    def test_exact_target_can_use_supported_fragment_of_full_ad_phrase(self):
        candidate = {
            "term": "Eingeschriebene/r Student/-in der Wirtschaftsinformatik",
            "priority": "required",
            "placement": "cv",
            "use": "experience",
            "evidence_ids": ["study"],
            "reason": "Studienfach",
        }
        evidence = {"study": {"text": "Masterstudium Wirtschaftsinformatik"}}
        (target,) = plan_exact_keywords([candidate], evidence)
        self.assertEqual(target["term"], candidate["term"])
        self.assertEqual(target["exact_term"], "Wirtschaftsinformatik")
        self.assertEqual(target["exact_in"], ["cv"])
        self.assertFalse(plan_exact_keywords([candidate], {})[0]["exact_in"])

    def test_reader_can_restart_with_expanded_evidence_and_keep_exact_terms(self):
        extra = {
            "text": "[S] Drei Prüfroutinen an Testdaten verglichen.",
            "source_types": ["S"],
            "section": "projects",
        }
        offer = {"title": "Analyst", "company": "Musterfirma", "tasks": [{"text": "SQL-Berichte prüfen"}]}
        exact = {
            "term": "SQL-Berichte",
            "priority": "task",
            "use": "role_context",
            "placement": "letter",
            "evidence_ids": [],
            "exact_term": "SQL-Berichte",
            "exact_in": ["letter"],
        }
        first = {
            "opening": {
                "text": "ich interessiere mich dafür, Ihre SQL-Berichte verständlicher zu machen.",
                "evidence_ids": [],
                "source_ids": ["angebot"],
            },
            "examples": [
                {
                    "text": "Für meine Abteilung habe ich regelmäßige Auswertungen erstellt.",
                    "evidence_ids": ["proof"],
                    "source_ids": [],
                }
            ],
            "ending": {
                "text": "Bei Ihnen würde ich die Berichte weiterentwickeln.",
                "evidence_ids": [],
                "source_ids": [],
            },
        }
        restarted = {
            **first,
            "examples": [
                {
                    "text": "An Testdaten habe ich drei Prüfroutinen miteinander verglichen.",
                    "evidence_ids": ["test-cases"],
                    "source_ids": [],
                }
            ],
        }
        calls = []

        def request(_models, _provider, _model, _key, prompt, schema):
            stage = schema["title"]
            calls.append(stage)
            payload = json.loads(prompt.split("Eingabedaten (JSON):\n", 1)[1].split("\nKorrektur:", 1)[0])
            if stage == "LetterOptions":
                restart = "restart_feedback" in payload
                self.assertEqual("test-cases" in payload["evidence"], restart)
                ref = "test-cases" if restart else "proof"
                return {
                    "options": [
                        {
                            "plan": {
                                "task": "Berichte prüfen",
                                "opening_focus": "Nachvollziehbare Fehlerprüfung",
                                "motivation": None,
                                "example": {
                                    "text": payload["evidence"][ref]["text"],
                                    "evidence_ids": [ref],
                                },
                                "supporting_examples": [],
                                "connection": "Eigenständige Prüfungen",
                                "constraints": [],
                                "required_evidence_ids": [],
                            },
                            "role_fit": 2,
                            "substance": 2,
                            "concrete_evidence": 2,
                            "motivation_fit": 1,
                            "rationale": "Eigene Arbeit für den Aufgabenbezug.",
                        }
                    ]
                }
            if stage == "Letter":
                if calls.count(stage) == 1:
                    return {
                        **first,
                        "opening": {**first["opening"], "text": "ich interessiere mich für Berichte."},
                    }
                if calls.count(stage) == 2:
                    self.assertIn("Pflichtbegriffe im genauen Wortlaut: SQL-Berichte", prompt)
                    return first
                return restarted
            if stage == "EditorialCritique":
                if calls.count(stage) == 1:
                    return {
                        "decision": "restart",
                        "findings": [
                            {
                                "quote": first["examples"][0]["text"],
                                "problem": "Keine konkrete eigene Entscheidung.",
                                "correction": "Ein technisches Beispiel mit einem überprüfbaren Vorgehen suchen.",
                            }
                        ],
                    }
                return {"decision": "keep", "findings": []}
            self.assertEqual(stage, "EditorialComparison")
            winner = next(
                key
                for key, paragraphs in payload["versions"].items()
                if "Testdaten" in " ".join(paragraphs)
            )
            return {"preference": winner, "reason": "Konkrete Prüfung anhand von Testdaten."}

        with (
            TemporaryDirectory() as temporary,
            patch.object(Models, "_request", request),
            redirect_stdout(StringIO()),
        ):
            folder = Path(temporary)
            (folder / ".checkpoints").mkdir(mode=0o700)
            run = Run(
                routing=Routing(mode="codex", ollama_model="mock"),
                language="de",
                profile_hash=profile_hash(self.profile),
                date=date.today(),
            )
            app = Application(folder, folder, run, self.profile, Contact(name="Erika Beispiel"))
            _, result = app._write_letter(
                {
                    "offer": offer,
                    "evidence": self.profile.evidence(application_only=True),
                    "replan_evidence": {"test-cases": extra},
                    "keywords": [exact],
                    "application_plan": {"letter_examples": []},
                },
                {"angebot"},
                "Nur belegte Aussagen.",
            )
            self.assertEqual(result.letter.examples[0].evidence_ids, ["test-cases"])
            self.assertEqual(calls.count("LetterOptions"), 2)
            self.assertNotIn("LetterReview", calls)
            report = json.loads((folder / "letter-assessment.json").read_text())
            self.assertTrue(report["restart"]["accepted"])

    def test_prose_can_merge_paragraphs_and_reject_a_tie_or_changed_meaning(self):
        letter = Letter.model_validate(
            {
                "opening": {
                    "text": "mich interessiert, wie Sie SQL-Berichte einsetzen.",
                    "evidence_ids": [],
                    "source_ids": ["angebot"],
                },
                "examples": [
                    {
                        "text": "Ich habe monatliche SQL-Berichte erstellt.",
                        "evidence_ids": ["proof"],
                        "source_ids": [],
                    }
                ],
                "ending": {
                    "text": "Die Berichte Ihres Teams würde ich gern weiterentwickeln.",
                    "evidence_ids": [],
                    "source_ids": [],
                },
                "availability": {
                    "text": "Ab Februar kann ich 15 Stunden pro Woche arbeiten.",
                    "evidence_ids": ["profile-availability"],
                    "source_ids": [],
                },
            }
        )
        approved = LetterReview(letter=letter, changes=[], concerns=["Abschlussdatum prüfen."])
        combined = letter.examples[0].model_copy(
            update={
                "text": "Für meine bisherige Abteilung habe ich monatliche SQL-Berichte erstellt. "
                "Jetzt würde ich gern die Berichte Ihres Teams weiterentwickeln.",
            }
        )
        context = {
            "offer": {"title": "Analyst", "company": "Musterfirma"},
            "evidence": {},
            "keywords": [{"exact_term": "SQL-Berichte", "exact_in": ["letter"]}],
        }
        for scenario in ("accept", "tie", "changed_meaning", "missing_term"):
            calls = []

            def request(_models, _provider, _model, _key, prompt, schema):
                calls.append(schema["title"])
                payload = json.loads(
                    prompt.split("Eingabedaten (JSON):\n", 1)[1].split("\nKorrektur:", 1)[0]
                )
                if schema["title"] == "LetterProse":
                    self.assertEqual(list(payload["evidence"]), ["proof"])
                    self.assertEqual(payload["exact_terms"], ["SQL-Berichte"])
                    self.assertNotIn(letter.availability.text, prompt)
                    if scenario == "missing_term":
                        alternate = [
                            paragraph.model_copy(
                                update={"text": paragraph.text.replace("SQL-Berichte", "Berichte")}
                            )
                            for paragraph in (letter.opening, combined)
                        ]
                    else:
                        alternate = [letter.opening, combined]
                    return {"body": [item.model_dump() for item in alternate]}
                self.assertEqual(schema["title"], "LetterProseComparison")
                self.assertNotIn("approved_body", payload)
                self.assertEqual(payload["confirmed_availability"], letter.availability.text)
                chosen = next(
                    label
                    for label, paragraphs in payload["versions"].items()
                    if combined.text in paragraphs
                )
                return {
                    "preference": "tie" if scenario == "tie" else chosen,
                    "reason": "Die Verbindung zur neuen Stelle steht direkt beim Beispiel.",
                    "content_preserved": scenario != "changed_meaning",
                }

            with (
                self.subTest(scenario=scenario),
                TemporaryDirectory() as temporary,
                patch.object(Models, "_request", request),
                redirect_stdout(StringIO()),
            ):
                folder = Path(temporary)
                (folder / ".checkpoints").mkdir()
                run = Run(
                    routing=Routing(mode="codex", ollama_model="mock"),
                    language="de",
                    profile_hash=profile_hash(self.profile),
                    date=date.today(),
                )
                app = Application(folder, folder, run, self.profile, Contact(name="Erika Beispiel"))
                result, report = app._polish_letter(context, approved, "Nur belegte Aussagen.")
                if scenario == "accept":
                    self.assertEqual(
                        result.letter.paragraphs(), [letter.opening, combined, letter.availability]
                    )
                    self.assertEqual(result.concerns, approved.concerns)
                    self.assertEqual(report["status"], "accepted")
                else:
                    self.assertEqual(result, approved)
                    self.assertEqual(report["status"], "kept")
                if scenario == "missing_term":
                    self.assertEqual(calls, ["LetterProse", "LetterProse"])
                    self.assertIn("SQL-Berichte", report["reason"])

    @unittest.skipUnless(shutil.which("typst"), "Typst is required for the PDF regression test")
    def test_draft_review_and_pdf_obey_evidence_rules(self):
        profile = Profile.model_validate(
            {
                **self.profile.model_dump(),
                "roles": [
                    {
                        **self.profile.roles[0].model_dump(),
                        "facts": [
                            self.profile.roles[0].facts[0].model_dump(),
                            {
                                "id": "test-details",
                                "text": "[Z] Prüfroutinen für fehlende Werte entwickelt.",
                            },
                        ],
                    },
                    *(role.model_dump() for role in self.profile.roles[1:]),
                ],
                "projects": [
                    {
                        "id": "sample",
                        "title": "Eigenes Simulationsprojekt",
                        "facts": [
                            {
                                "id": "sample-proof",
                                "text": "[S] Eine Simulationsumgebung in Python entwickelt.",
                            },
                            {"id": "sample-evaluation", "text": "[S] Zwei Szenarien ausgewertet."},
                            {"id": "sample-private", "text": "[INTERN] Internes Projektmaterial"},
                        ],
                    }
                ],
                "engagement": [
                    {
                        "id": "club",
                        "title": "Vereinsarbeit",
                        "facts": [
                            {
                                "id": "club-proof",
                                "text": "[S] Den Zeitplan für eine Vereinsveranstaltung abgestimmt.",
                            },
                            {
                                "id": "club-minutes",
                                "text": "[S] Vereinbarungen mit dem Organisationsteam protokolliert.",
                            },
                        ],
                    }
                ],
                "goals": [
                    *self.profile.goals,
                    {"id": "report-interest", "text": "[S] Ich gehe gern Abweichungen in Daten nach."},
                ],
                "letter_supporting_only": ["club-minutes"],
            }
        )
        match = {"text": "SQL-Berichte erstellt [Z] [proof].", "evidence_ids": ["proof"]}
        draft = Draft.model_validate(
            {
                "cv": {
                    "summary": {
                        "text": "Ich gehe Abweichungen in Daten gern auf den Grund.",
                        "evidence_ids": ["report-interest"],
                    },
                    "headline": None,
                    "availability": None,
                    "roles": [
                        {"id": "trainee", "bullets": []},
                        {
                            "id": "role",
                            "bullets": [
                                match,
                                {"text": "Mit SQL gearbeitet.", "evidence_ids": ["sql"]},
                                {
                                    "text": "Prüfroutinen für fehlende Werte entwickelt.",
                                    "evidence_ids": ["test-details"],
                                },
                            ],
                        },
                        {"id": "tutoring", "bullets": []},
                    ],
                    "education": [
                        {
                            "id": "study",
                            "bullets": [{"text": "Bachelorabschluss", "evidence_ids": ["degree"]}],
                        }
                    ],
                    "skills": [{"category": "Datenbanken", "text": "SQL", "evidence_ids": ["sql"]}],
                    "projects": [
                        {
                            "id": "sample",
                            "bullets": [
                                {
                                    "text": "Eine Simulationsumgebung in Python entwickelt.",
                                    "evidence_ids": ["sample-proof"],
                                },
                                {
                                    "text": "Zwei Szenarien ausgewertet.",
                                    "evidence_ids": ["sample-evaluation"],
                                },
                            ],
                        }
                    ],
                    "engagement": [
                        {
                            "id": "club",
                            "bullets": [
                                {
                                    "text": "Den Zeitplan für eine Vereinsveranstaltung abgestimmt.",
                                    "evidence_ids": ["club-proof"],
                                },
                                {"text": "Vereinbarungen protokolliert.", "evidence_ids": ["club-minutes"]},
                            ],
                        }
                    ],
                    "portfolio_focus": "engagement",
                },
                "letter": [
                    {
                        "text": "ich gehe gern Abweichungen in Daten nach. Ihre Monatsberichte bieten dafür einen Ansatzpunkt.",
                        "evidence_ids": ["report-interest"],
                        "source_ids": ["angebot"],
                    },
                    {
                        "text": "Die Auswertungen zeigen, welche Zahlen im Monatsvergleich voneinander abweichen.",
                        "evidence_ids": ["proof"],
                        "source_ids": [],
                    },
                    {
                        "text": "Im Verein habe ich den Zeitplan für eine Veranstaltung abgestimmt.",
                        "evidence_ids": ["club-proof"],
                        "source_ids": [],
                    },
                    {
                        "text": "Ich freue mich darauf, im Gespräch mehr über Ihre Projekte zu erfahren.",
                        "evidence_ids": [],
                        "source_ids": [],
                    },
                ],
            }
        )
        reviewed = draft.model_copy(deep=True)
        reviewed.cv.roles.pop()
        reviewed.cv.roles[1].bullets.pop()
        reviewed.cv.summary.text = "Ich entwickle gern Datenprüfungen, die Abweichungen sichtbar machen."
        paragraphs = [paragraph.model_dump() for paragraph in draft.letter]
        letter_draft = {"opening": paragraphs[0], "examples": paragraphs[1:-1], "ending": paragraphs[-1]}
        letter_plan = {
            "task": "SQL-Berichte erstellen.",
            "opening_focus": "Auswertungen für Monatsvergleiche erstellen.",
            "motivation": {
                "text": "Planungsnotiz zum Interesse an Abweichungen.",
                "evidence_ids": ["report-interest"],
            },
            "example": {"text": "Planungsnotiz zu SQL-Berichten.", "evidence_ids": ["proof"]},
            "supporting_examples": [
                {"text": "Planungsnotiz zum Zeitplan.", "evidence_ids": ["club-proof"]}
            ],
            "connection": "Monatsvergleiche machen wiederkehrende Abweichungen nachvollziehbar.",
            "constraints": [],
            "required_evidence_ids": [],
        }
        initial_plan = {
            **letter_plan,
            "example": letter_plan["supporting_examples"][0],
            "supporting_examples": [letter_plan["example"]],
        }
        alternative_plan = {**letter_plan, "supporting_examples": []}
        background_plan = {
            **alternative_plan,
            "example": {
                "text": "Vereinbarungen mit dem Organisationsteam protokolliert.",
                "evidence_ids": ["club-minutes"],
            },
        }
        reordered_letter = {
            "opening": {
                "text": "Ihre Monatsberichte sprechen mich an, weil darin Abweichungen sichtbar werden.",
                "evidence_ids": ["report-interest"],
                "source_ids": ["angebot"],
            },
            "examples": [
                {**paragraphs[1], "text": "Für Monatsvergleiche habe ich SQL-Berichte erstellt."},
            ],
            "ending": {**paragraphs[-1], "text": "Ich möchte Ihre Monatsberichte weiterentwickeln."},
        }
        calls = []

        def request(_models, provider, _model, _key, prompt, schema):
            stage = schema["title"]
            calls.append(stage)
            self.assertEqual(provider, "codex")
            for value in (
                "Vertrauliches Detail",
                "Offener Abschluss",
                "Private availability",
                "Private strategy note",
                "Internes Projektmaterial",
            ):
                self.assertNotIn(value, prompt)
            if stage not in ("Fit", "EditorialCritique", "EditorialComparison"):
                self.assertIn("jede Teilaussage einzeln", prompt)
                self.assertIn('"source_types": ["Z"]', prompt)
            if stage in ("CV", "CVReview", "LetterOptions"):
                self.assertIn('"source_types": ["I"]', prompt)
                self.assertIn('"source_types": ["D"]', prompt)
            if stage in ("CV", "CVReview", "Letter", "LetterReview"):
                self.assertIn('"editorial_reference"', prompt)
            if stage == "LetterOptions":
                self.assertIn('"approved_strategy": "Berichtserfahrung betonen."', prompt)
                self.assertIn('"example_candidates": [["proof"]]', prompt)
                self.assertIn('"supporting_only_ids": ["club-minutes"]', prompt)
                self.assertIn('"interest_ids": ["report-interest"]', prompt)
                self.assertIn('"test-details"', prompt)
            if stage in ("Letter", "LetterReview"):
                data = json.loads(prompt.split("Eingabedaten (JSON):\n", 1)[1].split("\nKorrektur:", 1)[0])
                is_revision = stage == "LetterReview"
                wanted_evidence = (
                    {"proof", "report-interest"}
                    if is_revision
                    else {"proof", "club-proof", "report-interest"}
                )
                self.assertEqual(set(data["evidence"]), wanted_evidence)
                self.assertEqual(data["letter_plan"]["connection"], letter_plan["connection"])
                self.assertEqual(
                    data["letter_plan"]["main_example_ids"], ["proof"] if is_revision else ["club-proof"]
                )
                self.assertEqual(
                    data["letter_plan"]["supporting_example_ids"], [] if is_revision else [["proof"]]
                )
                self.assertEqual(data["letter_plan"]["motivation_ids"], ["report-interest"])
                self.assertNotIn("Planungsnotiz", json.dumps(data, ensure_ascii=False))
                self.assertNotIn("title", data["offer"])
                if is_revision:
                    self.assertTrue(data["replace_example"])
            if stage in ("CV", "CVReview"):
                self.assertIn('"interest_ids": ["report-interest"]', prompt)
                self.assertIn("category", schema["$defs"]["SkillGroup"]["required"])
                self.assertIn('"approved_strategy": "Berichtserfahrung betonen."', prompt)
                self.assertIn('"role": ["proof", "role", "sql", "test-details"]', prompt)
                self.assertIn('"trainee": ["trainee"]', prompt)
                self.assertIn(
                    '"portfolio_projects": {"sample": ["sample-proof", "sample-evaluation"]}', prompt
                )
            elif stage != "ApplicationPlan":
                self.assertNotIn("sample-proof", prompt)
            if stage == "CVReview":
                self.assertIn('"cv_render_preview":', prompt)
                self.assertIn('"period": "2022–2024"', prompt)
                self.assertIn("jede überarbeitete oder neue Formulierung erneut", prompt)
            if stage == "Letter":
                self.assertIn("zusammenhängende, persönliche Prosa", prompt)
                self.assertIn('"letter_plan"', prompt)
                if calls.count("Letter") == 1:
                    return {
                        **letter_draft,
                        "opening": {**paragraphs[0], "text": "Sehr geehrte Damen und Herren,"},
                    }
                self.assertIn("Der Briefkörper darf keine Anrede", prompt)
            if stage == "LetterReview":
                self.assertIn('"letter_plan"', prompt)
                if calls.count("LetterReview") == 1:
                    return {
                        "letter": {
                            **reordered_letter,
                            "opening": {**reordered_letter["opening"], "source_ids": []},
                        },
                        "changes": [],
                        "concerns": [],
                    }
                self.assertIn("Verbinde die Einleitung mit der konkreten Ausschreibung", prompt)
            if stage == "EditorialCritique":
                data = json.loads(prompt.split("Eingabedaten (JSON):\n", 1)[1])
                self.assertNotIn("evidence", data)
                self.assertNotIn("letter_plan", data)
                quote = "Im Verein habe ich den Zeitplan" if "paragraphs" in data else "Mit SQL gearbeitet."
                return {
                    "decision": "edit",
                    "findings": [
                        {
                            "quote": quote,
                            "problem": "Der Nutzen bleibt offen.",
                            "correction": "Den Bezug präzisieren.",
                        },
                    ],
                }
            if stage == "EditorialComparison":
                data = json.loads(prompt.split("Eingabedaten (JSON):\n", 1)[1])
                self.assertEqual(set(data["versions"]), {"a", "b"})
                if isinstance(data["versions"]["a"], dict):
                    variants = data["versions"]
                    self.assertEqual(variants["a"]["roles"], variants["b"]["roles"])
                    self.assertIn(
                        "Prüfroutinen für fehlende Werte entwickelt.", variants["a"]["roles"][0]["bullets"]
                    )
                    preferred = next(
                        key
                        for key, value in variants.items()
                        if value["summary"] == reviewed.cv.summary.text
                    )
                    return {
                        "preference": preferred,
                        "reason": "Der Leitsatz nennt die konkrete fachliche Arbeit.",
                    }
                preferred = next(
                    key
                    for key, value in data["versions"].items()
                    if value[0].startswith("Ihre Monatsberichte")
                )
                return {"preference": preferred, "reason": "Die Dokumente benennen den Monatsvergleich."}
            return {
                "Fit": {"strengths": [], "transferable": [], "gaps": []},
                "ApplicationPlan": {
                    "coverage": [
                        {
                            "criterion_id": "task-1",
                            "matches": [
                                {
                                    "text": "SQL-Berichte erstellt.",
                                    "evidence_ids": ["proof"],
                                    "relation": "direct",
                                }
                            ],
                            "gap": None,
                        }
                    ],
                    "cv_entries": [
                        {"entry_id": "role", "evidence_ids": ["proof", "test-details"]},
                        {"entry_id": "club", "evidence_ids": ["club-proof"]},
                        {"entry_id": "sample", "evidence_ids": ["sample-proof"]},
                    ],
                    "letter_examples": [{"text": "SQL-Berichte erstellt.", "evidence_ids": ["proof"]}],
                },
                "CV": draft.cv.model_dump(),
                "CVReview": {"cv": reviewed.cv.model_dump(), "changes": [], "concerns": []},
                "Letter": letter_draft,
                "LetterOptions": {
                    "options": [
                        {
                            "plan": background_plan,
                            "role_fit": 2,
                            "substance": 2,
                            "concrete_evidence": 2,
                            "motivation_fit": 2,
                            "rationale": "Vereinsprotokolle (club-minutes).",
                        },
                        {
                            "plan": alternative_plan,
                            "role_fit": 2,
                            "substance": 2,
                            "concrete_evidence": 2,
                            "motivation_fit": 1,
                            "rationale": "SQL-Berichte (proof) zeigen die Auswertungspraxis.",
                        },
                        {
                            "plan": initial_plan,
                            "role_fit": 2,
                            "substance": 2,
                            "concrete_evidence": 2,
                            "motivation_fit": 2,
                            "rationale": "Vereinsablauf (club-proof) und Auswertung (proof).",
                        },
                    ]
                },
                "LetterReview": {"letter": reordered_letter, "changes": [], "concerns": []},
                "LetterProse": {
                    "body": [
                        reordered_letter["opening"],
                        *reordered_letter["examples"],
                        reordered_letter["ending"],
                    ]
                },
            }[stage]

        with (
            TemporaryDirectory() as temporary,
            patch.object(Models, "_request", request),
            redirect_stdout(StringIO()),
        ):
            folder = Path(temporary)
            save(
                folder / "sources.json",
                Sources(
                    sources=[
                        Source(
                            id="angebot",
                            kind="posting",
                            url="https://example.com/job",
                            text="SQL-Berichte erstellen.",
                        ),
                    ]
                ),
            )
            save(
                folder / "selection.json",
                Selection(
                    evidence_ids=[
                        ref
                        for ref, item in profile.evidence(application_only=True).items()
                        if item["section"] not in ("projects", "goals") and ref != "test-details"
                    ]
                ),
            )
            (folder / "strategy.md").write_text(
                "Berichtserfahrung betonen.\n\n[INTERN] Private strategy note",
                encoding="utf-8",
            )
            (folder / "offer.json").write_text(
                Offer.model_validate(
                    {
                        "is_job_posting": True,
                        "company": "Musterfirma",
                        "title": "Analyst",
                        "tasks": [
                            {"text": "SQL-Berichte erstellen", "source_ids": ["angebot"], "inferred": False}
                        ],
                        "requirements": [],
                        "employer": [],
                        "unknowns": [],
                    }
                ).model_dump_json(),
                encoding="utf-8",
            )
            run = Run(
                routing=Routing(mode="codex", ollama_model="mock"),
                language="de",
                profile_hash=profile_hash(profile),
                date=date.today(),
            )
            application = Application(folder, folder, run, profile, Contact(name="Erika Beispiel"))
            application.process(approve=True)
            self.assertEqual(
                calls,
                [
                    "Fit",
                    "ApplicationPlan",
                    "CV",
                    "EditorialCritique",
                    "CVReview",
                    "EditorialComparison",
                    "LetterOptions",
                    "Letter",
                    "Letter",
                    "EditorialCritique",
                    "LetterReview",
                    "LetterReview",
                    "EditorialComparison",
                    "LetterProse",
                ],
            )
            cv_pages = [page.extract_text() for page in PdfReader(folder / "lebenslauf.pdf").pages]
            self.assertEqual(len(cv_pages), 2)
            self.assertIn("Prüfroutinen", cv_pages[0])
            self.assertNotIn("Eigenes Simulationsprojekt", cv_pages[0])
            self.assertLess(
                cv_pages[1].index("Vereinsarbeit"), cv_pages[1].index("Eigenes Simulationsprojekt")
            )
            cv = "\n".join(cv_pages)
            letter = "\n".join(
                page.extract_text() for page in PdfReader(folder / "motivationsschreiben.pdf").pages
            )
            self.assertIn("Bachelorabschluss", cv)
            self.assertIn("2022–2024", cv)
            self.assertIn("Mit SQL gearbeitet.", cv)
            self.assertIn(reviewed.cv.summary.text, " ".join(cv.split()))
            self.assertIn("Datenbanken: SQL", " ".join(cv.split()))
            self.assertIn("Eigenes Simulationsprojekt", cv)
            self.assertNotIn("Simulationsprojekt", letter)
            self.assertLess(cv.index("Werkstudentin"), cv.index("Frühere Ausbildungstätigkeit"))
            self.assertIn("SQL-Berichte erstellt.", letter)
            self.assertIn("Ihre Monatsberichte sprechen mich an", letter)
            self.assertNotIn("Zeitplan", letter)
            assessment = json.loads((folder / "letter-assessment.json").read_text())
            self.assertEqual(assessment["selected_option"], 2)
            self.assertEqual([item["score"] for item in assessment["options"]], [10, 9])
            self.assertEqual(
                assessment["excluded_options"][0]["plan"]["example"]["evidence_ids"], ["club-minutes"]
            )
            self.assertEqual(letter_frame_counts(letter), (1, 1))
            for value in (
                "Vertrauliches Detail",
                "Spekulative Qualifikation",
                "Sekundäre Einschätzung",
                "Offener Abschluss",
                "Private availability",
                "[S]",
                "[Z]",
                "[proof",
                "[angebot]",
                "[Z:",
                "noch erfragen",
                "laut bisherigem CV",
                "Schulpraktikum",
                "Private Nachhilfe",
            ):
                self.assertNotIn(value, cv + letter)
            self.assertIn("[Z] [proof]", (folder / "application-review.json").read_text(encoding="utf-8"))
            self.assertIn("`proof` [Z]", (folder / "quality.md").read_text(encoding="utf-8"))
            self.assertIn("Wörter Fließtext.", (folder / "quality.md").read_text(encoding="utf-8"))

            draft.cv.summary.text = "[INTERN] nicht für den Versand"
            with self.assertRaisesRegex(ApplyError, r"\[INTERN\]"):
                _verify_claim(draft.cv.summary, {"report-interest"}, "CV-Profiltext")
            draft.cv.summary.evidence_ids = ["private-mixed"]
            with self.assertRaisesRegex(ApplyError, "ungültige Zuordnung"):
                _verify_claim(draft.cv.summary, {"proof", "sql"}, "CV-Profiltext")
