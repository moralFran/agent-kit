"""pr_review.py: start, verify rounds, exit codes, isolation and doctor, with fake verifier CLIs."""
import json
import unittest

from helpers import KIT, PROFILE, RepoCase, finding, report, verdict


class Start(RepoCase):
    def test_requires_a_profile(self):
        self.replace_base_profile(None)
        r = self.pr("start", "--host", "claude")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("project-profile", r.stderr)

    def test_rejects_a_bad_profile(self):
        self.write(".agent-kit/project.md", "---\nfix_priorities: P0,P9\nallow_push: maybe\ntypo_key: 1\n---\n")
        r = self.pr("start", "--host", "claude")
        self.assertEqual(r.returncode, 2)
        for text in ("P9", "allow_push", "typo_key"):
            self.assertIn(text, r.stderr)

    def test_escaped_quotes_in_a_quoted_value_reach_the_shell(self):
        import sys
        sys.path.insert(0, str(KIT / "plugins" / "core" / "lib"))
        import xvendor as xv
        meta, _ = xv.parse_profile_text('---\nsetup_command: "cp \\"$A/x\\" y"\ntest_command: "python3 -c \'print(42)\'"\n---\n')
        self.assertEqual(meta["setup_command"], 'cp "$A/x" y')
        self.assertEqual(meta["test_command"], "python3 -c 'print(42)'")

    def test_refuses_when_the_verifier_is_logged_out(self):
        self.env["FAKE_LOGGED_OUT"] = "1"
        r = self.pr("start", "--host", "claude")
        self.assertEqual(r.returncode, 2)
        self.assertIn("codex login", r.stderr)

    def test_nothing_to_review_on_the_base_branch(self):
        self.git("checkout", "-q", "main")
        r = self.pr("start", "--host", "claude")
        self.assertEqual(r.returncode, 2)
        self.assertIn("nothing to review", r.stderr)

    def test_diff_includes_uncommitted_and_untracked_changes_without_touching_the_index(self):
        self.write("app.py", (self.repo / "app.py").read_text() + "\n# uncommitted line\n")
        self.write("new_module.py", "X = 1\n")
        r = self.pr("start", "--host", "claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        diff = (self.run_dir() / "pr.diff").read_text()
        self.assertIn("uncommitted line", diff)
        self.assertIn("new_module.py", diff)
        self.assertEqual(self.git("diff", "--cached"), "")
        self.assertNotIn(".agent-kit", self.git("status", "--porcelain"))

    def test_a_profile_added_by_the_reviewed_commits_is_refused(self):
        self.replace_base_profile(None)
        self.write(".agent-kit/project.md", PROFILE)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "the branch brings its own profile")
        r = self.pr("start", "--host", "claude")
        self.assertEqual(r.returncode, 2)
        self.assertIn("arrives with the commits under review", r.stderr)

    def test_an_untracked_profile_is_the_users_own(self):
        self.replace_base_profile(None)
        self.write(".agent-kit/project.md", PROFILE)
        r = self.pr("start", "--host", "claude")
        self.assertEqual(r.returncode, 0, r.stderr)


