import { createHash, randomUUID } from 'node:crypto'
import { watch } from 'node:fs'
import * as fs from 'node:fs/promises'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
export const MAX_INPUT = 65536
export const TASKS = Object.freeze({ C1: 'cursor-agent1', C2: 'cursor-agent2', C3: 'cursor-agent3',
  Q1: 'qoder-project', Q2: 'qoder-agent4', Q3: 'qoder-builder-test' })
const REPORTS = 'docs/collaboration/2026-11-05-external-workers'
const STATES = ['completed', 'aborted', 'error']
const digest = value => createHash('sha256').update(value).digest('hex')
const invalid = () => Object.assign(new Error('Invalid argument'), { code: 'INVALID_ARGUMENT' })
const invalidRegistry = () => Object.assign(new Error('Invalid registry'), { code: 'INVALID_REGISTRY' })
const key = event => digest(JSON.stringify([event.task, event.event, event.generation, event.status, event.report.hash]))

async function atomic(file, value) {
  const temp = join(dirname(file), `${process.pid}-${randomUUID()}.tmp`)
  await fs.writeFile(temp, JSON.stringify(value), { flag: 'wx' })
  try { await fs.link(temp, file); return true }
  catch (error) { if (error.code === 'EEXIST') return false; throw error }
  finally { await fs.unlink(temp).catch(() => {}) }
}

// The CLI always uses ROOT; explicit roots are only the imported, temporary-directory test seam.
export function createBus(root = ROOT) {
  const box = join(root, '.agent-mailbox/2026-11-05'), inbox = join(box, 'inbox'), consumed = join(box, 'consumed')
  const reports = join(root, REPORTS)
  const reportPath = task => {
    if (!Object.hasOwn(TASKS, task)) throw invalid()
    return `${REPORTS}/${TASKS[task]}-report.md`
  }
  const ensure = () => Promise.all([inbox, consumed, reports].map(path => fs.mkdir(path, { recursive: true })))
  async function registry() {
    try {
      const file = join(box, 'registry.json')
      if ((await fs.stat(file)).size > MAX_INPUT) throw invalidRegistry()
      const value = JSON.parse(await fs.readFile(file, 'utf8'))
      if (!value || typeof value !== 'object' || Array.isArray(value)) throw invalidRegistry()
      if (Object.hasOwn(value, 'activeTasks') && (!Array.isArray(value.activeTasks)
          || value.activeTasks.some(task => typeof task !== 'string' || !Object.hasOwn(TASKS, task))
          || new Set(value.activeTasks).size !== value.activeTasks.length)) throw invalidRegistry()
      return value
    } catch (error) {
      if (error.code === 'ENOENT') return {}
      if (error instanceof SyntaxError) throw invalidRegistry()
      throw error
    }
  }
  const activeTasks = async () => (await registry()).activeTasks ?? Object.keys(TASKS)
  async function report(task) {
    const path = reportPath(task), file = join(root, path)
    try {
      const before = await fs.lstat(file)
      if (!before.isFile()) return { path, hash: null }
      const hash = digest(await fs.readFile(file)), after = await fs.lstat(file)
      return { path, hash: before.size === after.size && before.mtimeMs === after.mtimeMs ? hash : null }
    } catch (error) { if (error.code === 'ENOENT') return { path, hash: null }; throw error }
  }
  async function emit(task, status, event = 'worker_status', generation = '') {
    reportPath(task)
    if (!(event === 'report_available' ? status === 'report_ready' : STATES.includes(status))) throw invalid()
    if (!(await activeTasks()).includes(task)) return { status: 'ignored', reason: 'INACTIVE_TASK', task, event }
    await ensure()
    const data = { task, event, status, generation, report: await report(task), time: new Date().toISOString() }
    if (event === 'report_available' && !data.report.hash) return { status: 'ignored', task, event }
    data.id = key(data)
    const created = await atomic(join(inbox, `${data.id}.json`), data)
    return { status: 'recorded', duplicate: !created, id: data.id, task, event }
  }
  async function cursorStop(input) {
    try {
      if (typeof input !== 'string' || Buffer.byteLength(input) > MAX_INPUT) return {}
      const value = JSON.parse(input)
      if (!value || typeof value !== 'object' || !STATES.includes(value.status)
          || typeof value.conversation_id !== 'string' || value.conversation_id.length > 128
          || typeof value.generation_id !== 'string' || !/^[\w-]{1,128}$/.test(value.generation_id)) return {}
      const conversations = (await registry()).cursorConversations
      if (!conversations || !Object.hasOwn(conversations, value.conversation_id)) return {}
      const task = conversations[value.conversation_id]
      if (!['C1', 'C2', 'C3'].includes(task)) return {}
      await emit(task, value.status, 'worker_status', value.generation_id)
    } catch { /* Hooks never block the original agent on malformed input or filesystem errors. */ }
    return {}
  }
  async function take() {
    const active = await activeTasks()
    const messages = []
    for (const name of await fs.readdir(inbox)) {
      if (!/^[a-f0-9]{64}\.json$/.test(name)) continue
      try {
        await fs.access(join(consumed, name)); continue
      } catch (error) { if (error.code !== 'ENOENT') throw error }
      try {
        const file = join(inbox, name)
        if ((await fs.stat(file)).size > MAX_INPUT) continue
        const item = JSON.parse(await fs.readFile(file, 'utf8'))
        if (!item || typeof item !== 'object' || Array.isArray(item)
            || !active.includes(item.task) || item.report?.path !== reportPath(item.task)
            || !(item.report.hash === null || /^[a-f0-9]{64}$/.test(item.report.hash))
            || !['worker_status', 'report_available'].includes(item.event)
            || !(item.event === 'report_available' ? item.status === 'report_ready' : STATES.includes(item.status))
            || typeof item.generation !== 'string' || !/^[\w-]{0,128}$/.test(item.generation)
            || typeof item.time !== 'string' || !/^\d{4}-\d\d-\d\dT[\d:.]+Z$/.test(item.time)) continue
        const message = { task: item.task, event: item.event, status: item.status, generation: item.generation,
          report: { path: reportPath(item.task), hash: item.report.hash }, time: item.time }
        message.id = key(message)
        if (`${message.id}.json` === name) messages.push(message)
      } catch (error) { if (!['ENOENT'].includes(error.code) && !(error instanceof SyntaxError)) throw error }
    }
    messages.sort((a, b) => a.time.localeCompare(b.time) || a.id.localeCompare(b.id))
    for (const message of messages) {
      if (await atomic(join(consumed, `${message.id}.json`), { consumedAt: new Date().toISOString() })) {
        return { ...message, review: message.status === 'completed'
          ? (message.report.hash ? 'pending_review' : 'report_missing') : 'not_evaluated' }
      }
    }
    return null
  }
  async function wait(timeout = 60) {
    if (!Number.isFinite(timeout) || timeout < 0 || timeout > 86400) throw invalid()
    const active = await activeTasks()
    await ensure()
    return new Promise(resolveWait => {
      let done = false, timer, work = Promise.resolve()
      const watchers = [], debounces = new Map()
      const finish = value => {
        if (done) return
        done = true; clearTimeout(timer)
        for (const watcher of watchers) watcher.close()
        for (const pending of debounces.values()) clearTimeout(pending)
        resolveWait(value)
      }
      const enqueue = fn => { work = work.then(async () => { if (!done) await fn() })
        .catch(error => finish({ status: 'error', code: error.code === 'INVALID_REGISTRY' ? error.code : 'IO_ERROR' })) }
      const scan = async () => { const message = await take(); if (message) finish({ status: 'message', message }) }
      const schedule = task => {
        clearTimeout(debounces.get(task))
        debounces.set(task, setTimeout(() => enqueue(async () => {
          await emit(task, 'report_ready', 'report_available')
          await scan()
        }), 200))
      }
      try {
        watchers.push(watch(inbox, () => enqueue(scan)))
        watchers.push(watch(reports, (_event, name) => {
          for (const task of active) {
            if (name === null || String(name) === `${TASKS[task]}-report.md`) schedule(task)
          }
        }))
        for (const watcher of watchers) watcher.on('error', () => finish({ status: 'error', code: 'IO_ERROR' }))
        enqueue(async () => {
          await scan()
          if (done) return
          for (const task of active) schedule(task)
          timer = setTimeout(() => finish({ status: 'timeout', timeoutSeconds: timeout }), timeout * 1000)
        })
      } catch { finish({ status: 'error', code: 'IO_ERROR' }) }
    })
  }
  return { cursorStop, notify: (task, status) => emit(task, status), wait, ensure }
}

