import { test } from 'node:test'
import assert from 'node:assert/strict'
import { answerText, buildAnswers, cleanName, cleanPath, deriveName, defaultPath, DRAFT_TIME, elapsedSecs, ideasGate, kebab, nextName, parseNotes, repoNameProblem, secs, summaryLine, togglePick } from '../src/intake-form'
import { buildOutline, countsLine } from '../src/intake-outline'

test('a plan name comes from the first real line of the ideas, bullets and links stripped', () => {
  assert.equal(deriveName('- office move to a new house this weekend: new desks maybe'), 'Office move to a new house')
  assert.equal(deriveName('\n\n  1) Buy a bike https://x.com/y'), 'Buy a bike')
  assert.equal(deriveName('   '), '')
})

test('names are safe for a vault path', () => {
  assert.equal(cleanName('a/b: c?  d'), 'a b c d')
  assert.equal(defaultPath('Move'), 'Projects/Move/Plan.md')
  assert.equal(defaultPath(''), '')
})

test('a typed path becomes vault-relative markdown', () => {
  assert.equal(cleanPath('/Projects/x'), 'Projects/x.md')
  assert.equal(cleanPath('Projects//x/Plan.md'), 'Projects/x/Plan.md')
  assert.equal(cleanPath('  '), '')
})

test('notes split on lines and commas, blanks and repeats gone', () => {
  assert.deepEqual(parseNotes('a.md, b.md\n\na.md\n c.md '), ['a.md', 'b.md', 'c.md'])
})

test('start over bumps the name so it cannot hit the plan file left behind', () => {
  assert.equal(nextName('Move'), 'Move 2')
  assert.equal(nextName('Move 2'), 'Move 3')
})

test('an answer is the tapped suggestions then the typed words; blanks drop out', () => {
  const qs = [{ id: 'q1', q: 'When?', suggestions: ['Sat', 'Sun'] }, { id: 'q2', q: 'Who?', suggestions: [] }, { id: 'q3', q: 'Why?', suggestions: [] }]
  let a = togglePick(undefined, 'Sat')
  a = togglePick(a, 'Sun'); a = togglePick(a, 'Sun')
  assert.deepEqual(a.picks, ['Sat'])
  assert.equal(answerText({ picks: ['Sat'], text: ' before noon ' }), 'Sat — before noon')
  assert.deepEqual(buildAnswers(qs, { q1: a, q2: { picks: [], text: '  ' } }), [{ q: 'When?', a: 'Sat' }])
})

test('elapsed reads in minutes past a minute', () => { assert.equal(secs(45), '45 s'); assert.equal(secs(80), '1 min 20 s') })

const add = (id: string, title: string, parent: string, fields: Record<string, unknown> = {}, desc = '') =>
  ({ op: 'add', parent, title, fields: { id, ...fields }, desc })

test('the draft outlines as decisions, sections, tasks, with counts', () => {
  const o = buildOutline([
    add('d', 'Keep the subnet?', 'root', { kind: 'decision', option: ['keep', 'change'] }, 'Which subnet?'),
    add('net', 'Network', 'root'),
    add('t1', 'Plug in router', 'net', { kind: 'task', size: 'S', accept: ['you: internet works'], needs: ['d'] }),
    add('t2', 'DNS', 'net', { kind: 'task', size: 'M', accept: ['run: nslookup x'] }),
    add('r', 'Check backups', 'root'),
    add('r1', 'What backs up?', 'r', { kind: 'research', size: 'S' }),
    add('lonely', 'Loose task', 'root', { kind: 'task' }),
  ] as never)
  assert.equal(o.decisions.length, 1)
  assert.deepEqual(o.decisions[0].options, ['keep', 'change'])
  assert.deepEqual(o.sections.map((s) => [s.title, s.tasks.length]), [['Network', 2], ['Check backups', 1], ['Other', 1]])
  assert.equal(o.sections[0].tasks[0].done, 'internet works')
  assert.equal(o.sections[0].tasks[1].done, 'command succeeds: nslookup x')
  assert.equal(countsLine(o.counts), '3 sections · 4 tasks · 1 decision for you')
})

test('an empty or non-add draft outlines as nothing, never throws', () => {
  assert.equal(buildOutline([]).sections.length, 0)
  assert.equal(buildOutline([{ op: 'set', node: 'x' }] as never).counts.tasks, 0)
  assert.equal(buildOutline(undefined as never).sections.length, 0)
})

