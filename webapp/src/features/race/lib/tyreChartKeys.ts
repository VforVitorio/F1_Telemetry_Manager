/** The five tyre-degradation views, in switcher order. */
export const TYRE_CHARTS = ['speed', 'fuelAdj', 'regVsAdj', 'rate', 'pct'] as const
export type TyreChartKey = (typeof TYRE_CHARTS)[number]
