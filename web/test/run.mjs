// Logic tests with no extra dependencies: bundle each test/*.test.ts with rolldown (already here through vite), run with node:test.
//   npm test
import { rolldown } from 'rolldown'
import { readdirSync, mkdirSync, rmSync } from 'node:fs'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import path from 'node:path'

const here = path.dirname(fileURLToPath(import.meta.url))
const tmp = path.join(here, '..', 'e2e', '.tmp', 'unit')
rmSync(tmp, { recursive: true, force: true }); mkdirSync(tmp, { recursive: true })
const files = []
for (const f of readdirSync(here).filter((x) => x.endsWith('.test.ts') || x.endsWith('.test.tsx'))) {
  const out = path.join(tmp, f.replace(/\.tsx?$/, '.mjs'))
  const b = await rolldown({ input: path.join(here, f), platform: 'node', external: [/^node:/] })
  await b.write({ file: out, format: 'esm' })
  files.push(out)
}
const r = spawnSync(process.execPath, ['--test', ...files], { stdio: 'inherit' })
process.exit(r.status ?? 1)
