---
name: change-explorer
description: "Builds an interactive, self-contained HTML report of a pull request, branch or commit: a summary, the flows it touches as diagrams (zoom, pan, click for evidence), the import graph around the change, charts of where it lands, risks, what to check and where, and the full diff. The script extracts the facts and decides what counts as changed or impacted; you write the interpretation, every claim cited as file:line. Use when asked to explain, map, visualize or summarize a PR, MR, branch or commit."
---

# Change Explorer

- **Files of this skill:** `scripts/change_explorer.py` and `template.html`, in this skill's folder (in Claude Code:
  `${CLAUDE_PLUGIN_ROOT}/skills/change-explorer`). Below, `change_explorer.py` means
  `python3 <that folder>/scripts/change_explorer.py`, run inside the repository.
- **Writing:** every text in `analysis.json` goes through the `unslop` skill (`../unslop/SKILL.md`): clear, direct,
  short, every fact kept. Use the project's language (`language` in `.agent-kit/project.md`, default English).
- The report embeds code excerpts. It is written to `.agent-kit/runs/` (the folder ignores itself; nothing is written to `.git/`) and never uploaded. Do not
  publish or attach it anywhere unless the user asks and the code may go there.

## 1. Facts
```
change_explorer.py facts                         # current branch against its base (profile base_branch or origin/HEAD)
change_explorer.py facts --base main --head feature/x
change_explorer.py facts --commit 4f2a1c9        # one commit against its parent
```
It writes `<run>/facts.json`: files with line counts and diff excerpts, the commits, the import graph around the
change (Python, JavaScript/TypeScript and Dart, best effort) and related test files.

## 2. Analysis
Read `facts.json`, the changed code and the code around it, then write `<run>/analysis.json`:

```json
{
  "model": "claude-opus-5-5",
  "tool": "claude-code",
  "summary": "One paragraph: what the change does and why it matters, for someone who has not read it.",
  "interpretation": "Optional longer reading, paragraphs separated by a blank line.",
  "flows": [
    {
      "title": "Checkout flow",
      "notes": "Optional: what the diagram leaves out.",
      "nodes": [
        {"id": "app", "label": "Checkout screen", "role": "UI where the user confirms the order", "kind": "ui",
         "files": ["lib/checkout/checkout_page.dart"],
         "why": "Sends the discount percent typed by the user.",
         "evidence": [{"file": "lib/checkout/checkout_page.dart", "line": 88, "note": "percent read from the field"}]},
        {"id": "fn", "label": "createOrder", "role": "Cloud Function that stores the order", "kind": "function",
         "files": ["functions/src/orders.ts"]},
        {"id": "db", "label": "orders collection", "role": "Firestore collection with every order", "kind": "store",
         "review": true, "why": "Rules may need a new field check."}
      ],
      "edges": [{"from": "app", "to": "fn", "label": "HTTPS call"}, {"from": "fn", "to": "db", "label": "writes"}]
    }
  ],
  "risks": [
    {"priority": "P1", "title": "Discount not bounded on the server", "why": "The function trusts the app's value.",
     "evidence": [{"file": "functions/src/orders.ts", "line": 42}]}
  ],
  "checks": [
    {"what": "Order with percent=150 is rejected", "how": "npm test -- orders", "where": "emulator"}
  ]
}
```
- **Nodes** are components a reader would name: screens, services, functions, stores, queues, external systems, jobs,
  config. `kind` is one of ui, service, module, function, store, queue, external, job, config, doc, test. `role` says what
  it is and what it is for, in one line: the diagram shows it under the name.
- **List the files of each node.** The script marks a node *changed* when one of its files is in the diff and
  *impacted* when one of its files imports or is imported by changed code. You cannot mark these yourself; set
  `"review": true` only for a component with no changed file that still needs a look, and say why.
- **Edges** follow how data or calls move, labelled with the verb (calls, writes, reads, publishes, triggers).
- **Every claim cites** `{"file", "line"}` at the head commit. `render` rejects a citation to a missing file or line.
- **Checks:** what to verify and how; `where` is local, emulator, ci, staging, production-read-only or manual. These
  are proposals: the report runs nothing.
- Keep `summary` under 900 characters. Prefer one diagram per real flow over one diagram of everything.

## 3. Render
```
change_explorer.py render
```
It validates `analysis.json`, marks the nodes from the facts, and writes `<run>/report.html`: one file, no network,
light and dark themes. Open it for the user (`open <path>` on macOS) and tell them in two or three lines what the
change does and the top risk.
