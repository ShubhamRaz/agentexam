import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { registerHooks } from 'node:module'

const rootDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const srcDir = path.join(rootDir, 'src')

function resolveCandidate(basePath) {
  for (const ext of ['', '.ts', '.tsx', '.js', '.mjs']) {
    const candidate = basePath + ext
    if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
      return pathToFileURL(candidate).href
    }
  }
  const indexTs = path.join(basePath, 'index.ts')
  if (fs.existsSync(indexTs)) {
    return pathToFileURL(indexTs).href
  }
  return null
}

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith('@/')) {
      const target = path.join(srcDir, specifier.slice(2))
      const resolved = resolveCandidate(target)
      if (resolved) {
        return { url: resolved, shortCircuit: true }
      }
    }
    if ((specifier.startsWith('./') || specifier.startsWith('../')) && context.parentURL) {
      const parentPath = fileURLToPath(context.parentURL)
      const target = path.resolve(path.dirname(parentPath), specifier)
      const resolved = resolveCandidate(target)
      if (resolved) {
        return { url: resolved, shortCircuit: true }
      }
    }
    return nextResolve(specifier, context)
  },
})
