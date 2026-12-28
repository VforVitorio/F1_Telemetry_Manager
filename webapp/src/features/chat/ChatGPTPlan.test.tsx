// @vitest-environment-options {"url":"http://127.0.0.1:5187/chat"}
import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { ChatGPTPlan } from './ChatGPTPlan'

afterEach(() => vi.unstubAllGlobals())

const grantedId = 'b'.repeat(64)

function openReview(preview: boolean) {
  const accounts = preview
    ? []
    : [
        { id: 'a'.repeat(64), authorized: false },
        { id: grantedId, authorized: true },
      ]
  const transport = vi.fn().mockResolvedValueOnce(Response.json({ preview, accounts }))
  vi.stubGlobal('fetch', transport)
  render(<ChatGPTPlan />)
  expect(transport).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('ChatGPT plan'))
  return transport
}

it('keeps preview offline through dismissal', async () => {
  const transport = openReview(true)
  await screen.findByText(/Sign-in is paused/)
  expect(screen.getByText(/Requests may use extra ChatGPT credits/)).toBeVisible()
  expect(screen.getByRole('link', { name: 'Manage your limits before a race' })).toHaveAttribute(
    'href',
    'https://chatgpt.com/settings/usage',
  )
  expect(screen.getByText('Account setup only')).toBeVisible()
  expect(screen.getByText('Arcade simulation')).toBeVisible()
  expect(screen.getByText('CLI')).toBeVisible()
  expect(screen.getAllByText('Integration pending')).toHaveLength(2)
  expect(screen.getByText('Continue with ChatGPT')).toBeDisabled()
  fireEvent.click(screen.getByText('Close'))
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(transport.mock.calls.map(([url]) => url)).toEqual(['/local/chatgpt/status'])
})

async function submitConsent(response: Response) {
  const transport = openReview(false)
  const select = await screen.findByRole('combobox')
  expect(screen.getByText('Not granted')).toBeVisible()
  fireEvent.change(select, { target: { value: grantedId } })
  expect(screen.getByText('Granted locally')).toBeVisible()
  transport.mockResolvedValueOnce(response)
  fireEvent.click(screen.getByRole('button', { name: 'Continue with ChatGPT' }))
  return transport
}

function expectLocalOnlyConsent(transport: Awaited<ReturnType<typeof submitConsent>>) {
  expect(transport.mock.calls.map(([url]) => url)).toEqual([
    '/local/chatgpt/status',
    '/local/chatgpt/consent',
  ])
  expect(transport.mock.calls[1][1]).toMatchObject({
    method: 'POST',
    body: JSON.stringify({ id: grantedId }),
    redirect: 'error',
  })
  expect(JSON.stringify(localStorage)).not.toContain(grantedId)
}

it.each([
  [403, /Permission declined/],
  [409, /Could not verify/],
])('rejects consent after HTTP %i with the corresponding guidance', async (status, message) => {
  const transport = await submitConsent(new Response(null, { status }))
  expect(await screen.findByText(message)).toBeVisible()
  expect(screen.getByRole('button', { name: 'Continue with ChatGPT' })).toBeDisabled()
  expectLocalOnlyConsent(transport)
})

it('asks for a manual disconnect after HTTP 424', async () => {
  const transport = await submitConsent(new Response(null, { status: 424 }))
  expect(await screen.findByRole('alert')).toHaveTextContent(
    'Disconnect F1 StratLab in ChatGPT Settings',
  )
  expect(screen.getByRole('button', { name: 'Continue with ChatGPT' })).toBeDisabled()
  expectLocalOnlyConsent(transport)
})

it('shows the locally granted account without starting inference', async () => {
  const transport = await submitConsent(
    Response.json({
      preview: false,
      accounts: [{ id: grantedId, authorized: true }],
      selected: grantedId,
    }),
  )
  expect(await screen.findByText(/Account 1 · bbbbbbbb/)).toBeVisible()
  expect(screen.getByText('Granted locally')).toBeVisible()
  expectLocalOnlyConsent(transport)
})
