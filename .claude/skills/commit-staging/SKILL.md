---
name: commit-staging
description: Use when the user says "commit staging" (split the unstaged work into commits, one batch at a time) or "next" during such a run (stage the following batch). Stages only; the user commits.
---

# Commit staging: one batch at a time

The user commits. You stage one batch of related work, hand over its commit
message, and wait for "next". Never run `git commit`, `git push`, `git stash`,
`git reset --hard` or `git checkout -- <file>`, and never change a working file.

## "commit staging": plan

1. Survey: `git status --porcelain`, `git diff --stat`, untracked files
   (`git ls-files --others --exclude-standard`), and read the diffs. Something
   already staged: show it and ask whether it is batch 1.
2. Group into batches, one change each (a feature, a fix, a refactor, a docs
   pass). The `CHANGELOG.md` bullets and file names are good clues. A file
   whose hunks serve two batches is split between them.
3. Order so each commit stands alone: a migration or shared helper before its
   users, a renamed symbol with all its callers. `agent-index/generated/` goes
   with the batch whose files it maps, or with the last batch.
4. Leave out, and list: secrets (.env files, credentials, settings.local.json),
   scratch and build output, real environment data.
5. Write the plan (batch, files, split files) to a file in your scratchpad, show
   it as a numbered list, then stage batch 1.

## Stage a batch

1. Whole files: `git add -- <paths>` (`git add -A -- <path>` for a deletion).
2. Part of a file: write a patch of its hunks with full context
   (`git diff -- <file>`, keep the hunks you want) and `git apply --cached`.
   Never `git apply --unidiff-zero`. Hunks that touch each other: build the
   blob from `git show HEAD:<file>` plus this batch's edits, store it with
   `git hash-object -w --no-filters`, then
   `git update-index --cacheinfo 100644,<sha>,<file>`.
3. Check: `git diff --cached --stat` holds only this batch; each staged Python
   file parses from `git show :<file>`; a staged new import exists in the
   index; `git diff --cached` has no live data. Fix the index, not the tree.
4. Report: batch n of N, its files (split ones marked), what stays unstaged,
   and the commit message in a code block (the write-changelog-entry skill).
   Then stop.

## "next"

1. Index not empty: the user has not committed. Say so and stop.
2. Check `git log -1`. Survey again: other sessions edit this tree, so
   update the plan for new or changed files.
3. Stage the next batch as above. "skip" moves on, "merge" joins two batches,
   "redo" restages. After the last batch, list what was left unstaged and why.
