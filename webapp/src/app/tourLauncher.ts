import { createContext } from 'react'

export const TourLauncherContext = createContext<((launcher: HTMLButtonElement) => void) | null>(
  null,
)
