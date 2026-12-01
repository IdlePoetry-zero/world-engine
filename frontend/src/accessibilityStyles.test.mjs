import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

const sourceDirectory = fileURLToPath(new URL('.', import.meta.url))
const appCss = readFileSync(new URL('./App.css', import.meta.url), 'utf8')

function declarationsFor(selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const match = appCss.match(new RegExp(`${escaped}\\s*\\{([^}]*)\\}`))
  assert.ok(match, `CSS selector ${selector} exists`)
  return match[1]
}

function colorFor(selector) {
  const declarations = declarationsFor(selector)
  const match = declarations.match(/(?:^|;)\s*color:\s*(#[0-9a-f]{6})\b/i)
  assert.ok(match, `${selector} declares a hex text color`)
  return match[1]
}

function luminance(hex) {
  const channels = hex.slice(1).match(/../g).map((channel) => parseInt(channel, 16) / 255)
  const linear = channels.map((channel) => channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4)
  return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
}

function contrast(first, second) {
  const values = [luminance(first), luminance(second)].sort((left, right) => right - left)
  return (values[0] + 0.05) / (values[1] + 0.05)
}

test('sidebar semantic text colors meet 4.5:1 on the sidebar background', () => {
  const background = '#0d1a19'
  for (const selector of ['.brand-caption', '.nav-section-label', '.sidebar-footer']) {
    const ratio = contrast(colorFor(selector), background)
    assert.ok(ratio >= 4.5, `${selector} contrast ratio is ${ratio.toFixed(2)}:1`)
  }
})

test('frontend CSS has no positive explicit px font sizes below 12px and no dead library hero rules', () => {
  const cssFiles = collectCssFiles(sourceDirectory)
  const undersized = []
  for (const file of cssFiles) {
    const content = readFileSync(file, 'utf8')
    for (const [, declarations] of content.matchAll(/(?:font-size|font)\s*:\s*([^;}]+)/g)) {
      const size = declarations.match(/\b(\d+(?:\.\d+)?)px\b/)
      if (size && Number(size[1]) > 0 && Number(size[1]) < 12) undersized.push(`${file}: ${declarations.trim()}`)
    }
  }
  assert.deepEqual(undersized, [])
  assert.doesNotMatch(appCss, /\.library-hero|\.hero-copy|\.hero-art/)
})

function collectCssFiles(directory) {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const path = `${directory}/${entry.name}`
    if (entry.isDirectory()) return collectCssFiles(path)
    return entry.isFile() && path.endsWith('.css') ? [path] : []
  })
}
