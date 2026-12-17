import unittest
from unittest.mock import patch

import httpx

from myapply.discovery.boards import BOARDS
from myapply.discovery.providers import Limits, retrieve


def run(name, replies, queries=None, **options):
    calls = []

    def respond(request):
        calls.append(request)
        value = replies.pop(0)
        if isinstance(value, Exception):
            raise value
        if isinstance(value, int):
            return httpx.Response(value)
        if isinstance(value, str):
            return httpx.Response(200, text=value)
        return httpx.Response(200, json=value)

    return retrieve(BOARDS[name], queries or [{}], Limits(**options), transport=httpx.MockTransport(respond),
                    sleep=lambda t: None), calls


class ProviderTests(unittest.TestCase):
    def test_partial_and_rate_limit(self):
        page = {"data": [{"slug": "one", "title": "Engineer", "company_name": "A",
                          "url": "https://example.org/a", "description": "<p>Use SQL</p>"}],
                "links": {"next": "https://untrusted.example/"}}
        result, calls = run("arbeitnow", [page, 429])
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.jobs[0].description, "Use SQL")
        self.assertEqual(result.errors, ["http_429"])
        self.assertEqual(calls[-1].url.host, "www.arbeitnow.com")
        self.assertEqual(calls[-1].url.params["page"], "2")

    def test_failures_are_distinct_from_empty(self):
        for bad in [{}, "<html>", {"jobs": {}}, {"jobs": [], "success": False}, 403]:
            self.assertEqual(run("jobicy", [bad])[0].status, "failed")
        self.assertEqual(run("jobicy", [{"jobs": []}])[0].status, "success")
        self.assertEqual(run("jobicy", [{"jobs": [{}]}])[0].status, "failed")

    def test_retries_charge_budget(self):
        result, _ = run("arbeitnow", [httpx.ReadTimeout("private"), {"data": [], "links": {"next": None}}])
        self.assertEqual((result.status, result.requests), ("success", 2))
        self.assertEqual(run("arbeitnow", [503], requests=1)[0].status, "failed")

    @patch.dict("os.environ", {}, clear=True)
    def test_missing_credentials(self):
        for provider in ("adzuna", "theirstack", "arbeitsagentur"):
            result, calls = run(provider, [])
            self.assertEqual((result.errors, calls), (["missing_credentials"], []))

    @patch.dict("os.environ", {"THEIRSTACK_API_KEY": "sensitive"})
    def test_credits(self):
        result, calls = run("theirstack", [{"data": []}, 500], [{}, {}, {}], credits=4)
        self.assertLessEqual(result.credits_reserved, 4)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("sensitive", str(result.report()))

    def test_cursor_breadth_first(self):
        result, calls = run("jobicy", [{"jobs": [], "nextCursor": "abc"}, {"jobs": []}, {"jobs": []}],
                            [{"geo": "germany"}, {"geo": "europe"}])
        self.assertEqual([r.url.params["geo"] for r in calls], ["germany", "europe", "germany"])
        self.assertEqual(calls[2].url.params["cursor"], "abc")
        self.assertEqual(result.queries, 2)
