import assert from 'node:assert/strict'
import { test } from 'node:test'
import { saveEditorFile } from '../src/lib/localExport.ts'

test('Save As exports the current unsaved editor text under the original filename', async () => {
  const file = Object.freeze({ name: 'draft.txt', content: 'unsaved text', unsaved: true })
  const calls = []
  globalThis.window = {
    async showSaveFilePicker(options) {
      calls.push(options.suggestedName)
      return {
        async createWritable() {
          return {
            async write(blob) { calls.push(await blob.text()) },
            async close() { calls.push('closed') },
          }
        },
      }
    },
  }
  try {
    await saveEditorFile(file.name, file.content)
    assert.deepEqual(calls, ['draft.txt', 'unsaved text', 'closed'])
    assert.equal(file.unsaved, true)
  } finally {
    delete globalThis.window
  }
})

test('canceling Save As does not download or write a file', async () => {
  globalThis.window = {
    async showSaveFilePicker() { throw new DOMException('Canceled', 'AbortError') },
  }
  try {
    await saveEditorFile('draft.txt', 'unsaved text')
  } finally {
    delete globalThis.window
  }
})

test('falls back to a normal download when there is no picker', async (t) => {
  const clicked = []
  const created = t.mock.method(URL, 'createObjectURL', () => 'blob:test')
  const revoked = t.mock.method(URL, 'revokeObjectURL', () => {})
  globalThis.window = { setTimeout: callback => callback() }
  globalThis.document = {
    createElement(tag) {
      assert.equal(tag, 'a')
      return { click() { clicked.push([this.href, this.download]) } }
    },
  }
  try {
    await saveEditorFile('draft.txt', 'unsaved text')
    assert.deepEqual(clicked, [['blob:test', 'draft.txt']])
    assert.equal(await created.mock.calls[0].arguments[0].text(), 'unsaved text')
    assert.deepEqual(revoked.mock.calls[0].arguments, ['blob:test'])
  } finally {
    delete globalThis.document
    delete globalThis.window
  }
})
