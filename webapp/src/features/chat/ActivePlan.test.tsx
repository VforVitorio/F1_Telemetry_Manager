// @vitest-environment-options {"url":"http://127.0.0.1:5188/chat"}
import {
  act,
  cleanup,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
  within,
} from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import { ReportsPanel } from './components/ReportsPanel'
import { ChatGPTPlan } from './ChatGPTPlan'
import { useChatStore, changePlan } from './store'
import { useChatStream } from './useChatStream'
import { useAgent } from '../strategy/queries'
import type { LapState } from '@/lib/api/strategy'

vi.mock('@/components/Toast', () => ({ useToast: () => ({ toast: vi.fn() }) }))
const id = 'a'.repeat(64)
const second = 'b'.repeat(64)
const selection = {
  connection_id: id,
  model: 'fast',
  effort: 'low',
  orchestrator_model: null,
  orchestrator_effort: null,
}
const status = {
  preview: false,
  accounts: [
    { id: second, authorized: true },
    { id, authorized: true },
  ],
  selection,
}
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  changePlan(null, true)
})

it('loads models on demand and resets invalid efforts independently', async () => {
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(Response.json(status))
    .mockResolvedValueOnce(
      Response.json({
        models: [
          { slug: 'fast', display_name: 'Fast', efforts: ['low'] },
          { slug: 'deep', display_name: 'Deep', efforts: ['high'] },
          { slug: 'basic', display_name: 'Basic' },
        ],
      }),
    )
    .mockResolvedValueOnce(Response.json({ selected: id }))
  vi.stubGlobal('fetch', fetch)
  const select = vi.fn()
  render(<ChatGPTPlan onSelection={select} />)
  fireEvent.click(screen.getByText('ChatGPT plan'))
  const load = await screen.findByText('Load models')
  expect(screen.getByLabelText('Local ChatGPT account')).toHaveValue(id)
  expect(fetch).toHaveBeenCalledTimes(1)
  fireEvent.click(load)
  const base = await screen.findByLabelText('Chat and specialists model')
  const level = screen.getByLabelText('Chat and specialists effort')
  expect(level).toHaveValue('low')
  expect(within(level).queryByText('high')).toBeNull()
  fireEvent.change(screen.getByLabelText('Orchestrator model'), { target: { value: 'deep' } })
  const lead = screen.getByLabelText('Orchestrator effort')
  expect(within(lead).queryByText('low')).toBeNull()
  fireEvent.change(lead, { target: { value: 'high' } })
  fireEvent.change(base, { target: { value: 'basic' } })
  expect(level).toBeDisabled()
  expect(level).toHaveDisplayValue('Model default')
  expect(lead).toHaveValue('high')
  fireEvent.click(screen.getByText('Save and start new chat'))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(fetch.mock.calls.map(([path]) => path)).toEqual([
    '/local/chatgpt/status',
    '/local/chatgpt/models',
    '/local/chatgpt/select',
  ])
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual({ id })
  expect(JSON.parse(fetch.mock.calls[2][1].body)).toEqual({
    id,
    model: 'basic',
    effort: null,
    orchestrator_model: 'deep',
    orchestrator_effort: 'high',
  })
})

function start() {
  changePlan(selection, true)
  const chat = useChatStore.getState().newChat()
  const hook = renderHook(() => useChatStream(chat))
  act(() => hook.result.current.send('test question'))
  return { ...hook, chat }
}

it('marks a partial stream without done as interrupted', async () => {
  vi.stubGlobal(
    'fetch',
    vi
      .fn()
      .mockResolvedValueOnce(Response.json(status))
      .mockResolvedValueOnce(new Response('event: token\ndata: {"token":"partial"}\n\n')),
  )
  const { result, chat } = start()
  await waitFor(() => expect(result.current.turn?.status).toBe('error'))
  expect(useChatStore.getState().chats[chat].messages.at(-1)?.content).toContain('partial')
  expect(localStorage.getItem('f1sl.chat')).toBeNull()
})

