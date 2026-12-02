import { resolveMapRunId } from './compareSelection'
import { useLayerVisibility } from './layerVisibility'
import { useRunViewport } from './useRunViewport'
import { useEffect, useMemo, useState, type ChangeEvent } from 'react'
import type { Map as MapLibreMap } from 'maplibre-gl'

import type { MapRunSummary } from './sourceLayers'

const VIEWPORT_LIMIT = 1500
const GENERATED_FILL_ID = 'zoning-generated-fill'

const ZONE_LEGEND = [
  { value: 'residential', label: 'Residential', color: '#ea580c' },
  { value: 'mixed', label: 'Mixed', color: '#7c3aed' },
  { value: 'public', label: 'Public', color: '#2563eb' },
  { value: 'recreation', label: 'Recreation', color: '#16a34a' },
] as const

type ZoningPanelProps = {
  apiBase: string
  map: MapLibreMap | null
  projectId: string | null
  pinnedRunId: string | null
  runs: readonly MapRunSummary[]
  onMapRunChange: (runId: string | null) => void
}

function formatRun(run: MapRunSummary): string {
  return `${run.id.slice(0, 8)} · ${run.status} · ${run.zone_count} zones`
}

export function ZoningPanel({
  apiBase,
  map,
  projectId,
  pinnedRunId,
  runs,
  onMapRunChange,
}: ZoningPanelProps) {
  const selectedRunId = resolveMapRunId(runs, pinnedRunId)
  const [generatedVisible, setGeneratedVisible] = useLayerVisibility('generated.zones')
  const [generatedOpacity, setGeneratedOpacity] = useState(48)

  const selectedRun = useMemo(
    () => runs.find((run) => run.id === selectedRunId) ?? null,
    [runs, selectedRunId],
  )

  const { count: generatedCount, truncated: generatedTruncated, loadStatus, loadMessage } =
    useRunViewport({
      apiBase, map, projectId, runId: selectedRunId, layer: 'generated.zones',
      visible: generatedVisible, limit: VIEWPORT_LIMIT,
    })

  useEffect(() => {
    if (map?.getLayer(GENERATED_FILL_ID)) {
      map.setPaintProperty(GENERATED_FILL_ID, 'fill-opacity', generatedOpacity / 100)
    }
  }, [map, generatedOpacity])

  function changeRun(event: ChangeEvent<HTMLSelectElement>): void {
    onMapRunChange(event.target.value || null)
  }

  return (
    <section className="panel">
      <div className="section-heading section-heading-row">
        <div>
          <p className="section-kicker">S05 · Zoning</p>
          <h2>Functional zoning</h2>
        </div>
        <span className="badge">{runs.length} runs</span>
      </div>

      <label className="zoning-select">
        <span>Generated run</span>
        <select value={selectedRunId} onChange={changeRun} disabled={!projectId || runs.length === 0}>
          {!selectedRunId && <option value="">{pinnedRunId ? 'Нет результатов для выбранного запуска' : runs.length ? 'Выберите запуск для всей карты' : 'Нет запусков'}</option>}
          {runs.map((run) => (
            <option value={run.id} key={run.id}>
              {formatRun(run)}
            </option>
          ))}
        </select>
      </label>

      <div className="zoning-layer-list">
        <div className="zoning-layer-card">
          <label className="zoning-toggle">
            <input
              type="checkbox"
              checked={generatedVisible}
              onChange={(event) => setGeneratedVisible(event.target.checked)}
            />
            <span className="swatch zoning-generated-swatch" />
            <span>Generated zones</span>
            <span className="layer-count">
              {generatedTruncated ? `${generatedCount}+` : generatedCount}
            </span>
          </label>
          <label className="opacity-control">
            Generated opacity: {generatedOpacity}%
            <input
              type="range"
              min="0"
              max="100"
              value={generatedOpacity}
              onChange={(event) => setGeneratedOpacity(Number(event.target.value))}
            />
          </label>
        </div>
      </div>

      <div className="zoning-legend">
        {ZONE_LEGEND.map((zone) => (
          <span key={zone.value}>
            <i style={{ backgroundColor: zone.color }} />
            {zone.label}
          </span>
        ))}
      </div>

      <div className={`load-state load-state-${loadStatus}`}>{loadMessage}</div>
      {generatedTruncated && (
        <p className="warning-text">
          Zoning viewport достиг limit ({VIEWPORT_LIMIT}); приблизьте карту.
        </p>
      )}
      <p className="helper-text">
        Source landuse визуализируется единожды через canonical Layer tree; эта панель отвечает
        только за generated zones выбранного run.
      </p>
      {selectedRun && (
        <p className="helper-text">
          Run {selectedRun.id.slice(0, 8)} · {selectedRun.mode} · {selectedRun.zone_count} zones
          total.
        </p>
      )}
    </section>
  )
}
