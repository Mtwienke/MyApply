"""Provider contract and bounded, credential-safe transport."""

import hashlib
import html
import json
import os
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Annotated, Callable

import httpx
from pydantic import AfterValidator, Field

from .. import access, sources
from ..data import JobIssue, Record, Short
from ..sources import public_http_url
from .stellenpilot.text import strip_html

URL = Annotated[str, AfterValidator(public_http_url)]


class Vacancy(Record):
    external_id: Short
    title: Short
    company: str = ""
    url: URL
    employer_url: URL | None = None
    apply_url: URL | None = None
    corporate_url: URL | None = None
    reference: str = ""
    department: str = ""
    original: str = ""
    description: str = ""
    location: str = ""
    mode: str = ""
    country_code: str = ""
    countries: list[str] = []
    employment: str = ""
    hours: str = ""
    start: str = ""
    study_fields: list[str] = []
    study_fields_or_comparable: bool | None = None
    study_levels: list[str] = []
    enrolment: str = ""
    min_semester: int | None = None
    remote_days_max: int | None = None
    benefits: list[str] = []
    seniority: str = ""
    experience: str = ""
    published: str = ""
    first_seen_at: str = ""
    deadline: str = ""
    latitude: float | None = Field(None, ge=-90, le=90)
    longitude: float | None = Field(None, ge=-180, le=180)

    @property
    def digest(self):
        return hashlib.sha256(self.description.encode()).hexdigest()


class Limits(Record):
    enabled: bool = True
    requests: int = Field(3, ge=1, le=100)
    pages: int = Field(2, ge=1, le=20)
    credits: int = Field(5, ge=1, le=100)
    daily_requests: int | None = Field(None, ge=1)
    monthly_credits: int | None = Field(None, ge=1)
    interval_minutes: int = Field(1440, ge=1)
    retries: int = Field(1, ge=0, le=3)


@dataclass(frozen=True)
class Provider:
    fetch: Callable
    parameters: str
    geography: str
    pagination: str
    employment: str = "all, local assessment"
    credentials: tuple[str, ...] = ()
    quota: str = "unspecified, respect 429"
    delay: float = 1.1
    minimum_minutes: int = 0
    employer: bool = False
    credit_based: bool = False
    retry_transient: bool = True
    expand: Callable | None = None

    def capabilities(self):
        return {
            **{k: v for k, v in vars(self).items() if k not in {"fetch", "expand"}},
            "verification": "published feed" if self.employer else "employer evidence required",
        }


@dataclass
class Batch:
    jobs: list[Vacancy] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    requests: int = 0
    queries: int = 0
    credits_reserved: int = 0
    pages: int = 0
    pending: int = 0
    retry_at: float = 0
    seconds: float = 0

    @property
    def status(self):
        if self.errors:
            return "partial" if self.jobs else "failed"
        return "limited" if self.pending else "success"

    def report(self):
        return {
            **{k: v for k, v in vars(self).items() if k != "jobs"},
            "status": self.status,
            "retrieved": len(self.jobs),
        }

    def parse(self, rows, convert):
        if not isinstance(rows, list):
            raise ValueError
        for row in rows:
            try:
                job = convert(row)
                if job is not None:
                    self.jobs.append(job)
            except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError, OSError):
                self.errors.append("invalid_record")


class Failure(Exception):
    """Only raise with fixed codes. Never report request URLs, headers or response bodies."""


