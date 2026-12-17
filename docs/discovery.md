# Job discovery and review

Discovery runs in the existing MyApply CLI. It writes vacancies to `.private/discovery/ledger.sqlite3`. No discovery schedule is installed by default. Searching, reviewing, saving and dismissing never create an application. Only `approve` contacts the local drafting service. There is no application submission.

## First run

Run from the repository root with the usual locked environment. The sample uses a synthetic search. Keep personal search and career data under `.private/`.

```sh
uv sync --locked
mkdir -p .private
cp -n examples/search.yaml .private/search.yaml
uv run --locked myapply discover providers
uv run --locked myapply discover plan
uv run --locked myapply discover run --only arbeitnow
uv run --locked myapply discover shortlist --html
uv run --locked myapply discover shortlist --all --limit 50
```

The HTML file in `output/discovery/` is a daily snapshot with source links, eligibility, review reasons, dimension scores and discovery IDs. Repeating the export replaces that day's file. The default JSON view shows the top 20 recent shortlisted jobs. Add `--run-id ID` to inspect one run or `--all` to include rejections, dismissed jobs, possible closures and handoffs. Use `show ID` to inspect the full posting, evidence, status checks, unresolved questions and underlying score. Search output and saved HTML are private, potentially sensitive and untrusted.

Global options precede the subcommand. Use the same `--search` and optional `--candidate` on run, shortlist, show and approval. The candidate must be verified. Only eligible evidence is indexed locally. No career facts go to search providers. Structured queries may reveal chosen cities, countries and interests. `--root` selects the workspace. Explicit file arguments are relative to the shell directory.

```sh
uv run --locked myapply discover --search .private/search.yaml --candidate .private/profile.yaml run
uv run --locked myapply discover --candidate .private/profile.yaml shortlist
uv run --locked myapply discover --candidate .private/profile.yaml show ID
uv run --locked myapply discover feedback ID save
uv run --locked myapply discover feedback ID dismiss
uv run --locked myapply discover feedback ID reset
uv run --locked myapply discover metrics
uv run --locked myapply discover history
```

`metrics` counts the latest feedback on distinct jobs per contributor. A saved lead is a positive label for evaluation. Dismissal hides it from normal review. Reset clears that decision. No silent weight changes occur. `history` returns the last 20 run reports. `providers` shows credential variable names, supported inputs, quotas, completeness, errors and previous successful timestamps per profile and source.

## Search settings

Use a distinct lowercase `name` for each search. Profiles share canonical job history. Discovery IDs refer to one vacancy across profiles. Search settings, review labels, query rotation and run lists are profile-specific. [The example](../examples/search.yaml) and [validated schema](../src/myapply/discovery/profile.py) list the syntax. Omitted providers are disabled. The following optional fields illustrate the remaining groups.

```yaml
name: example
mandatory:
  employment: [student, part_time]
  max_hours: 20
  professional_years: 1
  countries: [DE]
  languages: [German, English]
  earliest_start: 2027-03-01
  remote_only: false
  exclude: [commission-only]
  required_terms: []
preferences:
  hours: 16
  start: 2027-04-01
  locations: [{city: Hamburg, radius_km: 30, latitude: 53.55, longitude: 10.00}]
  remote: true
  hybrid: true
  interests: [Simulation]
  industries: [Logistics]
  seniority: [Junior]
  characteristics: [flexible]
  development: [Mentoring, Weiterbildung]
exploratory: [Analytics]
keywords: [Student Assistant]
synonyms: {Simulation: [Modellierung]}
qualifications:
  academic: [Python]
  project: [SQL]
  learning: [Docker]
weights: {qualification: 30, interests: 30, location: 20, development: 10, conditions: 10}
include_uncertain: true
min_score: 55
max_age_days: 14
expansion: suggest
employer_limit: 10
priority_employers: [trivago]
review_limit: 0
providers:
  workingstudentjobs: {requests: 4, pages: 2, interval_minutes: 1380}
  arbeitnow: {requests: 2, pages: 2}
  greenhouse: {requests: 1}
  adzuna: {enabled: false, requests: 4, daily_requests: 8}
  theirstack: {enabled: false, requests: 3, credits: 6, monthly_credits: 60}
```

