---
name: write-changelog-entry
description: Use when writing a Plexus CHANGELOG.md entry or release notes, cutting a release section or folding Unreleased entries into one, or writing the commit message that ends every report of a repo change.
---

# Write a changelog entry and commit message

## Inputs

- `agent-index/operations.md`: "Versioning and release notes"
  (`agent-index/generated/sections/operations.md`).
- `agent-index/conventions.md`: the "Changelog" and "Never commit" rows.
- Files: `CHANGELOG.md`, `RELEASE_NOTES.md`, `netcontrol/version.py`, `VERSION`,
  `tools/check_release_consistency.py`, `.github/workflows/release.yml`.

## Steps

1. A user-visible change adds one bullet at the top of `## Unreleased` in
   `CHANGELOG.md`. A change only to CI, tests, refactors or dependency bumps
   usually gets none; add one when operators notice it. Never edit an existing
   bullet in the same change, since another branch might edit it too:
   `.gitattributes` merges `CHANGELOG.md` with `merge=union`, which keeps both
   versions of a line and reports no conflict.
2. One line per bullet. Use a prefix in use: `- Fixed:`, `- Security:`,
   `- Upgrade guidance:`, `- Docs:`, `- Performance:`, or the area
   (`- Monitoring:`, `- IPAM:`, `- Jobs:`, `- Dashboard:`, `- Settings:`).
3. Write for operators, plain and present tense: what they see now, what it was
   before ("Before, ..."), UI names in bold, the API routes, settings and env
   vars involved, and a `docs/` link when a page covers it.
4. Security fixes: follow `.claude/skills/fix-security-finding/SKILL.md`.
5. Never write commit ids, finding numbers, pointers to private notes or real
   environment data. Use invented names and documentation address ranges.
6. Release (only when the user asks): follow
   `.claude/skills/deploy-and-upgrade/SKILL.md`; `## Unreleased` becomes
   `## X.Y.Z - YYYY-MM-DD`. Commit: `chore(release): version X.Y.Z`. On a tag,
   `release.yml` runs `tools/check_release_consistency.py`: the first
   `## X.Y.Z` heading must equal `_FALLBACK_VERSION` and the tag.
7. When a tag goes on a commit after its section was cut, move the Unreleased
   entries into that section: `docs(changelog): fold unreleased entries into X.Y.Z`.
   After merging a release or fold, reread both sections: the union merge
   can leave a bullet in both or drop a heading's blank line.
8. `RELEASE_NOTES.md` is an older free-form summary that lags `CHANGELOG.md`;
   nothing checks it. Leave it unless the user asks.
9. Commit message for the user, in a code block; never run `git commit`.
   Subject `type(scope): what changed`, lower case, no period, `;` between two
   changes. Types in use: feat, fix, perf, refactor, test, docs, ci, build,
   chore; `fix(security)` for security fixes. Scope is the area (monitoring,
   ui, deploy, ipam). Body: why, or `- ` bullets of what changed, then the
   tests and docs updated. Add a Co-Authored-By trailer only when the
   session's attribution instructions ask for one.

Finish: `python tools/verify.py` (it rebuilds the agent index).
