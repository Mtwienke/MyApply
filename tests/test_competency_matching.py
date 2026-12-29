import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from myapply.data import Profile, load_yaml
from myapply.discovery import matching
from myapply.discovery.cli import dispatch, parser
from myapply.discovery.engine import run, shortlist
from myapply.discovery.inventory import Inventory
from myapply.discovery.profile import Search
from myapply.discovery.providers import Batch, Vacancy
from myapply.discovery.report import write_shortlist
from myapply.discovery.store import Ledger


def job(text, **fields):
    return Vacancy(
        title="Working Student",
        external_id="synthetic",
        url="https://example.org/job",
        description=text,
        **fields,
    )


class CompetencyMatching(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "skills.json"
        self.data = json.loads(Path("examples/skills.json").read_text())
        self.candidate = load_yaml(Path("examples/profile.yaml"), Profile)
        self.profile = Search(
            name="example",
            mandatory={"employment": ["student"], "max_hours": 20},
            providers={"arbeitnow": {}},
            matching={
                "mode": "shadow",
                "inventory": self.path.name,
                "activity": {
                    "analysis": {
                        "weight": 2,
                        "positive": ["process analysis", "Prozessanalyse", "translate customer problems"],
                        "negative": ["predefined tickets"],
                    },
                    "design": {
                        "weight": 2,
                        "positive": ["solution design", "design models"],
                        "negative": ["manual regression testing"],
                    },
                    "delivery": {
                        "weight": 1,
                        "positive": ["build prototypes", "implement workflows"],
                        "negative": ["sales prospecting"],
                    },
                },
                "development": {"learning": {"weight": 1, "positive": ["technical mentoring"]}},
            },
        )
        self.prepare()

    def prepare(self):
        self.path.write_text(json.dumps(self.data))
        self.index = matching.evidence_index(self.profile, self.candidate, root=self.root)

    def assess(self, text, **fields):
        return matching.assess(job(text, **fields), self.profile, self.index)

    def matches(self, text):
        return self.assess(text)["comparison"]["competencies"]

    def test_inventory_validation(self):
        self.data["interview_notes"] = {"unused": ["private-sentinel"]}
        self.prepare()
        self.assertEqual(
            Inventory.model_validate_json(self.path.read_bytes()).interview_notes,
            self.data["interview_notes"],
        )
        skill = self.data["skills"][0]
        for update in (
            {"esco_relation": "exact"},
            {"esco_relation": "close"},
            {"esco_uri": "https://example.org"},
            {"context": "unknown"},
            {"skill_family": " "},
            {"profile_refs": []},
            {"profile_refs": ["missing"]},
            {"unexpected": True},
        ):
            with self.subTest(update=update), patch.dict(skill, update), self.assertRaises(ValueError):
                self.prepare()
        self.data["skills"].append(skill)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.prepare()
        self.data["skills"].pop()
        with (
            patch.dict(skill, profile_refs=["missing"]),
            self.assertRaisesRegex(ValueError, "python-checks: missing"),
        ):
            self.prepare()
        self.candidate.verified = False
        with self.assertRaisesRegex(ValueError, "Verify"):
            self.prepare()

    def test_equivalence_relation_strength_and_deduplication(self):
        skill = self.data["skills"][1]
        skill.update(
            esco_relation="close",
            esco_label_en="write procedures",
            esco_uri="http://data.europa.eu/esco/skill/00000000-0000-4000-8000-000000000001",
        )
        self.prepare()
        first = self.matches("Anleitung required. Writing instructions preferred. Write procedures.")[0]
        self.assertEqual((first["match_type"], first["level"]), ("EQUIVALENT", "mandatory"))
        self.assertEqual(
            first["evidence"],
            [{"id": "check-documentation", "context": "professional", "provenance": "self_reported"}],
        )
        one = self.assess("Requirements: Writing instructions")["comparison"]["enhanced"]
        many = self.assess("Requirements: Writing instructions. Anleitung. Write procedures.")[
            "comparison"
        ]["enhanced"]
        self.assertEqual(one["dimensions"]["qualification"], many["dimensions"]["qualification"])
        skill["esco_relation"] = "related"
        self.prepare()
        related = self.matches("Write procedures required.")[0]
        self.assertEqual(related["match_type"], "TRANSFERABLE")
        self.assertFalse(related["supported"])
        self.assertEqual(self.matches("Python required")[0]["match_type"], "DIRECT")  # no ESCO mapping

    def test_optional_inventory_and_boundaries(self):
        self.profile.matching.inventory = None
        self.prepare()
        found = [m["competency"] for m in self.matches("JavaScript, NoSQL, R&D and .NETwork.")]
        self.assertEqual(found, ["JavaScript"])
        self.assertEqual(
            [m["term"] for m in self.matches("C#, C++, .NET, R, SQL and JavaScript required.")],
            ["c#", "c++", ".net", "r", "sql", "javascript"],
        )
        self.assertTrue(all(m["level"] == "mandatory" for m in self.matches("Requirements: C# and C++")))
        self.assertFalse(self.matches("No prior experience with Java required. SQL is not required."))
        self.assertFalse(self.matches("You excel in complex environments."))
        conflict = self.matches("SQL required. SQL is not required.")[0]
        self.assertTrue(conflict["review"])
        self.assertEqual(conflict["conflicting_excerpt"], "SQL is not required")
        mixed = self.matches("Python required, Java optional; Docker not required.")
        self.assertEqual(
            [(m["level"], m["term"]) for m in mixed], [("mandatory", "python"), ("optional", "java")]
        )

    def test_evidence_privacy_and_entry_scope(self):
        self.data["interview_notes"] = {"analysis": "private-sentinel"}
        skill = self.data["skills"][0]
        skill.update(
            profile_refs=["private-fixture", "automation-interest"],
            evidence="private-sentinel Python expert",
        )
        self.prepare()
        row = self.matches("Python required.")[0]
        self.assertEqual((row["match_type"], row["evidence"]), ("UNCONFIRMED", []))
        skill.update(profile_refs=["student-assistant"])
        self.prepare()
        self.assertIn("report-checks", [r["id"] for r in self.matches("Python")[0]["evidence"]])
        self.assertNotIn("private-sentinel", json.dumps(self.assess("Python")))
        skill.update(de="Rust", en="Rust")
        self.prepare()
        self.assertEqual(self.matches("Rust")[0]["match_type"], "UNCONFIRMED")

    def test_context_and_professional_duration(self):
        candidate = self.candidate.model_dump()
        candidate["education"][0]["facts"] = [{"id": "course", "text": "SQL coursework"}]
        candidate["engagement"] = [
            {
                "id": "club",
                "title": "Community group",
                "facts": [{"id": "club-code", "text": "Built C# tools"}],
            }
        ]
        self.candidate = Profile(**candidate)
        self.prepare()
        comparison = self.assess(
            "Minimum 3 years of professional experience with SQL required. C# preferred."
        )["comparison"]
        sql, cs = comparison["competencies"]
        self.assertEqual(sql["match_type"], "ACADEMIC")
        self.assertIn("sql", comparison["missing_mandatory"])
        self.assertEqual(cs["evidence"][0]["context"], "voluntary")
        self.assertTrue(self.matches("3 years of professional experience with C# required")[0]["review"])

    def test_activities_growth_and_synthetic_rankings(self):
        # All ten vacancies deliberately share a title. Only the advertised work differs.
        cases = [
            "Tasks: Process analysis in customer workshops; solution design and build prototypes.",
            "Tasks: Primarily implement predefined tickets from approved specifications.",
            "Responsibilities: Translate customer problems into mathematical constraints and design models.",
            "Tasks: Mostly sales prospecting and account acquisition. Limited implementation.",
            "Aufgaben: Prozessanalyse. Implement workflows across departments.",
            "Tasks: Mainly manual regression testing. Record the results.",
            "Tasks: Process analysis and solution design. Must work 40 hours per week.",
            "About us: We value solution design. Join a dynamic team.",
            "Requirements: 3 years of professional experience with SQL required.",
            "Requirements: Writing instructions. Anleitung. Writing instructions.",
        ]
        self.profile.matching.mode = "enhanced"
        rows = [self.assess(text) for text in cases]
        self.assertGreater(
            min(rows[i]["score"] for i in [0, 2, 4]), max(rows[i]["score"] for i in [1, 3, 5])
        )
        self.assertEqual((rows[6]["eligibility"], rows[6]["shortlist"]), ("ineligible", False))
        vague = rows[7]["comparison"]
        self.assertIsNone(vague["activity_fit"]["fit"])
        self.assertLess(vague["enhanced"]["coverage"], 10)
        self.assertTrue(vague["questions"])
        self.assertIn("sql", rows[8]["comparison"]["missing_mandatory"])
        self.assertEqual(len(rows[9]["comparison"]["competencies"]), 1)
        mixed = self.assess(
            "Tasks: Occasionally perform manual regression testing. Design automated tests.\n"
            "Benefits: Technical mentoring."
        )["comparison"]
        self.assertLess(abs(mixed["activity_fit"]["fit"]), 0.1)
        self.assertGreater(mixed["development_fit"]["fit"], 0)
        self.assertFalse(
            self.assess("Tasks: Develop automated tests.")["comparison"]["activity_fit"]["signals"]
        )
        self.assertFalse(
            self.assess("Requirements: Process analysis")["comparison"]["activity_fit"]["signals"]
        )

    def test_shadow_cache_and_normal_outputs(self):
        vacancy = job("Tasks: Process analysis & solution design. Python required.")
        shadow = matching.assess(vacancy, self.profile, self.index)
        legacy = self.profile.model_copy(deep=True)
        legacy.matching.mode = "legacy"
        old = matching.assess(vacancy, legacy, matching.evidence_index(legacy, self.candidate))
        self.assertEqual({k: v for k, v in shadow.items() if k != "comparison"}, old)
        ledger = Ledger(self.root / "ledger")
        self.addCleanup(ledger.db.close)

        def cached():
            return matching.evaluate(ledger, vacancy, self.profile, self.index)

        self.assertEqual(cached(), cached())
        self.data["notes"] = "private-sentinel"
        self.prepare()
        cached()
        self.profile.min_score += 1
        cached()
        with patch.object(matching, "VERSION", "changed"):
            cached()
        self.candidate.roles[0].facts[0].text = "Changed synthetic report"
        self.prepare()
        cached()
        values = ledger.db.execute("SELECT key,result FROM cache").fetchall()
        self.assertEqual(len(values), 5)
        self.assertNotIn("private-sentinel", str([tuple(v) for v in values]))
        report = run(ledger, self.profile, self.index, fetch=lambda *_: Batch(jobs=[vacancy], pages=1))
        results = shortlist(ledger, self.profile, self.index, run_id=report["id"])
        self.assertIn("comparison", results[0])
        html = Path(write_shortlist(self.root, self.profile, results)["file"]).read_text()
        self.assertIn("Ranking: shadow", html)
        self.assertIn("Process analysis &amp; solution design", html)

    def test_cli_modes_use_workspace_paths_and_keep_drafting_inputs_separate(self):
        private = self.root / ".private"
        private.mkdir()
        (private / "profile.yaml").write_text(self.candidate.model_dump_json())
        (private / "search.yaml").write_text(self.profile.model_dump_json())
        ledger = Ledger(self.root / "ledger")
        self.addCleanup(ledger.db.close)
        vacancy = job("Tasks: Build prototypes. Python required.")
        results = run(ledger, self.profile, self.index, fetch=lambda *_: Batch(jobs=[vacancy], pages=1))
        key = ledger.db.execute("SELECT job FROM hits WHERE run=?", (results["id"],)).fetchone()[0]
        for mode in ("enhanced", "shadow", "legacy"):
            args = parser().parse_args(
                [
                    "--root",
                    str(self.root),
                    "--candidate",
                    str(private / "profile.yaml"),
                    "--scoring",
                    mode,
                    "show",
                    key,
                ]
            )
            assessment = dispatch(args, ledger)["match"]
            if mode == "legacy":
                self.assertNotIn("comparison", assessment)
            else:
                expected = "enhanced" if mode == "enhanced" else "legacy"
                self.assertEqual(assessment["score"], assessment["comparison"][expected]["score"])

        def without_candidate(mode):
            args = parser().parse_args(["--root", str(self.root), "--scoring", mode, "show", key])
            return dispatch(args, ledger)["match"]

        shadow = without_candidate("shadow")
        self.assertEqual(
            {k: v for k, v in shadow.items() if k != "comparison"}, without_candidate("legacy")
        )
        self.assertTrue(shadow["comparison"]["competencies"][0]["evidence"])
        self.assertEqual(self.candidate, load_yaml(private / "profile.yaml", Profile))

    def test_claim_strength_and_shared_signals(self):
        self.data["skills"][0]["profile_refs"] = ["report-checks"]
        self.candidate.roles[0].facts[0].text = "[I] Assumed Python usage."
        self.prepare()
        self.assertFalse(self.matches("Python required")[0]["evidence"])
        self.candidate.roles[0].facts[0].text = "[S] Interested in learning Python."
        self.prepare()
        self.assertFalse(self.matches("Python required")[0]["evidence"])
        self.profile.matching.development["learning"].positive.append("build prototypes")
        compared = self.assess("Tasks: Build prototypes.")["comparison"]
        self.assertTrue(compared["activity_fit"]["signals"])
        self.assertFalse(compared["development_fit"]["signals"])
