"""scripts/kit: Codex agent names must be unique across plugins, and codex-agents removes what it installed when the
source is gone. Runs on a copy of the kit, so the real one is never changed."""
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import KIT

AGENT = "---\nname: {name}\ndescription: Reviews {what}.\n---\nYou review {what}.\n"
TOML_ESCAPES = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", '"': '"', "\\": "\\"}


def toml_basic_string(toml, key):
    """The value of `key = "..."`, read by the TOML rules for a basic string; fails on anything TOML refuses (a raw
    control character, an unknown escape, a surrogate written as \\uD83D). Stands in for tomllib before Python 3.11."""
    m = re.search(rf'^{re.escape(key)} = "((?:[^"\\\n]|\\.)*)"$', toml, re.M)
    if not m:
        raise AssertionError(f"no one-line basic string for {key!r}")
    raw, out, i = m.group(1), [], 0
    while i < len(raw):
        c = raw[i]
        if c != "\\":
            if (ord(c) < 0x20 and c != "\t") or ord(c) == 0x7F or 0xD800 <= ord(c) <= 0xDFFF:
                raise AssertionError(f"character U+{ord(c):04X} is not allowed in a TOML string")
            out.append(c)
            i += 1
            continue
        e = raw[i + 1]
        if e in TOML_ESCAPES:
            out.append(TOML_ESCAPES[e])
            i += 2
        elif e in "uU":
            n = 4 if e == "u" else 8
            code = int(raw[i + 2:i + 2 + n], 16)
            if len(raw[i + 2:i + 2 + n]) != n or 0xD800 <= code <= 0xDFFF or code > 0x10FFFF:
                raise AssertionError(f"\\{e}{raw[i + 2:i + 2 + n]} is not a Unicode scalar value")
            out.append(chr(code))
            i += 2 + n
        else:
            raise AssertionError(f"\\{e} is not a TOML escape")
    return "".join(out)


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

    def test_a_description_with_emoji_and_accents_makes_valid_toml(self):
        text = 'Review 🔎 do código, "quoted" \\ path'
        r = self.kit_cmd("new", "agent", "core", "lens", "--description", text)
        self.assertEqual(r.returncode, 0, r.stderr)
        toml = (self.kit / "plugins" / "core" / "codex-agents" / "lens.toml").read_text(encoding="utf-8")
        self.assertEqual(toml_basic_string(toml, "description"), text)     # runs on every supported Python
        try:
            import tomllib                                                 # Python 3.11+: the real parser too
        except ImportError:
            tomllib = None
        if tomllib:
            self.assertEqual(tomllib.loads(toml)["description"], text)
        self.assertEqual(self.kit_cmd("check").returncode, 0)

    def test_generated_files_never_land_outside_their_folder(self):
        import json
        p = self.kit / "plugins" / "core" / "agents" / "evil.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("---\nname: ../../../../escaped\ndescription: x\n---\nbody\n")
        r = self.kit_cmd("build")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("kebab-case", r.stdout + r.stderr)
        self.assertEqual(list(self.tmp.rglob("escaped.toml")), [])
        p.unlink()
        mkt = self.kit / ".claude-plugin" / "marketplace.json"
        data = json.loads(mkt.read_text())
        outside = self.tmp / "outside"
        (outside / ".claude-plugin").mkdir(parents=True)
        (outside / ".claude-plugin" / "plugin.json").write_text('{"name": "outside"}')
        data["plugins"].append({"name": "outside", "source": "./../outside"})
        mkt.write_text(json.dumps(data))
        r = self.kit_cmd("build")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("resolves outside", r.stdout + r.stderr)
        self.assertFalse((outside / ".codex-plugin").exists())

    def test_no_write_or_removal_follows_a_link_out_of_its_place(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        core = self.kit / "plugins" / "core"

        def refused(what):
            for cmd in ("build", "check"):
                r = self.kit_cmd(cmd)
                self.assertNotEqual(r.returncode, 0, f"{cmd} accepted {what}")
                self.assertIn("own place", r.stdout + r.stderr, what)

        # the Codex manifest folder is a link
        shutil.move(str(core / ".codex-plugin"), str(self.tmp / "kept-manifest"))
        (core / ".codex-plugin").symlink_to(outside, target_is_directory=True)
        refused("a linked manifest folder")
        self.assertEqual(list(outside.iterdir()), [])
        (core / ".codex-plugin").unlink()
        shutil.move(str(self.tmp / "kept-manifest"), str(core / ".codex-plugin"))

        # the Codex catalog file is a link
        catalog = self.kit / ".agents" / "plugins" / "marketplace.json"
        catalog.unlink()
        catalog.symlink_to(outside / "catalog.json")
        refused("a linked catalog")
        self.assertFalse((outside / "catalog.json").exists())
        catalog.unlink()

        # the generated agents folder is a link to a folder holding someone else's .toml
        self.assertEqual(self.kit_cmd("build").returncode, 0)
        (outside / "theirs.toml").write_text('name = "theirs"\n')
        kept = self.tmp / "kept-agents"
        if (core / "codex-agents").exists():
            shutil.move(str(core / "codex-agents"), str(kept))
        (core / "codex-agents").symlink_to(outside, target_is_directory=True)
        refused("a linked agents folder")
        self.assertTrue((outside / "theirs.toml").exists(), "the build removed a file outside the kit")
        (core / "codex-agents").unlink()

        # a .toml in the real folder that the build did not write is never removed either
        (core / "codex-agents").mkdir()
        (core / "codex-agents" / "handmade.toml").write_text('name = "handmade"\n')
        r = self.kit_cmd("build")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("was not generated by the build", r.stdout + r.stderr)
        self.assertTrue((core / "codex-agents" / "handmade.toml").exists())

    def test_codex_agents_never_follows_a_link_or_a_path_from_its_record(self):
        import json
        self.agent("core", "reviewer")
        self.assertEqual(self.kit_cmd("build").returncode, 0)
        agents = self.dest / ".codex" / "agents"
        agents.mkdir(parents=True)
        marker = "# generated by agent-kit (scripts/kit build); edit the source, not this file\n"
        victim = self.tmp / "victim.toml"                                # generated-looking, outside the folder
        victim.write_text(marker)
        linked = self.tmp / "linked.toml"
        linked.write_text("mine\n")
        (agents / "reviewer.toml").symlink_to(linked)
        (agents / ".agent-kit-installed.json").write_text(json.dumps(["../../../victim.toml", "reviewer.toml"]))
        r = self.kit_cmd("codex-agents", "--repo", str(self.dest))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("symlink", r.stdout)
        self.assertEqual(linked.read_text(), "mine\n")                   # the copy did not go through the link
        self.assertTrue(victim.exists(), "a path in the record removed a file outside the agents folder")

    def live(self, body):
        """`kit test --live` on a copy of the kit whose live folder holds only these made-up cases (no model calls)."""
        live = self.kit / "tests" / "live"
        shutil.rmtree(live)
        live.mkdir()
        (live / "test_made_up.py").write_text("import unittest\n\n\nclass Made(unittest.TestCase):\n" + body)
        return self.kit_cmd("test", "--live")

    def test_live_says_what_ran_and_fails_when_nothing_did(self):
        ok = "    def test_claude(self):\n        pass\n"
        skip = "    def test_codex(self):\n        self.skipTest('the core plugin is not installed in Codex')\n"
        fail = "    def test_claude(self):\n        self.fail('guard did not refuse')\n"
        r = self.live(skip.replace("test_codex", "test_claude") + skip)           # every case skipped
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("live: no case ran, so nothing was verified", r.stdout)
        self.assertIn("live: NOT TESTED  Made.test_codex (skipped: the core plugin is not installed in Codex)", r.stdout)
        r = self.live(ok + skip)                                                 # one ran, one did not
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("live: ok          Made.test_claude", r.stdout)
        self.assertIn("live: NOT TESTED  Made.test_codex", r.stdout)
        r = self.live(fail + skip)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("live: FAILED      Made.test_claude", r.stdout)

    def test_live_reports_ok_only_for_a_case_unittest_recorded_as_passed(self):
        body = "    def test_claude(self):\n        pass\n"
        class_skip = ("    @classmethod\n    def setUpClass(cls):\n"
                      "        raise unittest.SkipTest('claude CLI not installed')\n\n")
        r = self.live(class_skip + body)                                         # the body never runs
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("live: NOT TESTED  Made.test_claude (did not run: claude CLI not installed)", r.stdout)
        self.assertNotIn("live: ok", r.stdout)
        sub = ("    def test_claude(self):\n        for n in (1, 2):\n            with self.subTest(n=n):\n"
               "                self.assertEqual(n, 1)\n")
        r = self.live(sub)                                                       # one subTest fails
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("live: FAILED      Made.test_claude", r.stdout)
        self.assertNotIn("live: ok", r.stdout)
        class_error = "    @classmethod\n    def setUpClass(cls):\n        raise RuntimeError('boom')\n\n"
        r = self.live(class_error + body)                                        # the class cannot start
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("live: FAILED      Made.test_claude (did not run: RuntimeError: boom)", r.stdout)
        self.assertNotIn("live: ok", r.stdout)
        teardown = "    @classmethod\n    def tearDownClass(cls):\n        raise RuntimeError('cleanup failed')\n\n"
        r = self.live(teardown + body)                                           # passes, then the class fails
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("live: FAILED      Made.test_claude (passed, then its class or module failed: RuntimeError: "
                      "cleanup failed)", r.stdout)
        self.assertNotIn("live: ok", r.stdout)
        expected = "    @unittest.expectedFailure\n    def test_claude(self):\n        self.fail('known gap')\n"
        r = self.live(expected)                                                  # it ran, and it did not pass
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("live: EXPECTED FAILURE  Made.test_claude", r.stdout)
        self.assertNotIn("live: ok", r.stdout)                                   # `ok` is only for a case that passed
        self.assertNotIn("NOT TESTED", r.stdout)
        passing = "\n    def test_codex(self):\n        pass\n"
        r = self.live(expected + passing)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.count("live: ok"), 1)
        self.assertIn("live: ok          Made.test_codex", r.stdout)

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
