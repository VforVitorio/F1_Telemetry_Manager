// Store-level tests for the recent-sessions slice (#186): the dedupe, cap and
// ordering rules are the feature's actual contract — the component is just a
// renderer over this list.

import { beforeEach, describe, expect, it } from 'vitest'
import { sessionId, useSessionsStore, type RecordableSelection } from './sessionsStore'

function sel(overrides: Partial<RecordableSelection> = {}): RecordableSelection {
  return {
    year: 2025,
    gp: 'British Grand Prix',
    session: 'R',
    drivers: ['NOR', 'VER'],
    ...overrides,
  }
}

beforeEach(() => {
  useSessionsStore.setState({ sessions: [] })
})

describe('recordSession', () => {
  it('puts new and reopened sessions first and deduplicates reordered drivers', () => {
    const { recordSession } = useSessionsStore.getState()
    recordSession(sel(), 'dashboard')
    recordSession(sel({ gp: 'Monaco Grand Prix' }), 'comparison')
    expect(useSessionsStore.getState().sessions).toMatchObject([
      { gp: 'Monaco Grand Prix', surface: 'comparison' },
      { gp: 'British Grand Prix', surface: 'dashboard' },
    ])

    recordSession(sel({ drivers: ['VER', 'NOR'] }), 'strategy')
    expect(useSessionsStore.getState().sessions).toMatchObject([
      { id: sessionId(sel()), gp: 'British Grand Prix', surface: 'strategy' },
      { gp: 'Monaco Grand Prix', surface: 'comparison' },
    ])
  })

  it('caps the list, evicting the oldest', () => {
    for (let i = 0; i < 10; i++) {
      useSessionsStore.getState().recordSession(sel({ gp: `GP ${i}` }), 'dashboard')
    }

    const sessions = useSessionsStore.getState().sessions
    expect(sessions.map(({ gp }) => gp)).toEqual([
      'GP 9',
      'GP 8',
      'GP 7',
      'GP 6',
      'GP 5',
      'GP 4',
      'GP 3',
      'GP 2',
    ])
  })
})

describe('removeSession', () => {
  it('removes only the targeted session', () => {
    useSessionsStore.getState().recordSession(sel(), 'dashboard')
    useSessionsStore.getState().recordSession(sel({ gp: 'Monaco Grand Prix' }), 'dashboard')

    useSessionsStore.getState().removeSession(sessionId(sel()))

    const sessions = useSessionsStore.getState().sessions
    expect(sessions).toHaveLength(1)
    expect(sessions[0].gp).toBe('Monaco Grand Prix')
  })
})
