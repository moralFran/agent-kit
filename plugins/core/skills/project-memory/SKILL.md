---
name: project-memory
description: "Keeps this repository's shared agent memory in .agent-kit/memory/: sync.md (who is doing what now, do-not-touch warnings), learnings.md (mistakes and gaps found here, each with the rule that prevents them) and handoff.md (work passed to the next agent or model, across vendors). Entries carry an id, date, model and tool. Use at the start of work (read), when claiming or finishing multi-file work, when something went wrong or was missed, when stopping before a task is done, or when passing work to another agent."
---

# Project memory

Three short files that every agent in this repository reads and writes, whatever the vendor:

| File | Holds | Ids |
|---|---|---|
| `sync.md` | who is doing what right now; warnings about what must not be touched | `S-0001`, `W-0001` |
| `learnings.md` | mistakes and gaps found in this project, each with a one-line rule; the rules are listed at the top | `L-0001` |
| `handoff.md` | work passed from one agent or model to the next | `H-0001` |

Every entry starts with `### <id> · <date time zone> · <model> · <tool> · <title>`. Finished sync entries and
handoffs move to `archive/<year>.md`.

- **Script:** `scripts/memory.py` in this skill's folder (in Claude Code: `${CLAUDE_PLUGIN_ROOT}/skills/project-memory`).
  Below, `memory.py` means `python3 <that folder>/scripts/memory.py`, run inside the repository. Always write through
  the script: it numbers the ids, stamps the time, keeps the sections in order and refuses entries that are too long.
- **Identity:** `--model` is your exact model id (for example `claude-opus-5-5` or `gpt-6.2-astra`); `--tool` is
  `claude-code`, `codex` or the tool's name.
- **Writing:** draft each field, then apply the `unslop` skill (`../unslop/SKILL.md`) before saving. Use the project's
  language (`language` in `.agent-kit/project.md`); keep ids, paths, commands and quotes exact.

## At the start of work
Run `memory.py list`, then read:
- the warnings and in-progress entries in `sync.md`. If someone has claimed the files you need, stop and ask the user;
- the rules at the top of `learnings.md`;
- any open handoff addressed to you, your vendor or `any`. Take it before working on it: `memory.py take H-0003 ...`.

## Claim and finish work (`sync.md`)
Before multi-file or long-running work:
```
memory.py new sync --model <id> --tool <tool> <<'JSON'
{"title": "Bound the discount percent", "branch": "feature/discount",
 "what": "Validate apply_discount input and add tests.",
 "files": "shop/cart.py, tests/test_discount.py", "state": "editing; tests not run yet"}
JSON
```
When finished: `memory.py done S-0012 --note "merged in 4f2a1c; 12 tests pass"`.

Warnings that must stay visible until resolved: `memory.py new warning` with `title`, `text` and an optional `until`.
Close them with `memory.py done W-0002`.

## Record a learning (`learnings.md`)
Add one when something went wrong, was missed, or cost time, and the cause can recur: a bug you introduced, a wrong
assumption, a test that should have caught it, a project rule you broke, a reviewer's confirmed P0 or P1 finding, a
correction from the user.
```
memory.py new learning --model <id> --tool <tool> <<'JSON'
{"title": "Client-supplied discount was trusted", "category": "security",
 "what": "apply_discount accepted percent=150 and produced a negative total.",
 "cause": "Input from the app was used without a range check; no test covered invalid values.",
 "rule": "Validate every client-supplied amount or percentage on the server and test the out-of-range cases.",
 "evidence": "PR review run feature-discount-20261210, finding F1; fix in shop/cart.py; tests/test_discount.py"}
JSON
```
- `category`: bug, gap, process, tooling, test, architecture, security, performance, domain or other.
- The `rule` is what the next agent must do differently, in one imperative line. It goes into the rules list.
- Before adding, check the rules list: if an existing learning covers it, add evidence to your work instead, or
  supersede the old one with a sharper rule (`memory.py supersede L-0003 --by L-0009`).

