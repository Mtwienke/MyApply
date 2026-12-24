# Vacancy enrichment and employer review

Enrichment adds a separately sourced description to a discovery assessment. It does not update a provider's vacancy, confirm that applications are open, or replace a board link in the shortlist. A document needs a confirmed association, better description quality and a current observation before it can affect scoring.

## Defaults and switches

Configure `enrichment:` in a search YAML, or put just its contents in a sibling `NAME.enrichment.yaml`. The sibling takes precedence. The repository default is `mode: off`; the private Paderborn sidecar selects `shadow`, with an empty host list and both network and browser budgets set to zero.

| Mode | Scoring input | Additional acquisition |
|---|---|---|
| `off` | Original | None |
| `local` | Better, confirmed, fresh text from local records/cache | None |
| `shadow` | Original; shows the proposed change separately | Explicit `enrich run` with budget and permitted hosts only |
| `active` | Better, confirmed, fresh text; otherwise original | Same as `shadow` |

`matching.mode` (`legacy`, `shadow`, `enhanced`) is independent. A discovery run and the morning report use local records only for enrichment in every mode. They retain their existing provider searches. `--local-only` also disables the external stage of `enrich run`. Set `mode: off` to disable enrichment immediately; records and manual decisions remain in the ledger.

## Local operations

From `~/Coding/MyApply`, define this shell function once:

```sh
discover() {
  uv run --locked myapply discover --root "$PWD" \
    --search .private/discovery/paderborn.yaml --candidate .private/profile.yaml "$@"
}
discover enrich plan --limit 30
discover enrich run --limit 30 --local-only
discover enrich status
discover employers export .private/discovery/unresolved-employers.json
discover enrich compare --limit 10
```

Planning examines missing information, known incompatibilities, last observation and employer coverage. It considers jobs below the score threshold and outside the previous shortlist. The unresolved export ranks employers by outstanding description gaps and vacancy count. A source-scoped employer ID is a review bucket, not proof that all similar company names describe one legal entity. Suggested sites, including those from other feeds with similar names, are unverified.

Confirm an independently established corporate or careers URL. In the exported JSON, set `verified` to `true` **only** on reviewed rows and fill `corporate` or `careers` with URL lists. Optional `aliases` are search hints; `postings` maps a discovery vacancy ID to a specific, independently verified posting URL. Save the edited file privately. Rows left unverified are ignored. Alternatively use the individual commands:

```sh
discover employers import .private/discovery/reviewed-employers.json
discover employers confirm "$EMPLOYER_ID" --careers "$VERIFIED_CAREERS_URL"
discover employers reject "$EMPLOYER_ID"
discover enrich show "$JOB_ID"
discover enrich run --id "$JOB_ID" --local-only
discover enrich confirm "$JOB_ID" "$DOCUMENT_ID"
discover enrich reject "$JOB_ID" "$DOCUMENT_ID"
```

Employer rejection survives refresh and import. A vacancy decision applies to a versioned document; changed text requires fresh association. `enrich show` includes quality reasons, source text and fields, method, association evidence, content hash, retrieval/expiry times and last acquisition attempt. `enrich compare` shows original/enriched × legacy/enhanced using local data, independent of the selected ranking mode.

## Enabling limited external reads

Only allow an exact hostname after reviewing its conditions for the intended use. Verify employer identity independently first. For example, a **private** sidecar for one reviewed employer might contain:

```yaml
mode: shadow
hosts: [careers.example.org]
daily_requests: 5
domain_requests: 5
interval_seconds: 5
depth: 1
response_bytes: 1000000
retries: 1
freshness_days: 7
negative_hours: 24
daily_browser_pages: 0
```

Replace the example host, then run `discover enrich run --limit 5`. For a supported feed the reviewed host list must include its actual API hostname. Disabled or other-profile feed watches are respected. `employers` lists the existing watches; `watch` changes them, including their future ordinary discovery behavior. The enrichment runner reads each eligible tenant once per batch, checks local results again and then considers official posting pages. Feed failures do not mark vacancies closed.

