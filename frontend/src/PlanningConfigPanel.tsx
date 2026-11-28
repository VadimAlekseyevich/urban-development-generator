const FIELDS = [
  { key: 'cell_size_m', label: 'Размер ячейки, м', initial: 10, min: 2, max: 100, step: 1 },
  { key: 'residential_percent', label: 'Жилая зона, %', initial: 60, min: 1, max: 100, step: 1 },
  { key: 'mixed_percent', label: 'Смешанная зона, %', initial: 20, min: 0, max: 99, step: 1 },
  { key: 'public_percent', label: 'Общественная зона, %', initial: 10, min: 0, max: 99, step: 1 },
  { key: 'recreation_percent', label: 'Рекреационная зона, %', initial: 10, min: 0, max: 99, step: 1 },
  { key: 'zoning_seeds', label: 'Опорные точки зонирования', initial: 16, min: 1, max: 128, step: 1 },
  { key: 'road_anchors', label: 'Лимит дорожных опорных точек', initial: 24, min: 3, max: 64, step: 1 },
  { key: 'max_block_area_m2', label: 'Предельная площадь квартала, м²', initial: 20000, min: 400, max: 100000, step: 100 },
  { key: 'floors', label: 'Этажность', initial: 4, min: 1, max: 16, step: 1 },
  { key: 'coverage_ratio', label: 'Доля пятна застройки (0–1)', initial: 0.25, min: 0.05, max: 0.6, step: 0.01 },
  { key: 'target_population', label: 'Целевое население, чел.', initial: 1000, min: 1, max: 1000000, step: 1 },
  { key: 'area_per_person_m2', label: 'Жилая площадь на человека, м²', initial: 30, min: 10, max: 100, step: 1 },
  { key: 'clinic_distance_m', label: 'Доступность клиники по сети, м', initial: 800, min: 100, max: 3000, step: 10 },
  { key: 'clinic_capacity', label: 'Вместимость клиники, чел.', initial: 1000, min: 50, max: 10000, step: 1 },
] as const

export type PlanningValues = Record<string, string>
export function recommendedRoadSettings(mode: 'EXPANSION' | 'FROM_SCRATCH'): PlanningValues {
  return mode === 'EXPANSION'
    ? { road_geometry_profile: 'street_gaps', road_network_utility: 'true' }
    : { road_geometry_profile: 'straight', road_network_utility: 'false' }
}

export const initialPlanningValues = (): PlanningValues => ({
  ...Object.fromEntries(FIELDS.map((field) => [field.key, String(field.initial)])),
  building_profile: 'point', infrastructure_profile: 'clinic',
  ...recommendedRoadSettings('EXPANSION'),
})

const BASIC = new Set<string>([
  'target_population', 'floors', 'coverage_ratio',
  'residential_percent', 'mixed_percent', 'public_percent', 'recreation_percent',
])

function zoneTotal(values: PlanningValues): number {
  return ['residential_percent', 'mixed_percent', 'public_percent', 'recreation_percent']
    .reduce((sum, key) => sum + Number(values[key]), 0)
}

