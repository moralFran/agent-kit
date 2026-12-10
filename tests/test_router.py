"""router.py: which prompts point to which skill, opting out, the hook contract in both tools, failing open."""
import json
import unittest

from helpers import KIT, RepoCase

ROUTER = KIT / "plugins" / "core" / "skills" / "skill-router" / "scripts" / "router.py"
ROUTED = [
    ("corrige esse bug no checkout, o total sai negativo", "bug-fix"),
    ("the login is broken since yesterday", "bug-fix"),
    ("faz o review da minha PR antes do merge", "pr-review"),
    ("review this branch please", "pr-review"),
    ("quero implementar a nova tela de pagamentos", "spec-first"),
    ("passa um handoff pro codex continuar", "project-memory"),
    ("gera o html interativo com os fluxos afetados desse commit", "change-explorer"),
    ("reescreve esse texto mais curto", "unslop"),
]
QUIET = ["renomeia essa variável, sem skill", "just do it: rename x to y", "não precisa de skill, só responde",
         "fix the typo, no skills"]


class Router(RepoCase):
    def hook(self, event, prompt=None, codex=False):
        env = dict(self.env)
        if codex:
            env["PLUGIN_ROOT"] = "/fake/plugin/root"
        payload = {"session_id": "s1", "cwd": str(self.repo), **({"prompt": prompt} if prompt is not None else {})}
        r = self.run_script(ROUTER, "hook", event, stdin=json.dumps(payload), env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["hookSpecificOutput"] if r.stdout.strip() else None

    def test_prompts_point_to_the_skill_that_fits(self):
        for prompt, skill in ROUTED:
            with self.subTest(prompt=prompt):
                out = self.hook("prompt", prompt)
                self.assertEqual(out["hookEventName"], "UserPromptSubmit")
                self.assertIn(f"`core:{skill}`", out["additionalContext"])

    def test_other_prompts_get_the_short_reminder(self):
        out = self.hook("prompt", "qual o tamanho da janela de contexto?")
        self.assertIn("if an available skill fits", out["additionalContext"])

    def test_the_user_can_opt_out_for_one_request(self):
        for prompt in QUIET:
            with self.subTest(prompt=prompt):
                self.assertIsNone(self.hook("prompt", prompt))

    def test_the_user_can_opt_out_of_one_skill(self):
        out = self.hook("prompt", "faz o review mas sem pr-review, só me diz o que acha")
        self.assertNotIn("core:pr-review", out["additionalContext"])

    def test_session_start_lists_the_kit_skills_with_the_rule(self):
        text = self.hook("session-start")["additionalContext"]
        for name in ("pr-review", "bug-fix", "spec-first", "project-memory", "change-explorer", "unslop"):
            self.assertIn(f"`core:{name}`", text)
        self.assertNotIn("skill-router`", text)
        self.assertIn("Skip a skill only when the user says so", text)

    def test_subagents_get_the_rules_and_the_catalog(self):
        for codex in (False, True):
            out = self.hook("subagent-start", codex=codex)
            self.assertEqual(out["hookEventName"], "SubagentStart")
            text = out["additionalContext"]
            self.assertIn("the main agent's rules apply to you unchanged", text)
            self.assertIn("root AGENTS.md", text)
            self.assertIn("bug-fix", text)

    def test_the_plugin_registers_the_subagent_hooks(self):
        hooks = json.loads((KIT / "plugins" / "core" / "hooks" / "hooks.json").read_text())["hooks"]
        commands = [h["command"] for group in hooks["SubagentStart"] for h in group["hooks"]]
        self.assertTrue(any("router.py\" hook subagent-start" in c for c in commands))
        self.assertTrue(any("memory.py\" hook subagent-start" in c for c in commands))

    def test_codex_gets_skill_names_it_understands(self):
        out = self.hook("prompt", "corrige esse bug", codex=True)
        self.assertIn("the `bug-fix` skill", out["additionalContext"])
        self.assertNotIn("core:", out["additionalContext"])

    def test_a_repository_can_turn_routing_off(self):
        self.write(".agent-kit/project.md", (self.repo / ".agent-kit/project.md").read_text()
                   .replace("language: en", "language: en\nskill_routing: false"))
        self.assertIsNone(self.hook("session-start"))
        self.assertIsNone(self.hook("subagent-start"))
        self.assertIsNone(self.hook("prompt", "corrige esse bug"))

    def test_bad_input_never_blocks_the_prompt(self):
        r = self.run_script(ROUTER, "hook", "prompt", stdin="{not json")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
