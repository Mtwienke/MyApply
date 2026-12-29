import unittest

from benchmark_matching import SEARCH, benchmark

from myapply.discovery.matching import assess
from myapply.discovery.providers import Vacancy


def match(desc, title="Junior Optimization", **kw):
    return assess(
        Vacancy(title=title, description=desc, external_id="1", url="https://example.org", **kw), SEARCH
    )


class Matching(unittest.TestCase):
    def test_conflicts_and_missing(self):
        for text in ["Vollzeit, Teilzeit möglich.", "Teilzeit. 15 h/week or 35 h/week.", "Part time."]:
            self.assertEqual(match(text)["eligibility"], "uncertain")
        self.assertEqual(match("Part-time. 15 h/week.", title="Developer")["eligibility"], "uncertain")

    def test_structured_hours_country_and_radius(self):
        self.assertEqual(match("Part-time", hours="24")["eligibility"], "ineligible")
        self.assertEqual(match("Part-time", countries=["US"])["eligibility"], "ineligible")
        self.assertEqual(match("Vollzeit. Teilzeit ist nicht möglich.")["eligibility"], "ineligible")
        self.assertIn("commute_unconfirmed", match("Part-time. 16 h/week.", location="Munich")["review"])
        self.assertEqual(match("Part-time. 16 h/week.", location="Essen")["eligibility"], "eligible")

    def test_experience(self):
        base = "Teilzeit 15 Stunden pro Woche. "
        for suffix in [
            "3 Jahre Berufserfahrung wünschenswert",
            "3 years of professional experience preferred",
        ]:
            self.assertEqual(match(base + suffix)["eligibility"], "eligible")
        self.assertEqual(match(base + "3 Jahre Berufserfahrung erforderlich")["eligibility"], "ineligible")
        self.assertEqual(match(base + "3 years of experience required")["eligibility"], "uncertain")

    def test_negative_constraints(self):
        for desc in ["Full-time only.", "Part time. 25 hours per week.", "Remote US only. Part time."]:
            self.assertFalse(match(desc)["shortlist"])
        self.assertEqual(match("Teilzeit 16 Wochenstunden. Remote Deutschland.")["eligibility"], "eligible")

    def test_evidence_and_uncertainty(self):
        result = match("Python, AWS. Part time. 15-20 hours/week.")
        self.assertEqual(result["qualification"]["Python"][0]["kind"], "academic")
        self.assertEqual(result["qualification"]["AWS"], [])
        self.assertIsNone(result["dimensions"]["development"])
        self.assertTrue(all(r["quote"] and r["source"] for r in result["requirements"]))

    def test_regression(self):
        report = benchmark()
        self.assertGreaterEqual(report["myapply"]["recall"], 0.8)
        self.assertGreaterEqual(report["myapply"]["accuracy"], 0.9)

    def test_caches_include_model_prompt_ad_profile_and_evidence(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock, patch

        from myapply.discovery import matching, semantic
        from myapply.discovery.store import Ledger
        from myapply.models import Routing

        with TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp) / "cache.db")
            models = Mock(routing=Routing(mode="local", ollama_model="one"))
            models.ask.return_value = semantic.Advisory(findings=[])
            job = Vacancy(title="Student", description="Python", external_id="x", url="https://example.org")
            for _ in range(2):
                semantic.review(ledger, job, SEARCH, models)
            models.routing.ollama_model = "two"
            semantic.review(ledger, job, SEARCH, models)
            with patch.object(semantic, "PROMPT", "changed"):
                semantic.review(ledger, job, SEARCH, models)
            self.assertEqual(models.ask.call_count, 3)
            with patch.object(matching, "assess", return_value={}) as mock:
                matching.evaluate(ledger, job, SEARCH, {})
                matching.evaluate(ledger, job, SEARCH, {})
                matching.evaluate(ledger, job, SEARCH.model_copy(update={"min_score": 90}), {})
                matching.evaluate(ledger, job, SEARCH, {"a": "changed"})
                job.description = "SQL"
                matching.evaluate(ledger, job, SEARCH, {})
                self.assertEqual(mock.call_count, 4)
            ledger.db.close()
