import { afterEach, describe, it, expect, vi } from 'vitest'
import { act, render, screen, fireEvent } from '@testing-library/react'
import { ToastProvider, useToast } from './Toast'

function TriggerToast() {
  const { toast } = useToast()
  return (
    <button
      onClick={() => toast({ title: 'Saved', description: 'Changes stored', tone: 'success' })}
    >
      Fire
    </button>
  )
}

describe('useToast', () => {
  afterEach(() => vi.useRealTimers())

  it('shows the title and description and dismisses the notification through its close button', async () => {
    vi.useFakeTimers()
    render(
      <ToastProvider>
        <TriggerToast />
      </ToastProvider>,
    )
    fireEvent.click(screen.getByText('Fire'))
    expect(screen.getByText('Saved')).toBeInTheDocument()
    expect(screen.getByText('Changes stored')).toBeInTheDocument()

    fireEvent.click(screen.getByLabelText('Dismiss notification'))
    // Let exit cleanup finish without reaching the four-second auto-dismiss.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(350)
    })
    expect(screen.queryByText('Saved')).not.toBeInTheDocument()
    expect(screen.queryByText('Changes stored')).not.toBeInTheDocument()
  })

  it('throws when used outside a ToastProvider', () => {
    function Bare() {
      useToast()
      return null
    }
    expect(() => render(<Bare />)).toThrow(/ToastProvider/)
  })
})
