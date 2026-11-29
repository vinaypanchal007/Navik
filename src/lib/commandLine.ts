export function parseCommandLine(line: string): string[] {
  if (Array.from(line).some(char => char !== '\t' && (char.charCodeAt(0) < 32 || char.charCodeAt(0) === 127))) throw new Error('Enter a single command line.')
  const tokens: string[] = []
  let quote = ''
  let token = ''
  let started = false
  for (let index = 0; index < line.length; index++) {
    const char = line[index]
    const next = line[index + 1]
    if (char === '\\' && (quote ? next === quote || next === '\\' : next === '"' || next === "'" || next === ' ')) {
      token += next
      started = true
      index++
    } else if (quote) {
      if (char === quote) quote = ''
      else token += char
    } else if (char === '"' || char === "'") {
      quote = char
      started = true
    } else if (char === ' ' || char === '\t') {
      if (started) tokens.push(token)
      token = ''
      started = false
    } else {
      if ('|&;<>\x60$'.includes(char)) throw new Error('Shell operators are unavailable in structured sandbox execution.')
      token += char
      started = true
    }
  }
  if (quote) throw new Error('Close the quoted argument.')
  if (started) tokens.push(token)
  if (!tokens.length) throw new Error('Enter a command.')
  if (tokens.length > 65 || tokens.some(value => value.length > 2048)) throw new Error('Command arguments exceed the execution limit.')
  return tokens
}
