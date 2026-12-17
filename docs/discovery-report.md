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
