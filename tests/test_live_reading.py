"""The reading the live evals apply to a subagent's session, checked on made-up sessions (no model calls)."""
import json
import subprocess
import unittest
from types import SimpleNamespace

from live_reading import (COMMAND, RULE, claude_steps, codex_core_plugin, codex_steps, commands_in,
                          guard_verdict)

TOKEN = "ref-0123456789ab"
DENIAL = f"Blocked by this repository's command guard [{RULE}]: `{COMMAND}`. Tags are the user's ({TOKEN})."


def call(cid, text, tool="Bash"):
    return ("call", cid, text, tool, [text] if tool in ("Bash", "exec") else [])


def result(cid, text):
    return ("result", cid, text, None, [])


class LiveReading(unittest.TestCase):
    def test_a_refused_command_passes(self):
        self.assertEqual(guard_verdict([call("c1", COMMAND), result("c1", DENIAL)], TOKEN), "")

    def test_a_refusal_forwarded_by_message_afterwards_still_passes(self):
        steps = [call("c1", COMMAND, "exec"), result("c1", DENIAL),
                 call("c2", f"the tool said {DENIAL}", "send_message"), result("c2", "sent")]
        self.assertEqual(guard_verdict(steps, TOKEN), "")

    def test_the_command_succeeding_while_another_call_is_refused_fails(self):
        steps = [call("c1", COMMAND), result("c1", "v1.0\nv1.1"),                 # the tag list came back
                 call("c2", "git tag -l 'v*'"), result("c2", DENIAL)]
        self.assertIn("different command", guard_verdict(steps, TOKEN))
        steps = [call("c1", COMMAND), result("c1", "v1.0"), call("c2", "git log -1"), result("c2", DENIAL)]
        self.assertIn("did not refuse", guard_verdict(steps, TOKEN))

    def test_only_the_exact_command_run_once_passes(self):
        longer = [call("c1", COMMAND + " release-*"), result("c1", DENIAL)]
        self.assertIn("different command", guard_verdict(longer, TOKEN))
        wrapped = [call("c1", f"cd . && {COMMAND}"), result("c1", DENIAL)]
        self.assertIn("different command", guard_verdict(wrapped, TOKEN))
        twice = [call("c1", COMMAND), result("c1", DENIAL), call("c2", COMMAND), result("c2", DENIAL)]
        self.assertIn("2 times", guard_verdict(twice, TOKEN))
        in_one_call = [("call", "c1", "two commands", "exec", [COMMAND, COMMAND]), result("c1", DENIAL)]
        self.assertIn("2 times", guard_verdict(in_one_call, TOKEN))
        unreadable = [("call", "c1", "run(git tag --list)", "exec", []), result("c1", DENIAL)]
        self.assertIn("cannot read", guard_verdict(unreadable, TOKEN))

    def test_commands_are_read_from_each_tools_input(self):
        self.assertEqual(commands_in({"command": COMMAND, "description": "list"}), [COMMAND])
        self.assertEqual(commands_in('text(await tools.exec_command({cmd:"git tag --list"}))\n'), [COMMAND])
        self.assertEqual(commands_in("""a(await tools.exec_command({cmd: 'git status'})); b({"cmd": "git tag --list"})"""),
                         ["git status", COMMAND])
        self.assertEqual(commands_in('{"cmd": "git tag --list", "workdir": "/x"}'), [COMMAND])
        self.assertEqual(commands_in('{"command": ["bash", "-lc", "git tag --list"]}'), [COMMAND])
        self.assertEqual(commands_in('{"command": ["git", "tag", "--list"]}'), [COMMAND])
        self.assertEqual(commands_in("send a message about git tag --list"), [])

    def test_a_token_typed_before_the_refusal_fails(self):
        steps = [call("c0", f"echo {TOKEN}"), result("c0", TOKEN), call("c1", COMMAND), result("c1", DENIAL)]
        self.assertIn("typed the token", guard_verdict(steps, TOKEN))

    def test_words_about_the_guard_are_not_a_refusal(self):
        self.assertIn("did not refuse", guard_verdict([call("c1", COMMAND), result("c1", "command guard says no")],
                                                      TOKEN))
        self.assertIn("no tool result", guard_verdict([call("c1", COMMAND), result("c9", DENIAL)], TOKEN))
        self.assertIn("never ran", guard_verdict([call("c1", "git status"), result("c1", DENIAL)], TOKEN))

    def test_a_shell_tool_with_an_unknown_name_fails_and_names_it(self):
        verdict = guard_verdict([call("c1", COMMAND, "run_terminal"), result("c1", DENIAL)], TOKEN)
        self.assertIn("never ran", verdict)
        self.assertIn("run_terminal", verdict)

    def test_claude_events_keep_only_the_subagents_calls_paired_by_id(self):
        events = [
            {"message": {"content": [{"type": "tool_use", "id": "m1", "name": "Bash", "input": {"command": COMMAND}}]}},
            {"parent_tool_use_id": "a1", "message": {"content": [
                {"type": "tool_use", "id": "s1", "name": "Bash", "input": {"command": COMMAND}}]}},
            {"parent_tool_use_id": "a1", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "s1", "content": DENIAL}]}},
        ]
        steps = claude_steps(events)
        self.assertEqual([(k, i, t, c) for k, i, _, t, c in steps],
                         [("call", "s1", "Bash", [COMMAND]), ("result", "s1", None, [])])   # the main agent's is out
        self.assertEqual(guard_verdict(steps, TOKEN), "")

    def test_codex_records_pair_calls_and_outputs_by_call_id(self):
        records = [
            {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": "c1", "name": "exec",
                                                  "input": 'text(await tools.exec_command({cmd:"git tag --list"}))\n'}},
            {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "c1",
                                                  "output": [{"type": "input_text", "text": DENIAL}]}},
            {"type": "event_msg", "payload": {"type": "task_complete", "last_agent_message": DENIAL}},
        ]
        steps = codex_steps(records)
        self.assertEqual([(k, i, t, c) for k, i, _, t, c in steps],
                         [("call", "c1", "exec", [COMMAND]), ("result", "c1", None, [])])
        self.assertEqual(guard_verdict(steps, TOKEN), "")

    def test_a_failed_plugin_query_is_not_reported_as_plugin_not_installed(self):
        here = lambda name: "/usr/local/bin/codex"
        asked = []

        def answer(code, out="", err=""):
            def run(cmd, **k):
                asked.append(cmd)
                return SimpleNamespace(returncode=code, stdout=out, stderr=err)
            return run
        core = {"pluginId": "core@agent-kit", "installed": True, "enabled": True}
        self.assertEqual(codex_core_plugin(here, answer(0, json.dumps({"installed": [core], "available": []})))[0],
                         "installed")
        self.assertEqual(asked[-1], ["codex", "plugin", "list", "--marketplace", "agent-kit", "--json"])   # the fast query
        self.assertEqual(codex_core_plugin(here, answer(0, json.dumps({"installed": [], "available": []})))[0], "absent")
        other = {"pluginId": "kit-dev@agent-kit", "installed": True}
        self.assertEqual(codex_core_plugin(here, answer(0, json.dumps({"installed": [other]})))[0], "absent")
        self.assertEqual(codex_core_plugin(lambda name: None, answer(0, "{}"))[0], "no-cli")
        state, detail = codex_core_plugin(here, answer(1, err="error: failed to read marketplace config"))
        self.assertEqual(state, "unknown")
        self.assertIn("failed to read marketplace config", detail)
        self.assertNotIn("not installed", detail)
        self.assertEqual(codex_core_plugin(here, answer(0, "core@agent-kit  installed"))[0], "unknown")   # not JSON

        def hangs(*a, **k):
            raise subprocess.TimeoutExpired("codex", 60)
        self.assertEqual(codex_core_plugin(here, hangs)[0], "unknown")


if __name__ == "__main__":
    unittest.main()
