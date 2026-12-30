const ACKNOWLEDGEMENT_KEY = 'f1sl.onboarded.v1'
let acknowledgedInMemory = false

export function hasAcknowledgedOnboarding() {
  try {
    return acknowledgedInMemory || localStorage.getItem(ACKNOWLEDGEMENT_KEY) === '1'
  } catch {
    return acknowledgedInMemory
  }
}

export function acknowledgeOnboarding() {
  try {
    localStorage.setItem(ACKNOWLEDGEMENT_KEY, '1')
  } catch {
    acknowledgedInMemory = true
  }
}
