import type { LayerId } from './layerRegistry'

const base: readonly LayerId[] = ['project.boundary', 'source.water', 'source.buildings', 'source.roads']
const development: readonly LayerId[] = [...base, 'generated.buildings', 'generated.roads', 'generated.facilities', 'run.existing_facilities']

export const MAP_MODES = [
  { id: 'source', label: 'Исходные', layers: [...base, 'source.landuse', 'source.facilities', 'source.constraints'] },
  { id: 'development', label: 'Застройка', layers: development },
  { id: 'zoning', label: 'Зоны', layers: [...base, 'generated.zones', 'generated.roads'] },
  { id: 'blocks', label: 'Кварталы', layers: [...base, 'generated.blocks', 'generated.parcels', 'generated.roads'] },
  { id: 'infrastructure', label: 'Инфраструктура', layers: [...development, 'generated.infrastructure_demand'] },
  { id: 'validation', label: 'Проверка', layers: [...development, 'validation.violations'] },
] as const satisfies readonly { id: string; label: string; layers: readonly LayerId[] }[]

export type MapMode = typeof MAP_MODES[number]['id']

export function activeMapMode(visibility: Readonly<Record<string, boolean>>): MapMode | null {
  const visible = Object.keys(visibility).filter(id => visibility[id])
  return MAP_MODES.find(mode =>
    visible.length === mode.layers.length && mode.layers.every(id => visibility[id])
  )?.id ?? null
}