Robots requests, redirects, retries and browser script reads draw from the request budget. The daily limits reset at UTC midnight; the normal CLI and daily service share the workspace lock. The default is one concurrent request, at most five requests per origin per day, seven-day document freshness, and negative caching starting at 24 hours. An exact reviewed hostname, public DNS resolution and pinned TLS connection are required for enrichment. Cross-origin redirects, gates and unsupported response types stop the read. No cookies, candidate data, application interactions or search-engine result pages are needed.

The optional Playwright fallback requires an installed Playwright runtime (with `route_web_socket`) and Chromium, a separately approved `browser_hosts` entry and a positive `daily_browser_pages`. The default timeout is eight seconds. Only an insufficient static result with a recognizable JavaScript shell can reach it. A fresh offline context replays the inspected document and permitted same-host scripts through the same HTTP policy. Remote data calls, forms, frames, downloads and WebSockets are unavailable; some dynamic sites therefore remain unresolved. The browser is not a fallback for an access denial. No search API is configured; `EmployerSearch` is an optional adapter interface, not a built-in external integration.

## Source and matching limits

- WorkingStudentJobs automated acquisition is confined to `GET /api/v1/cities` and `GET /api/v1/jobs` on its documented API. Board detail pages, referrals and recorded application destinations are human-only, including on redirects. Existing `ref=myapply` links remain available in the private report.
- The six feed adapters are Greenhouse, Lever, Ashby, Personio, SmartRecruiters and Workable. A successful feed read does not guarantee a description. Page extraction prefers a specific JSON-LD `JobPosting`, then visible posting text. It keeps original language, structured fields and quoted passages.
- Quality levels are missing, metadata, keyword list, short summary, partial and substantive. Duties, qualifications, distinct clauses, headings, boilerplate and repetition matter. These are deterministic German/English heuristics, not a semantic certification.
- Name similarity proposes candidates. A specific confirmed posting, shared posting identifier, or verified employer feed plus corroborating role evidence can confirm one. Distinct references and competing openings matter. Ambiguity stays out of scoring. Contradictions are reported, and a hard failure from either source remains a hard failure. A richer posting is never proof of current availability.

### Recognized platforms without new feed adapters

| Platform | Reason for recognition only |
|---|---|
| [SAP SuccessFactors](https://api.sap.com/api/RCMJobRequisition/overview) | A recruiting integration is not blanket permission to read employer tenants. No independently authorized public feed was established. |
| [Workday](https://community.workday.com/sites/default/files/file-hosting/productionapi/Recruiting/v44.0/Recruiting.html) | The documented Recruiting service includes tenant business operations such as `Get_Job_Postings`. No private career-site endpoints are inferred. |
| [softgarden](https://dev.softgarden.de/) | The frontend API is presented for customer career sites and apps. No permission to aggregate arbitrary customers is assumed. |
| [Recruitee](https://docs.recruitee.com/reference/offers-1) | Offers documentation exists. Tenant-specific publication settings, permitted use and feed behavior have not been verified here. |
| [Teamtailor](https://docs.teamtailor.com/) | No customer API key or authorized tenant integration was supplied. |

## Reproduce the private historical comparison

```sh
uv run --locked python tests/evaluate_enrichment.py \
  --search .private/discovery/paderborn.yaml \
  --candidate .private/profile.yaml \
  --output .private/discovery/enrichment-evaluation
uv run --locked python -m unittest discover -s tests -q
```

The evaluator opens the production ledger read-only, backs it up into a temporary directory, migrates that copy and performs no network acquisition. `evaluation.json` and `unresolved-employers.json` are private. A/B are original legacy/enhanced; C/D are enriched legacy/enhanced. Reported shortlist counts apply the eligibility, feedback, availability and queue filters to the full historical population; they are not the contents of any single morning report.
