/** Loopback-only static server for the built Telemetry SPA. */
import { createReadStream } from 'node:fs'
import { realpath, stat } from 'node:fs/promises'
import { createServer } from 'node:http'
import { extname, isAbsolute, relative, resolve } from 'node:path'

const ROOT = await realpath(process.env.VISUAL_DIST_DIR ?? 'dist')
const PORT = 4173
const ROUTES = new Set(['/', '/chat', '/comparison', '/dashboard', '/lab', '/race', '/strategy'])
const TYPES = new Map([
  ['.css', 'text/css'],
  ['.html', 'text/html; charset=utf-8'],
  ['.ico', 'image/x-icon'],
  ['.js', 'text/javascript'],
  ['.json', 'application/json'],
  ['.png', 'image/png'],
  ['.svg', 'image/svg+xml'],
  ['.webp', 'image/webp'],
  ['.woff2', 'font/woff2'],
])

await stat(resolve(ROOT, 'index.html'))

async function findFile(pathname) {
  const requested = ROUTES.has(pathname) ? 'index.html' : `.${pathname}`
  try {
    const file = await realpath(resolve(ROOT, requested))
    const withinRoot = relative(ROOT, file)
    if (withinRoot.startsWith('..') || isAbsolute(withinRoot)) return null
    return (await stat(file)).isFile() ? file : null
  } catch (error) {
    if (error.code === 'ENOENT' || error.code === 'ENOTDIR') return null
    throw error
  }
}

async function serve(request, response) {
  if (request.method !== 'GET' && request.method !== 'HEAD') {
    response.writeHead(405, { Allow: 'GET, HEAD' }).end()
    return
  }

  const pathname = decodeURIComponent(new URL(request.url, 'http://127.0.0.1').pathname)
  if (/^\/(?:api|local)(?:\/|$)/.test(pathname)) {
    response.writeHead(404).end()
    return
  }
  const file = await findFile(pathname)
  if (!file) {
    response.writeHead(404).end()
    return
  }

  response.writeHead(200, {
    'Content-Type': TYPES.get(extname(file)) ?? 'application/octet-stream',
    'X-Content-Type-Options': 'nosniff',
  })
  if (request.method === 'HEAD') {
    response.end()
    return
  }
  const stream = createReadStream(file)
  stream.on('error', (error) => response.destroy(error))
  response.on('close', () => stream.destroy())
  stream.pipe(response)
}

createServer((request, response) => {
  serve(request, response).catch((error) => {
    console.error(error)
    response.writeHead(error instanceof URIError ? 400 : 500).end()
  })
}).listen(PORT, '127.0.0.1')
