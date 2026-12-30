import { CircleGauge, Disc3, Gauge, Route } from 'lucide-react'
import type { ExamplePrompt } from '@/features/chat/components/ExamplePrompts'
import type { ReplayClock, ReplayTransportModel } from '@/features/comparison/replay/types'
import type { ModelMeta } from '@/features/lab/models/types'
import type { RaceRecord } from '@/lib/api/race'
import type { LapTime } from '@/lib/api/telemetry'
import { getDriverColor } from '@/lib/drivers'

// Synthetic laps for one 2025 Bahrain race example, shared across the stops.
export const SAMPLE_YEAR = 2025
const GP = 'Bahrain'
const LAP = 30
const DRIVER = 'NOR'
const RIVAL = 'LEC'
const FIRST_LAP = 28
const NOR_TIMES = [98.72, 98.48, 98.31, 98.56, 98.83]
const LEC_TIMES = [99.15, 98.95, 98.84, 98.98, 99.22]

export const SAMPLE_DRIVERS = [DRIVER, RIVAL]
export const SAMPLE_SELECTED_LAPS = { [DRIVER]: LAP }

export const SAMPLE_LAPS: LapTime[] = SAMPLE_DRIVERS.flatMap((driver) =>
  (driver === DRIVER ? NOR_TIMES : LEC_TIMES).map((lapTime, index) => ({
    driver,
    lap_number: FIRST_LAP + index,
    lap_time: lapTime,
    is_valid: true,
    is_personal_best: FIRST_LAP + index === LAP,
    compound: 'MEDIUM',
  })),
)

export const SAMPLE_REPLAY: ReplayTransportModel = {
  duration: LEC_TIMES[LAP - FIRST_LAP],
  sectorTimes: [26, 61],
  pilots: [
    { code: DRIVER, color: getDriverColor(DRIVER, SAMPLE_YEAR) },
    { code: RIVAL, color: getDriverColor(RIVAL, SAMPLE_YEAR) },
  ],
  winner: { winnerIndex: 0, winnerCode: DRIVER, gapSeconds: 0.53 },
  frameAt: () => ({ leaderIndex: 0, gapSeconds: 0.31 }),
}

export function doNothing(): void {}

/** A frozen playhead. It has no timers, subscriptions or playback side effects. */
export const SAMPLE_CLOCK: ReplayClock = {
  play: doNothing,
  pause: doNothing,
  toggle: doNothing,
  seek: doNothing,
  nudge: doNothing,
  restart: doNothing,
  subscribe: () => doNothing,
  getTime: () => 37.5,
  isPlaying: () => false,
}

export const SAMPLE_MODELS: ModelMeta[] = [
  {
    id: 'pace',
    Icon: Gauge,
    title: 'Race pace',
    modelChip: 'XGBoost',
    evalHeadline: 'MAE 0.411 s',
    blurb: 'Predicts lap time from tyre, fuel and track state.',
    control: 'window',
  },
  {
    id: 'tyres',
    Icon: Disc3,
    title: 'Tyre degradation',
    modelChip: 'TCN + MC-Dropout',
    evalHeadline: 'Coverage 0.708',
    blurb: 'Projects tyre degradation and time until the performance cliff.',
    control: 'lap',
  },
]

export const SAMPLE_LAP_STATE = {
  lap_number: LAP,
  session_meta: { year: SAMPLE_YEAR, gp_name: GP, total_laps: 57 },
}

export const SAMPLE_TYRE_ROWS: RaceRecord[] = NOR_TIMES.map((lapTime, index) => ({
  Driver: DRIVER,
  DriverNumber: 4,
  LapNumber: FIRST_LAP + index,
  Stint: 2,
  SpeedI1: null,
  SpeedI2: null,
  SpeedFL: null,
  SpeedST: null,
  Compound: 'MEDIUM',
  TyreLife: 10 + index,
  TyreAge: null,
  FreshTyre: true,
  Team: 'McLaren',
  Position: null,
  CompoundID: 2,
  LapTime_s: lapTime,
  FuelLoad: null,
  FuelAdjustedLapTime: null,
  FuelAdjustedDegAbsolute: [0.08, 0.14, 0.15, 0.26, 0.31][index],
  FuelAdjustedDegPercent: null,
  DegradationRate: null,
  AirTemp: null,
  TrackTemp: null,
  GP_Name: GP,
  GapToCarAhead: null,
  GapToCarBehind: null,
  consistent_gap_ahead_laps: null,
  consistent_gap_behind_laps: null,
}))

export const SAMPLE_PROMPTS: ExamplePrompt[] = [
  { Icon: Disc3, label: 'Tyre status', prompt: `Tyre status for ${DRIVER} at lap ${LAP} in ${GP}` },
  {
    Icon: CircleGauge,
    label: 'Pace prediction',
    prompt: `Predict pace for ${DRIVER} lap ${LAP} ${GP}`,
  },
  {
    Icon: Route,
    label: 'Full strategy',
    prompt: `Full strategy for ${DRIVER} lap ${LAP} ${GP} risk 0.7`,
  },
]
