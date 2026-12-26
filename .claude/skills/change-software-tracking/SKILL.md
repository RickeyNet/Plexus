---
name: change-software-tracking
description: Use when changing Software Versions, version parsing or history, advisory feeds or matching, CVE enrichment, software alerts, tracker settings, or end-of-life entries and lifecycle status.
---

# Change software tracking, advisories or lifecycle

## Inputs

- No `agent-index/generated/`? Run `python tools/build_agent_index.py` first.
- `agent-index/backend/integrations.md`: "Software tracking" and the vendor parity checklist.
- `agent-index/generated/feature-lookup.md`: representative Software workflows with hooks and tests.
- Rules: `netcontrol/integrations/CLAUDE.md`, `netcontrol/routes/CLAUDE.md`, `routes/db/CLAUDE.md`, `netcontrol/static/frontend/CLAUDE.md`.

## Steps

1. Trace the change to its source. `collect_software_entries` in `netcontrol/routes/software.py` combines inventory and saved snapshots; reuse `classify_host`, `snapshot_devices` and `compare_versions` from `netcontrol/integrations/software/versions.py`. Keep platform keys and stable device keys consistent so history is not split.
2. Advisory matching is `advisory_applies` / `find_advisory_matches`. Reuse the existing platform, product and version-constraint rules; test an affected version and one just outside the range. Let `refresh_software` evaluate and notify through the software alert path, not monitoring alerts.
3. Keep source-specific inputs separate: Cisco PSIRT in `netcontrol/integrations/software/psirt.py`, GitHub in `netcontrol/routes/software_ghsa.py`, NVD and KEV enrichment in `netcontrol/integrations/software/cve_enrichment.py`. Follow `add-vendor-integration` for vendor collection changes; update `docs/vendor-monitoring-coverage.md` when coverage changes.
4. Lifecycle is separate from vulnerability matching: reuse `evaluate` and `series_of` in `netcontrol/integrations/software/lifecycle.py`, with entries served by `netcontrol/routes/software_eol.py`. Check source evidence, unknown dates, and threshold boundaries instead of inferring a supported state from missing evidence.
5. For settings and alerts, keep writes and secrets gated on the server. Test the scope of the overview and history and verify no credential values appear in responses. For UI use `src/api/software.ts` and `src/api/softwareEol.ts`; invalidate the relevant query when writes change the overview.
6. Pick `tests/test_software.py`, `tests/test_cve_enrichment.py`, `tests/test_software_lifecycle.py` or the covering vendor sample tests. Hardware contracts on the Lifecycle tab are separate. For UI choose the related tests under `src/pages/Software/`. Update `docs/software-versions.md` when operator behavior changes.

Finish: `python tools/verify.py --strict` on the files in scope.
