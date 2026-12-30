export const SESSION_QUERY = 'year=2023&gp=Monaco&session=R'
export const DASHBOARD_URL = `/dashboard?${SESSION_QUERY}`
export const SESSION_DRIVERS = '&drivers=VER,LEC'

const drivers = [
  { code: 'VER', name: 'Max Verstappen', color: '#3671C6' },
  { code: 'LEC', name: 'Charles Leclerc', color: '#E8002D' },
]

export function registerSessionOptions(api) {
  api('GET', '/api/v1/telemetry/gps', { gps: ['Monaco'] })
  api('GET', '/api/v1/telemetry/sessions', { sessions: ['R'] })
  api('GET', '/api/v1/telemetry/drivers', {
    drivers: drivers.map(({ code, name }) => ({ code, name })),
  })
}

// Compact synthetic timing and telemetry with distinct laps for the inspector.
const lapTimes = [
  ['VER', [77.32, 76.91, 77.65, 76.604, 77.22]],
  ['LEC', [76.32, 75.773, 76.06, 76.41, 76.11]],
].flatMap(([driver, times]) =>
  times.map((lapTime, index) => ({
    driver,
    lap_number: 20 + index,
    lap_time: lapTime,
    is_valid: true,
    is_personal_best: lapTime === Math.min(...times),
    compound: driver === 'VER' ? 'MEDIUM' : 'HARD',
  })),
)

// Monaco centerline sampled from the existing 2023 comparison fixture.
const track = [
  [4.07, -1.24],
  [3.24, -1.9],
  [2.21, -2.15],
  [1.49, -1.5],
  [0.65, -0.88],
  [-0.2, -0.28],
  [-1.08, 0.34],
  [-2.08, 0.62],
  [-2.55, -0.24],
  [-3.42, -0.64],
  [-4.48, -0.69],
  [-4.64, -0.02],
  [-4.76, 0.14],
  [-5.54, 0.18],
  [-4.98, 0.87],
  [-4.1, 1.38],
  [-3.02, 1.67],
  [-2.05, 1.4],
  [-1.05, 0.94],
  [-0.2, 0.3],
  [0.62, -0.27],
  [1.39, -0.99],
  [2.11, -1.67],
  [3.06, -1.49],
  [3.64, -0.7],
  [4.35, 0.18],
  [5.09, 0.82],
  [5.13, 1.86],
  [5.83, 1.44],
  [5.41, 0.5],
  [4.88, -0.34],
  [4.13, -1.19],
  [4.07, -1.24],
]

const baseSpeed = [
  254, 278, 156, 223, 190, 133, 171, 75, 120, 214, 281, 131, 197, 128, 178, 245, 270,
]
const throttle = [100, 100, 28, 95, 55, 39, 82, 20, 72, 100, 100, 39, 100, 23, 82, 100, 100]

function lapTelemetry(driver, lapNumber, speedOffset) {
  const lapTime = lapTimes.find(
    (lap) => lap.driver === driver && lap.lap_number === lapNumber,
  ).lap_time
  const speed = baseSpeed.map((sample) => sample + speedOffset)
  return {
    driver,
    lap_number: lapNumber,
    distance: speed.map((_, index) => index * 208),
    time: speed.map((_, index) => (index * lapTime) / (speed.length - 1)),
    speed,
    throttle,
    brake: throttle.map((sample) => Number(sample < 40)),
    rpm: speed.map((sample) => 7_000 + sample * 17),
    gear: speed.map((sample) => Math.round(sample / 34)),
    drs: speed.map((sample) => (sample > 245 ? 12 : 0)),
  }
}

const telemetries = {
  'LEC:21': lapTelemetry('LEC', 21, 0),
  'VER:23': lapTelemetry('VER', 23, 6),
  'VER:22': lapTelemetry('VER', 22, -9),
}

export function registerDashboard(api) {
  registerSessionOptions(api)
  api('GET', '/api/v1/telemetry/lap-times', async (route) => {
    // ECharts caches axis widths on its first paint, even across a theme change.
    await route
      .request()
      .frame()
      .evaluate(async () => {
        await document.fonts.load('12px "JetBrains Mono Variable"', '1:18 VER LEC')
      })
    await route.fulfill({ json: { lap_times: lapTimes } })
  })
  api('GET', '/api/v1/circuit-domination', {
    x: track.map(([x]) => x),
    y: track.map(([, y]) => y),
    colors: track.slice(1).map((_, index) => drivers[Math.floor(index / 4) % drivers.length].color),
    drivers: drivers.map(({ code, color }) => ({ driver: code, color })),
  })
  api('GET', '/api/v1/telemetry/lap-telemetry', async (route) => {
    const query = new URL(route.request().url()).searchParams
    const body = telemetries[`${query.get('driver')}:${query.get('lap_number')}`]
    await route.fulfill(body ? { json: body } : { status: 404 })
  })
}
