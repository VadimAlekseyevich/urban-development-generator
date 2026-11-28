import type { LayerId } from './layerRegistry'
import type { LayerVisibilitySnapshot } from './layerVisibility'
import { LAYER_LABELS } from './layerTree'
import { printableProperty, type GeoJsonFeature } from './sourceLayers'

type LegendEntry = { layer: LayerId; label: string; color: string; shape?: 'line' | 'dot' | 'bar' | 'site' }

const entries: readonly LegendEntry[] = [
  { layer: 'project.boundary', label: 'Граница проекта', color: '#0f766e', shape: 'line' },
  { layer: 'source.buildings', label: 'Существующие здания', color: '#94a3b8' },
  { layer: 'source.roads', label: 'Существующие дороги', color: '#8795a3', shape: 'line' },
  { layer: 'source.water', label: 'Водоёмы', color: '#0ea5e9' },
  { layer: 'source.landuse', label: 'Землепользование', color: '#8aaf76' },
  { layer: 'source.constraints', label: 'Ограничения', color: '#dc2626', shape: 'site' },
  { layer: 'source.facilities', label: 'Исходная инфраструктура', color: '#475569', shape: 'dot' },
  { layer: 'generated.buildings', label: 'Новые точечные', color: '#f97316' },
  { layer: 'generated.buildings', label: 'Новые протяжённые', color: '#2563eb', shape: 'bar' },
  { layer: 'generated.buildings', label: 'Новые периметральные', color: '#7c3aed' },
  { layer: 'generated.buildings', label: 'Новые дворовые', color: '#0d9488' },
  { layer: 'generated.buildings', label: 'Новые общественные', color: '#dc2626' },
  { layer: 'generated.roads', label: 'Магистральные', color: '#34495e', shape: 'line' },
  { layer: 'generated.roads', label: 'Коллекторные', color: '#607d8b', shape: 'line' },
  { layer: 'generated.roads', label: 'Местные', color: '#94a6b2', shape: 'line' },
  { layer: 'generated.facilities', label: 'Медицина', color: '#dc2626', shape: 'dot' },
  { layer: 'generated.facilities', label: 'Образование · площадка', color: '#15803d', shape: 'site' },
  { layer: 'generated.facilities', label: 'Школьный корпус', color: '#166534' },
  { layer: 'run.existing_facilities', label: 'Учтённая инфраструктура', color: '#475569', shape: 'dot' },
  { layer: 'generated.zones', label: 'Жилая зона', color: '#ea580c' },
  { layer: 'generated.zones', label: 'Смешанная зона', color: '#7c3aed' },
  { layer: 'generated.zones', label: 'Общественная зона', color: '#2563eb' },
  { layer: 'generated.zones', label: 'Рекреационная зона', color: '#16a34a' },
  { layer: 'generated.blocks', label: 'Квартал с зоной', color: '#1d4ed8', shape: 'site' },
  { layer: 'generated.blocks', label: 'Частичное пересечение', color: '#d97706', shape: 'site' },
  { layer: 'generated.blocks', label: 'Неоднозначная зона', color: '#6d28d9', shape: 'site' },
  { layer: 'generated.blocks', label: 'Без зоны', color: '#b91c1c', shape: 'site' },
  { layer: 'generated.parcels', label: 'Участок с доступом', color: '#15803d', shape: 'site' },
  { layer: 'generated.parcels', label: 'Участок без доступа', color: '#dc2626', shape: 'site' },
  { layer: 'validation.violations', label: 'Критическое нарушение', color: '#dc2626', shape: 'site' },
  { layer: 'validation.violations', label: 'Некритическое нарушение', color: '#f59e0b', shape: 'site' },
]

export function MapLegend({ visibility }: { visibility: LayerVisibilitySnapshot }) {
  const visible = entries.filter(entry => visibility[entry.layer])
  return <details className="map-legend-fold map-legend-card" open>
    <summary>Условные обозначения</summary>
    <div className="map-result-legend">
      {visible.map(entry => <span key={entry.label}>
        <i className={'map-key map-key-' + (entry.shape ?? 'square')}
          style={{ color: entry.color, backgroundColor: entry.shape === 'site' ? 'transparent' : entry.color }} />
        {entry.label}
      </span>)}
      {visibility['generated.infrastructure_demand'] && <small>Спрос: от светлого к красному. Точная шкала — в панели инфраструктуры.</small>}
      {visibility['generated.demography'] && <small>Население: шкала в панели демографии.</small>}
      {visibility['analysis.suitability'] && <small>Пригодность: шкала в панели оценки территории.</small>}
      {!visible.length && <small>Нет видимых условных обозначений.</small>}
    </div>
  </details>
}

