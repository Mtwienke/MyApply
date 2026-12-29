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

Bookmark `output/discovery/<search-name>-latest.html` and reload it after a morning or manual HTML export. The dated file next to it keeps that day's snapshot. Use the **Legacy** and **Enhanced** links to switch rankings offline, or bookmark `#enhanced` to keep that view on reload. With no selection, the page opens in the configured ranking (Legacy for shadow mode).

Each algorithm filters and sorts the jobs independently. HTML includes every match by default; JSON shows the first 20. Use `--limit N` to cap the number shown per ranking. Add `--run-id ID` to inspect one run or `--all` to include rejections, dismissed jobs, possible closures and handoffs. The latest page reflects those export options. Use `show ID` to inspect saved posting data, evidence, status checks, unresolved questions and the score. Search output and saved HTML are private, potentially sensitive and untrusted.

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
  local_or_remote: true
  exclude: [commission-only]
  required_terms: []
preferences:
  hours: 16
  start: 2027-04-01
  locations: [{city: Hamburg, radius_km: 30, latitude: 53.55, longitude: 10.00, nearby_cities: [Norderstedt]}]
  remote: true
  hybrid: true
  interests: [Simulation]
  industries: [Logistics]
  seniority: [Junior]
  development: [Mentoring, Weiterbildung]
exploratory: [Analytics]
keywords: [Student Assistant]
synonyms:
  Simulation: [Modellierung]
  Business Informatics: [Wirtschaftsinformatik]
  IT Governance: [IT Compliance, Information Security]
qualifications:
  academic: [Python]
  project: [SQL]
  learning: [Docker]
transferable:
  Committee work:
    roles: [IT Governance, Data Privacy]
    evidence: [committee, Ausschuss]
weights: {employment: 40, interests: 25, qualification: 15, location: 10, conditions: 5, development: 5}
employment_points: {working_student: 40, student_assistant: 20, part_time: 0, part_time_possible: -10, internship: -20, thesis: -20, full_time: -40}
interest_points: {Simulation: 20, IT Consulting: 5, IT Governance: 15, Prototyping: 10, Administration: -10, Sales: -25}
skill_terms: [MATLAB, JavaScript, Business Informatics, GDPR]
include_uncertain: true
min_score: 20
max_age_days: 14
expansion: suggest
employer_limit: 10
priority_employers: [trivago]
review_limit: 0
providers:
  workingstudentjobs: {requests: 5, pages: 2, interval_minutes: 1380}
  arbeitnow: {requests: 2, pages: 2}
  greenhouse: {requests: 1}
  adzuna: {enabled: false, requests: 4, daily_requests: 8}
  theirstack: {enabled: false, requests: 3, credits: 6, monthly_credits: 60}
