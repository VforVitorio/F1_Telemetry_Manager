import { useDrivers, useGps, useSessions } from '@/features/dashboard/queries'
import {
  fromRaw,
  toRaw,
  validateDashboardSearch,
  type DashboardSearch,
} from '@/features/dashboard/search'

export const SESSION_SETUP_KEY = 'f1sl.session-setup.v1'
export const SESSION_SELECTION_GUIDANCE =
  'Choose a year, Grand Prix and session in order. Drivers are optional.'

/** Restore only the supported prefix of a stored selection. Catalog checks follow in Home. */
export function readSessionSetup(): DashboardSearch {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(SESSION_SETUP_KEY) ?? 'null')
    if (!stored || typeof stored !== 'object' || !('year' in stored)) return { drivers: [] }

    // The existing toolbar offers the three seasons from 2023 to 2025.
    const { year } = stored
    if (year !== 2023 && year !== 2024 && year !== 2025) return { drivers: [] }
    return fromRaw(validateDashboardSearch({ ...stored, year }))
  } catch {
    return { drivers: [] }
  }
}

/** Save a browser preference independently of launch history and route state. */
export function saveSessionSetup(selection: DashboardSearch) {
  try {
    localStorage.setItem(SESSION_SETUP_KEY, JSON.stringify(toRaw(selection)))
  } catch {
    // Home still uses the applied selection when browser storage is blocked or full.
  }
}

/** Validate saved and staged values in catalog order, dropping an invalid value's dependents. */
export function useCatalogSelection(candidate: DashboardSearch) {
  const { year } = candidate
  const gps = useGps(year)
  const gp = candidate.gp && gps.data?.includes(candidate.gp) ? candidate.gp : undefined
  const sessions = useSessions(year, gp)
  const session =
    candidate.session && sessions.data?.includes(candidate.session) ? candidate.session : undefined
  const roster = useDrivers(year, gp, session)
  const drivers = candidate.drivers.filter((code) =>
    roster.data?.some((driver) => driver.code === code),
  )
  const pendingDrivers = !!session && candidate.drivers.length > 0 && roster.isPending

  function catalogStatus() {
    if (gps.isLoading) return 'Loading Grands Prix…'
    if (gps.isError) return 'Grands Prix could not be loaded.'
    if (gps.data?.length === 0) return 'No Grands Prix are available for this year.'
    if (sessions.isLoading) return 'Loading sessions…'
    if (sessions.isError) return 'Sessions could not be loaded.'
    if (sessions.data?.length === 0) return 'No sessions are available for this Grand Prix.'
    if (roster.isLoading || pendingDrivers) return 'Loading drivers…'
    if (roster.isError) return 'Drivers could not be loaded. You can continue without them.'
    if (roster.data?.length === 0) return 'No drivers are available for this session.'
  }

  return {
    selection: { year, gp, session, drivers },
    pendingDrivers,
    status: catalogStatus(),
  }
}
