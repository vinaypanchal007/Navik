import type { TerminalExecution } from './api.ts'

export function runtimeProblem(execution: TerminalExecution | undefined, savedPaths: string[]) {
  if (execution?.status !== 'failed') return
  // Terminal color codes start with the ASCII escape character.
  // oxlint-disable-next-line no-control-regex
  const output = (execution.stderr || execution.stdout).replace(/\x1b\[[0-9;]*m/g, '')
  const pythonFrames = [...output.matchAll(/^\s*File "([^"\n]+)", line (\d+)/gm)].reverse()
  const scriptFrames = [...output.matchAll(/(?:^|\(|\s)((?:file:\/\/)?\/workspace\/[^\r\n]+?):(\d+)(?::\d+)?(?=\)?\s*$)/gm)]
  for (const [, filename, line] of [...pythonFrames, ...scriptFrames]) {
    const absolute = filename.replace(/^file:\/\//, '')
    const fullPath = absolute.startsWith('/') ? absolute : execution.working_directory + '/' + absolute
    if (!fullPath.startsWith('/workspace/')) continue
    const parts = fullPath.slice('/workspace/'.length).split('/')
    if (parts.includes('..')) continue
    const path = parts.filter(part => part && part !== '.').join('/')
    if (savedPaths.includes(path) && Number.isSafeInteger(Number(line)) && Number(line) > 0) {
      return { path, line: Number(line) }
    }
  }
}
