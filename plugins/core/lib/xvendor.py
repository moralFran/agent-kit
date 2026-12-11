"""Shared helpers for agent-kit flows that hand work to the other vendor's model (Claude <-> Codex).

Used by the pr-review, bug-fix and change-explorer scripts. Import with:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "lib")); import xvendor as xv

The user's repository is only read: every git command run on it is a read (ls-files, archive, merge-base, rev-parse,
diff of commits), with GIT_OPTIONAL_LOCKS=0 so not even the index stat cache is refreshed. Snapshots of the working
tree live in a private "shadow" git repository inside the run folder, and run folders are kept out of git by their
own .gitignore, never by writing to .git/.
"""
import contextlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROG = "agent-kit"            # set by the caller; prefixes error messages
PRIOS = ["P0", "P1", "P2", "P3"]
EXIT_BAD, EXIT_SETUP = 2, 3
CODEX_DISABLE = ["apps", "browser_use", "browser_use_external", "computer_use", "image_generation", "in_app_browser",
                 "hooks"]
KNOWN_KEYS = {"base_branch", "test_command", "lint_command", "allow_commit", "allow_push", "fix_priorities",
              "verifier_network", "verifier_domains", "timeout_minutes", "language", "worktree_links",
              "setup_command", "memory_stop_check", "specs_dir", "isolate_commands", "sandbox_write_paths",
              "skill_routing"}
BOOL_KEYS = ("allow_commit", "allow_push", "verifier_network", "memory_stop_check", "isolate_commands",
             "skill_routing")
PROFILE = ".agent-kit/project.md"
READ_ENV = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1"}   # never fetch in a partial clone


def die(msg, code=EXIT_BAD):
    print(f"{PROG}: {msg}", file=sys.stderr)
    sys.exit(code)


def warn(msg):
    print(f"{PROG}: warning: {msg}", file=sys.stderr)


def other(host):
    return {"claude": "codex", "codex": "claude"}[host]


KIT_DIR = ".agent-kit"
# Diffs the kit reads must not depend on the user's git config (external diff, colour, no prefix, relative paths).
DIFF_CONF = ["-c", "color.ui=false", "-c", "diff.noprefix=false", "-c", "diff.mnemonicPrefix=false",
             "-c", "diff.relative=false", "-c", "diff.submodule=short", "-c", "core.quotePath=false"]
DIFF_FLAGS = ["--no-ext-diff", "--no-textconv", "--no-color", "--src-prefix=a/", "--dst-prefix=b/"]


def git(*args, cwd=None, env=None, check=True, strip=True, input=None, raw=False):
    """git's output as text; a Latin-1 file in a diff must not stop the run, so bytes that are not UTF-8 read as �.
    raw=True returns the exact bytes instead: use it for anything written as a patch someone may apply."""
    r = subprocess.run(["git", *args], cwd=cwd, env=env or READ_ENV, capture_output=True,
                       input=input.encode() if isinstance(input, str) else input)
    if check and r.returncode != 0:
        die(f"git {' '.join(args)} failed: {r.stderr.decode('utf-8', 'replace').strip()[-400:]}")
    if raw:
        return r.stdout
    out = r.stdout.decode("utf-8", "replace")
    return out.strip() if strip else out


def repo_root():
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, encoding="utf-8", errors="replace", env=READ_ENV)
    if r.returncode != 0:
        die("not inside a git repository")
    return Path(r.stdout.strip())


def ref_exists(root, ref):
    return subprocess.run(["git", "rev-parse", "--verify", "--quiet", ref], cwd=root, capture_output=True,
                          env=READ_ENV).returncode == 0


def ignored_dir(path):
    """A folder git ignores through its own .gitignore (`*`), so nothing is ever written to .git/."""
    path.mkdir(parents=True, exist_ok=True)
    ign = path / ".gitignore"
    if not ign.exists():
        ign.write_text("*\n")
    return path


def runs_dir(root):
    return ignored_dir(root / ".agent-kit" / "runs")


def new_run_dir(root, name):
    """A fresh run folder `<name>-<time>`, with a -2, -3... suffix when two runs start in the same second."""
    base = runs_dir(root) / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}"
    for k in range(1, 1000):
        d = base if k == 1 else base.with_name(f"{base.name}-{k}")
        try:
            d.mkdir()
            return d
        except FileExistsError:
            continue
    die(f"cannot create a run folder next to {base}")


# ------------------------------------------------------------------------------------------------- project profile
def parse_profile_text(text):
    m = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, re.S)
    meta, body = {}, text
    if m:
        body = m.group(2)
        for line in m.group(1).splitlines():
            if ":" in line and not line.startswith(("#", " ")):
                k, v = line.split(":", 1)
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]                        # one layer of matching outer quotes only
                    if line.split(":", 1)[1].strip()[0] == '"':
                        v = v.replace('\\"', '"')     # "cp \"$X\" y" -> cp "$X" y
                meta[k.strip()] = {"true": True, "false": False}.get(v.lower(), v)
    return meta, body


def parse_profile(p):
    return parse_profile_text(p.read_text())


