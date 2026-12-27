#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
// Opt-in check with locally installed Playwright and its Chromium and Firefox browsers.
const assert = require('node:assert/strict')
const {execFileSync} = require('node:child_process')
const {mkdtempSync, rmSync, writeFileSync} = require('node:fs')
const {tmpdir} = require('node:os')
const {join, resolve} = require('node:path')
const {pathToFileURL} = require('node:url')
const {parseArgs} = require('node:util')
const {chromium, firefox} = require('playwright')

const root = resolve(__dirname, '..')
const {values: args} = parseArgs({options: {
  qq: {type: 'string', default: join(root, 'bin/qq')},
  std: {type: 'string', default: join(root, 'std')},
}})

function render(work) {
  writeFileSync(join(work, 'readers.qq'), `/// The packet index.

struct Reader: value uint
Reader.take() uint: value

struct Spare: value uint
Spare.take() uint: value
`)
  writeFileSync(join(work, 'writers.qq'), `/// The serialization index.

struct Reader: value uint
Reader.take() uint: value

struct Writer: value uint
Writer.flush() uint: value
`)
  const page = join(work, 'reference.html')
  const html = execFileSync(resolve(args.qq), ['doc', '--html', '--no-deps', 'readers.qq', 'writers.qq'], {
    cwd: work,
    env: {...process.env, QQ_STD: resolve(args.std)},
    timeout: 30000,
  })
  writeFileSync(page, html)
  return pathToFileURL(page).href
}

async function at(page, href) {
  await page.waitForFunction(hash => location.hash === hash, href)
  await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))))
  return page.evaluate(() => {
    const target = document.querySelector('section:target, article:target')
    const rect = target.getBoundingClientRect()
    const header = document.querySelector('header').getBoundingClientRect()
    return {
      visible: rect.height > 0,
      focused: document.activeElement === target,
      inView: rect.top >= header.bottom - 1 && rect.top < innerHeight,
      query: document.querySelector('#search input').value,
    }
  })
}

async function restored(page, href, description) {
  const state = await at(page, href)
  assert.equal(state.visible, true, description + ' should reveal the current fragment')
  assert.equal(state.query, '', description + ' should clear the filter that hid the destination')
  assert.equal(state.focused, true, description + ' should focus the destination')
  assert.equal(state.inView, true, description + ' should place the destination below the header')
}

async function check(browser, url) {
  const page = await browser.newPage({offline: true, viewport: {width: 860, height: 400}})
  page.setDefaultTimeout(5000)
  page.setDefaultNavigationTimeout(5000)
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  try {
    await page.goto(url)
    const query = page.getByRole('searchbox')
    const readers = page.locator('main section').filter({has: page.getByRole('heading', {name: 'readers', exact: true})})
    const writers = page.locator('main section').filter({has: page.getByRole('heading', {name: 'writers', exact: true})})
    const take = readers.getByRole('link', {name: 'Reader.take() uint', exact: true})
    const otherTake = writers.getByRole('link', {name: 'Reader.take() uint', exact: true})
    const flush = writers.getByRole('link', {name: 'Writer.flush() uint', exact: true})
    const first = await take.getAttribute('href')
    const other = await otherTake.getAttribute('href')
    const last = await flush.getAttribute('href')
    const module = await writers.getByRole('link', {name: 'writers', exact: true}).getAttribute('href')
    async function open(text, href) {
      await query.fill(text)
      await query.press('Enter')
      assert.equal((await at(page, href)).visible, true)
    }

    await open('readers.Reader.take', first)
    await open('writers.Writer.flush', last)
    await page.goBack()
    await restored(page, first, 'Back between disjoint results')
    await query.fill('readers.Reader.take')
    await page.goForward()
    await restored(page, last, 'Forward between disjoint results')

    await page.goto(url)
    await open('Reader.take', first)
    await otherTake.click()
    assert.equal((await at(page, other)).query, 'Reader.take')
    await page.goBack()
    let state = await at(page, first)
    assert(state.visible && state.query === 'Reader.take', 'Back should preserve a filter that includes the target')
    await page.goForward()
    state = await at(page, other)
    assert(state.visible && state.query === 'Reader.take', 'Forward should preserve a filter that includes the target')

    await page.goto(url)
    await open('serialization index', module)
    await open('readers.Reader.take', first)
    await page.goBack()
    await restored(page, module, 'Back to a module-only result')
    assert.deepEqual(errors, [])
  } finally {
    await page.close()
  }
}

async function main() {
  const work = mkdtempSync(join(tmpdir(), 'qq-doc-history-'))
  try {
    const url = render(work)
    for (const [name, engine] of [['Chromium', chromium], ['Firefox', firefox]]) {
      const browser = await engine.launch({headless: true})
      try {
        await check(browser, url)
        console.log(name + ' offline document fragment history passed')
      } finally {
        await browser.close()
      }
    }
  } finally {
    rmSync(work, {recursive: true, force: true})
  }
}

main().catch(error => {
  console.error(error)
  process.exitCode = 1
})
