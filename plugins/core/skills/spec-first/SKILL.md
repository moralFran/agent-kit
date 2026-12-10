---
name: spec-first
description: "Before building a feature or change, makes sure there is an approved spec: asks whether one exists, helps write it if not (goal, scope, acceptance criteria, plan), gets the user's explicit approval, saves the approved version, then implements it in this session without subagents and checks every acceptance criterion. Use when asked to build, add or change a feature, or when the user mentions a spec."
---

# Spec first

No code before an approved spec. Then you build it yourself, in this session.

- **Template:** `spec-template.md` in this skill's folder (in Claude Code: `${CLAUDE_PLUGIN_ROOT}/skills/spec-first`).
- **Where specs live:** `specs_dir` in `.agent-kit/project.md`, default `docs/specs/`. One file per spec:
  `<specs_dir>/<yyyy-mm-dd>-<slug>.md`.
- **Rules:** follow `.agent-kit/project.md` and the repository's AGENTS.md / CLAUDE.md. Never push; commit only if the
  profile allows it.
- **Writing:** the spec and what you tell the user go through the `unslop` skill (`../unslop/SKILL.md`), in the
  project's `language`.
- **No subagents.** Do all the work in this session: no subagents, agent teams or workflows.

## 1. Ask first
Before anything else, ask: is there a spec for this (a file, an issue, a document, a message)? In Claude Code use the
question tool with these options: "Yes, here it is", "No, help me write it". In Codex, ask in the chat.

## 2a. There is a spec
- Read it. Check it has a goal, the scope (in and out), testable acceptance criteria and the constraints.
- Ask only about what is missing or ambiguous, all in one message.
- Write the normalized version from the template into `specs_dir`, with a link to the original in `Source`.

## 2b. There is no spec
- Read the code the change touches first, so you can propose answers instead of asking everything.
- Ask at most two rounds of short questions (three to five each), offering your proposed answer for each:
  the problem and who has it; what "done" looks like; what is out of scope; constraints (security, performance,
  compatibility, cost, deadlines); anything that must not change.
- Write the draft from the template. Each acceptance criterion is one testable line: `AC-n: given ..., when ...,
  then ...`. List anything still unknown under `Open questions`.

## 3. Approval
- Show the user a short summary (goal, scope, acceptance criteria, plan) and the file path. Ask for explicit approval.
- A spec with open questions cannot be approved: resolve them first.
- On changes, edit and ask again. On approval, set `status: approved`, fill `approved` with the date, time and "by
  the user in chat", and keep `version` as is. That file is now the approved version.
- No code before this point.

## 4. Build it yourself
- With `.agent-kit/memory/`, claim the work with the `project-memory` skill (`memory.py new sync`) and read the
  learned rules for this area.
- Follow the plan in order. For each acceptance criterion, write or extend a test that proves it, when the project has
  tests; prefer writing the test before the code.
- After each step, run the relevant tests and lint, and add one line to `Implementation log`.
- **If the spec turns out wrong or incomplete, stop.** Propose the change to the user. On approval, raise `version` by
  one, update `approved`, note the change in `Implementation log`, then continue. Never build beyond the approved
  version.
- If you must stop before the end, write a handoff with the `project-memory` skill (when the repository has memory)
  that points to the spec and the next plan step.

## 5. Finish
- Fill `Result`: every acceptance criterion with its evidence (test name, command and result). An AC without evidence
  is not done: say so.
- Set `status: done`.
- Tell the user: what was built, the AC table, the files changed, the test results, and that the changes are
  uncommitted unless the profile allows commits. Offer the `pr-review` skill for a cross-vendor review.
- With memory: close your claim (`memory.py done`), and record a learning if the spec missed something that cost time.