def profile_problems(meta):
    """Errors that would make a flow misbehave. Unknown keys too, since a typo silently drops a rule."""
    out = [f"unknown key `{k}` (known: {', '.join(sorted(KNOWN_KEYS))})" for k in sorted(set(meta) - KNOWN_KEYS)]
    for k in BOOL_KEYS:
        if k in meta and not isinstance(meta[k], bool):
            out.append(f"`{k}` must be true or false, got `{meta[k]}`")
    if "fix_priorities" in meta:
        bad = [x.strip() for x in str(meta["fix_priorities"]).split(",") if x.strip() not in PRIOS]
        if bad:
            out.append(f"`fix_priorities` has {bad}; use a comma-separated subset of {PRIOS}")
    if "timeout_minutes" in meta:
        try:
            if int(meta["timeout_minutes"]) <= 0:
                raise ValueError
        except ValueError:
            out.append(f"`timeout_minutes` must be a positive whole number, got `{meta['timeout_minutes']}`")
    for dom in str(meta.get("verifier_domains") or "").split(","):
        if dom.strip() and not re.match(r"^(\*\.)?[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$", dom.strip()):
            out.append(f"`verifier_domains` entry `{dom.strip()}` is not a host name")
    for w in split_list(meta.get("sandbox_write_paths")):
        problem = shared_temp_problem(w)
        if problem:
            out.append(problem)
    for link in split_list(meta.get("worktree_links")):
        if link.startswith("/") or ".." in Path(link).parts:
            out.append(f"`worktree_links` entry `{link}` must be a path inside the repository")
    if "ASK" in [str(v) for v in meta.values()]:
        out.append("a key is still `ASK`: finish the profile with the user")
    return out


def profile_warnings(meta):
    """Settings that work but probably not as intended."""
    out = []
    if meta.get("verifier_network") is True and not split_list(meta.get("verifier_domains")):
        out.append("`verifier_network: true` without `verifier_domains`: the Claude verifier reaches only the hosts "
                   "listed there, so it gets no network; the Codex verifier and isolated commands get the whole "
                   "network")
    return out


def split_list(value):
    return [x.strip() for x in str(value or "").split(",") if x.strip()]


def normalize_profile(meta):
    meta["fix_priorities"] = split_list(meta.get("fix_priorities") or "P0,P1,P2")
    meta["verifier_domains"] = split_list(meta.get("verifier_domains"))
    meta["verifier_network"] = bool(meta.get("verifier_network")) or bool(meta["verifier_domains"])
    meta["timeout_minutes"] = int(meta.get("timeout_minutes") or 30)
    meta["worktree_links"] = split_list(meta.get("worktree_links"))
    meta["isolate_commands"] = meta.get("isolate_commands", True) is not False
    meta["sandbox_write_paths"] = [os.path.expanduser(x) for x in split_list(meta.get("sandbox_write_paths"))]
    return meta


def load_profile(root):
    """The working tree's profile, for the user's own checkout (doctor, start-up checks)."""
    p = root / PROFILE
    if not p.exists():
        die(f"no project profile at {p}. Create it first with the core:project-profile skill.", EXIT_SETUP)
    meta, body = parse_profile(p)
    problems = profile_problems(meta)
    if problems:
        die(f"{p} has problems:\n- " + "\n- ".join(problems))
    return normalize_profile(meta), body, p.read_text()


