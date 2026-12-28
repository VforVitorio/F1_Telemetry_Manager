import { describe, it, expect } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { ChartCard } from './ChartCard'

describe('ChartCard', () => {
  it('keeps the chart visible inline, in the dialog and after either way of restoring it', () => {
    render(
      <ChartCard title="Lap Times">
        <div>chart body</div>
      </ChartCard>,
    )

    expect(screen.getByText('chart body')).toBeVisible()
    expect(screen.queryByRole('button', { name: /collapse chart/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /maximize chart/i }))
    const dialog = screen.getByRole('dialog', { name: /lap times/i })
    expect(dialog).toContainElement(screen.getByText('chart body'))

    fireEvent.click(screen.getByRole('button', { name: /restore chart/i }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.getByText('chart body')).toBeVisible()

    fireEvent.click(screen.getByRole('button', { name: /maximize chart/i }))
    expect(screen.getByRole('dialog', { name: /lap times/i })).toBeVisible()

    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.getByText('chart body')).toBeVisible()
  })
})
