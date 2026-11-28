import type { Bounds, GeoJsonGeometry, Position } from './sourceLayers'

export const RYAZAN_AREA: Bounds = [39.50, 54.50, 39.95, 54.75]
export const DEFAULT_RYAZAN_AREA: Bounds = [39.640, 54.650, 39.653, 54.657]

export function rectangle(a: Position, b: Position): Bounds {
  return [Math.min(a[0], b[0]), Math.min(a[1], b[1]),
    Math.max(a[0], b[0]), Math.max(a[1], b[1])]
}

export function ryazanAreaError(bounds: Bounds): string | null {
  const [w, s, e, n] = bounds
  const [minW, minS, maxE, maxN] = RYAZAN_AREA
  if (!bounds.every(Number.isFinite) || w >= e || s >= n) return 'Выберите два разных угла участка.'
  if (w < minW || s < minS || e > maxE || n > maxN) return 'Участок должен находиться в окрестностях Рязани.'
  if (e - w > 0.05 || n - s > 0.03) return 'Выберите небольшой район, а не весь город.'
  return null
}

export function rectangleGeometry([w, s, e, n]: Bounds): GeoJsonGeometry {
  return { type: 'Polygon', coordinates: [[[w, s], [e, s], [e, n], [w, n], [w, s]]] }
}