const translated: Record<string, string> = {
  point: 'Точечное', bar: 'Протяжённое', detached: 'Отдельное',
  perimeter: 'Периметральное', courtyard: 'Дворовое',
  residential: 'Жилое', mixed: 'Смешанное', public: 'Общественное', commercial: 'Коммерческое',
  arterial: 'Магистральная', collector: 'Коллекторная', local: 'Местная',
  education: 'Образование', healthcare: 'Медицина', recreation: 'Рекреация',
  'clinic.primary': 'Поликлиника', 'school.general': 'Школа · площадка',
  ASSOCIATED: 'Связан с зоной', NO_OVERLAP: 'Без зоны', PARTIAL_OVERLAP: 'Частичное пересечение',
  AMBIGUOUS_FULL_COVERAGE: 'Неоднозначная зона',
}

export function objectTitle(layer: LayerId, properties: Record<string, unknown>): string {
  if (layer === 'generated.buildings') return (translated[String(properties.archetype)] ?? 'Новое') + ' здание'
  if (layer === 'generated.facilities') return properties.campus_part === 'building'
    ? 'Школьный корпус'
    : translated[String(properties.infrastructure_type_code)] ?? 'Новый объект инфраструктуры'
  return LAYER_LABELS[layer]
}

const fields: readonly { key: string; label: string; unit?: string }[] = [
  { key: 'name', label: 'Название' }, { key: 'archetype', label: 'Тип' },
  { key: 'building_use', label: 'Назначение' }, { key: 'floors', label: 'Этажей' },
  { key: 'footprint_area_m2', label: 'Площадь здания', unit: 'м²' },
  { key: 'gfa_m2', label: 'Поэтажная площадь', unit: 'м²' },
  { key: 'school_building_area_m2', label: 'Площадь школьного корпуса', unit: 'м²' },
  { key: 'capacity', label: 'Вместимость' }, { key: 'area_m2', label: 'Площадь', unit: 'м²' },
  { key: 'road_class', label: 'Класс дороги' }, { key: 'length_m', label: 'Длина', unit: 'м' },
  { key: 'zone_class', label: 'Зона' }, { key: 'population', label: 'Жителей' },
  { key: 'jobs_estimate', label: 'Рабочих мест' }, { key: 'association_status', label: 'Связь с зоной' },
  { key: 'final_unmet_demand', label: 'Оставшийся спрос' },
  { key: 'severity', label: 'Критичность' }, { key: 'code', label: 'Код нарушения' },
]

export function MapObjectCard({ title, layer, feature, onClose }: {
  title: string; layer: LayerId; feature: GeoJsonFeature; onClose: () => void
}) {
  const properties = feature.properties
  const present = fields.filter(field => properties[field.key] !== null && properties[field.key] !== undefined)
  return <section className="map-object-card" aria-label="Выбранный объект">
    <div className="map-object-heading">
      <div><small>{LAYER_LABELS[layer]}</small><h3>{title}</h3></div>
      <button type="button" aria-label="Закрыть сведения об объекте" onClick={onClose}>×</button>
    </div>
    <dl>
      {present.slice(0, 6).map(field => {
        const value = properties[field.key]
        return <div key={field.key}><dt>{field.label}</dt><dd>{typeof value === 'number'
          ? new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 1 }).format(value)
          : translated[String(value)] ?? printableProperty(value)}{field.unit ? ' ' + field.unit : ''}</dd></div>
      })}
    </dl>
    {!present.length && <p>Подробные атрибуты доступны ниже.</p>}
    <details><summary>Все атрибуты</summary>
      <dl>{Object.entries(properties).filter(([, value]) => value !== null && value !== undefined).map(([key, value]) =>
        <div key={key}><dt>{key}</dt><dd>{printableProperty(value)}</dd></div>)}</dl>
    </details>
  </section>
}
