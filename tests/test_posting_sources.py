import ipaddress
import socket
import unittest
from unittest.mock import patch

import httpx

from myapply.data import JobIssue
from myapply.sources import _download, extract_posting


def addresses(*ips):
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443)) for ip in ips]


class PostingSourcesTest(unittest.TestCase):
    def test_prefers_structured_posting_and_includes_visible_application_instructions(self):
        body = """<html>
          <script type="application/ld+json">
          {"@graph": [{"@type": ["Thing", "https://schema.org/JobPosting"],
            "title": "Werkstudent Prozessautomatisierung", "validThrough": "2099-12-31",
            "hiringOrganization": {"@type": "Organization", "name": "Fiktivdaten GmbH"},
            "description": "<p>Automatisieren Sie standardisierte Prüfungen für CSV-Dateien.</p>",
            "qualifications": "Laufendes Informatikstudium und Erfahrung mit Python.",
            "responsibilities": "Erstellen und dokumentieren Sie Prüfungen für Berichte."}]}
          </script>
          <nav>Unrelated navigation</nav>
          <main><h1>Werkstudent Prozessautomatisierung</h1><p>Bitte Unterlagen auf Deutsch.</p>
            <a href="/job/123/apply">Jetzt bewerben</a></main>
          </html>"""
        initial = "https://example.com/redirect"
        resolved = "https://careers.example.com/123"
        with patch("myapply.sources._download", return_value=(resolved, body, "text/html")):
            posting = extract_posting(initial)
        self.assertEqual(posting.original_url, initial)
        self.assertEqual(posting.page.url, resolved)
        self.assertEqual(posting.page.method, "json-ld")
        self.assertEqual(posting.page.company, "Fiktivdaten GmbH")
        self.assertIsNotNone(posting.retrieved_at.tzinfo)
        for value in ("CSV-Dateien", "qualifications:", "responsibilities:", "Unterlagen auf Deutsch"):
            self.assertIn(value, posting.page.text)
        self.assertIn(
            "Bewerbungslink (Jetzt bewerben): https://careers.example.com/job/123/apply", posting.page.text
        )
        self.assertNotIn("Unrelated navigation", posting.page.text)

    def test_html_fallback_and_missing_description(self):
        url = "https://example.com/job"
        text = "<main><h1>Rollenbeschreibung</h1><p>" + "Konkrete Beschreibung. " * 8 + "</p></main>"
        with patch("myapply.sources._download", return_value=(url, text, "text/html")):
            self.assertEqual(extract_posting(url).page.method, "html")
        with patch("myapply.sources._download", return_value=(url, "<html></html>", "text/html")):
            with self.assertRaises(JobIssue) as caught:
                extract_posting(url)
        self.assertEqual(caught.exception.code, "description_missing")
        self.assertTrue(caught.exception.needs_input)

    def test_closed_posting_by_structured_date_and_visible_notice(self):
        url = "https://example.com/job"
        structured = (
            '<script type="application/ld+json">{"@type":"JobPosting","description":"Example",'
            '"validThrough":"2000-01-01T18:00:00+01:00"}</script>'
        )
        html = "<main><h1>Diese Stelle ist nicht mehr verfügbar</h1></main>"
        for body in (structured, html):
            with (
                self.subTest(body=body),
                patch("myapply.sources._download", return_value=(url, body, "text/html")),
            ):
                with self.assertRaises(JobIssue) as caught:
                    extract_posting(url)
                self.assertEqual(caught.exception.code, "posting_expired")

    def transport(self, handler):
        client = httpx.Client

        def respond(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            return handler(request)

        return patch(
            "myapply.sources.httpx.Client",
            side_effect=lambda **kwargs: client(**kwargs, transport=httpx.MockTransport(respond)),
        )

    def test_inaccessible_status_uses_guided_fallback(self):
        for status, code in (
            (403, "posting_inaccessible"),
            (404, "posting_not_found"),
            (410, "posting_expired"),
        ):
            with self.subTest(status=status), self.transport(lambda request: httpx.Response(status)):
                with patch("myapply.sources.socket.getaddrinfo", return_value=addresses("8.8.8.8")):
                    with self.assertRaises(JobIssue) as caught:
                        extract_posting("https://example.com/jobs")
                self.assertEqual(caught.exception.code, code)
                self.assertTrue(caught.exception.needs_input)
                self.assertFalse(caught.exception.retryable)
        url = "https://example.com/verify"
        challenge = "<title>Just a moment...</title><p>Please enable JavaScript.</p>"
        with patch("myapply.sources._download", return_value=(url, challenge, "text/html")):
            with self.assertRaises(JobIssue) as caught:
                extract_posting(url)
        self.assertEqual(caught.exception.code, "posting_inaccessible")

    def test_manual_text_never_connects(self):
        url = "https://example.com/expired"
        with patch("myapply.sources._download") as download:
            posting = extract_posting(url, offer_text="  Text supplied by the user.  ")
            download.assert_not_called()
        self.assertEqual(posting.page.text, "Text supplied by the user.")
        self.assertEqual(posting.page.method, "manual")

    def test_dns_pinning_and_redirect_revalidation(self):
        connections = []

        def redirect(request):
            connections.append(
                (request.url.host, request.headers["Host"], request.extensions["sni_hostname"])
            )
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/metadata"})

        with (
            self.transport(redirect),
            patch(
                "myapply.sources.socket.getaddrinfo",
                side_effect=[addresses("1.1.1.1"), addresses("169.254.169.254")],
            ),
        ):
            with self.assertRaises(JobIssue) as caught:
                _download("https://careers.example.com/jobs")
        self.assertEqual(caught.exception.code, "invalid_destination")
        self.assertEqual(connections, [("1.1.1.1", "careers.example.com", "careers.example.com")])

    def test_mixed_dns_answers_and_private_urls_are_rejected(self):
        with (
            patch("myapply.sources.socket.getaddrinfo", return_value=addresses("8.8.8.8", "127.0.0.1")),
            patch("myapply.sources.httpx.Client") as transport,
        ):
            for url in (
                "https://example.com/job",
                "http://localhost",
                "https://example.com:8443",
                "file:///etc/hosts",
            ):
                with self.subTest(url=url), self.assertRaises(JobIssue):
                    _download(url)
            transport.assert_not_called()

    def test_opt_in_proxy_dns_fallback_still_rejects_nonpublic_addresses(self):
        with (
            patch("myapply.sources.socket.getaddrinfo", return_value=addresses("198.18.3.8")),
            patch("myapply.sources._doh_addresses", return_value=[ipaddress.ip_address("224.0.0.1")]),
            patch("myapply.sources._download_ip") as get,
        ):
            with self.assertRaises(JobIssue):
                _download("https://example.com/job", doh=True)
            get.assert_not_called()
