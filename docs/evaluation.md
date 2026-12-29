# What has been evaluated?

| Evidence | What it shows | What it cannot show |
|---|---|---|
| Automated software tests | Synthetic records and mocked transports exercise parsing, budgets, identity, ranking, claim scope, queue recovery and review gates. With Typst installed, tests also compile and inspect PDFs. | Passing tests do not establish that a real applicant wants a particular job. |
| Reproducible labelled benchmark | `tests/benchmark_matching.py` scores 24 author-labelled synthetic postings without a model. At the signed legacy threshold of 20, precision and recall are both 83.3%, nDCG@10 is 0.870, and eligibility matches the labels in 24/24 cases. | This is a small development set, not independent validation or a comparison of enhanced ranking against human judgements. |
| Historical shadow comparison | On a private sample of 100 stored ads, 14 of the legacy top 20 remained in the enhanced top 20; no hard rejection changed. Only two ads supplied a configured activity signal. | The private ledger and search settings are not distributed. Movement, lower coverage and different shortlist sizes are not evidence of better recommendations. |
| Provider observations | The [historical report](discovery-report.md) records bounded live requests and observed schema and pagination behavior. | Point-in-time observations cannot estimate market coverage, current availability or permission for another use. |
| Drafting experiments and manual review | Historical blind preferences for a CV and letter differed. A later one-case local experiment rendered two alternative drafts; its baseline failed fit validation. | No new human ratings were collected for that experiment. Neither keyword coverage nor an automated claim check proves writing quality or factual entailment. |

## Reproduce the public benchmark

```sh
uv sync --locked
uv run --locked python tests/benchmark_matching.py
```

The script prints the baseline keyword scorer and MyApply results, including missed cases and false positives. At this threshold, two relevant roles were missed, including the indirectly described route-planning role. The student sales and HR examples passed. This illustrates why correct eligibility and useful ranking are different questions. Timing is machine-dependent.

## Why keep shadow mode?

Running two assessments on the same vacancies and evidence makes it possible to ask **which decisions changed and why** before switching the operational ranker. It also exposes missing observations: if an advertisement lists only tools, a low activity-coverage score describes the advertisement, not necessarily the job.

`tests/compare_discovery.py` compares a local historical sample; `tests/evaluate_enrichment.py` compares original and enriched inputs on a disposable ledger copy. Both need user-supplied data to answer questions about that history. The [detailed report](discovery-report.md) preserves dates, sample selection and older scoring conventions. No historical vacancy descriptions or applicant records are included in the public demo.
