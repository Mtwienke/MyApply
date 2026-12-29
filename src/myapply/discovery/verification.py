"""A listing's status is separate from the candidate's fit."""

import re
from datetime import datetime, timezone

from bs4 import BeautifulSoup

from .. import access, sources
from ..data import JobIssue
from .employers import identity, recognize


def normalized(text):
    return " ".join(re.findall(r"\w+", text.casefold()))


def closed(job):
    return sources._expired(job.deadline, datetime.now(timezone.utc)) or sources.EXPIRED.search(
        job.description
    )


def employer_page(job):
    return job.employer_url or (job.url if recognize(job.url) else None)


def verify(job, *, doh=False):
    """Require a specific matching job and actionable evidence on an employer page."""
    url = employer_page(job)
    if not url:
        return "unverified", "no_employer_url"
    try:
        with access.human_only([job.apply_url]):
            access.check(url)
            final, content, mime = sources._download(url, doh=doh)
        page = sources._extract(final, content, mime, posting=True)
        soup = BeautifulSoup(content, "html.parser")
    except JobIssue as exc:
        if exc.code in {"posting_expired", "posting_not_found"}:
            return "possibly_closed", exc.code
        return "verification_failed", exc.code
    except (ValueError, RecursionError, UnicodeError):
        return "verification_failed", "malformed_page"
    if sources.ACCESS_GATE.match(page.title_heading or page.text):
        return "verification_failed", "access_gate"
    if sources.EXPIRED.search(page.text) or sources._expired(
        page.valid_through, datetime.now(timezone.utc)
    ):
        return "closed", "employer_expiry"
    if identity(url) and identity(url) != identity(final):
        return "possibly_closed", "redirected_vacancy"
    title = normalized(job.title)
    if not title or title not in {normalized(page.title), normalized(page.title_heading)}:
        return "possibly_closed", "posting_identity_mismatch"
    active = disabled = False
    for element in soup.select("button, a, input[type=submit]"):
        label = element.get_text(" ", strip=True) or element.get("value", "")
        if sources.APPLY_LINK.search(label):
            if (
                element.has_attr("disabled")
                or element.get("aria-disabled") == "true"
                or "disabled" in element.get("class", [])
            ):
                disabled = True
            elif element.name != "a" or element.get("href", "") not in {"", "#"}:
                active = True
    if disabled:
        return "possibly_closed", "disabled_application"
    if closed(job):
        return "possibly_closed", "recorded_expiry"
    if len(page.text) >= 140 and active:
        return "verified_open", "matching_posting_with_application"
    return "unverified", "no_active_application_control"