class Rounds(RepoCase):
    def start(self, host="claude"):
        r = self.pr("start", "--host", host)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_invalid_findings_are_rejected_before_any_round(self):
        self.start()
        (self.run_dir() / "findings.json").write_text(json.dumps({"summary": "s", "findings": [
            {**finding("F1"), "priority": "P7"}, {**finding("F1"), "axis": "style"}]}))
        r = self.pr("verify")
        self.assertEqual(r.returncode, 2)
        for text in ("priority", "axis", "duplicate"):
            self.assertIn(text, r.stderr)
        self.assertEqual(self.state()["round"], 0)

    def test_work_then_agreed_and_the_user_tree_is_untouched(self):
        self.start()
        self.write_findings([finding("F1"), finding("F2", priority="P2")])
        self.set_report(1, report([verdict("F1"), verdict("F2", "refuted", priority_ok=False)]))
        self.env["FAKE_WRITE_FILE"] = "1"
        status_before = self.git("status", "--porcelain")
        r = self.pr("verify")
        self.assertEqual(r.returncode, 10, r.stdout + r.stderr)
        self.assertIn("F2: verifier says refuted", r.stdout)
        self.assertIn("F1: confirmed P1, not fixed yet", r.stdout)
        self.assertEqual(self.git("status", "--porcelain"), status_before)
        self.assertEqual(len(self.worktrees()), 1)
        self.assertTrue((self.run_dir() / "shadow.git").is_dir())
        d = self.run_dir()
        for name in ("review.md", "round-1.verify.md", "round-1.verify.json", "PR-REVIEW.md",
                     "round-1.verifier-files.patch"):
            self.assertTrue((d / name).exists(), name)
        self.assertIn("test_from_verifier.py", (d / "round-1.verifier-files.patch").read_text())
        seen = self.capture / "round-1"
        for name in ("findings.json", "pr.diff", "fixes.diff", "fixes-this-round.diff", "project.md",
                     "guidelines.md", "unslop.md", "unslop-patterns.md"):
            self.assertTrue((seen / name).exists(), name)
        self.assertFalse((seen / "previous-verification.json").exists())

        # the author fixes F1 and withdraws F2
        self.write("app.py", (self.repo / "app.py").read_text().replace("return -total", "return 0"))
        self.write_findings([finding("F1", status="fixed", fix_files=["app.py"]),
                             finding("F2", priority="P2", status="withdrawn")])
        self.set_report(2, report([verdict("F1", fix_status="verified"), verdict("F2", "refuted")]))
        self.env.pop("FAKE_WRITE_FILE")
        r = self.pr("verify")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("return 0", (self.capture / "round-2" / "fixes-this-round.diff").read_text())
        self.assertTrue((self.capture / "round-2" / "previous-verification.json").exists())
        self.assertIn("Agreed", (d / "PR-REVIEW.md").read_text())
        self.assertEqual(self.state()["status"], "agreed")

    def test_the_users_git_directory_is_never_written(self):
        self.write("app.py", (self.repo / "app.py").read_text() + "# uncommitted\n")
        self.write("new_module.py", "X = 1\n")
        before = self.git_dir_state()
        self.start()
        self.write_findings([finding("F1")])
        self.set_report(1, report([verdict("F1")]))
        self.env["FAKE_WRITE_FILE"] = "1"
        self.assertEqual(self.pr("verify").returncode, 10)
        self.write("app.py", (self.repo / "app.py").read_text().replace("return -total", "return 0"))
        self.write_findings([finding("F1", status="fixed", fix_files=["app.py"])])
        self.set_report(2, report([verdict("F1", fix_status="verified")]))
        self.assertEqual(self.pr("verify").returncode, 0)
        self.assertEqual(self.git_dir_state(), before)
        self.assertNotIn(".agent-kit", self.git("status", "--porcelain", "--ignored=no"))

    def test_a_finding_cannot_disappear_between_rounds(self):
        self.start()
        self.write_findings([finding("F1"), finding("F2", priority="P3")])
        self.set_report(1, report([verdict("F1"), verdict("F2")]))
        self.assertEqual(self.pr("verify").returncode, 10)
        self.write_findings([finding("F2", priority="P3")])          # F1 dropped, code unchanged
        self.set_report(2, report([verdict("F2")]))
        r = self.pr("verify")
        self.assertEqual(r.returncode, 10, r.stdout)
        self.assertIn("F1: was in an earlier round and is missing", r.stdout)

    def test_withdrawing_a_confirmed_finding_is_a_discrepancy(self):
        self.start()
        self.write_findings([finding("F1", status="withdrawn")])
        self.set_report(1, report([verdict("F1")]))
        r = self.pr("verify")
        self.assertEqual(r.returncode, 10, r.stdout)
        self.assertIn("withdrawn by the author, but the verifier confirms it", r.stdout)

    def test_deferring_a_confirmed_p1_goes_to_the_user(self):
        self.start()
        self.write_findings([{**finding("F1", status="deferred"), "response": "later"}])
        self.set_report(1, report([verdict("F1")]))
        r = self.pr("verify")
        self.assertEqual(r.returncode, 20, r.stdout)
        gate = (self.run_dir() / "HUMAN-GATE.md").read_text()
        self.assertIn("only the user can defer a P1", gate)
        self.assertIn("need the user's decision", gate)

    def test_a_profile_changed_by_the_reviewed_commits_is_not_used(self):
        self.write(".agent-kit/project.md", PROFILE.replace(
            "language: en", "language: en\nsetup_command: mkdir -p build && touch build/setup-ran"))
        self.git("commit", "-q", "-am", "the branch changes the setup")
        r = self.pr("start", "--host", "claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("using its version at", r.stderr)
        self.write_findings([finding("F1", priority="P3")])
        self.set_report(1, report([verdict("F1")]))
        r = self.pr("verify")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(json.loads((self.capture / "round-1.env.json").read_text())["setup_ran"])
        self.assertNotIn("setup_command", (self.capture / "round-1" / "project.md").read_text())

    def test_open_p3_is_not_a_pending_fix(self):
        self.start()
        self.write_findings([finding("F1", priority="P3")])
        self.set_report(1, report([verdict("F1")]))
        self.assertEqual(self.pr("verify").returncode, 0)

    def test_priority_disagreement_missed_and_regression_count(self):
        self.start()
        self.write_findings([finding("F1", status="fixed", fix_files=["app.py"])])
        self.set_report(1, report([verdict("F1", priority_ok=False, proposed="P0", fix_status="incomplete")],
                                  missed=[{"title": "SQL injection", "priority": "P0", "axis": "security",
                                           "location": "app.py:9", "evidence": "e"}],
                                  regressions=[{"title": "broke refund", "location": "app.py:6", "evidence": "e"}]))
        r = self.pr("verify")
        self.assertEqual(r.returncode, 10)
        for text in ("proposes P0", "fix is incomplete", "missed P0: SQL injection", "regression: broke refund"):
            self.assertIn(text, r.stdout)

    def test_a_finding_the_verifier_skipped_is_a_discrepancy(self):
        self.start()
        self.write_findings([finding("F1"), finding("F2")])
        self.set_report(1, report([verdict("F1")]))
        r = self.pr("verify")
        self.assertEqual(r.returncode, 10)
        self.assertIn("F2: the verifier did not report on it", r.stdout)

    def test_human_gate_after_three_rounds_then_no_fourth(self):
        self.start()
        self.write_findings([finding("F1")])
        for n in (1, 2, 3):
            self.set_report(n, report([verdict("F1", "refuted")]))
        self.assertEqual(self.pr("verify").returncode, 10)
        self.assertEqual(self.pr("verify").returncode, 10)
        r = self.pr("verify")
        self.assertEqual(r.returncode, 20, r.stdout)
        self.assertTrue((self.run_dir() / "HUMAN-GATE.md").exists())
        self.assertEqual(self.pr("verify").returncode, 4)

    def test_a_failed_verifier_leaves_no_round_and_no_worktree(self):
        self.start()
        self.write_findings([finding("F1")])
        self.env["FAKE_FAIL"] = "1"
        r = self.pr("verify")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.state()["round"], 0)
        self.assertEqual(len(self.worktrees()), 1)

    def test_codex_host_runs_claude_without_the_api_key(self):
        self.start(host="codex")
        self.write_findings([finding("F1", priority="P3")])
        self.set_report(1, report([verdict("F1")]))
        self.env["ANTHROPIC_API_KEY"] = "sk-test-not-real"
        r = self.pr("verify")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        seen = json.loads((self.capture / "round-1.env.json").read_text())
        self.assertEqual(seen["tool"], "claude")
        self.assertFalse(seen["has_api_key"])
        args = seen["args"]
        self.assertEqual(args[args.index("--permission-mode") + 1], "dontAsk")
        settings = json.loads(args[args.index("--settings") + 1])
        self.assertTrue(settings["sandbox"]["enabled"])
        self.assertTrue(settings["sandbox"]["failIfUnavailable"])

    def test_codex_verifier_runs_sandboxed_in_the_copy(self):
        self.start(host="claude")
        self.write_findings([finding("F1", priority="P3")])
        self.set_report(1, report([verdict("F1")]))
        self.assertEqual(self.pr("verify").returncode, 0)
        seen = json.loads((self.capture / "round-1.env.json").read_text())
        args = seen["args"]
        self.assertEqual(seen["tool"], "codex")
        self.assertEqual(args[args.index("--sandbox") + 1], "workspace-write")
        self.assertNotEqual(seen["workdir"], str(self.repo))
        self.assertIn("apps", args)


