#!/usr/bin/env python3
"""Command guard (agent-kit skill core:command-guard): blocks shell commands a repository forbids, before they run.

Runs as a PreToolUse hook on the shell tool in Claude Code and Codex. The repository's policy is
<repo>/.agent-kit/guard.json; without it the guard does nothing. On any internal error it blocks (fails closed).

    command_guard.py hook                    read the hook JSON on stdin (called by the plugin's hooks.json)
    command_guard.py check -- "<command>"    show the decision for one command line (exit 1 when blocked)

Policy format:
    {"rules": [
      {"id": "git-write", "command": "git", "args": [["add", "commit", "push"]], "reason": "..."},
      {"id": "git-branch-delete", "command": "git", "args": ["branch"], "flags": ["-d", "-D"], "reason": "..."},
      {"id": "deploy", "command": "make", "any": ["firebase-deploy*", "release-*"], "reason": "..."},
      {"id": "bare-flutter", "command": ["flutter", "dart"], "reason": "use fvm flutter / fvm dart"}
    ]}
- command: program name(s), after unwrapping env assignments, sudo/env/command/nohup/time, npx/pnpm dlx/yarn dlx,
  and `bash -c` / `sh -c` / `zsh -c` / `eval` scripts. Every part of a compound command (&&, ||, ;, |, &, newlines,
  parentheses, $(...) and backticks) is checked.
- args: positional arguments in order (options skipped; git's -C/-c values skipped); each item a glob or a list of
  globs. flags: at least one of these options must be present. any: at least one argument matches one glob.
  A rule with only `command` blocks the program itself.
"""
import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

WRAPPERS = {"sudo", "env", "command", "nohup", "time", "exec", "builtin", "nice", "caffeinate"}
SHELLS = {"bash", "sh", "zsh", "dash"}
VALUE_OPTIONS = {"git": {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"},
                 "make": {"-C", "-f", "--file", "--directory", "-I", "-j", "-l", "-o", "-W"},
                 "npx": {"-p", "--package"}, "gcloud": {"--project", "--region", "--format", "--account"}}
SEPARATORS = {"&&", "||", ";", "|", "&", "(", ")", ";;", "|&", "\n"}
PACKAGE_BIN = {"firebase-tools": "firebase", "@google-cloud/cli": "gcloud"}


def package_bin(spec):
    """npx package spec -> program name: drops the version (pkg@13, @scope/pkg@1) and maps known packages."""
    name = spec
    if name.startswith("@"):
        scope, _, rest = name[1:].partition("/")
        name = "@" + scope + "/" + rest.split("@", 1)[0]
    else:
        name = name.split("@", 1)[0]
    return PACKAGE_BIN.get(name, os.path.basename(name))


class GuardError(Exception):
    pass


def split_commands(line, depth=0):
    """Yield token lists, one per simple command, including nested scripts and substitutions."""
    if depth > 6:
        raise GuardError("command nesting too deep")
    for inner in re.findall(r"\$\(([^()]*(?:\([^()]*\)[^()]*)*)\)", line) + re.findall(r"`([^`]*)`", line):
        yield from split_commands(inner, depth + 1)
    lexer = shlex.shlex(line.replace("\\\n", " ").replace("\n", " ; "), posix=True, punctuation_chars=";&|()")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError as e:
        raise GuardError(f"cannot parse the command: {e}") from e
    cur = []
    for tok in tokens + ["\n"]:
        if tok in SEPARATORS or tok == "\n" or (tok and set(tok) <= set(";&|()")):
            if cur:
                yield from unwrap(cur, depth)
            cur = []
        else:
            cur.append(tok)


def unwrap(tokens, depth):
    """Strip env assignments and wrappers; recurse into shell -c scripts and eval."""
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t):
            i += 1
        elif t in WRAPPERS:
            i += 1
            while i < len(tokens) and tokens[i].startswith("-"):
                i += 1
        else:
            break
    tokens = tokens[i:]
    if not tokens:
        return
    prog = os.path.basename(tokens[0])
    if prog in SHELLS:
        for j, t in enumerate(tokens[1:], 1):
            if t.startswith("-") and "c" in t.lstrip("-") and j + 1 < len(tokens):
                yield from split_commands(tokens[j + 1], depth + 1)
                return
    if prog == "eval":
        yield from split_commands(" ".join(tokens[1:]), depth + 1)
        return
    if prog == "npx" or (prog in ("pnpm", "yarn", "bunx") and len(tokens) > 1):
        rest = tokens[1:]
        if prog in ("pnpm", "yarn") and rest and rest[0] in ("dlx", "exec"):
            rest = rest[1:]
        k = 0
        while k < len(rest) and rest[k].startswith("-"):
            k += 2 if rest[k] in VALUE_OPTIONS["npx"] else 1
        if k < len(rest):
            yield [package_bin(rest[k])] + rest[k + 1:]
            return
    yield [prog] + tokens[1:]


