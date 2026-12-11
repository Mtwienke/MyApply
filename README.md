# MyApply

MyApply turns a job posting into an evidence-based CV and motivation letter. The interactive CLI pauses for strategy approval. The optional [Google Sheets → n8n automation](docs/automation.md) uses a separate local queue, starts in job-approval mode, and prepares drafts for human review.

## Setup

Use `uv`, Typst 0.14+, and (for local generation, hybrid generation, or text import) a running Ollama server. Run the commands from this repository on macOS or Linux.

```shell
uv sync --locked
ollama pull qwen3:8b       # default local model; skip if already installed
uv run myapply import-profile /path/to/career-profile.txt
uv run myapply check-profile
```

The import uses Ollama and writes `.private/profile.yaml` with `verified: false`. Compare it with the original, correct any omissions or mistakes, and set `verified: true` when ready. You can also author the YAML directly. Keep job history in the order you want in the CV, newest first. Use a unique lowercase ID for every entry and individual fact; keep IDs stable when correcting the wording.

```yaml
# .private/profile.yaml — minimal example
verified: false
headline: "Data Analyst"
roles:
  - id: analyst
    title: "Data Analyst"
    organization: "Beispiel GmbH"
    period: "März 2023 – heute"
    facts:
      - id: analyst-reporting
        text: "Monatliche Berichte mit SQL und Python erstellt."
skills:
  - id: sql
    text: "SQL: Datenaufbereitung und Berichterstattung"
skill_entries:
  sql: [analyst]
goals:
  - id: goal-automation
    text: "Wiederkehrende Reporting-Aufgaben automatisieren."
```

The profile can also contain `education`, `projects`, and `engagement` in the same format as `roles`, and a one-line `availability`. The reserved evidence IDs for the headline and availability are `profile-headline` and `profile-availability`. Entries may contain `links`, a list of `label`/`url` pairs for local display. Put identity and contact information in the separate file below. Check both private files before the first run.

Use `skill_entries` to link a skill's evidence to the specific CV entries where you used it. This lets a role's bullets cite the same documented work without duplicating the fact in the profile.

Use the profile as the source for personal claims. Inline markers record provenance: `[Z]` is a documented fact, `[S]` a self-report, `[D]` a secondary source, and `[I]` an interpretation. Unmarked profile data counts as self-reported, even when `verified: true`. MyApply excludes any fact containing `[O]` (open/unconfirmed) or `[INTERN]` from application model inputs and PDFs. If a single YAML fact mixes public and restricted material, give them separate IDs to use the public part. Secondary-source and interpretive entries can inform qualified writing; they are not copied into fixed CV fields or the skill list as-is. The review rechecks the revised text against the cited IDs. Drafts and `quality.md` retain internal references; PDF rendering removes the annotations.

```yaml
# .private/contact.yaml
name: "Erika Beispiel"
email: "erika@example.com"
links:
  - label: "Portfolio"
    url: "https://example.com/portfolio"
photo: "photo.jpeg"        # file inside .private/; omit for a CV without a photo
```

## Generate an application

```shell
uv run myapply 'https://careers.example.com/jobs/123' --provider openai
```

Cloud is the default mode. Set up your provider's API key as described below, use `--mode codex` with a ChatGPT login, or use `--mode local` for Ollama-only generation.

The CLI shows `strategy.md` and the path to `fit.md`. Approve, open the strategy in `$VISUAL` or `$EDITOR`, or pause. You can edit `strategy.md` manually and approve it later. If a run fails, use `resume` with the same folder to reuse its completed stages.

```shell
uv run myapply resume output/<application-folder> --approve
```

For inaccessible or expired postings, paste the job text when prompted, or provide a UTF-8 file (`--offer-file -` reads from stdin). The URL remains the source reference. The CLI follows relevant employer links from the posting where it finds them; `--company-url` and `--review-url` let you supply public sources such as an employer website or a Kununu profile. Inaccessible supplementary sources are noted and skipped.

