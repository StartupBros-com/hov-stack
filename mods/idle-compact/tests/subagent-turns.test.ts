// Local addition, not upstream's: covers "Local fix" in ../NOTICE.md.
import type { On, TurnCompleteInput } from 'claude-code'
import { type Engine, describe, expect, mock, test, tier } from 'claude-code/testing'

tier('user')

const MIN = 60_000
const T0 = Date.parse('2026-09-29T18:00:00')

/** Answers what the module reads beneath it, and records its compactions, status lines and stored last turn. */
function setup(on: On) {
  const clock = mock.clock(on, { now: T0 })
  const seen = { compacts: 0, status: [] as (string | undefined)[], stored: null as unknown }
  on('session.usage', () => ({ value: { startedAt: 0, context: { tokens: 200_000, window: 1_000_000 }, rateLimits: [] } }))
  on('session.compact', () => {
    seen.compacts++
    return { messages: [{ role: 'user' as const, text: 'summary', toolUses: [] }], tokensBefore: 200_000, tokensAfter: 12_000 }
  })
  on('ui.log', () => ({ value: undefined }))
  on('ui.status', (_$, e) => (seen.status.push(e.text), { value: undefined }))
  on('turn.start', (_$, e) => ({ turnId: e.turnId }))
  on('turn.complete', (_$, e) => ({ text: e.answer }))
  on('session.start', (_$, e) => ({ cwd: e.cwd }))
  on('session.id', () => ({ value: 's1' }))
  on('state.get', () => ({ value: { value: seen.stored, version: 0 } }))
  on('state.set', (_$, e) => {
    seen.stored = e.value
    return { value: { isSet: true as const, version: 1 } }
  })
  return { clock, seen }
}

const start = ($: Engine, agentId?: string) => $.turn.start({ text: 'go', turnId: agentId ?? 'main', ...(agentId && { agentId }) })
const done = ($: Engine, agentId?: string) =>
  $.turn.complete({ answer: 'hi', durationMs: 1, isAborted: false, turnId: agentId ?? 'main', reason: 'answer', ...(agentId && { agentId }) } as TurnCompleteInput)

describe('a subagent turn while the main conversation is idle', () => {
  test('leaves the timer on its time from the last main turn', async ($, on) => {
    const { clock, seen } = setup(on)
    await done($)
    await clock.advance(10 * MIN)
    await start($, 'a1')
    await clock.advance(20 * MIN)
    await done($, 'a1')
    await clock.advance(20 * MIN - 1)
    expect(seen.compacts).toBe(0)
    await clock.advance(2)
    await clock.settle()
    expect(seen.compacts).toBe(1)
  })

  test('keeps the last turn, so a reload still re-arms', async ($, on) => {
    const { clock, seen } = setup(on)
    await done($)
    await start($, 'a1')
    expect(seen.stored).toEqual({ sessionId: 's1', at: T0 })
    await $.session.start({ cwd: '/w', surface: 'terminal', isInteractive: true })
    await clock.advance(50 * MIN + 1)
    await clock.settle()
    expect(seen.compacts).toBe(1)
  })

  test('keeps the status line of a compaction until the main conversation moves', async ($, on) => {
    const { clock, seen } = setup(on)
    await done($)
    await clock.advance(50 * MIN + 1)
    await clock.settle()
    expect(seen.status.at(-1)).toContain('compacted at')
    await start($, 'a1')
    expect(seen.status.at(-1)).toContain('compacted at')
    await start($)
    expect(seen.status.at(-1)).toBe(undefined)
  })

  test('does not shield the timer from the next main turn', async ($, on) => {
    const { clock, seen } = setup(on)
    await done($)
    await start($, 'a1')
    await start($)
    await clock.advance(120 * MIN)
    await clock.settle()
    expect(seen.compacts).toBe(0)
  })
})