def positionals(prog, args):
    out, opts, skip = [], [], False
    values = VALUE_OPTIONS.get(prog, set())
    for a in args:
        if skip:
            skip = False
            continue
        if a.startswith("-") and a != "-":
            opts.append(a.split("=", 1)[0])
            if a in values:
                skip = True
            continue
        if prog == "make" and re.match(r"^[A-Za-z_][A-Za-z0-9_]*\??:?=", a):
            continue                                    # make VAR=value
        out.append(a)
    return out, opts


def glob_any(value, patterns):
    pats = patterns if isinstance(patterns, list) else [patterns]
    return any(fnmatch.fnmatchcase(value, p) for p in pats)


def matches(rule, cmd):
    progs = rule["command"] if isinstance(rule["command"], list) else [rule["command"]]
    if cmd[0] not in progs:
        return False
    pos, opts = positionals(cmd[0], cmd[1:])
    for k, want in enumerate(rule.get("args", [])):
        if k >= len(pos) or not glob_any(pos[k], want):
            return False
    if rule.get("flags") and not any(glob_any(o, rule["flags"]) for o in opts):
        return False
    if rule.get("any") and not any(glob_any(a, rule["any"]) for a in cmd[1:]):
        return False
    return True


def load_policy(root):
    p = root / ".agent-kit" / "guard.json"
    if not p.exists():
        return None
    try:
        policy = json.loads(p.read_text())
    except ValueError as e:
        raise GuardError(f"{p} is not valid JSON: {e}") from e
    rules = policy.get("rules")
    if not isinstance(rules, list):
        raise GuardError(f"{p}: `rules` must be a list")
    for i, r in enumerate(rules):
        if not isinstance(r, dict) or "command" not in r or not isinstance(r.get("reason"), str):
            raise GuardError(f"{p}: rules[{i}] needs `command` and `reason`")
        unknown = set(r) - {"id", "command", "args", "flags", "any", "reason"}
        if unknown:
            raise GuardError(f"{p}: rules[{i}] has unknown keys {sorted(unknown)}")
    return rules


def decide(rules, line):
    """(blocked, message) for one command line."""
    for cmd in split_commands(line):
        for r in rules:
            if matches(r, cmd):
                rid = f" [{r['id']}]" if r.get("id") else ""
                return True, f"Blocked by this repository's command guard{rid}: `{' '.join(cmd)[:160]}`. {r['reason']}"
    return False, ""


def repo_root(cwd):
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True, text=True)
    return Path(r.stdout.strip()) if r.returncode == 0 else Path(cwd)


def deny(message):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": message}}))


def hook():
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        tool_input = payload.get("tool_input") or {}
        line = tool_input.get("command")
        if isinstance(line, list):
            line = " ".join(shlex.quote(x) for x in line)
        if not isinstance(line, str) or not line.strip():
            return 0
        cwd = payload.get("cwd") or os.getcwd()
        rules = load_policy(repo_root(cwd if os.path.isdir(cwd) else os.getcwd()))
        if not rules:
            return 0
        blocked, message = decide(rules, line)
        if blocked:
            deny(message)
        return 0
    except Exception as e:                              # fail closed: an unreadable command or policy is blocked
        msg = f"command guard could not check this command ({type(e).__name__}: {e}); blocked to stay safe"
        deny(msg)
        print(msg, file=sys.stderr)
        return 2


def check(argv):
    line = " ".join(argv)
    rules = load_policy(repo_root(os.getcwd()))
    if not rules:
        print("no policy (.agent-kit/guard.json): allowed")
        return 0
    blocked, message = decide(rules, line)
    print(message if blocked else "allowed")
    return 1 if blocked else 0


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "hook":
        sys.exit(hook())
    if len(sys.argv) >= 2 and sys.argv[1] == "check":
        args = sys.argv[2:]
        if args and args[0] == "--":
            args = args[1:]
        try:
            sys.exit(check(args))
        except GuardError as e:
            print(f"command_guard: {e}", file=sys.stderr)
            sys.exit(2)
    print(__doc__)
    sys.exit(2)


if __name__ == "__main__":
    main()