## Hand work over (`handoff.md`)
Write a handoff when you stop before the task is done, or when another agent or model should do the next part. The
reader was not in your conversation: everything needed to continue goes in it.
```
memory.py new handoff --model <id> --tool <tool> <<'JSON'
{"title": "Finish discount validation on the API", "to": "codex",
 "goal": "Reject out-of-range discounts on every path that sets an order total.",
 "state": "shop/cart.py validates and has tests (12 pass). api/orders.py still calls the old helper.",
 "next": ["Switch api/orders.py:88 to apply_discount", "Add an API test for percent=150", "Run the full suite"],
 "files": ["shop/cart.py", "api/orders.py", "tests/test_discount.py"],
 "commands": ["python3 -m unittest -q"],
 "decisions": ["Out-of-range raises ValueError; the API maps it to HTTP 400 (agreed with the user)"],
 "risks": ["api/orders.py has no tests today"],
 "verify": "python3 -m unittest -q passes and POST /orders with percent=150 returns 400."}
JSON
```
- `to`: `any`, `claude`, `codex` or a model id.
- `decisions`: constraints the next agent must keep exactly, word for word if they came from the user.
- Whoever continues runs `memory.py take H-0007 ...` and, when finished, `memory.py done H-0007 --note "..."`.
- Only an open handoff can be taken. If the session that took one ended without finishing it, put it back with
  `memory.py release H-0007 --note "why"`; then it can be taken again.

## Set up in a repository
1. `memory.py init`. By default the memory stays local: `.agent-kit/memory/.gitignore` (with `*`) keeps the folder out
   of git, and nothing is written to `.git/`. Ask the user whether the team should share it; if yes, run
   `memory.py init --shared` instead and let the user commit it.
2. Ask the user before adding this pointer to the repository's `AGENTS.md` (and `CLAUDE.md` if it does not import
   `AGENTS.md`):
   > **Agent memory:** before starting work, run the project-memory skill's `list` and read `.agent-kit/memory/`
   > (`sync.md`, the rules in `learnings.md`, open items in `handoff.md`). Write entries only through its script.
3. **An existing sync file** (for example a `sync.md` at the root): run `memory.py import-sync sync.md`. It keeps a
   copy in `archive/` as history and leaves the original untouched. Then, with the user, add as new entries only what
   is still live: open warnings (`new warning`) and work in progress (`new sync`). Ask the user before pointing the
   repository's instructions at the new path and before deleting the old file.

## Automatic reminders (hooks)
With the kit's `core` plugin enabled, two hooks run in every repository that has `.agent-kit/memory/`, in Claude Code
and in Codex (in Codex, approve them in `/hooks`, and again after every update of the plugin):
- **Session start:** the agent receives the warnings, the work in progress, the open handoffs addressed to its vendor
  or to `any`, and the learned rules.
- **Stop:** if this session claimed work (`new sync`) or took a handoff and left it open, the agent is asked once to
  close it or write a handoff. Turn it off with `memory_stop_check: false` in `.agent-kit/project.md`.
  Claims are matched by session id, which the script reads from the agent's environment (`CLAUDE_CODE_SESSION_ID`
  in Claude Code, `CODEX_SESSION_ID` in Codex; `--session` overrides it), so two sessions in the same repository never
  get each other's reminders, and a claim made by a subagent belongs to the session that started it. A claim made
  without a session id reminds no one.
- **Concurrency:** every write holds a per-repository lock and is atomic, so agents working at the same time never
  lose an entry or get the same id.
- **When a hook fails:** it never blocks the session or the stop, and it says so: the user gets a message and the
  agent a note that it is working without the project memory. `memory.py check` shows what is broken.

When the rules pile up, the `promote-learnings` skill turns them into tests, lint rules or hooks
(`memory.py promote L-0004 --to "<where>"`).

## Keep it small
- Run `memory.py check` after writing. When it warns that `sync.md` or `handoff.md` is long, run
  `memory.py archive` (moves done entries older than 14 days).
- Never rewrite or delete another agent's entry. Close it, supersede it, or add your own.
