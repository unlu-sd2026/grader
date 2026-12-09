# Grader

Central autograding engine for unlu-sd2026. Runs on a schedule, discovers student forks, executes hidden tests, and reports results to Google Sheets.

## How it works

1. A scheduled GitHub Action runs every 10 minutes (or on manual trigger)
2. For each exercise template repo, it lists all forks via the GitHub API
3. For each fork with new commits since last grading:
   - Clones the student's code
   - Clones the private `test-suite` repo
   - Runs `pytest` on the hidden tests against the student's code
   - Reports results to Google Sheets (✅/❌ + score)
   - Posts a commit comment on the student's repo

## Manual trigger

```bash
gh workflow run grade.yml -R unlu-sd2026/grader
```

## Secrets required (org-level)

- `TEST_SUITE_TOKEN` — PAT with read access to `test-suite`
- `GOOGLE_CREDENTIALS` — Google Sheets service account JSON
- `SHEET_ID` — Google Sheet ID

## Feedback agent (prototype, simulation mode)

A separate workflow (`feedback.yml`, manual trigger only) runs a Claude Agent SDK agent on failing submissions and drafts formative feedback in Spanish: what is failing and where to look, without the solution. It never sets grades (pytest still does) and, in this phase, never posts to student repos.

- Architecture, guardrails (prompt injection, hidden-test leak filter, cost caps, sandbox, teacher review) and how to reproduce: [docs/feedback-agent.md](docs/feedback-agent.md)
- Latest eval numbers: [evals/REPORT.md](evals/REPORT.md)
