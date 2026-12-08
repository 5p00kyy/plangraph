// New plan end-to-end: starts its own server (free port, scratch vault, fake agent), clicks New plan, sends a goal,
// and checks the page switches to the plan the agent wrote.   node e2e/newplan.mjs [--shots <dir>]
import { chromium } from 'playwright'
import { spawn } from 'node:child_process'
import { createServer } from 'node:net'
import { mkdirSync, mkdtempSync, readFileSync, existsSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
const shots = process.argv.includes('--shots') ? process.argv[process.argv.indexOf('--shots') + 1] : ''
const tmp = mkdtempSync(join(process.env.TMPDIR || tmpdir(), 'pg-newplan-'))
const vault = join(tmp, 'vault')
mkdirSync(join(vault, 'Projects/Seed'), { recursive: true })
writeFileSync(join(vault, '.plangraph-scratch'), 'scratch vault for e2e\n')
if (!existsSync(join(vault, '.plangraph-scratch'))) process.exit(2)
writeFileSync(join(vault, 'Projects/Seed/Plan.md'), '---\ntype: plan\ntitle: Seed plan\n---\n# Seed plan\nSomething already going.\n\n## First\nid:: first\naccept:: run: true\n')

// a fake agent: needs the planner brief on the prompt, writes a plan, answers with the PLAN: line
const agentPy = join(tmp, 'fake_agent.py')
writeFileSync(agentPy, `import json, os, re, sys
prompt = sys.stdin.read()
goal = prompt.strip().splitlines()[-1]
if "plangraph-planner" not in prompt or "PLAN:" not in prompt:
    print(json.dumps({"type": "result", "text": "no planner brief", "error": "no planner brief"})); sys.exit(1)
name = re.sub(r"[^A-Za-z0-9]+", " ", goal).strip().title()[:30] or "Plan"
rel = "Projects/" + name + "/Plan.md"
path = os.path.join(os.environ["FAKE_VAULT"], rel)
os.makedirs(os.path.dirname(path), exist_ok=True)
open(path, "w").write("---\\ntype: plan\\ntitle: " + name + "\\n---\\n# " + name + "\\n" + goal + "\\n\\n## Shell\\nid:: shell\\naccept:: run: true\\n")
print(json.dumps({"type": "tool_use", "name": "write", "input": {"path": rel}}), flush=True)
print(json.dumps({"type": "result", "text": "I wrote the plan.\\nPLAN: " + rel, "session_id": "s-1"}), flush=True)
`)
const py = join(root, '.venv/bin/python')
writeFileSync(join(tmp, 'agent.json'), JSON.stringify({ name: 'Helper', command: [existsSync(py) ? py : 'python3', agentPy], format: 'stream-json', timeout: 60, allow_from: ['127.0.0.1/32'] }))

const port = await new Promise((res) => { const s = createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)) }) })
const server = spawn(existsSync(py) ? py : 'python3', ['-m', 'plangraph.api'], {
  cwd: root, stdio: ['ignore', 'inherit', 'inherit'],
  env: { ...process.env, PLANGRAPH_VAULT: vault, PLANGRAPH_PORT: String(port), PLANGRAPH_HOST: '127.0.0.1', PLANGRAPH_AGENT: join(tmp, 'agent.json'),
    PLANGRAPH_JOURNAL_DIR: join(tmp, 'journal'), FAKE_VAULT: vault },
})
const base = `http://127.0.0.1:${port}`
let fails = 0
const ok = (c, m) => { console.log((c ? 'ok   ' : 'FAIL ') + m); if (!c) fails++ }
const T = (id) => `[data-testid="${id}"]`
let b
try {
  for (let i = 0; ; i++) { try { if ((await fetch(base + '/api/plans')).ok) break } catch { /* not up yet */ } if (i > 100) throw new Error('server did not start'); await new Promise((r) => setTimeout(r, 100)) }
  b = await chromium.launch()
  const goal = 'a recipe box for my family'
  for (const [label, vp] of [['desktop', { width: 1440, height: 900 }], ['phone', { width: 412, height: 915 }]]) {
    const page = await b.newPage({ viewport: vp })
    const errs = []
    page.on('pageerror', (e) => errs.push(e.message))
    page.on('console', (m) => { if (m.type() === 'error') errs.push(m.text().slice(0, 200)) })
    await page.goto(base + '/#/plan/' + encodeURI('Projects/Seed/Plan.md'))
    if (label === 'phone') {
      // the phone has no top bar: the floating + is its New plan, and it opens the same goal form
      await page.locator(T('new-plan-fab')).click()
      await page.locator(T('new-plan-goal')).waitFor({ timeout: 5000 })
      ok(await page.locator(T('chat-input')).count() === 0, 'phone: + opens the goal form, no chat')
      ok(errs.length === 0, 'phone: no page errors' + (errs.length ? ': ' + errs.join(' | ') : ''))
      await page.close()
      continue
    }
    await page.locator(T('plan-switch')).waitFor()
    await page.locator(T('open-chat')).waitFor({ state: 'attached' })
    // the picker's New plan row opens the same goal form as the top-right button, not the chat
    await page.locator(T('plan-switch')).click()
    await page.locator(T('new-plan')).click()
    await page.locator(T('new-plan-goal')).waitFor({ timeout: 5000 })
    ok(await page.locator(T('chat-input')).count() === 0, `${label}: picker New plan opens the goal form, no chat`)
    await page.keyboard.press('Escape')
    await page.locator(T('new-plan-goal')).waitFor({ state: 'detached', timeout: 5000 }).catch(() => {})
    // talking it through is the palette action
    await page.keyboard.press('Control+k')
    await page.getByText('Talk a new plan through with Helper').click()
    const box = page.locator(T('chat-input'))
    await box.waitFor()
    ok(await box.getAttribute('placeholder') === 'Describe what you want to build', `${label}: new-plan chat opens with the one-line placeholder`)
    ok(await box.inputValue() === '' && await page.locator('.ct-empty').count() === 0, `${label}: prompt box empty, nothing else explanatory`)
    if (shots) { mkdirSync(shots, { recursive: true }); await page.waitForTimeout(500); await page.screenshot({ path: join(shots, `newplan-${label}.png`) }) }
    if (label === 'desktop') {
      await box.fill(goal)
      await page.locator(T('chat-send')).click()
      await page.waitForFunction(() => /^#\/plan\/Projects\/A%20Recipe%20Box/.test(location.hash) || /Projects\/A%20Recipe/.test(location.hash), null, { timeout: 20000 })
      const hash = decodeURI(new URL(page.url()).hash)
      ok(hash.startsWith('#/plan/Projects/A Recipe Box For My Family/Plan.md'), 'URL switched to the new plan: ' + hash)
      ok(existsSync(join(vault, 'Projects/A Recipe Box For My Family/Plan.md')), 'plan file was written in the scratch vault')
      await page.locator(T('plan-switch')).filter({ hasText: 'A Recipe Box For My Family' }).waitFor({ timeout: 10000 })
      ok(true, 'the new plan is open (title in the picker)')
      await page.locator(T('chat')).waitFor({ timeout: 8000 })
      await page.locator('.ct-m.me').first().waitFor({ timeout: 8000 }).catch(() => {})
      const mine = await page.locator('.ct-m.me').allInnerTexts()
      ok(mine.some((t) => t.includes(goal)), "the new plan's thread starts with the conversation so far")
    }
    ok(errs.length === 0, `${label}: no page errors` + (errs.length ? ': ' + errs.join(' | ') : ''))
    await page.close()
  }
  // the palette action uses the same path
  const p2 = await b.newPage({ viewport: { width: 1440, height: 900 } })
  await p2.goto(base + '/#/plan/' + encodeURI('Projects/Seed/Plan.md'))
  await p2.locator(T('new-plan-entry')).click()
  await p2.locator(T('new-plan-goal')).waitFor({ timeout: 5000 })
  ok(await p2.locator(T('chat-input')).count() === 0, 'top-right New plan opens the goal form')
} catch (e) {
  ok(false, 'threw: ' + e.message.split('\n').slice(0,3).join(' / '))
} finally {
  await b?.close()
  server.kill()
  rmSync(tmp, { recursive: true, force: true })
  console.log(fails ? `${fails} failed` : 'all passed')
  process.exit(fails ? 1 : 0)
}