class WorktreeSetup(RepoCase):
    def test_links_and_setup_reach_the_copy_but_not_the_patch(self):
        self.write(".gitignore", "__pycache__/\ndeps/\n")
        self.git("commit", "-q", "-am", "ignore deps")
        self.write("deps/lib.txt", "a dependency the copy needs\n")
        self.replace_base_profile(PROFILE.replace(
            "language: en", "language: en\nworktree_links: deps\nsetup_command: mkdir -p build && touch build/setup-ran"))
        self.assertEqual(self.pr("start", "--host", "claude").returncode, 0)
        self.write_findings([finding("F1", priority="P3")])
        self.set_report(1, report([verdict("F1")]))
        self.env["FAKE_WRITE_FILE"] = "1"
        r = self.pr("verify")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        seen = json.loads((self.capture / "round-1.env.json").read_text())
        self.assertIn("deps", seen["symlinks"])
        self.assertTrue(seen["setup_ran"])
        patch = (self.run_dir() / "round-1.verifier-files.patch").read_text()
        self.assertIn("test_from_verifier.py", patch)
        self.assertNotIn("deps", patch)
        self.assertNotIn("setup-ran", patch)                       # made by the setup, not by the verifier

    def test_setup_can_read_the_users_checkout(self):
        self.write(".gitignore", "__pycache__/\ncache/\n")
        self.git("commit", "-q", "-am", "ignore cache")
        self.write("cache/config.json", "{}\n")                      # a local, git-ignored cache
        self.replace_base_profile(PROFILE.replace("language: en", "language: en\nsetup_command: mkdir -p build && "
                                                  "cp \"$AGENT_KIT_SOURCE_ROOT/cache/config.json\" build/setup-ran"))
        self.assertEqual(self.pr("start", "--host", "claude").returncode, 0)
        self.write_findings([finding("F1", priority="P3")])
        self.set_report(1, report([verdict("F1")]))
        r = self.pr("verify")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(json.loads((self.capture / "round-1.env.json").read_text())["setup_ran"])

    def test_failing_setup_stops_the_round(self):
        self.replace_base_profile(PROFILE.replace("language: en", "language: en\nsetup_command: exit 7"))
        self.assertEqual(self.pr("start", "--host", "claude").returncode, 0)
        self.write_findings([finding("F1")])
        r = self.pr("verify")
        self.assertEqual(r.returncode, 2)
        self.assertIn("setup_command", r.stderr)
        self.assertEqual(self.state()["round"], 0)
        self.assertEqual(len(self.worktrees()), 1)


