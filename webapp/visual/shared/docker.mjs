/** Run visual verification or capture candidates in the pinned Chromium container. */
import { spawnSync } from 'node:child_process'
import { mkdirSync, readFileSync, realpathSync } from 'node:fs'
import { isAbsolute, relative, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import { parseArgs } from 'node:util'
import { CATALOG } from './catalog.mjs'

const VERSION = '1.66.1'
const IMAGE = `mcr.microsoft.com/playwright:v${VERSION}-noble@sha256:6e51ecafc37cbc4a35e851b5610767561f89e7f0de7d2e91032b74a24f854199`
const webapp = fileURLToPath(new URL('../..', import.meta.url))
const { values } = parseArgs({
  options: {
    capture: { type: 'boolean' },
    group: { type: 'string' },
    id: { type: 'string' },
    modules: { type: 'string' },
    output: { type: 'string' },
  },
})

const { group, id } = values
if (group && !Object.hasOwn(CATALOG, group)) throw new Error(`Unknown visual group ${group}`)
if (id && !CATALOG[group]?.includes(id)) throw new Error(`Unknown visual ID for ${group}: ${id}`)

const capture = Boolean(group || values.capture)
if (capture && process.env.CI) throw new Error('Candidate capture is disabled in CI')
const mode = capture ? 'capture' : 'verify'
const modules = resolve(values.modules ?? resolve(webapp, 'node_modules'))
const output = resolve(
  values.output ?? resolve(webapp, 'node_modules/.cache/telemetry-visual', group ?? mode),
)
mkdirSync(output, { recursive: true })

const visualDir = realpathSync(resolve(webapp, 'visual'))
const outputRelative = relative(visualDir, realpathSync(output))
const outputIsOutsideVisual =
  isAbsolute(outputRelative) || outputRelative === '..' || outputRelative.startsWith(`..${sep}`)
if (!outputIsOutsideVisual)
  throw new Error('Visual output must be outside the visual source directory')

function bind(source, target, readOnly = true) {
  return [
    '--mount',
    `type=bind,source=${realpathSync(source)},target=${target}${readOnly ? ',readonly' : ''}`,
  ]
}

const args = [
  'run',
  '--rm',
  '--init',
  '--network',
  'none',
  '--shm-size',
  '1g',
  '--platform',
  'linux/amd64',
  '--workdir',
  '/work',
  '--env',
  `VISUAL_MODE=${mode}`,
  '--env',
  'VISUAL_OUTPUT_DIR=/output',
  ...bind(output, '/output', false),
]
if (group) args.push('--env', `VISUAL_GROUP=${group}`)
if (process.env.CI) args.push('--env', 'CI=true')
for (const path of [
  'dist',
  'visual',
  'playwright.config.mjs',
  'src/features/comparison/replay/comparison-monaco-2023.fixture.json',
]) {
  args.push(...bind(resolve(webapp, path), `/work/${path}`))
}
for (const name of ['playwright', 'playwright-core', '@playwright/test']) {
  const directory = resolve(modules, name)
  const { version } = JSON.parse(readFileSync(resolve(directory, 'package.json'), 'utf8'))
  if (version !== VERSION)
    throw new Error(`${name} ${version} does not match Playwright image ${VERSION}`)
  args.push(...bind(directory, `/work/node_modules/${name}`))
}

args.push(IMAGE, 'node', 'node_modules/@playwright/test/cli.js', 'test')
if (id) args.push('--grep', `\\s${id}$`)

const result = spawnSync('docker', args, { stdio: 'inherit' })
if (result.error) throw result.error
process.exitCode = result.status ?? 1
