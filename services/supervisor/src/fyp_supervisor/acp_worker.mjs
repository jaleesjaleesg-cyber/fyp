/**
 * Source-adapted Agent Client Protocol (ACP) worker over JSON-RPC 2.0 NDJSON stdio (B405).
 *
 * Adapted from selected modules of deepseek-ai/deepseek-harness at immutable commit
 * fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159:
 *   - packages/acp/acp/src/index.ts   (JSON-RPC lifecycle, workspace/cursor validation)
 *   - packages/acp/acp/src/session.ts (one-prompt admission, outputTail ordering, cancel/close)
 *   - packages/acp/acp/src/updates.ts (agent_thought_chunk, agent_message_chunk, tool_call,
 *                                      tool_call_update, usage_update)
 *
 * Whole-application Cordis/DSH agent runtime, MCP servers, additionalDirectories, and direct
 * filesystem/network/model execution are excluded per docs/product/SOURCE_REUSE_POLICY.md.
 * Every model step and every tool proposal routes back over stdio to the product supervisor.
 *
 * Upstream notice:
 *   MIT License — Copyright (c) 2026 DeepSeek (see vendor/deepseek-acp/LICENSE and SAFETY.md).
 */

import { Buffer } from 'node:buffer'
import { randomUUID } from 'node:crypto'
import { isAbsolute } from 'node:path'
import * as readline from 'node:readline'

const PROTOCOL_VERSION = 1
const DEFAULT_PAGE_SIZE = 100
const MAX_LINE_BYTES = 2 * 1024 * 1024

class RpcError extends Error {
  constructor(code, message, data = undefined) {
    super(message)
    this.code = code
    this.data = data
  }
}

const invalidParams = (detail) => new RpcError(-32602, detail)
const internalError = (detail) => new RpcError(-32603, detail)
const methodNotFound = (method) => new RpcError(-32601, `Method not found: ${method}`)