def retrieve(provider, queries, limits, *, transport=None, sleep=time.sleep):
    start = time.monotonic()
    batch = Batch()
    secrets = {k: os.environ.get(k, "") for k in provider.credentials}
    if not all(secrets.values()):
        batch.errors.append("missing_credentials")
        return batch
    # Depth zero is a planned scope. Optional directory lookups use the same
    # request budget; each concrete query then has its own page limit.
    todo = deque((q, None, 0) for q in queries)
    if not todo:
        batch.errors.append("no_queries")
        return batch
    remaining = limits.credits
    with httpx.Client(
        timeout=18,
        trust_env=False,
        transport=transport,
        limits=httpx.Limits(max_keepalive_connections=0),
        headers={"User-Agent": "MyApply/0.1 (personal job search)"},
    ) as client:

        def request(url, *, params=None, body=None, headers=None, xml=False):
            try:
                from .boards import workingstudentjobs

                access.check(url, board_api=provider.fetch is workingstudentjobs and body is None)
            except JobIssue as exc:
                raise Failure(exc.code) from None
            # URLs are built by adapters on fixed hosts. No redirects or provider-supplied URLs.
            retries = limits.retries if provider.retry_transient and not provider.credit_based else 0
            for attempt in range(retries + 1):
                if batch.requests >= limits.requests:
                    raise Failure("request_limit")
                if batch.requests:
                    sleep(max(provider.delay, 2**attempt if attempt else 0))
                batch.requests += 1
                try:
                    endpoint, request_headers, extensions = url, dict(headers or {}), {}
                    if transport is None:
                        target, ips = sources._public_destination(
                            url, doh=os.getenv("MYAPPLY_DNS") == "cloudflare"
                        )
                        endpoint = target.copy_with(host=str(ips[0]))
                        request_headers["Host"] = target.netloc.decode("ascii")
                        extensions["sni_hostname"] = target.raw_host.decode("ascii")
                    with client.stream(
                        "GET" if body is None else "POST",
                        endpoint,
                        params=params,
                        json=body,
                        headers=request_headers,
                        extensions=extensions,
                    ) as response:
                        code = response.status_code
                        if code == 429 or code >= 500 and "Retry-After" in response.headers:
                            wait = response.headers.get("Retry-After", "")
                            try:
                                batch.retry_at = (
                                    time.time() + int(wait)
                                    if wait.isdecimal()
                                    else parsedate_to_datetime(wait).timestamp()
                                )
                            except (TypeError, ValueError, OverflowError):
                                batch.retry_at = time.time() + 3600
                        if code != 200:
                            if code >= 500 and attempt < retries and not batch.retry_at:
                                continue
                            raise Failure(f"http_{code}")
                        buf = bytearray()
                        for chunk in response.iter_bytes(65536):
                            buf.extend(chunk)
                            if len(buf) > 16_000_000:
                                raise Failure("response_too_large")
                        if xml:
                            return buf.decode("utf-8-sig")
                        data = json.loads(buf)
                        if isinstance(data, dict) and (data.get("error") or data.get("success") is False):
                            raise Failure("provider_error")
                        return data
                except httpx.HTTPError:
                    if attempt == retries:
                        raise Failure("network") from None
                except JobIssue as exc:
                    raise Failure(exc.code) from None

        while todo and batch.requests < limits.requests:
            if provider.credit_based and remaining <= 0:
                break
            query, cursor, depth = todo.popleft()
            try:
                if depth == 0:
                    batch.queries += 1
                    if provider.expand:
                        concrete = provider.expand(request, query)
                        todo.extendleft((q, None, 1) for q in reversed(concrete))
                        continue
                    depth = 1
                q = dict(query)
                if provider.credit_based:
                    reserve = max(1, remaining // min(len(todo) + 1, limits.requests - batch.requests))
                    q["limit"] = reserve
                    batch.credits_reserved += reserve
                    remaining -= reserve
                more = provider.fetch(request, batch, q, cursor, secrets)
                batch.pages += 1
                if more is not None:
                    if depth < limits.pages:
                        todo.append((query, more, depth + 1))
                    else:
                        batch.pending += 1
            except Failure as exc:
                batch.errors.append(str(exc))
                if str(exc) != "http_400":
                    break
            except (
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                IndexError,
                RecursionError,
                OverflowError,
            ):
                batch.errors.append("malformed_response")
                break
    batch.pending += len(todo)
    batch.seconds = round(time.monotonic() - start, 3)
    return batch


def posting(identifier, title, company, url, description="", published="", **fields):
    if not identifier or not isinstance(identifier, (int, str)):
        raise ValueError
    if isinstance(published, (int, float)):
        published = datetime.fromtimestamp(published, timezone.utc).isoformat()
    raw = description or ""
    return Vacancy(
        external_id=str(identifier),
        title=html.unescape(title),
        company=company or "",
        url=url,
        original=raw,
        description=strip_html(raw),
        published=published or "",
        **fields,
    )
