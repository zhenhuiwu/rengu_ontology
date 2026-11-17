import assert from 'node:assert/strict'
import * as fs from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { createHash } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { createBus, MAX_INPUT, TASKS } from './worker-bus.mjs'

const root = await fs.mkdtemp(join(tmpdir(), 'rengu-worker-bus-'))
const box = join(root, '.agent-mailbox/2026-11-05')
const reports = join(root, 'docs/collaboration/2026-11-05-external-workers')
const bus = createBus(root)
const input = (cid, status = 'completed', generation = 'generation-1') => JSON.stringify({
  conversation_id: cid, status, generation_id: generation,
  prompt: 'DO-NOT-STORE-THIS', transcript: 'DO-NOT-STORE-THIS', secret: 'DO-NOT-STORE-THIS',
})
try {
  await bus.ensure()
  assert.deepEqual(await bus.cursorStop(input('missing-registry')), {})
  await fs.writeFile(join(box, 'registry.json'), JSON.stringify({ cursorConversations: {
    'test-conversation-1': 'C1', 'test-conversation-2': 'C2', 'test-conversation-3': 'C3',
  } }))
  const cli = join(root, 'scripts/collaboration/worker-bus.mjs')
  await fs.mkdir(join(root, 'scripts/collaboration'), { recursive: true })
  await fs.copyFile(new URL('./worker-bus.mjs', import.meta.url), cli)
  for (const payload of ['{invalid', 'x'.repeat(MAX_INPUT + 1), input('unrelated-cli-conversation')]) {
    const result = spawnSync(process.execPath, [cli, 'cursor-stop'], { input: payload, encoding: 'utf8', timeout: 4000 })
    assert.equal(result.status, 0)
    assert.deepEqual(JSON.parse(result.stdout), {})
    assert.equal(result.stderr, '')
  }
  for (const value of ['{invalid', 'x'.repeat(MAX_INPUT + 1), input('unrelated'), input('test-conversation-1', 'unknown')]) {
    assert.deepEqual(await bus.cursorStop(value), {})
  }
  assert.deepEqual(await fs.readdir(join(box, 'inbox')), [])
  await fs.writeFile(join(box, `${'a'.repeat(64)}.json`), 'null')
  assert.equal((await bus.wait(0)).status, 'timeout')
  for (let number = 1; number <= 3; number++) {
    const task = `C${number}`
    await fs.writeFile(join(reports, `${TASKS[task]}-report.md`), `safe report ${number}`)
    await bus.cursorStop(input(`test-conversation-${number}`))
    await bus.cursorStop(input(`test-conversation-${number}`))
  }
  assert.equal((await fs.readdir(join(box, 'inbox'))).filter(name => name.endsWith('.json')).length, 3)
  const delivered = []
  for (let number = 1; number <= 3; number++) {
    const result = await bus.wait(0)
    assert.equal(result.status, 'message')
    assert.equal(result.message.review, 'pending_review')
    assert.equal(result.message.status, 'completed')
    assert.ok(!JSON.stringify(result).includes('DO-NOT-STORE-THIS'))
    delivered.push(result.message.task)
  }
  assert.deepEqual(delivered.sort(), ['C1', 'C2', 'C3'])
  assert.equal((await createBus(root).wait(0)).status, 'timeout')
  await assert.rejects(() => bus.notify('unknown-task', 'completed'), { code: 'INVALID_ARGUMENT' })
  await assert.rejects(() => bus.notify('Q1', 'report_ready'), { code: 'INVALID_ARGUMENT' })
  const ready = await bus.wait(3)
  assert.equal(ready.message.event, 'report_available')
  assert.equal(ready.message.status, 'report_ready')
  assert.notEqual(ready.message.status, 'completed')

  const nativeRoot = join(root, 'native'), native = createBus(nativeRoot)
  await native.ensure()
  const nativeReport = join(nativeRoot, 'docs/collaboration/2026-11-05-external-workers/qoder-project-report.md')
  await fs.writeFile(nativeReport, 'native report')
  const waiting = native.wait(3)
  const notification = new Promise((resolveNotify, reject) => setTimeout(() => native.notify('Q1', 'completed').then(resolveNotify, reject), 80))
  assert.equal((await waiting).message.status, 'completed')
  await notification
  assert.equal((await native.notify('Q1', 'completed')).duplicate, true)
  assert.equal((await createBus(nativeRoot).wait(0)).status, 'timeout')
  const watchingReport = native.wait(3)
  const write = new Promise((resolveWrite, reject) => setTimeout(() => fs.writeFile(nativeReport, 'stable new report').then(resolveWrite, reject), 80))
  const changed = await watchingReport
  await write
  assert.equal(changed.message.status, 'report_ready')
  assert.equal(changed.message.report.hash, createHash('sha256').update('stable new report').digest('hex'))
  for (const status of ['aborted', 'error']) {
    await native.notify('Q2', status)
    assert.equal((await native.wait(0)).message.status, status)
  }
  const activeRoot = join(root, 'active'), active = createBus(activeRoot)
  await active.ensure()
  const activeBox = join(activeRoot, '.agent-mailbox/2026-11-05')
  const activeReports = join(activeRoot, 'docs/collaboration/2026-11-05-external-workers')
  await fs.writeFile(join(activeReports, 'cursor-agent2-report.md'), 'old inactive report')
  await active.notify('C2', 'completed')
  await fs.writeFile(join(activeBox, 'registry.json'), JSON.stringify({ activeTasks: ['C1', 'Q1'],
    cursorConversations: { 'kept-cursor': 'C1', 'retired-cursor': 'C2' } }))
  assert.equal((await active.notify('C2', 'completed')).status, 'ignored')
  assert.deepEqual(await active.cursorStop(input('retired-cursor')), {})
  assert.equal((await active.wait(0)).status, 'timeout')
  await active.cursorStop(input('kept-cursor'))
  assert.equal((await active.wait(0)).message.task, 'C1')
  await active.notify('Q1', 'completed')
  assert.equal((await active.wait(0)).message.task, 'Q1')
  const inactiveWatching = active.wait(0.5)
  const inactiveWrite = new Promise((resolveWrite, reject) => setTimeout(() => fs.writeFile(
    join(activeReports, 'cursor-agent2-report.md'), 'changed inactive report').then(resolveWrite, reject), 60))
  assert.equal((await inactiveWatching).status, 'timeout')
  await inactiveWrite
  assert.equal((await fs.readdir(join(activeBox, 'inbox'))).filter(name => name.endsWith('.json')).length, 3)
  await fs.writeFile(join(activeBox, 'registry.json'), JSON.stringify({ activeTasks: ['C1', 'unknown-task'] }))
  await assert.rejects(() => active.notify('C1', 'completed'), { code: 'INVALID_REGISTRY' })
  await assert.rejects(() => active.wait(0), { code: 'INVALID_REGISTRY' })
  process.stdout.write(`${JSON.stringify({ status: 'passed', checks: ['hook-input', 'stdin-exit-code', 'registry-mapping', 'idempotency', 'persistent-consumption', 'task-validation', 'report-not-completion', 'native-inbox-watch', 'native-report-watch', 'active-task-isolation', 'invalid-registry'] })}\n`)
} finally {
  assert.ok(resolve(root).startsWith(join(tmpdir(), 'rengu-worker-bus-')))
  await fs.rm(root, { recursive: true, force: true })
}

