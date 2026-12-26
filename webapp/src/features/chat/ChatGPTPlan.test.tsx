// @vitest-environment-options {"url":"http://127.0.0.1:5187/chat"}
import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { ChatGPTPlan } from './ChatGPTPlan'

afterEach(() => vi.unstubAllGlobals())

function openReview(preview: boolean) {
  const accounts = preview
    ? []
    : [
        { id: 'a'.repeat(64), authorized: false },
        { id: 'b'.repeat(64), authorized: true },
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

it.each([403, 409, 424, 200])(
  'isolates a simulated grant outcome %i from inference',
  async (code) => {
    const transport = openReview(false)
    const select = await screen.findByRole('combobox')
    expect(screen.getByText('Not granted')).toBeVisible()
    fireEvent.change(select, { target: { value: 'b'.repeat(64) } })
    expect(screen.getByText('Granted locally')).toBeVisible()
    const id = 'b'.repeat(64)
    transport.mockResolvedValueOnce(
      Response.json(
        { preview: false, accounts: [{ id, authorized: true }], selected: id },
        { status: code },
      ),
    )
    fireEvent.click(screen.getByText('Continue with ChatGPT'))
    if (code === 200) {
      await screen.findByText(/Account 1 · bbbbbbbb/)
      expect(screen.getByText('Granted locally')).toBeVisible()
    } else {
      if (code === 424) {
        expect(await screen.findByRole('alert')).toHaveTextContent(
          'Disconnect F1 StratLab in ChatGPT Settings',
        )
      } else {
        await screen.findByText(code === 403 ? /Permission declined/ : /Could not verify/)
      }
      expect(screen.getByText('Continue with ChatGPT')).toBeDisabled()
    }
    expect(transport.mock.calls.map(([url]) => url)).toEqual([
      '/local/chatgpt/status',
      '/local/chatgpt/consent',
    ])
    expect(transport.mock.calls[1][1]).toMatchObject({
      method: 'POST',
      body: JSON.stringify({ id }),
      redirect: 'error',
    })
    expect(JSON.stringify(localStorage)).not.toContain(id)
  },
)
