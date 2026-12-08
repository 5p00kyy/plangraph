// @ts-nocheck -- build-time Node script (tsc here has no node types); the app code is still fully checked
import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import { createHash } from 'node:crypto'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import path from 'node:path'

// The build id: a hash of everything the build is made from, so the same source gives the same id and any change gives a new one.
// The app bakes it in; the server reports the id of the build it serves at /version (from version.json); the app compares the two.
function sources(dir: string): string[] {
  return readdirSync(dir).sort().flatMap((n) => {
    const f = path.join(dir, n)
    return statSync(f).isDirectory() ? sources(f) : [f]
  })
}
const root = path.dirname(new URL(import.meta.url).pathname)
const h = createHash('sha1')
for (const f of [...sources(path.join(root, 'src')), ...sources(path.join(root, 'public')), path.join(root, 'index.html'), path.join(root, 'package-lock.json')]) {
  h.update(path.relative(root, f)).update(readFileSync(f))
}
const BUILD_ID = h.digest('hex').slice(0, 12)

const versionFile = (): Plugin => ({
  name: 'plangraph-version',
  generateBundle() { this.emitFile({ type: 'asset', fileName: 'version.json', source: JSON.stringify({ build: BUILD_ID }) + '\n' }) },
})

export default defineConfig({
  base: '/',
  plugins: [react(), versionFile()],
  define: { __BUILD_ID__: JSON.stringify(BUILD_ID) },
  build: { sourcemap: true, outDir: 'dist', emptyOutDir: true, chunkSizeWarningLimit: 1800 },
  server: { port: 5173, proxy: { '/api': 'http://127.0.0.1:8471' } },
})
