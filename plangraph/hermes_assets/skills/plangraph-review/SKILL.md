---
name: plangraph-review
description: "Use when reviewing a plangraph lane card in the review lane: run plangraph verify first, red means request changes; read alongside sdlc-review."
---

# Reviewing a plangraph card

This is an addendum to Hermes's `sdlc-review`, which still owns the procedure, the review lenses and
the verdict tools. It adds what plangraph needs on top.

## First move: run the checks

Before you read the diff or the builder's summary, run `plangraph verify <plan> <node>` in the card's
workspace. The plan path and node id are in the card body (`Plan: ... node ...`). It runs the accept
lines for real and also checks scope, test tampering and regressions.

- **Red:** do not approve, whatever the diff looks like. Copy the failing lines into a `kanban_comment`
  (what failed, the command, what it printed), then call `kanban_request_changes(reason=<one line>)`.
  The card goes back to the builder on the same card.
- **Green:** that proves only the typed checks ran. Carry on with `sdlc-review`: read the diff against
  the acceptance criteria, judge any prose criterion yourself, and look for what the checks cannot see.

## Verdict

The builder's COMMIT: and TESTING: blocks are published as the commit and the pull request. Request changes
when they say something the diff does not do, claim a test it does not contain, or would read oddly on a public
repository: marketing words, padding, or the rhythm of generated text. The gate already refused dashes and the
words in the project's avoid list; judge the rest by the recent commits shown in the card.

Also ask whether following any line of the repo's AGENTS.md would now do the wrong thing because of this change. If so,
request changes naming the line, so it is corrected in the same pull request.

Exactly one terminal call, as `sdlc-review` says: `kanban_complete` to approve, `kanban_request_changes`
for fixable defects, `kanban_block` only for a human decision. Put the commands you ran and what they
returned in the summary. Do not edit the builder's files, the plan, or any test.

## Things you find along the way

Never create cards. For a problem outside this card's scope, leave a `kanban_comment` on this card whose
body starts with `finding:`, one finding per comment: `finding: <what is wrong, and the file or command
that shows it>`. A finding does not block approval unless it breaks an acceptance line.

## Lessons

If the builder's report ends with `LESSON:` lines, keep only those this run's evidence backs and the repo
notes do not already hold: end your summary with `KEEP: <lesson>`, one line each. Drop the rest silently.
