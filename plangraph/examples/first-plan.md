---
type: plan
project: Example
example: true
test: node --test       # your suite; see https://github.com/5p00kyy/plangraph/blob/main/docs/plan-format.md#tests-and-the-gate
---
# Example plan
A sample to look around in: four tasks, one already decided, so you can see what ready, waiting and done look like.
Nothing in it is built or run. Click a task to read it, edit this file in any editor and watch the graph change,
then make your own plan with New plan. Delete this file whenever you like.

## Pick the shape
kind:: decision
owner:: you
What should the first version do?
option:: One page, one action
option:: Two pages, one action
status:: done

## Write the page
needs:: [[#Pick the shape]]
code:: web/index.html
size:: S
status:: next
accept:: run: node --test web/test/page.test.js

## Wire the action
needs:: [[#Write the page]]
code:: web/app.js
size:: S
accept:: run: node --test web/test/action.test.js

## Show it to one person
needs:: [[#Wire the action]]
kind:: milestone
accept:: you: a friend used it without help
