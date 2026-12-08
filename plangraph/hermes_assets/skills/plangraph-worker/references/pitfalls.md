# Worker pitfalls

Longer notes behind `SKILL.md`. Each was learned on a real card.

## Plan, scope and screen lines

- `screen:` lines are machine-parsed: the first word must be one of the screen checks (`fills-viewport`,
  `no-stretch`, `no-bars`, `no-page-errors`, `long-press-prevented`, `element-visible <css sel>`), optionally
  `@phone` / `@desktop`. `screen: phone Home shows a strip` fails as `unknown screen check 'phone'`. Block;
  don't rewrite the plan. The repaired line goes in your block reason.
- `plangraph see` refuses a plan without `preview:` ("this plan has no preview"), so every screen check is
  red whatever the UI does. Plan edits are the owner's.
- Scope comes from `verify.owned_and_checkout`: the node's `code::` plus its ancestors'. No `code::` means
  nothing you change can pass; the brief's Owns section then reads "No code:: anchors". Block, don't edit.
- Plan not found by `verify`: block once with the command and its output. Do not copy the plan elsewhere or
  set `PLANGRAPH_VAULT` yourself: a green run on a copy is not the check the gate runs.

## Shared worktrees

- Siblings leave uncommitted edits in the same worktree: `git diff <file>` is the union of everyone's hunks.
  `git apply -R` of that diff reverts theirs too and their code then breaks (AttributeError) and proves
  nothing. To attribute a failure, copy the worktree to scratch and edit your behaviour out line by line.
  Never `git stash`.
- The owner accepts cards one at a time and may check out or re-commit other files while you work, so
  `git status` can show the tree briefly reverted or your new test as untracked. Re-check before panicking.
- Your own `run:` line is green but verify is red only in files a sibling owns: don't complete and don't
  touch their files. Comment the evidence on your card and `kanban_block(kind="dependency")`. (The hand-off
  gate scopes the regression to tests touching your changed files; the full suite runs at landing.)

## Tools and environment

- Some single-query Kanban runs block `execute_code`, `python3 -c`, heredocs and `rm -rf`. Write the script
  with `write_file` to scratch and run the file.
- `python -m plangraph` has no `__main__`: use the `plangraph` console script or `python -m plangraph.cli`.
- `capture_screenshot(name)` writes `<name>` into the current directory: call it with no argument or pass a
  scratch path, else PNGs land in the repo root as untracked files.
- Real UI while working on a web front end: start the project's dev server on a spare port, stop it by its own PID
  (never a broad `pkill -f`), and poll for elements that mount after a click instead of sleeping once.