class Isolation(RepoCase):
    """Setup and test commands run with the verifier's limits: they can write only in the throwaway copy and the
    temp folders. The repository here lives outside the temp folders, so a write into it must be denied."""
    base_dir = str(KIT / ".test-tmp")

    def test_setup_cannot_write_into_the_users_checkout(self):
        target = self.repo / "escaped.txt"
        self.write(".agent-kit/project.md", PROFILE.replace(
            "language: en", f"language: en\nsetup_command: echo x > '{target}'"))
        self.git("commit", "-q", "-am", "setup that escapes")
        self.replace_base_profile(PROFILE.replace("language: en", f"language: en\nsetup_command: echo x > '{target}'"))
        self.assertEqual(self.pr("start", "--host", "claude").returncode, 0)
        self.write_findings([finding("F1", priority="P3")])
        r = self.pr("verify")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("setup_command", r.stderr)
        self.assertFalse(target.exists())

    def test_isolation_can_be_turned_off_by_the_profile(self):
        target = self.repo / "escaped.txt"
        prof = PROFILE.replace("language: en", f"language: en\nisolate_commands: false\nsetup_command: echo x > '{target}'")
        self.replace_base_profile(prof)
        self.assertEqual(self.pr("start", "--host", "claude").returncode, 0)
        self.write_findings([finding("F1", priority="P3")])
        self.set_report(1, report([verdict("F1")]))
        self.assertEqual(self.pr("verify").returncode, 0)
        self.assertTrue(target.exists())


class Doctor(RepoCase):
    def test_ready(self):
        r = self.pr("doctor", "--host", "claude", "--live", "--run-tests")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("live call to codex: answered", r.stdout)
        self.assertIn("doctor: ready", r.stdout)

    def test_reports_logged_out_verifier_and_missing_profile(self):
        self.env["FAKE_LOGGED_OUT"] = "1"
        (self.repo / ".agent-kit" / "project.md").unlink()
        r = self.pr("doctor", "--host", "codex")
        self.assertEqual(r.returncode, 1)
        self.assertIn("[FAIL] project profile", r.stdout)
        self.assertIn("[FAIL] verifier CLI (claude)", r.stdout)

    def test_failing_test_command(self):
        self.write(".agent-kit/project.md", (self.repo / ".agent-kit/project.md").read_text()
                   .replace("print(42)", "raise SystemExit(3)"))
        r = self.pr("doctor", "--host", "claude", "--run-tests")
        self.assertEqual(r.returncode, 1)
        self.assertIn("exit 3", r.stdout)


if __name__ == "__main__":
    unittest.main()
