"""memory.py: init, ids, limits, status changes, rules index, archive, check, locking and hooks."""
import json
import re
import subprocess
import sys
import unittest

from helpers import MEMORY, RepoCase

SYNC = {"title": "Claim", "branch": "feature/x", "what": "Do the thing.", "files": "app.py", "state": "editing"}
LEARNING = {"title": "Trusted the client", "category": "security", "what": "A negative total got through.",
            "cause": "No range check.", "rule": "Validate client amounts on the server.", "evidence": "F1"}
HANDOFF = {"title": "Finish it", "to": "codex", "goal": "Reject bad input.", "state": "Half done.",
           "next": ["Step one", "Step two"], "files": ["app.py"], "commands": ["make test"],
           "decisions": ["Errors map to HTTP 400"], "risks": ["No API tests"], "verify": "make test passes"}


class MemoryCase(RepoCase):
    def setUp(self):
        super().setUp()
        r = self.mem("init")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.dir = self.repo / ".agent-kit" / "memory"

    def new(self, kind, data, model="claude-opus-5-5", tool="claude-code", session="s1"):
        env = {**self.env, "CLAUDE_CODE_SESSION_ID": session} if session else self.env
        return self.mem("new", kind, "--model", model, "--tool", tool, stdin=json.dumps(data), env=env)

    def text(self, name):
        return (self.dir / name).read_text()

    def section(self, name, section):
        text = self.text(name)
        start = text.index(f"## {section}\n")
        nxt = text.find("\n## ", start + 1)
        return text[start:nxt if nxt != -1 else len(text)]


