type SavePicker = (options: { suggestedName: string }) => Promise<{
  createWritable(): Promise<{
    write(data: Blob): Promise<void>
    close(): Promise<void>
    abort(): Promise<void>
  }>
}>

export function downloadBlob(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = name
  try {
    anchor.click()
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
}

export async function saveEditorFile(name: string, content: string) {
  const blob = new Blob([content], { type: 'text/plain;charset=utf-8' })
  const picker = (window as Window & { showSaveFilePicker?: SavePicker }).showSaveFilePicker
  if (picker) {
    let handle
    try {
      handle = await picker.call(window, { suggestedName: name })
    } catch (error) {
      if (!(error instanceof DOMException)) throw error
      if (error.name === 'AbortError') return
      if (error.name !== 'SecurityError' && error.name !== 'NotSupportedError') throw error
    }
    if (handle) {
      const writer = await handle.createWritable()
      try {
        await writer.write(blob)
        await writer.close()
      } catch (error) {
        await writer.abort().catch(() => undefined)
        throw error
      }
      return
    }
  }
  downloadBlob(blob, name)
}