function stdin() {
  return new Promise(resolveInput => {
    const chunks = []; let size = 0, finished = false
    const finish = value => {
      if (finished) return
      finished = true; clearTimeout(timer); process.stdin.pause()
      process.stdin.removeListener('data', data); process.stdin.removeListener('end', end)
      process.stdin.removeListener('error', failed); process.stdin.unref?.(); resolveInput(value)
    }
    const data = chunk => { size += chunk.length; if (size > MAX_INPUT) finish(null); else chunks.push(chunk) }
    const end = () => finish(Buffer.concat(chunks).toString('utf8'))
    const failed = () => finish(null)
    const timer = setTimeout(() => finish(null), 1500)
    process.stdin.on('data', data).once('end', end).once('error', failed)
  })
}

async function main(args) {
  const bus = createBus()
  if (args[0] === 'cursor-stop') { await bus.cursorStop(args.length === 1 ? await stdin() : null); return {} }
  const options = {}
  for (let i = 1; i < args.length; i += 2) {
    if (!args[i]?.startsWith('--') || args[i + 1] === undefined || Object.hasOwn(options, args[i])) throw invalid()
    options[args[i]] = args[i + 1]
  }
  if (args[0] === 'notify' && Object.keys(options).length === 2 && options['--task'] && options['--status']) {
    return bus.notify(options['--task'], options['--status'])
  }
  if (args[0] === 'wait' && Object.keys(options).every(key => key === '--timeout')) {
    const result = await bus.wait(options['--timeout'] === undefined ? 60 : Number(options['--timeout']))
    process.exitCode = result.status === 'timeout' ? 3 : result.status === 'error' ? (result.code === 'INVALID_REGISTRY' ? 2 : 1) : 0
    return result
  }
  throw invalid()
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try { process.stdout.write(`${JSON.stringify(await main(process.argv.slice(2)))}\n`) }
  catch (error) { process.exitCode = ['INVALID_ARGUMENT', 'INVALID_REGISTRY'].includes(error.code) ? 2 : 1
    process.stdout.write(`${JSON.stringify({ status: 'error', code: process.exitCode === 2 ? error.code : 'IO_ERROR' })}\n`) }
}
