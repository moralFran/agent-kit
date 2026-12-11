# agents-in-production-kit

Skills and hooks for coding agents, installable as a plugin marketplace in **Claude Code** and **Codex**. The same
files serve both tools. The kit's main idea: a model from the other vendor checks the work (Codex verifies Claude,
Claude verifies Codex), and scripts decide what counts as done.

The marketplace inside this repository is named `agent-kit`. That is why plugins install as `core@agent-kit` and
why the kit keeps its files in a `.agent-kit/` folder in each repository.

**Before you install it, know what it is:**
- A personal kit, built for my own repositories and published as it is. Expect changes without notice.
- The plugin registers hooks that run Python scripts on your machine at session start, before every shell command
  and when the agent stops. Read [`plugins/core/hooks/hooks.json`](plugins/core/hooks/hooks.json) first.
- The command guard is a reminder for the agent, not a security barrier. It reads the command text, so a script
  that runs the command inside gets past it. Rules that must hold also belong in the tools' own deny rules and in
  credentials that cannot do the forbidden thing.
- Developed and tested on macOS. Isolation of project commands uses `sandbox-exec`; Linux is not tested.

## What is in it

The `core` plugin:

| Skill | What it does |
|---|---|
| `pr-review` | Reviews a branch on four axes, ranks findings P0 to P3, has the other vendor's model verify each one with evidence, fixes the confirmed ones. At most three verification rounds, then you decide. |
| `bug-fix` | Reproduce first: a test that fails for the reported reason, proven red before the fix and green after in clean copies, then checked by the other vendor's model. |
| `change-explorer` | Builds a self-contained HTML report of a branch or commit: flows as diagrams, the import graph around the change, risks and the full diff. Every claim cites `file:line`. |
| `command-guard` | Blocks the shell commands a repository forbids (`git push`, a deploy, a command without the project's wrapper), from a policy file in the repository. |
| `project-memory` | Shared memory in the repository: who is doing what, learned rules, handoffs between agents and vendors. |
| `promote-learnings` | Turns recurring learnings into a test, a lint rule or a hook. |
| `project-profile` | Writes `.agent-kit/project.md`: the repository's git rules, test and build commands, and limits that the other skills follow. |
| `spec-first` | No code before an approved spec; then checks every acceptance criterion. |
| `skill-router` | Points the agent at the skill that fits each request. |
| `unslop` | Rewrites agent-written text so it is short and concrete, keeping every fact. |

The `kit-dev` plugin has one skill, `add-to-kit`, for adding components to the kit itself.

Two properties hold across the skills:
- **Your git is only read.** Scripts never write under a repository's `.git/`. Snapshots live in a private
  repository inside `.agent-kit/runs/<run>/`, and tests compare every file under `.git` before and after.
- **Project commands run isolated.** Setup and test commands run in a throwaway copy, with the checkout not
  writable, and only from a profile the reviewed commits did not change.

## Requirements

- Python 3.9 or later and git 2.25 or later.
- Claude Code or Codex. `pr-review` and `bug-fix` need both, installed and logged in: one writes, the other verifies.
- macOS for isolated commands (`sandbox-exec`). Without it, set `isolate_commands: false` in the project profile.

## Install

Clone the repository, register the folder as a marketplace once per machine, then turn the plugins on.

```
git clone https://github.com/moralFran/agents-in-production-kit ~/agent-kit
```

**Claude Code**

Register the marketplace, then choose one of the two scopes.
```
claude plugin marketplace add ~/agent-kit
```
Only one repository (the plugin and its hooks stay off everywhere else; nothing is committed):
```
cd ~/some-repo && claude plugin install core@agent-kit --scope local
```
Or every repository on this machine:
```
claude plugin install core@agent-kit
```
Add `kit-dev@agent-kit` the same way only if you will edit the kit. Claude Code reads a local marketplace in place: edits apply on the next session or after `/reload-plugins`. A
session that started before the install does not have the plugin's hooks; start a new one and check `/hooks`.

**Codex**
```
codex plugin marketplace add ~/agent-kit
codex plugin add core@agent-kit
python3 ~/agent-kit/scripts/kit codex-agents            # only when a plugin has agents: copies them to ~/.codex/agents
```
Then approve the hooks, one by one: run `codex` and type `/hooks`. Open each event that lists a pending hook from
`core@agent-kit`, highlight the hook, check that its source is `core@agent-kit` and that its command is the one in
[`hooks.json`](plugins/core/hooks/hooks.json), and press `t`. There are seven: two at session start, two at subagent
start, and one each for requests, shell commands and stop. Pressing `t` in the list of events instead approves every
pending hook at once, those of other plugins included.

Codex installs a copy of the plugin, so after each update of the kit run `codex plugin add core@agent-kit` again and
approve again. What happens while a hook waits for approval:

| Case | What Codex does |
|---|---|
| First install, never approved | Leaves the hook out. The guard does not run and nothing is blocked, so the policy protects nothing yet. |
| Update of a hook you approved before | Counts the hook as failed. The guard is registered to block on failure, so every shell command is blocked, even `git status`, until you approve it in `/hooks`. |

**Without a clone.** Both tools also accept `moralFran/agents-in-production-kit` in place of the folder in
`marketplace add`;
the tool then keeps its own copy of the kit. There is no `~/agent-kit` folder in that case, so the commands
below that start with `python3 ~/agent-kit/...` do not apply: ask the agent instead (the skills know where their
scripts are), and clone the repository if you want to run `scripts/kit` or change the kit.

## What leaves your machine, and what it costs

Read this before using the kit in a repository whose code must not go to a second provider.

- **`verify` (in `pr-review` and `bug-fix`) runs the other vendor's CLI** in a throwaway copy of your repository.
  That provider receives the diff, the findings or the bug report, the project rules in `.agent-kit/project.md`, and
  any file its model opens in that copy. Reviewing with Claude Code sends this to OpenAI through Codex; reviewing with
  Codex sends it to Anthropic through Claude Code.
- **Each round uses that tool's own login:** its plan quota, or API credits if that is how the tool is set up. A
  review or a fix takes up to three rounds. For Claude as the verifier, the script removes `ANTHROPIC_API_KEY` and
  `ANTHROPIC_AUTH_TOKEN`, so the plan login is used unless your settings send Claude elsewhere (an `apiKeyHelper`,
  Bedrock or Vertex then bill that account).
- **`doctor --live` makes one small call** to the verifier to prove its login works. Without `--live`, `doctor`
  calls no model.
- **Nothing else calls a second provider.** The hooks, `start`, `status`, `change-explorer` and the kit's own tests
  (`kit test`) run locally. `kit test --live` is the exception: it starts a real session in each tool.

## First use in a repository

1. Ask the agent to create the project profile (the `project-profile` skill). It writes `.agent-kit/project.md`
   with the repository's rules and its test command.
2. Check the set-up. Ask the agent: "run the pr-review doctor with --live and --run-tests". Or run it yourself from
   the repository, if you installed from a clone:
   ```
   python3 ~/agent-kit/plugins/core/skills/pr-review/scripts/pr_review.py doctor --host claude --live --run-tests
   ```
   `--host` is the tool you are working in (`claude` or `codex`); the other one is the verifier. Fix every `FAIL`.
3. Optional: ask for a command policy (the `command-guard` skill writes `.agent-kit/guard.json`) and for the shared
   memory (`project-memory`).

Then ask for the work in plain words: "review this branch", "fix this bug", "explain this PR". The router points
the agent at the skill.

## What the hooks do

| Event | Script | When the hook itself fails |
|---|---|---|
| Before a shell command | `command_guard.py`: blocks what `.agent-kit/guard.json` forbids. No file, no effect. | The command is blocked. This covers an internal error, a policy it cannot read, and a script that cannot start or times out. |
| Session start, subagent start | `memory.py`, `router.py`: add the project memory and the skill rule to the context. | The session continues, and the user and the agent are told what is missing. |
| Each request | `router.py`: names the skill that fits. | The request goes through, with the same warning. |
| Stop | `memory.py`: asks the agent to close work it claimed in this session. | The agent stops, with a warning that the check did not run. |

The guard and the context hooks also reach subagents. `python3 scripts/kit test --live` checks that with a real
subagent in each tool.

See [Guardrails for agentic workflows](docs/guardrails.md) for a policy example with the commands that test it,
and for what to check when a release call times out.

If `python3` is missing from PATH, the guard cannot start and every shell command is blocked until it is back.

## Develop

```
python3 scripts/kit new plugin flutter -d "Flutter and Dart helpers"
python3 scripts/kit new skill core release-notes -d "Writes release notes from the commits since the last tag. Use when asked for release notes."
python3 scripts/kit new agent core reviewer -d "Reviews a diff for correctness bugs. Use after a change, before commit."
python3 scripts/kit new workflow core audit-todos -d "Finds and triages every TODO in the repository"
python3 scripts/kit build && python3 scripts/kit check
python3 scripts/kit test                                  # fake CLIs and throwaway repositories, no model calls
python3 scripts/kit test --live                           # real claude and codex on your plan login, minutes per case
python3 scripts/kit list
```

With the `kit-dev` plugin installed, you can also ask the agent in any repository to "add this to the kit".

How one component maps to each tool:

| Component | Claude Code | Codex |
|---|---|---|
| Skill (`skills/<name>/SKILL.md`) | plugin skill, `/<plugin>:<skill>` | plugin skill (same file) |
| Agent (`agents/<name>.md`) | plugin subagent, `@agent-<plugin>:<agent>` | custom agent TOML, generated by `kit build`, copied by `kit codex-agents` |
| Workflow (`workflows/<name>.js`) | dynamic workflow, `/<plugin>:<workflow>` | none (write a skill with the same steps if needed) |
| Hook (`hooks/hooks.json`) | plugin hook | plugin hook, approved in `/hooks`; `${CLAUDE_PLUGIN_ROOT}` is set by both |

## Layout

```
.claude-plugin/marketplace.json        catalog (source of truth)
.agents/plugins/marketplace.json       catalog for Codex (generated)
plugins/<plugin>/
  .claude-plugin/plugin.json           manifest (source of truth)
  .codex-plugin/plugin.json            manifest for Codex (generated)
  skills/<name>/SKILL.md
  agents/<name>.md
  codex-agents/<name>.toml             (generated)
  workflows/<name>.js
  hooks/hooks.json
  lib/                                 code shared by the skills' scripts
docs/                                  guides (guardrails for agentic workflows)
templates/                             what `kit new` copies
scripts/kit                            scaffold, build, check, test, list
tests/                                 the kit's own tests
```

Rules for editing are in [`AGENTS.md`](AGENTS.md).

## License

MIT. See [`LICENSE`](LICENSE).
