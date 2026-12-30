/** Local race rows, one recorded-style radio transcript and one cited answer. */

export const GP = 'Bahrain Grand Prix'
export const RADIO_LAP = 7
export const RADIO_TEXT = 'Tyres are dropping off through the final sector.'
export const QUESTION = 'What are the tyre rules for a dry race?'
export const ANSWER =
  'In a dry race, drivers must use at least two different specifications of dry-weather tyres.'
export const ARTICLE = 'Art 30.5(m)'

const DRIVERS = [
  { code: 'NOR', number: 4, team: 'McLaren', ahead: null, behind: 'ver' },
  { code: 'VER', number: 1, team: 'Red Bull Racing', ahead: 'ver', behind: 'lec' },
  { code: 'LEC', number: 16, team: 'Ferrari', ahead: 'lec', behind: null },
]
const GAPS = {
  ver: [1.15, 1.24, 1.38, 1.54, 1.69, 1.84, 2.12, 2.26, 2.45, 2.61, 2.96, 3.14],
  lec: [2.74, 2.62, 2.54, 2.49, 2.37, 2.24, 1.82, 1.68, 1.56, 1.42, 1.26, 1.11],
}
const DEGRADATION = [0.03, 0.06, 0.1, 0.16, 0.23, 0.33]
const SPEED = [1, 0, 0.3, -1.5, -2.4, -4.8]

function round(value) {
  return Number(value.toFixed(3))
}

export const raceData = {
  race_data: DRIVERS.flatMap((driver, driverIndex) =>
    Array.from({ length: 12 }, (_, lapIndex) => {
      const lap = lapIndex + 1
      const isHard = lap > 6
      const tyreIndex = lapIndex % 6
      const driverOffset = driverIndex * 0.02
      const degradation = DEGRADATION[tyreIndex]
      const speed = SPEED[tyreIndex] - driverIndex * 2 - (isHard ? 3 : 0)
      return {
        Driver: driver.code,
        DriverNumber: driver.number,
        Team: driver.team,
        GP_Name: GP,
        LapNumber: lap,
        Position: driverIndex + 1,
        Stint: isHard ? 2 : 1,
        Compound: isHard ? 'HARD' : 'MEDIUM',
        CompoundID: isHard ? 3 : 2,
        TyreLife: tyreIndex + 1,
        TyreAge: tyreIndex + 1,
        FreshTyre: true,
        SpeedI1: round(271 + speed),
        SpeedI2: round(304 + speed),
        SpeedFL: round(284 + speed),
        SpeedST: round(320 + speed),
        LapTime_s: round(97.142 + driverOffset + degradation - lapIndex * 0.04),
        FuelLoad: round(101.3 - lapIndex * 1.7),
        FuelAdjustedLapTime: round(94.12 + driverOffset + degradation),
        FuelAdjustedDegAbsolute: round(degradation + driverOffset + (isHard ? 0.05 : 0.11)),
        FuelAdjustedDegPercent: round((degradation + driverOffset) * (isHard ? 0.85 : 1.3)),
        DegradationRate: round(degradation * (isHard ? 0.6 : 1) + driverOffset),
        AirTemp: 25.2,
        TrackTemp: 33.4,
        GapToCarAhead: GAPS[driver.ahead]?.[lapIndex] ?? null,
        GapToCarBehind: GAPS[driver.behind]?.[lapIndex] ?? null,
        consistent_gap_ahead_laps: driver.ahead ? tyreIndex + 1 : 0,
        consistent_gap_behind_laps: driver.behind ? tyreIndex + 1 : 0,
      }
    }),
  ),
}

export const radioCorpus = {
  drivers: [
    {
      driver: 'NOR',
      driver_number: 4,
      laps: [
        { lap: 3, text: 'The balance feels good now.', has_transcript: true, audio_path: null },
        { lap: RADIO_LAP, text: 'Copy, staying out.', has_transcript: true, audio_path: null },
        { lap: RADIO_LAP, text: RADIO_TEXT, has_transcript: true, audio_path: null },
      ],
    },
  ],
}

export const radioLapState = {
  lap_number: RADIO_LAP,
  driver: { driver: 'NOR', position: 1, compound: 'HARD', tyre_life: 1, stint: 2 },
  rivals: [],
  weather: { air_temp: 25.2, track_temp: 33.4, humidity: null, rainfall: 0 },
  session_meta: { year: 2025, gp_name: GP, total_laps: 12, driver: 'NOR', team: 'McLaren' },
}

export const radioAnalysis = {
  agent: 'radio',
  result: {
    radio_events: [
      {
        message: RADIO_TEXT,
        timestamp: null,
        analysis: {
          sentiment: 'NEGATIVE',
          sentiment_score: 0.94,
          intent: 'PROBLEM',
          intent_confidence: 0.91,
          entities: [{ text: 'Tyres', label: 'COMPONENT' }],
        },
      },
    ],
    alerts: [],
    corrections: [],
    rcm_events: [],
    reasoning: 'The driver reports a loss of tyre performance in the final sector.',
  },
}

export const regulationAnswer = {
  agent: 'rag',
  result: {
    question: QUESTION,
    answer: ANSWER,
    articles: [ARTICLE],
    chunks: [
      {
        article: ARTICLE,
        doc_type: 'sporting_regs',
        year: 2025,
        score: 0.93,
        text: 'At least two dry-weather tyre specifications are required unless wet tyres are used.',
      },
    ],
  },
}
