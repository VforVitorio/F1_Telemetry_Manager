// Chat API types + the SSE-turn sender. The backend has no typed OpenAPI shape
// for the SSE frames themselves (they are `event: X\ndata: {...}\n\n` text, not
// a JSON response body), so this module hand-writes the wire contract exactly
// like lib/api/race.ts hand-writes the strategy endpoints' real shapes — the
// generated schema.ts only covers the non-streaming chat endpoints.
//
// --- WHERE TO CHANGE IF THE BACKEND CONTRACT CHANGES ---
// POST /chat/tool-message-stream   backend/api/v1/endpoints/chat.py (SSE framing)
// Event sequence + stream_tokens   backend/services/chatbot/chat_engine.py (stream_response)
// ToolMessageRequest fields        backend/models/tool_schemas.py
// Wire-history / context pruning   backend/services/chatbot/llm_service.py (build_messages)
//   (reads history text, typed report evidence, and selected session context)

import type { EventSourceMessage } from 'eventsource-parser'
import { isToolError } from '../../features/chat/components/toolResultParsing'
import { activePlanHost, type Selection } from './chatgptPlan'
import { postStream } from './sse'

export type DisplayType = 'metrics' | 'strategy_card' | 'table' | 'chart' | 'text'

/** One tool's output. SSE data is normalized to a record, and each renderer
 *  narrows that record for its tool. */
export interface ToolResult {
  tool_name: string
  display_type: DisplayType
  data: Record<string, unknown>
  summary: string
}

/** The session context keys consumed by the backend prompt builder. */
export interface ChatContextPayload {
  year?: number
  grand_prix?: string
  session?: string
  drivers?: string[]
}

/** Past text accompanying a live chat turn. */
export interface WireChatMessage {
  role: 'user' | 'assistant'
  content: string
}

type ReportEvidence =
  { summary: string } | { data: Record<string, unknown> } | { preview: string; truncated: true }

interface ReportToolHistoryEntry {
  role: 'user'
  type: 'report_tool_result'
  tool_name: string
  content: ReportEvidence
}

type ReportHistoryEntry = WireChatMessage | ReportToolHistoryEntry

export interface ToolMessageRequestBody {
  text: string
  image?: string
  chat_history?: ReportHistoryEntry[]
  context?: ChatContextPayload
  model?: string
  temperature?: number
  max_tokens?: number
  /** Stream the tool-summary reply as live token deltas instead of one
   *  full-text event (backend B2, default False server-side so Streamlit stays
   *  on today's behaviour). `sendChatTurn` always requests it — real streaming
   *  is the whole point of the Chat tab's SSE migration (see the module
   *  docstring on `chat_engine.py`). */
  stream_tokens?: boolean
}

/** One parsed SSE frame, tagged by the wire `event` name. Mirrors the raw
 *  `{event, data}` frame shape so a consumer switches on `.event` the same way
 *  it would read the wire, just with `data` already parsed and narrowed. */
export type ChatStreamEvent =
  | { event: 'stage'; stage: string }
  | { event: 'tool_result'; toolResult: ToolResult }
  | { event: 'token'; token: string }
  | { event: 'done'; llmModel?: string; tokensUsed?: number; error?: string }

function selectionHeaders(selection?: Selection): Record<string, string> {
  if (!activePlanHost || !selection) return {}
  const { connection_id, model, effort, orchestrator_model, orchestrator_effort } = selection
  return {
    'X-StratLab-Account': connection_id,
    'X-StratLab-Selection': JSON.stringify([
      model,
      effort,
      orchestrator_model,
      orchestrator_effort,
    ]),
  }
}

export interface ChatStreamHandlers {
  onEvent: (event: ChatStreamEvent) => void
  onError?: (error: unknown) => void
  signal?: AbortSignal
  selection?: Selection
}

// ── Narrowing helpers ────────────────────────────────────────────────────────

function asRecord(raw: unknown): Record<string, unknown> {
  return raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
}
function str(raw: unknown): string {
  return typeof raw === 'string' ? raw : ''
}
function strOrUndef(raw: unknown): string | undefined {
  return typeof raw === 'string' ? raw : undefined
}
function numOrUndef(raw: unknown): number | undefined {
  return typeof raw === 'number' && !Number.isNaN(raw) ? raw : undefined
}

const DISPLAY_TYPES: readonly DisplayType[] = ['metrics', 'strategy_card', 'table', 'chart', 'text']

function normalizeToolData(raw: unknown): Record<string, unknown> {
  if (Array.isArray(raw)) return raw.length > 0 ? { items: raw } : {}
  if (typeof raw === 'string') return raw.trim() ? { value: raw } : {}
  if (typeof raw === 'number' || typeof raw === 'boolean') return { value: raw }
  return asRecord(raw)
}