function withResolvers() {
  if (typeof Promise.withResolvers === 'function') return Promise.withResolvers()
  let resolve, reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

/** Preserve malformed model output as opaque input (adapted from updates.ts). */
function parseToolArguments(value) {
  if (typeof value !== 'string') return value
  try {
    return JSON.parse(value)
  } catch {
    return value
  }
}

/** Reject workspace features outside the product confinement contract (adapted from index.ts). */
function validateWorkspaceParams(params) {
  if (!params || typeof params.cwd !== 'string' || !isAbsolute(params.cwd)) {
    throw invalidParams(`cwd must be an absolute path: ${params?.cwd}`)
  }
  if (params.cwd.includes('\0') || params.cwd.split('/').includes('..')) {
    throw invalidParams(`cwd must be normalized without '..': ${params.cwd}`)
  }
  if (params.additionalDirectories !== undefined && params.additionalDirectories !== null && params.additionalDirectories.length > 0) {
    throw invalidParams('additionalDirectories is not supported')
  }
  if (params.mcpServers !== undefined && params.mcpServers !== null && params.mcpServers.length > 0) {
    throw invalidParams('mcpServers are disabled by product policy; tools route exclusively through ToolGateway')
  }
}

function assistantUpdates(messageId, { reasoning, text, usedTokens, contextWindow }) {
  const updates = []
  if (typeof reasoning === 'string' && reasoning.length > 0) {
    updates.push({
      sessionUpdate: 'agent_thought_chunk',
      messageId,
      content: { type: 'text', text: reasoning },
    })
  }
  if (typeof text === 'string' && text.length > 0) {
    updates.push({
      sessionUpdate: 'agent_message_chunk',
      messageId,
      content: { type: 'text', text },
    })
  }
  if (typeof usedTokens === 'number' && typeof contextWindow === 'number' && contextWindow > 0) {
    updates.push({
      sessionUpdate: 'usage_update',
      used: usedTokens,
      size: contextWindow,
    })
  }
  return updates
}

function toolCallUpdate(callId, name, rawArgs) {
  return {
    sessionUpdate: 'tool_call',
    toolCallId: callId,
    title: name,
    kind: 'other',
    status: 'in_progress',
    rawInput: parseToolArguments(rawArgs),
  }
}

function toolResultUpdate(callId, isError, resultText) {
  return {
    sessionUpdate: 'tool_call_update',
    toolCallId: callId,
    status: isError ? 'failed' : 'completed',
    content: [
      {
        type: 'content',
        content: { type: 'text', text: String(resultText ?? '') },
      },
    ],
  }
}

function admitAcpPrompt(blocks) {
  if (!Array.isArray(blocks) || blocks.length === 0) {
    throw invalidParams('prompt must be a non-empty array of content blocks')
  }
  const parts = []
  for (const block of blocks) {
    if (!block || typeof block !== 'object') {
      throw invalidParams('invalid prompt content block')
    }
    if (block.type !== 'text' || typeof block.text !== 'string') {
      throw invalidParams(`unsupported prompt content block type: ${String(block.type)}`)
    }
    if (block.text.length > 0) parts.push(block.text)
  }
  const combined = parts.join('\n\n').trim()
  if (!combined) throw invalidParams('prompt text cannot be empty')
  return combined
}

class AcpSession {
  constructor(sessionId, cwd, rpc) {
    this.sessionId = sessionId
    this.cwd = cwd
    this.createdAt = Date.now()
    this.rpc = rpc
    this.outputTail = Promise.resolve()
    this.inflight = undefined
    this.closing = undefined
    this.optionsState = {
      max_rounds: 4,
      model: 'host-pinned',
    }
  }

  assertActive() {
    if (this.closing !== undefined) {
      throw invalidParams(`session is closing: ${this.sessionId}`)
    }
  }

  configOptions() {
    this.assertActive()
    return [
      {
        id: 'max_rounds',
        name: 'Max tool rounds',
        category: 'execution',
        type: 'select',
        currentValue: String(this.optionsState.max_rounds),
        options: ['1', '2', '3', '4', '5', '6'].map((v) => ({ value: v, name: v })),
      },
      {
        id: 'model',
        name: 'Model route',
        category: 'model',
        type: 'select',
        currentValue: this.optionsState.model,
        options: [{ value: this.optionsState.model, name: this.optionsState.model }],
      },
    ]
  }

  setConfig(configId, value) {
    this.assertActive()
    if (configId === 'max_rounds') {
      const parsed = Number(value)
      if (!Number.isInteger(parsed) || parsed < 1 || parsed > 6) {
        throw invalidParams('max_rounds must be 1..6')
      }
      this.optionsState.max_rounds = parsed
    } else if (configId === 'model' && typeof value === 'string' && value.length > 0 && value.length <= 200) {
      this.optionsState.model = value
    } else {
      throw invalidParams(`unsupported configId or value: ${String(configId)}`)
    }
    const configOptions = this.configOptions()
    this.enqueueUpdate({ sessionUpdate: 'config_option_update', configOptions })
    return configOptions
  }

  enqueueUpdate(update) {
    const prev = this.outputTail
    this.outputTail = prev
      .then(() =>
        this.rpc.notify('session/update', {
          sessionId: this.sessionId,
          update,
        }),
      )
      .catch(() => {})
    return this.outputTail
  }

  drainUpdates() {
    return this.outputTail
  }

  cancel(detail = 'ACP prompt cancelled') {
    if (this.inflight && !this.inflight.controller.signal.aborted) {
      this.inflight.controller.abort(new Error(detail))
    }
  }

  async prompt(params) {
    this.assertActive()
    if (this.inflight !== undefined) {
      throw invalidParams('a prompt is already in flight for this session')
    }
    const userText = admitAcpPrompt(params?.prompt)
    const controller = new AbortController()
    const done = withResolvers()
    const current = { controller, done }
    this.inflight = current

    try {
      const conversation = [{ role: 'user', content: userText }]
      const maxRounds = this.optionsState.max_rounds
      let rounds = 0
      let stopReason = 'end_turn'

      while (true) {
        if (controller.signal.aborted) {
          stopReason = 'cancelled'
          break
        }
        const gen = await this.rpc.request(
          'host/model.generate',
          {
            sessionId: this.sessionId,
            round: rounds,
            messages: conversation,
          },
          controller.signal,
        )
        if (controller.signal.aborted || gen?.cancelled) {
          stopReason = 'cancelled'
          break
        }
        const msgId = `msg_${rounds}_${randomUUID().slice(0, 8)}`
        const updates = assistantUpdates(msgId, {
          reasoning: gen?.reasoning || '',
          text: gen?.visibleText || '',
          usedTokens: gen?.usedTokens,
          contextWindow: gen?.contextWindow,
        })
        for (const update of updates) {
          this.enqueueUpdate(update)
        }

        if (gen?.toolCallError) {
          if (typeof gen?.visibleText === 'string' && gen.visibleText.trim().length > 0) {
            stopReason = 'end_turn'
            break
          }
          throw internalError(`turn failed: unreadable tool request (${gen.toolCallError})`)
        }

        const calls = Array.isArray(gen?.toolCalls) ? gen.toolCalls : []
        if (calls.length === 0) {
          stopReason = 'end_turn'
          break
        }
        if (rounds >= maxRounds) {
          this.enqueueUpdate({
            sessionUpdate: 'agent_message_chunk',
            messageId: `${msgId}_cap`,
            content: { type: 'text', text: `\n\n(Stopped after ${maxRounds} rounds of delegated tool use.)` },
          })
          stopReason = 'max_turn_requests'
          break
        }

        const assistantTurn = {
          role: 'assistant',
          content: typeof gen?.visibleText === 'string' ? gen.visibleText.trim() : '',
          tool_calls: calls,
        }
        conversation.push(assistantTurn)

        for (let idx = 0; idx < calls.length; idx += 1) {
          if (controller.signal.aborted) {
            stopReason = 'cancelled'
            break
          }
          const call = calls[idx]
          const fn = call?.function || {}
          const toolName = String(fn.name || 'unknown')
          const rawArgs = fn.arguments ?? {}
          const toolCallId = String(call?.id || `tc_${rounds}_${idx}_${randomUUID().slice(0, 8)}`)

          this.enqueueUpdate(toolCallUpdate(toolCallId, toolName, rawArgs))
          await this.drainUpdates()

          const outcome = await this.rpc.request(
            'host/tool.propose',
            {
              sessionId: this.sessionId,
              round: rounds,
              index: idx,
              toolCallId,
              proposal: call,
            },
            controller.signal,
          )
          if (controller.signal.aborted || outcome?.cancelled) {
            stopReason = 'cancelled'
            break
          }
          const isError = Boolean(outcome?.isError)
          const resultText = String(outcome?.resultText ?? '')
          this.enqueueUpdate(toolResultUpdate(toolCallId, isError, resultText))
          conversation.push({ role: 'tool', content: resultText })
        }

        rounds += 1
        if (controller.signal.aborted) {
          stopReason = 'cancelled'
          break
        }
      }

      await this.drainUpdates()
      return { stopReason }
    } catch (err) {
      await this.drainUpdates()
      if (controller.signal.aborted) {
        return { stopReason: 'cancelled' }
      }
      if (err instanceof RpcError) throw err
      throw internalError(`turn failed: ${err?.message || String(err)}`)
    } finally {
      if (this.inflight === current) {
        this.inflight = undefined
      }
      done.resolve()
    }
  }

  close(detail = 'ACP session closed') {
    if (this.closing !== undefined) return this.closing
    this.closing = (async () => {
      const active = this.inflight
      this.cancel(detail)
      if (active) {
        await active.done.promise
      }
      await this.outputTail
    })()
    return this.closing
  }
}

class JsonRpcStdio {
  constructor() {
    this.nextId = 1
    this.pending = new Map()
    this.sessions = new Map()
    this.closed = false
  }

  write(payload) {
    if (this.closed) return
    process.stdout.write(JSON.stringify(payload) + '\n')
  }

  notify(method, params) {
    this.write({ jsonrpc: '2.0', method, params })
    return Promise.resolve()
  }

  request(method, params, signal) {
    if (this.closed) return Promise.reject(internalError('ACP transport is closed'))
    const id = `w_${this.nextId++}`
    const { promise, resolve, reject } = withResolvers()
    const onAbort = () => {
      if (this.pending.delete(id)) {
        this.notify('host/cancel', { requestId: id }).catch(() => {})
        resolve({ cancelled: true })
      }
    }
    if (signal) {
      if (signal.aborted) return Promise.resolve({ cancelled: true })
      signal.addEventListener('abort', onAbort, { once: true })
    }
    this.pending.set(id, {
      resolve: (val) => {
        if (signal) signal.removeEventListener('abort', onAbort)
        resolve(val)
      },
      reject: (err) => {
        if (signal) signal.removeEventListener('abort', onAbort)
        reject(err)
      },
    })
    this.write({ jsonrpc: '2.0', id, method, params })
    return promise
  }

  requireSession(sessionId) {
    if (typeof sessionId !== 'string' || !this.sessions.has(sessionId)) {
      throw invalidParams(`unknown session: ${String(sessionId)}`)
    }
    return this.sessions.get(sessionId)
  }

  async dispatchRequest(method, params) {
    if (this.closed) throw internalError('the ACP bridge has been disposed')
    switch (method) {
      case 'initialize':
        return {
          protocolVersion: PROTOCOL_VERSION,
          agentInfo: {
            name: 'fyp-adapted-acp',
            version: '0.1.0',
            upstreamRevision: 'fcc0ad462172522aaf5c93a7b2e01f6b9f0b0159',
          },
          agentCapabilities: {
            mcpCapabilities: { http: false },
            promptCapabilities: { image: false, audio: false, embeddedContext: false },
            sessionCapabilities: { close: {}, list: {}, resume: {} },
          },
          authMethods: [],
        }

      case 'authenticate':
        return {}

      case 'session/new': {
        validateWorkspaceParams(params)
        const sessionId = randomUUID()
        const session = new AcpSession(sessionId, params.cwd, this)
        if (typeof params.model === 'string' && params.model.length > 0) {
          session.optionsState.model = params.model
        }
        this.sessions.set(sessionId, session)
        return { sessionId, configOptions: session.configOptions() }
      }

      case 'session/list': {
        if (params?.cwd !== undefined && params?.cwd !== null && (typeof params.cwd !== 'string' || !isAbsolute(params.cwd))) {
          throw invalidParams(`cwd must be an absolute path: ${params?.cwd}`)
        }
        const entries = [...this.sessions.values()]
          .filter((s) => !params?.cwd || s.cwd === params.cwd)
          .sort((a, b) => b.createdAt - a.createdAt || Buffer.compare(Buffer.from(a.sessionId), Buffer.from(b.sessionId)))
          .slice(0, DEFAULT_PAGE_SIZE)
          .map((s) => ({ sessionId: s.sessionId, cwd: s.cwd }))
        return { sessions: entries }
      }

      case 'session/set_config_option': {
        const session = this.requireSession(params?.sessionId)
        return { configOptions: session.setConfig(params?.configId, params?.value) }
      }

      case 'session/prompt': {
        const session = this.requireSession(params?.sessionId)
        return await session.prompt(params)
      }

      case 'session/cancel': {
        this.sessions.get(params?.sessionId)?.cancel()
        return {}
      }

      case 'session/close': {
        const session = this.requireSession(params?.sessionId)
        try {
          await session.close('ACP session closed')
        } finally {
          if (this.sessions.get(session.sessionId) === session) {
            this.sessions.delete(session.sessionId)
          }
        }
        return {}
      }

      default:
        throw methodNotFound(method)
    }
  }

  onLine(line) {
    if (!line.trim()) return
    if (Buffer.byteLength(line, 'utf8') > MAX_LINE_BYTES) {
      this.write({ jsonrpc: '2.0', id: null, error: { code: -32600, message: 'Message too large' } })
      return
    }
    let msg
    try {
      msg = JSON.parse(line)
    } catch {
      this.write({ jsonrpc: '2.0', id: null, error: { code: -32700, message: 'Parse error' } })
      return
    }
    if (!msg || typeof msg !== 'object' || msg.jsonrpc !== '2.0') {
      this.write({ jsonrpc: '2.0', id: msg?.id ?? null, error: { code: -32600, message: 'Invalid Request' } })
      return
    }

    // Response to a worker -> host request
    if (msg.method === undefined && msg.id !== undefined) {
      const waiter = this.pending.get(msg.id)
      if (!waiter) return
      this.pending.delete(msg.id)
      if (msg.error) {
        waiter.reject(new RpcError(msg.error.code ?? -32603, msg.error.message ?? 'Host error', msg.error.data))
      } else {
        waiter.resolve(msg.result)
      }
      return
    }

    // Notification from host -> worker
    if (msg.id === undefined || msg.id === null) {
      if (msg.method === 'session/cancel') {
        this.sessions.get(msg.params?.sessionId)?.cancel()
      }
      return
    }

    // Request from host -> worker
    this.dispatchRequest(msg.method, msg.params)
      .then((result) => {
        this.write({ jsonrpc: '2.0', id: msg.id, result })
      })
      .catch((err) => {
        const code = err instanceof RpcError ? err.code : -32603
        const message = err?.message || 'Internal error'
        this.write({
          jsonrpc: '2.0',
          id: msg.id,
          error: { code, message, ...(err?.data !== undefined ? { data: err.data } : {}) },
        })
      })
  }

  async shutdown() {
    if (this.closed) return
    this.closed = true
    for (const [, waiter] of this.pending) {
      waiter.resolve({ cancelled: true })
    }
    this.pending.clear()
    await Promise.allSettled([...this.sessions.values()].map((s) => s.close('ACP bridge disposed')))
    this.sessions.clear()
  }
}

const server = new JsonRpcStdio()
const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity })
rl.on('line', (line) => server.onLine(line))
rl.on('close', () => {
  server.shutdown().finally(() => process.exit(0))
})
