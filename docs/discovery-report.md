# Discovery implementation and evaluation

## Baseline and integration plan

The clean starting point is MyApply 954fe2b. All 38 existing unittest cases passed with Python 3.13 and Typst. The CLI and automated worker share the application planner, evidence selection, separate CV and letter revision passes, blind prose comparison, keyword checks and Typst renderer. The existing posting reader pins public DNS destinations. The authenticated loopback service owns application state, daily drafting limits and the leased n8n tracker updates. A private offline experiment already has development and holdout cases and separate blind CV and letter reviews.

[Stellenpilot v1.0.0](https://github.com/srvskr1/stellenpilot/tree/987de7a4f7f0fa9727dd54fe4a17387c4fe59bd1) resolves to 987de7a4f7f0fa9727dd54fe4a17387c4fe59bd1 in the upstream tag checkout. Its Python package uses a threaded fetch pipeline, SQLite, a local dashboard, keyword or model scoring, and DOCX generation. Its first-source deduplication can discard provenance. Its all-words title rules can miss relevant work. Its HTTP helper can include server response bodies in errors. Its evaluation module supports human labels and top-k comparisons.

1. Reuse the MIT-licensed feed mappings and employer list with bounded requests and per-source outcomes. Keep private candidate data outside requests.
2. Plan independent multilingual queries with breadth-first pagination, configurable budgets and persistent rotation.
3. Persist vacancy identities, sources, changes and verification evidence alongside the queue in a separate private SQLite file. Unreviewed search hits must never become queue rows in automatic mode.
4. Evaluate constraints separately from evidence-backed skills and preferences. Compare against the pinned keyword scorer on synthetic labeled ads.
5. Offer local review, scheduled runs and explicit verified handoff via the existing service. Preserve Sheets, manual intake and generation defaults.
6. Isolate drafting experiments from production. Record test evidence, operating limits and remaining work.

## Implemented architecture

The [operating guide](discovery.md) covers configuration and API conditions. The [third-party notice](../THIRD_PARTY_NOTICES.md) records upstream paths and changes. The shipped code retains the HTML normalizer, imports the employer list unchanged, adapts seven board mappings, six feed parsers, URL recognition and feed fixture tests, and extracts the original keyword scorer solely for measurement.

MyApply implements the provider contract, bounded httpx requests, retries, rate handling, strict credentials, fair query rotation, scheduling, normalization, evidence checks, database, matching, CLI and HTML export. No new runtime dependency is needed. Provider groups run concurrently with a single ledger writer. The normalized record keeps source IDs and URLs, descriptions, structured metadata when supplied and timestamps. Changes retain versions. Provider ID, canonical link, recruitment ID and corroborated title, company, location, employment and description shingles support identity. Ambiguous matches can stay separate. Matching and verification remain independent.

Deterministic requirements retain ad text, modality, source and uncertainty. Optional model findings require literal quotes and remain advisory. The eligibility gate precedes ranking. No AI query generation is needed for the current plan. Feedback is available by provider without fitting a model to sparse ratings. Only user-approved handoff reaches the authenticated queue. Existing job intake, queue limits, application status projection and rendering remain in place.

## Signed scoring update, 20 December 2026

Discovery now uses [signed points and evidence coverage](discovery.md#reading-the-score) with an optional hard commute limit. The earlier evaluation below describes the previous weighted mean and its threshold of 55. Cached assessments are versioned separately.

The same 24 synthetic cases and search terms at the new default threshold of 20 gave 83.3% precision and recall, P@5 100%, P@10 80%, nDCG@10 0.870 and 24/24 correct eligibility classifications. The generic benchmark search has no explicit negative subject terms. It admitted the student sales and HR examples and missed the indirect route-planning role and the mixed full-time/part-time simulation role. The new employment preference favors explicit student work more strongly than the original relevance labels do. Treat these results as a trade-off on this small development set. Use `interest_points` for subject preferences and inspect the shortlist against actual constraints before tuning.

### Workingstudentjobs coverage, 20 December 2026

The original cutoff on when the board first saw a job omitted older active postings. The broad national query also reached its page limit. The [updated search](discovery.md#workingstudentjobsde) walks remote and configured local listings across all fields on every due run. An API check returned 114 remote working-student listings, including 79 first seen before the earlier search window. Two consecutive runs used four requests each: one remote page, one city directory and two local pages. Both finished without errors or pending pages and the second added no new IDs. Distinct board IDs can describe the same role in multiple cities. These counts describe the selected API filters; employer availability and market-wide recall remain unknown.

All 90 tests passed. Regression cases cover pagination after a limited run, inactive towns, city batches, hours and degree alternatives, transferable experience, conflicting coordinates and complete HTML exports. The synthetic benchmark above was unchanged.

## Reproduction and evidence, 17 December 2026

Run from the checkout with Python 3.13 after `uv sync --locked`.

```sh
uv run --locked python -m unittest discover -s tests
uv run --locked python tests/benchmark_matching.py
```

All 71 tests passed, including the original 38, with real Typst available. The existing Starlette TestClient emitted an httpx deprecation warning. The discovery suite uses synthetic records, mock HTTP transports and a local FastAPI test service with its workers disabled for approval. Automated checks cover missing keys, credits, retries, malformed responses, pagination, fair rotation, hostile URLs/XML/HTML, deduplication, versions, feed completeness, verification, bilingual requirements, cache invalidation, feedback, claim scope and the worker's pre-draft gate. No production service, Google Sheets or n8n execution was triggered. No scheduler was installed.

### Public live checks

These are observations from individual requests. Provider reachability, employer activity and market coverage cannot be inferred beyond the observed responses. No credentials or private candidate facts were supplied to the boards.

| Source | Live observation |
|---|---|
| Arbeitnow | Page one normalized 300 listings. A separate two-page CLI run retrieved 600, 600 unique and new to the empty ledger, with zero observed duplicates. Further pages remained. |
| Workingstudentjobs.de | Schema check succeeded. Page one normalized 300 records and had continuation. A separate local plus national CLI run normalized 609 records across three pages. |
| Jobicy | HTTP 200 on the current public endpoint, one-record schema inspected. |
| Remotive | HTTP 200 and job schema inspected. |
| Greenhouse, Lever, Ashby, Personio | Public tenant feeds parsed 17, 23, 6 and 77 records respectively. |
| SmartRecruiters | Parsed 100 from the first page. Explicitly limited, so absence cannot imply closure. |
| Workable | Widget mapping exercised with a mock record only. Public access for a current tenant remains unverified. |
| Adzuna, TheirStack | Credentials required. No live paid or account calls. |
| Bundesagentur für Arbeit | Requires authorized access in MyApply. Community documentation alone was insufficient to establish permission. No live request. |

The two-page run used one query, two HTTP requests, 2.91 seconds for retrieval and 9.36 seconds overall. Arbeitnow contributed all 600 distinct jobs in that run. The initial matching pass put 184 over the review threshold. Of those, 156 had unclear or incompatible employment evidence. No employer opening was verified by that aggregator run. This prompted a change to prioritize demonstrated compatibility before score. A separate live Personio page failed the default public destination check. With the existing proxy-range DNS fallback, the page returned 404 despite feed membership. It was treated as possibly closed. One live Lever posting verified through a matching title and enabled application control. This is a sample of two employer pages, not an estimate of verification reliability.

The second CLI run used two Workingstudentjobs queries and three requests. It took 3.82 seconds to fetch and 4.66 seconds overall. The ledger identified 609 additional vacancies with a median listing age of 21.8 hours among parseable dates. It detected no duplicates, which can also reflect missed cross-source matches. Of those records, 182 reached the automated review threshold and none had employer verification. The national traversal remained limited. No market size or human relevance estimate follows from these counts.

### Matching benchmark

The 24 manually labeled synthetic cases contain 12 relevant roles, graded from zero to three. Both implementations saw the same text and skill list. The original scorer uses its default cutoff of 70 and is also shown at 55. MyApply uses 55 and the profile constraints, with uncertain cases included. Top-k metrics rank all cases with hard failures last for MyApply. nDCG uses graded gain. False acceptance is the fraction of negative examples selected. False rejection is the fraction of positive examples missed.

| Method | Precision | Recall | P@5 | P@10 | nDCG@10 | False rejection | False acceptance |
|---|---:|---:|---:|---:|---:|---:|---:|
| Stellenpilot keyword, 70 | 33.3% | 16.7% | 20% | 40% | 0.423 | 83.3% | 33.3% |
| Stellenpilot keyword, 55 | 41.7% | 41.7% | 20% | 40% | 0.423 | 58.3% | 58.3% |
| MyApply, 55 | 91.7% | 91.7% | 100% | 100% | 0.935 | 8.3% | 8.3% |

MyApply classified eligibility correctly for 24/24 examples, including all uncertain cases with no extra uncertain predictions. It missed an indirect route-planning role and elevated an HR role with strong tool overlap. The original keyword pass took 1.52 ms and the new assessment 5.99 ms in one run, excluding startup. Both used zero model calls. This small, author-labeled development set exercises the rules. It provides no independent evidence of real-world recall or superiority over an LLM. No market recall or live relevance labels were measured.

### Application generation and claim review

Stellenpilot's tailor.py selects, reorders or drops existing bullets, counts keyword overlap, retries unsupported letters and falls back to templates. Its profile-wide number and tool checks can mix contexts. MyApply retains the existing planning, motto, exact PDF keyword checks, editorial comparisons and layout. The added claim-review.json links final fields to cited IDs and highlights potential unsupported scope, dates, duration, skills, credentials, languages, research and responsibility. The quality report flags review needs. This lexical triage cannot prove entailment. It can miss a paraphrase or a number used for another purpose. An unchanged reusable CV is outside the generated-claim audit.

Previous blind preferences favored the historical CV and direct letter independently. The preferred letter had weaker literal keyword coverage. Earlier reviews repeatedly identified openings, repetition and concrete examples. These findings motivated separate document ratings and a repetition measure. Existing approved references are calibration examples around 4.5/5. No private reference text, manifest, review notes or personal search settings belong in Git.

```sh
uv run --locked python -m myapply.experiments --model qwen3:8b --development 0
```

This optional local harness runs outside the queue. Without a private development corpus omit `--development` for a no-example control. The default case uses examples/profile.yaml, contact.yaml and job-offer.txt. For another case pass `--case DIRECTORY --title TITLE --company COMPANY --lang de --targets TERM ...`. Keep evaluation inputs separate from style examples. The style reader only selects development entries from the existing private manifest. Never use a target as its own example. The local run used the synthetic case, one development opening for the direct strategy, and no holdout example. All six private holdouts remain reserved.

| Strategy | Completion | Seconds | Ollama responses | Input / output tokens | PDF exact targets, CV / letter | Repeated four-word spans, CV / letter |
|---|---|---:|---:|---:|---|---|
| A, current pipeline | Failed fit validation after offer extraction | 81.47 | 3 | 6941 / 1730 | unavailable | unavailable |
| B, reordered evidence plus letter | Both PDFs, one page each | 44.22 | 2 | 2877 / 1042 | 3/3 and 3/3 | 0 and 27 |
| C, direct selected facts and style | Both PDFs, one page each | 35.61 | 1 | 2009 / 784 | 3/3 and 3/3 | 6 and 1 |

The harness returns nonzero if any strategy fails. Counts use Ollama response usage, with no paid API spend. The initial guard erroneously matched the verb “led” within longer words twice in B. Word boundaries fixed this and a repeat audit found no automated flags for B or C. Zero flags do not establish factual accuracy. Output includes a local report, evidence checks, randomly lettered PDFs, a separate answer key and a ratings sheet. Have a human judge CV and letter separately on accuracy, relevance, naturalness, writing, specificity, persuasion and document requirements before opening the key. No new human ratings were collected. A failed baseline and one synthetic case cannot support adopting either alternative. Production routing and drafting prompts are unchanged.

## Limits and next steps

- Confirm provider permissions and live schemas with authorized accounts, especially BA and Workable. Recruitee, softgarden and Teamtailor were deferred pending access and employer demand. Some feeds lack descriptions, dates, locations or working hours. No JavaScript, login flows or bot challenges are automated.
- Results are incremental by local identity, freshness and query rotation. Repeated broad feeds may re-download older jobs. Request/credit counters cover completed local runs. They cannot control other clients or recover charges from an interrupted request. Cached normalized data and changes remain private until removed. Configure retention according to the sources used.
- Country vocabulary, seniority, language, hour and start-date interpretation are heuristic. Skills depend on explicit terminology and evidence categories. A literal title check can miss translated pages. Some ATS redirects, browser-only controls and employer sites require manual review. Stale source copies and cross-provider entity resolution need ongoing scrutiny.
- Collect a separate labeled sample across providers and difficult negative cases. Measure save/dismiss decisions and incremental provider contribution before tuning. Evaluate semantic review's incremental value and spending independently. Preserve the six drafting holdouts until a stable local or approved model completes the baseline and blind development ratings justify further comparison.

## Offline competency-ranking comparison

On 2026-12-23 the saved ledger was evaluated in SQLite read-only mode. The
100-ad sample included 40 records from the most recent student-board inventory
and 60 drawn round-robin across source groups, ordered by stable discovery ID.
This intentionally includes low-ranked and rejected jobs: legacy classified
17 eligible, 32 uncertain and 51 ineligible. It is a calibration sample, not
a labeled accuracy evaluation or an estimate of all available jobs.

| Metric | Legacy | Enhanced |
|---|---:|---:|
| Score range | −86 to 67 | −31 to 29.3 |
| Median score | 1 | −0.5 |
| Mean score | −3.81 | 0.29 |
| Mean evidence coverage | 66.49% | 22.99% |
| Passed scoring/eligibility shortlist checks | 36 | 11 |
| Uncached time (100 ads, including candidate indexing) | ~0.8 s | ~1.1 s |

Fourteen of the top 20 stayed in the top 20. No hard rejection changed.
The largest rise (+38 places, product design) and fall (−27, senior full-stack
development) were **within the ineligible group**; neither became a lead.
A QA evaluation listing rose 24 places on location and conditions without
establishing attractive duties. A public-sector consulting student role fell
23 places: its board supplied skill tags rather than responsibilities.
These are candidates for false positives and false negatives respectively.
Only 2 ads had a configured activity signal, 6 had a development signal, and
42 mentioned a recognized competency. An ad with no observed activity is not
evidence of an unattractive job. A mostly empty dimension should not be used
to justify a confident recommendation.

The [comparison command](discovery.md#compare-competency-activity-and-career-development-fit)
returns exact IDs entering/leaving the top 20 and the largest moves. On the
existing 24-ad labeled benchmark, legacy precision and recall were both 0.833,
eligibility accuracy 1.0 and NDCG@10 0.870. Ten additional synthetic scenarios
check direction of preference, repetition, evidence gaps and hard rejection;
neither synthetic tests nor changed rankings establish higher real-world accuracy.
