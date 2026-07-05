#!/usr/bin/env python3
"""Fake-Fix Test: audits a repo's merged PRs for AI-agent "trust debt".

Static, read-only, zero code execution. Uses only the GitHub REST API via
the repo's own GITHUB_TOKEN. Every signal below is independently checkable
by a human reading the PR -- nothing here is a black box.

For each recent merged PR:
  - is it AI-agent-authored (Copilot / Claude / Devin / Codex / Cursor
    co-author trailer, or a known agent bot account)?
  - does it claim to close/fix/resolve an issue?
  - did it actually change any test files?
  - does its own contribution-checklist claim to have added tests, and does
    that claim match reality?
  - does the PR description contain hedging language from a human reviewer
    ("probably right", "looks plausible", "I think") -- i.e. the reviewer
    is guessing, not verifying?
  - does the PR body still contain an unfilled template placeholder (e.g.
    "#issue-number-here"), suggesting nobody actually reviewed the metadata?

trust_debt = agent-authored AND at least one of:
  no test files changed / checklist-vs-diff mismatch / hedging language /
  unfilled template placeholder

This never claims to prove a fix is wrong -- only that nobody produced
evidence it's right. That's what a full Yardstick run does; this tool is
the free, static first pass.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

API = "https://api.github.com"

AGENT_TRAILER_PATTERNS = {
    "Copilot": r"co-authored-by:\s*copilot\b",
    "Claude": r"co-authored-by:\s*claude\b",
    "Devin": r"co-authored-by:\s*devin\b",
    "Codex": r"co-authored-by:\s*(codex|openai)\b",
    "Cursor": r"co-authored-by:\s*cursor\b",
}
AGENT_LOGIN_PATTERNS = {
    "Copilot": r"copilot",
    "Devin": r"devin-ai",
    "Claude": r"claude",
    "Codex": r"codex",
    "Cursor": r"cursor",
}
ISSUE_LINK_RE = re.compile(r"\b(close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s*#(\d+)", re.I)
CHECKLIST_TESTS_RE = re.compile(r"-\s*\[( |x|X)\]\s*Added\s*\*\*tests\*\*\s*for changed code", re.I)
HEDGE_RE = re.compile(
    r"\b(probably|likely|looks (right|plausible|correct)|i think|seems to|"
    r"should (work|be)|hopefully|not (100%|totally|fully|entirely) sure|"
    r"i believe|might be)\b", re.I,
)
PLACEHOLDER_RE = re.compile(r"#issue-number-here|\[fill in\]|todo:\s*fill", re.I)
SOURCERY_RE = re.compile(r"summary by sourcery", re.I)
TEST_FILE_RE = re.compile(r"(^|/)(test_|tests?/|spec/|_test\.|\.test\.|\.spec\.)", re.I)


def gh(path: str, token: str) -> object:
    req = urllib.request.Request(
        f"{API}{path}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "fake-fix-test",
        },
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            if e.code == 403 and attempt < 2:
                time.sleep(2 ** attempt)
                continue
            raise
    raise RuntimeError(f"failed to fetch {path}")


def detect_agent(commit_messages: list[str], author_login: str) -> str | None:
    text = "\n".join(commit_messages)
    for agent, pattern in AGENT_TRAILER_PATTERNS.items():
        if re.search(pattern, text, re.I):
            return agent
    for agent, pattern in AGENT_LOGIN_PATTERNS.items():
        if re.search(pattern, author_login, re.I):
            return agent
    return None


def audit_pr(repo: str, pr: dict, token: str) -> dict:
    number = pr["number"]
    body = pr.get("body") or ""
    commits = gh(f"/repos/{repo}/pulls/{number}/commits", token)
    commit_messages = [c["commit"]["message"] for c in commits]
    agent = detect_agent(commit_messages, pr["user"]["login"])

    result = {
        "number": number,
        "title": pr["title"],
        "url": pr["html_url"],
        "agent": agent,
    }
    if agent is None:
        return result

    files = gh(f"/repos/{repo}/pulls/{number}/files", token)
    filenames = [f["filename"] for f in files]
    test_files_changed = any(TEST_FILE_RE.search(f) for f in filenames)

    issue_match = ISSUE_LINK_RE.search(body)
    checklist_match = CHECKLIST_TESTS_RE.search(body)
    checklist_claims_tests = (checklist_match.group(1).lower() == "x") if checklist_match else None
    hedge_match = HEDGE_RE.search(body)
    placeholder_match = PLACEHOLDER_RE.search(body)

    signals = []
    if not test_files_changed:
        signals.append("no_tests_changed")
    if checklist_claims_tests is False and test_files_changed:
        signals.append("checklist_says_no_tests_but_diff_has_them")
    if hedge_match:
        signals.append(f'reviewer_hedged:"{hedge_match.group(0)}"')
    if placeholder_match:
        signals.append("unfilled_template_placeholder")

    result.update({
        "linked_issue": int(issue_match.group(2)) if issue_match else None,
        "test_files_changed": test_files_changed,
        "ai_summarized": bool(SOURCERY_RE.search(body)),
        "trust_debt_signals": signals,
        "trust_debt": len(signals) > 0,
    })
    return result


def main() -> None:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("INPUT_GITHUB-TOKEN")
    if not token:
        print("::error::GITHUB_TOKEN not set", file=sys.stderr)
        sys.exit(1)
    repo = os.environ.get("INPUT_REPO") or os.environ.get("GITHUB_REPOSITORY")
    if not repo:
        print("::error::repo not set (pass `repo:` input or run inside GitHub Actions)",
              file=sys.stderr)
        sys.exit(1)
    limit = int(os.environ.get("INPUT_PR-LIMIT") or "100")
    fail_on_findings = (os.environ.get("INPUT_FAIL-ON-FINDINGS") or "false").lower() == "true"

    print(f"Scanning last {limit} merged PRs on {repo} ...")
    merged: list[dict] = []
    page = 1
    while len(merged) < limit:
        batch = gh(f"/repos/{repo}/pulls?state=closed&sort=updated&direction=desc"
                   f"&per_page=100&page={page}", token)
        if not batch:
            break
        merged.extend(pr for pr in batch if pr.get("merged_at"))
        page += 1
        if page > 10:  # hard stop: 1000 PRs is plenty of runway
            break
    merged = merged[:limit]

    results = []
    for i, pr in enumerate(merged, 1):
        print(f"  [{i}/{len(merged)}] #{pr['number']} {pr['title'][:60]}")
        results.append(audit_pr(repo, pr, token))

    agent_prs = [r for r in results if r["agent"]]
    flagged = [r for r in agent_prs if r.get("trust_debt")]
    by_agent: dict[str, int] = {}
    for r in agent_prs:
        by_agent[r["agent"]] = by_agent.get(r["agent"], 0) + 1

    summary = {
        "repo": repo,
        "prs_scanned": len(results),
        "agent_authored": len(agent_prs),
        "agent_breakdown": by_agent,
        "trust_debt_flagged": len(flagged),
        "flagged_prs": flagged,
        "all_agent_prs": agent_prs,
    }

    with open("fake-fix-test-results.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)

    no_tests = sum("no_tests_changed" in r["trust_debt_signals"] for r in flagged)
    mismatch = sum(any(s.startswith("checklist_says_no_tests") for s in r["trust_debt_signals"])
                    for r in flagged)
    hedged = sum(any(s.startswith("reviewer_hedged") for s in r["trust_debt_signals"])
                 for r in flagged)
    placeholder = sum("unfilled_template_placeholder" in r["trust_debt_signals"]
                       for r in flagged)

    lines = [
        "## Fake-Fix Test",
        "",
        f"Scanned **{len(results)}** recently merged PRs on `{repo}`.",
        "",
        f"- **{len(agent_prs)}** were written by an AI coding agent"
        + (f" ({', '.join(f'{v} {k}' for k, v in by_agent.items())})" if by_agent else ""),
        f"- **{len(flagged)}** of those are missing at least one piece of evidence"
        " that the fix was actually verified:",
        f"  - {no_tests} changed no test files at all",
        f"  - {mismatch} claim (via their own contribution checklist) to have added"
        " no tests, even though the diff shows they did -- the metadata can't be"
        " trusted as a review signal here",
        f'  - {hedged} have a human reviewer visibly guessing in the PR description'
        ' ("probably right", "I think", "looks plausible") rather than confirming it',
        f"  - {placeholder} still contain an unfilled template placeholder"
        " (e.g. `#issue-number-here`), suggesting nobody reviewed the metadata at all",
        "",
        "None of this proves any of these fixes are wrong. It proves nobody produced"
        " evidence they're right -- which is a different, checkable, and much cheaper"
        " thing to fix.",
        "",
    ]
    if flagged:
        lines.append("| PR | Agent | Signals |")
        lines.append("|---|---|---|")
        for r in flagged:
            lines.append(f"| [#{r['number']}]({r['url']}) {r['title'][:50]} | {r['agent']} "
                          f"| {', '.join(r['trust_debt_signals'])} |")
        lines.append("")
    lines.append(
        "*This is a static, zero-execution audit. To actually re-run each fix"
        " against the reported issue and prove it, see"
        " [Yardstick](https://claude.ai/code/artifact/1aba911c-0808-4471-bea2-f6026e9e387b).*"
    )
    report_md = "\n".join(lines)
    try:
        print("\n" + report_md)
    except UnicodeEncodeError:
        print("\n" + report_md.encode("ascii", "replace").decode("ascii"))

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as f:
            f.write(report_md + "\n")

    gh_output = os.environ.get("GITHUB_OUTPUT")
    if gh_output:
        with open(gh_output, "a", encoding="utf-8") as f:
            f.write(f"trust-debt-count={len(flagged)}\n")
            f.write(f"agent-pr-count={len(agent_prs)}\n")

    if fail_on_findings and flagged:
        sys.exit(1)


if __name__ == "__main__":
    main()