import { plainError, isExists, errorDetails } from '../src/newplan-store'
test('a planner timeout is said in plain words, with nothing kept', () => {
  assert.match(plainError("The planner 'reviewer' did not answer within 240 s.", 'P/X.md'), /took longer than 240 seconds.*Nothing was kept/)
  assert.match(plainError('the spec writer did not give ops that apply: x', 'P/X.md'), /Nothing was kept/)
  assert.match(plainError(null, 'P/X.md'), /did not finish/)
})
test('a refused draft shows the real reason first, the rest as details, and still says nothing was kept', () => {
  const m = "the spec writer did not give ops that apply: 'shell' and the open task 'info' both edit index.html, styles.css and neither needs the other; New check [warn] too-big on order-form: This task touches 4 files"
  const t = plainError(m, 'P/X.md')
  assert.match(t, /'shell' and the open task 'info' both edit index\.html/)
  assert.doesNotMatch(t, /too-big/)
  assert.match(t, /Nothing was kept/)
  assert.doesNotMatch(t, /not in a form that could be turned into a plan/)
  assert.deepEqual(errorDetails(m), ['New check [warn] too-big on order-form: This task touches 4 files'])
  assert.deepEqual(errorDetails('the spec writer did not give ops that apply: only one'), [])
  assert.deepEqual(errorDetails("The planner 'x' did not answer within 9 s."), [])
  assert.deepEqual(errorDetails(null), [])
  // the refine form's server line is read the same way
  assert.match(plainError('The planner did not give ops that apply to this plan: a b; c', 'P/X.md'), /a b/)
})
test('an existing plan is recognised and never described as a held draft', () => {
  const m = plainError('FileExistsError: the plan already exists: P/X.md', 'P/X.md')
  assert.ok(isExists('the plan already exists: P/X.md'))
  assert.doesNotMatch(m, /held draft/i)
})

test('the fallback plan name is cut at a clause and never ends on a dangling word', () => {
  assert.equal(deriveName('A tiny CLI that tracks my plant watering, sqlite, pytest'), 'Tiny CLI')
  assert.equal(deriveName('Plan a weekend camping trip for 5 people'), 'Weekend camping trip for 5 people')
  assert.equal(deriveName('Plan a weekend camping trip for'), 'Weekend camping trip')
  assert.equal(deriveName('I want to build the thing for my'), 'Thing')
  assert.equal(deriveName('my the of'), '')
  assert.ok(!/ (for|my|the|of|a|to)$/i.test(deriveName('Write a script to move the files to')))
})

test('a new repo folder name comes from the plan name and is validated', () => {
  assert.equal(kebab('Plant watering CLI'), 'plant-watering-cli')
  assert.equal(kebab('  A / B?? '), 'a-b')
  assert.equal(repoNameProblem('plant-cli'), '')
  assert.match(repoNameProblem('has space'), /letters, numbers/)
  assert.match(repoNameProblem(''), /folder name/)
  assert.match(ideasGate('x', '__new', '', 'bad name'), /letters, numbers/)
  assert.equal(ideasGate('x', '__new', '', 'ok-name'), '')
})

test('the review summary is one line: sections, tasks, and how many are yours', () => {
  const o = buildOutline([
    add('d', 'Keep it?', 'root', { kind: 'decision' }), add('a', 'A', 'root'), add('b', 'B', 'root'),
    add('t1', 'One', 'a', { owner: 'you' }), add('t2', 'Two', 'a', { who: 'builder', code: ['x.py'] }), add('t3', 'Three', 'b', { who: 'you' }),
  ] as never)
  assert.equal(summaryLine(o.counts), '2 sections, 3 tasks, 3 for you')
  assert.equal(summaryLine({ sections: 1, tasks: 1, decisions: 0, who: {} }), '1 section, 1 task, 0 for you')
})

test('the elapsed counter reads the clock, so a throttled timer cannot freeze it', () => {
  const t0 = 1_000_000
  assert.equal(elapsedSecs(t0, t0 + 21_000), 21)
  assert.equal(elapsedSecs(t0, t0 + 66_400), 66)     // the timer fired once at 21 s and next at 66 s: the time is still true
  assert.equal(elapsedSecs(t0, t0 - 5), 0)
})

test('one honest time range, in one place', () => {
  assert.equal(DRAFT_TIME, 'about a minute')
})
