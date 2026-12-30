export const MOMENT = 'gp=Bahrain&driver=NOR&lap=22'
export const WINDOW = 'laps=17-22'
const BASE = '/api/v1/strategy'

// Synthetic Bahrain stint excerpt, with the pit at lap 19 visible in the trace.
const ACTUAL_LAPS = [
  96.226,
  96.447,
  96.761,
  96.814,
  97.206,
  null,
  96.382,
  95.192,
  95.534,
  95.658,
  95.814,
  95.921,
]
const PREDICTED_LAPS = [
  96.174,
  96.371,
  96.598,
  96.751,
  96.989,
  null,
  null,
  95.286,
  95.418,
  95.611,
  95.783,
  95.886,
]

const pacePredictions = ACTUAL_LAPS.map((actual, index) => {
  const lap = 14 + index
  const pred = PREDICTED_LAPS[index]
  return {
    lap,
    actual,
    pred,
    ci_p10: pred === null ? null : pred - 0.21,
    ci_p90: pred === null ? null : pred + 0.31,
    compound: lap <= 19 ? 'MEDIUM' : 'HARD',
    stint: lap <= 19 ? 1 : 2,
  }
})

const tyrePredictions = pacePredictions.map(({ lap, compound, pred }) => {
  const tyreLife = lap <= 19 ? lap : lap - 19
  return {
    lap,
    compound,
    tyre_life: tyreLife,
    actual: pred === null ? null : tyreLife * 0.061,
    pred: pred === null ? null : tyreLife * 0.054,
  }
})

const lapState = {
  lap_number: 22,
  driver: {
    driver: 'NOR',
    team: 'McLaren',
    lap_number: 22,
    lap_time_s: 95.534,
    position: 2,
    compound: 'HARD',
    compound_id: 3,
    tyre_life: 3,
    stint: 2,
    fresh_tyre: false,
    speed_i1: 278,
    speed_i2: 243,
    speed_fl: 299,
    speed_st: 324,
    fuel_load: 63.5,
    driver_number: 4,
    sector1_s: 29.61,
    sector2_s: 41.98,
    sector3_s: 23.944,
    gap_ahead_s: 0.8,
  },
  rivals: [
    {
      driver: 'PIA',
      team: 'McLaren',
      position: 1,
      lap_time_s: 95.772,
      compound: 'MEDIUM',
      tyre_life: 17,
      gap_ahead_s: null,
      interval_to_driver_s: -0.8,
    },
  ],
  weather: { air_temp: 24, track_temp: 31, humidity: 39, rainfall: 0 },
  session_meta: { gp_name: 'Bahrain', year: 2025, driver: 'NOR', team: 'McLaren', total_laps: 57 },
}

const agentResults = {
  pace: {
    lap_time_pred: 95.418,
    delta_vs_prev: -0.19,
    delta_vs_median: -0.42,
    ci_p10: 95.208,
    ci_p90: 95.728,
    reasoning: 'The hard tyre is up to temperature and the pace is improving.',
  },
  tire: {
    compound: 'HARD',
    current_tyre_life: 3,
    deg_rate: 0.054,
    laps_to_cliff_p10: 8,
    laps_to_cliff_p50: 12,
    laps_to_cliff_p90: 17,
    warning_level: 'OK',
    reasoning: 'The new hard stint has a low degradation rate.',
  },
  situation: {
    overtake_prob: 0.74,
    sc_prob_3lap: 0.34,
    threat_level: 'MEDIUM',
    gap_ahead_s: 0.8,
    pace_delta_s: -0.24,
    sc_currently_active: false,
    vsc_active: false,
    reasoning: 'Norris is within DRS range and closing on the car ahead.',
  },
  pit: {
    action: 'STAY_OUT',
    recommended_lap: 34,
    compound_recommendation: 'MEDIUM',
    stop_duration_p05: 21.8,
    stop_duration_p50: 22.7,
    stop_duration_p95: 24.9,
    undercut_prob: 0.62,
    undercut_target: 'PIA',
    sc_reactive: false,
    reasoning: 'Extend the hard stint before switching to medium tyres.',
  },
}

export const RECOMMENDATION = {
  agent: 'recommend',
  result: {
    action: 'STAY_OUT',
    reasoning: 'Use clean air on the hard tyres and reassess the gap to Piastri before committing.',
    confidence: 0.86,
    pit_lap_target: 34,
    compound_next: 'MEDIUM',
    undercut_target: null,
    pace_mode: 'MANAGE',
    target_lap_time_s: 95.6,
    risk_posture: 'BALANCED',
    contingencies: [
      {
        trigger: 'Safety car deployed',
        switch_to: 'PIT_NOW',
        priority: 'HIGH',
        rationale: 'Take the reduced pit loss and switch to mediums.',
      },
    ],
    key_risks: ['Piastri may stop early to defend track position.'],
    expected_stint_end: 34,
    scenario_scores: {
      STAY_OUT: { E: 3.1, P10: 1.4, P90: 4.5, score: 2.8, eligible: true },
      PIT_NOW: { E: 1.2, P10: -0.5, P90: 2.7, score: 0.9, eligible: true },
      UNDERCUT: { E: 1.7, P10: 0.1, P90: 3.3, score: 1.3, eligible: true, target: 'PIA' },
      OVERCUT: { E: null, P10: null, P90: null, score: null, eligible: false },
    },
    regulation_context: '',
  },
}

export function registerContext(api) {
  api('GET', `${BASE}/available-gps`, { gps: ['Bahrain'] })
  api('GET', `${BASE}/available-drivers`, { drivers: ['NOR', 'PIA'] })
  api('GET', `${BASE}/lap-range`, { min_lap: 1, max_lap: 57 })
  api('GET', `${BASE}/lap-state`, lapState)
}

export function registerPaceRange(api) {
  api('POST', `${BASE}/pace-range`, async (route) => {
    const { lap_start, lap_end } = route.request().postDataJSON()
    const predictions = pacePredictions.filter(({ lap }) => lap >= lap_start && lap <= lap_end)
    await route.fulfill({ json: { predictions } })
  })
}

export function registerTyreRange(api) {
  api('POST', `${BASE}/tire-range`, { predictions: tyrePredictions })
}

export function registerAgent(api, agent) {
  api('POST', `${BASE}/${agent}`, { agent, result: agentResults[agent] })
}