```shell
uv run myapply 'https://careers.example.com/jobs/123' \
  --mode local --offer-file posting.txt --company-url 'https://example.com/about'
```

Each folder contains the offer and fit analysis, the approved strategy, `application-draft.json`, `application-review.json`, `lebenslauf.pdf`, and `motivationsschreiben.pdf`. Read `quality.md` before sending. The CV and letter are drafted and reviewed separately using a style guide derived from the Anacision examples. Factual claims still come from the current profile and posting. The CV may include one or two work samples that show broader capabilities, even without a direct keyword match. The letter has a distinct opening, examples, and conclusion, and aims for 300–340 body words on one page. Typst supplies the greeting and sign-off; MyApply checks that each appears once. The CLI defaults to German; `--lang en` uses the English document labels and letter style.

Folders use the company name, such as `output/example-gmbh/`. Further applications to the same company get a numeric suffix. If the posting does not identify the company in its metadata, pass `--company 'Example GmbH'` to name the folder; otherwise it is saved as `output/bewerbung/`.

## Choose a model

| Mode | Routing |
|---|---|
| `cloud` (default) | Ollama shortlists career evidence locally. OpenAI or Anthropic receives that shortlist, job context, and up to two additional work samples for the CV. |
| `codex` | MyApply selects job evidence and CV work samples locally. Codex handles all model calls using your ChatGPT allowance. No Ollama or API key is needed. |
| `local` | All model calls stay on local Ollama. For large profiles, Ollama shortlists evidence for drafting after you approve the strategy. Public source retrieval still uses the web. |
| `fullcloud` | OpenAI or Anthropic handles every generation stage. The provider can receive all verified career evidence. Ollama is not needed once the YAML is ready. |

Set `MYAPPLY_OLLAMA_MODEL` or pass `--ollama-model` to change the local model. For cloud modes, fill in `OPENAI_API_KEY=` or `ANTHROPIC_API_KEY=` in the gitignored `.keys` file at the project root (next to `pyproject.toml`). Leave the unused key empty. The public `myapply.toml` file at the project root sets the default API model for each provider:

```toml
[models]
openai = "gpt-5.4-mini"
anthropic = "claude-haiku-5-5"
```

```shell
uv run myapply 'https://careers.example.com/jobs/123' --mode local
uv run myapply 'https://careers.example.com/jobs/123' --mode fullcloud --provider anthropic
```

To override a configured model, use `--model` or set `MYAPPLY_OPENAI_MODEL` or `MYAPPLY_ANTHROPIC_MODEL`. The command-line flag takes precedence over the environment variable, which takes precedence over the config file. Mode and model are saved per application; start a new application to change them. Keep personal contact data out of profile facts and strategy notes. The separate contact record and photo are only used locally. `.private/`, `.keys`, and `output/` are excluded from Git.

If OpenAI returns HTTP 429, check the error: exhausted quota requires checking API billing and project limits; a temporary rate limit can be retried after waiting. Then resume the saved application. OpenAI API billing is separate from ChatGPT subscriptions.

### Codex with ChatGPT sign-in

MyApply uses the official [Codex CLI](https://developers.openai.com/codex/cli) on your `PATH` or the copy bundled with the ChatGPT macOS app. If you already have the app's CLI and are signed in, you can go straight to `uv run myapply`. Otherwise, install the CLI and sign in with ChatGPT:

```shell
brew install --cask codex
codex login
uv run myapply 'https://careers.example.com/jobs/123' --mode codex
```

Codex receives the public job context and at most 24 eligible profile excerpts for fit and letter writing. The CV stages can also receive up to two locally selected projects, with up to three concrete evidence excerpts each. The separate contact record, photo, and restricted profile entries stay local. The keyword shortlist can miss relevant experience described in different words, so check the fit assessment and strategy before approving. `--model` or `models.codex` in `myapply.toml` can select an eligible Codex model; by default MyApply uses the official CLI's default model. Usage counts toward your ChatGPT plan's Codex allowance.
