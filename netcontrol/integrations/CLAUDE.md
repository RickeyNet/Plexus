# Vendor integrations: rules for this folder

Guide: `agent-index/backend/integrations.md`. Steps: the `add-vendor-integration`
skill. Full standard: "Vendor Monitoring Parity Standard" in `AGENTS.md`;
per-vendor state: `docs/vendor-monitoring-coverage.md`.

- **One bar for every vendor.** Availability/SLA and software/CVE monitoring
  cover every supported vendor the same way; Cisco, Cato, AWS and Azure are the
  priority set, and a gap there is a bug.
- **Server-side, persisted, alerting.** SLA targets are evaluated on the server
  into `monitoring_alerts` and notification channels, never only in the browser.
  Availability state and rollups outlive raw-poll retention, so a 365-day SLA
  window is real. Every platform with a version has an advisory source or a
  documented gap.
- **Same-change updates.** Adding or changing a vendor updates, together: the
  status extractor (vendor words to up/down/degraded/unknown), the version
  classifier, the advisory source or documented gap, tests built from the
  vendor's `sample.py` (no SDK, no network), the per-vendor doc, and the
  coverage matrix. A matrix row never claims coverage the code lacks.
- **`sample.py` holds invented data only:** made-up names and documentation IP
  ranges, never anything read from a live tenant or account.
- **Review question:** does this vendor's data reach availability, SLA
  evaluation, version tracking and advisories the way Cisco's does? If not, say
  so in the summary.
