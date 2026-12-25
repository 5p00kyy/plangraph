---
name: plangraph-planner
description: "Use when turning a one-paragraph goal into a plangraph plan: survey the real system, decisions, spikes, anchored slices, typed checks, plangraph check until clean, then a critic pass."
---

# Turn a goal into a plan

Given one paragraph of intent, write a plan file the tool and the workers can
act on: frontmatter, then `##` sections holding `###` task nodes with plain
`key:: value` lines (`id::`, `needs::`, `size::`, `code::`, `new::`,
`accept::`, `kind::`, `role::`, `status::`). Put exact function names, signatures and
contracts in the node body: the body is the worker's only spec.

Five steps, in order. Skipping the first is how plans end up well formed and
wrong.

## 1. Survey: read the system before writing

- Run `plangraph survey <plan> --goal "<goal>"` and plan from its output: the
  components the goal touches, their main files, how they connect, recent
  churn, open work and the decisions that bind them. If `survey` isn't
  available yet, read the project's `System.md` (beside the plan), the repo's
  `AGENTS.md`, and the files you expect to touch.
- Read current state live from git and the board; never plan from a stored summary, because stored beliefs go stale.
- Refresh the repo's code map (`plangraph refresh <plan>`) before writing tasks: a stale or missing map makes the clash and risk checks silently fall back to the `code::` lists you wrote.
- Check `repo:` is the checkout the builders commit to, on the machine where
  your `run:` lines execute. If every check starts `ssh <host>`, the repo is
  on that host: say so in the plan and don't point `repo:` at a local copy.
- Never name a file you haven't seen. A file the task creates goes in `new::`
  as well as `code::`.

## 2. Frame: outcome, decisions, unknowns

- One paragraph: what will be true when this is done, and what is out.
- Ask at most 5 questions only the owner can answer. Each becomes a
  `kind:: decision` node with a plain question, 2-3 `option::` lines naming
  the choice and its tradeoff, and `owner:: you`. Skip any decision not needed
  before the first slice.
- For a big or uncertain project, run two to four read-only research passes first, one per unknown, and write or rewrite slices only after the findings land.
- Anything you are not sure can be built becomes a `kind:: research` node:
  one sitting, 2-3 files, a `finding::` line when done, and at least one task
  that `needs::` it (else `research-unused`).

## 3. Shape: anchored vertical slices

- Each slice ends with something visible or runnable, never a layer finished
  alone. Something must be playable within the first three buildable tasks.
- One task is one behaviour a test can prove: at most 3 files (else
  `too-big`), roughly 120 lines. Signs it's two tasks: "and also" in the
  description, accept lines testing unrelated behaviour, backend plus UI, or
  code in more than two components of the system map.
- Anchor every task: `code::` names real files (or `new::` ones); `needs::`
  names the decision or task it depends on.
- Set `role::` only when another role fits the task better than the builder, and
  only to a name the live roles list has; leave it out for builder work.
- Don't anchor a task on a whole directory: it clashes with every task beneath it and serialises the queue.
- Split a task when it fails a readiness check or a build attempt, not up front; the children cover the parent and nothing more.
- Give every task one adversarial case the builder is likely to miss, because
  builders write their own tests.

## What a task must say

A task says what works when it is done: `accept::` lines a machine can check. Say what it
leaves out in an `Out of scope:` line in the body. Name the files it expects to touch in
`code::`, and add `new::` for files it creates. Size it to a day or two of one person's
work: `size:: S` or `size:: M`, not `L` or `XL`. If it is bigger, ask the `plan` tool
`suggest_split` action for a split. Run `plangraph check <plan>` before dispatch.

## Accept lines are typed

- `run: <command>`: exits 0 or the task is not done. Name only the task's own
  test file; the plan's `test:` runs the full suite at landing, and naming a
  file another task owns trips `accept-foreign-file`.
- `file: <path> exists`: for research notes and generated files.
- `screen: <check>`: judged against the plan's `preview:` in a real browser.
  Every task that owns UI code gets one (`fills-viewport`, `no-stretch`
  (only where the code draws a canvas or image; on a plain HTML/CSS page
  it has nothing to measure and is reported as not applicable), `no-bars`, `no-page-errors`, `long-press-prevented`,
  `element-visible <selector>`; suffix `@phone` or `@desktop`). A per-line
  query (`?fixture=x&at=home`) goes BEFORE the `@phone` suffix, or the
  suffix is read as part of the selector. For an app that needs a backend,
  judge a fixture build: `preview_root:` must be a non-hidden folder inside
  the repo (the folder your fixture build writes to).
- A task with `screen:` lines must `needs::` every task that creates a file
  the preview page loads (its stylesheet, scripts, the page itself): not in
  parallel with them, or the page 404s on files that do not exist yet. Plan
  check warns `screen-needs-asset` when it does not.
- Node tests: write `run: node --test` or `run: node --test tests/*.test.js`
  (a glob). Never `node --test tests/` or `node --test test/`: on Node 24 a
  directory is read as a file and fails.
- `you: <check>`: an owner eyeball, only for taste. If a machine could check
  it, it isn't a `you:` line. Plain prose lines are `prose-accept` warnings.

## 4. Check: shape and truth

1. Save the plan, run `plangraph check <absolute plan path>`, and fix every
   warning before dispatch: they are plan bugs, not advice.
2. Then check what `check` can't yet: frontmatter switches hold allowed values
   (`autonomy` is off, shadow or auto; anything else silently reads as off),
   every `code::` file exists or is `new::`, and the plan doesn't contradict a
   decision already recorded.

## 5. Critique

Request one critic pass with `plangraph critique <plan>` (it needs a critic profile: `critic: <profile>` in
the plan's frontmatter; if it says there is none, skip this step and say so). The critic sees the plan and the same survey context. Its
findings come back as proposals: apply the ones you agree with, say why you
dropped the rest, and re-run the check.

Judge a plan by the faults found after dispatch, not by how clean the checks looked beforehand.

## Example fragment

```
---
repo: ~/projects/widget
preview: app/index.html
test: npm test
---
# Widget
Ship the widget.

## Shell
code:: app/index.html, app/render.js
new:: app/render.js
accept:: run: node build.js
accept:: screen: fills-viewport @phone
```
