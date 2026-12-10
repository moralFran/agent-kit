---
name: add-to-kit
description: "Adds a skill, subagent, workflow or new plugin to agent-kit, the personal plugin marketplace at ~/agent-kit that Claude Code and Codex both install from. Use when asked to create, save or add something to the kit, or to turn a procedure from the current repository into a reusable component."
---

# Add to the kit

agent-kit lives at `~/agent-kit`. Its helper script is `~/agent-kit/scripts/kit` (run it with `python3`).
Read `~/agent-kit/AGENTS.md` before the first change in a session.

## 1. Pick the component type

| The user wants... | Type | Works in |
|---|---|---|
| instructions Claude or Codex follow when a task matches, or a `/command` | skill | Claude Code and Codex |
| a separate worker with its own context and instructions | agent | Claude Code and Codex (Codex gets a generated TOML) |
| a script that fans work out to many agents and can be rerun | workflow | Claude Code only |
| something that must happen every time, such as blocking a command | hook | Claude Code (Codex: configure separately) |

If a workflow is also needed in Codex, add a skill that describes the same steps.

## 2. Pick the plugin
- `core`: useful in any repository.
- A topic plugin (for example `flutter`, `firebase`, `review`) when the component only makes sense for that stack.
  Create it first: `python3 ~/agent-kit/scripts/kit new plugin <name> -d "<what it covers>"`.
- `kit-dev`: only tools for maintaining the kit itself.

## 3. Scaffold, then write the content

```
python3 ~/agent-kit/scripts/kit new skill <plugin> <name> -d "<what it does>. Use when <trigger>."
python3 ~/agent-kit/scripts/kit new agent <plugin> <name> -d "<what it does>. Use when <trigger>."
python3 ~/agent-kit/scripts/kit new workflow <plugin> <name> -d "<what it does>"
```

Then fill in every placeholder the template left in the new file:
- **description**: what it does, then "Use when ...". This line decides when the model loads it.
- **body**: imperative, specific steps and rules. Keep a `SKILL.md` under about 300 lines; put long references,
  examples or scripts in files next to it and point to them by relative path.
- **language**: English, so both tools and any later reader get the same text.
- **never** include secrets, tokens, client or personal data, or absolute paths from one machine.

## 4. Build and check

```
python3 ~/agent-kit/scripts/kit build     # regenerates the Codex manifest, catalog and agent TOMLs
python3 ~/agent-kit/scripts/kit check     # names, leftover placeholders, generated files, `claude plugin validate`
```

`kit check` must end with `check: ok`.

## 5. Tell the user how to use it
- **Claude Code:** `/reload-plugins` in a running session. Skills run as `/<plugin>:<skill>`, agents as
  `@agent-<plugin>:<agent>`, workflows as `/<plugin>:<workflow>`.
- **Codex:** it keeps an installed copy. Reinstall the plugin (`codex plugin add <plugin>@agent-kit`) after a change.
  For agents, run `python3 ~/agent-kit/scripts/kit codex-agents` (or `--repo <path>`).

Do not commit or push the kit unless the user asks.
