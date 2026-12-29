# MyApply

[![CI](https://github.com/Mtwienke/MyApply/actions/workflows/ci.yml/badge.svg)](https://github.com/Mtwienke/MyApply/actions/workflows/ci.yml)
[![Python 3.11–3.14](https://img.shields.io/badge/Python-3.11%E2%80%933.14-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

MyApply helps a job seeker find vacancies, understand which ones fit, and turn a selected posting into a CV and motivation letter grounded in their own evidence. The first output is a local HTML shortlist. The last is a pair of PDFs for human review.

[Try eight fictional vacancies offline](#quick-start) · [Follow a vacancy through the system](docs/architecture.md) · [See the example documents](#example-application)

![Generated shortlist showing two student roles with the same legacy score, different enhanced scores, quoted evidence and a ranking switch](docs/assets/shortlist.webp)

Two postings can both ask for Python. One offers time to automate checks and write guides; the other is mostly repetitive data entry. In the example above the candidate can do the technical work, but the activities suit them differently. Switch rankings in the [offline demo](#quick-start) to see why.

## What it does

- **Collect once, keep the sources.** Job boards and employer feeds use different identifiers and often describe the same opening. Adapters normalize postings into a local SQLite ledger. Deduplication retains source links and versions so a reviewer can trace what changed.
- **Distinguish ability from interest.** Check hard constraints such as hours before ranking. Compare employer requirements with verified experience, including transferable evidence. Score activities and development opportunities separately from qualification.
- **Explain a recommendation.** Each result shows signed points, evidence coverage, reasons and unresolved questions. Shadow mode computes an alternative competency ranking alongside the legacy ranking. The HTML export lets the reader inspect either.
- **Fill gaps selectively.** Optional enrichment associates a better employer description with the original vacancy, retaining its provenance. Similar company names alone do not authorize a match.
- **Draft from reviewed evidence.** The application workflow selects career facts by ID, plans the documents, drafts and revises them, and checks claims and keywords before and after Typst rendering. The interactive CLI pauses for strategy approval.
- **Reduce repeat administration.** An optional local queue tracks approvals, retries and draft status. n8n can read incoming jobs from Google Sheets and project status back to a separate worksheet. MyApply does not submit applications.

## Quick start

On macOS or Linux, install [uv](https://docs.astral.sh/uv/) and use Python 3.13 (the checkout's pinned version). The package supports Python 3.11–3.14.

```sh
git clone https://github.com/Mtwienke/MyApply.git
cd MyApply
uv sync --locked
uv run --locked python examples/demo.py
```

Once dependencies are installed, the demo works offline. It needs no personal profile, API key, browser driver, model server or prior applications. Open the three local file URLs it prints:

| File in `output/demo/` | What to look for |
|---|---|
| `shortlist.html` | Select **Enhanced**. Compare *Data Quality* with *Records Intake*, then expand **Points and review ID**. The full-time role remains ineligible in both views. |
| `lebenslauf.pdf` | A synthetic student CV with a documented CSV validation example. |
| `motivationsschreiben.pdf` | A letter for the process automation posting that uses the same evidence in context. |

The demo includes all eight fictional postings, including exclusions, so you can inspect failure cases. Normal exports show matches and have a reloadable `<search-name>-latest.html` next to the dated snapshot.

The two PDFs are supplied examples, typeset from a **hand-authored draft**. To rebuild them through the real renderer, install Typst 0.14+ on `PATH` and run:

```sh
uv run --locked python examples/demo.py --render
```

## Architecture

```mermaid
flowchart TD
  Boards[Job boards] --> Ingest[Normalize and deduplicate]
  Feeds[Employer feeds] --> Ingest
  Ingest --> Ledger[(Discovery ledger)]
  Employer[Reviewed employer sources] --> Enrich[Optional enrichment]
  Ledger --> Match[Eligibility and matching]
  Enrich --> Match
  Evidence[Profile and competency inventory] --> Match
  Match --> List[HTML shortlist]
  List --> Review[Human selects and verifies a job]
```

```mermaid
flowchart TD
  Approval[Verified discovery approval] --> Queue[Local drafting queue]
  Sheets[Optional Sheets and n8n] <--> Queue
  Queue --> Plan[Select evidence and plan]
  CLI[Posting via interactive CLI] --> Plan
  Profile[Verified career evidence] --> Plan
  Plan --> Draft[Draft and revise]
  Draft <--> Models[Ollama / API / Codex routing]
  Draft --> Render[Typst and PDF checks]
  Render --> Human[Human document review]
```

The [architecture guide](docs/architecture.md) follows both lifecycles and identifies the modules that own them.

## Engineering decisions

| Decision | Reason and trade-off |
|---|---|
| Deterministic first pass | A score can be explained and reproduced without sending a profile to a model. Optional semantic review can flag quoted evidence; it does not override the eligibility gate. |
| Separate gates and dimensions | Strong tool overlap cannot compensate for a hard hours limit. A missing duty description leaves activity fit unknown; zero points from missing evidence is different from a negative preference. |
| Compare before switching | Shadow mode leaves the operational ranking in place while recording how another scoring model changes scores, coverage and ordering. Agreement is not ground truth. |
| Evidence IDs on candidate claims | The writer and reviewer can refer to the same fact in its original role or project. An ID makes a claim inspectable; it cannot prove that the wording follows from it. |
| Private workspace, explicit routing | Search history and application checkpoints live locally. Choosing an external model changes which career evidence leaves that workspace. |
| Provider-specific acquisition | A public listing or application link is not permission to scrape it. Adapters bound requests and respect access rules, even when that leaves gaps. |
| Approval and checkpoints | Discovery stops at a shortlist. Interactive strategy approval and saved generation stages make it possible to pause, correct and resume without repeating every model call. |

## Example application

These are page previews from the German-language fixture. The PDFs use the packaged templates; the candidate, employer and posting are fictional.

| [CV (PDF)](docs/assets/lebenslauf.pdf) | [Motivation letter (PDF)](docs/assets/motivationsschreiben.pdf) |
|---|---|
| ![CV excerpt: Python checks on weekly CSV reports, education and availability](docs/assets/lebenslauf.webp) | ![Letter excerpt: a specific CSV validation and handover example addressed to Fiktivdaten](docs/assets/motivationsschreiben.webp) |

## Configuration and prerequisites

Only the first row is required for the quick start.

| Path | Additional requirements |
|---|---|
| Offline demo | Python, uv and installed dependencies. Browser and PDF viewer to inspect outputs. |
| Live discovery | Network access, a search YAML and at least one enabled provider. Some boards require authorized credentials; query budgets and limits vary. |
| PDF rendering | Typst 0.14+; no model is required to typeset a prepared draft. |
| Local generation | Verified profile, separate contact file, Typst and a running Ollama server with the chosen model. Fetching live postings still uses the network. |
| External generation | `cloud` (default) uses Ollama for local selection plus an OpenAI or Anthropic API account. `fullcloud` uses the API without Ollama. `codex` uses the authenticated Codex CLI. |
| Queue and tracker | Authenticated loopback service, Codex and Typst for the worker; n8n and authorized Google Sheets access for the optional tracker. |

Start with the [synthetic profile](examples/profile.yaml), [contact record](examples/contact.yaml), [board search](examples/search.yaml) and [competency search](examples/competency-search.yaml).
For real use, put your own records under `.private/`. Public model defaults live in [myapply.toml](myapply.toml); local keys do not belong there.

## Privacy and review

Providers receive search queries, not career profiles. Discovery history and feedback remain in the local ledger. Model routing is a separate decision: `fullcloud`, for example, can send all eligible verified career evidence to the selected provider.

Contact details and photos from the separate contact record are used locally for rendering. Keep identifying information out of profile prose if it should never reach a drafting provider. Restricted facts marked `[O]` or `[INTERN]` are excluded from application inputs. Local PDFs, logs and checkpoints are sensitive even when excluded from Git.

## Evaluation and limitations

The [evaluation summary](docs/evaluation.md) separates software tests from ranking experiments. On 24 author-labelled synthetic postings the signed legacy scorer classified eligibility correctly in all 24, but still missed two relevant roles and admitted two irrelevant ones. There is no independent estimate of recommendation accuracy.

- Matching is heuristic and oriented toward German and English postings. A sparse ad can conceal a good role. Transferability is evidence for review, not certification of a mandatory skill.
- Provider access, pagination and stale ads limit coverage. A verified vacancy can close after a check.
- Enhanced scoring and enrichment are available for comparison and opt-in use. Neither has been shown to improve real-world recommendations.
- Drafts can overstate evidence or misinterpret an instruction. Review the final PDFs and quality report yourself. Broader labelled evaluation remains future work.

## Development

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked python -m unittest discover -s tests -q
uv run --locked python tests/benchmark_matching.py
uv build
```

Install Typst to exercise the PDF checks. Tests use synthetic inputs and mocked services. See [Contributing](CONTRIBUTING.md) for adapter tests, formatting and fixture guidelines.

## Documentation

| Guide | Start here for |
|---|---|
| [Architecture](docs/architecture.md) | Data models, module boundaries, lifecycles and extension points |
| [Discovery](docs/discovery.md) | Search profiles, scoring, providers, scheduling and verified handoff |
| [Vacancy enrichment](docs/vacancy-enrichment.md) | Employer review, provenance, permissions and acquisition limits |
| [Applications](docs/applications.md) | Profile authoring, evidence markers, model setup, strategy approval and resume |
| [Automation](docs/automation.md) | Loopback queue, n8n, Google Sheets and optional CV reuse |
| [Evaluation](docs/evaluation.md) · [Historical report](docs/discovery-report.md) | Reproducible benchmark, experiments and limits of the evidence |
| [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) | Development setup and responsible reporting |

## License and acknowledgements

MyApply is [MIT licensed](LICENSE). The discovery adapters and comparison benchmark incorporate material from Stellenpilot; [third-party notices](THIRD_PARTY_NOTICES.md) identify retained and adapted components. Software licenses do not grant rights to republish job listings.