function toToolResult(raw: unknown): ToolResult | null {
  const d = asRecord(raw)
  const displayType = DISPLAY_TYPES.includes(d.display_type as DisplayType)
    ? (d.display_type as DisplayType)
    : null
  if (!displayType || typeof d.tool_name !== 'string') return null
  return {
    tool_name: d.tool_name,
    display_type: displayType,
    data: normalizeToolData(d.data),
    summary: str(d.summary),
  }
}

/** Parse a frame's JSON payload, tolerating the bare `NaN`/`Infinity` literals
 *  older backends emitted for non-finite floats (predict_pace's
 *  `delta_vs_median` is documented NaN at new circuits) — strictly invalid
 *  JSON that would otherwise silently drop the whole tool_result frame. The
 *  strict parse runs first, so well-formed frames never pay for the fallback;
 *  the sanitized retry nulls those literals out instead of losing the frame. */
function parseFramePayload(raw: string): Record<string, unknown> | null {
  try {
    return asRecord(JSON.parse(raw))
  } catch {
    try {
      const sanitized = raw.replace(/-?\bInfinity\b/g, 'null').replace(/\bNaN\b/g, 'null')
      return asRecord(JSON.parse(sanitized))
    } catch {
      return null
    }
  }
}

/** Parse one raw SSE frame into a typed `ChatStreamEvent`, or null for a frame
 *  this client does not understand (an unrecognised event name, or a payload
 *  missing its required fields) — dropped rather than thrown, so one bad frame
 *  cannot tear down an otherwise-good turn. */
function parseChatFrame(message: EventSourceMessage): ChatStreamEvent | null {
  const payload = parseFramePayload(message.data)
  if (payload == null) return null
  switch (message.event) {
    case 'stage':
      return typeof payload.stage === 'string' ? { event: 'stage', stage: payload.stage } : null
    case 'tool_result': {
      const toolResult = toToolResult(payload.tool_result)
      return toolResult ? { event: 'tool_result', toolResult } : null
    }
    case 'token':
      return typeof payload.token === 'string' ? { event: 'token', token: payload.token } : null
    case 'done':
      return {
        event: 'done',
        llmModel: strOrUndef(payload.llm_model),
        tokensUsed: numOrUndef(payload.tokens_used),
        error: strOrUndef(payload.error),
      }
    default:
      return null
  }
}

/**
 * Send one chat turn and stream its `stage` / `tool_result` / `token` / `done`
 * events. Thin wrapper over `postStream`: the only chat-specific work is frame
 * parsing (`parseChatFrame`) and always asking the backend for real token
 * streaming — `stream_tokens: true` unless the caller explicitly overrides it.
 */
export async function sendChatTurn(
  body: ToolMessageRequestBody,
  { onEvent, onError, signal, selection }: ChatStreamHandlers,
): Promise<void> {
  const wireBody: ToolMessageRequestBody = { stream_tokens: true, ...body }
  return postStream('/api/v1/chat/tool-message-stream', wireBody, {
    onEvent: (message) => {
      const parsed = parseChatFrame(message)
      if (parsed) onEvent(parsed)
    },
    headers: selectionHeaders(selection),
    onError,
    signal,
  })
}

// ── Wire-history discipline (design-audit #39 finding 4.3) ──────────────────

const MAX_HISTORY_MESSAGES = 40
const MAX_MESSAGE_CHARS = 12_000

/** A minimal shape any store message satisfies — decoupled from the feature
 *  store's richer `ChatMessage` (which also carries an id, a timestamp, and an
 *  optional `toolResult`) so this module does not need to import the store's
 *  type just to describe what it reads from it. */
export interface HistorySourceMessage {
  role: 'user' | 'assistant'
  type: 'text' | 'tool_result'
  content: string
  /** Source and data for a past tool run included in report history. */
  toolResult?: { tool_name: string; data?: Record<string, unknown> }
}

/** Keep bounded text history for live turns. */
export function buildWireHistory(messages: HistorySourceMessage[]): WireChatMessage[] {
  const textOnly = messages
    .filter((m) => m.type === 'text' && m.content.trim() !== '')
    .map((m): WireChatMessage => ({ role: m.role, content: m.content.slice(0, MAX_MESSAGE_CHARS) }))
  return textOnly.slice(-MAX_HISTORY_MESSAGES)
}

// ── Report generation ────────────────────────────────────────────────────────

