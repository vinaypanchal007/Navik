import assert from 'node:assert/strict'
import { test } from 'node:test'
import { runTerminalFile, startTerminalExecution } from '../src/lib/api.ts'

test('editor and terminal execution requests explicitly enable stdin when requested', async () => {
  const requests = []
  const originalFetch = globalThis.fetch
  const originalWindow = globalThis.window
  const originalDocument = globalThis.document
  globalThis.window = {
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
  }
  globalThis.document = { cookie: '' }
  globalThis.fetch = async (input, init) => {
    requests.push({ input, init })
    return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } })
  }

  try {
    await runTerminalFile('project-id', 'python', 'hello.py', undefined, true)
    await runTerminalFile('project-id', 'python', 'hello.py', undefined, false)
    await startTerminalExecution('project-id', 'python', 'python', ['hello.py'], undefined, true)

    const editorPayload = JSON.parse(requests[0].init.body)
    const nonInteractivePayload = JSON.parse(requests[1].init.body)
    const terminalPayload = JSON.parse(requests[2].init.body)
    assert.equal(editorPayload.interactive, true)
    assert.equal(nonInteractivePayload.interactive, false)
    assert.equal(terminalPayload.runtime_id, editorPayload.profile_id)
    assert.deepEqual(terminalPayload.arguments, ['hello.py'])
    assert.equal(terminalPayload.interactive, true)
  } finally {
    globalThis.fetch = originalFetch
    if (originalWindow === undefined) delete globalThis.window
    else globalThis.window = originalWindow
    if (originalDocument === undefined) delete globalThis.document
    else globalThis.document = originalDocument
  }
})
