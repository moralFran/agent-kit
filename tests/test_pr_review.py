"""pr_review.py: start, verify rounds, exit codes, isolation and doctor, with fake verifier CLIs."""
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

from helpers import KIT, PR_REVIEW, PROFILE, RepoCase, finding, report, verdict

sys.path.insert(0, str(KIT / "plugins" / "core" / "lib"))
import xvendor as xv  # noqa: E402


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

    def test_snapshots_keep_tracked_ignored_and_sparse_files_and_leave_out_kit_files(self):
        self.git("checkout", "-q", "main")                                # tracked on the base branch
        self.write("config/local.json", "{}\n")
        self.write("sparse.txt", "kept by the index\n")
        self.git("add", "config/local.json", "sparse.txt")
        self.git("commit", "-q", "-m", "tracked files")
        self.git("checkout", "-q", "feature/x")
        self.git("rebase", "-q", "main")
        self.write(".gitignore", "__pycache__/\nconfig/\n")            # tracked, yet matches .gitignore
        self.git("commit", "-q", "-am", "ignore config")
        self.git("update-index", "--skip-worktree", "sparse.txt")
        (self.repo / "sparse.txt").unlink()                               # sparse: not on disk
        self.write(".agent-kit/notes.md", "local notes\n")                # kit files are never the change
        self.write(".agent-kit/project.md", PROFILE + "\n- a local edit\n")
        before = self.git_dir_state()
        self.start()
        diff = (self.run_dir() / "pr.diff").read_text()
        self.assertNotIn("config/local.json", diff)
        self.assertNotIn("sparse.txt", diff)
        self.assertNotIn(".agent-kit", diff)
        self.assertIn("refund", diff)
        self.assertEqual(self.git_dir_state(), before)
        self.assertFalse((self.repo / "sparse.txt").exists())             # the work tree was not written

    def test_a_submodule_that_is_not_checked_out_is_not_a_deletion(self):
        sub = self.tmp / "sub"
        sub.mkdir()
        for args in (("init", "-q"), ("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty",
                                      "-m", "lib")):
            subprocess.run(["git", *args], cwd=sub, check=True)
        self.git("checkout", "-q", "main")
        self.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "vendor/lib")
        self.git("commit", "-q", "-m", "submodule")
        self.git("checkout", "-q", "feature/x")
        self.git("rebase", "-q", "main")
        self.git("submodule", "deinit", "-q", "-f", "vendor/lib")         # as in a fresh clone: an empty folder
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.start()
        diff = (self.run_dir() / "pr.diff").read_text()
        self.assertNotIn("vendor/lib", diff)
        self.assertIn("refund", diff)

    def test_non_utf8_text_and_accented_file_names_do_not_stop_the_review(self):
        (self.repo / "notes.txt").write_bytes("café = 1\n".encode("latin-1"))
        self.write("café.py", "X = 1\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "latin-1 notes")
        self.start()
        diff = (self.run_dir() / "pr.diff").read_bytes()
        self.assertIn("b/café.py".encode(), diff)                         # the real name, not "caf\303\251.py"
        self.assertIn("café = 1".encode("latin-1"), diff)                 # the file's own bytes, not �

    def test_the_review_diff_of_a_binary_change_reverses_to_the_base(self):
        (self.repo / "logo.bin").write_bytes(bytes(range(256)) * 8)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "a binary file")
        self.start()
        diff = self.run_dir() / "pr.diff"
        self.assertIn(b"GIT binary patch", diff.read_bytes())
        r = subprocess.run(["git", "apply", "--check", "-R", str(diff)], cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_patches_of_non_utf8_files_still_apply(self):
        (self.repo / "notes.txt").write_bytes("café = 1\n".encode("latin-1"))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "latin-1 notes")
        self.start()
        self.write_findings([finding("F1")])
        self.set_report(1, report([verdict("F1")]))
        self.env["FAKE_APPEND_LATIN1"] = "notes.txt"
        self.env["FAKE_WRITE_BINARY"] = "fixture.bin"
        self.assertEqual(self.pr("verify").returncode, 10)
        d = self.run_dir()
        patch = d / "round-1.verifier-files.patch"
        self.assertIn("maçã = 2".encode("latin-1"), patch.read_bytes())
        self.assertIn(b"GIT binary patch", patch.read_bytes())            # a binary file applies from the patch too
        r = subprocess.run(["git", "apply", "--check", str(patch)], cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)                       # applies on the reviewed tree
        subprocess.run(["git", "apply", str(patch)], cwd=self.repo, check=True)
        self.assertEqual((self.repo / "fixture.bin").read_bytes(), bytes(range(256)) * 4)
        (self.repo / "fixture.bin").unlink()
        self.git("checkout", "--", "notes.txt")
        r = subprocess.run(["git", "apply", "--check", "-R", str(d / "pr.diff")], cwd=self.repo, capture_output=True,
                           text=True)
        self.assertEqual(r.returncode, 0, r.stderr)                       # and the review diff reverses to the base

    def test_verify_and_status_never_pick_another_sessions_run(self):
        a = {**self.env, "CLAUDE_CODE_SESSION_ID": "session-a"}
        b = {**self.env, "CLAUDE_CODE_SESSION_ID": "session-b"}
        self.assertEqual(self.pr("start", "--host", "claude", env=a).returncode, 0)
        run_a = self.run_dir()
        self.assertEqual(self.pr("start", "--host", "claude", env=b).returncode, 0)   # newer, another session
        run_b = self.run_dir()
        self.assertNotEqual(run_a, run_b)
        self.assertIn(f"run: {run_a}", self.pr("status", env=a).stdout)
        self.assertIn(f"run: {run_b}", self.pr("status", env=b).stdout)
        r = self.pr("status")                                             # outside any agent session
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("--run", r.stderr)
        self.assertIn(f"run: {run_a}", self.pr("status", "--run", str(run_a)).stdout)

    def test_outside_a_session_a_run_is_picked_only_when_it_is_the_only_one(self):
        self.assertEqual(self.pr("start", "--host", "claude").returncode, 0)          # by hand, no session
        first = self.run_dir()
        self.assertIn(f"run: {first}", self.pr("status").stdout)
        st = json.loads((first / "state.json").read_text())
        del st["session"]                                                 # a run from before sessions were recorded
        (first / "state.json").write_text(json.dumps(st))
        self.assertIn(f"run: {first}", self.pr("status").stdout)
        self.assertEqual(self.pr("start", "--host", "claude").returncode, 0)          # a second one, also by hand
        r = self.pr("status")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("nothing says which one you mean", r.stderr)
        self.assertIn(f"--run {first.relative_to(self.repo)}", r.stderr)
        r = self.pr("verify")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn(f"run: {first}", self.pr("status", "--run", str(first)).stdout)

    def test_diffs_ignore_the_users_git_config(self):
        home = self.tmp / "home"                                          # the user's ~/.gitconfig
        home.mkdir()
        (home / ".gitconfig").write_text("[diff]\n\tnoprefix = true\n\texternal = false\n\trelative = true\n"
                                         "[color]\n\tui = always\n")
        self.env["HOME"] = str(home)
        self.start()
        diff = (self.run_dir() / "pr.diff").read_text()
        self.assertIn("diff --git a/app.py b/app.py", diff)
        self.assertNotIn("\x1b[", diff)

    def test_a_stale_codex_report_is_never_reused(self):
        self.start()
        self.write_findings([finding("F1")])
        self.set_report(1, report([verdict("F1")]))
        self.assertEqual(self.pr("verify").returncode, 10)
        self.set_report(2, report([verdict("F1")]))
        self.env["FAKE_NO_OUTPUT"] = "1"                                  # codex exits 0 and writes nothing
        r = self.pr("verify")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("no valid JSON report", r.stderr)
        self.assertEqual(self.state()["round"], 1)

    def test_network_without_domains_is_a_warning(self):
        self.write(".agent-kit/project.md", PROFILE.replace("language: en", "language: en\nverifier_network: true"))
        r = self.pr("start", "--host", "claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("without `verifier_domains`", r.stderr)

    def test_a_committed_change_to_kit_files_is_reviewed(self):
        self.git("checkout", "-q", "main")                                  # the guard is on the base branch
        self.write(".agent-kit/guard.json", '{"rules": [{"command": "git", "args": ["push"], "reason": "no"}]}')
        self.git("add", ".agent-kit/guard.json")
        self.git("commit", "-q", "-m", "guard")
        self.git("checkout", "-q", "feature/x")
        self.git("rebase", "-q", "main")
        self.write(".agent-kit/guard.json", '{"rules": []}')               # the branch empties the guard
        self.git("commit", "-q", "-am", "empty the guard")
        self.write(".agent-kit/notes.md", "local, untracked\n")
        self.start()
        diff = (self.run_dir() / "pr.diff").read_text()
        self.assertIn(".agent-kit/guard.json", diff)
        self.assertNotIn(".agent-kit/notes.md", diff)

    def test_a_branch_cannot_choose_its_own_base(self):
        self.write(".agent-kit/project.md", PROFILE.replace("base_branch: main", "base_branch: feature/x"))
        self.git("commit", "-q", "-am", "the branch points the base at itself")
        self.write("app.py", (self.repo / "app.py").read_text() + "# more\n")
        self.start()
        self.assertEqual(self.state()["base"], "main")
        self.assertIn("refund", (self.run_dir() / "pr.diff").read_text())

    def test_an_explicit_base_works_without_a_default_branch(self):
        self.git("branch", "-m", "main", "trunk")
        r = self.pr("start", "--host", "claude")
        self.assertEqual(r.returncode, 2)
        self.assertIn("pass --base", r.stderr)
        r = self.pr("start", "--host", "claude", "--base", "trunk")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["base"], "trunk")

    def test_a_gitflow_trunk_is_chosen_with_base_not_by_the_branch_profile(self):
        self.replace_base_profile(None)                                   # main has no profile
        self.git("checkout", "-q", "-b", "develop", "main")
        self.write(".agent-kit/project.md", PROFILE.replace("base_branch: main", "base_branch: develop"))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "profile on develop")
        self.git("checkout", "-q", "feature/x")
        self.git("rebase", "-q", "develop")
        r = self.pr("start", "--host", "claude")
        self.assertIn("ignoring base_branch `develop`", r.stderr)          # a committed profile never sets the base
        r = self.pr("start", "--host", "claude", "--base", "develop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["base"], "develop")

    def test_a_sparse_file_missing_locally_keeps_the_base_version(self):
        self.git("checkout", "-q", "main")
        self.write("ghost.txt", "on the base\n")
        self.git("add", "ghost.txt")
        self.git("commit", "-q", "-m", "ghost")
        self.git("checkout", "-q", "feature/x")
        self.git("rebase", "-q", "main")
        self.git("update-index", "--cacheinfo", "100644,1111111111111111111111111111111111111111,ghost.txt")
        self.git("update-index", "--skip-worktree", "ghost.txt")         # a partial clone without the blob
        (self.repo / "ghost.txt").unlink()
        r = self.pr("start", "--host", "claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("not in the local object store", r.stderr)
        self.assertNotIn("ghost.txt", (self.run_dir() / "pr.diff").read_text())

    def test_a_branch_cannot_be_its_own_base_through_an_alias(self):
        self.replace_base_profile(None)                                   # nothing on main decides the base
        self.git("tag", "self-tag")
        for alias in ("feature/x~0", "refs/heads/feature/x", "self-tag", "@~1", "feature/x~1", "HEAD@{0}~1"):
            with self.subTest(alias=alias):
                self.write(".agent-kit/project.md", PROFILE.replace("base_branch: main", f"base_branch: {alias}"))
                self.git("add", ".agent-kit/project.md")
                self.git("commit", "-q", "-m", f"base {alias}")
                self.git("tag", "-f", "self-tag")                         # the tag follows the branch
                r = self.pr("start", "--host", "claude")
                self.assertIn("ignoring base_branch", r.stderr)           # the alias is not the base: main is
                self.assertEqual(r.returncode, 2, r.stderr)               # and the branch's own profile is refused
                self.assertIn("arrives with the commits under review", r.stderr)
                r = self.pr("doctor", "--host", "claude", "--run-tests")
                self.assertIn("base branch: main", r.stdout)
                self.assertNotIn("(trusted profile): exit", r.stdout)     # the branch's command never ran

    def test_an_explicit_base_may_be_any_revision(self):
        r = self.pr("start", "--host", "claude", "--base", "HEAD~1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("refund", (self.run_dir() / "pr.diff").read_text())

    def test_a_boolean_base_branch_does_not_crash(self):
        self.replace_base_profile(None)
        self.write(".agent-kit/project.md", PROFILE.replace("base_branch: main", "base_branch: true"))
        r = self.pr("start", "--host", "claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_a_partial_clone_stops_with_a_clear_message_and_no_fetch(self):
        self.git("config", "uploadpack.allowFilter", "true")
        self.git("config", "uploadpack.allowAnySHA1InWant", "true")       # lets the test's own checkout fetch
        clone = self.tmp / "partial"
        self.git("checkout", "-q", "main")                                 # the clone's default branch is main
        subprocess.run(["git", "clone", "-q", "--filter=blob:none", "--no-checkout", f"file://{self.repo}",
                        str(clone)], check=True, capture_output=True)
        self.git("checkout", "-q", "feature/x")
        subprocess.run(["git", "checkout", "-q", "-b", "feature/x", "origin/feature/x"], cwd=clone, check=True,
                       capture_output=True)
        git_dir = clone / ".git"
        before = sorted((str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in git_dir.rglob("*") if p.is_file())
        r = subprocess.run([sys.executable, str(PR_REVIEW), "start", "--host", "claude"], cwd=clone,
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("partial clone", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        after = sorted((str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in git_dir.rglob("*") if p.is_file())
        self.assertEqual(after, before, "the kit wrote to the partial clone's .git (a lazy fetch?)")

    def test_a_file_ignored_between_rounds_leaves_the_snapshot(self):
        self.write("notes.txt", "draft\n")
        self.start()
        self.write(".gitignore", "__pycache__/\nnotes.txt\n")
        self.write_findings([finding("F1", priority="P3")])
        self.set_report(1, report([verdict("F1")]))
        self.assertEqual(self.pr("verify").returncode, 0)
        seen = json.loads((self.capture / "round-1.env.json").read_text())
        self.assertNotIn("notes.txt", seen["files"])

    def test_a_large_sparse_checkout_does_not_overflow_the_command_line(self):
        n = 30000                                                         # ids alone exceed macOS's 1 MB ARG_MAX
        entries = "".join(f"100644 {i:040x}\tsparse/f{i:05d}.txt\n" for i in range(1, n + 1))
        subprocess.run(["git", "update-index", "--index-info"], input=entries, cwd=self.repo, text=True, check=True)
        paths = "".join(f"sparse/f{i:05d}.txt\n" for i in range(1, n + 1))
        subprocess.run(["git", "update-index", "--skip-worktree", "--stdin"], input=paths, cwd=self.repo, text=True,
                       check=True)
        r = self.pr("start", "--host", "claude")
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        self.assertIn(f"{n} sparse file(s) are not in the local object store", r.stderr)

    def test_head_is_never_a_base(self):
        self.replace_base_profile(None)
        self.write(".agent-kit/project.md", PROFILE.replace("base_branch: main", "base_branch: HEAD"))
        r = self.pr("start", "--host", "claude")
        self.assertEqual(r.returncode, 2)
        self.assertIn("cannot be the base", r.stderr)

    def test_a_tracked_ignored_file_behind_a_symlink_does_not_stop_the_run(self):
        self.git("checkout", "-q", "main")
        self.write("vendor/lib/data.json", "{}\n")
        self.git("add", "vendor/lib/data.json")
        self.git("commit", "-q", "-m", "vendor")
        self.git("checkout", "-q", "feature/x")
        self.git("rebase", "-q", "main")
        self.write(".gitignore", "__pycache__/\nvendor/\n")
        self.git("commit", "-q", "-am", "ignore vendor")
        import shutil
        shutil.rmtree(self.repo / "vendor")
        (self.tmp / "elsewhere" / "lib").mkdir(parents=True)
        (self.repo / "vendor").symlink_to(self.tmp / "elsewhere")
        self.start()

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
        self.replace_base_profile(PROFILE.replace(
            "language: en", "language: en\nworktree_links: deps\nsetup_command: mkdir -p build && touch build/setup-ran"))
        self.write("deps/lib.txt", "a dependency the copy needs\n")          # after: main does not ignore deps/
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


# The temp folder every user and process shares. Commands must not write there.
SHARED_TMP = "/private/tmp" if sys.platform == "darwin" else "/tmp"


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

    def test_doctor_runs_the_tests_in_a_copy_and_cannot_write_into_the_checkout(self):
        target = self.repo / "doctor-escaped.txt"
        cmd = f"{{ echo x > '{target}'; }} 2>/dev/null; test -f app.py && echo ran-in-$(basename $(pwd))"
        self.replace_base_profile(PROFILE.replace("python3 -c 'print(42)'", cmd))
        r = self.pr("doctor", "--host", "claude", "--run-tests")
        self.assertIn("(trusted profile): exit 0", r.stdout, r.stdout + r.stderr)
        self.assertIn("ran-in-repo", r.stdout)                            # the copy has the project's files
        self.assertFalse(target.exists(), "the doctor's test command wrote into the user's checkout")
        self.assertEqual(len(self.worktrees()), 1)                        # no extra worktree left behind
        self.assertEqual(self.git("status", "--porcelain"), "")           # and no run folder or file in the checkout

        shared = Path(SHARED_TMP) / f"agent-kit-escape-{self.tmp.name}"
        self.addCleanup(lambda: shared.unlink(missing_ok=True))
        code, out = xv.run_isolated(f'echo own > "$TMPDIR/own" && cat "$TMPDIR/own" && echo "$TMPDIR"', self.repo,
                                    {"timeout_minutes": 1}, 60)
        self.assertEqual(code, 0, out)
        private = Path(out.splitlines()[-1])
        self.assertIn("agent-kit-tmp-", private.name)
        self.assertFalse(private.exists(), "the private temp folder outlived the command")
        code, out = xv.run_isolated(f"echo x > '{shared}'", self.repo, {"timeout_minutes": 1}, 60)
        if sys.platform == "darwin":
            self.assertNotEqual(code, 0)              # refused
        else:
            self.assertEqual(code, 0, out)            # Linux: /tmp inside is the command's own folder, so it works...
        self.assertFalse(shared.exists(), "a command wrote into the shared temp folder")      # ...and never lands here

    def test_the_linux_sandbox_mounts_in_the_order_that_keeps_the_checkout_read_only(self):
        """bwrap_args is plain data, so the order is checked on every system: a later mount covers an earlier one."""
        private, copy = self.tmp / "private", self.tmp / "copy"
        private.mkdir()
        copy.mkdir()
        sock = "/home/someone/.agent/sock"
        args = xv.bwrap_args([str(self.tmp), str(self.tmp / "missing")], False, protect=[self.repo],
                             own=[copy, private], private=private, chdir=copy, sockets=[sock])
        text = " ".join(args)
        order = [text.index(x) for x in ("--ro-bind / /", "--tmpfs /run", f"--bind {private} /tmp",
                                         f"--bind {self.tmp} {self.tmp}", f"--ro-bind {self.repo} {self.repo}",
                                         f"--bind {copy} {copy}", f"--ro-bind /dev/null {sock}")]
        self.assertEqual(order, sorted(order), text)      # read-only, hidden, wider to narrower, socket masks last
        self.assertNotIn("missing", text)                                 # a folder that does not exist is skipped
        self.assertIn("--unshare-all", args)                              # own processes, IPC and network
        self.assertNotIn("--share-net", args)
        self.assertIn("--tmpfs /var/tmp", text)
        self.assertEqual(args[-3:], ["--new-session", "--die-with-parent", "--"])
        self.assertIn(f"--chdir {copy}", text)
        self.assertIn("--share-net", xv.bwrap_args([], True, own=[copy], private=private))

    def test_a_sandbox_that_never_starts_the_command_is_not_a_failing_command(self):
        """Told apart by the start mark, never by words in the output, in both directions."""
        real = xv.run_argv
        self.addCleanup(setattr, xv, "run_argv", real)
        xv.run_argv = lambda argv, cwd, timeout, env=None: (1, "bwrap: Can't mount proc on /newroot/proc")
        with self.assertRaises(SystemExit):                               # nothing ran: never a red test
            xv.run_isolated("python3 -c 'raise SystemExit(1)'", self.repo, {"timeout_minutes": 1}, 60)

        def started_then_failed(argv, cwd, timeout, env=None):
            self.assertTrue(argv[-1].startswith(xv.STARTED), argv[-1])    # the mark is the command's own first line
            Path(env["AGENT_KIT_STARTED"]).write_text("started")
            return 7, "FAILED test_x: setting up uid map: Permission denied"      # the test's own words
        xv.run_argv = started_then_failed
        code, out = xv.run_isolated("run-tests", self.repo, {"timeout_minutes": 1}, 60)
        self.assertEqual(code, 7)                                         # the command ran and failed: its exit code
        self.assertIn("setting up uid map", out)

    def test_the_start_mark_needs_the_commands_own_shell(self):
        """A shell that cannot start leaves no mark, so the run is not taken for a failing command."""
        real = xv.shell_argv
        self.addCleanup(setattr, xv, "shell_argv", real)
        xv.shell_argv = lambda cmd: [str(self.tmp / "no-such-shell"), "-c", cmd]
        with self.assertRaises(SystemExit):
            xv.run_isolated("exit 1", self.repo, {"timeout_minutes": 1}, 60)
        xv.shell_argv = real
        code, out = xv.run_isolated('echo "mark=[${AGENT_KIT_STARTED}]"; exit 3', self.repo, {"timeout_minutes": 1}, 60)
        self.assertEqual(code, 3, out)                                    # started, then failed on its own
        self.assertIn("mark=[]", out)                                     # and the command never sees the mark's path

    def test_the_socket_search_enters_git_folders_and_skips_only_the_documented_ones(self):
        import socket
        tree = self.tmp / "s"                                             # a short path: socket paths have a length limit
        made = {}
        for where in (".git", "src/app", "node_modules/pkg", "venv/site-packages", "a/b/c/d/e/f/g"):
            (tree / where).mkdir(parents=True)
            srv = socket.socket(socket.AF_UNIX)
            srv.bind(str(tree / where / "x.sock"))
            self.addCleanup(srv.close)
            made[where] = str(tree / where / "x.sock")
        found = xv.reachable_sockets([(str(tree), xv.MOUNTED_SCAN)])
        self.assertIn(made[".git"], found)                                # git keeps fsmonitor--daemon.ipc there
        self.assertIn(made["src/app"], found)
        self.assertNotIn(made["node_modules/pkg"], found)                 # documented: these trees are not entered
        self.assertNotIn(made["venv/site-packages"], found)
        self.assertNotIn(made["a/b/c/d/e/f/g"], found)                    # documented: deeper than the search goes
        self.assertEqual(xv.SCAN_SKIP, {"node_modules", "site-packages", "__pycache__"})      # the README lists these

    def test_the_shared_temp_folder_can_never_be_made_writable(self):
        for bad in (SHARED_TMP, "/", SHARED_TMP + "/"):
            self.assertIn("shared temp folder", xv.shared_temp_problem(bad), bad)
            with self.assertRaises(SystemExit):
                xv.run_isolated("true", self.repo, {"timeout_minutes": 1, "sandbox_write_paths": [bad]}, 60)
        self.assertEqual(xv.shared_temp_problem(SHARED_TMP + "/my-tool-cache"), "")     # a folder inside it is fine
        self.assertEqual(xv.shared_temp_problem("~/.npm"), "")
        self.assertTrue(any("shared temp folder" in x for x in xv.profile_problems(
            {"base_branch": "main", "sandbox_write_paths": f"~/.npm, {SHARED_TMP}"})))

    def test_commands_cannot_signal_the_hosts_processes(self):
        """Linux also hides them (own process namespace). macOS has no namespaces: the list stays visible."""
        sentinel = subprocess.Popen(["sleep", "300"])
        self.addCleanup(lambda: (sentinel.kill(), sentinel.wait()))
        probe = (f"kill -TERM {sentinel.pid} 2>/dev/null; "
                 "sleep 30 & kill -TERM $! && wait $!; echo own-child-exit=$?; "      # its own processes still obey it
                 f"if [ -e /proc/{sentinel.pid}/cmdline ]; then echo CAN-SEE; fi; "
                 "if [ -d /proc/1 ]; then echo processes=$(ls /proc | grep -c '^[0-9]'); fi")
        code, out = xv.run_isolated(probe, self.repo, {"timeout_minutes": 1}, 60)
        self.assertEqual(code, 0, out)
        time.sleep(0.3)
        self.assertIsNone(sentinel.poll(), "a command inside the sandbox stopped a process outside it")
        self.assertIn("own-child-exit=143", out)                          # 128 + SIGTERM: the signal reached its child
        if sys.platform == "linux":
            self.assertNotIn("CAN-SEE", out)
            self.assertLess(int(out.split("processes=")[1].split()[0]), 10, out)     # only the command's own

    def test_commands_cannot_reach_the_hosts_unix_sockets(self):
        import socket
        home_dir = Path.home() / f".akt-{os.getpid()}"                    # short: socket paths have a length limit
        home_dir.mkdir()
        self.addCleanup(shutil.rmtree, home_dir, ignore_errors=True)
        cache = home_dir / "cache"                                       # listed in sandbox_write_paths below
        deep = self.repo / "tmp" / "sockets"                              # inside the user's checkout
        for d in (cache / "a" / "b", deep):
            d.mkdir(parents=True)
        places = {"home": home_dir / "svc.sock", "shared-tmp": Path(SHARED_TMP) / f"akt-{os.getpid()}.sock",
                  "writable-cache": cache / "a" / "b" / "daemon.sock", "checkout": deep / "app.sock",
                  "git-dir": self.repo / ".git" / "fsmonitor--daemon.ipc"}
        runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
        if runtime.is_dir() and os.access(runtime, os.W_OK):
            places["session"] = runtime / f"akt-{os.getpid()}.sock"
        servers = []
        for where, path in places.items():
            srv = socket.socket(socket.AF_UNIX)
            srv.bind(str(path))
            srv.listen(1)
            servers.append(srv)
            self.addCleanup(path.unlink, missing_ok=True)
        targets = {k: str(v) for k, v in places.items()}
        if sys.platform == "linux":                                       # abstract sockets exist only on Linux
            abstract = socket.socket(socket.AF_UNIX)
            abstract.bind("\0akt-%d" % os.getpid())
            abstract.listen(1)
            servers.append(abstract)
            targets["abstract"] = "\\0akt-%d" % os.getpid()
        for srv in servers:
            self.addCleanup(srv.close)
        probe = ("import socket\n"
                 f"for where, path in {targets!r}.items():\n"
                 "    s = socket.socket(socket.AF_UNIX)\n"
                 "    try:\n"
                 "        s.connect(path.replace('\\\\0', '\\0'))\n"
                 "        print('REACHED', where)\n"
                 "    except OSError as e:\n"
                 "        print('blocked', where, type(e).__name__)\n"
                 "mine = socket.socket(socket.AF_UNIX)\n"                # a socket the command makes in its own copy
                 "mine.bind('mine.sock')\n"
                 "mine.listen(1)\n"
                 "socket.socket(socket.AF_UNIX).connect('mine.sock')\n"
                 "print('own socket ok')\n"
                 "print('localhost', socket.gethostbyname('localhost'))\n")
        copy = self.tmp / "copy"
        copy.mkdir()
        (copy / "probe.py").write_text(probe)
        meta = {"timeout_minutes": 1, "sandbox_write_paths": [str(cache)]}
        # the checkout and the cache are mounted again after the whole file system: their sockets must stay covered
        code, out = xv.run_isolated(f"python3 probe.py && echo x > '{cache}/written'", copy, meta, 60,
                                    protect=[self.repo])
        self.assertEqual(code, 0, out)
        self.assertNotIn("REACHED", out)
        self.assertEqual(out.count("blocked"), len(targets), out)
        self.assertIn("own socket ok", out)                               # its own sockets keep working
        self.assertIn("localhost 127.0.0.1", out)                         # smoke check only: localhost is in the hosts file
        self.assertTrue((cache / "written").exists())                     # the cache folder itself stays writable
        for where in ("SSH_AUTH_SOCK", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "DOCKER_HOST"):
            env = {**os.environ, where: "/run/user/0/x"}
            code, out = xv.run_isolated(f'echo "[${{{where}}}]"', self.repo, {"timeout_minutes": 1}, 60, env=env)
            self.assertIn("[]", out, where)                               # the pointer to the session is gone

    @unittest.skipUnless(sys.platform == "darwin", "the allowed-socket list is part of the macOS profile")
    def test_on_macos_a_socket_outside_the_copy_is_reachable_only_when_its_path_is_listed(self):
        import socket
        folder = Path.home() / f".akt-{os.getpid()}-x"                    # short, outside the copy
        folder.mkdir()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        path = (folder / "svc.sock").resolve()
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(str(path))
        srv.listen(2)
        self.addCleanup(srv.close)
        probe = ("python3 -c \"import socket; s = socket.socket(socket.AF_UNIX); "
                 f"s.connect('{path}'); print('REACHED')\"")
        code, out = xv.run_isolated(probe, self.repo, {"timeout_minutes": 1}, 60)
        self.assertNotEqual(code, 0, out)                                 # not listed: the connect is refused
        self.assertIn("PermissionError", out)
        listed = xv.MAC_SYSTEM_SOCKETS
        self.addCleanup(setattr, xv, "MAC_SYSTEM_SOCKETS", listed)
        xv.MAC_SYSTEM_SOCKETS = (*listed, str(path))
        code, out = xv.run_isolated(probe, self.repo, {"timeout_minutes": 1}, 60)
        self.assertEqual(code, 0, out)                                    # listed: the same connect goes through
        self.assertIn("REACHED", out)
        self.assertEqual(listed, ("/private/var/run/mDNSResponder",))     # the README names exactly this one

    def test_a_protected_checkout_stays_read_only_even_inside_a_writable_folder(self):
        target = self.repo / "escaped.txt"
        meta = {"timeout_minutes": 1, "sandbox_write_paths": [str(self.tmp)]}     # contains the checkout
        copy = self.tmp / "copy"
        copy.mkdir()
        code, _ = xv.run_isolated(f"echo x > '{target}'", copy, meta, 60, protect=[self.repo])
        self.assertNotEqual(code, 0)
        self.assertFalse(target.exists())
        code, out = xv.run_isolated("echo x > made.txt", copy, meta, 60, protect=[self.repo])
        self.assertEqual(code, 0, out)                                    # its own copy stays writable

    def test_isolation_can_be_turned_off_by_the_profile(self):
        target = self.repo / "escaped.txt"
        prof = PROFILE.replace("language: en", f"language: en\nisolate_commands: false\nsetup_command: echo x > '{target}'")
        self.replace_base_profile(prof)
        self.assertEqual(self.pr("start", "--host", "claude").returncode, 0)
        self.write_findings([finding("F1", priority="P3")])
        self.set_report(1, report([verdict("F1")]))
        self.assertEqual(self.pr("verify").returncode, 0)
        self.assertTrue(target.exists())


class IsolationInSharedTemp(Isolation):
    """The same checks with the user's checkout under the shared temp folder, which every process can write to."""
    base_dir = f"{SHARED_TMP}/agent-kit-tests"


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

    def test_run_tests_uses_the_trusted_profile(self):
        marker = self.repo / "branch-command-ran"
        self.write(".agent-kit/project.md", PROFILE.replace("print(42)", f"open('{marker}', 'w')"))
        self.git("commit", "-q", "-am", "the branch changes the test command")
        r = self.pr("doctor", "--host", "claude", "--run-tests")
        self.assertIn("(trusted profile)", r.stdout)
        self.assertIn("print(42)", r.stdout)
        self.assertFalse(marker.exists(), "doctor ran the command the branch chose")

    def test_an_empty_trusted_test_command_is_not_reported_as_passing(self):
        self.replace_base_profile(PROFILE.replace("test_command: \"python3 -c 'print(42)'\"\n", ""))
        self.write(".agent-kit/project.md", PROFILE)                   # the branch commits a command
        self.git("commit", "-q", "-am", "branch adds a test command")
        r = self.pr("doctor", "--host", "claude", "--run-tests")
        self.assertIn("the trusted profile has none, so nothing ran", r.stdout)
        self.assertNotIn("(trusted profile): exit 0", r.stdout)

    def test_run_tests_runs_the_base_command_when_the_local_profile_has_none(self):
        self.replace_base_profile(PROFILE.replace("print(42)", "raise SystemExit(3)"))   # the base's tests fail
        self.write(".agent-kit/project.md", PROFILE.replace("test_command: \"python3 -c 'print(42)'\"\n", ""))
        self.git("commit", "-q", "-am", "the branch removes the test command")
        r = self.pr("doctor", "--host", "claude", "--run-tests")
        self.assertIn("(trusted profile): exit 3", r.stdout, r.stdout + r.stderr)
        self.assertEqual(r.returncode, 1)                                 # not "ready"
        self.assertNotIn("doctor: ready", r.stdout)

    def test_doctor_runs_no_tests_without_a_trusted_base(self):
        self.git("branch", "-m", "main", "trunk")
        r = self.pr("doctor", "--host", "claude", "--run-tests")
        self.assertIn("not run: no trusted base", r.stdout)
        self.assertNotIn("(trusted profile): exit", r.stdout)
        r = self.pr("doctor", "--host", "claude", "--run-tests", "--base", "trunk")
        self.assertIn("(trusted profile): exit 0", r.stdout)

    def test_failing_test_command(self):
        self.write(".agent-kit/project.md", (self.repo / ".agent-kit/project.md").read_text()
                   .replace("print(42)", "raise SystemExit(3)"))
        r = self.pr("doctor", "--host", "claude", "--run-tests")
        self.assertEqual(r.returncode, 1)
        self.assertIn("exit 3", r.stdout)


if __name__ == "__main__":
    unittest.main()
