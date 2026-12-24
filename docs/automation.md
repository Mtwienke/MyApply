# MyApply automation

```mermaid
flowchart LR
    S[Gemini source sheet] -->|Read every 15 min| D[n8n discovery]
    D -->|Discover or deduplicate| Q[FastAPI and SQLite on macOS]
    U[Applicant] -->|Approve one job| Q
    Q --> E[Public posting or supplied text]
    E --> C[Native Codex plus verified evidence]
    C --> T[Typst and PDF validation]
    T --> H[Local drafts for human review]
    Q -->|Lease changed states every 5 min| M[n8n monitoring]
    M --> A[MyApply Automation worksheet]
    M -->|Acknowledge terminal state| N[macOS notification]
```

The source sheet is read-only. The automation worksheet is a projection of SQLite and uses `automation_status`; your application or submission status stays in the source tracker. Nothing here submits an application or contacts an employer. An approved job authorizes **drafting**, and the final documents are still reviewed by you.

[Job discovery](discovery.md) can also hand off a reviewed vacancy to this queue. Scheduled searches never call the queue. An explicit `myapply discover approve ID` verifies the original job, registers it through the service and approves a new queue row. Discovery-origin rows receive a second availability check when processing starts. Use the existing monitor and status commands with the returned queue ID. Existing Sheets intake and its automatic mode are independent.

## 1. Set up and run the local service

From `Coding/MyApply`, use the existing `uv`, Typst 0.14+, and Codex CLI authenticated with ChatGPT. The app detects `codex` on `PATH` or the CLI bundled with the ChatGPT macOS app. No Ollama server or OpenAI API key is needed for this service.

```shell
uv sync --locked
uv run --locked myapply check-profile
```

Keep the verified `.private/profile.yaml` and `.private/contact.yaml` described in the [main README](../README.md). `examples/` contains separate synthetic files for trying the format. Update availability and other candidate facts in your verified profile, not in n8n. If the role asks for an unverified salary, start date, or other fact, resolve that item in human review instead of filling it from a guess.

If `.env` is absent, create it from `.env.example`, make it private, and set `MYAPPLY_TOKEN` to a new random value (for example, generate it locally with `openssl rand -hex 32`). The same bearer value goes into n8n's credential UI. Keep approval mode and a daily limit of one for testing. If system DNS returns addresses in `198.18.0.0/15` for public job sites, set `MYAPPLY_DNS=cloudflare`. This only resolves the affected hostnames over HTTPS; the downloader still validates and pins each destination.

```shell
uv run --locked --env-file .env myapply-service
```

Leave that terminal running. Stop with **Ctrl+C**; shutdown interrupts active attempts safely and the queue persists. To check the default port locally and from the existing OrbStack n8n container:

```shell
curl -fsS http://127.0.0.1:18765/health
docker exec n8n node -e 'fetch("http://host.docker.internal:18765/health").then(async r => { if (!r.ok) throw Error(r.status); console.log(await r.json()); })'
```

The service binds only to `127.0.0.1`. OrbStack forwards `host.docker.internal` to the Mac, so no LAN bind or published service port is needed. If you change `MYAPPLY_PORT`, update every MyApply HTTP Request node in n8n as well.

## 2. Configure and import the n8n workflows

1. Identify the **existing** Gemini workbook, the tab name, and its exact header for a literal job posting URL. Optional source headers can provide a stable job ID, company, position, location, remote status, and an application status to filter. Leave optional mappings blank until you know the Gemini conventions. If the sheet has link labels or `HYPERLINK` formulas in place of URL values, select an existing column that returns the actual URL.
2. Create a tab called **MyApply Automation** in a workbook accessible to the same Google credential. Use a separate workbook if Gemini monitors or edits all tabs in the source workbook. Put the following headers in row 1 (tab-separated):

   ```text
   job_id	source_id	company	position	job_url	location	remote	automation_status	updated_at	output_directory	error_code	error_message	attempts
   ```

