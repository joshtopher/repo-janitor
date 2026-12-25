# repo-janitor

A bot that checks my repos for security problems, stale docs and dead code, opens a fix PR
for each kind of problem, and has [reviewbot](https://github.com/joshtopher/reviewbot) review
every PR until it passes. PRs come from **janitor bot** and stay open for me to review. The bot
never merges.

## How one run works

1. Clone each allowed repo.
2. In Python repos, plain tools find the problems. The AI fixes them; it doesn't hunt, except for
   README claims. In [other repos](#repos-that-arent-python), AI agents also hunt for problems in
   the code.
3. For each fix type with findings, a fixer agent (`claude -p` with read and edit tools only)
   makes the change on a new branch.
4. The repo's own tests and lint run. A fix that breaks passing tests is dropped.
5. The bot measures the fix instead of trusting the fixer: it re-runs the same check on the
   branch (each finding gone, left on purpose, or still there; anything new) and compares the
   tests before and after.
6. The PR opens with a `fix: ...` label and those measurements.
7. reviewbot gets the measurements as evidence. Any failed one is an automatic rejection
   (reviewbot's "prove it works" rule, borrowed from
   [pstack](https://github.com/cursor/plugins)), so no review call is spent on an unproven fix.
   Security fixes also get a second reviewer that tries to break them.
8. reviewbot posts its verdict as a comment. If it asks for changes, the fixer gets the notes and
   pushes another commit, up to 3 rounds, measured again each time.
9. The PR ends with `bot-approved`, or `needs-you` if reviewbot still has concerns.

More ideas borrowed from pstack:

- **Clear "done" lines:** each prompt says how the result will be checked, not step by step how
  to do it.
- **Sorted findings:** reviewbot marks each problem must fix, worth a look or minor. The fixer
  only gets the must-fix ones, so rounds aren't spent on style.
- **Rethink after two failures:** a second rejection for the same reason tells the fixer to
  check whether the finding itself is wrong before trying again.
- **Repeat complaints become checks:** code edits outside files with a finding are reverted
  before review, and each run lists the review reasons it got so new repeats are easy to spot.
- **Proof for deletions:** after removing dead code, the bot searches the repo for each removed
  name and gives reviewbot the result.

| Fix type | Found by | Fixer may change |
| --- | --- | --- |
| `fix: security` | [pip-audit](https://github.com/pypa/pip-audit) (packages with known holes), [bandit](https://github.com/PyCQA/bandit) (risky code) | Code files (Python, C#, JavaScript, Go and others) and dependency files |
| `fix: stale-docs` | A script (files, functions and flags the docs name that don't exist) and an agent (README claims that don't match the code) | Docs only |
| `fix: dead-code` | [ruff](https://github.com/astral-sh/ruff) (unused imports and variables, fixed without AI) and [vulture](https://github.com/jendrikseipp/vulture) (unused functions and classes) | Code files (Python, C#, JavaScript, Go and others) |

## Runs so far

| Date | Repos checked | PRs opened | Result |
| --- | --- | --- | --- |
| Dec 20, 2026 | agent-trading-desk | [#1: unsafe XML parsing](https://github.com/joshtopher/agent-trading-desk/pull/1) (`fix: security`) | bot-approved, merged by me |

The first run took about two minutes. The fix swapped Python's XML parser for `defusedxml` in the
Congress data reader. A practice run on all four repos found nothing else after false alarms
were cut.

## Guardrails

- Only repos listed in `janitor.toml` or the `JANITOR_PRIVATE_REPOS` secret, and covered by the
  janitor bot app, are touched.
- At most 3 PRs a run, one per fix type per repo. A fix type with an open janitor PR is skipped.
- Edits outside a fix type's allowed files are reverted, and `.github/` is never changed.
- Leaked keys or passwords are listed in the run summary with the value hidden, never put in a
  PR: the real fix is changing the key.
- The target repo's tests run without the bot's tokens in their environment, and the clone
  never stores the token.
- Claude calls are capped (`daily_cap`), and every call is logged with its cost. The cap counts
  the calls in `runs/agent_costs.jsonl`. In Actions that log starts empty each run, so the cap
  covers one run, not the whole day.

## Setup

1. Create a GitHub App named `janitor bot` (Settings, Developer settings, GitHub Apps). Turn
   webhooks off. Permissions: Contents, Pull requests and Issues set to Read and write.
2. Generate a private key, then install the app on only the repos it may fix.
3. Add these secrets to this repo:
   - `JANITOR_APP_CLIENT_ID`: the app's Client ID
   - `JANITOR_APP_PRIVATE_KEY`: the whole private key file
   - `CLAUDE_CODE_OAUTH_TOKEN`: from `claude setup-token`, so runs use a Claude plan
4. List the repos in `janitor.toml`.
5. Actions, janitor, Run workflow. The dry-run box is on by default.

Runs every day, and on demand from the Actions tab. The daily run skips repos with no new
commits since the day before, so quiet days cost no Claude calls. A manual run checks every repo.

### Repos that aren't Python

The plain tools (pip-audit, bandit, ruff, vulture) only know Python. For any other repo, such as
a Unity C# game, the bot skips them and goes straight to an AI check: an agent with read-only
tools looks for security problems and unused code, with Unity rules (engine callbacks, methods
wired up in scenes or prefabs, serialized fields are never "unused"). There are four more AI fix kinds for
these repos: `fix: bugs` (likely bugs such as missing null checks), `fix: performance` (slow code
that runs every frame), `fix: multiplayer` (host vs client mistakes; only when the code is
networked) and `fix: cleanup` (events, coroutines and objects never cleaned up).

Each run reads a set of files closely instead of skimming the whole repo: every file changed in
the last day, plus the next slice of the repo's own code (vendored code like Plugins and
Packages is left out). Seven slices make a full pass, so every file gets a close read once every
seven runs. The slice counter is kept between runs in the Actions cache, under hashed names.

The fixer, file guards, deletion proof and reviewbot work the same. Fixes only edit existing files, so Unity's `.meta`
files never get out of step. The clone skips Git LFS files, since art and audio aren't checked.

### Private repos

This repo is public, so its logs and run files are public too. Private repos never go in
`janitor.toml`. Instead:

1. Install the janitor bot app on the private repo.
2. Add a secret `JANITOR_PRIVATE_REPOS` to this repo, with one `owner/name` per line.

The bot works on them as usual, and their PRs stay in the private repo. Public output only says
"private repo 1" with the fix type, the number of findings and the outcome: no repo name, link,
file paths, findings or review notes. GitHub also hides each line of the secret if it ever shows
up in a log.

## Run it locally

```bash
uv sync
uv run janitor --local ../some-repo --dry-run   # list what it would fix
uv run janitor --local ../some-repo             # fix on local branches, no push, no PRs
```

`--local` needs Claude Code installed and signed in, unless `--dry-run` is set.

## Built from

- [agent-toolkit](https://github.com/joshtopher/agent-toolkit): `agentcall` runs each
  `claude -p` call with a JSON schema, a cost log and a daily cap.
- [reviewbot](https://github.com/joshtopher/reviewbot): the reviewer agent.

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
```
