import { resolveMapRunId } from './compareSelection'
import { useLayerVisibility } from './layerVisibility'
import { useRunViewport } from './useRunViewport'
import {
  useEffect,
  useMemo,
  useState,
  type ChangeEvent,
} from 'react'
import type {
  Map as MapLibreMap,
  MapMouseEvent,
} from 'maplibre-gl'

import {
  printableProperty,
  textProperty,
  numberProperty,
  type GeoJsonFeature,
  mapGeoJsonFeature,
  type MapRunSummary,
} from './sourceLayers'

const VIEWPORT_LIMIT = 1500
const BLOCK_FILL_ID = 'blocks-ui-fill'
const BLOCK_LINE_ID = 'blocks-ui-line'
const PARCEL_FILL_ID = 'parcels-ui-fill'
const PARCEL_LINE_ID = 'parcels-ui-line'

type FeatureKind = 'block' | 'parcel'

type SelectedFeature = {
  kind: FeatureKind
  feature: GeoJsonFeature
}

type BlockParcelsPanelProps = {
  apiBase: string
  map: MapLibreMap | null
  projectId: string | null
  pinnedRunId: string | null
  runs: readonly MapRunSummary[]
  onMapRunChange: (runId: string | null) => void
}

function formatRun(run: MapRunSummary): string {
  return (
    `${run.id.slice(0, 8)} · ${run.status} · ` +
    `${run.generated_block_count} blocks · ${run.generated_parcel_count} parcels`
  )
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as Record<string, unknown>
}

function booleanProperty(
  properties: Record<string, unknown>,
  key: string,
): boolean | null {
  const value = properties[key]
  return typeof value === 'boolean' ? value : null
}

function formatArea(areaM2: number | null): string {
  if (areaM2 === null) return '—'
  if (areaM2 >= 10_000) return `${(areaM2 / 10_000).toFixed(2)} ha`
  return `${areaM2.toFixed(0)} m²`
}

function formatLength(lengthM: number | null): string {
  if (lengthM === null) return '—'
  return `${lengthM.toFixed(1)} m`
}

function featureTitle(selected: SelectedFeature): string {
  const properties = selected.feature.properties
  return (
    textProperty(
      properties,
      selected.kind === 'block' ? 'block_key' : 'parcel_key',
    ) ?? `${selected.kind}: ${selected.feature.id}`
  )
}

function validationFlags(selected: SelectedFeature): string[] {
  const properties = selected.feature.properties
  const flags: string[] = []

  if (selected.kind === 'block') {
    const status = textProperty(properties, 'association_status')
    if (status && status !== 'ASSOCIATED') {
      flags.push(`Zone association: ${status}`)
    }
    const subdivision = asRecord(properties.subdivision)
    const skipReason = subdivision?.skip_reason
    if (typeof skipReason === 'string' && skipReason) {
      flags.push(`Subdivision: ${skipReason}`)
    }
  } else {
    if (booleanProperty(properties, 'has_frontage') === false) {
      flags.push('No persisted road frontage')
    }
    if (!textProperty(properties, 'zone_class')) {
      flags.push('No persisted zone association')
    }
  }

  return flags
}

