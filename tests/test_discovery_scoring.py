import unittest

from myapply.discovery.matching import assess, priority
from myapply.discovery.profile import Search
from myapply.discovery.providers import Vacancy
from myapply.discovery.scoring import recommendation


class SignedScoring(unittest.TestCase):
    def setUp(self):
        self.search = Search(
            name="student",
            mandatory={
                "employment": ["student", "part_time"],
                "countries": ["DE"],
                "local_or_remote": True,
                "max_hours": 20,
                "earliest_start": "2027-02-01",
            },
            preferences={
                "hours": 15,
                "start": "2027-02-01",
                "interests": ["Optimization", "Simulation"],
                "locations": [
                    {
                        "city": "Hamburg",
                        "latitude": 53.55,
                        "longitude": 10.00,
                        "radius_km": 30,
                        "nearby_cities": ["Norderstedt"],
                    }
                ],
                "seniority": ["Junior"],
                "development": ["Mentoring", "Übernahme"],
            },
            exploratory=["Software Development"],
            interest_points={"Simulation": 20, "IT Consulting": 5, "Administration": -10, "Sales": -25},
            skill_terms=["ISTQB"],
            qualifications={"academic": ["Python", "SQL", "Gurobi", "Optimization"]},
        )

    def match(self, title="Position", description="", **data):
        job = Vacancy(
            external_id="1", url="https://example.org/job", title=title, description=description, **data
        )
        return assess(job, self.search)

    def test_exact_employment_scale_and_title_precedence(self):
        for title, metadata, expected in (
            ("Werkstudentin", "", 40),
            ("Werkstudierende", "part_time", 40),
            ("Working Student", "", 40),
            ("Developer", "working_student", 40),
            ("Studentische Hilfskraft", "working_student", 20),
            ("HiWi", "", 20),
            ("Student Assistant", "", 20),
            ("Teilzeit", "", 0),
            ("Part-time", "", 0),
            ("Teilzeit möglich", "", -10),
            ("Voll- oder Teilzeit", "", -10),
            ("Full-time", "part_time", -10),
            ("Internship", "", -20),
            ("Praktikum", "working_student", -20),
            ("Masterarbeit", "working_student", -20),
            ("Thesis", "", -20),
            ("Full time", "", -40),
            ("Vollzeit", "", -40),
        ):
            with self.subTest(title=title, metadata=metadata):
                result = self.match(title, employment=metadata)
                self.assertEqual(result["dimensions"]["employment"], expected)
                self.assertEqual(result["score"], expected)
                self.assertEqual(result["coverage"], 40)
        self.assertEqual(self.match(description="Wir suchen einen Werkstudenten in Teilzeit.")["score"], 40)
        self.assertEqual(self.match(description="No working student. Full time only.")["score"], -40)
        self.assertEqual(
            self.match(description="Mentor working students.", employment="Full time")["score"], -40
        )

    def test_neutral_unknowns_partial_coverage_and_custom_budget(self):
        empty = self.match()
        self.assertEqual((empty["score"], empty["coverage"], empty["shortlist"]), (0, 0, False))
        observed = self.match("Part time")
        self.assertEqual(observed["score"], 0)
        self.assertGreater(observed["coverage"], empty["coverage"])
        self.assertEqual(self.match("Working Student", "16 h/week.")["coverage"], 43)
        self.search.employment_points["student_assistant"] = 30
        self.assertEqual(self.match("HiWi")["score"], 30)
        self.search.weights.employment = 60
        self.assertEqual(self.match("Working Student")["score"], 50)
        self.assertEqual(self.match("Working Student", "Optimization.")["score"], 75)
        self.assertLess(
            priority(self.match("Working Student")), priority(self.match("Part time", "Optimization."))
        )

    def test_all_dimensions_and_thresholds(self):
        result = self.match(
            "Working Student",
            "Optimization. Python SQL Gurobi. Übernahme möglich.\n"
            "Ab 1. Februar 2027 mit [15–20] Stunden pro Woche.",
            location="Hamburg",
        )
        self.assertEqual(
            result["dimensions"],
            {
                "employment": 40,
                "interests": 25,
                "qualification": 15,
                "location": 10,
                "conditions": 5,
                "development": 5,
            },
        )
        self.assertEqual(
            (result["score"], result["coverage"], result["eligibility"]), (100, 100, "eligible")
        )
        for score, band in (
            (80, "excellent"),
            (60, "strong"),
            (40, "worth_reviewing"),
            (20, "exploratory"),
            (19, "low"),
            (-100, "low"),
        ):
            self.assertEqual(recommendation(score, "uncertain"), band)
        self.assertTrue(self.match("HiWi")["shortlist"])
        self.assertFalse(self.match("HiWi Administration")["shortlist"])
        self.search.include_uncertain = False
        self.assertFalse(self.match("Working Student")["shortlist"])

    def test_work_and_skills_use_role_evidence(self):
        result = self.match(
            "Werkstudent Administration",
            "We specialize in Optimization.\n"
            "Your responsibilities\nMaintain reports.\nQualifications\nPython.\n"
            "About us\nOur Simulation team uses SQL and Gurobi.",
        )
        self.assertEqual(result["dimensions"]["interests"], -10)
        self.assertEqual(result["dimensions"]["qualification"], 5)
        self.assertEqual(list(result["qualification"]), ["Python"])
        self.assertEqual(self.match("Working Student Sales", "Python SQL.")["score"], 25)
        self.assertEqual(self.match("IT Consulting")["dimensions"]["interests"], 5)
        self.assertEqual(self.match("Software Development")["dimensions"]["interests"], 10)
        self.assertEqual(self.match("Simulation Analyst")["dimensions"]["interests"], 20)
        required = self.match("Tester", "Python. ISTQB certification required.")
        self.assertEqual(required["support"]["missing_required"], ["ISTQB"])
        self.assertEqual(required["dimensions"]["qualification"], -10)
        self.assertEqual(self.match("Tester", "Python. ISTQB preferred.")["dimensions"]["qualification"], 5)
        self.assertEqual(
            self.match("Tester", "ISTQB and AWS required.")["dimensions"]["qualification"], -15
        )
        self.assertEqual(self.match("Senior Engineer", "Work with junior team members.")["score"], -10)

    def test_conditions_and_growth_each_contribute_once(self):
        self.assertEqual(self.match(description="10 Stunden pro Woche. Beginn 01.03.2027.")["score"], -5)
        self.assertEqual(self.match(description="Start 2027-02-01.")["score"], 2)
        self.assertEqual(self.match(hours="20")["score"], 3)
        self.assertEqual(self.match(description="Mentoring. Mentoring!")["score"], 2)
        self.assertEqual(self.match(description="Keine Übernahme möglich.")["score"], -5)
        self.assertEqual(self.match(description="Festanstellung. Flexible Arbeitszeiten.")["score"], 0)
        for desc in (
            "35 hours per week.",
            "Full time or part time. Minimum 35 hours/week.",
            "Must start 2027-01-01.",
        ):
            result = self.match("Working Student Optimization", desc, location="Hamburg")
            self.assertFalse(result["shortlist"])
            self.assertEqual(result["recommendation"], "excluded")

    def test_partial_hours_dates_and_benefits(self):
        fixed = self.match("Werkstudent", hours="12-20", start="2027-02", benefits=["mentor"])
        self.assertEqual(fixed["support"]["hours"], [[12, 20]])
        self.assertEqual(fixed["support"]["start"], "2027-02")
        self.assertEqual(fixed["dimensions"]["conditions"], 5)
        self.assertEqual(fixed["dimensions"]["development"], 2)
        for value, expected, points in [
            ("<=20", [None, 20], 3),
            ("<=12", [None, 12], -3),
            ("10+", [10, None], 3),
            ("12.5-16", [12.5, 16], 3),
        ]:
            row = self.match("Werkstudent", hours=value)
            self.assertEqual(row["support"]["hours"], [expected])
            self.assertEqual(row["dimensions"]["conditions"], points)
        self.assertIn("hours_above_maximum", self.match(hours="22+")["reasons"])
        self.assertIn("conflicting_hours", self.match(hours="24-15")["review"])
        self.assertIn("early_start", self.match(start="2027-01-19")["review"])
        self.assertIn("start_asap", self.match(start="asap")["review"])
        self.assertIsNone(self.match(start="asap")["dimensions"]["conditions"])

    def test_alternative_degrees_are_not_responsibilities_or_multiple_skills(self):
        self.search.synonyms["Wirtschaftsinformatik"] = ["Business Informatics"]
        self.search.qualifications["academic"] = ["Wirtschaftsinformatik", "Optimization"]
        fields = ["business_informatics", "optimization", "data_science"]
        row = self.match("Working Student", study_fields=fields, benefits=["Simulation"])
        self.assertEqual(row["dimensions"]["qualification"], 5)
        self.assertEqual(row["support"]["study_field"], "Wirtschaftsinformatik")
        self.assertIsNone(row["dimensions"]["interests"])
        self.assertEqual(row["support"]["unconfirmed_skills"], [])
        self.search.qualifications = {"transferable": ["Wirtschaftsinformatik"]}
        self.search.skill_terms.append("Wirtschaftsinformatik")
        self.assertIsNone(self.match(study_fields=fields)["dimensions"]["qualification"])

    def test_transferable_background_cannot_satisfy_regulatory_requirements(self):
        profile = Search(
            name="test",
            skill_terms=["GDPR"],
            synonyms={"GDPR": ["DSGVO"]},
            interest_points={"Data Privacy": 10},
            transferable={"Committee work": {"roles": ["Data Privacy"], "evidence": ["Committee"]}},
        )
        job = Vacancy(
            external_id="1", title="Data Privacy", url="https://example.org", description="DSGVO required."
        )
        evidence = {"example": ("transferable", "Elected to the committee")}
        match = assess(job, profile, evidence)
        self.assertIn("Committee work", match["support"]["transferable"])
        self.assertEqual(match["support"]["missing_required"], ["GDPR"])
        self.assertEqual(match["dimensions"]["qualification"], -10)
        self.assertEqual(match["qualification"]["GDPR"], [])
        self.assertFalse(assess(job, profile, {})["support"]["transferable"])
        job.title, job.description = "Corporate Law", "Review contracts.\nPrivacy policy\nData Privacy"
        unrelated = assess(job, profile, evidence)
        self.assertFalse(unrelated["support"]["transferable"])
        self.assertIsNone(unrelated["dimensions"]["interests"])

    def test_no_relocation_even_at_high_score(self):
        for case in (
            {"location": "Berlin", "mode": "onsite"},
            {"location": "Berlin", "mode": "hybrid", "description": "Remote in Germany available."},
            {"location": "Berlin", "description": "Homeoffice möglich."},
            {"location": "Munich", "mode": "remote", "description": "2 days a week in the office."},
            {"description": "Hybrid setup with regular attendance at our Berlin office."},
            {"description": "Regelmäßige Präsenz in München. Homeoffice möglich."},
            {"latitude": 51.5, "longitude": 7.0},
        ):
            with self.subTest(case=case):
                result = self.match("Working Student Optimization", **case)
                self.assertGreater(result["score"], self.search.min_score)
                self.assertIn("outside_commute", result["reasons"])
                self.assertEqual(result["eligibility"], "ineligible")
                self.assertFalse(result["shortlist"])
        self.assertEqual(self.match(location="Hamburg", mode="hybrid")["score"], 10)
        self.assertEqual(self.match(location="Norderstedt")["score"], 5)
        self.assertEqual(self.match(latitude=53.6, longitude=10.1)["score"], 5)
        self.assertIn("location_unknown", self.match()["review"])

    def test_conflicting_town_and_coordinates_need_review(self):
        for town in ("Hamburg", "Norderstedt"):
            result = self.match("Werkstudent", location=town, latitude=51.5, longitude=7.0)
            self.assertIn("city_coordinates_conflict", result["review"])
            self.assertIsNone(result["dimensions"]["location"])
            self.assertTrue(result["shortlist"])
        unrelated = self.match("Werkstudent", location="Berlin", latitude=51.5, longitude=7.0)
        self.assertIn("outside_commute", unrelated["reasons"])
        self.search.include_uncertain = False
        self.assertFalse(
            self.match("Werkstudent", location="Norderstedt", latitude=51.5, longitude=7.0)["shortlist"]
        )

    def test_remote_requires_country_evidence_and_respects_travel(self):
        for case in (
            {"location": "Germany (Remote)"},
            {"location": "Berlin", "countries": ["DE"], "mode": "remote"},
            {"location": "Berlin", "description": "Vollständig remote innerhalb Deutschlands."},
        ):
            result = self.match("Working Student", **case)
            self.assertEqual(result["dimensions"]["location"], 10)
            self.assertTrue(result["shortlist"])
        uncertain = self.match("Working Student", mode="remote")
        self.assertIn("remote_country_unclear", uncertain["review"])
        self.assertIsNone(uncertain["dimensions"]["location"])
        travel = self.match("Working Student", "Fully remote in Germany. Occasional travel required.")
        self.assertEqual(travel["dimensions"]["location"], -5)
        self.assertIn("travel_required", travel["review"])
        limited = self.match("Working Student", mode="remote", countries=["DE"], remote_days_max=2)
        self.assertIn("remote_days_limited", limited["review"])
        self.assertIsNone(limited["dimensions"]["location"])
        office = self.match(
            "Working Student", location="Berlin", mode="remote", countries=["DE"], remote_days_max=0
        )
        self.assertIn("outside_commute", office["reasons"])
        for case in (
            {"countries": ["US"]},
            {"location": "UK (Remote)"},
            {"description": "Location: UK Remote"},
            {"location": "Germany (Remote)", "description": "Must reside in the UK."},
        ):
            result = self.match("Working Student", **case)
            self.assertIn("remote_country", result["reasons"])
            self.assertFalse(result["shortlist"])

    def test_search_validation(self):
        for invalid in (
            {"mandatory": {"local_or_remote": True}},
            {"employment_points": {"thesis": 41}},
            {"interest_points": {"anything": -30}},
            {"weights": {"location": -1}},
        ):
            with self.assertRaises(ValueError):
                Search(name="bad", **invalid)
