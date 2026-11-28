import {
  LAYER_REGISTRY,
  layerInstancesForContext,
  type LayerId,
  type LayerInstance,
  type LayerSelection,
  type LayerSourceKind,
} from './layerRegistry'
import type { LayerVisibilitySnapshot } from './layerVisibility'

export type LayerTreeGroupId = LayerSourceKind

export type LayerTreeNode = Readonly<{
  id: LayerId
  label: string
  instance: LayerInstance | null
  ownerCount: number
  visible: boolean
  sourceKind: LayerSourceKind
  ownerScope: string
  deliveryKind: string
}>

export type LayerTreeGroup = Readonly<{
  id: LayerTreeGroupId
  label: string
  nodes: readonly LayerTreeNode[]
}>

const GROUP_LABELS: Readonly<Record<LayerTreeGroupId, string>> = {
  analysis: 'Аналитические слои',
  source: 'Исходные данные',
  generated: 'Результат генерации',
  validation: 'Проверка',
}

export const LAYER_LABELS: Readonly<Record<LayerId, string>> = {
  'analysis.suitability': 'Пригодность территории',
  'project.boundary': 'Граница проекта',
  'source.landuse': 'Землепользование',
  'source.water': 'Водоёмы',
  'source.constraints': 'Ограничения',
  'source.facilities': 'Исходная инфраструктура',
  'source.buildings': 'Существующие здания',
  'source.roads': 'Существующие дороги',
  'generated.zones': 'Функциональные зоны',
  'generated.demography': 'Население',
  'generated.blocks': 'Кварталы',
  'generated.parcels': 'Участки',
  'generated.buildings': 'Новые здания',
  'generated.roads': 'Новые дороги',
  'run.existing_facilities': 'Учтённая инфраструктура',
  'generated.facilities': 'Новые объекты инфраструктуры',
  'generated.infrastructure_demand': 'Оставшийся спрос',
  'validation.violations': 'Нарушения',
}

export function layerOwnerCaption(instance: LayerInstance | null): string {
  if (!instance) return 'Нет выбранных данных'
  const owner = instance.owner
  if (owner.scope === 'project') return `проект ${owner.projectId?.slice(0, 8)}`
  if (owner.scope === 'dataset_version') {
    return `версия ${owner.datasetVersionId?.slice(0, 8)}`
  }
  if (owner.scope === 'run') return `запуск ${owner.runId?.slice(0, 8)}`
  return `расчёт ${owner.artifactId?.slice(0, 8)}`
}

export function buildLayerTree(
  selection: LayerSelection,
  visibility: LayerVisibilitySnapshot,
): readonly LayerTreeGroup[] {
  const instances = layerInstancesForContext(selection)
  const nodes = LAYER_REGISTRY.map((definition): LayerTreeNode => {
    const id = definition.id as LayerId
    const owners = instances.filter((instance) => instance.definition.id === id)
    return {
      id,
      label: LAYER_LABELS[id],
      instance: owners[0] ?? null,
      ownerCount: owners.length,
      visible: visibility[id],
      sourceKind: definition.sourceKind,
      ownerScope: definition.ownerScope,
      deliveryKind: definition.deliveryKind,
    }
  })
  const order: readonly LayerTreeGroupId[] = [
    'analysis',
    'source',
    'generated',
    'validation',
  ]
  return order.map((id) => ({
    id,
    label: GROUP_LABELS[id],
    nodes: nodes.filter((node) => node.sourceKind === id),
  }))
}
