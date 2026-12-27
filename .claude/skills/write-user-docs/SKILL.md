---
name: write-user-docs
description: Use when writing or updating a Plexus user guide in docs/ - a new feature guide, a changed behaviour, setting, env var or API route, a PageHelp guide anchor, or a page that must reach the GitHub wiki and the in-app Help.
---

# Write or update a user guide

## Inputs

- No `agent-index/generated/`? Run `python tools/build_agent_index.py` first.
- `agent-index/operations.md`: "`scripts/` and `tools/`", "Outside consumers"
  (`agent-index/generated/sections/operations.md`).
- `agent-index/conventions.md`: the "Changelog" and "Vendor parity" rows.
- Files: `netcontrol/docs_catalog.py`, `netcontrol/routes/help_docs.py`,
  `tools/build_wiki.py`, `wiki/Home.md`, `.github/workflows/wiki.yml`,
  `tests/test_help_docs.py`, `tests/test_build_wiki.py`.
- Style samples: `docs/config-backups-and-drift.md`, `docs/ipam.md`.

## Steps

1. A change needs a doc edit when operators see it: new or changed
   behaviour, a setting, an env var, an API route. Feature docs change with
   the feature, in the same change.
2. Grep `docs/` for the topic first; extend the page that owns it. A new
   page only for a new area. Deploy and install docs live in `deploy/`.
3. Shape: `# Title`, a short intro of what it is, then "Where it is and what
   you need" (**bold** UI names, paths like **Assets > IPAM**, the feature
   needed), tables of options, "Who can do what" (action and permission),
   and "API" (a fenced block of `METHOD /api/...` lines, link to
   `docs/api-reference.md`).
4. Plain present tense. State limits and gaps plainly (a "Limits" section).
   No screenshots. Examples use invented names, `192.0.2.0/24`,
   `example.com`.
5. Links: relative to the doc, with GitHub heading anchors, as in
   (meraki-topology.md#ipam). Help and the wiki rewrite them; a missing file
   fails the wiki check, a missing anchor fails `tests/test_help_docs.py`.
6. New page: add `(Page-Name, docs/<file>.md)` to its section in `PAGES`
   in `netcontrol/docs_catalog.py`; the wiki sidebar and Help index follow.
   A doc not for readers goes in `NOT_PUBLISHED`. Link it from `wiki/Home.md`
   when it is a start point. `.dockerignore` must not exclude it.
7. Anchors: `PageHelp` and `GuideLink` (`guide="Page-Name#heading"`) and the
   other guides link to headings. Before renaming a heading, grep `docs/`,
   `deploy/`, `README.md` and `netcontrol/static/frontend/src` for its anchor and words
   (skip `node_modules/` and `dist/`) and update every link.
   Keep a published page name: outside links use it (`agent-index/operations.md`,
   "Outside consumers").
8. Monitoring, SLA, software or integration work also keeps
   `docs/vendor-monitoring-coverage.md` true.
9. Add a `- Docs:` or area bullet per the write-changelog-entry skill.
10. Check: `python tools/build_wiki.py --check`, then `pytest
    tests/test_build_wiki.py tests/test_help_docs.py`. The wiki workflow
    publishes on push to main.

Finish: `python tools/verify.py` (it rebuilds the agent index).
