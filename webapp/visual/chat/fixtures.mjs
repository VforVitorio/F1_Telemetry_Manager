import { once } from 'node:events'
import { createServer } from 'node:http'

const LOOPBACK = '127.0.0.1'
const SSE_HEADERS = { 'content-type': 'text/event-stream; charset=utf-8' }
export const STREAM_PATH = '/api/v1/chat/tool-message-stream'

function event(name, payload) {
  return `event: ${name}\ndata: ${JSON.stringify(payload)}\n\n`
}

export function completeTurn(reply, stage, toolResult) {
  const body =
    event('stage', { stage }) +
    (toolResult ? event('tool_result', { tool_result: toolResult }) : '') +
    event('token', { token: reply }) +
    event('done', { llm_model: 'Fixture', tokens_used: 18 })
  return (route) => route.fulfill({ status: 200, headers: SSE_HEADERS, body })
}

export async function holdAtStage({ context, api, stage }) {
  // Playwright's fulfill buffers the whole body. Use a loopback SSE response
  // to deliver the stage while Chromium still waits for the rest of the turn.
  const server = createServer((request, response) => {
    request.resume()
    response.writeHead(200, SSE_HEADERS)
    response.write(event('stage', { stage }))
  })
  await once(server.listen(0, LOOPBACK), 'listening')
  context.once('close', () => {
    server.close()
    server.closeAllConnections()
  })
  const streamUrl = `http://${LOOPBACK}:${server.address().port}${STREAM_PATH}`
  api('POST', STREAM_PATH, (route) => route.continue({ url: streamUrl }))
}

// analyze_radio is the backend's table result, rendered as a radio card in Chat.
export const RADIO_RESULT = {
  tool_name: 'analyze_radio',
  display_type: 'table',
  summary: 'Table data returned.',
  data: {
    radio_events: [
      {
        message: 'The rear tyres are losing grip.',
        analysis: {
          sentiment: 'NEGATIVE',
          sentiment_score: -0.78,
          intent: 'PROBLEM',
          intent_confidence: 0.91,
          entities: [{ text: 'rear tyres', label: 'TYRE' }],
        },
      },
    ],
  },
}

export const RADIO_FAILURE = {
  tool_name: 'analyze_radio',
  display_type: 'text',
  summary: 'Unable to complete the request.',
  data: { error: 'Radio transcript unavailable for NOR on lap 22.' },
}

export const REPORT = {
  response:
    '# Explain the undercut\n\nFresh tyres can gain time before the rival makes their stop.',
}
