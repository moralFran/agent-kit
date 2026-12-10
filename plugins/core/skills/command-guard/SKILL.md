---
name: command-guard
description: "Turns a repository's command rules (never push, read-only git, no deploys without a person, use fvm, use the Makefile) into a policy the kit's hook enforces before any shell command runs, in Claude Code and in Codex. Use when the user wants agents blocked from commands the repository forbids, or when a rule in AGENTS.md or CLAUDE.md keeps being broken."
---

# Command guard

The `core` plugin ships a PreToolUse hook on the shell tool, for Claude Code and Codex. Before any command runs, it
reads `<repo>/.agent-kit/guard.json` and blocks what the policy forbids, with the reason shown to the agent. Without
the file it does nothing. On any internal error it blocks, so a broken policy never lets a command through.

- **Script:** `scripts/command_guard.py` in this skill's folder (in Claude Code:
  `${CLAUDE_PLUGIN_ROOT}/skills/command-guard/scripts/command_guard.py`).
- **What it understands:** compound commands (`&&`, `||`, `;`, `|`), parentheses, `$(...)` and backticks,
  `bash -c`/`sh -c`/`zsh -c`, `eval`, `env`/`sudo` wrappers, variable assignments, `git -C <dir>`, `make VAR=x target`,
  and `npx`/`pnpm dlx` package names.
- **Codex:** approve the hook once in `/hooks`.

## Write a policy
1. Read the repository's AGENTS.md, CLAUDE.md and `.agent-kit/project.md`. List every rule about commands: what must
   never run, what needs a person, which wrapper or make target to use instead.
2. Write `.agent-kit/guard.json`, one rule per idea, each with an `id` and a `reason` that tells the agent what to do
   instead:
   ```json
   {"rules": [
     {"id": "git-write", "command": "git", "args": [["add", "commit", "push", "stash", "checkout", "reset"]],
      "reason": "Git is read-only for agents here; the user runs every git change."},
     {"id": "git-branch-write", "command": "git", "args": ["branch"], "flags": ["-d", "-D", "-m", "-M"],
      "reason": "Git is read-only for agents here."},
     {"id": "deploy", "command": "make", "any": ["firebase-deploy*", "release-*", "*-rollback"],
      "reason": "Deploys and releases need the user's consent for that deploy; prepare it and stop."},
     {"id": "bare-flutter", "command": ["flutter", "dart"], "reason": "Use fvm flutter / fvm dart (pinned SDK)."}
   ]}
   ```
   - `command`: the program (or a list). `args`: positional arguments in order, each a glob or a list of globs
     (options are skipped). `flags`: at least one of these options. `any`: any argument matches one of these globs.
   - A rule with only `command` blocks the program itself.
3. Check it, with commands that must be blocked and commands that must pass:
   ```
   python3 <skill folder>/scripts/command_guard.py check -- "make NAME=fn firebase-deploy-cf"
   python3 <skill folder>/scripts/command_guard.py check -- "git status"
   ```
4. Show the user the policy and the check results before saving it.

## Pair it with the tools' own rules
The hook is one layer. For a rule that must hold, also add it where the tools enforce it themselves:
- **Claude Code:** `deny` rules in `.claude/settings.json` (a deny wins over any allow, in any settings file);
- **Codex:** `prefix_rule(..., decision="forbidden")` in `<repo>/.codex/rules/*.rules`, checked with
  `codex execpolicy check --rules <file> -- <command>`;
- **The project itself:** make the dangerous targets refuse to run without a person (for example, require an
  interactive terminal and a typed confirmation);
- **Outside the machine:** credentials that cannot do the forbidden thing (read-only cloud access for agents, branch
  protection on the git host).

A hook reads the command text, so a determined workaround (a script that runs the command inside) can get past it.
The last two layers are the ones that cannot be talked around.
