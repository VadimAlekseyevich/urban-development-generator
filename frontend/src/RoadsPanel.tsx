import { resolveMapRunId } from './compareSelection'
import { useLayerVisibility } from './layerVisibility'
import { useRunViewport } from './useRunViewport'
import { useEffect, useMemo, useState, type ChangeEvent } from 'react'
import type { Map as MapLibreMap } from 'maplibre-gl'

import type { MapRunSummary } from './sourceLayers'

const VIEWPORT_LIMIT = 1500

const ROAD_LEGEND = [
  { value: 'arterial', label: 'Arterial', color: '#34495e' },
  { value: 'collector', label: 'Collector', color: '#607d8b' },
  { value: 'local', label: 'Local', color: '#94a6b2' },
] as const


type RoadGraphDiagnostics = {
  run_id: string
  edge_count: number
  road_count: number
  node_count: number
  component_count: number
  dead_end_node_count: number
  dead_end_ratio: number
  total_length_m: number
  class_counts: Record<string, number>
  origin_counts: Record<string, number>
}

type RoadsPanelProps = {
  apiBase: string
  map: MapLibreMap | null
  projectId: string | null
  pinnedRunId: string | null
  runs: readonly MapRunSummary[]
  onMapRunChange: (runId: string | null) => void
}

function formatRun(run: MapRunSummary): string {
  return `${run.id.slice(0, 8)} · ${run.status} · ${run.generated_road_count} edges`
}

function formatDistance(lengthM: number): string {
  if (lengthM >= 1000) return `${(lengthM / 1000).toFixed(2)} km`
  return `${lengthM.toFixed(0)} m`
}

export function RoadsPanel({
  apiBase,
  map,
  projectId,
  pinnedRunId,
  runs,
  onMapRunChange,
}: RoadsPanelProps) {
  const selectedRunId = resolveMapRunId(runs, pinnedRunId)
  const [generatedVisible, setGeneratedVisible] = useLayerVisibility('generated.roads')
  const [diagnostics, setDiagnostics] = useState<RoadGraphDiagnostics | null>(null)

  const selectedRun = useMemo(
    () => runs.find((run) => run.id === selectedRunId) ?? null,
    [runs, selectedRunId],
  )

  const { count: generatedCount, truncated: generatedTruncated, loadStatus, loadMessage } =
    useRunViewport({
      apiBase, map, projectId, runId: selectedRunId, layer: 'generated.roads',
      visible: generatedVisible, limit: VIEWPORT_LIMIT,
    })
  const [diagnosticsError, setDiagnosticsError] = useState<string | null>(null)

  useEffect(() => {
    setDiagnostics(null)
    setDiagnosticsError(null)
    if (!projectId || !selectedRunId) return

    const controller = new AbortController()
    const url =
      `${apiBase}/projects/${encodeURIComponent(projectId)}` +
      `/road-runs/${encodeURIComponent(selectedRunId)}/diagnostics`
    void fetch(url, { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error(`road diagnostics: HTTP ${response.status} ${await response.text()}`)
        }
        return (await response.json()) as RoadGraphDiagnostics
      })
      .then((nextDiagnostics) => {
        if (!controller.signal.aborted) setDiagnostics(nextDiagnostics)
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return
        setDiagnosticsError(error instanceof Error ? error.message : String(error))
      })

    return () => controller.abort()
  }, [apiBase, projectId, selectedRunId])

  function changeRun(event: ChangeEvent<HTMLSelectElement>): void {
    onMapRunChange(event.target.value || null)
  }

  return (
    <section className="panel roads-panel">
      <div className="section-heading section-heading-row">
        <div>
          <p className="section-kicker">S06 · Roads</p>
          <h2>Road network</h2>
        </div>
        <span className="badge">{runs.length} runs</span>
      </div>

      <label className="roads-select">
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

      <div className="roads-layer-list">
        <label className="roads-layer-row">
          <input
            type="checkbox"
            checked={generatedVisible}
            onChange={(event) => setGeneratedVisible(event.target.checked)}
          />
          <span className="swatch roads-generated-swatch" />
          <span>Generated delta</span>
          <span className="layer-count">
            {generatedTruncated ? `${generatedCount}+` : generatedCount}
          </span>
        </label>
      </div>

      <div className="roads-legend">
        {ROAD_LEGEND.map((roadClass) => (
          <span key={roadClass.value}>
            <i style={{ backgroundColor: roadClass.color }} />
            {roadClass.label}
          </span>
        ))}
      </div>

      {diagnostics && (
        <div className="roads-diagnostics" aria-label="Road graph diagnostics">
          <div>
            <span>Edges</span>
            <strong>{diagnostics.edge_count}</strong>
          </div>
          <div>
            <span>Logical roads</span>
            <strong>{diagnostics.road_count}</strong>
          </div>
          <div>
            <span>Nodes</span>
            <strong>{diagnostics.node_count}</strong>
          </div>
          <div>
            <span>Components</span>
            <strong>{diagnostics.component_count}</strong>
          </div>
          <div>
            <span>Dead ends</span>
            <strong>
              {diagnostics.dead_end_node_count} ({(diagnostics.dead_end_ratio * 100).toFixed(1)}%)
            </strong>
          </div>
          <div>
            <span>Generated length</span>
            <strong>{formatDistance(diagnostics.total_length_m)}</strong>
          </div>
        </div>
      )}

      {diagnostics && Object.keys(diagnostics.class_counts).length > 0 && (
        <p className="helper-text roads-class-summary">
          Classes:{' '}
          {Object.entries(diagnostics.class_counts)
            .map(([roadClass, count]) => `${roadClass} ${count}`)
            .join(' · ')}
        </p>
      )}

      <div className={`load-state load-state-${diagnosticsError ? 'error' : loadStatus}`}>{diagnosticsError ?? loadMessage}</div>
      {generatedTruncated && (
        <p className="warning-text">
          Roads viewport достиг limit ({VIEWPORT_LIMIT}); приблизьте карту.
        </p>
      )}
      <p className="helper-text">
        Immutable source roads визуализируются единожды через canonical Layer tree; эта панель
        отвечает за generated road delta выбранного GenerationRun.
      </p>
      {selectedRun && (
        <p className="helper-text">
          Run {selectedRun.id.slice(0, 8)} · {selectedRun.mode} ·{' '}
          {selectedRun.generated_road_count} persisted edges total.
        </p>
      )}
    </section>
  )
}
