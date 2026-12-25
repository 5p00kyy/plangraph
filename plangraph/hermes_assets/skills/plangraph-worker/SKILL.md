---
name: plangraph-worker
description: "Use when working a plangraph Kanban build card: starting point, file ownership, acceptance runs, report format."
---

# Working a plangraph card

The card body is your whole contract. Work top to bottom; do not improvise scope.

## Before you write code

- Read the brief's **Starting point** section first: repo, branch, HEAD, tracked files and the
  test baseline that was true when the card was made. Trust it; don't re-derive it.
- Read the repo's AGENTS.md only when the brief says "Read the repo's AGENTS.md first"; otherwise its
  rules are already inlined under Repo rules.
- Start lean: `cd` into the worktree once, open the files under **Owns** and the test file nearest
  them, then write code. Good runs make their first edit within about 10 tool calls; open other files
  only for a name you actually need, and search (`search_files`) before reading a whole large file.
- **Owns** lists the only files you may edit. Never edit files under **Do not touch** — another
  open task owns them. Adding new files inside your own area is fine.
- Never edit or delete existing tests just to make them pass. Adding a test that proves your fix is fine and encouraged:
  put it in a test file the card's **Owns** lists (or a new one). Adding to an existing test file the card does not
  own is stopped by the hand-off gate as tampering; if you need one, `kanban_block(needs_input)` once, naming the
  file, and stop.
- In a shared folder (several cards on one worktree) another worker can rewrite a file between your
  `read_file` and your edit, and `git status` shows their edits mixed with yours. Re-read the region right
  before each patch and take the "modified since you last read it" warning seriously; attribute suite
  failures by copying the worktree to scratch and stripping only your hunks there, never with `git stash`.

## Before you finish

- Run every `run:` command under **Done when**, in the repo, from a clean shell. Paste the real
  output into your report. If one cannot pass without touching files you don't own, stop and report.
- Don't run the whole test suite (minutes per run, often more than once per card). `plangraph verify`
  runs the tests near your change and the full suite runs at landing. While editing, run only your
  own test file.
- A `run:` line naming a test file that doesn't exist yet means you write that file: it is in Owns.
  Cover the adversarial case the description names; builders that test only the happy path get sent
  back by the reviewer.
- If the brief has a **Look at it** step, follow it (the `plangraph-look` skill covers the detail).
- If a `run:` line uses `.venv/bin/python` and your worktree has no `.venv`, link the main checkout's (`ln -s <main checkout>/.venv .venv`, it is gitignored) so the line runs as written.

## Handing off in the lane flow

When the plan runs the lane flow (the brief names a reviewer, or the plan has `reviewer:`), you do not
finish the card yourself. The card goes to a reviewer on the same card.

1. Run `plangraph verify <plan> <node>` (the brief gives both) in your workspace, and fix every red line
   first. Never hand off without green checks: don't weaken a check, edit the plan, or edit existing
   tests to get green. If it cannot go green inside your owned files, `kanban_block` with the reason.
   - `verify` cannot find the plan, or says the plan is missing: do not copy the plan, set `PLANGRAPH_VAULT`
     or patch a copy. Run it exactly as the brief gives it, and if it still cannot find the plan,
     `kanban_block(needs_input)` once with the exact command and its output. Verify run on a copy proves
     nothing: the hand-off gate reads the real plan.
   - The hand-off gate stops you with `tamper_undeclared_edit` when you added tests to an existing test file and the
     plan names no `test:` suite or does not list that file in the node's `code::`. That is a plan edit, and plan edits
     are the owner's: block once with the exact lines to add (`test: <suite command>` in the plan's frontmatter, the
     test file in the node's `code::`), then stop; do not retry the hand-off.
   - A red can be **scope**, not tests: any changed file outside the node's `code::` (plus its ancestors') fails
     the gate. A node with no `code::` line can never pass: `kanban_block(needs_input)` asking for `code::`,
     leave a `finding:` comment, never edit the plan.
   - A `screen:` accept line must start with one of the screen check names (`fills-viewport`, `no-stretch`,
     `no-bars`, `no-page-errors`, `long-press-prevented`, `element-visible <css>`); prose never passes,
     and a plan with no `preview:` makes every screen check red. Don't spend rounds on UI: block asking for the
     line to become `you:` (or a real check plus `preview:`).
2. Hand off with `kanban_request_review(summary=<what changed, the commands you ran and what they
   printed, ending with the COMMIT: and TESTING: blocks the brief describes>, reviewer=<the reviewer
   profile named in the brief>)`. The commit message is published as the commit and the pull request;
   the gate refuses a missing or thin one with the reason. Always pass `reviewer=`: a hand-off
   with none can come back to you, and you would review your own work. Use `kanban_complete` only when
   the brief says there is no reviewer.
3. If the hand-off tool returns an error, read it, fix what it asks and call it again.

## When the plan is shared

This section applies only when the plan is shared with another person. On a plan only you
use, ignore it and work as before.

Work only on the task you were given. When it grows past that:

- Something needed to finish this task: do it.
- A free task on the plan: finish yours first. `plangraph next <plan>` lists it under Free;
  `plangraph take <plan> <task>` or the `plan` tool `take` action takes it once yours is done.
- A task the other person holds: stop and say so in the hand-off.
- Work that is not on the plan: report it as found work (a `finding:` comment) and carry on.

## Things you find along the way

Never create cards or edit the plan for something outside your task (a bug next door, a missing check, a
follow-up). Leave a `kanban_comment` on your own card whose body starts with `finding:`, one finding per
comment, one plain line each: `finding: <what is wrong or missing, and the file or command that shows it>`.
The owner decides what becomes work. Do not fix it unless it is inside **Owns**.

## Lessons

- If a `plangraph-lessons` skill is available, load it first: it holds reviewed lessons from past failures.
- Never edit `plangraph-*` skills yourself: they are reset on every deploy and your edit is lost. When a run
  teaches you something durable, leave a comment on your own card: `finding: lesson: <one imperative line,
  naming the evidence>`. `plangraph lessons scan` picks it up and the owner decides whether it is kept.
- More gotchas (shared worktrees, blocked tools, fixture app, screenshots): `references/pitfalls.md`.

## Report format

Your card result:

```
Files changed: <paths>
<each Done-when run command and its output>
Open questions / things that should become new plan nodes: <or none>
Looked: <what you checked and the PNG paths>   # only when the brief had a Look at it step
LESSON: <one line>                             # up to 3, optional
```

`LESSON:` lines are for durable, repo-specific facts this run taught you (a gotcha, a real command,
a quirk of the toolchain) — things worth writing down. Skip anything obvious or task-specific; the
reviewer decides which lessons are kept.
