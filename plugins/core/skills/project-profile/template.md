---
base_branch: main
test_command: ""
lint_command: ""
allow_commit: false
allow_push: false
fix_priorities: P0,P1,P2
verifier_network: false
verifier_domains: ""
timeout_minutes: 30
language: en
worktree_links: ""
setup_command: ""
isolate_commands: true
sandbox_write_paths: ""
memory_stop_check: true
skill_routing: true
specs_dir: docs/specs
---
# Project rules for agents

## Git
- Commits: (who may commit, message format, sign-off, one commit per fix, ...)
- Push: agents never push.
- Branches: (naming, protected branches, where work happens)

## Build, test and run
- (how to install dependencies, run tests, run the app, emulators or local services needed)

## Architecture and conventions
- (layers, folder structure, state management, patterns the code must follow)

## Off-limits
- (files, folders or systems agents must not change: generated code, migrations, infrastructure, secrets, ...)

## Review focus
- (what matters most in reviews here: for example security rules, cost per request, offline support)
