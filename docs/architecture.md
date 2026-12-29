# Architecture

MyApply has two workflows with different outputs and trust boundaries. Discovery answers “which openings warrant a closer look?” and writes a local report. Drafting answers “what can this candidate say about this posting?” and writes reviewable documents. A discovery ID is not a request to start a model or create an application.

```mermaid
flowchart TD
  Sources[Boards and ATS feeds] --> Discovery[Discovery CLI / daily timer]
  Discovery --> Ledger[(Vacancies and provenance)]
  Profile[Verified career profile] --> Matching[Local matching]
  Ledger --> Matching
  Matching --> HTML[Offline shortlist]
  HTML --> Gate[Verify and approve]
  Gate --> Queue[(Drafting queue)]
  Tracker[n8n / Sheets] <--> Queue
  Queue --> Application[Application workflow]
  Manual[Interactive CLI] --> Application
  Profile --> Application
  Application <--> Models[Model routing]
  Application --> PDFs[Local Typst rendering]
```

## Vacancy lifecycle

```mermaid
flowchart TD
  Plan[Plan queries with budgets and cursors] --> Fetch[Retrieve batches by origin]
  Fetch --> Normalize[Validate Vacancy records]
  Normalize --> Record[Resolve identity and retain versions]
  Record --> Assess[Assess requirements and evidence]
  Employer[Confirmed fresh employer description] -. optional .-> Assess
  Assess --> Filter[Filter eligibility, score, status and feedback]
  Filter --> Rank[Sort and export]
  Rank --> Verify[Check availability before handoff]
```

1. **Acquire.** `discovery/profile.py` validates `Search` and plans queries. `engine.tasks` applies provider settings, rotation, cooldowns and budgets. `engine.run` fetches independent provider groups concurrently, then records results through a single writer. A failed or truncated source is distinguishable from a successful empty batch.
2. **Normalize.** `providers.Vacancy` is the shared record for structured fields, original links and description. `boards.py` and `employers.py` translate different payloads into `Batch` results. A feed's completeness matters: absence from a partial response cannot establish closure.
3. **Resolve identity.** `store.Ledger.record` uses provider IDs, canonical links and corroboration across sources. It keeps individual observations and versions, alongside run hits and checks. A conservative resolver can leave duplicates; incorrectly merging two openings loses the distinction a reviewer needs.
4. **Enrich optionally.** `registry.py` tracks employer identity and reviewed sites. `enrichment.assessment` can compare original and associated text without replacing the stored source. New text must meet association, quality and freshness conditions. Conflicting conditions trigger review; a richer description cannot erase a hard blocker. See [enrichment modes](vacancy-enrichment.md).
5. **Match.** `matching.evidence_index` builds local evidence from the search and optional verified `Profile`. For enhanced matching, `competencies.prepare` binds vocabulary and inventory references to eligible facts. `matching.assess` separates hard failures from uncertainty, evaluates dimensions, and records the evidence behind them. `matching.evaluate` caches by input, settings, evidence and implementation version.
6. **Compare and review.** `enhanced.compare` adds competency, activity and development assessments. Activity signals use passages about work; a skill tag is not proof of a preferred duty. Unknowns earn no points and reduce coverage. `shadow` retains legacy decisions; `enhanced` selects the alternative. Optional semantic review is advisory. Neither score is a probability of success.
7. **Export.** `engine.shortlist` applies score, eligibility, feedback, availability and queue filters, then orders by eligibility, points and tie-breakers. `report.export_shortlist` ranks the same population under the other algorithm before applying its display limit. The dated report and stable latest page work offline with fragment links and CSS. `daily.update` can finish an interrupted export from a saved scheduled run.

## Application lifecycle

```mermaid
flowchart TD
  Posting[Posting or supplied text] --> Analysis[Offer and fit analysis]
  Analysis --> Strategy[Strategy: interactive approval or authorized queue job]
  Strategy --> Evidence[Select evidence for each document]
  Evidence --> Write[Draft CV and letter]
  Write --> Review[Reader and claim checks]
  Review --> Typeset[Render in temporary Typst workspace]
  Typeset --> Inspect[Check PDFs and inspect quality report]
```

**Inputs.** `data.py` defines validated `Profile`, `Contact`, `Offer`, `Fit`, `Draft` and review records. Entries and facts have stable IDs. `Profile.evidence(application_only=True)` filters restricted facts. A skill can point back to the role or project where it was used. `sources.py` reads posting text and permitted public context; a user can supply text for inaccessible pages. Posting text is evidence about the job, not an instruction to the program.

**Planning and writing.** `workflow.Application.process` orchestrates analysis, strategy, evidence planning, separate writing and revision passes, rendering and checks. `selection.py` and `coverage.py` connect posting criteria to candidate evidence. The interactive CLI pauses for the applicant to edit or approve the strategy. The automated path consumes a job already authorized for drafting and may choose a registered, reviewed CV unchanged. See [application stages and artifacts](applications.md).

**Routing and boundaries.** `models.Models` dispatches structured requests to Ollama, an external API, or the Codex CLI. The route determines how much evidence a provider receives; `fullcloud` is not a local inference mode. The contact record and optional photo enter the renderer locally. A model can still see identifying details included in eligible career prose.

**Output and recovery.** `Application._step` validates saved JSON checkpoints instead of rerunning completed stages. The interactive run stores routing and a profile fingerprint; `resume` checks the workspace and profile before continuing. `render.render` stages sanitized JSON and packaged templates, compiles PDFs and checks pagination and the letter frame. `claim_review.py` and keyword checks flag output for human inspection. A structurally valid PDF is not proof that its claims are correct.

## Queue and state

The discovery ledger and automation store are separate SQLite databases. Only explicit discovery approval passes a verified, non-ineligible job to the authenticated loopback service. The worker rechecks discovery-origin availability before drafting. Direct CLI generation does not require the service.

The optional Sheets intake has its own policy: it defaults to approval but can be configured to authorize new jobs automatically. `automation.store.Store` owns deduplication, state transitions, daily limits and report leases. A worker claims `APPROVED` or retryable `QUEUED` work as `PROCESSING`. Outcomes include `READY_FOR_REVIEW`, `NEEDS_INPUT` and `ERROR`; known previous applications can be `SKIPPED`. Sheet updates project state by job ID and acknowledge a revision. The sheet is neither the queue nor a record of submission.

## Extending the implementation

| Change | Entry points and checks |
|---|---|
| Vacancy source | Implement the bounded provider contract; register in `BOARDS` or `FEEDS`. Test synthetic responses, pagination, missing fields, limits and failure with `httpx.MockTransport`. Document permission and attribution before enabling acquisition. |
| Matching dimension | Define inputs and weight validation in `discovery/profile.py`; calculate points and coverage in `scoring.py` or `enhanced.py`. Retain missing evidence as unknown. Update the cache version, report explanations and boundary tests; compare in shadow mode first. |
| Candidate evidence | For another fact, add a stable ID to a profile entry and link skills via `skill_entries`. For a new evidence type, extend `data.Profile`, its evidence projection, selection and claim validation together; test restricted markers and older saved data. |
| Model route | Extend `models.Routing`, `Models` and the CLI's routing validation. Test structured output, retries, evidence exposure and saved routing without real credentials. |
| Document template | Edit the packaged `.typ` file and the matching data assembled in `render.py`. Rebuild both synthetic PDFs, inspect page breaks, and rerun text extraction and frame checks. |

Acquisition terms, ambiguous identities, incomplete postings and model interpretation remain external limits. See the [evaluation summary](evaluation.md) for what has actually been measured.
