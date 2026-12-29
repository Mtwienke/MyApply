# Security

Reports are welcome for the current public code: local file handling, posting retrieval, provider boundaries, model input/output handling, rendering and the optional authenticated loopback service. Third-party providers and hosted services operate under their own reporting policies.

Use the repository's [Security tab](https://github.com/Mtwienke/MyApply/security) to report privately if **Report a vulnerability** is available. If it is unavailable, contact the maintainer through their [GitHub profile](https://github.com/Mtwienke) or open an issue asking for a private reporting channel, without including sensitive details.

Include the affected revision, component, expected boundary and observed impact. Use synthetic data for reproduction. Never include API keys, bearer tokens, sheet identifiers, private URLs, profiles, photos, employer correspondence, job databases, generation logs or application PDFs.

Personal records and generated outputs are local files, not encrypted storage. Keep `.private/`, `.keys`, `.env` and `output/` out of shared workspaces and backups intended for publication. External model routes receive posting context and some or all eligible career evidence; the separate contact record is local to rendering. Optional tracker integration sends job metadata to Google Sheets. Review the [application routing guide](docs/applications.md) and [automation boundaries](docs/automation.md) before enabling either.