it.each(['', 'Partial answer'])(
  'preserves the reply on Stop with %j already streamed',
  async (text) => {
    let signal: AbortSignal | undefined
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(Response.json(status))
      .mockImplementationOnce((_path: string, init: RequestInit) => {
        signal = init.signal ?? undefined
        return Promise.resolve(
          new Response(
            new ReadableStream<Uint8Array>({
              start(controller) {
                if (text) {
                  const data = JSON.stringify({ token: text })
                  controller.enqueue(new TextEncoder().encode(`event: token\ndata: ${data}\n\n`))
                }
                signal?.addEventListener('abort', () => {
                  controller.error(new DOMException('Aborted', 'AbortError'))
                })
              },
            }),
          ),
        )
      })
    vi.stubGlobal('fetch', fetch)

    const { result, chat } = start()
    await act(async () => {})
    expect(result.current.isStreaming).toBe(true)
    expect(signal?.aborted).toBe(false)
    expect(useChatStore.getState().chats[chat].messages.at(-1)?.content).toBe(
      text || 'test question',
    )

    await act(async () => result.current.stop())
    expect(signal?.aborted).toBe(true)
    expect(result.current.turn?.status).toBe('done')
    expect(useChatStore.getState().chats[chat].messages.at(-1)).toMatchObject({
      role: 'assistant',
      content: `${text}\n\n_[Response stopped by user]_`,
    })
  },
)

it.each([
  { connection_id: second },
  { effort: 'high' },
  { model: 'deep' },
  { orchestrator_model: 'deep' },
  { orchestrator_effort: 'high' },
])('rejects a changed host selection before submitting history (%o)', async (change) => {
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(Response.json({ ...status, selection: { ...selection, ...change } }))
  vi.stubGlobal('fetch', fetch)
  const { result } = start()
  await waitFor(() => expect(result.current.turn?.status).toBe('error'))
  expect(fetch).toHaveBeenCalledTimes(1)
})

function renderReports() {
  changePlan(selection, true)
  const chat = useChatStore.getState().newChat()
  useChatStore.getState().appendMessage(chat, {
    id: '1',
    role: 'user',
    type: 'text',
    content: 'question',
    ts: 1,
  })
  render(<ReportsPanel activeChat={useChatStore.getState().chats[chat]} />)
}

it('keeps the streamed summary in chat and sends structured evidence with the pinned selection', async () => {
  const toolResult = {
    tool_name: 'get_race_data',
    display_type: 'chart',
    data: [{ lap: 3, delta: null }],
    summary: '1 item returned.',
  }
  const frames = [
    `event: tool_result\ndata: ${JSON.stringify({ tool_result: toolResult })}\n\n`,
    'event: done\ndata: {}\n\n',
  ].join('')
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(Response.json(status))
    .mockResolvedValueOnce(new Response(frames))
    .mockResolvedValueOnce(Response.json(status))
    .mockResolvedValueOnce(Response.json({ response: 'Report' }))
  vi.stubGlobal('fetch', fetch)
  const { result, chat } = start()
  await waitFor(() => expect(result.current.turn?.status).toBe('done'))
  const activeChat = useChatStore.getState().chats[chat]
  expect(activeChat.messages.at(-1)).toMatchObject({
    role: 'assistant',
    content: toolResult.summary,
    toolResult: { tool_name: toolResult.tool_name, data: { items: toolResult.data } },
  })
  render(<ReportsPanel activeChat={activeChat} />)
  fireEvent.click(screen.getByRole('button', { name: 'Generate report' }))
  expect(screen.getByRole('button', { name: 'Generating…' })).toBeDisabled()
  expect(await screen.findByRole('button', { name: 'Generate report' })).toBeEnabled()
  expect(useChatStore.getState().reports).toMatchObject([{ content: 'Report' }])
  expect(fetch).toHaveBeenCalledTimes(4)
  expect(fetch.mock.calls[1][0]).toBe('/api/v1/chat/tool-message-stream')
  const [path, request] = fetch.mock.calls[3]
  expect(path).toBe('/api/v1/chat/tool-message')
  expect(request.headers['X-StratLab-Account']).toBe(id)
  expect(JSON.parse(request.headers['X-StratLab-Selection'])).toEqual(['fast', 'low', null, null])
  expect(JSON.parse(request.body).chat_history).toEqual([
    { role: 'user', content: 'test question' },
    {
      role: 'user',
      type: 'report_tool_result',
      tool_name: toolResult.tool_name,
      content: { data: { items: toolResult.data } },
    },
  ])
})

