/**
 * loop-breaker's runtime-free core: how a call is keyed, how options parse,
 * and what the refusal and hint say. register.tsx (Claude Code's mods
 * runtime) and omp/extension/modules/30-mods-loop-breaker.ts (omp) both import
 * it, so the two harnesses count and word loops the same way. Type
 * annotations only, so node's type stripping and bun load it as it is.
 */

export const MAX_KEY = 8_000
export const MAX_KEYS = 500
export const DEFAULT_THRESHOLD = 3

/**
 * Failures that mean "try again later", not "this approach is wrong": an
 * admission guard deferring a heavy job, a rate limit, a dropped connection.
 * Retrying those identically is the right move, so they never count.
 */
export const DEFAULT_RETRY_LATER =
  'deferred|try again later|retry after|rate limit|too many requests|\\b429\\b|\\b503\\b|ECONNRESET|ETIMEDOUT|EAGAIN|temporarily unavailable|already running'

/** Only the head of a failure is read for retry-later words: a guard or a server says so up front. */
export const RETRY_LATER_HEAD = 400

/** JSON with sorted keys and trimmed strings, so whitespace is not "different arguments". */
export function stable(value: unknown): string {
  if (typeof value === 'string') return JSON.stringify(value.trim())
  if (value === null || typeof value !== 'object') return String(JSON.stringify(value))
  if (Array.isArray(value)) return '[' + value.map(stable).join(',') + ']'
  const record = value as Record<string, unknown>
  return (
    '{' +
    Object.keys(record)
      .sort()
      .map(key => JSON.stringify(key) + ':' + stable(record[key]))
      .join(',') +
    '}'
  )
}

/** FNV-1a over the whole string, as two 32-bit lanes, so a long call never collides by truncation. */
export function fnv1a(text: string): string {
  let a = 0x811c9dc5
  let b = 0x01000193
  for (let i = 0; i < text.length; i += 1) {
    const c = text.charCodeAt(i)
    a = Math.imul(a ^ c, 0x01000193) >>> 0
    b = Math.imul(b ^ c, 0x811c9dc5) >>> 0
  }
  return a.toString(16).padStart(8, '0') + b.toString(16).padStart(8, '0')
}

/** The identity of a call: who made it, which tool, which arguments (hashed in full past MAX_KEY). */
export function callKey(agent: string, tool: string, args: unknown): string {
  const canonical = stable(args)
  const body = canonical.length <= MAX_KEY ? canonical : `${canonical.length}:${fnv1a(canonical)}`
  return `${agent}\u0000${tool}\u0000${body}`
}

export function thresholdOf(value: unknown): number {
  const n = Math.floor(Number(value))
  return Number.isFinite(n) && n >= 2 && n <= 20 ? n : DEFAULT_THRESHOLD
}

export function allowOf(value: unknown): Set<string> {
  const list = Array.isArray(value) ? value : String(value ?? '').split(',')
  return new Set(list.map(s => String(s).trim()).filter(Boolean))
}

/** The retry-later pattern from the `retryLater` option: unset is the default, empty turns it off. */
export function retryLaterOf(value: unknown): RegExp | null {
  const raw = value ?? DEFAULT_RETRY_LATER
  const source = typeof raw === 'string' ? raw.trim() : ''
  if (source === '') return null
  try {
    return new RegExp(source, 'i')
  } catch {
    return new RegExp(DEFAULT_RETRY_LATER, 'i')
  }
}

export function brokenToast(tool: string, seen: number): string {
  return `loop broken: ${tool} failed ${seen}x with identical arguments`
}

export function refusedText(tool: string, seen: number): string {
  return (
    `loop-breaker refused this ${tool} call: it has failed ${seen} times in a row ` +
    `with identical arguments. Do not retry it unchanged. State what you tried and what ` +
    `the error said, then take a different approach: different arguments, a different ` +
    `tool, a cross-family sanity check (\`hov-advise --mode stuck --question "..."\`), or ask the user.`
  )
}

export function hintText(tool: string, count: number, threshold: number): string {
  return (
    `loop-breaker: this exact ${tool} call has now failed ${count} times with identical ` +
    `arguments. Do not retry it unchanged. Read the error and change the arguments or ` +
    `the approach. The next identical attempt after ${threshold} failures will be refused.`
  )
}
