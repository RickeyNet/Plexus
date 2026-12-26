---
name: work-todo-item
description: Use when asked to pick the next TODO item, work the backlog, do the next item of a TODO.md audit (Performance Audit, UI Spacing & UX Audit, SNMP trap and syslog coverage gaps, Monitoring Parity), or finish, tick or close a TODO.md item.
---

# Work a TODO item

## Inputs

- No `agent-index/generated/`? Run `python tools/build_agent_index.py` first.
- `agent-index/README.md`: "Where to start", "Keeping the index true"
  (`agent-index/generated/sections/agent-index-readme.md`).
- `agent-index/known-issues.md`: the header, "Bugs and parity gaps"
  (`agent-index/generated/sections/known-issues.md`).
- Files: `TODO.md`, `DONE.md`, `CHANGELOG.md`,
  `agent-index/generated/decisions.md`.

## Steps

1. Know the files. `TODO.md` holds the roadmap and the audit backlogs.
   `DONE.md` holds finished items under their original headings.
   `agent-index/known-issues.md` holds bugs, CI gaps and stale docs; a bug
   goes there, not in `TODO.md`.
2. Pick one item; do not ask first. Follow the section's "Suggested order"
   (batches in order), then the tags: **H** before **M** before **L**, small
   effort (S) first, then list order. Skip items that need a user decision,
   an image or deploy change, or another open item. Report the choice after.
3. Check it is still open. Grep the code for the names the item gives, run
   `git log --oneline -S <name>`, and search `DONE.md`. Line numbers in audit
   items drift; find the code by name. Already done: tick it with a note and
   pick the next.
4. Check it still makes sense: its *Why* still holds and
   `agent-index/generated/decisions.md` does not record the opposite choice.
5. Do the change with the matching skill: fix-performance-issue,
   change-existing-ui, add-syslog-rule-or-source,
   add-monitoring-metric-or-alert, add-vendor-integration, add-frontend-page,
   add-api-endpoint, add-db-table-or-query.
6. Scope: one item per change. Small items of one batch or one page may
   share a change, as the UI audit commits do.
7. Record in `TODO.md`: `- [ ]` becomes `- [x]`; keep the item text and add
   `*Done <date>: what changed, measured before and after.*`. Work left over
   goes into the batch's follow-ups item, never dropped.
8. When a page, batch or whole backlog is finished, move it to `DONE.md`
   under its original heading. A new backlog lands alone as
   `docs(todo): add <name> backlog`.
9. A fix of a known-issues entry deletes that entry in the same change. A bug
   found and left unfixed gets an entry.
10. `CHANGELOG.md` only when operators notice; follow the
    write-changelog-entry skill.
11. Report the item done, items skipped and why, and the next item you
    recommend.

Finish: `python tools/verify.py` (it rebuilds the agent index).