it.each([
  Response.json({ response: '' }),
  Response.json({ response: 'Metrics returned.', tool_result: { summary: 'Metrics returned.' } }),
  Response.json({ response: 'No model output' }, { headers: { 'X-StratLab-Fallback': '1' } }),
])('does not save a missing report #%#', async (response) => {
  const fetch = vi.fn().mockResolvedValueOnce(Response.json(status)).mockResolvedValueOnce(response)
  vi.stubGlobal('fetch', fetch)
  renderReports()
  fireEvent.click(screen.getByRole('button', { name: 'Generate report' }))
  expect(screen.getByRole('button', { name: 'Generating…' })).toBeDisabled()
  expect(await screen.findByRole('button', { name: 'Generate report' })).toBeEnabled()
  expect(fetch).toHaveBeenCalledTimes(2)
  expect(useChatStore.getState().reports).toEqual([])
})

it('rejects a stale effort before submitting report history', async () => {
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(
      Response.json({ ...status, selection: { ...selection, effort: 'high' } }),
    )
  vi.stubGlobal('fetch', fetch)
  renderReports()
  fireEvent.click(screen.getByRole('button', { name: 'Generate report' }))
  expect(screen.getByRole('button', { name: 'Generating…' })).toBeDisabled()
  expect(await screen.findByRole('button', { name: 'Generate report' })).toBeEnabled()
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(useChatStore.getState().reports).toEqual([])
})

it('drops history, reports and delayed frames on a switch', async () => {
  let stream!: ReadableStreamDefaultController<Uint8Array>
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(Response.json(status))
    .mockResolvedValueOnce(
      new Response(
        new ReadableStream({
          start(c) {
            stream = c
          },
        }),
      ),
    )
  vi.stubGlobal('fetch', fetch)
  const { unmount, chat } = start()
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
  useChatStore
    .getState()
    .addReport({ id: '1', chatId: chat, title: 'test', content: 'private', createdAt: 0 })
  unmount()
  expect(fetch.mock.calls[1][1].headers['X-StratLab-Account']).toBe(id)
  expect(JSON.parse(fetch.mock.calls[1][1].headers['X-StratLab-Selection'])).toEqual([
    'fast',
    'low',
    null,
    null,
  ])
  expect(fetch.mock.calls[1][1].signal.aborted).toBe(true)
  changePlan({ ...selection, connection_id: second })
  const next = useChatStore.getState().newChat()
  stream.enqueue(new TextEncoder().encode('event: token\ndata: {"token":"late"}\n\n'))
  stream.close()
  await act(async () => {})
  const state = useChatStore.getState()
  expect(Object.keys(state.chats)).toEqual([next])
  expect(state.chats[next].messages).toEqual([])
  expect(state.reports).toEqual([])
})

it('does not run agents on mount or retry failed requests', async () => {
  const fetch = vi.fn().mockResolvedValue(new Response(null, { status: 503 }))
  vi.stubGlobal('fetch', fetch)
  const client = new QueryClient({ defaultOptions: { queries: { retryDelay: 0 } } })
  const lap = {
    driver: { driver: 'AAA' },
    session_meta: { gp_name: 'Test' },
    lap_number: 1,
  } as LapState
  const { result } = renderHook(() => useAgent('situation', lap, true), {
    wrapper: ({ children }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  })
  expect(fetch).not.toHaveBeenCalled()
  await act(async () => {
    await result.current.refetch()
  })
  expect(fetch).toHaveBeenCalledTimes(1)
  client.clear()
})
