---
name: commit-staging
description: Use when the user says "commit staging" (split the unstaged work into commits, one batch at a time) or "next" during such a run (stage the following batch). Stages only; the user commits.
---

# Commit staging: one batch at a time

The user commits. You stage one batch of related work, hand over its commit
message, and wait for "next". Never run `git commit`, `git push`, `git stash`,
`git reset --hard` or `git checkout -- <file>`, and never change a working file.
`tools/stage.py` writes only the index (`--help` on each command).

## "commit staging": plan

1. `python tools/stage.py survey --symbols`: changed files by mtime and
   folder with +/- lines, hunks and what changed (defs, exports, headings:
   `~changed +added -removed`), and the new `CHANGELOG.md` bullets.
   Something already staged: ask whether it is batch 1. A file changed in the
   last 5 minutes: another session may be working; ask before taking it.
2. Group into batches, one change each (a feature, a fix, a refactor, a docs
   pass) from names, bullets and paths; open a full diff only where a file's
   batch is unclear. A file whose hunks serve two batches is split
   (`python tools/stage.py hunks <file>` numbers them).
3. Order so each commit stands alone: a migration or shared helper before its
   users, a renamed symbol with all its callers.
4. Leave out, and list: secrets (the tool refuses them), scratch and build
   output, real environment data.
5. Write the plan (batch, files, split files, bullets) to your scratchpad,
   show it as a numbered list, then stage batch 1.

## Stage a batch

1. `python tools/stage.py batch <paths> --hunks-from <file>:1,3 --changelog <prefix>`
   stages whole files, the chosen hunks (a SPEC of `/regex` or `!regex` works
   too), only the chosen new bullets, rebuilds `agent-index/generated/` from
   the staged tree and stages its changes, then runs `verify`. The parts run
   alone: `add`, `add-hunks`, `changelog`, `index-sync`, `verify`.
   Pick bullets by text prefix (`"- Fixed: the IP"`), not number: each
   commit renumbers them. Check `git diff --cached CHANGELOG.md`.
2. `verify` checks the staged tree on its own: the index builder `--check`,
   `tools/check_rules.py`, each staged Python file parses, ruff, staged
   imports resolve. It warns on private IPs and home paths and lists what
   stays unstaged. Fix a failure in the index (restage), never in the tree.
3. Never hand-build a patch (`git apply --unidiff-zero`) or run the index
   builder in the tree: it maps unstaged work.
4. Report: batch n of N, its files (split ones marked), what stays unstaged,
   and the commit message in a code block (the write-changelog-entry skill).
   Then stop.

## "next"

1. Index not empty: the user has not committed. Say so and stop.
2. Check `git log -1`, then `survey` again (other sessions edit this tree)
   and update the plan.
3. Stage the next batch as above. "skip" moves on, "merge" joins two batches,
   "redo" restages. After the last batch, list what was left unstaged and why.
