import { readFileSync, readdirSync } from 'node:fs'
import { extname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const sourceRoot = new URL('../src/', import.meta.url)
const sourcePath = fileURLToPath(sourceRoot)
const routerSource = readFileSync(new URL('../src/AppRouter.tsx', import.meta.url), 'utf8')
const routePaths = [...routerSource.matchAll(/<Route\s+path="([^"]+)"/g)].map(match => match[1])

function sourceFiles(directory) {
  return readdirSync(directory, { withFileTypes: true }).flatMap(entry => {
    const path = join(directory, entry.name)
    return entry.isDirectory() ? sourceFiles(path) : ['.ts', '.tsx'].includes(extname(path)) ? [path] : []
  })
}

function matchesRoute(target) {
  const pathname = target.split(/[?#]/, 1)[0].replace(/\/$/, '') || '/'
  return routePaths.some(route => {
    if (route === '*') return false
    const pattern = route
      .replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
      .replace(/:[^/]+/g, '[^/]+')
      .replace(/\\\*/g, '.*')
    return new RegExp(`^${pattern}/?$`).test(pathname)
  })
}

const targetPattern = /(?:\bto=\{?|\bpath\s*:\s*|\broute\s*:\s*)['"](\/[^'"`$]*)['"]/g
const broken = []
for (const file of sourceFiles(sourcePath)) {
  const source = readFileSync(file, 'utf8')
  for (const match of source.matchAll(targetPattern)) {
    if (!matchesRoute(match[1])) broken.push({ file, target: match[1] })
  }
}

if (broken.length) {
  console.error('Internal links without a matching application route:')
  for (const item of broken) console.error(`- ${item.target} (${item.file})`)
  process.exitCode = 1
} else {
  console.log(`Route audit passed: ${routePaths.length - 1} application routes cover every static internal link.`)
}
