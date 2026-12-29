"""Adapted Stellenpilot tests/test_watchlist.py fixtures and URL cases."""

import unittest

import httpx

from myapply.discovery.employers import FEEDS, entry, recognize, starter
from myapply.discovery.providers import Limits, retrieve

GH = {
    "jobs": [
        {
            "id": 1,
            "title": "Working Student - Data & Insights",
            "company_name": "trivago",
            "location": {"name": "Düsseldorf"},
            "absolute_url": "https://x/1",
            "first_published": "2026-10-01T10:00:00+02:00",
            "content": "&lt;p&gt;You will use SQL&lt;/p&gt;",
        }
    ]
}
LEVER = [
    {
        "id": "a1",
        "text": "Data Engineer",
        "categories": {"location": "Berlin"},
        "workplaceType": "hybrid",
        "hostedUrl": "https://jobs.lever.co/x/a1",
        "descriptionPlain": "Python",
        "lists": [{"text": "You have", "content": "<li>SQL</li>"}],
        "createdAt": 1791000000000,
    }
]
ASHBY = {
    "jobs": [
        {
            "id": "z",
            "title": "Data Analyst",
            "location": "Remote",
            "isRemote": True,
            "isListed": True,
            "jobUrl": "https://jobs.ashbyhq.com/x/z",
            "descriptionPlain": "dbt",
            "publishedAt": "2026-10-02T00:00:00Z",
        }
    ]
}
PERSONIO = """<?xml version="1.0" encoding="UTF-8"?><workzag-jobs><position><id>42</id><subcompany>Acme GmbH</subcompany>
<office>Essen</office><name>Werkstudent Data</name><createdAt>2026-10-03T08:00:00+00:00</createdAt>
<jobDescriptions><jobDescription><name>Tasks</name><value><![CDATA[<p>SQL reports</p>]]></value></jobDescription></jobDescriptions>
</position></workzag-jobs>"""


class WatchlistTests(unittest.TestCase):
    def test_parse_careers_urls(self):
        cases = {
            "https://job-boards.greenhouse.io/trivago/jobs/8675630002": "greenhouse:trivago",
            "https://boards.greenhouse.io/embed/job_board?for=n26": "greenhouse:n26",
            "https://jobs.lever.co/spotify/abc": "lever:spotify",
            "https://jobs.eu.lever.co/acme": "lever:acme",
            "https://jobs.ashbyhq.com/deepl/123": "ashby:deepl",
            "https://hornetsecurity.jobs.personio.de/job/1": "personio:hornetsecurity",
            "https://jobs.smartrecruiters.com/BoschGroup/7443": "smartrecruiters:BoschGroup",
            "https://apply.workable.com/acme/j/DFE5C996FC/": "workable:acme",
            "https://acme.workable.com/": "workable:acme",
            "https://apply.workable.com/j/DFE5C996FC": None,
            "https://www.linkedin.com/jobs/view/1": None,
        }
        for url, expected in cases.items():
            self.assertEqual(recognize(url), expected, url)

    def test_hosts_and_entries(self):
        for url in ["https://badjobs.lever.co/x", "https://fake.com/?for=company"]:
            self.assertIsNone(recognize(url))
        with self.assertRaises(ValueError):
            entry("personio:x@fake.com")
        self.assertEqual(len([entry(x) for x in starter()]), 207)

    def test_samples(self):
        widget = {"jobs": [{"shortcode": "foo", "title": "Dev", "url": "https://apply.workable.com/j/foo"}]}
        sr = {"content": [{"id": "123", "name": "Dev"}], "totalFound": 1}
        for name, response in zip(FEEDS, [GH, LEVER, ASHBY, PERSONIO, sr, widget]):
            with self.subTest(name=name):

                def respond(request):
                    if name == "personio":
                        return httpx.Response(200, text=response)
                    if name == "lever" and request.url.host == "api.lever.co":
                        return httpx.Response(404)
                    return httpx.Response(200, json=response)

                result = retrieve(
                    FEEDS[name],
                    [{"tenant": "x"}],
                    Limits(),
                    transport=httpx.MockTransport(respond),
                    sleep=lambda t: None,
                )
                self.assertEqual(result.status, "success")
                (job,) = result.jobs
                self.assertEqual(job.url, job.employer_url)
                if name in {"greenhouse", "lever", "personio"}:
                    self.assertIn("SQL", job.description)
                if name == "ashby":
                    self.assertEqual(job.mode, "remote")

    def test_xml_gate(self):
        result = retrieve(
            FEEDS["personio"],
            [{"tenant": "x"}],
            Limits(),
            transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<!DOCTYPE x>")),
        )
        self.assertEqual(result.errors, ["unsafe_xml"])