```

- Employment accepts student, part_time, full_time and internship. Omit unknown experience. Professional years must be supplied explicitly. Preferred experience is distinct from a hard minimum. Required terms missing from an ad cause review. Use exclusions sparingly because they are literal whole phrases anywhere in the posting.
- Qualifications can also use professional, research, theoretical and transferable. They inform scoring only. The drafting workflow continues to require verified profile evidence. Research and learning labels need explicit classification in search YAML when ordinary career sections would misrepresent them.
- `transferable` links role topics to related experience. A rule needs both a role term (or synonym) in the work and an `evidence` term in a career or search fact. Learning and theoretical facts are excluded. All such rules together count at most as one transferable skill. `support.transferable` lists the supporting evidence IDs. Related experience cannot satisfy an explicit requirement, such as GDPR knowledge.
- Independent queries alternate employment, primary interests, exploration, keywords, industries and seniority before aliases. Country and radius filters apply where supported. The country and language recognizers are limited.
- `review_limit` caps optional model reviews per invocation. Use `shortlist --review --mode local --ollama-model qwen3:8b` for local advisory findings in JSON. Explicit `--mode codex` or `--mode fullcloud --provider openai` or `anthropic` uses existing MyApply routing and sends ad text and domain names. Never enable cloud review for content you cannot share. Exact quotes must occur in the input. Findings cannot change eligibility or trigger actions. Cache keys include input, schema, prompt and model routing. Specify versioned model IDs where possible. Default discovery makes no AI calls.

### Commute and remote work

Set `mandatory.local_or_remote: true` to block regular attendance outside the specified locations. This requires at least one location and `preferences.remote: true`. On-site and hybrid jobs outside the area are ineligible regardless of points. A home-office benefit alone cannot establish fully remote work. Explicit regular attendance in the description can override a remote tag. `mandatory.remote_only` is a separate option for searches that also exclude local office work.

When coordinates are available, the radius uses straight-line distance. An exact configured town name paired with coordinates outside every radius raises `city_coordinates_conflict` for review with zero location points. For city-only boards, list acceptable surrounding towns in `nearby_cities` for each location. **In strict mode other named towns count as outside the area**, including nearby towns omitted from the list. There is no network geocoding. Missing locations, limited remote days and unclear permission to work remotely from the requested country stay visible for review with zero location points. Explicitly incompatible remote country restrictions block shortlisting. With `local_or_remote` off (the default), a distant commute costs points and requires review.

### Workingstudentjobs.de

On each due `run`, MyApply requests the active remote inventory when remote work is enabled. It also checks the configured cities and `nearby_cities` for on-site and hybrid jobs unless `remote_only` is set. Both searches span **all fields and all publication dates**. The `student` employment choice selects `working_student`, including dual-listed roles. Selecting both `student` and `internship` allows both types. Searches without a hard location constraint retain an additional nationwide search over `max_age_days`, narrowed to a three-day overlap after a successful run.

`plan` shows the requested towns. At run time, one request to the board's live directory resolves names to active slugs. The API accepts 20 slugs per query and up to 300 jobs per page. Inactive towns are checked again on the next run. The list of towns controls retrieval; the radius checks the returned jobs. The board has no radius filter. For one group of towns plus remote work, budget at least three requests: directory, local page and remote page. Allow more for additional groups, pagination and retries. Check `history` for `pending` and `errors`. If a run repeatedly reports `limited`, raise the relevant `requests` or `pages` bound; each active search starts at the newest page.

The API supplies extracted fields. It omits the full description. `show` includes the advertised hours, start, study requirements, benefits, coordinates and remote-day cap when present. A month-only start keeps its original precision. The hour formats `15+` and `<=20` preserve a single known bound. A matching degree option from `skill_terms` or `qualifications.academic` with academic evidence contributes once. Alternative majors and benefits do not count as job duties. A remote tag with no country evidence earns zero location points when a country is required. Check the linked ad for attendance, working hours and the exact skill requirements before relying on the match.

### Reading the score

Each category contributes signed points once. Unknown evidence adds zero and appears as `null` in `dimensions`. A confirmed neutral fit appears as `0`. `coverage` is the percentage of the total budget with evidence, including neutral and negative observations; hours and start date count separately. A job advertised only as “Werkstudent” earns **+40 points at 40% coverage** with the default student settings.

| Category | Default points |
|---|---|
| Employment | When `mandatory.employment` includes `student`, the example above shows the defaults. Specific job titles take precedence over broad feed tags. For other employment searches, a requested type gets +40 and a different type gets −40. Omit employment to leave it unscored. |
| Interests | Primary +25, exploratory +10, industry or keyword +5. `interest_points` sets additional terms and overrides individual values from −25 to +25, including their synonyms. The strongest match in the title or responsibilities counts. An explicit negative takes precedence over weak matches of +10 or less. Recognized company, qualification and benefits sections are skipped. |
| Qualification | +5 for some linked skills, +10 for good evidence, +15 for strong evidence across several skills. Seniority mismatches and unconfirmed required skills can cost 10–15 points. `skill_terms` expands what to look for in ads without asserting any experience. `show` exposes evidence IDs and kinds. |
| Location | +10 for a local or compatible remote role, +5 nearby, −5 for travel or an undesired hybrid arrangement, −10 outside the area. Hard constraints still apply. |
| Conditions | ±3 for overlap with the interval from preferred hours through the maximum; ±2 for the preferred start month. |
| Development | +2 for mentoring or training, +5 for configured thesis or follow-on employment opportunities, −5 for explicit limitations. |

`weights` redistributes the fixed 100-point budget proportionally across **all** categories. Category rules use the default scales before rescaling. Missing data never increases another category's contribution. `support` explains the selected employment type, location assessment, terms and working conditions. Scores of 80, 60, 40 and 20 start the excellent, strong, worth-reviewing and exploratory bands. `min_score` sets the actual shortlist threshold (default 20). Ineligible jobs are excluded from both the shortlist and approval even with high scores. Remaining jobs sort by score, then coverage, fewer review flags and alphabetical order.

After upgrading an existing search, review its weights and threshold. `shortlist` re-evaluates saved jobs with the current settings and optional candidate, without a new provider run. Historical run counts and older HTML snapshots retain their original meaning. Use `--all` to check exclusions.

### Compare competency, activity and career-development fit

`matching.mode` defaults to `legacy`. `shadow` calculates both models but keeps
legacy scores, ordering, shortlist decisions and approval checks active.
`enhanced` uses the alternative ranking. All three retain the existing hard
eligibility checks. The optional [synthetic search](../examples/competency-search.yaml)
uses [skills.json](../examples/skills.json) and the existing example career profile.

To compare saved postings **without fetching new ones**, run from the repository root:

```sh
discover() {
  uv run --locked myapply discover --search .private/search.yaml \
    --candidate .private/profile.yaml "$@"
}
discover --scoring legacy shortlist --all --limit 20
discover --scoring shadow shortlist --all --limit 20
discover --scoring enhanced shortlist --all --limit 20
discover --scoring shadow show ID   # replace ID with a discovery ID
```

`--scoring` overrides one invocation, including HTML exports. Omit `--all`
for the active shortlist or add `--run-id ID` for one run. In `show`, inspect
`match.reasons` for hard blockers and `match.comparison` for both scores,
contributions, eligibility, coverage, requirement-level evidence, preference
conflicts and employer questions. `shortlist` JSON also carries `comparison`.
HTML shows the comparison and selected excerpts on the listing. Expand
**Points and review ID** for the selected algorithm's dimension scores and discovery ID.
The older `qualification` and `support` fields remain the legacy explanation.
To change the daily ranking, edit `matching.mode` in the private search YAML;
use `shadow` for legacy decisions with comparisons in the assessment, or `legacy`
for legacy-only assessment. HTML exports calculate both views independently.

**What counts as evidence.** `matching.inventory` is a JSON path relative to
the workspace root (or absolute). A configured inventory must validate against
a verified candidate. If `--candidate` is omitted, the inventory can use
`.private/profile.yaml`; the legacy side still uses its original inputs. With
no inventory, enhanced matching can use its basic technology vocabulary and
an explicitly supplied verified profile. The legacy scorer itself does not open
the inventory; a dual-ranking HTML export also runs the enhanced scorer.
Family names are open, nonempty labels; experience contexts and ESCO relations
are validated. A missing reference fails loading and names the competency and
reference. A known but restricted reference is different: it contributes no evidence.

* Inventory references restrict **where** to look. For an entry reference the
  matcher can inspect eligible child facts. A label, alias or explicitly
  configured `matching.evidence_terms` phrase must occur in the linked material.
  The enhanced matcher uses `application_only=True` and documented/self-reported
  career facts; goals, restricted material and solely interpretive or secondary
  material cannot establish proficiency. The source description in the inventory
  is never used as a career fact.
* `matching.aliases` maps labels to equivalent vacancy terms; `evidence_terms`
  maps competency IDs to corroborating **profile** phrases only. A close ESCO
  label can normalize terminology. A related label can suggest transfer, never
  proof of the required competency. Unmapped labels carry the same credit as
  mapped ones. Family membership and years inferred from projects earn no credit.
* German/English whole phrases, common configured abbreviations and technical
  punctuation are matched after Unicode normalization. The longest overlapping
  phrase wins. Evidence records distinguish terminology, context, provenance,
  strongest reference, other references, requirement level and outstanding review.
  Mandatory evidence gaps cap qualification even when many optional tools match.
  Missing evidence is a review issue, not a claim that the candidate lacks a skill.
* Private interview notes, inventory descriptions and preference narratives are
  preserved in the inventory but never used as evidence or sent to a model.
  Only discovery reads this file. Cache identity includes a digest of inventory
  bytes, eligible evidence, ad, scoring configuration and algorithm version.
  Optional semantic review remains a separate, quote-checked advisory call.

**How to read the score.** The enhanced default budget is qualification 25,
activity 25, development 15, interests 10, location 10, conditions 10 and
employment 5. Override these under `matching.weights`. Every observed signed
contribution is scaled against the **whole** budget. Unknown is `null`: it adds
zero and does not increase another dimension's weight. Coverage is the share
of the budget supported by observations, **not** a probability of success.
One supported tool contributes at most one third of the qualification budget.
Direct and equivalent evidence get the same credit; adjacent and academic
evidence get partial credit. Repeating terms or adding citations earns nothing.

Configure `matching.activity` and `matching.development` independently. Each
named group has a positive weight and lists of literal positive/negative
phrases. The strongest observation on each side contributes once per group;
conflicting signals remain visible and offset each other. Explicit main duties
count more than occasional ones. A bare title or skill tag does not establish
daily activities. Development needs separate evidence of an opportunity; the
same quoted signal used for activity cannot be reused for growth. Sparse board
feeds will often have low coverage. The deterministic extractor is not a
general language parser: unfamiliar wording, complex negation, alternative
requirements and unstated degrees of responsibility need human review.

For a **read-only historical evaluation** (no SQLite cache writes or remote calls):

```sh
uv run --locked python tests/compare_discovery.py \
  --search .private/search.yaml --candidate .private/profile.yaml --size 100