export async function buildPlanningConfig(
  apiBase: string, values: PlanningValues, source: string,
): Promise<Record<string, unknown>> {
  const payload: Record<string, number | string | boolean> = {
    suitability_source: source,
    building_profile: values.building_profile ?? 'point',
    infrastructure_profile: values.infrastructure_profile ?? 'clinic',
    road_geometry_profile: values.road_geometry_profile ?? 'integrated',
    road_network_utility: values.road_network_utility === 'true',
  }
  for (const field of FIELDS) {
    const raw = values[field.key]
    const number = Number(raw)
    if (!raw.trim() || !Number.isFinite(number) || number < field.min ||
        number > field.max || (field.step === 1 && !Number.isInteger(number))) {
      throw new Error('Проверьте поле: ' + field.label)
    }
    payload[field.key] = number
  }
  if (zoneTotal(values) !== 100) {
    throw new Error('Сумма долей зон должна равняться 100%.')
  }
  const response = await fetch(apiBase.replace(/\/$/, '') + '/generation/planning-config', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  if (!response.ok) {
    throw new Error('HTTP ' + response.status + ': ' + (await response.text()).slice(0, 400))
  }
  const config: unknown = await response.json()
  if (!config || typeof config !== 'object' || !('schema_version' in config) ||
      config.schema_version !== 'canonical-stage-configs-v5') {
    throw new Error('Сервер вернул неизвестную конфигурацию.')
  }
  return config as Record<string, unknown>
}

type Props = {
  values: PlanningValues
  source: string
  disabled: boolean
  onChange: (values: PlanningValues) => void
  onSourceChange: (source: string) => void
}

export function PlanningConfigPanel({ values, source, disabled, onChange, onSourceChange }: Props) {
  const far = Number(values.floors) * Number(values.coverage_ratio)
  function fieldInput(field: typeof FIELDS[number]) {
    return <label key={field.key}>{field.label}
      <input type="number" min={field.min} max={field.max} step={field.step}
        value={values[field.key]} onChange={(event) =>
          onChange({ ...values, [field.key]: event.target.value })} />
    </label>
  }

  return (
    <fieldset className="run-inputs planning-config" disabled={disabled}>
      <legend>Параметры района</legend>
      <p className="helper-text">
        Модельные допущения, не градостроительные нормы. Рекреация без зданий.
        Контрольный профиль сохраняет прежние параметры.
      </p>
      <section className="planning-group">
        <h3>Застройка и население</h3>
        <div className="planning-grid">
          {['target_population', 'floors', 'coverage_ratio'].map((key) =>
            fieldInput(FIELDS.find((field) => field.key === key)!))}
          <div className="planning-readout"><span>Целевой FAR</span><strong>{Number.isFinite(far) ? far.toFixed(2) : '—'}</strong></div>
        </div>
      <label>Типы зданий
        <select aria-label="Типы зданий" value={values.building_profile ?? 'point'} onChange={(event) =>
          onChange({ ...values, building_profile: event.target.value })}>
          <option value="point">Точечные · 12 × 12 м</option>
          <option value="mixed">Смешанные · 12 × 12 и 24 × 12 м</option>
        </select>
      </label>
      </section>
      <section className="planning-group">
        <h3>Функциональные зоны</h3>
        <div className="planning-grid">
          {['residential_percent', 'mixed_percent', 'public_percent', 'recreation_percent'].map((key) =>
            fieldInput(FIELDS.find((field) => field.key === key)!))}
        </div>
        {zoneTotal(values) === 100 && ['residential_percent', 'mixed_percent', 'public_percent', 'recreation_percent'].every(key => Number(values[key]) >= 0) &&
          <div className="planning-zone-bar" aria-hidden="true">
            {['residential_percent', 'mixed_percent', 'public_percent', 'recreation_percent'].map((key, index) =>
              <span key={key} style={{ width: values[key] + '%', background: ['#ea580c', '#7c3aed', '#2563eb', '#16a34a'][index] }} />)}
          </div>}
        <p className={zoneTotal(values) === 100 ? 'planning-total' : 'form-error'}>
          Сумма зон: {zoneTotal(values)}% {zoneTotal(values) === 100 ? '· готово' : '· требуется 100%'}
        </p>
      </section>
      <section className="planning-group">
        <h3>Социальные объекты</h3>
      <label>Инфраструктура
        <select aria-label="Инфраструктура" value={values.infrastructure_profile ?? 'clinic'} onChange={(event) =>
          onChange({ ...values, infrastructure_profile: event.target.value })}>
          <option value="clinic">Поликлиника</option>
          <option value="clinic_school">Поликлиника и школа</option>
        </select>
      </label>
      {values.infrastructure_profile === 'clinic_school' && <p className="helper-text">
        Школа: модельные 200 мест, до 1000 м по сети, участок 1500–3000 м².
        При отсутствии допустимого участка спрос останется неудовлетворённым.
      </p>}
      </section>
      <section className="planning-group">
        <h3>Условия территории</h3>
      <label>Источник пригодности территории
        <select aria-label="Источник пригодности территории" value={source} onChange={(event) => onSourceChange(event.target.value)}>
          <option value="slope">Уклон (нужен готовый DEM)</option>
          <option value="landuse">Землепользование (нужен готовый landuse)</option>
        </select>
      </label>
      <p className="helper-text">
        {source === 'slope' ? 'Уклон оценивается от 0 до 30 градусов.'
          : 'Распознаются residential, grass, meadow, farmland; неизвестные классы не оцениваются.'}
      </p>
      </section>
      <section className="planning-group">
        <h3>Дорожная сеть</h3>
        <label>Геометрия дорог
          <select aria-label="Геометрия дорог" value={values.road_geometry_profile ?? 'integrated'}
            onChange={(event) => onChange({
              ...values, road_geometry_profile: event.target.value,
              road_network_utility: String(event.target.value === 'street_gaps'),
            })}>
            <option value="street_gaps">Приоритет существующих улиц — рекомендуемый эксперимент</option>
            <optgroup label="Предыдущие версии для сравнения">
            <option value="street_extend">Продолжение существующих улиц (эксперимент)</option>
            <option value="street_first">Приоритет существующих улиц (новый эксперимент)</option>
            <option value="integrated">С учётом существующих улиц (эксперимент)</option>
            <option value="balanced">Сбалансированная сеть (эксперимент)</option>
            <option value="straight">Прямые трассы с обходом препятствий</option>
            <option value="refined">Уточнение после построения графа (сравнение)</option>
            <option value="grid">Растровые трассы (контроль)</option>
            </optgroup>
          </select>
        </label>
        <p className="helper-text">{values.road_geometry_profile === 'street_gaps'
          ? 'Все последние улучшения: учёт готовых улиц, продолжение тупиков, закрытие разрывов и выпрямление. Оценка полезности включается при выборе этого режима. Качество на реальной территории ещё проверяется.'
          : values.road_geometry_profile === 'street_extend'
          ? 'При подключении новых дорог предпочтение отдаётся короткому продолжению существующего тупика, если направление и ограничения позволяют. Иначе применяется обычная маршрутизация.'
          : values.road_geometry_profile === 'street_first'
          ? 'При расширении города опорные точки с коротким доступом к существующей улице не требуют новой дороги. Проверяются ограничения и препятствия. Режим экспериментальный.'
          : 'Для расширения города учитываются существующие улицы. Для строительства с нуля рекомендуются прямые трассы. Предыдущие варианты сохранены.'}</p>
        <label className="run-input-option">
          <input type="checkbox" checked={values.road_network_utility === 'true'}
            onChange={event => onChange({ ...values, road_network_utility: String(event.target.checked) })} />
          Учитывать существующую сеть при оценке новых дорог (эксперимент)
        </label>
        <p className="helper-text">Для расширения города с ограничением избыточных связей. Дополнительная дорога не строится, если уже есть достаточно короткий маршрут по существующим улицам и базовым трассам. MST сохраняется.</p>
      </section>
      <details className="run-advanced">
        <summary>Дополнительные параметры алгоритмов</summary>
        <div className="planning-grid">{FIELDS.filter((field) => !BASIC.has(field.key)).map(fieldInput)}</div>
      </details>
    </fieldset>
  )
}