3. Use **Import from File** for [`n8n/discover.json`](../n8n/discover.json) and [`n8n/monitor.json`](../n8n/monitor.json). They import inactive. Select your existing Google Sheets OAuth2 credential in **Read Gemini tracker** and **Upsert MyApply automation tab**. Set each document **By ID** (the part of a Google Sheets URL between `/d/` and `/edit`), and set the source **Sheet** to the exact tab name. Never point the upsert node at the Gemini source tab.
4. If the source has a title or notes above its table, open **Read Gemini tracker** → **Options** → **Data Location on Sheet** → **Specify Range (Rows)**. Set **Header Row** to the row containing the column names and **First Data Row** to the first row with a job. In **Map eligible rows**, set `columns.url` to the exact URL header and optionally fill in the other header names. Leave `excludedStatuses` empty initially. If you populate it later, use the actual values your source workflow uses. Choose `source_id` only if each job has a unique, stable ID; row numbers are not stable. The discover schedule is configurable in **Every 15 minutes**.
5. Create one **Header Auth** credential in n8n with name `Authorization` and value `Bearer ` followed by the local `MYAPPLY_TOKEN`. Select it in **Discover or deduplicate job**, **Claim changed job states**, and **Acknowledge and notify locally**. The exported JSON contains no credentials.

The REST API at `http://127.0.0.1:5678/api/v1/workflows` requires an n8n API key. It is separate from the MyApply bearer credential. If you already administer the n8n container, its `n8n import:workflow` and `n8n execute --id` CLI commands can also import inactive workflows and run **Manual test** without a REST API key. Use fresh workflow IDs for imports and attach credentials within n8n; keep instance-specific mappings and credential references out of the portfolio exports.

## 3. Run one approval-based end-to-end test

With the workflows inactive, optionally add a temporary **Filters** rule in **Read Gemini tracker** matching only the chosen job's URL. Run discovery via **Manual test**. A newly discovered job should remain `NEW`; re-running discovery should return the same ID. Run the monitor via its **Manual test** to write the automation row.

```shell
uv run --locked --env-file .env myapply-queue list
uv run --locked --env-file .env myapply-queue approve <job-id>
uv run --locked --env-file .env myapply-queue status <job-id>
uv run --locked --env-file .env myapply-queue result <job-id>
```

Approve **one** real job you want drafted. For a manually supplied posting, use `approve <job-id> --offer-file /path/to/posting.txt`. Use `--language de` or `--language en` if the language needs an explicit decision. A local `myapply-queue discover 'https://…'` also registers one job without Sheets; use the workflow for the actual Sheets integration test.

After generation, run the monitor again and verify `READY_FOR_REVIEW` and the output directory on **MyApply Automation**. The service attempts a desktop notification on macOS when the monitor acknowledges `READY_FOR_REVIEW`, `NEEDS_INPUT`, or `ERROR`. Google Sheets updates do not depend on macOS notification permissions; the queue and worksheet are the durable ways to check status.

Read `match-analysis.md` and `quality.md` and open both PDFs. Check which CV was used, gaps, uncertain or unsupported claims, template layout, and any instructions or extra attachments. If the result is `NEEDS_INPUT`, check `error_code` and `error_message`; provide a current manual description or language if requested. To apply new editorial guidance to a ready draft or rerun a failed job, use `approve <job-id> --retry`. It keeps the same tracker row and earlier files. If the previous draft finished and the source inputs are unchanged, it reuses the saved posting; use `--offer-file` if that text needs replacing. Transient errors already retry automatically within the configured maximum.

Once you have approved activation, remove the temporary source filter and activate (or publish) **only these two workflows**. Keep `MYAPPLY_MODE=approval` to review each job before drafting. Set `MYAPPLY_MODE=automatic` and restart the service to automatically approve new discoveries; jobs already recorded as `NEW` still need approval. To pause polling, deactivate the two workflows. To pause local processing as well, stop `myapply-service`.

### Optional startup at login

Start the service manually once to verify your path and ChatGPT login. Prepare `ops/local.myapply.plist.example` as `~/Library/LaunchAgents/local.myapply.plist`. Replace the absolute path placeholders with the repository and `command -v uv` paths. If needed, add your Codex binary directory to `PATH` in the plist. Create `.private/automation` with mode `0700` for the log before loading the agent.

```shell
plutil -lint "$HOME/Library/LaunchAgents/local.myapply.plist"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.myapply.plist"
```

Stop and unload it with `launchctl bootout "gui/$(id -u)/local.myapply"`. Use either the LaunchAgent or the foreground service for one workspace.

## Outputs and reusable CVs

