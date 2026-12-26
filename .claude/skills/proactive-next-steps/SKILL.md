---
name: proactive-next-steps
description: Use at the end of every task, before the final report - a feature, fix, refactor, docs or index pass, an audit or a question answered - to close with ranked next steps the user can accept in one word.
---

# Proactive: end every report with next steps

The user wants to prompt less. Each final report ends with the follow-up work
the task exposed, so the next turn can be "do B" or "yes" instead of a new
brief. Never start the work yourself unless it is part of the current task.

Steps are lettered, never numbered, so they cannot clash with a numbered
list in the report.

## Find candidates (no extra tool calls needed for most)

Look back over what you just did and saw:

1. **Left undone**: a gate that could not run here (say which CI job), a test
   gap, a step skipped, a `TODO` or `known-issues.md` entry you added.
2. **Same pattern elsewhere**: duplication, the same bug or stale doc in a
   sibling file, a helper worth extracting (the CLAUDE.md reuse rule).
3. **Docs and index drift**: a guide, folder `CLAUDE.md`, skill or user doc
   in `docs/` the change makes wrong; a missing skill for a task you just
   did by hand.
4. **Natural next step**: the next `TODO.md` item in the same audit, the
   vendor parity gap (`docs/vendor-monitoring-coverage.md`) next to the one
   you closed, the UI for a new endpoint, the commit (the commit-staging
   skill when several batches sit unstaged).
5. **Risk you noticed**: a slow query, a missing permission check, a flaky
   test. Security items go to the private folder per memory, not the report.

Drop anything speculative, cosmetic or already tracked in
`agent-index/known-issues.md` or `agent-index/generated/decisions.md`
(missing? `python tools/build_agent_index.py`).

## Write the section

Put it after the summary and before the commit message block:

```
**Next (say the letter):**
- **A.** commit staging - stage this work in batches (commit-staging skill)
- **B.** <verb-first action> - <why, one clause> (<size: small | worker>)
- **C.** ...
- **D.** ...
```

- Keep the bullet and bold letter: bare `A.` lines merge into one paragraph.
- Item A is always `commit staging` when the tree has uncommitted work.
  Saying "A" is the same as typing the trigger phrase.
- Items B-D: exactly 3 suggestions tied to the work just done (its area,
  files, skill), ranked by value; B is your recommendation. Fewer only
  when nothing real is left; never pad with generic ideas.
- Each is concrete enough to act on with no questions: files, skill, scope.
- "worker" marks work that goes to an Opus worker (delegate-to-workers).

A Stop hook (`.claude/hooks/require-next-steps.js`) sends a turn that
changed files back when its report has no `**Next` section.

## When the user answers

"A" runs commit-staging. "B", "do C", "yes" (means B), "all" (B-D), in
either case: treat it as a full brief and start with no clarifying round.
Apply the matching skill as usual. A bare number refers to the report's
numbered list, not to these steps.
