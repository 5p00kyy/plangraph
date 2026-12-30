import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const src = (f: string) => readFileSync(resolve(process.cwd(), 'src', f), 'utf8')

test('App decides the phone + from the open tab, and keeps the desktop header button', () => {
  const app = src('App.tsx')
  // The decision takes the tab: hiding it on every tab of an empty plan was the fault.
  assert.match(app, /showNewPlanFab\(\{ phone, emptyPlan, ptab, sheetOpen \}\)/)
  // Desktop header button is unconditional: it carries its label.
  assert.match(app, /<button className="tool txt" onClick=\{\(\) => setNewPlanOpen\(true\)\} data-testid="new-plan-entry"/)
  assert.doesNotMatch(app, /!\s*emptyPlan && <button className="tool txt"[^>]*data-testid="new-plan-entry"/)
  // No duplicate New plan entry in either More menu: the + / header button covers it.
  assert.doesNotMatch(app, /id: 'newplan', icon: 'plus'/)
  assert.doesNotMatch(app, /onGoalPlan/)
  assert.doesNotMatch(src('components/Phone.tsx'), /newplan-goal|onGoalPlan/)
})
