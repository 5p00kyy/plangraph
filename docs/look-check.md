# The look check

Some of a task's Done-when can only be judged by looking at the result. A `look:` accept line names
screenshots the task left in its own working copy; a role whose model can see scores them against a
fixed rubric in one call; the score and the numbered defects go in the journal; and a score under the
line's pass mark sends the task back to its role with the defects as the note, before the reviewer ever
sees it.

The roles table — which roles exist, and which one can see — is [Roles](roles.md).

## The `look:` line

    accept:: look: <glob> [min N]

A task with a screen to judge adds the line next to its other checks:

    ## The settings panel
    accept:: run: npm test
    accept:: look: shots/*.png min 8

- **`<glob>`** names the screenshots to score. It is resolved inside the task's **own working copy**,
  so it is relative: `shots/*.png`. A hit counts only when it is a real file that still lands inside
  the working copy once symlinks are followed and whose first bytes are the PNG signature, so a
  directory, a broken link, a symlink pointing out of the copy and a file that is not a PNG are all
  ignored. Matches are scored in sorted order. A task can write the shots itself, or take them with
  `plangraph see <plan> --node <id> --out shots`, which writes `desktop.png` and `phone.png`.
- **`min N`** is the pass mark for that one line: a whole number from 0 to 10. Without it the line takes
  the default. `min` must be followed by whitespace, so a glob that merely begins with those letters
  (`min*.png`) is still a glob.
- `look:` is a typed accept line like `run:` and `screen:` (the kind is case-insensitive), and it is
  never read as prose.
- **`plangraph verify` does not run it.** The criterion keeps its `look` kind and no verdict: the
  factory scores it when the card is handed off for review.
- A line the plan check cannot use is a warning, never a crash, and the line is then left out of the
  scoring rather than taking a tick down. `plangraph check <plan>` reports `look-bad-glob` (no glob, an
  absolute one, or one that climbs out with `..`), `look-bad-min` (a pass mark that is not a whole
  number from 0 to 10) and `look-no-vision` (no role has vision on, so nothing could score the shots).

## The rubric

Five numbered criteria, weighed into **one score out of 10**:

1. The layout fills the space: no empty bands, letterboxing or dead area.
2. The text is readable: right size, contrast and line length.
3. Nothing overlaps, and nothing is cut off at an edge.
4. It matches the screen the task described.
5. No error text, stack trace or blank render is visible.

10 means every criterion passes; an empty defect list means nothing is wrong. Every defect is one short
line saying which tile it is on and what is wrong, and the task's own description of the screen goes
with the question, so the judgement is against the screen that was asked for, not the one that turned
up.

**One call.** The matched screenshots are tiled into one contact sheet, each tile labelled with its
file name in reading order, and that sheet is scored in a single call. When no sheet can be built (an
image the sheet code cannot read), each image is scored in its own call instead: the lowest score
stands, the defects of every image are kept, and the entry says why.

Every failure is a result and never a crash, and every one writes a journal entry and fails the line:

- no file matches the glob — score 0, defect `no screenshots matched <glob>`;
- no role has vision on — score 0, with a defect saying so;
- the reply holds no usable score — score 0, defect `look reply unreadable`;
- the call itself fails — score 0, with a defect naming the failure.

## The pass mark

A line passes when its score **reaches** its pass mark. The default is **7 out of 10**; `min N` raises
or lowers it per line, so one screen can be held to a higher bar than another. `min 0` passes any
score.

## The journal entry

Every scored line writes one `look.scored` entry: `score`, the numbered `defects` (also in `note`),
`passed`, `glob`, `min_score`, `images` (the matched files, in tile order), `sheet` (the contact sheet
that was sent, empty when each image was scored on its own), `profile` (the vision role's Hermes
profile), `fallback` (why no sheet was built) and `note`, which reads:

    look score 4/10 against pass mark 7: fail
    1. the header overlaps the panel
    2. the grid is empty

The factory writes one `factory.look` entry per hand-off — `passed`, `scored` (how many lines),
`failed`, `scores` and the send-back `note` — so a later tick reads that entry instead of spending a
second vision call. A send-back the factory made itself is a `factory.sent_back` entry marked
`look: true`.

## The send-back note

A line under its pass mark sends the card back to the profile that carries its role, with the note as
the comment on the card:

    look score 4/10 (min 7):
    1. the header overlaps the panel

One block per failing line, in the order the lines are written, and a failing line whose result named no
defects says so on a line of its own. A line that passed contributes nothing, not even its score. That
send-back counts as one review round on the card's role — the count the two-round reroute reads — and a
send-back Kanban refused writes nothing and burns no round.

A card the reviewer has already claimed is scored the same way and never verified or landed: the note
goes on the card as a comment and the landing waits. A card Kanban cannot move back at all — one
already done — is raised for you with the note as the reason. Either way the reviewer never gets to
approve a card whose look failed.

The look is scored on the first tick that sees the card's newest hand-off, whatever the card's status
by then, so the vision call is spent once per hand-off. A task with no working copy has nothing to
score, and its `look:` lines are never scored.