const REPORT_INSTRUCTION =
  'Generate a comprehensive Markdown summary report of our conversation, with ' +
  'sections for the questions asked, the data analysed, and the strategic ' +
  'conclusions reached. Use only the supplied history as evidence for the report.'

/** Requested `max_tokens` for a report: the backend clamps every
 *  `ToolMessageRequest` to `F1_CHAT_MAX_TOKENS` (2048 by default,
 *  `backend/core/config.py:60,79-81`) regardless of what is asked for here.
 *  Requesting 4000 anyway matches the Streamlit report flow's own request
 *  (`chat_service.py:415`) and costs nothing if that ceiling is ever raised. */
const REPORT_MAX_TOKENS = 4000
const REPORT_TEMPERATURE = 0.4

/** One chat bubble's worth of raw tool output is plenty of report evidence —
 *  chart payloads (race_data et al.) run to hundreds of rows otherwise. */
const TOOL_EVIDENCE_MAX_CHARS = 600

/** Prefer successful tool data. Use the public summary for empty or failed runs. */
function reportEvidence(message: HistorySourceMessage): ReportEvidence | undefined {
  const data = normalizeToolData(message.toolResult?.data)
  const failed = isToolError(data)
  const summary = message.content.trim()
    ? message.content
    : failed
      ? 'Unable to complete the request.'
      : ''
  const evidence =
    !failed && Object.keys(data).length > 0 ? { data } : summary ? { summary } : undefined
  if (!evidence || JSON.stringify(evidence).length <= TOOL_EVIDENCE_MAX_CHARS) return evidence

  const text = 'data' in evidence ? JSON.stringify(evidence.data) : evidence.summary
  let preview = text.slice(0, TOOL_EVIDENCE_MAX_CHARS)
  while (JSON.stringify({ preview, truncated: true }).length > TOOL_EVIDENCE_MAX_CHARS) {
    preview = preview.slice(0, Math.floor(preview.length / 2))
  }
  return { preview, truncated: true }
}

/** Include past tool runs as typed evidence for the server's report prompt. */
export function buildReportHistory(messages: HistorySourceMessage[]): ReportHistoryEntry[] {
  const history = messages.flatMap((m): ReportHistoryEntry[] => {
    if (m.type === 'tool_result' && m.toolResult) {
      const content = reportEvidence(m)
      return content
        ? [{ role: 'user', type: 'report_tool_result', tool_name: m.toolResult.tool_name, content }]
        : []
    }
    if (m.type === 'text' && m.content.trim() !== '') {
      return [{ role: m.role, content: m.content.slice(0, MAX_MESSAGE_CHARS) }]
    }
    return []
  })
  return history.slice(-MAX_HISTORY_MESSAGES)
}

export interface GenerateReportOptions {
  chatHistory: ReportHistoryEntry[]
  context?: ChatContextPayload
  signal?: AbortSignal
  selection?: Selection
}

/** Parse `/chat/tool-message`'s JSON body, throwing a readable message on a
 *  non-2xx response (mirrors FastAPI's `{detail}` error shape). */
async function parseReportResponse(res: Response): Promise<string> {
  const body: unknown = await res.json().catch(() => null)
  if (!res.ok) {
    const detail = (body as { detail?: unknown } | null)?.detail
    throw new Error(typeof detail === 'string' ? detail : `Report request failed (${res.status})`)
  }
  const result = asRecord(body)
  const response = str(result.response)
  const receipt = str(asRecord(result.tool_result).summary)
  if (
    res.headers.get('X-StratLab-Fallback') === '1' ||
    !response.trim() ||
    response.trim() === receipt.trim()
  ) {
    throw new Error('The model did not produce a report. Please try again.')
  }
  return response
}

/**
 * One-click chat report: the NON-streaming `/chat/tool-message` endpoint,
 * instructed to summarise the conversation (parity: Streamlit's
 * `generate_report`, `chat_service.py:380-425`). A single JSON response, not
 * an SSE turn, so this bypasses `sendChatTurn`/`postStream` entirely.
 */
export async function generateReport({
  chatHistory,
  selection,
  context,
  signal,
}: GenerateReportOptions): Promise<string> {
  const res = await fetch('/api/v1/chat/tool-message', {
    method: 'POST',
    headers: { ...selectionHeaders(selection), 'content-type': 'application/json' },
    body: JSON.stringify({
      text: REPORT_INSTRUCTION,
      chat_history: chatHistory,
      context: context ?? {},
      temperature: REPORT_TEMPERATURE,
      max_tokens: REPORT_MAX_TOKENS,
    } satisfies ToolMessageRequestBody),
    signal,
  })
  return parseReportResponse(res)
}
