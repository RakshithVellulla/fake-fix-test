# Fake-Fix Test

A free GitHub Action that audits your repo's recently merged pull requests
for AI-agent **trust debt** — fixes written by Copilot, Claude, Devin, Codex,
or Cursor with no evidence anyone actually confirmed they work.

It never runs a line of your code. It reads PR metadata that's already
public in your repo — commit trailers, file lists, PR descriptions — and
checks for the absence of evidence, not the presence of a bug.

## What it flags

For every AI-agent-authored merged PR, it checks:

- **No test files changed** — the fix shipped with nothing verifying it.
- **Checklist/diff mismatch** — the PR's own contribution checklist says
  "no tests added," but the diff shows tests were added anyway. If the
  metadata contradicts the diff, the metadata can't be trusted as a signal
  — for anyone, including your next static reviewer.
- **A human reviewer visibly guessing** — phrases like *"probably right,"*
  *"I think this is correct,"* *"looks plausible"* in the PR description.
  That's not verification. That's a hope.
- **An unfilled template placeholder** — e.g. `#issue-number-here` still
  sitting in the merged PR body, meaning nobody reviewed the metadata at
  all before hitting merge.

None of this proves a fix is wrong. It proves nobody produced evidence it's
right — which turns out to be the much more common problem.

## Real output

We ran this against [python-poetry/poetry](https://github.com/python-poetry/poetry)
— a mature, actively maintained, 30k-star open source project — on its last
100 merged PRs:

> **10** were written by an AI coding agent (10 Copilot).
> **8 of those 10 (80%)** are missing at least one piece of verification
> evidence: 5 have a checklist that contradicts their own diff, 3 have a
> maintainer visibly hedging in the PR description ("probably right," "I
> think"), 5 still contain an unfilled template placeholder.

Two of the flagged PRs — [#10944](https://github.com/python-poetry/poetry/pull/10944)
and [#10943](https://github.com/python-poetry/poetry/pull/10943) — are real
solver bugs we independently re-verified from scratch by rebuilding the
issue, reproducing the failure, and confirming the fix actually resolves it.
They turned out to be correct. The maintainer's own words in the PR were
*"looks plausible... probably right"* and *"I think this is probably
right."* Being right and having evidence you're right are different things
— this tool finds the gap between them; [Yardstick](https://claude.ai/code/artifact/1aba911c-0808-4471-bea2-f6026e9e387b)
closes it.

## Usage

```yaml
name: Fake-Fix Test
on:
  workflow_dispatch:
  schedule:
    - cron: "0 6 * * 1" # weekly

permissions:
  contents: read
  pull-requests: read

jobs:
  audit:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: <owner>/fake-fix-test@v1
        with:
          pr-limit: "100"        # optional, default 100
          fail-on-findings: "false"  # optional, set true to gate CI on it
```

Results are written to the workflow's job summary and uploaded as a
`fake-fix-test-results.json` artifact. No secrets beyond the workflow's own
default `GITHUB_TOKEN` are required.

## What this does *not* do

It doesn't run your code, your tests, or the agent's fix. It doesn't
reproduce the original bug. It doesn't tell you whether a flagged PR is
actually broken — only that nobody showed their work. Static, zero
execution, by design: **[Yardstick](https://claude.ai/code/artifact/1aba911c-0808-4471-bea2-f6026e9e387b)**
is the product that takes the next step — mining your own closed issues
into a private, contamination-proof benchmark and actually re-running each
agent's fix in an isolated sandbox to prove it.

## How detection works

Agent authorship is detected from `Co-authored-by:` git trailers (the
actual format GitHub Copilot, Claude Code, and others write into commits)
and known agent bot account logins — not guesswork. See
[`scripts/audit.py`](scripts/audit.py); every regex is inline and readable.
