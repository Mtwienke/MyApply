# Third-party notices

## Stellenpilot

[Stellenpilot v1.0.0](https://github.com/srvskr1/stellenpilot/tree/987de7a4f7f0fa9727dd54fe4a17387c4fe59bd1), commit 987de7a4f7f0fa9727dd54fe4a17387c4fe59bd1, copyright (c) 2026 Sourav Sarker. The [MIT license](src/myapply/discovery/stellenpilot/LICENSE) is included with the package. The tag, LICENSE, NOTICE.md and pyproject.toml were checked before reuse.

The license covers the software. Job advertisements remain subject to publisher rights and provider-specific API conditions. There is no bundled upstream server, UI, font, account, API key or job corpus.

- `src/myapply/discovery/stellenpilot/text.py` retains strip_html and its regexes from `stellenpilot/text.py`.
- `discovery/boards.py` adapts field mappings from `stellenpilot/sources/{arbeitnow,workingstudentjobs,jobicy,remotive,adzuna,theirstack,arbeitsagentur}.py`. MyApply supplies the record, HTTP transport, validation, budgets and diagnostics, updates Jobicy, and omits the shared BA key, title gates and untrusted pagination destinations.
- `discovery/stellenpilot/watchlist_germany.txt` is an unchanged copy of `stellenpilot/examples/watchlist_germany.txt`. Its historical comments describe upstream behavior. `discovery/employers.py` adapts the six feed parsers and URL patterns in `stellenpilot/sources/watchlist.py` with stricter host checks, pagination and no title gating. `tests/test_discovery_employers.py` retains fixtures and recognition cases from `tests/test_watchlist.py`.
- `tests/stellenpilot_baseline.py` extracts the original keyword scorer, vocabulary and supporting functions from `stellenpilot/score.py` for offline comparison only. The production ranker is independent.