class Memory(MemoryCase):
    def test_init_is_local_and_idempotent(self):
        for name in ("sync.md", "learnings.md", "handoff.md"):
            self.assertTrue((self.dir / name).exists())
        self.assertEqual((self.dir / ".gitignore").read_text(), "*\n")
        self.assertNotIn("memory", (self.repo / ".git" / "info" / "exclude").read_text())
        self.assertNotIn("memory", self.git("status", "--porcelain"))
        r = self.mem("init")
        self.assertIn("nothing", r.stdout)

    def test_parallel_writers_never_lose_an_entry(self):
        n = 16
        procs = [subprocess.Popen([sys.executable, str(MEMORY), "new", "sync", "--model", "m", "--tool", "t"],
                                  cwd=self.repo, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, text=True) for _ in range(n)]
        for i, p in enumerate(procs):
            p.stdin.write(json.dumps({**SYNC, "title": f"Claim {i}"}))
            p.stdin.close()
        codes = [p.wait() for p in procs]
        self.assertEqual(codes, [0] * n)
        ids = re.findall(r"^### (S-\d{4}) ", self.text("sync.md"), re.M)
        self.assertEqual(len(ids), n)
        self.assertEqual(len(set(ids)), n)
        self.assertEqual(self.mem("check").returncode, 0)

    def test_heading_has_id_date_model_tool_and_title(self):
        self.assertEqual(self.new("sync", SYNC, model="gpt-6.2-astra", tool="codex").returncode, 0)
        self.assertRegex(self.text("sync.md"),
                         r"### S-0001 · \d{4}-\d{2}-\d{2} \d{2}:\d{2} [+-]\d{4} · gpt-6.2-astra · codex · Claim")

    def test_ids_continue_after_archiving(self):
        self.new("sync", SYNC)
        self.mem("done", "S-0001", "--note", "ok")
        self.assertEqual(self.mem("archive", "--days", "0").returncode, 0)
        archived = sorted((self.dir / "archive").glob("2*.md"))
        self.assertEqual(len(archived), 1)
        self.assertIn("S-0001", archived[0].read_text())
        self.new("sync", SYNC)
        self.assertIn("### S-0002", self.text("sync.md"))
        self.assertNotIn("S-0001", self.text("sync.md"))

    def test_limits_and_validation(self):
        r = self.new("learning", {**LEARNING, "what": "x" * 400})
        self.assertEqual(r.returncode, 2)
        self.assertIn("limit 300", r.stderr)
        r = self.new("learning", {**LEARNING, "category": "vibes"})
        self.assertIn("category", r.stderr)
        r = self.new("learning", {**LEARNING, "extra": "x"})
        self.assertIn("unknown fields", r.stderr)
        r = self.new("handoff", {**HANDOFF, "next": []})
        self.assertIn("next: required", r.stderr)
        r = self.new("handoff", {**HANDOFF, "next": [f"s{i}" for i in range(9)]})
        self.assertIn("limit 8", r.stderr)
        self.assertNotIn("### ", self.section("learnings.md", "Entries"))

    def test_handoff_take_and_done_move_between_sections(self):
        self.assertEqual(self.new("handoff", HANDOFF).returncode, 0)
        self.assertIn("H-0001", self.section("handoff.md", "Open"))
        self.mem("take", "H-0001", "--model", "gpt-6.2-astra", "--tool", "codex")
        self.assertIn("taken by gpt-6.2-astra · codex", self.section("handoff.md", "Taken"))
        self.assertNotIn("H-0001", self.section("handoff.md", "Open"))
        self.mem("done", "H-0001", "--note", "shipped")
        self.assertIn("done", self.section("handoff.md", "Done"))
        self.assertIn("shipped", self.section("handoff.md", "Done"))

    def test_handoff_fields_in_reading_order(self):
        self.new("handoff", HANDOFF)
        text = self.text("handoff.md")
        order = ["**To:**", "**Goal:**", "**State:**", "**Next steps:**", "**Files/area:**", "**Commands:**",
                 "**Decisions and constraints", "**Risks and open questions:**", "**How to verify:**", "**Status:**"]
        positions = [text.index(o) for o in order]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("  1. Step one", text)

    def test_only_an_open_handoff_can_be_taken(self):
        self.new("handoff", HANDOFF)
        take = ("take", "H-0001", "--model", "m", "--tool", "t")
        self.assertEqual(self.mem(*take).returncode, 0)
        r = self.mem(*take)
        self.assertEqual(r.returncode, 2)
        self.assertIn("under '## Taken'", r.stderr)
        self.assertEqual(self.mem("done", "H-0001").returncode, 0)
        r = self.mem(*take)
        self.assertEqual(r.returncode, 2)
        self.assertIn("under '## Done'", r.stderr)
        self.assertIn("H-0001", self.section("handoff.md", "Done"))

    def test_a_released_handoff_can_be_taken_again(self):
        self.new("handoff", HANDOFF)
        take = ("take", "H-0001", "--model", "m", "--tool", "t")
        self.assertEqual(self.mem(*take).returncode, 0)
        self.assertEqual(self.mem("release", "H-0001", "--note", "session crashed").returncode, 0)
        self.assertIn("H-0001", self.section("handoff.md", "Open"))
        self.assertIn("released", self.section("handoff.md", "Open"))
        self.assertEqual(self.mem(*take).returncode, 0)
        self.assertEqual(self.mem("release", "H-0001").returncode, 0)
        r = self.mem("release", "H-0001")
        self.assertEqual(r.returncode, 2)
        self.assertIn("is not taken", r.stderr)

    def test_wrong_kinds_for_take_and_done(self):
        self.new("sync", SYNC)
        self.new("learning", LEARNING)
        self.assertEqual(self.mem("take", "S-0001", "--model", "m", "--tool", "t").returncode, 2)
        self.assertEqual(self.mem("done", "L-0001").returncode, 2)
        self.assertEqual(self.mem("done", "H-0042").returncode, 2)

    def test_rules_index_tracks_active_learnings(self):
        self.new("learning", LEARNING)
        self.new("learning", {**LEARNING, "rule": "A sharper rule.", "category": "test"})
        rules = self.section("learnings.md", "Rules")
        self.assertIn("L-0001: Validate client amounts on the server.", rules)
        self.assertIn("L-0002: A sharper rule.", rules)
        self.assertEqual(self.mem("supersede", "L-0001", "--by", "L-0002").returncode, 0)
        rules = self.section("learnings.md", "Rules")
        self.assertNotIn("L-0001", rules)
        self.assertIn("superseded by L-0002", self.text("learnings.md"))
        listing = self.mem("list").stdout
        self.assertIn("Active rules (1)", listing)

    def test_special_characters_survive(self):
        text = 'Use `x | y` and "quotes" — then <tags> & $VARS'
        self.new("learning", {**LEARNING, "what": text})
        self.assertIn(text, self.text("learnings.md"))

    def test_check_finds_duplicates_and_long_files(self):
        self.new("sync", SYNC)
        (self.dir / "archive" / "2025.md").write_text(
            "# Archive 2025\n\n## Done\n\n### S-0001 · 2025-01-01 10:00 +0000 · m · t · dup\n- **Status:** done\n")
        r = self.mem("check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("S-0001 appears in", r.stdout)
        (self.dir / "archive" / "2025.md").unlink()
        (self.dir / "sync.md").write_text(self.text("sync.md") + "\n" * 400)
        r = self.mem("check")
        self.assertEqual(r.returncode, 0)
        self.assertIn("run `memory.py archive`", r.stdout)

    def test_hand_edited_file_without_sections_is_reported(self):
        (self.dir / "sync.md").write_text("# Sync\n\nsomeone deleted the sections\n")
        r = self.new("sync", SYNC)
        self.assertEqual(r.returncode, 2)
        self.assertIn("section '## In progress' not found", r.stderr)

    def test_import_sync_keeps_the_original(self):
        self.write("sync.md", "# old\nline\n")
        r = self.mem("import-sync", "sync.md")
        self.assertEqual(r.returncode, 0)
        self.assertTrue((self.repo / "sync.md").exists())
        legacy = list((self.dir / "archive").glob("legacy-sync-*.md"))
        self.assertEqual(len(legacy), 1)
        self.assertTrue(re.search(r"legacy-sync-\d{4}-\d{2}-\d{2}\.md", legacy[0].name))


    def test_promote_moves_a_rule_out_of_the_index(self):
        self.new("learning", LEARNING)
        r = self.mem("promote", "L-0001", "--to", "tests/test_discount.py")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("L-0001", self.section("learnings.md", "Rules"))
        self.assertIn("promoted to tests/test_discount.py", self.text("learnings.md"))
        self.assertEqual(self.mem("promote", "L-0001", "--to", "x" * 200).returncode, 2)


class Hooks(MemoryCase):
    def hook(self, event, session="s1", tool="claude-code", **extra):
        env = dict(self.env)
        env.pop("PLUGIN_ROOT", None)
        if tool == "codex":
            env["PLUGIN_ROOT"] = "/fake/plugin/root"
        payload = {"session_id": session, "cwd": str(self.repo), **extra}
        r = self.mem("hook", event, stdin=json.dumps(payload), env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout) if r.stdout.strip() else None

    def test_subagents_get_the_memory_context(self):
        self.new("warning", {"title": "Do not deploy Rules", "text": "Batch pending.", "until": ""})
        out = self.hook("subagent-start")["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "SubagentStart")
        self.assertIn("Do not deploy Rules", out["additionalContext"])

    def test_silent_where_memory_is_not_set_up(self):
        import shutil
        shutil.rmtree(self.dir)
        self.assertIsNone(self.hook("session-start", source="startup"))
        self.assertIsNone(self.hook("stop"))

    def test_session_start_shows_warnings_rules_and_handoffs_for_this_vendor(self):
        self.new("warning", {"title": "Do not deploy Rules", "text": "Batch pending.", "until": ""})
        self.new("learning", LEARNING)
        self.new("handoff", HANDOFF)                                  # to codex
        self.new("handoff", {**HANDOFF, "title": "For anyone", "to": "any"})
        ctx = self.hook("session-start", source="startup")["hookSpecificOutput"]
        self.assertEqual(ctx["hookEventName"], "SessionStart")
        text = ctx["additionalContext"]
        self.assertIn("Do not deploy Rules", text)
        self.assertIn("Validate client amounts on the server.", text)
        self.assertIn("For anyone", text)
        self.assertNotIn("Finish it", text)                           # addressed to codex, not to claude
        codex_text = self.hook("session-start", session="s2", tool="codex", source="startup")[
            "hookSpecificOutput"]["additionalContext"]
        self.assertIn("Finish it", codex_text)

    def test_stop_blocks_once_for_an_open_claim_from_this_session(self):
        self.hook("session-start", source="startup")
        self.new("sync", SYNC, session="s1")
        out = self.hook("stop")
        self.assertEqual(out["decision"], "block")
        self.assertIn("S-0001", out["reason"])
        self.assertIsNone(self.hook("stop", stop_hook_active=True))
        self.mem("done", "S-0001", "--note", "ok")
        self.assertIsNone(self.hook("stop"))

    def test_stop_asks_only_the_session_that_made_the_claim(self):
        env = {**self.env, "CODEX_SESSION_ID": "codex-a"}               # two Codex sessions in the same repository
        r = self.mem("new", "sync", "--model", "gpt-6.2-astra", "--tool", "codex", stdin=json.dumps(SYNC), env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNone(self.hook("stop", session="codex-b", tool="codex"))
        out = self.hook("stop", session="codex-a", tool="codex")
        self.assertIn("S-0001", out["reason"])

    def test_a_codex_subagent_claim_belongs_to_the_root_session(self):
        env = {**self.env, "CODEX_SESSION_ID": "root-session", "CODEX_THREAD_ID": "child-thread"}
        r = self.mem("new", "sync", "--model", "gpt-6.2-astra", "--tool", "codex", stdin=json.dumps(SYNC), env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = self.hook("stop", session="root-session", tool="codex")       # Stop gets the session id
        self.assertIsNotNone(out, "the root session's Stop let a subagent's open claim through")
        self.assertIn("S-0001", out["reason"])
        self.assertIsNone(self.hook("stop", session="child-thread", tool="codex"))

    def test_an_explicit_session_wins(self):
        env = {**self.env, "CODEX_SESSION_ID": "root-session"}
        r = self.mem("new", "sync", "--model", "m", "--tool", "codex", "--session", "given", stdin=json.dumps(SYNC),
                     env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNotNone(self.hook("stop", session="given", tool="codex"))
        self.assertIsNone(self.hook("stop", session="root-session", tool="codex"))

    def test_a_claim_without_a_session_blocks_no_one(self):
        self.new("sync", SYNC, session="")
        self.assertIsNone(self.hook("stop", session="s1"))

    def test_stop_blocks_for_a_handoff_taken_and_not_finished(self):
        self.new("handoff", {**HANDOFF, "to": "any"})
        self.hook("session-start", source="startup")
        self.mem("take", "H-0001", "--model", "claude-opus-5-5", "--tool", "claude-code", "--session", "s1")
        out = self.hook("stop")
        self.assertIn("H-0001", out["reason"])
        self.assertIsNone(self.hook("stop", session="s2"))

    def test_a_broken_memory_file_never_blocks_but_is_reported(self):
        self.new("sync", SYNC, session="s1")
        (self.dir / "sync.md").write_text("# hand-edited, sections gone\n")
        env = dict(self.env)
        payload = {"session_id": "s1", "cwd": str(self.repo)}
        names = {"session-start": "SessionStart", "subagent-start": "SubagentStart"}
        for event in ("stop", "session-start", "subagent-start"):
            r = self.mem("hook", event, stdin=json.dumps(payload), env=env)
            self.assertEqual(r.returncode, 0, f"{event}: {r.stderr}")
            self.assertIn("hook skipped", r.stderr)
            out = json.loads(r.stdout)                                    # one JSON answer, nothing half-written
            self.assertNotIn("decision", out, "a broken file must not block")
            self.assertIn("project memory hook failed", out["systemMessage"])          # the user sees it
            self.assertIn("memory.py check", out["systemMessage"])
            if event == "stop":
                self.assertNotIn("hookSpecificOutput", out)
                self.assertIn("not checked for open work", out["systemMessage"])
            else:
                ctx = out["hookSpecificOutput"]                           # and so does the agent
                self.assertEqual(ctx["hookEventName"], names[event])
                self.assertIn("Tell the user", ctx["additionalContext"])
                self.assertIn("without the project memory", ctx["additionalContext"])

    def test_an_incomplete_memory_is_reported_not_treated_as_absent(self):
        self.new("sync", SYNC, session="s1")                              # open work in this session
        (self.dir / "handoff.md").unlink()
        payload = {"session_id": "s1", "cwd": str(self.repo)}
        for event in ("session-start", "subagent-start", "stop"):
            r = self.mem("hook", event, stdin=json.dumps(payload), env=dict(self.env))
            self.assertEqual(r.returncode, 0, f"{event}: {r.stderr}")
            out = json.loads(r.stdout)
            self.assertIn("handoff.md missing", out["systemMessage"], event)
            self.assertNotIn("decision", out)
            if event != "stop":
                self.assertIn("handoff.md missing", out["hookSpecificOutput"]["additionalContext"])
        for name in ("sync.md", "learnings.md"):                          # none of the three: not set up, silence
            (self.dir / name).unlink()
        for event in ("session-start", "stop"):
            r = self.mem("hook", event, stdin=json.dumps(payload), env=dict(self.env))
            self.assertEqual((r.returncode, r.stdout.strip()), (0, ""), event)

    def test_a_quoted_false_turns_the_stop_check_off(self):
        self.write(".agent-kit/project.md", (self.repo / ".agent-kit/project.md").read_text()
                   .replace("language: en", 'language: en\nmemory_stop_check: "false"'))
        self.new("sync", SYNC)
        self.assertIsNone(self.hook("stop"))

    def test_profile_can_turn_the_stop_check_off(self):
        self.write(".agent-kit/project.md", (self.repo / ".agent-kit/project.md").read_text()
                   .replace("language: en", "language: en\nmemory_stop_check: false"))
        self.hook("session-start", source="startup")
        self.new("sync", SYNC)
        self.assertIsNone(self.hook("stop"))


if __name__ == "__main__":
    unittest.main()
