export const meta = {
  name: "{{name}}",
  description: {{description_json}},
}

// Claude Code dynamic workflow (Codex has no equivalent). The runtime provides agent(), pipeline(), parallel(),
// phase(), log() and the `args` global. Date.now(), Math.random() and new Date() throw here: pass values in `args`.

phase("Plan")
const plan = await agent("TODO: list the items to work on.", {
  schema: { type: "object", required: ["items"], properties: { items: { type: "array", items: { type: "string" } } } },
})

phase("Work")
const results = await pipeline(plan.items, item => agent(`TODO: do the work for ${item}.`, { label: item }))

return results.filter(Boolean)
