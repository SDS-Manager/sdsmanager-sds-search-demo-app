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
  Draft **and** `present != 'false'`. With no key it shows as **skipped**
  (grey). An empty or unexpected output runs the review, which fails closed.
- Checkout uses `persist-credentials: false` (public repo; the reviewer's
  output is posted verbatim, so it must not be able to read a token).
- "Fetch base branch" and "Post review comment" get `base.ref`, `head.ref` and
  the PR number through `env:` and use them quoted (`git fetch origin --
  "$BASE_REF" "$HEAD_REF"`, `gh pr comment "$PR_NUMBER"`). No `${{ }}` value
  is interpolated into a `run:` script any more.
- Gate: the whole first line must be exactly one of `VERDICT: NONE|LOW|MEDIUM|
  HIGH` (spaces and `\r` allowed). A review that runs still fails on HIGH, on a
  missing review file, and on any other first line.
- Known limit, unchanged: the gate trusts the first-line verdict; a body that
  lists a High under `VERDICT: NONE` passes (follow-up, needs a design change).

A separate job is needed because a job-level `if` cannot read `secrets`.

### Every `${{ }}` in the file (final)

| Line | Value | Where used | Attacker-controlled? |
|---|---|---|---|
| 8 | `pull_request.number \|\| github.ref` | `concurrency.group` | No (number set by GitHub; not a script) |
| 35 | `steps.key.outputs.present` | job output | No (`true`/`false` written by our step) |
| 40 | `secrets.OPENAI_API_KEY` | step `env` | No (secret; never printed) |
| 78 | `pull_request.base.ref` | step `env` | Low: an existing branch of this repo, chosen by the PR author |
| 79 | `pull_request.head.ref` | step `env` | **Yes**: any branch name the PR author picks |
| 87, 134 | `pull_request.number` | step `env` | No (integer set by GitHub) |
| 121 | `secrets.OPENAI_API_KEY` | action input | No |
| 133 | `secrets.GITHUB_TOKEN` | step `env` | No |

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

## Review round 1 (Claude + Codex, 2026-12-19)

- Codex [P1], pre-existing: the gate read only the first word after
  `VERDICT:`, so `VERDICT: MEDIUM or HIGH` passed as MEDIUM. Fixed: the whole
  first line must be exactly one of NONE/LOW/MEDIUM/HIGH (spaces and `\r`
  allowed); anything else hits the existing error branch. Local shell test:
  old parser 9/12 cases right, new 12/12. Side effect (fail-closed): a first
  line like `VERDICT: NONE.` now fails instead of passing.
- Codex [P3]: notice texts now say "available to this run" (fork PRs never get
  secrets; Drafts skip the review even with a key).
- Codex [P2] / Claude [P3], not changed: a skipped job counts as passing for a
  REQUIRED check. `codex-review` is required nowhere in this repo today. If it
  ever becomes required, require `check-key` too, and know that a missing key
  then lets PRs merge without a review.

## Review round 2 (2026-12-19)

- Codex [P2]: `codex-review` now skips only on an explicit `present == 'false'`;
  an empty or unexpected output runs the review, which fails closed.
- Codex [P2], pre-existing: checkout uses `persist-credentials: false`, so the
  reviewer (output posted verbatim on a public PR) cannot read the token.
  Anonymous fetch of this public repo checked with `git ls-remote`.
- Codex [P1], pre-existing, NOT changed: the gate trusts the first-line
  verdict, so a report saying `VERDICT: NONE` with a High in the body passes.
  Behaviour is identical before and after this PR; fixing it means parsing
  the free-text findings, a design change for a follow-up task.

## Review round 3 (2026-12-19, approved extra round)

- Codex [P1], pre-existing: `base.ref` / `head.ref` were interpolated into the
  bash of "Fetch base branch" (template injection). Fixed: passed via `env:`,
  quoted, after `--`. The PR number in "Post review comment" moved to `env:`
  too. Local check: the real refs fetch fine; a value `x$(touch ../PWNED)` is
  passed to git as text ("invalid refspec") and runs nothing.
- Codex [P1], pre-existing, header vs body verdict: left open on purpose.

## Test plan

- The PR's own workflow run is the test. On this (Draft) PR: `check-key` runs,
  outputs `present=false`, shows the notice; `codex-review` is skipped.
- With a key (after a human adds it): `check-key` reports configured,
  `codex-review` runs exactly as before.
- PR #119 targets `main`, which only gets this file with the next release
  (develop → rc → main). Until then it stays red there; it is not a required check.
