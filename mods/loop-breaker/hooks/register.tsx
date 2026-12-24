import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import {
  MAX_KEYS,
  RETRY_LATER_HEAD,
  allowOf,
  brokenToast,
  callKey,
  hintText,
  refusedText,
  retryLaterOf,
  thresholdOf,
} from './core'

export { DEFAULT_RETRY_LATER, RETRY_LATER_HEAD, fnv1a, stable } from './core'

/**
 * loop-breaker: the same tool call failing again and again is a loop.
 *
 * Every tool call is keyed by its agent, its tool and its normalised
 * arguments. A call that errors or is refused counts one failure for that
 * key; a success clears it. At `threshold - 1` failures the result carries a
 * hint Claude reads. At `threshold` failures the next identical attempt is
 * refused before it runs, with a reason Claude can act on. The band above
 * the prompt shows how bad it is and offers Stop and rethink.
 *
 * Subagents and teammates are counted apart: an agent's turn clears only its own
 * counts, and the band when the band is its own.
 */

const worst = atom({ plugin: 'loop-breaker', key: 'worst' } as const, 0)
const lastTool = atom(
  { plugin: 'loop-breaker', key: 'lastTool' } as const,
  null as string | null,
)

/** The identity of a call: who made it, which tool, which arguments (hashed in full). */
export function keyOf(e: {
  tool: string
  tool_use_id?: string
  agentId?: string
  [k: string]: unknown
}): string {
  const { tool, tool_use_id: _id, agentId, ...args } = e
  return callKey(agentId ?? 'main', tool, args)
}

/** The words the model reads for a failed call, whatever shape the result took. */
function failureTextOf(ran: { deny?: string; text?: string; result?: unknown }): string {
  if (ran.deny !== undefined) return ran.deny
  if (typeof ran.text === 'string') return ran.text
  if (typeof ran.result === 'string') return ran.result
  try {
    return JSON.stringify(ran.result) ?? ''
  } catch {
    return ''
  }
}

/** The agent whose run the band shows. */
type Band = { agent: string }

/** Forget one agent's counts, and the band when it shows that agent. */
async function forget($: EngineInterface, fails: Map<string, number>, band: Band, agent: string) {
  // callKey starts a key with the agent and a NUL.
  for (const key of fails.keys()) if (key.startsWith(`${agent}\u0000`)) fails.delete(key)
  if (agent !== band.agent) return
  await update($, worst, () => 0)
  await update($, lastTool, () => null)
}

/** Raise the band to `level`; it becomes `agent`'s unless another's run is worse. */
async function raise($: EngineInterface, band: Band, agent: string, level: number) {
  await update($, worst, w => {
    if (level >= w) band.agent = agent
    return Math.max(w, level)
  })
}

export const register: Register = (on, options) => {
  const threshold = thresholdOf(options.threshold)
  const allow = allowOf(options.allow)
  const retryLater = retryLaterOf(options.retryLater)

  /** Failures per call key, this turn. Module-level: a reload starts clean, which is fine. */
  const fails = new Map<string, number>()
  /** The main loop's turn, which Stop and rethink ends. */
  let turnId: string | null = null
  const band: Band = { agent: 'main' }

  on('turn.start', async ($, e, next) => {
    if (!e.agentId) turnId = e.turnId
    await forget($, fails, band, e.agentId ?? 'main')
    return next(e)
  })

  on('turn.complete', async ($, e, next) => {
    // A finished subagent starts no further turn to clear what it left.
    if (e.agentId) await forget($, fails, band, e.agentId)
    else turnId = null
    return next(e)
  })

  on('tool.call', async ($, e, next) => {
    if (allow.has(e.tool)) return next(e)

    const key = keyOf(e as Parameters<typeof keyOf>[0])
    const seen = fails.get(key) ?? 0

    if (seen >= threshold) {
      await raise($, band, e.agentId ?? 'main', threshold + 1)
      await update($, lastTool, () => e.tool)
      $.ui.toast(brokenToast(e.tool, seen))
      return { deny: refusedText(e.tool, seen) }
    }

    const ran = await next(e)
    const failed = ran.deny !== undefined || ran.isError === true

    if (!failed) {
      fails.delete(key)
      return ran
    }

    // "Try again later" is not a loop: leave the count where it is.
    if (retryLater && retryLater.test(failureTextOf(ran).slice(0, RETRY_LATER_HEAD))) return ran

    const count = seen + 1
    if (fails.size >= MAX_KEYS && !fails.has(key)) {
      const oldest = fails.keys().next().value
      if (oldest !== undefined) fails.delete(oldest)
    }
    fails.set(key, count)
    await raise($, band, e.agentId ?? 'main', count)

    if (count === threshold - 1 && ran.deny === undefined) {
      return {
        ...ran,
        context: [...(ran.context ?? []), hintText(e.tool, count, threshold)],
      }
    }

    return ran
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    const below = await next(e)
    const level = await read($, worst)

    if (e.props.hasSurvey || level < threshold - 1) return below

    const { Box, Text, Button } = $.ui.resolve(e)
    const tool = await read($, lastTool)

    const face =
      level > threshold
        ? { glyph: '(>_<)', color: 'red', text: `loop broken: ${tool ?? 'a tool'} refused after ${threshold} identical failures` }
        : level === threshold
          ? { glyph: '(O_O)', color: 'red', text: `${level} identical failures in a row; the next identical try is refused` }
          : { glyph: '(o_o)', color: 'yellow', text: `${level} identical failures in a row` }

    const stop = async () => {
      const id = turnId
      await update($, worst, () => 0)
      if (id) {
        try {
          await $.turn.abort({ turnId: id })
        } catch {
          // the turn had already ended; nothing to stop
        }
      }
      try {
        await $.prompt.submit({
          text:
            'Stop. The same call kept failing. In two or three sentences: what did you try, ' +
            'what did the error say, and what different approach will you take? Then proceed ' +
            'with that approach.',
        })
      } catch {
        // nothing to submit into (a headless run); the abort alone was the point
      }
    }

    const buttons = []
    if (e.props.isWorking && turnId) {
      buttons.push(
        <Button key="stop" label="Stop and rethink" hotkey="r" onPress={() => void stop()} />,
      )
    }
    buttons.push(
      <Button
        key="dismiss"
        label="Dismiss"
        hotkey="d"
        plain
        onPress={() => void update($, worst, () => 0)}
      />,
    )

    const rows = [
      <Box key="face" flexDirection="row" columnGap={2}>
        <Text key="glyph" color={face.color} bold>
          {face.glyph}
        </Text>
        <Text key="text" dimColor>
          {face.text}
        </Text>
        {buttons}
      </Box>,
    ]
    if (below) rows.push(below)

    return <Box flexDirection="column">{rows}</Box>
  })
}