uv run --locked python tests/benchmark_matching.py
uv run --locked python -m unittest discover -s tests -q
```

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

**Optional morning shortlist (n8n).** The supplied `MyApply — Morning shortlist`
workflow runs at 08:00 Asia/Shanghai and every quarter hour through 23:45.
After sleep or shutdown, the next tick while the Mac and n8n are running catches
up for the current day. The Mac checks Google's `generate_204` endpoint before
searching; an offline connection or captive portal leaves the day pending.
Successful, limited and partial runs export only that run's matches to
`output/discovery/<search-name>-YYYY-MM-DD.html` and refresh the latest page. `history` shows provider errors
and limits. Failed runs retry on the next tick. A saved run can finish exporting
after a restart without repeating provider requests.

Configure the daily service before starting it (including on upgrade):

```sh
mkdir -p .private/discovery
cp -n examples/daily.yaml .private/discovery/daily.yaml
```

Edit the private copy to select your search and candidate YAML files, IANA time
zone, earliest local start hour, and connectivity URL (must return HTTP 204).
Paths are relative to the workspace. Restart the service after editing. The
start hour gates incoming requests; the n8n trigger determines when they arrive.

Start `uv run --locked --env-file .env python -m myapply.discovery.daily`
in the repository (or configure a login agent to run it). The workflow calls this
loopback service on port 18766 using the **MyApply Local Service**
Header Auth credential described in the [automation guide](automation.md). Run the service, import
[`n8n/morning-shortlist.json`](../n8n/morning-shortlist.json), select that
credential in its HTTP node, and publish. To pause, unpublish **MyApply — Morning
shortlist** in n8n.

Run the following from the workspace through cron, launchd or an existing local scheduler, for example daily at 07:17 with absolute executable paths and a private log directory. Use `--env-file .env` if provider secrets are stored there with mode 0600. The sample schedule is opt-in.

```sh
uv run --locked --env-file .env myapply discover --candidate .private/profile.yaml run
uv run --locked myapply discover --candidate .private/profile.yaml shortlist --html
```

An exclusive workspace lock prevents overlapping runs. `interval_minutes` defaults to 1440 since the last attempt. Use a slightly shorter interval for a daily timer with jitter. `--refresh` overrides freshness only. `--only NAME` scopes both plan and run. The ledger reuses prior results between runs. First pages precede deeper pages. The query offset persists. Feeds can rescan a date window or all open jobs. `max_age_days` limits the shortlist by discovery run age, so an older job seen again today remains visible. Publication age may differ.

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
