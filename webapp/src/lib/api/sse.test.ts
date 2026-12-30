// @vitest-environment node
import { describe, it, expect, vi, afterEach } from 'vitest'
import type { EventSourceMessage } from 'eventsource-parser'
import { postStream, SseError } from './sse'

// Builds a streamed SSE Response from raw chunks (chunk boundaries deliberately
// fall mid-frame to prove the parser reassembles across reads).
function sseResponse(chunks: string[]): Response {
  const encoder = new TextEncoder()
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk))
      controller.close()
    },
  })
  return new Response(stream, {
    status: 200,
    headers: { 'content-type': 'text/event-stream' },
  })
}

afterEach(() => vi.unstubAllGlobals())

describe('postStream', () => {
  it('reassembles event/data frames split across chunks', async () => {
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockResolvedValue(
          sseResponse(['event: stage\ndata: prep', 'aring\n\n', 'data: hello\n\n']),
        ),
    )

    const events: EventSourceMessage[] = []
    await postStream(
      '/api/v1/chat/tool-message-stream',
      { q: 1 },
      { onEvent: (e) => events.push(e) },
    )

    expect(events).toHaveLength(2)
    expect(events[0]).toMatchObject({ event: 'stage', data: 'preparing' })
    expect(events[1].data).toBe('hello')
  })

  it.each([
    { status: 429, statusText: 'Too Many Requests', body: 'nope', subscribe: false },
    {
      status: 500,
      statusText: 'Server Error',
      body: '{"detail":[{"msg":"invalid"}]}',
      subscribe: true,
    },
    { status: 503, statusText: 'Service Unavailable', body: '{"detail":"  "}', subscribe: true },
    {
      status: 503,
      statusText: 'Service Unavailable',
      body: '{"detail":"Configure a model provider to use chat."}',
      detail: 'Configure a model provider to use chat.',
      subscribe: true,
    },
  ])(
    'rejects HTTP $status with an exact SseError (subscribed: $subscribe)',
    async ({ status, statusText, body, detail, subscribe }) => {
      const fetch = vi.fn().mockResolvedValue(
        new Response(body, {
          status,
          statusText,
          headers: { 'content-type': 'application/json' },
        }),
      )
      vi.stubGlobal('fetch', fetch)
      const onError = vi.fn()
      const pending = postStream(
        '/api/v1/x',
        {},
        {
          onEvent: () => {},
          ...(subscribe ? { onError } : {}),
        },
      )
      const error = await pending.catch((reason: unknown) => reason)

      await expect(pending).rejects.toBe(error)
      expect(fetch).toHaveBeenCalledOnce()
      expect(error).toBeInstanceOf(SseError)
      expect(error).toMatchObject({
        name: 'SseError',
        status,
        message: detail ?? `SSE request failed: ${status} ${statusText}`,
      })
      if (subscribe) {
        expect(onError).toHaveBeenCalledOnce()
        expect(onError.mock.calls[0][0]).toBe(error)
      }
    },
  )

  it('swallows an aborted stream (Stop button) without erroring', async () => {
    const controller = new AbortController()
    controller.abort()
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new DOMException('Aborted', 'AbortError')))

    const onError = vi.fn()
    await expect(
      postStream('/api/v1/x', {}, { onEvent: () => {}, onError, signal: controller.signal }),
    ).resolves.toBeUndefined()
    expect(onError).not.toHaveBeenCalled()
  })
})
