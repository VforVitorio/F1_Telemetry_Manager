/** Fails incomplete runs and checks the corresponding PNG inventory. */
import { readdir, stat } from 'node:fs/promises'
import { join, relative, sep } from 'node:path'
import { CATALOG } from './catalog.mjs'

export default class CatalogReporter {
  constructor({ group, visualDir, snapshotDir }) {
    const entries = group ? [[group, CATALOG[group]]] : Object.entries(CATALOG)
    this.expectedFiles = new Map()
    for (const [surface, ids] of entries) {
      for (const id of ids) this.expectedFiles.set(id, `${surface}/${surface}.spec.mjs`)
    }
    this.focused = Boolean(group)
    this.visualDir = visualDir
    this.snapshotDir = snapshotDir
    this.collected = new Set()
    this.completed = new Set()
    this.errors = []
  }

  onBegin(_config, suite) {
    for (const test of suite.allTests()) {
      const id = test.title
      const source = relative(this.visualDir, test.location.file).split(sep).join('/')
      const expected = this.expectedFiles.get(id)
      if (!expected || expected !== source) this.errors.push(`Unexpected recipe ${id} in ${source}`)
      if (this.collected.has(id)) this.errors.push(`Duplicate recipe ${id}`)
      this.collected.add(id)
    }
    if (this.focused) return
    for (const id of this.expectedFiles.keys()) {
      if (!this.collected.has(id)) this.errors.push(`Missing recipe ${id}`)
    }
  }

  onTestEnd(test, result) {
    const id = test.title
    const verified = result.attachments.some(
      ({ name, body }) => name === 'verified-visual-snapshot' && body?.toString() === `${id}.png`,
    )
    if (test.expectedStatus === 'passed' && result.status === 'passed' && verified) {
      this.completed.add(id)
      return
    }
    this.errors.push(`Recipe ${id} did not complete its screenshot check (${result.status})`)
  }

  async onEnd() {
    const ids = this.focused ? this.collected : this.expectedFiles.keys()
    for (const id of ids) {
      if (!this.completed.has(id) && this.collected.has(id)) {
        this.errors.push(`No verified screenshot for ${id}`)
      }
      if (!this.expectedFiles.has(id)) continue
      const file = `${id}.png`
      const info = await stat(join(this.snapshotDir, file)).catch((error) => {
        if (error.code !== 'ENOENT') throw error
        return null
      })
      if (!info?.isFile()) this.errors.push(`Missing snapshot ${file}`)
    }

    if (!this.focused) {
      const files = await readdir(this.snapshotDir, { recursive: true }).catch((error) => {
        if (error.code !== 'ENOENT') throw error
        return []
      })
      const expected = new Set([...this.expectedFiles.keys()].map((id) => `${id}.png`))
      for (const file of files) {
        if (file.toLowerCase().endsWith('.png') && !expected.has(file)) {
          this.errors.push(`Unexpected snapshot ${file}`)
        }
      }
    }

    if (!this.collected.size) this.errors.push('No visual recipes collected')
    if (this.errors.length) {
      console.error(`Visual catalog check failed:\n- ${this.errors.join('\n- ')}`)
      return { status: 'failed' }
    }
    console.log(`Visual catalog passed (${this.completed.size} states).`)
  }
}