- Employment accepts student, part_time, full_time and internship. Omit unknown experience. Professional years must be supplied explicitly. Preferred experience is distinct from a hard minimum. Required terms missing from an ad cause review. Use exclusions sparingly because they are literal whole phrases anywhere in the posting.
- Qualifications can also use professional, research, theoretical and transferable. They inform scoring only. The drafting workflow continues to require verified profile evidence. Research and learning labels need explicit classification in search YAML when ordinary career sections would misrepresent them.
- Independent queries alternate employment, primary interests, exploration, keywords, industries and seniority before aliases. Country and radius filters apply where supported. Latitude and longitude enable local straight-line distance checks. Missing coordinates outside a named city require review. International remote permission must be supported. The country and language recognizers are limited.
- The score is a weighted mean over dimensions with available evidence. Skill links show evidence IDs and kinds. A mentioned skill with no link is a gap to investigate. Text with no configured interest match gets zero for domain alignment. Hard conflicts always block shortlisting. Compatibility concerns such as remote uncertainty, commute and seniority determine review order before score. Unknown hours and seniority remain visible. Inspect the underlying evidence before acting.
- `review_limit` caps optional model reviews per invocation. Use `shortlist --review --mode local --ollama-model qwen3:8b` for local advisory findings in JSON. Explicit `--mode codex` or `--mode fullcloud --provider openai` or `anthropic` uses existing MyApply routing and sends ad text and domain names. Never enable cloud review for content you cannot share. Exact quotes must occur in the input. Findings cannot change eligibility or trigger actions. Cache keys include input, schema, prompt and model routing. Specify versioned model IDs where possible. Default discovery makes no AI calls.

## Monitoring employers

```sh
uv run --locked myapply discover starter
uv run --locked myapply discover employers
uv run --locked myapply discover watch https://jobs.lever.co/agicap --priority 5 --profile example
uv run --locked myapply discover watch greenhouse:trivago
uv run --locked myapply discover watch https://example.org/careers --scan
uv run --locked myapply discover watch greenhouse:trivago --disable
```

`starter` imports the [207 upstream entries](../src/myapply/discovery/stellenpilot/watchlist_germany.txt) once, preserving existing decisions. Enable the corresponding provider in the search file. Register a specific careers URL or `system:tenant` directly. `--scan` reads one public page via the protected downloader and suggests supported linked feeds without executing scripts. `expansion` supports off, suggest and monitor for recognized ATS URLs in results. Suggestions are inactive until enabled with `watch`. Use priority and profile selection for employer-specific preferences. Older attempts run first, then higher priority. Inclusion provides no evidence of an opening.

## Availability and drafting

Import a private JSON [Vacancy](../src/myapply/discovery/providers.py) with `myapply discover import PATH`. Supply at least `external_id`, `title`, `url`, plus `description` for useful matching. Manual IDs must be unique and stable. Existing `myapply URL --offer-file FILE`, n8n and Sheets intake remain available.

```sh
uv run --locked myapply discover verify ID
uv run --locked myapply discover verify ID --employer-url https://careers.example.org/jobs/123
uv run --locked --env-file .env myapply discover --candidate .private/profile.yaml approve ID
uv run --locked --env-file .env myapply-queue status QUEUE_ID
```

Use a specific employer URL you confirmed if a board exposes only its own link. A matching title and enabled application control on a sufficiently detailed employer page support `verified_open`. Employer feed membership is also independent opening evidence. Approval always rechecks the page. A generic redirect, missing record, disabled control or incomplete page blocks automatic handoff. A failed fetch remains `verification_failed`. Only complete employer feeds can mark missing postings `possibly_closed`. Explicit expiry or closure is recorded separately. A job may change immediately after verification.

Start the [existing service](automation.md) with the same workspace and token. Only approve a posting you want drafted. This command can start drafting immediately even in approval mode. It uses authenticated loopback endpoints, reuses tracker IDs where possible and records the queue ID. New discovery-origin queue jobs are checked again by the worker before generation. The existing monitor projects statuses to Sheets. No new sheet credentials, dashboard or service are required. If a browser-only page cannot be verified, inspect it yourself before using existing manual intake. Configure `MYAPPLY_DNS=cloudflare` only for documented proxy DNS setups. The page reader still validates and pins public addresses.

