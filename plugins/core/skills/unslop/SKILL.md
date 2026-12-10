---
name: unslop
description: "Rewrites text an agent wrote so it is clear, direct and short while keeping every fact: removes filler, hype, hedging, padding and AI-style phrasing. Use before saving any text another person or agent will read (reviews, handoffs, learnings, sync notes, PR descriptions, commit messages, reports), and whenever another kit skill says to unslop."
---

# Unslop

Text written by agents tends to pad, hedge and decorate. A reader who has to act on it needs the facts, in order, in
as few words as possible. This skill is a two-pass edit: audit, then rewrite. The patterns to look for are in
`patterns.md` next to this file.

## Pass 1: audit
Read the draft and mark every place that matches a pattern in `patterns.md`. Also mark:
- sentences that repeat something already said;
- claims without the fact behind them (a number, a file, a command, an observed result);
- anything the reader does not need in order to act or decide.

## Pass 2: rewrite
- **Lead with the point:** the result, the decision or the action first; the reason after.
- **One idea per sentence.** Short sentences. Active voice, with a named actor.
- **Concrete over abstract:** exact file paths, commands, ids, numbers, names, dates. "Fails for 150%" beats
  "fails for some inputs".
- **Lists for steps and for three or more parallel items;** prose for reasoning.
- **Keep every fact, number, id, path, quote and caveat.** Cut words, never information. If a caveat changes the
  meaning, it stays.
- **Say uncertainty once, precisely:** "not verified on iOS", not "this may possibly perhaps".
- **Keep the language of the document** (or of the project profile's `language`) and its technical terms.

## Check before saving
- Every fact from the draft is still there, unchanged.
- Nothing from `patterns.md` is left.
- It fits the length budget of where it goes (the calling skill gives one). If it does not, cut the least needed
  detail and point to where the rest lives (a file, a commit, a test).
- Someone who was not in the conversation can act on it.