def show_file(root, commit, path):
    r = subprocess.run(["git", "show", f"{commit}:{path}"], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", env=READ_ENV)
    return r.stdout if r.returncode == 0 else None


def trusted_profile(root, base_commit):
    """The profile whose commands (setup_command, test_command) may run during a review or fix.

    The commits under review (base_commit..HEAD) must not choose the commands that check them: if they add or change
    the profile, the version at base_commit is used, and a profile that exists only because of those commits is
    refused. Uncommitted edits and an untracked profile are the user's own and are used as they are."""
    at_base = show_file(root, base_commit, PROFILE)
    at_head = show_file(root, "HEAD", PROFILE) if ref_exists(root, "HEAD") else None
    local = root / PROFILE
    if at_head != at_base:
        if at_base is None:
            die(f"{PROFILE} arrives with the commits under review (it is not in {base_commit[:10]}), so its commands "
                "are not trusted. Add the profile on the base branch first, or keep your own untracked copy.")
        warn(f"the commits under review change {PROFILE}; using its version at {base_commit[:10]}, so the change "
             "cannot choose the commands that check it")
        text = at_base
    elif local.exists():
        text = local.read_text()
    elif at_base is not None:
        text = at_base
    else:
        die(f"no project profile at {local}. Create it first with the core:project-profile skill.", EXIT_SETUP)
    meta, body = parse_profile_text(text)
    problems = profile_problems(meta)
    if problems:
        die("the project profile has problems:\n- " + "\n- ".join(problems))
    for w in profile_warnings(meta):
        warn(w)
    return normalize_profile(meta), body, text


def base_named_in(text):
    value = parse_profile_text(text)[0].get("base_branch") if text else None
    return value.strip() if isinstance(value, str) and value.strip() else None


def profile_flag(root, key):
    """A value from the working-tree .agent-kit/project.md, read with the validated parser (None when absent)."""
    p = Path(root) / PROFILE
    return parse_profile_text(p.read_text())[0].get(key) if p.exists() else None


def trusted_base(root, explicit=None, head="HEAD"):
    """The branch to review `head` against, never chosen by the change under review:
    1. an explicit --base (any revision the person or agent typed, HEAD~3 included);
    2. `base_branch` from the default branch's committed profile;
    3. `base_branch` from an untracked local profile: the user's own, used as it is;
    4. the default branch. Without one, --base is required.
    A profile committed on the branch under review never sets the base: two review rounds found ways for it to name
    itself or its own parent (aliases, @~1), so it is not consulted at all."""
    if explicit:
        return resolve_ref(root, str(explicit))
    default = default_base(root, required=False)
    ref = base_named_in(show_file(root, default, PROFILE)) if default else None
    local, committed = root / PROFILE, show_file(root, head, PROFILE)
    if not ref and local.exists() and committed is None:
        ref = base_named_in(local.read_text())                    # the user's own profile
        if ref and is_head_name(ref):
            die(f"`{ref}` cannot be the base: the base must be a branch other than the one under review")
    elif not ref and base_named_in(committed):
        warn(f"ignoring base_branch `{base_named_in(committed)}` from the profile committed on this branch: a branch "
             "never chooses its own base. Pass --base, or set base_branch on the default branch's profile")
    ref = ref or default
    if not ref:
        die("could not find the base branch; pass --base")
    return resolve_ref(root, str(ref))


def is_head_name(ref):
    return ref.strip() in ("HEAD", "@", "") or ref.startswith(("HEAD~", "HEAD^", "@{"))


def default_base(root, required=True):
    r = subprocess.run(["git", "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"], cwd=root,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=READ_ENV)
    if r.returncode == 0:
        return r.stdout.strip().replace("refs/remotes/", "")
    for cand in ("main", "master", "origin/main", "origin/master"):
        if ref_exists(root, cand):
            return cand
    if required:
        die("could not find the base branch; pass --base or set base_branch in .agent-kit/project.md")
    return None


def resolve_ref(root, ref):
    for cand in (ref, f"origin/{ref}"):
        if ref_exists(root, cand):
            return cand
    die(f"base '{ref}' not found locally (try: git fetch origin {ref})")


# ------------------------------------------------------------------------------------------------------ shadow repo
def current_session(explicit=None):
    """The agent session running this command: --session first, then CLAUDE_CODE_SESSION_ID (Claude Code) or
    CODEX_SESSION_ID (Codex). Not CODEX_THREAD_ID first: a Codex subagent has its own thread inside the root session,
    and hooks receive the session id; the thread id is a last resort for Codex builds that do not export the
    session id. Empty outside an agent session."""
    return (explicit or os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CODEX_SESSION_ID")
            or os.environ.get("CODEX_THREAD_ID") or "")


def pick_run(root, prefix, given, start_hint):
    """The run folder `verify` and `status` work on. --run wins. Otherwise the latest run this session started.
    Outside an agent session nothing says whose a run is (runs started by hand, or before runs recorded a session),
    so one is picked only when it is the only one. Never another session's run: two sessions in the same checkout
    would otherwise verify each other's work."""
    if given:
        d = Path(given)
        return d if d.is_absolute() else root / d
    runs = sorted((root / KIT_DIR / "runs").glob(f"{prefix}-*/state.json"), key=lambda p: p.stat().st_mtime)
    if not runs:
        die(f"no run yet; start one with: {start_hint}")
    session = current_session()

    def owner(p):
        try:
            return json.loads(p.read_text()).get("session") or ""
        except (OSError, ValueError):
            return None
    mine = [p for p in runs if owner(p) == session]
    if not mine:
        listed = "\n".join(f"  --run {p.parent.relative_to(root)}" for p in runs[-5:])
        who = f"this session ({session})" if session else "outside an agent session"
        die(f"no {prefix} run was started {who}. Pass the run to use:\n{listed}")
    if not session and len(mine) > 1:
        listed = "\n".join(f"  --run {p.parent.relative_to(root)}" for p in mine[-5:])
        die(f"{len(mine)} {prefix} runs were started outside an agent session, and nothing says which one you mean. "
            f"Pass the run to use:\n{listed}")
    return mine[-1].parent


def git_path(root, name):
    """Absolute path of a file inside the user's git directory (works for linked worktrees too)."""
    p = Path(git("rev-parse", "--git-path", name, cwd=root))
    return p if p.is_absolute() else (root / p).resolve()


class Shadow:
    """A private bare git repository inside a run folder. The tree of a base commit is copied in from the user's
    repository with commands that only read it (`rev-list`, `pack-objects --stdout`), and snapshots of the user's
    working tree are taken with the shadow's own index. The shadow never points into the user's object store, so git
    never writes there, not even to refresh an object's timestamp."""

    CONF = ["-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false", "-c", "core.quotePath=false",
            "-c", "gc.auto=0"]

    def __init__(self, run_dir, root):
        self.dir = Path(run_dir) / "shadow.git"
        self.root = root
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update({"GIT_DIR": str(self.dir), "GIT_AUTHOR_NAME": "agent-kit", "GIT_AUTHOR_EMAIL": "agent-kit@local",
                         "GIT_COMMITTER_NAME": "agent-kit", "GIT_COMMITTER_EMAIL": "agent-kit@local"})

    def g(self, *args, work_tree=None, strip=True, input=None, env_extra=None, raw=False):
        env = {**self.env, "GIT_WORK_TREE": str(work_tree)} if work_tree else dict(self.env)
        env.update(env_extra or {})
        return git(*self.CONF, *args, cwd=work_tree or self.dir, env=env, strip=strip, input=input, raw=raw)

    def _import_objects(self, shas):
        """Copies these objects from the user's repository into the shadow (read with pack-objects only)."""
        if not shas:
            return
        pack = subprocess.run(["git", "pack-objects", "--stdout", "--window=0", "-q"], input="\n".join(shas).encode(),
                              cwd=self.root, capture_output=True, env=READ_ENV)
        if pack.returncode != 0:
            die(f"git pack-objects failed: {pack.stderr.decode(errors='replace')[-300:]}")
        r = subprocess.run(["git", "index-pack", "--stdin"], input=pack.stdout, cwd=self.dir, capture_output=True,
                           env=self.env)
        if r.returncode != 0:
            die(f"git index-pack failed in the shadow: {r.stderr.decode(errors='replace')[-300:]}")

    def init(self):
        git("init", "-q", "--bare", str(self.dir), env=self.env)
        return self

    def import_commit(self, ref, label):
        """A shadow commit with the same tree as `ref` in the user's repository (no parent, no user history)."""
        tree = git("rev-parse", f"{ref}^{{tree}}", cwd=self.root)
        listed = git("rev-list", "--objects", "--missing=print", "--no-object-names", tree, cwd=self.root)
        missing = [x[1:] for x in listed.split() if x.startswith("?")]
        if missing:
            die(f"this looks like a partial clone: {len(missing)} object(s) of {ref} are not in the local store "
                "(for example a file's version at the base). The kit never fetches into your repository: fetch them "
                "yourself (git fetch, or git backfill on git 2.49+) or run from a full clone.", EXIT_SETUP)
        self._import_objects([x for x in listed.split() if not x.startswith("?")])
        return self._commit(tree, None, label)

    def capture_tree(self, label, parent):
        """Snapshot of the user's working tree as it is now, as a child of `parent` (a shadow commit):
        - untracked files that are not ignored (the user's .gitignore and info/exclude), and every file the user's
          index tracks, even one that matches .gitignore;
        - skip-worktree (sparse) entries, which are not on disk, keep the content the user's index records;
        - `.agent-kit/` is pinned to the user's HEAD: committed kit files are part of the change, local edits and
          untracked kit files (a local profile, memory, runs) are not.
        - a sparse entry whose blob the local store lacks (a partial clone) keeps the version in `parent`."""
        user_exclude = git_path(self.root, "info/exclude")
        mine = self.dir / "info" / "exclude"
        mine.parent.mkdir(parents=True, exist_ok=True)
        mine.write_text(user_exclude.read_text() if user_exclude.exists() else "")
        self.g("add", "-A", "--", ".", work_tree=self.root)          # the index persists: unchanged files are not
        ignored = git("ls-files", "-z", "-c", "-i", "--exclude-standard", cwd=self.root, strip=False)   # re-hashed
        forced = [p for p in ignored.split("\0") if p and self._addable(p)]
        stale = set(self.g("ls-files", "-z", "-c", "-i", "--exclude-standard", work_tree=self.root,
                           strip=False).split("\0")) - set(forced) - {""}
        if stale:                                                    # ignored since the last snapshot
            self.g("update-index", "-z", "--force-remove", "--stdin", work_tree=self.root,
                   input="\0".join(sorted(stale)) + "\0")
        if forced:                                                   # tracked files that match .gitignore
            self.g("add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul", work_tree=self.root,
                   input="\0".join(forced), env_extra={"GIT_LITERAL_PATHSPECS": "1"})
        sparse, links = [], []
        for rec in git("ls-files", "-s", "-t", "-z", cwd=self.root, strip=False).split("\0"):
            if not rec:
                continue
            meta, path = rec.split("\t", 1)
            tag, mode, sha, stage = meta.split()
            if stage != "0":
                continue
            if mode == "160000":                                 # a submodule not checked out (never initialized,
                where = self.root / path                         # or outside a sparse checkout) is unchanged
                if tag == "S" or (where.is_dir() and not (where / ".git").exists()):
                    links.append((sha, path))
            elif tag == "S":
                sparse.append((mode, sha, path))
        if links:                                                # `add -A` saw an empty folder: keep the gitlink
            self.g("update-index", "-z", "--index-info", work_tree=self.root,
                   input="".join(f"160000 {sha}\t{path}\0" for sha, path in links))
        if sparse:
            local = self._present_in_user_repo([sha for _, sha, _ in sparse])
            absent = [path for _, sha, path in sparse if sha not in local]
            sparse = [e for e in sparse if e[1] in local]
            self._import_objects(self._missing([sha for _, sha, _ in sparse]))
            self.g("update-index", "-z", "--index-info", work_tree=self.root,
                   input="".join(f"{m} {sha}\t{path}\0" for m, sha, path in sparse))
            if absent:
                warn(f"{len(absent)} sparse file(s) are not in the local object store (partial clone?); they keep "
                     f"the base version: {', '.join(absent[:5])}")
                self.g("update-index", "-z", "--force-remove", "--stdin", work_tree=self.root,
                       input="\0".join(absent) + "\0")
                wanted = set(absent)                               # filtered here, not passed on the command line
                kept = [e for e in self.g("ls-tree", "-r", "-z", parent, strip=False).split("\0")
                        if e and e.split("\t", 1)[1] in wanted]
                if kept:
                    self.g("update-index", "-z", "--index-info", work_tree=self.root,
                           input="\0".join(kept) + "\0")
        self._pin_to_head(KIT_DIR)
        return self._commit(self.g("write-tree"), parent, label)

    def _addable(self, rel):
        """On disk, a file, and not behind a symlinked folder or inside a nested repository (git refuses those)."""
        p = self.root
        for part in Path(rel).parts[:-1]:
            p = p / part
            if p.is_symlink() or (p / ".git").exists():
                return False
        full = self.root / rel
        return os.path.lexists(full) and (full.is_symlink() or not full.is_dir())

    def _present_in_user_repo(self, shas):
        """The objects the user's repository has locally, without fetching any. The ids go on stdin (a large
        sparse checkout would overflow the command line). When git cannot tell (an older git dies on a missing
        tip), every object counts as absent, so those files keep the base version: never "all present"."""
        r = subprocess.run(["git", "rev-list", "--objects", "--no-walk", "--missing=print", "--no-object-names",
                            "--stdin"], input="\n".join(shas) + "\n", cwd=self.root, capture_output=True,
                           text=True, env=READ_ENV)
        if r.returncode != 0:
            return set()
        absent = {x[1:] for x in r.stdout.split() if x.startswith("?")}
        return set(shas) - absent

    def _missing(self, shas):
        if not shas:
            return []
        out = self.g("cat-file", "--batch-check", input="\n".join(shas) + "\n")
        return [line.split()[0] for line in out.splitlines() if line.endswith(" missing")]

    def _pin_to_head(self, prefix):
        """Index entries under `prefix` become those committed at the user's HEAD (index only; the work tree is
        untouched). Committed changes to the kit's files are part of the change and stay visible to the reviewer
        and the verifier; local edits and untracked kit files (a local profile, memory, runs) are not."""
        current = self.g("ls-files", "-z", "--", prefix, work_tree=self.root, strip=False)
        if current.strip("\0"):
            self.g("update-index", "-z", "--force-remove", "--stdin", work_tree=self.root, input=current)
        if not ref_exists(self.root, "HEAD"):
            return
        entries = git("ls-tree", "-r", "-z", "HEAD", "--", prefix, cwd=self.root, strip=False)
        if entries.strip("\0"):
            shas = [e.split()[2] for e in entries.split("\0") if e]
            self._import_objects(self._missing(shas))
            self.g("update-index", "-z", "--index-info", work_tree=self.root, input=entries)

    def _commit(self, tree, parent, label):
        commit = self.g("commit-tree", tree, *(["-p", parent] if parent else []), "-m", label)
        n = len(self.g("for-each-ref", "refs/snapshots/").splitlines())
        self.g("update-ref", f"refs/snapshots/{n}", commit)    # keeps every snapshot reachable in the shadow
        return commit

    def diff(self, *args):
        """For reading and display only (bytes that are not UTF-8 show as �); files use patch()."""
        return self.g(*DIFF_CONF, "diff", *DIFF_FLAGS, *args, strip=False).rstrip("\n")

    def patch(self, *args):
        """The diff as git wrote it, byte for byte and with binary files included (--binary), so `git apply` takes
        it whatever the files hold."""
        return self.g(*DIFF_CONF, "diff", "--binary", *DIFF_FLAGS, *args, raw=True)

    def names(self, *args):
        """Changed paths between two commits, exactly as stored (no quoting of non-ASCII names)."""
        return [p for p in self.g(*DIFF_CONF, "diff", "--no-ext-diff", "--name-only", "-z", *args,
                                  strip=False).split("\0") if p]

    def base_of(self, commit):
        """The imported base a snapshot was taken on top of (the snapshot itself for an imported commit)."""
        parents = self.g("rev-list", "--parents", "-n", "1", commit).split()[1:]
        return parents[0] if parents else commit

    def same_tree(self, a, b):
        return self.g("rev-parse", f"{a}^{{tree}}") == self.g("rev-parse", f"{b}^{{tree}}")

    def stat(self, a, b):
        return self.diff("--stat", a, b) if not self.same_tree(a, b) else ""


@contextlib.contextmanager
def copy_of(shadow, commit, meta, root, prefix="agent-kit-", inputs=(".verify-input/",)):
    """A throwaway checkout of a snapshot: a new repository that reads the shadow's objects, with the base as branch
    `base` (so `git diff base` shows the whole change), the profile's worktree_links symlinked in from the user's
    checkout and its setup_command run, isolated. Removed on exit."""
    tmp = Path(tempfile.mkdtemp(prefix=prefix))
    wt = tmp / "repo"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        git("init", "-q", str(wt), env=env)
        (wt / ".git" / "objects" / "info" / "alternates").write_text(str(shadow.dir / "objects") + "\n")
        git("-c", "advice.detachedHead=false", "checkout", "-q", "--detach", commit, cwd=wt, env=env)
        git("update-ref", "refs/heads/base", shadow.base_of(commit), cwd=wt, env=env)
        exclude = list(inputs)
        for link in meta.get("worktree_links") or []:
            src, dest = root / link, wt / link
            if src.exists() and not os.path.lexists(dest):
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.symlink_to(src, target_is_directory=src.is_dir())
            exclude.append(link.rstrip("/"))
        with open(wt / ".git" / "info" / "exclude", "a") as f:      # the throwaway repository's own file
            f.write("\n".join(exclude) + "\n")
        if meta.get("setup_command"):
            code, out = run_isolated(meta["setup_command"], wt, meta, meta["timeout_minutes"] * 60,
                                     env={**os.environ, "AGENT_KIT_SOURCE_ROOT": str(root)}, protect=[root])
            if code != 0:
                die(f"setup_command `{meta['setup_command']}` failed in the throwaway copy (exit {code}):\n{out}")
        git("add", "-A", cwd=wt, env=env)                  # files made by the setup are not the verifier's
        (wt / ".git" / "agent-kit-baseline").write_text(git("write-tree", cwd=wt, env=env))
        git("reset", "-q", cwd=wt, env=env)
        yield wt
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def changed_files(wt, base_commit):
    """Files the verifier added or changed in its copy, as patch bytes (inputs and links are excluded; b"" when
    nothing changed). Runs in the throwaway repository only."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    marker = wt / ".git" / "agent-kit-baseline"
    baseline = marker.read_text().strip() if marker.exists() else base_commit
    git("add", "-A", cwd=wt, env=env)
    # --binary: this patch is the only copy of what the verifier wrote, so a binary file must apply from it too
    return git(*DIFF_CONF, "diff", "--binary", *DIFF_FLAGS, "--cached", baseline, cwd=wt, env=env, raw=True)


# ------------------------------------------------------------------------------------------------- running commands
def shell_argv(cmd):
    """bash with pipefail when available, so `tests | tee log` fails when the tests fail."""
    bash = shutil.which("bash")
    return [bash, "-o", "pipefail", "-c", cmd] if bash else ["sh", "-c", cmd]


def run_argv(argv, cwd, timeout, env=None):
    """(exit code, last lines of output). Exit 124 on timeout."""
    try:
        r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, stdin=subprocess.DEVNULL, env=env)
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout} s"
    return r.returncode, "\n".join((r.stdout + r.stderr).strip().splitlines()[-25:])


def run_shell(cmd, cwd, timeout, env=None):
    return run_argv(shell_argv(cmd), cwd, timeout, env=env)


SHARED_TEMP = ("/private/tmp", "/private/var/tmp") if sys.platform == "darwin" else ("/tmp", "/var/tmp")


def shared_temp_problem(path):
    """"" unless `path` is a temp folder every user shares, or contains one: making that writable would undo the
    command's private temp folder, on any system."""
    try:
        real = Path(os.path.expanduser(str(path))).resolve()
    except (OSError, RuntimeError):
        return ""
    for shared in SHARED_TEMP:
        target = Path(shared).resolve()
        if real == target or real in target.parents:
            return (f"`sandbox_write_paths` entry `{path}` is or contains the shared temp folder {shared}; isolated "
                    "commands get a temp folder of their own. List the exact folder the tool needs instead")
    return ""


# Unix sockets outside the command's own folders that it may connect to. One entry: the system resolver. Measured on
# macOS 27: without it, looking up a host name fails (`localhost` still resolves, from the hosts file); with it, the
# lookup works. The logging socket is not listed: a syslog call returns normally without it.
MAC_SYSTEM_SOCKETS = ("/private/var/run/mDNSResponder",)


def sandbox_profile(writable, network, protect=(), own=()):
    """sandbox-exec rules; the last matching rule wins.

    - Writes: `writable` folders, minus `protect`, plus `own` (the command's working copy and private temp folder,
      writable even if they sit inside a protected one).
    - Unix sockets: the command may connect only to a socket whose path is the system resolver's or lies inside
      `own`. A socket is a door to a service that acts outside the sandbox (a container daemon, the SSH agent), and a
      read-only rule does not close it. The rule goes by the path connected to: it does not ask who created the
      socket, and it does not restrict listening.
    - Signals: only to processes inside the same sandbox, so the command cannot stop the user's other programs.
    - Network: no internet without `network`; localhost stays reachable for emulators. With `network`, everything.
    macOS has no namespaces: the command still sees the list of processes and reads what the user can read."""
    def q(p):
        return '"' + str(p).replace("\\", "\\\\").replace('"', '\\"') + '"'
    def subpaths(ps):
        return " ".join(f"(subpath {q(Path(p).expanduser().resolve())})" for p in ps)
    rules = ["(version 1)", "(allow default)", "(deny file-write*)",
             f'(allow file-write* {subpaths(writable)} (literal "/dev/null") (regex #"^/dev/(tty|fd/|dtrace)"))']
    if protect:
        rules.append(f"(deny file-write* {subpaths(protect)})")
    if own:
        rules.append(f"(allow file-write* {subpaths(own)})")
    rules += ["(deny signal)", "(allow signal (target same-sandbox))", "(deny network-outbound (remote unix-socket))",
              "(allow network-outbound " + " ".join(f"(remote unix-socket (path-literal {q(x)}))"
                                                    for x in MAC_SYSTEM_SOCKETS) + ")"]
    if own:
        rules.append("(allow network-outbound " + " ".join(
            f"(remote unix-socket (subpath {q(Path(p).expanduser().resolve())}))" for p in own) + ")")
    if not network:
        rules += ["(deny network-outbound (remote ip))", '(allow network-outbound (remote ip "localhost:*"))']
    return "\n".join(rules)


def user_dirs():
    """This user's own temp and cache folders (/var/folders/.../T and C). Java and compilers write there whatever
    TMPDIR says; unlike /private/tmp, no other user shares them."""
    found = []
    for name in ("DARWIN_USER_TEMP_DIR", "DARWIN_USER_CACHE_DIR"):
        r = subprocess.run(["getconf", name], capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode == 0 and r.stdout.strip():
            found.append(r.stdout.strip())
    return found


# Variables that point a program at a service of the user's session (an agent, a bus, a daemon). Removed, since the
# command may not reach those services.
SESSION_ENV = ("SSH_AUTH_SOCK", "SSH_AGENT_PID", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "DOCKER_HOST",
               "GPG_AGENT_INFO", "GNOME_KEYRING_CONTROL", "WAYLAND_DISPLAY", "DISPLAY", "XAUTHORITY", "TMUX", "STY",
               "KITTY_LISTEN_ON", "I3SOCK", "SWAYSOCK")
SOCKET_SCAN = (("~", 4), ("/var", 5), ("/opt", 3), ("/srv", 3))     # (folder, levels below it)
MOUNTED_SCAN = 6                # levels searched in the checkout and in each folder the profile makes writable
# Folders the search does not enter, wherever they are: dependency trees with very many files. A socket file inside
# one stays reachable, and the README says so. `.git` is searched: git keeps one there (fsmonitor--daemon.ipc).
SCAN_SKIP = {"node_modules", "site-packages", "__pycache__"}


def reachable_sockets(roots=SOCKET_SCAN):
    """Unix socket files this user can reach under the scanned folders. A read-only mount does not stop a program
    from connecting to a socket, and the service behind it (a container daemon, an agent) acts outside the sandbox.
    A folder the user cannot enter is skipped: a socket in it cannot be connected to either."""
    found = []

    def walk(folder, levels):
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return
        for e in entries:
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISSOCK(st.st_mode):
                found.append(e.path)
            elif stat.S_ISDIR(st.st_mode) and levels > 1 and e.name not in SCAN_SKIP:
                walk(e.path, levels - 1)
    for root, levels in roots:
        walk(os.path.expanduser(root), levels)
    return sorted(set(found))


def bwrap_args(writable, network, protect=(), own=(), private=None, chdir=None, sockets=()):
    """bubblewrap arguments with the meaning of sandbox_profile, plus what Linux needs; a later mount covers an
    earlier one.

    - Own namespaces for processes, IPC and host name (`--unshare-all`): `/proc` shows only the command's processes,
      so it can neither see nor signal the host's. The network is shared only with `network`; without it the command
      has no internet and a loopback of its own (abstract sockets included).
    - The file system is read-only. `/run` (session and service sockets: D-Bus, container daemons, agents) and
      `/var/tmp` are empty, and `/tmp` is the command's private temp folder: programs that ignore TMPDIR, such as
      Java, write to `/tmp`, and other users share the real one.
    - Then `writable`, then `protect` read-only again, then `own` writable.
    - `sockets`: socket files that existed before the run are covered with /dev/null, so a connect fails. They come
      after every folder mount, because mounting a folder again shows the sockets inside it again."""
    def real(ps):
        return [str(Path(p).expanduser().resolve()) for p in ps if Path(p).expanduser().exists()]
    args = ["bwrap", "--unshare-all", *(["--share-net"] if network else []), "--ro-bind", "/", "/",
            "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/run", "--tmpfs", "/var/tmp"]
    if private:
        args += ["--bind", str(private), "/tmp"]
    for p in real(writable):
        args += ["--bind", p, p]
    for p in real(protect):
        args += ["--ro-bind", p, p]
    for p in real(own):
        args += ["--bind", p, p]
    for sock in sockets:             # last: a folder mounted above would show its own sockets again
        args += ["--ro-bind", "/dev/null", str(sock)]
    if network:                      # the resolver file often lives in /run, which is hidden above
        resolv = Path("/etc/resolv.conf").resolve()
        if resolv.is_file() and str(resolv).startswith("/run/"):
            args += ["--ro-bind", str(resolv), str(resolv)]
    if chdir:
        args += ["--chdir", str(Path(chdir).resolve())]
    return [*args, "--new-session", "--die-with-parent", "--"]


BWRAP_BLOCKED = ("setting up uid map", "No permissions to create new namespace", "Creating new namespace failed",
                 "Failed RTM_NEWADDR")


def isolation_problem():
    """"" when commands can be isolated here, otherwise what is missing, in words the user can act on."""
    if sys.platform == "darwin":
        return "" if shutil.which("sandbox-exec") else "`sandbox-exec` not found"
    if sys.platform != "linux":
        return f"no isolation for this system ({sys.platform})"
    if not shutil.which("bwrap"):
        return "bubblewrap is not installed (Debian/Ubuntu: `sudo apt install bubblewrap`)"
    r = subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "true"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode == 0:
        return ""
    if any(x in r.stderr for x in BWRAP_BLOCKED):
        return ("bubblewrap is installed but this system does not let it create a user namespace (Ubuntu 23.10 and "
                "later restrict that through AppArmor). Allow it for bwrap with an AppArmor profile; the kit's README "
                "has the steps (Linux)")
    return f"bubblewrap does not work here: {r.stderr.strip().splitlines()[-1:] or ['no message']}"


# The first line the command's own shell runs, inside the sandbox: it leaves a mark that the shell which interprets
# the command started. A helper that wrote the mark and then started that shell would mark runs where it never did.
STARTED = 'printf started > "$AGENT_KIT_STARTED" || exit 125; unset AGENT_KIT_STARTED\n'


def run_isolated(cmd, cwd, meta, timeout, env=None, protect=()):
    """Runs a command from the profile or from the author (setup, tests) with the same limits as the verifier:
    writes only inside `cwd`, a temp folder of its own (TMPDIR), and `sandbox_write_paths`; never inside `protect`
    (the user's checkout, with the run's state), even when a writable folder contains it; no internet unless
    verifier_network. macOS: sandbox-exec, this user's temp and cache folders stay writable, localhost stays
    reachable. Linux: bubblewrap (see bwrap_args). `isolate_commands: false` turns it off. The setup command also gets
    AGENT_KIT_SOURCE_ROOT, the user's checkout, to copy local caches from (read-only).

    Returns (exit code, output) of the command itself. When the sandbox could not start the command, this stops the
    script instead: that is never reported as the command failing (a red test, a failed setup). The two are told
    apart by a mark the command's own shell writes when it starts, never by words in the output."""
    if not meta.get("isolate_commands", True):
        return run_shell(cmd, cwd, timeout, env=env)
    problem = isolation_problem()
    if problem:
        die(f"cannot isolate commands: {problem}. To run setup and tests without isolation, set "
            "`isolate_commands: false` in .agent-kit/project.md.")
    extra = meta.get("sandbox_write_paths", [])
    for w in extra:
        problem = shared_temp_problem(w)
        if problem:
            die(problem + ".")
    private = Path(tempfile.mkdtemp(prefix="agent-kit-tmp-"))
    control = Path(tempfile.mkdtemp(prefix="agent-kit-run-"))
    mark = control / "started"
    try:
        env = {**(env or os.environ), "TMPDIR": f"{private}/", "TMP": str(private), "TEMP": str(private)}
        own = [cwd, private, control]
        env = {k: v for k, v in env.items() if k not in SESSION_ENV}
        if sys.platform == "darwin":
            profile = sandbox_profile([*user_dirs(), *extra], meta.get("verifier_network"), protect=protect, own=own)
            wrapper = ["sandbox-exec", "-p", profile]
        else:
            mounted = [(str(Path(x).expanduser().resolve()), MOUNTED_SCAN) for x in (*extra, *protect, cwd)]
            wrapper = bwrap_args(extra, meta.get("verifier_network"), protect=protect, own=own, private=private,
                                 chdir=cwd, sockets=reachable_sockets((*SOCKET_SCAN, *mounted)))
        env["AGENT_KIT_STARTED"] = str(mark)
        code, out = run_argv([*wrapper, *shell_argv(STARTED + cmd)], cwd, timeout, env=env)
        started = mark.exists()
    finally:
        shutil.rmtree(private, ignore_errors=True)
        shutil.rmtree(control, ignore_errors=True)
    if not started:
        die(f"the sandbox did not start the command (exit {code}), so nothing ran and this is not a result of the "
            f"command:\n{out}\nIf this script is running inside another sandbox (the Codex or Claude Code sandboxed "
            "shell), run it outside (escalated), as the skill says; the verifier call needs that anyway.")
    return code, out


# ------------------------------------------------------------------------------------------------- other vendor
def verifier_logged_in(verifier):
    """(ok, detail) from the CLI's own status command. It reads stored credentials; only live_ping proves they work."""
    if not shutil.which(verifier):
        return False, f"`{verifier}` is not on PATH"
    cmd = ["codex", "login", "status"] if verifier == "codex" else ["claude", "auth", "status"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return False, f"`{' '.join(cmd)}` did not answer in 60 s"
    if verifier == "claude":
        try:
            ok = bool(json.loads(r.stdout).get("loggedIn"))
        except ValueError:
            ok = False
        return ok, "logged in" if ok else "not logged in: run `claude auth login`"
    ok = r.returncode == 0 and "logged in" in (r.stdout + r.stderr).lower()
    return ok, (r.stdout.strip() or r.stderr.strip())[:120] if ok else "not logged in: run `codex login`"


def require_verifier(verifier, host, doctor_hint):
    ok, detail = verifier_logged_in(verifier)
    if not ok:
        die(f"the verifier ({verifier}) cannot run: {detail}. Run `{doctor_hint} --host {host}` for details.")


def live_ping(verifier):
    """The smallest real call to the verifier: proves the login works (a revoked token passes the status check)."""
    prompt = "Reply with the single word OK."
    with tempfile.TemporaryDirectory(prefix="agent-kit-ping-") as tmp:
        if verifier == "codex":
            cmd = ["codex", "exec", "--ephemeral", "--skip-git-repo-check", "-s", "read-only",
                   "-c", 'model_reasoning_effort="low"', "--disable", "apps", prompt]
            env = None
        else:
            cmd = ["claude", "-p", "--model", "claude-haiku-5-5", "--tools", "", "--strict-mcp-config",
                   "--no-session-persistence", "--setting-sources", "user", prompt]
            env = clean_env()
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, cwd=tmp, env=env,
                               stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return False, "no answer in 180 s"
    if r.returncode == 0 and "OK" in r.stdout:
        return True, "answered"
    return False, (r.stderr.strip() or r.stdout.strip())[-200:] or f"exit {r.returncode}"


def clean_env():
    """The environment for a `claude` child process: no API key, so it uses the plan login and bills nothing."""
    return {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}


def run_verifier(verifier, wt, prompt, schema, meta, out_dir, timeout):
    """Runs the other vendor in `wt` with tools on, sandboxed to that copy, and returns its JSON report.
    Codex: workspace-write sandbox, connectors and browser off. Claude: Bash sandbox (fails if unavailable),
    dontAsk mode, no web tools, no MCP, no commit or push, plan login."""
    log = out_dir / "verifier.log"
    if verifier == "codex":
        schema_file, last = out_dir / "verify-schema.json", out_dir / "verify-last.json"
        schema_file.write_text(json.dumps(schema))
        last.unlink(missing_ok=True)                 # never read the previous round's report as this one
        cmd = ["codex", "exec", "--ephemeral", "--skip-git-repo-check", "-C", str(wt), "--sandbox",
               "workspace-write", "-c", 'model_reasoning_effort="high"', "--output-schema", str(schema_file),
               "-o", str(last), "--json"]
        if meta["verifier_network"]:
            cmd += ["-c", "sandbox_workspace_write.network_access=true"]
        for feat in CODEX_DISABLE:
            cmd += ["--disable", feat]
        cmd.append("-")
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        log.write_text(r.stdout[-200000:] + "\n--- stderr ---\n" + r.stderr[-20000:])
        if r.returncode != 0:
            die(f"codex exited {r.returncode}: {r.stderr.strip()[-400:]}")
        try:
            return json.loads(last.read_text())
        except (OSError, ValueError) as e:
            die(f"codex gave no valid JSON report: {e}")
    settings = {"sandbox": {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False,
                            "network": {"allowedDomains": meta["verifier_domains"]}}}
    cmd = ["claude", "-p", "--model", os.environ.get("AGENT_KIT_CLAUDE_MODEL", "claude-opus-5-5"),
           "--effort", "high", "--permission-mode", "dontAsk", "--allowedTools", "Read,Grep,Glob,Bash,Write,Edit",
           "--disallowedTools", "WebFetch,WebSearch,Bash(git push *),Bash(git commit *)",
           "--strict-mcp-config", "--setting-sources", "user", "--no-session-persistence",
           "--settings", json.dumps(settings), "--output-format", "json", "--json-schema", json.dumps(schema)]
    r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, cwd=wt, env=clean_env())
    log.write_text(r.stdout[-200000:] + "\n--- stderr ---\n" + r.stderr[-20000:])
    try:
        out = json.loads(r.stdout)
    except ValueError:
        die(f"claude exited {r.returncode} without JSON: {r.stderr.strip()[-400:]}")
    if out.get("is_error") or not out.get("structured_output"):
        die(f"claude gave no valid JSON report: {str(out.get('result'))[:400]}")
    return out["structured_output"]


def copy_writing_rules(skills_dir, dest):
    """Gives the verifier the kit's writing rules (unslop), when the skill is installed."""
    unslop = skills_dir / "unslop"
    if unslop.is_dir():
        shutil.copyfile(unslop / "SKILL.md", dest / "unslop.md")
        shutil.copyfile(unslop / "patterns.md", dest / "unslop-patterns.md")


def cell(s):
    return str(s).replace("|", "\\|").replace("\n", " ")