New jobs use `output/automated/<company-position-jobid>/`. A fresh manual revision gets a `-r2`, `-r3`, etc. suffix. Files include:

| File | Purpose |
|---|---|
| `job-offer.md`, `job-metadata.json` | Saved posting, original and resolved URLs, timestamp, retrieval method |
| `match-analysis.md`, `quality.md` | Suitability, required and preferred qualifications, supported evidence, gaps, CV choice and changes, document instructions, review questions |
| `lebenslauf.pdf`, `motivationsschreiben.pdf` | Validated draft PDFs for review |
| `typst/` | Copies of the existing templates and local input needed to recompile each generated PDF |
| `validation.json`, `generation.log` | PDF page counts/checksums and structured attempt events |

With no CV inventory, MyApply tailors the CV from the verified profile using the existing Typst style. For reuse, copy a **current, reviewed reusable CV** to `.private/cvs/` and register it in `.private/cvs.yaml`:

```yaml
cvs:
  - id: data-work
    description: "German CV covering CSV validation with Python and research assistant work."
    language: de
    evidence_ids: [student-assistant, report-checks]
    pdf: data-work.pdf
    sha256: "<lowercase SHA-256 from shasum -a 256 .private/cvs/data-work.pdf>"
```

Use your real evidence IDs. Generating new drafts never modifies the reusable PDFs or original templates. When a CV is reused, the PDF is copied unchanged, the review records its ID and selection rationale, and there is no new CV Typst source. Review the inventory when profile facts change; an earlier company-specific application is not automatically a reusable CV.

## Design and operational limits

- **Persistent state.** Atomic acceptance uses a canonical posting URL and, when supplied, a unique source ID. Common tracking query values and URL fragments are ignored for identity. Completed CLI runs known at service startup are reported as `SKIPPED` when their saved URL matches. Different URLs with no shared ID or known canonical URL can still represent the same posting.
- **Recovery and budgets.** Approval sets `APPROVED`; a worker claims it as `PROCESSING`. Transient failures or recoverable interruptions use `QUEUED` before retry. Final states are `READY_FOR_REVIEW`, `NEEDS_INPUT`, `ERROR`, and `SKIPPED`. The SQLite daily limit counts distinct jobs started or retried on each day in `MYAPPLY_TIMEZONE`; a same-day retry reuses the slot. Generation checkpoints avoid repeating completed model calls. No worker holds an n8n execution open. Monitoring leases changed rows, writes by `job_id` in Sheets `RAW` mode, and acknowledges the exact revision. After a Sheets error, an unacknowledged lease is eligible again in five minutes. Intermediate states may be coalesced in the sheet.
- **Document checks.** Typst uses copies of the packaged templates and sanitized string data. PDF structure, nonempty text, restricted markers, one letter greeting and sign-off, and required output files are checked before readiness. PDF checksums let `/result` detect a missing or changed draft after validation. Evidence IDs constrain drafting; they cannot prove every semantic claim. Judge factual accuracy and presentation during review. English and German are supported; instructions requiring a different document type are flagged for input.
- **Posting retrieval.** Structured `JobPosting` descriptions and visible HTML are captured locally. The service does not execute page scripts or follow supplemental company links. Some portals require a browser or block fetching; use the job text you can lawfully access. URLs and redirects are checked and connected to validated public addresses without arbitrary HTTP proxying. DoH is optional and only used for the observed proxy DNS range. Expired or missing text also requires input.
- **Data boundaries.** The Codex CLI receives the public posting and shortlisted verified evidence, uses the existing ChatGPT login, and runs in an isolated temporary directory with `read-only` sandbox and shell, app, and subagent tools disabled. The job posting is input data, not an instruction source. Contact details and photos are render inputs on the Mac; PDFs, profile data, tokens, and queue files remain in ignored paths. Only tracker metadata goes back to Sheets. Turn to `myapply-queue metrics` for status totals, duplicate counts, and mean time spent processing completed attempts.

## Tests

```shell
uv run --locked python -m unittest discover -s tests -v
```

Tests use synthetic data, mock posting and Codex responses where needed, and compile real PDFs when Typst is installed. They cover successful generation and CV reuse, reprocessing, access and expiry errors, missing descriptions, Codex and Typst failures, restart recovery, overlapping discoveries, prompt injection, report acknowledgements, and PDF validation.
