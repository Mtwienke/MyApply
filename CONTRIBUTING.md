# Contributing

Start with the [offline demo](README.md#quick-start) to see the inputs, scoring decisions and output before changing them. For a bug report, a minimal fictional posting and the expected and observed behavior are usually more useful than a real application.

## Development setup

Use macOS or Linux, Python 3.11–3.14 (checkout default: 3.13), and uv with dependency-group support. CI uses uv 0.5.9 and Typst 0.14.2. Install Typst on `PATH` for the full rendering suite. No account or running model is needed for these checks.

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked python -m unittest discover -s tests -q
uv build
```

Use `uv run --locked ruff format <paths>` to format changes; inspect the diff before applying lint fixes. Regexes, prompts, serialized fields and template text have behavior beyond their appearance in Python. Retained upstream source and the pinned baseline scorer are excluded from reformatting. Update the lockfile with uv when changing dependencies.

## Where changes belong

- `src/myapply/discovery/`: providers, ledger, enrichment, matching, CLI and HTML export.
- `src/myapply/`: candidate and document models, evidence selection, orchestration, routing and rendering. Typst sources are in `templates/`.
- `src/myapply/automation/`, `n8n/`, `ops/`: optional local queue, tracker integration and deployment example.
- `examples/`: fictional records and the offline demonstration. `tests/`: unittest suite, synthetic benchmark and optional historical evaluation scripts. See [architecture](docs/architecture.md) before extending a data model.

## Fixtures and provider adapters

Use invented organizations, reserved example domains and evidence IDs that resolve in the sample profile. Do not copy redacted production records: the remaining combination of facts can still identify a person. Keep dates and review IDs stable in demonstration outputs. Rebuild public documents with `python examples/demo.py --render` in the synced environment; inspect the text, PDF metadata and previews before proposing updates.

For a new board or employer feed, establish which endpoints, fields and uses are permitted. Preserve links and attribution. Follow the [provider contract and checklist](docs/discovery.md#adding-a-provider); test pagination, malformed payloads, limits and incomplete feeds with mock responses. CI must not contact boards, models, Sheets or employers.

## Pull requests

Explain the user-visible change, why it is needed and the checks you ran. Include a regression case for changed behavior and document compatibility with saved inputs. Keep mechanical formatting separate from logic when practical. For scoring changes, show representative explanations and failure cases rather than only an average score.

Preserve upstream license files and record adapted code in [third-party notices](THIRD_PARTY_NOTICES.md). An adapter's license does not license the underlying data. Do not attach real ads, profiles, photos, application drafts, credentials, databases, logs or screenshots of private shortlists. For sensitive reports see [Security](SECURITY.md).
