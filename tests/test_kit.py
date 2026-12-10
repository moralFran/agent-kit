"""scripts/kit: Codex agent names must be unique across plugins, and codex-agents removes what it installed when the
source is gone. Runs on a copy of the kit, so the real one is never changed."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import KIT

AGENT = "---\nname: {name}\ndescription: Reviews {what}.\n---\nYou review {what}.\n"


class Kit(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kit-copy-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.kit = self.tmp / "kit"
        shutil.copytree(KIT, self.kit, ignore=shutil.ignore_patterns(".git", ".test-tmp", "__pycache__"))
        self.dest = self.tmp / "target"

    def kit_cmd(self, *args):
        return subprocess.run([sys.executable, str(self.kit / "scripts" / "kit"), *args], cwd=self.kit,
                              capture_output=True, text=True)

    def agent(self, plugin, name, what="code"):
        p = self.kit / "plugins" / plugin / "agents" / f"{name}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(AGENT.format(name=name, what=what))
        return p

    def test_the_same_agent_name_in_two_plugins_is_refused(self):
        self.agent("core", "reviewer")
        self.agent("kit-dev", "reviewer", what="skills")
        r = self.kit_cmd("build")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("defined twice", r.stdout + r.stderr)
        r = self.kit_cmd("codex-agents", "--repo", str(self.dest))
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.dest / ".codex" / "agents" / "reviewer.toml").exists())

    def test_codex_agents_removes_what_it_installed_when_the_source_is_gone(self):
        src = self.agent("core", "reviewer")
        self.assertEqual(self.kit_cmd("build").returncode, 0)
        agents = self.dest / ".codex" / "agents"
        agents.mkdir(parents=True)
        (agents / "mine.toml").write_text('name = "mine"\n')            # written by the user, never touched
        r = self.kit_cmd("codex-agents", "--repo", str(self.dest))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((agents / "reviewer.toml").exists())
        src.unlink()
        self.assertEqual(self.kit_cmd("build").returncode, 0)
        r = self.kit_cmd("codex-agents", "--repo", str(self.dest))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("removed 1", r.stdout)
        self.assertFalse((agents / "reviewer.toml").exists())
        self.assertTrue((agents / "mine.toml").exists())


if __name__ == "__main__":
    unittest.main()
