"""change_explorer.py: facts from git, import graph, analysis validation, node marking and the rendered page."""
import json
import re
import unittest

from helpers import KIT, PROFILE, RepoCase

CE = KIT / "plugins" / "core" / "skills" / "change-explorer" / "scripts" / "change_explorer.py"


class Explorer(RepoCase):
    def setUp(self):
        super().setUp()
        # a small package: service imports app, a test imports service, an unrelated module
        self.git("checkout", "-q", "main")                     # the package exists before the branch's change
        self.write("pkg/__init__.py", "")
        self.write("pkg/service.py", "from app import pay\n\n\ndef checkout(t):\n    return pay(t, 10)\n")
        self.write("pkg/unrelated.py", "X = 1\n")
        self.write("tests/test_service.py", "from pkg.service import checkout\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "package")
        self.git("checkout", "-q", "feature/x")
        self.git("merge", "-q", "--no-edit", "main")
        self.write("app.py", (self.repo / "app.py").read_text() + "\n\ndef fee(total):\n    return total * 0.02\n")
        self.git("commit", "-q", "-am", "add fee")

    def test_non_utf8_text_and_accented_names_are_read(self):
        (self.repo / "notes.txt").write_bytes("café = 1\n".encode("latin-1"))
        self.write("café.py", "from app import fee\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "latin-1 and accents")
        paths = {f["path"] for f in self.facts()["files"]}
        self.assertIn("café.py", paths)
        self.assertIn("notes.txt", paths)
        self.assertTrue(all((self.repo / p).exists() for p in paths), paths)

    def ce(self, *args):
        return self.run_script(CE, *args)

    def facts(self, *args):
        r = self.ce("facts", *args)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.run = sorted((self.repo / ".agent-kit" / "runs").glob("explorer-*"))[-1]
        return json.loads((self.run / "facts.json").read_text())

    def analysis(self, **over):
        a = {"model": "m", "tool": "t", "summary": "Adds a fee.", "flows": [{"title": "Payment", "nodes": [
            {"id": "app", "label": "app", "role": "payment helpers", "kind": "module", "files": ["app.py"],
             "evidence": [{"file": "app.py", "line": 1}]},
            {"id": "svc", "label": "service", "role": "checkout", "kind": "service", "files": ["pkg/service.py"]},
            {"id": "x", "label": "unrelated", "role": "constants", "kind": "module", "files": ["pkg/unrelated.py"]},
            {"id": "db", "label": "ledger", "role": "store", "kind": "store", "review": True}],
            "edges": [{"from": "svc", "to": "app", "label": "calls"}]}],
             "risks": [{"priority": "P2", "title": "r", "why": "w", "evidence": [{"file": "app.py", "line": 2}]}],
             "checks": [{"what": "c", "how": "pytest", "where": "local"}]}
        a.update(over)
        (self.run / "analysis.json").write_text(json.dumps(a))
        return a

    def test_facts_cover_the_branch_with_imports_and_tests(self):
        f = self.facts()
        self.assertEqual(f["kind"], "branch")
        paths = {x["path"] for x in f["files"]}
        self.assertIn("app.py", paths)
        self.assertTrue(all("hunks" in x for x in f["files"]))
        near = {n["path"]: n for n in f["deps"]["nodes"]}
        self.assertTrue(near["app.py"]["changed"])
        self.assertIn("pkg/service.py", near)                  # imports app
        self.assertNotIn("pkg/unrelated.py", near)
        self.assertIn(["pkg/service.py", "app.py"], f["deps"]["edges"])
        self.assertNotIn(".agent-kit/runs", self.git("status", "--porcelain"))

    def test_single_commit(self):
        f = self.facts("--commit", "HEAD")
        self.assertEqual(f["kind"], "commit")
        self.assertEqual(f["title"], "add fee")
        self.assertEqual([x["path"] for x in f["files"]], ["app.py"])

    def test_render_marks_nodes_from_facts_and_embeds_safely(self):
        self.facts()
        self.analysis(summary="Adds a fee. </script><script>alert(1)</script>")
        r = self.ce("render")
        self.assertEqual(r.returncode, 0, r.stderr)
        page = (self.run / "report.html").read_text()
        self.assertNotIn("</script><script>alert", page)
        data = json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>', page, re.S).group(1))
        status = {n["id"]: n["status"] for n in data["analysis"]["flows"][0]["nodes"]}
        self.assertEqual(status, {"app": "changed", "svc": "impacted", "x": "context", "db": "review"})
        self.assertNotRegex(page, r"""(src|href)=["']https?://""")   # nothing loaded from the network

    def test_bad_citations_and_fields_are_rejected(self):
        self.facts()
        self.analysis(flows=[{"title": "F", "nodes": [
            {"id": "a", "label": "a", "role": "r", "kind": "spaceship", "files": ["nope.py"],
             "evidence": [{"file": "app.py", "line": 999}, {"file": "ghost.py", "line": 1}]}],
            "edges": [{"from": "a", "to": "b"}]}],
            risks=[{"priority": "P9", "title": "t"}], checks=[{"what": "w", "how": "h", "where": "mars"}])
        r = self.ce("render")
        self.assertEqual(r.returncode, 2)
        for text in ("kind", "nope.py", "line 999", "ghost.py", "from/to", "P9", "mars"):
            self.assertIn(text, r.stderr)

    def test_malformed_analysis_is_rejected_not_crashed(self):
        self.facts()
        cases = [({"summary": None}, "`summary`: required text"),
                 ({"flows": [{"title": "F"}]}, "flows[0].nodes: at least one node"),
                 ({"flows": ["not an object"]}, "flows[0]: must be an object"),
                 ({"risks": "none"}, "`risks`: a list of objects"),
                 ({"flows": [{"title": "F", "nodes": [{"id": ["x"], "label": "a", "role": "r", "kind": "module"}]}]},
                  "flows[0].nodes[0].id: must be text"),
                 ({"flows": [{"title": "F", "nodes": [{"id": "a", "label": "a", "role": "r", "kind": "module",
                                                       "files": [["app.py"]]}], "edges": ["a->b"]}]},
                  "flows[0].edges[0]: must be an object"),
                 ({"risks": [{"priority": "P2", "title": "t", "evidence": "app.py:1"}]},
                  "risks[0].evidence: must be a list")]
        for over, text in cases:
            with self.subTest(over=over):
                self.analysis(**over)
                r = self.ce("render")
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn(text, r.stderr)
                self.assertNotIn("Traceback", r.stderr)

    def test_an_analysis_that_is_not_an_object_is_rejected(self):
        self.facts()
        (self.run / "analysis.json").write_text("[]")
        r = self.ce("render")
        self.assertEqual(r.returncode, 2)
        self.assertIn("must be a JSON object", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_the_base_follows_the_head_being_explored(self):
        self.git("checkout", "-q", "main")
        data = self.facts("--head", "feature/x")
        self.assertIn("app.py", [f["path"] for f in data["files"]])
        self.git("checkout", "-q", "feature/x")
        self.replace_base_profile(None)                                   # nothing on main decides the base
        self.git("tag", "self-alias")
        self.write(".agent-kit/project.md", PROFILE.replace("base_branch: main", "base_branch: self-alias"))
        self.git("add", ".agent-kit/project.md")
        self.git("commit", "-q", "-m", "the branch names itself through a tag")
        self.git("tag", "-f", "self-alias")
        r = self.ce("facts")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ignoring base_branch", r.stderr)

    def test_nothing_to_explore(self):
        self.git("checkout", "-q", "main")
        r = self.ce("facts")
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
