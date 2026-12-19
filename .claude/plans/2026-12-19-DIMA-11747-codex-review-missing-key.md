# Plan: Codex review check skips cleanly when no OpenAI key is configured

Task: DIMA-11747 (https://work.sdsmanager.com/task/DIMA-11747)
Date: 2026-12-19 · Author: Claude (AI), for Erlend

## Goal

The `codex-review` check is red on every PR ("Codex produced no review file").
Cause: this repo is **public**. The org secret `OPENAI_API_KEY` is visible to
private repos only, and the repo has no secret of its own, so the key is empty.
The check should say "no key configured, review not run" instead of failing,
without ever making a real failed review look green.

## Design

`.github/workflows/codex-review.yml`:

- New job `check-key` tests that `secrets.OPENAI_API_KEY` is non-empty (never
  prints it), sets output `present`, and writes a `::notice::` when it is empty.
  It also runs on Drafts, so the notice shows early.
- Job `codex-review` now `needs: check-key` and runs only when the PR is not a
  Draft **and** `present == 'true'`. With no key it shows as **skipped** (grey).
- Everything inside `codex-review` is unchanged. A review that runs still fails
  on a HIGH verdict, on a missing review file, and on an unparsable verdict.

A separate job is needed because a job-level `if` cannot read `secrets`.

## Decisions taken by default

| Option | Why not chosen |
|---|---|
| (a) Delete the job and rely on the eb-studio reviewer (as sdsadmin #4201 did) | The studio reviewer does not cover this repo: on 2026-12-02 the owner chose to leave this public repo out. Deleting the job would remove the review with nothing in its place. A human has to add the repo to the studio first. |
| Make the Codex step `continue-on-error` / let the gate pass on a missing file | Would turn a review that started and failed into green. Rejected. |
| Skip only the Codex step inside the same job | The job would end green ("success"), which looks like a passing review. A skipped job is honest. |
| Add the secret | Not possible from code; settings job for a repo admin. |

## What a human must still do

One of:
1. Add the repository secret `OPENAI_API_KEY` (Settings, Secrets and variables, Actions). The review then runs again with no code change.
2. Or add this repo to the eb-studio reviewer, then delete `codex-review.yml` in a follow-up PR.

The check is not required on `main`, `develop` or `rc` (no status checks in the
ruleset), so no ruleset change is needed.

## Test plan

- The PR's own workflow run is the test. On this (Draft) PR: `check-key` runs,
  outputs `present=false`, shows the notice; `codex-review` is skipped.
- With a key (after a human adds it): `check-key` reports configured,
  `codex-review` runs exactly as before.
- PR #119 targets `main`, which only gets this file with the next release
  (develop → rc → main). Until then it stays red there; it is not a required check.