## Schedules, costs and provider conditions

Run the following from the workspace through cron, launchd or an existing local scheduler, for example daily at 07:17 with absolute executable paths and a private log directory. Use `--env-file .env` if provider secrets are stored there with mode 0600. The sample schedule is opt-in.

```sh
uv run --locked --env-file .env myapply discover --candidate .private/profile.yaml run
uv run --locked myapply discover --candidate .private/profile.yaml shortlist --html
```

An exclusive workspace lock prevents overlapping runs. `interval_minutes` defaults to 1440 since the last attempt. Use a slightly shorter interval for a daily timer with jitter. `--refresh` overrides freshness only. `--only NAME` scopes both plan and run. The ledger reuses prior results between runs. First pages precede deeper pages. The query offset persists. Workingstudentjobs uses a three-day overlap after the last success. Other feeds can rescan a date window or all open jobs. The shortlist uses discovery run age. Publication age may differ.

`requests` counts HTTP attempts including retries, per board or per employer. `pages` applies per query. `retries` defaults to one for safe transient reads. Use `daily_requests` per board and `monthly_credits` for TheirStack to cap completed runs across local search profiles in UTC. Credit reservations are conservative. Another client, a crashed process or provider-side billing can change actual consumption. A 429 stops the origin and persists a cooldown. `limited` means a traversal has pending work. `partial` and `failed` exit nonzero. Empty, skipped and failed are separate states. Inspect run reports before interpreting counts.

| Source | Access and limits |
|---|---|
| [Arbeitnow](https://www.arbeitnow.com/terms) | Public German board, paged. Preserve attribution and links. |
| [Workingstudentjobs.de](https://www.workingstudentjobs.de/developers) | Keyless, 60 requests/minute. Keep listing links. No competing rehosting. |
| [Jobicy](https://jobicy.com/jobs-rss-feed) | Public seven-day remote feed, current /api/jobs cursor interface. One traversal per hour, away from minute zero. Credit and link to Jobicy. |
| [Remotive](https://github.com/remotive-com/remote-jobs-api) | Public delayed remote feed. No more than four runs/day here. Keep source and original link. Do not republish to other job sites. |
| [Adzuna](https://developer.adzuna.com/docs/terms_of_service) | Set ADZUNA_APP_ID and ADZUNA_APP_KEY. Check your account limits, permitted use, storage and attribution before enabling. Snippets only. |
| [TheirStack](https://theirstack.com/en/docs/api-reference) | Set THEIRSTACK_API_KEY. One credit per returned job under the reviewed terms. First page per query, no paid retries. |
| [Bundesagentur für Arbeit](https://jobsuche.api.bund.dev/) | Community-documented interface. Official third-party access and quota unconfirmed. Disabled unless explicitly configured with an authorized BA_API_KEY. No shared key. |
| [Personio](https://developer.personio.de/docs/retrieving-open-job-positions), [Greenhouse](https://developers.greenhouse.io/job-board.html), [Lever](https://github.com/lever/postings-api), [Ashby](https://developers.ashbyhq.com/docs/public-job-posting-api) | Public postings only, tenant-specific. Feeds can be disabled or move. |
| [SmartRecruiters](https://developers.smartrecruiters.com/docs/posting-api), [Workable](https://help.workable.com/hc/en-us/articles/115012771647-Using-the-Workable-API-to-create-a-careers-page) | Public postings or widget only. No internal postings or authenticated account access. SmartRecruiters lists brief metadata. Workable widget availability is unconfirmed. |

The [upstream MIT license](../THIRD_PARTY_NOTICES.md) does not grant rights to ads. Check provider and employer terms before use. Keep the ledger private and remove data when no longer permitted or needed. Public access and quotas may change.

## Adding a provider

Declare a Provider in `boards.py` or `employers.py`. Use a fixed HTTPS host and validated tenant, the supplied bounded request function, `Batch.parse` and `posting`. Never follow an arbitrary continuation URL. Return the next cursor or None only after validating the expected response shape. Set pending if completeness is unclear. Register in BOARDS or FEEDS, add a planning branch in `profile.plan` for boards or safe recognition for feeds, and test with `httpx.MockTransport`. Confirm permissions and add a source link before a live test. See the [implementation report](discovery-report.md).
