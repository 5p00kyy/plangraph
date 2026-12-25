# Working on one plan together

Two people who can both push to a repository can work from one plan. Each person runs their own plangraph on their own machine, with their own agent and budget. The shared plan is one file, `PLAN.md`, on a branch called `plan` in that repository; each of you keeps a copy in your plans folder.

Before you start:

- Both of you need push access to the repository. There are no accounts or invitations: a person is their GitHub name, from **Settings > General > Your GitHub name**, or the login `gh` is signed in as when that setting is empty.
- The plan's `repo:` line points at your clone of the repository, and that clone's `origin` remote is the repository you both push to.

## Share

Alice, on her machine:

```
$ plangraph share Projects/App.md
Shared Projects/App.md as PLAN.md on the plan branch of alice/demo. Its settings and cards stay on this computer.
The other person opens it with: plangraph open alice/demo
```

`share` creates a new branch called `plan` on the repository. The branch starts empty and holds only `PLAN.md`, so no code is on it and no CI runs there.

Settings that are only true on your machine (your checkout, board, reviewer, profiles, models, autonomy) and each task's `card::` and `worktree::` are taken out of the shared text and kept on your computer; see [What is shared](#what-is-shared) below. An open task that said `owner:: you` is no longer held for you: `share` takes the line out and lists those tasks in its output, because "you" means nothing to two people. On a shared plan you hold a task by taking it.

If the repository already has a `plan` branch, `share` refuses and tells you to open it instead; it never overwrites one. It also refuses a plan that continues in sub-plans through `plan::`, or that puts a `repo::` line on a section or task, and names them.

## Open

Bo, on his machine:

```
$ plangraph open alice/demo
Opened Shared/demo.md from alice/demo.
Your checkout is /srv/bo/demo. Autonomy is off, so nothing starts building.
```

`alice/demo` is GitHub's `owner/repo`; for a repository elsewhere, give its URL. plangraph looks for a clone under your code folder (**Settings > General > Code folder**) whose `origin` is that repository. When it cannot find one it asks for the path: `plangraph open alice/demo --checkout <path to your clone>`.

The plan arrives as `Shared/demo.md` in your plans folder, with your `repo` set to your clone and `autonomy` off, so opening someone else's plan never starts building. Running `open` again pulls the newest plan; it never pushes your copy over the other person's.

From then on alice works on `Projects/App.md`, the plan she shared, and bo works on `Shared/demo.md`, the plan he opened. Each of you runs the commands below on your own copy.

## Take

Taking a task tells the other person it is yours and shows what it will run on your machine. Bo takes the first task on the plan he opened:

```
$ plangraph take Shared/demo.md first
Took First task [first] as bo, Friday 14:53.
It runs:
- python3 -m pytest -q tests/test_first.py
- python3 -m pytest -q
```

Alice takes the second task on the plan she shared:

```
$ plangraph take Projects/App.md second
Took Second task [second] as alice, Friday 14:53.
It runs:
- python3 -m pytest -q tests/test_second.py
- python3 -m pytest -q
```

The task can be named by its id or its title. Taking writes `taken::` and `taken_at::` on the task and pushes that to the `plan` branch. Only ready tasks can be taken; a decision is answered by either person without taking it. One person can hold up to three open tasks at once, and `hold_limit:` in the plan's frontmatter changes the number for both.

From then on the other person's plangraph will not offer or start it. `plangraph next` (and the shared-plan panel at the top of Home) leads with three groups. On alice's copy:

```
$ plangraph next Projects/App.md
Yours (1):
- Second task [second]
Free (0):
- nothing
bo has (1):
- First task [first]

Waves (1):
Wave 1: First task [first], Second task [second]
```

If the other person already has the task, taking refuses with a plain sentence and changes nothing. Bo tries the second task on his copy:

```
$ plangraph take Shared/demo.md second
ERROR: alice has had this since Friday 14:53
```

Changed your mind? Hand it back. Alice runs this on her copy:

```
$ plangraph hand-back Projects/App.md second
Handed back Second task [second].
```

`hand-back` is refused while a builder on your machine is working on the task. To point the other person at a free task without holding it, alice runs `plangraph suggest Projects/App.md second bo`, which writes `suggested:: bo`; it holds nothing and clears when anyone takes the task.

### A plan's commands run on your machine

The commands shown by `take` are the task's `run:` and `test:` accept lines, plus the plan's `test:`, `typecheck:`, `precheck:`, `ci_check:`, `setup:` and `rebuild:`. They run on the machine that sends, builds or checks the task, with your user's rights, in your checkout, with your agent and budget. GitHub never runs them.

If the other person changes any of those commands after you have taken the task, plangraph waits before it is sent and before any check runs, and shows what changed before and after. You look at it and mark it as seen with **Looks fine** in the task sheet before it continues. A change you make through plangraph on your machine counts as seen. One you edit into the plan file by hand does not, so plangraph shows you that one too.

## Finish

When the work lands (its checks pass, a reviewer approves, and it merges, or you accept it), plangraph writes `status:: done` to the shared plan, so both of you see it done. `taken::` stays on the task as the record of who did it.

If you do a task by hand, ticking it off is an ordinary plan edit: set its `status::` to `done` in the file, or run `plangraph apply` on the plan. Bo ticks off the first task on the plan he opened:

```
$ plangraph apply Shared/demo.md '[{"op": "status", "node": "first", "value": "done"}]' --write
CONFLICT: Changed on disk since you read it: Shared/demo.md. Re-read and retry.
```

Bo's copy is behind alice's, so `apply` pulls the newest plan first and refuses this once. That pull has brought the newest plan in, so run the command again:

```
$ plangraph apply Shared/demo.md '[{"op": "status", "node": "first", "value": "done"}]' --write
WRITTEN: Shared/demo.md
Status: first ready -> done
Status: root ready -> active
No longer ready: first
Critical path changed: Second task

Diff:
--- Shared/demo.md
+++ Shared/demo.md
@@ -9,3 +9,3 @@
 id:: first
-status:: next
+status:: done
 code:: tests/test_first.py
```

It is pushed as one commit like any other change. The shared plan then holds:

```
## First task
id:: first
status:: done
code:: tests/test_first.py
accept:: run: python3 -m pytest -q tests/test_first.py
taken:: bo
taken_at:: 2026-12-25T04:53Z
```

`plangraph node Shared/demo.md first` shows it on either machine:

```
$ plangraph node Shared/demo.md first
First task [first] done kind=task size=- owner=-
Path: Demo plan
File: Shared/demo.md:8
Accept: run: python3 -m pytest -q tests/test_first.py
Code: tests/test_first.py
Upstream: -
Downstream: -
```

If GitHub can't be reached when it is time to tick a finished task done, the merge stands. The `status:: done` tick is kept as owed and shown as "Merged. Telling the plan as soon as GitHub answers."; the task is not sent again, and the tick goes out on a later factory check when GitHub answers. If the other person removed the task from the plan meanwhile, the owed tick is dropped.

## What is shared

Every change to a shared plan is one commit pushed to the `plan` branch, without force. If both of you change the plan at the same moment, the first push wins: the other plangraph fetches the newest plan, checks that its change still makes sense, and tries again. Each change is checked against the freshly pulled text, so a task the other person just took is refused rather than taken twice.

In the shared file: everything in the plan file except the local lines listed below. That includes the tasks and their text (titles, descriptions, `status::`, `accept::`, `code::`, `needs::`, `size::`, `kind::`, `type::`, `owner::`, `taken::`, `taken_at::`, `suggested::`), custom fields, and the plan-wide lines both people must build and land the same way: `workspace:`, `land:`, `test:`, `typecheck:`, `precheck:`, `ci_check:`, `setup:`, `rebuild:`, `generated:` and `hold_limit:`.

On your machine only, kept in plangraph's state folder (`$XDG_STATE_HOME/plangraph`, default `~/.local/state/plangraph`):

- `repo`, `repo_host`, `board`, `assignee`, `reviewer`, `reviewer_light`, `reviewer_heavy`, `critic`, `planner`, `spec_writer`, `agent_profile`, `researcher_profile`, `lessons_profile`, `builder_model`, `builder_provider`, `autonomy`, `autosend`, `flow`, `parallel`, `notify` and `commit_on_accept`.
- Each task's `card::` (your Kanban card) and `worktree::` (your working copy).
- Your journal, settings and API keys.

Sharing moves those lines out of the shared text into your local notes. When the other person opens the plan, their checkout is their own clone and their autonomy starts off.

The plan in your plans folder is still an ordinary Markdown file. Edit it by hand and the edit goes out on the next sync as a commit called "Edit the plan by hand". If the other person changed the plan first, your edited text is saved beside the plan as `App (your edit 2026-12-25 14-44).md` without `type: plan`, the repository's version becomes the plan, and the shared-plan panel names the saved file.

## Who can change the plan

Anyone who can push to the repository can change the plan. There are no accounts, roles or permissions on the plan: a person is their GitHub username, and the repository's push access is the permission. Anyone with push access can edit the plan, take or hand back tasks, and change the commands tasks run, through plangraph or with git. Taking is a note on the task (`taken::`), not a lock on the repository: plangraph on both machines respects it, but a person with push access can change it.

The plan lives on the `plan` branch of the repository. On a public repository the plan is public: anyone can read `PLAN.md` and its commit history, including task text, who has taken what, and every command. Do not put secrets in a plan. On a private repository, anyone who can read the repository can read it.

## When GitHub can't be reached

plangraph keeps the last copy of the shared plan on your machine, so you can still look at it while offline. The shared-plan panel says when GitHub was last reached ("Last checked 14:05. You can look, but taking waits until GitHub answers") and takes the Take and Hand back buttons off.

Any change you make through plangraph while GitHub can't be reached (a take, hand-back, suggestion or edit) is refused and nothing is written, on your machine or the repository:

```
ERROR: GitHub can't be reached, so this change wasn't made. The plan is as it was.
```

`share` says "GitHub can't be reached, so the plan wasn't shared." and `open` says "GitHub can't be reached, so the plan wasn't opened." Each is followed by git's own error text. A hand edit to the plan file while offline stays in your plans folder and goes out on the next sync: as a commit if the other person has not changed the plan, otherwise saved beside it as above. When GitHub answers again, the next sync brings the other person's changes in: the app checks each shared plan once a minute while it is open, and every change you make pulls the newest plan first. A read on the command line (`next`, `show`) shows the copy on your machine; the next write pulls the newest plan first.

## A note on the examples

The names and paths in the examples are made up; yours will differ.
