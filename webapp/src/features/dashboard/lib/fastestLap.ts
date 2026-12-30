import type { LapTime } from '@/lib/api/telemetry'

/**
 * Each driver's fastest valid lap by elapsed time. The chart toggles do not
 * affect the automatic selection or the Select fastest laps button.
 */
export function fastestLapPerDriver(
  lapTimes: LapTime[],
  drivers: string[],
): Record<string, number> {
  const fastest: Record<string, number> = {}
  for (const driver of drivers) {
    const driverLaps = lapTimes.filter((lap) => lap.driver === driver && lap.is_valid)
    if (driverLaps.length === 0) continue
    const quickest = driverLaps.reduce((best, lap) => (lap.lap_time < best.lap_time ? lap : best))
    fastest[driver] = quickest.lap_number
  }
  return fastest
}