export function BlockParcelsPanel({
  apiBase,
  map,
  projectId,
  pinnedRunId,
  runs,
  onMapRunChange,
}: BlockParcelsPanelProps) {
  const selectedRunId = resolveMapRunId(runs, pinnedRunId)
  const [blocksVisible, setBlocksVisible] = useLayerVisibility('generated.blocks')
  const [parcelsVisible, setParcelsVisible] = useLayerVisibility('generated.parcels')
  const [selected, setSelected] = useState<SelectedFeature | null>(null)

  const selectedRun = useMemo(
    () => runs.find((run) => run.id === selectedRunId) ?? null,
    [runs, selectedRunId],
  )

  const blocks = useRunViewport({
    apiBase, map, projectId, runId: selectedRunId, layer: 'generated.blocks',
    visible: blocksVisible, limit: VIEWPORT_LIMIT,
  })
  const parcels = useRunViewport({
    apiBase, map, projectId, runId: selectedRunId, layer: 'generated.parcels',
    visible: parcelsVisible, limit: VIEWPORT_LIMIT,
  })
  const { count: blockCount, truncated: blocksTruncated } = blocks
  const { count: parcelCount, truncated: parcelsTruncated } = parcels
  const error = [blocks, parcels].find(layer => layer.loadStatus === 'error')
  const loading = [blocks, parcels].some(layer => layer.loadStatus === 'loading')
  const loadStatus = error ? 'error' : loading ? 'loading' : selectedRunId ? 'ready' : 'idle'
  const loadMessage = error?.loadMessage ?? (loading
    ? 'Загружаю blocks/parcels для текущего viewport…'
    : !projectId ? 'Выберите контекст проекта.'
    : !selectedRunId ? 'Нет persisted block/parcel run.'
    : !blocksVisible && !parcelsVisible ? 'Blocks и parcels скрыты.'
    : `Viewport: blocks ${blockCount}, parcels ${parcelCount}.`)

  useEffect(() => setSelected(null), [map, projectId, selectedRunId])

  useEffect(() => {
    if (!map) return

    const handleClick = (event: MapMouseEvent): void => {
      const layerIds = [
        ...(parcelsVisible ? [PARCEL_FILL_ID, PARCEL_LINE_ID] : []),
        ...(blocksVisible ? [BLOCK_FILL_ID, BLOCK_LINE_ID] : []),
      ].filter((id) => map.getLayer(id))
      if (layerIds.length === 0) return

      const feature = map.queryRenderedFeatures(event.point, { layers: layerIds })[0]
      if (!feature) return
      const kind: FeatureKind = feature.layer.id.startsWith('parcels-ui')
        ? 'parcel'
        : 'block'
      setSelected({ kind, feature: mapGeoJsonFeature(feature, 'parcel_key', 'block_key') })
    }

    map.on('click', handleClick)
    return () => {
      map.off('click', handleClick)
    }
  }, [blocksVisible, map, parcelsVisible])

  function changeRun(event: ChangeEvent<HTMLSelectElement>): void {
    onMapRunChange(event.target.value || null)
  }

  const flags = selected ? validationFlags(selected) : []
  const properties = selected?.feature.properties ?? {}

  return (
    <section className="panel block-parcel-panel">
      <div className="section-heading section-heading-row">
        <div>
          <p className="section-kicker">S07 · Blocks & parcels</p>
          <h2>Urban fabric</h2>
        </div>
        <span className="badge">{runs.length} runs</span>
      </div>

      <label className="block-parcel-select">
        <span>Generated run</span>
        <select
          value={selectedRunId}
          onChange={changeRun}
          disabled={!projectId || runs.length === 0}
        >
          {!selectedRunId && <option value="">{pinnedRunId ? 'Нет результатов для выбранного запуска' : runs.length ? 'Выберите запуск для всей карты' : 'Нет запусков'}</option>}
          {runs.map((run) => (
            <option value={run.id} key={run.id}>
              {formatRun(run)}
            </option>
          ))}
        </select>
      </label>

      <div className="block-parcel-layer-list">
        <label className="block-parcel-layer-row">
          <input
            type="checkbox"
            checked={blocksVisible}
            onChange={(event) => setBlocksVisible(event.target.checked)}
          />
          <span className="swatch block-swatch" />
          <span>Generated blocks</span>
          <span className="layer-count">
            {blocksTruncated ? `${blockCount}+` : blockCount}
          </span>
        </label>
        <label className="block-parcel-layer-row">
          <input
            type="checkbox"
            checked={parcelsVisible}
            onChange={(event) => setParcelsVisible(event.target.checked)}
          />
          <span className="swatch parcel-swatch" />
          <span>Planning parcels</span>
          <span className="layer-count">
            {parcelsTruncated ? `${parcelCount}+` : parcelCount}
          </span>
        </label>
      </div>

      <div className="block-parcel-legend">
        <span><i className="legend-ok" /> associated/frontage</span>
        <span><i className="legend-warn" /> partial/ambiguous</span>
        <span><i className="legend-error" /> no overlap/frontage</span>
      </div>

      <div className={`load-state load-state-${loadStatus}`}>{loadMessage}</div>
      {(blocksTruncated || parcelsTruncated) && (
        <p className="warning-text">
          Block/parcel viewport достиг limit ({VIEWPORT_LIMIT}); приблизьте карту.
        </p>
      )}

      {selected ? (
        <div className="block-parcel-inspector">
          <div className="section-heading">
            <div>
              <p className="section-kicker">
                {selected.kind === 'block' ? 'Block inspector' : 'Parcel inspector'}
              </p>
              <h3>{featureTitle(selected)}</h3>
            </div>
          </div>

          <dl className="block-parcel-metrics">
            <div>
              <dt>Area</dt>
              <dd>{formatArea(numberProperty(properties, 'area_m2'))}</dd>
            </div>
            {selected.kind === 'parcel' && (
              <>
                <div>
                  <dt>Buildable</dt>
                  <dd>
                    {formatArea(numberProperty(properties, 'buildable_area_m2'))}
                  </dd>
                </div>
                <div>
                  <dt>Frontage</dt>
                  <dd>{formatLength(numberProperty(properties, 'frontage_m'))}</dd>
                </div>
                <div>
                  <dt>Buildable ratio</dt>
                  <dd>
                    {numberProperty(properties, 'buildable_ratio') === null
                      ? '—'
                      : `${(
                          (numberProperty(properties, 'buildable_ratio') ?? 0) * 100
                        ).toFixed(1)}%`}
                  </dd>
                </div>
              </>
            )}
            <div>
              <dt>Zone</dt>
              <dd>{textProperty(properties, 'zone_class') ?? '—'}</dd>
            </div>
            {selected.kind === 'block' && (
              <div>
                <dt>Association</dt>
                <dd>{textProperty(properties, 'association_status') ?? '—'}</dd>
              </div>
            )}
          </dl>

          <div className="block-parcel-flags">
            <strong>Validation flags</strong>
            {flags.length === 0 ? (
              <span className="flag flag-ok">No persisted flags</span>
            ) : (
              flags.map((flag) => (
                <span className="flag flag-warning" key={flag}>
                  {flag}
                </span>
              ))
            )}
          </div>

          <details className="block-parcel-details">
            <summary>Persisted properties</summary>
            <dl className="property-grid">
              {Object.entries(properties)
                .filter(([, value]) => value !== null && value !== undefined)
                .slice(0, 16)
                .map(([key, value]) => (
                  <div key={key}>
                    <dt>{key}</dt>
                    <dd>{printableProperty(value)}</dd>
                  </div>
                ))}
            </dl>
          </details>
        </div>
      ) : (
        <p className="helper-text">
          Кликните по generated block или planning parcel для metrics и validation flags.
        </p>
      )}

      {selectedRun && (
        <p className="helper-text">
          Run {selectedRun.id.slice(0, 8)} · {selectedRun.mode} ·{' '}
          {selectedRun.generated_block_count} blocks ·{' '}
          {selectedRun.generated_parcel_count} parcels persisted.
        </p>
      )}
    </section>
  )
}
