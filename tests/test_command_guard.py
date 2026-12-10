"""command_guard.py: parsing of compound and wrapped commands, policy rules, the hook contract, fail-closed."""
import json
import unittest

from helpers import KIT, RepoCase

GUARD = KIT / "plugins" / "core" / "skills" / "command-guard" / "scripts" / "command_guard.py"
POLICY = {"rules": [
    {"id": "git-write", "command": "git",
     "args": [["add", "commit", "push", "pull", "stash", "checkout", "switch", "merge", "rebase", "reset", "revert",
               "cherry-pick", "clean", "rm", "mv", "apply", "am", "tag", "restore"]],
     "reason": "Git is read-only for agents."},
    {"id": "git-branch-write", "command": "git", "args": ["branch"], "flags": ["-d", "-D", "-m", "-M", "--delete"],
     "reason": "Git is read-only for agents."},
    {"id": "deploy", "command": "make", "any": ["firebase-deploy*", "deploy-*", "release-*", "*-rollback"],
     "reason": "Deploys need a person."},
    {"id": "firebase-deploy", "command": "firebase", "args": [["deploy", "functions:delete"]],
     "reason": "Use the make targets, run by a person."},
    {"id": "gcloud-write", "command": "gcloud", "any": ["deploy", "delete"], "reason": "Read-only cloud access."},
    {"id": "bare-flutter", "command": ["flutter", "dart"], "reason": "Use fvm flutter / fvm dart."}]}

BLOCKED = [
    "git push", "git push origin main", "git -C /tmp/x commit -m 'x'", "git -c user.name=x commit -am y",
    "make test && git push", "make test; git stash", "make test || git reset --hard", "true | git add -A",
    "bash -c 'git commit -m x'", "sh -lc \"cd app && git checkout main\"", "echo $(git stash)", "echo `git tag v1`",
    "FOO=1 git push", "env GIT_DIR=x git push", "sudo git push", "(cd lib && git restore .)",
    "git branch -D old", "make firebase-deploy-cf NAME=fn", "make NAME=fn firebase-deploy-cf", "make -C . deploy-landing",
    "make release-stores NOTES=x", "make functions-rollback VERSION=1", "firebase deploy --only rules",
    "npx firebase deploy --only functions", "npx -y firebase-tools@13 deploy", "gcloud functions deploy x",
    "gcloud run services delete svc --region us", "flutter test", "dart format lib", "eval 'git push'",
    "git status\ngit push",
]
ALLOWED = [
    "git status", "git log --oneline -5", "git diff HEAD~1", "git branch", "git branch -a", "git show HEAD",
    "make test-functions TEST=x", "make flutter-test", "make functions-version-stamp SUMMARY=x", "fvm flutter test",
    "fvm dart format lib/x.dart", "echo 'git push is forbidden'", "gcloud logging read 'x' --limit 5",
    "firebase emulators:start", "ls -la && cat README.md", "python3 -c 'print(1)'", "grep -rn 'git push' docs",
]


class Guard(RepoCase):
    def setUp(self):
        super().setUp()
        self.write(".agent-kit/guard.json", json.dumps(POLICY))

    def check(self, line):
        return self.run_script(GUARD, "check", "--", line)

    def hook(self, payload):
        r = self.run_script(GUARD, "hook", stdin=json.dumps(payload))
        return r, (json.loads(r.stdout) if r.stdout.strip() else None)

    def test_blocked_commands(self):
        for line in BLOCKED:
            with self.subTest(line=line):
                r = self.check(line)
                self.assertEqual(r.returncode, 1, f"{line!r} was allowed: {r.stdout}{r.stderr}")
                self.assertIn("Blocked", r.stdout)

    def test_allowed_commands(self):
        for line in ALLOWED:
            with self.subTest(line=line):
                r = self.check(line)
                self.assertEqual(r.returncode, 0, f"{line!r} was blocked: {r.stdout}{r.stderr}")

    def test_hook_denies_with_the_reason_in_both_tools_shape(self):
        r, out = self.hook({"tool_name": "Bash", "cwd": str(self.repo), "tool_input": {"command": "git push"}})
        self.assertEqual(r.returncode, 0)
        spec = out["hookSpecificOutput"]
        self.assertEqual(spec["permissionDecision"], "deny")
        self.assertIn("Git is read-only for agents.", spec["permissionDecisionReason"])
        self.assertIn("[git-write]", spec["permissionDecisionReason"])

    def test_hook_allows_silently_and_accepts_list_commands(self):
        r, out = self.hook({"tool_name": "Bash", "cwd": str(self.repo), "tool_input": {"command": "git status"}})
        self.assertIsNone(out)
        r, out = self.hook({"tool_name": "Bash", "cwd": str(self.repo),
                            "tool_input": {"command": ["bash", "-lc", "git push"]}})
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_no_policy_means_no_guard(self):
        (self.repo / ".agent-kit" / "guard.json").unlink()
        r, out = self.hook({"tool_name": "Bash", "cwd": str(self.repo), "tool_input": {"command": "git push"}})
        self.assertIsNone(out)
        self.assertEqual(r.returncode, 0)

    def test_fails_closed_on_a_broken_policy_or_command(self):
        self.write(".agent-kit/guard.json", "{not json")
        r, out = self.hook({"tool_name": "Bash", "cwd": str(self.repo), "tool_input": {"command": "ls"}})
        self.assertEqual(r.returncode, 2)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.write(".agent-kit/guard.json", json.dumps(POLICY))
        r, out = self.hook({"tool_name": "Bash", "cwd": str(self.repo), "tool_input": {"command": "echo 'unclosed"}})
        self.assertEqual(r.returncode, 2)
        self.assertIn("could not check", out["hookSpecificOutput"]["permissionDecisionReason"])

    def test_policy_with_unknown_keys_is_rejected(self):
        self.write(".agent-kit/guard.json", json.dumps({"rules": [{"command": "git", "reason": "r", "decison": "x"}]}))
        r = self.check("git status")
        self.assertEqual(r.returncode, 2)
        self.assertIn("unknown keys", r.stderr)


if __name__ == "__main__":
    unittest.main()
