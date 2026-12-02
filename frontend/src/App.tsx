import {
  useCallback,
  useMemo,
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type FormEvent,
} from 'react'
import maplibregl, {
  type GeoJSONSource,
  type Map as MapLibreMap,
  type MapMouseEvent,
} from 'maplibre-gl'

import { BlockParcelsPanel } from './BlockParcelsPanel'
import { ComparePanel } from './ComparePanel'
import { BuildingsPanel } from './BuildingsPanel'
import { DemographyPanel } from './DemographyPanel'
import { InfrastructurePanel } from './InfrastructurePanel'
import { LayerTree } from './LayerTree'
import { LocalDemoPanel } from './LocalDemoPanel'
import { DEFAULT_RYAZAN_AREA, rectangle, rectangleGeometry, ryazanAreaError } from './territorySelection'
import { MetricsDashboard } from './MetricsDashboard'
import { RoadsPanel } from './RoadsPanel'
import { ProjectPanel } from './ProjectPanel'
import { ProjectBoundaryPanel } from './ProjectBoundaryPanel'
import { RunsPanel } from './RunsPanel'
import { fetchRunDetail } from './runApi'
import { SuitabilityPanel } from './SuitabilityPanel'
import { UploadPanel } from './UploadPanel'
import type { DatasetVersionInfo } from './uploadApi'
import { WorkspaceTabs } from './WorkspaceTabs'
import {
  readWorkspaceSelection,
  readWorkspaceView,
  selectDatasetVersion,
  selectMapRun,
  selectProject,
  workspaceSearch,
  type WorkspaceSelection,
  type WorkspaceView,
} from './workspaceContext'
import { ViolationsPanel } from './ViolationsPanel'
import { ZoningPanel } from './ZoningPanel'
import {
  EMPTY_FEATURE_COLLECTION,
  SOURCE_LAYER_API_NAMES,
  featureCollectionBounds,
  featureCollectionOf,
  featureTitle,
  geometryBounds,
  isUuid,
  mergeBounds,
  printableProperty,
  type Bounds,
  type GeoJsonFeature,
  type GeoJsonFeatureCollection,
  type MapRunSummary,
  type Position,
  type ProjectBoundaryResponse,
  type SourceLayerApiName,
  type SourceLayerKey,
  mapViewportBounds,
  mapGeoJsonFeature,
} from './sourceLayers'
import {
  LAYER_REGISTRY,
  catalogReadUrl,
  layerDefinition,
  layerInstancesForContext,
  fetchVectorViewport,
  type LayerId,
} from './layerRegistry'
import { SOURCE_MAP_LEGEND } from './layerStyles'
import { installCatalogGeoJson, layerStyleIds } from './mapLayerAdapter'
import { showDevelopmentLayers, showMapMode, useLayerVisibilitySnapshot } from './layerVisibility'
import { MAP_MODES, activeMapMode } from './mapModes'
import { LAYER_LABELS } from './layerTree'
import { MapLegend, MapObjectCard, objectTitle } from './MapPresentation'
import { recordDiagnostic } from './diagnostics'

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000/api/v1'
const VIEWPORT_LIMIT = 1500

const SOURCE_LAYER_IDS: Record<SourceLayerKey, LayerId> = Object.fromEntries(
  SOURCE_MAP_LEGEND.map(({ key, layerId }) => [key, layerId]),
) as Record<SourceLayerKey, LayerId>
const SOURCE_IDS: Record<SourceLayerKey, string> = Object.fromEntries(
  SOURCE_MAP_LEGEND.map(({ key, layerId }) => [key, layerDefinition(layerId).sourceId]),
) as Record<SourceLayerKey, string>
const MAP_LAYER_IDS: Record<SourceLayerKey, readonly string[]> = Object.fromEntries(
  SOURCE_MAP_LEGEND.map(({ key, layerId }) => [key, layerStyleIds(layerId)]),
) as Record<SourceLayerKey, readonly string[]>
const MAP_LAYER_TO_SOURCE: Record<string, SourceLayerKey> = Object.fromEntries(
  SOURCE_MAP_LEGEND.flatMap(({ key, layerId }) =>
    layerStyleIds(layerId).map((id) => [id, key]),
  ),
) as Record<string, SourceLayerKey>
const MAP_PICK_LAYERS: Record<string, LayerId> = Object.fromEntries(
  LAYER_REGISTRY.filter(layer => layer.geometryKind !== 'raster').flatMap(layer =>
    layerStyleIds(layer.id as LayerId).map(id => [id, layer.id as LayerId]),
  ),
)
const PICK_SOURCE = 'workspace-selected-feature'
const PICK_LAYERS = ['workspace-selection-line', 'workspace-selection-point']
type ApiStatus = 'checking' | 'online' | 'offline'
type LoadStatus = 'idle' | 'loading' | 'ready' | 'error'
type SourceContext = { projectId: string; datasetVersionId: string | null; sourceVersions?: Partial<Record<LayerId, string[]>> }
type SelectedFeature = { layer: LayerId; feature: GeoJsonFeature; title: string }
type LayerStat = { count: number; truncated: boolean; error: string | null }
type LayerStats = Record<SourceLayerApiName, LayerStat>

const EMPTY_STATS: LayerStats = {
  roads: { count: 0, truncated: false, error: null },
  buildings: { count: 0, truncated: false, error: null },
  water: { count: 0, truncated: false, error: null },
  landuse: { count: 0, truncated: false, error: null },
  facilities: { count: 0, truncated: false, error: null },
  constraints: { count: 0, truncated: false, error: null },
}

function initialParam(name: string): string {
  return new URLSearchParams(window.location.search).get(name) ?? ''
}

function setSourceData(
  map: MapLibreMap,
  layer: SourceLayerKey,
  data: GeoJsonFeatureCollection,
): void {
  const source = map.getSource(SOURCE_IDS[layer]) as GeoJSONSource | undefined
  source?.setData(data)
}

function fitMap(map: MapLibreMap, bounds: Bounds): void {
  const [west, south, east, north] = bounds
  if (west === east && south === north) {
    map.easeTo({ center: [west, south], zoom: 16 })
    return
  }
  map.fitBounds(
    [
      [west, south],
      [east, north],
    ],
    { padding: 56, maxZoom: 16, duration: 450 },
  )
}

function addSourceLayers(map: MapLibreMap): void {
  for (const { layerId } of SOURCE_MAP_LEGEND) installCatalogGeoJson(map, layerId)
}

function App() {
  const mapContainer = useRef<HTMLDivElement | null>(null)
  const mapRef = useRef<MapLibreMap | null>(null)
  const baseLayersRef = useRef<{ id: string; visibility: 'visible' | 'none' }[]>([])
  const workspaceScroll = useRef<HTMLDivElement | null>(null)
  const viewportAbortRef = useRef<AbortController | null>(null)
  const boundaryAbortRef = useRef<AbortController | null>(null)
  const boundaryRef = useRef<ProjectBoundaryResponse | null>(null)
  const collectionsRef = useRef<Record<SourceLayerApiName, GeoJsonFeatureCollection>>({
    roads: EMPTY_FEATURE_COLLECTION,
    buildings: EMPTY_FEATURE_COLLECTION,
    water: EMPTY_FEATURE_COLLECTION,
    landuse: EMPTY_FEATURE_COLLECTION,
    facilities: EMPTY_FEATURE_COLLECTION,
    constraints: EMPTY_FEATURE_COLLECTION,
  })

  const initialProjectId = initialParam('project_id')
  const initialVersionId = initialParam('dataset_version_id')
  const initialSuitabilityArtifactId = initialParam('suitability_artifact_id')
  const [projectId, setProjectId] = useState(initialProjectId)
  const [datasetVersionId, setDatasetVersionId] = useState(initialVersionId)
  const [selection, setSelection] = useState<WorkspaceSelection>(() =>
    readWorkspaceSelection(window.location.search),
  )
  const [view, setView] = useState<WorkspaceView>(() =>
    readWorkspaceView(window.location.search),
  )
  useEffect(() => { workspaceScroll.current?.scrollTo(0, 0) }, [view])
  const [previewInputs, setPreviewInputs] = useState<{ projectId: string; versions: DatasetVersionInfo[] } | null>(null)
  const [showInputs, setShowInputs] = useState(true)
  const handleInputsChange = useCallback((owner: string, versions: DatasetVersionInfo[]) => {
    setPreviewInputs({ projectId: owner, versions })
  }, [])
  const [runInputs, setRunInputs] = useState<{
    projectId: string; runId: string; versions: Partial<Record<LayerId, string[]>>; error?: string
  } | null>(null)
  useEffect(() => {
    const { projectId, runId } = selection
    if (!projectId || !runId) return
    const controller = new AbortController()
    void fetchRunDetail(API_BASE, projectId, runId, controller.signal).then(result => {
      if (controller.signal.aborted) return
      if (result.project_id !== projectId || result.id !== runId || !result.source_versions) {
        throw new Error('Не удалось получить исходные данные сохранённого запуска.')
      }
      const versions: Partial<Record<LayerId, string[]>> = {}
      for (const layer of SOURCE_LAYER_API_NAMES) {
        const ids = result.source_versions[layer]
        if (ids?.length) versions[SOURCE_LAYER_IDS[layer]] = ids
      }
      setRunInputs({ projectId, runId, versions })
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setRunInputs({
        projectId, runId, versions: {},
        error: error instanceof Error ? error.message : String(error),
      })
    })
    return () => controller.abort()
  }, [selection.projectId, selection.runId])
  const pinnedInputs = runInputs?.projectId === selection.projectId &&
    runInputs?.runId === selection.runId ? runInputs : null
  const sourceVersions = useMemo(() => {
    if (selection.runId) return pinnedInputs?.versions ?? {}
    if ((!showInputs && view !== 'generation') || previewInputs?.projectId !== selection.projectId ||
        !previewInputs?.versions.length) return undefined
    const grouped: Partial<Record<LayerId, string[]>> = {}
    for (const version of previewInputs.versions) {
      const layer = SOURCE_LAYER_API_NAMES.find((key) => key === version.dataset_kind)
      if (layer) (grouped[SOURCE_LAYER_IDS[layer]] ??= []).push(version.id)
    }
    return grouped
  }, [showInputs, view, previewInputs, selection.projectId, selection.runId, pinnedInputs])
  const context = useMemo<SourceContext | null>(() =>
    selection.projectId && (selection.datasetVersionId || sourceVersions)
      ? { projectId: selection.projectId, datasetVersionId: selection.datasetVersionId, sourceVersions }
      : null,
    [selection.projectId, selection.datasetVersionId, sourceVersions],
  )
  const mapRunId = selection.runId
  const [mapRunCatalog, setMapRunCatalog] = useState<{
    projectId: string; runs: MapRunSummary[]; error?: string
  } | null>(null)
  const projectMapRuns = mapRunCatalog?.projectId === selection.projectId ? mapRunCatalog : null
  useEffect(() => {
    const { projectId } = selection
    if (!projectId) return
    const controller = new AbortController()
    void fetch(`${API_BASE}/projects/${encodeURIComponent(projectId)}/map-runs`,
      { signal: controller.signal }).then(async (response) => {
      if (!response.ok) throw new Error(`HTTP ${response.status}: ${await response.text()}`)
      const runs: MapRunSummary[] = await response.json()
      if (!controller.signal.aborted) setMapRunCatalog({ projectId, runs })
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setMapRunCatalog({
        projectId, runs: [], error: error instanceof Error ? error.message : String(error),
      })
    })
    return () => controller.abort()
  }, [selection.projectId, mapRunId])
  // Do not implicitly mix historical runs when opening an unpinned project.
  useEffect(() => {
    if (!mapRunId) showMapMode('source')
    else showDevelopmentLayers()
  }, [selection.projectId, mapRunId])
  const [demoInputs, setDemoInputs] = useState<{ projectId: string; ids: string[] } | null>(null)
  const [contextError, setContextError] = useState<string | null>(null)
  const [apiStatus, setApiStatus] = useState<ApiStatus>('checking')
  const [mapReady, setMapReady] = useState(false)
  const [baseMapOverride, setBaseMapOverride] = useState<boolean | null>(null)
  const [baseMapAvailable, setBaseMapAvailable] = useState(true)
  const showBaseMap = baseMapAvailable && (baseMapOverride ?? !mapRunId)
  const [demoBounds, setDemoBounds] = useState<Bounds>(DEFAULT_RYAZAN_AREA)
  const [drawing, setDrawing] = useState(false)
  const [showDemoArea, setShowDemoArea] = useState(false)
  const [firstCorner, setFirstCorner] = useState<Position | null>(null)
  const [drawError, setDrawError] = useState<string | null>(null)
  const drawingRef = useRef(false)
  const [loadStatus, setLoadStatus] = useState<LoadStatus>('idle')
  const [loadMessage, setLoadMessage] = useState('Укажите Project ID и DatasetVersion ID.')
  const visibility = useLayerVisibilitySnapshot()
  const [layerStats, setLayerStats] = useState<LayerStats>(EMPTY_STATS)
  const [boundaryAvailable, setBoundaryAvailable] = useState(false)
  const [boundaryRevision, setBoundaryRevision] = useState(0)
  const [selected, setSelected] = useState<SelectedFeature | null>(null)
  const [suitabilityArtifactId, setSuitabilityArtifactId] = useState<string | null>(
    isUuid(initialSuitabilityArtifactId) ? initialSuitabilityArtifactId : null,
  )

  useEffect(() => {
    void fetch(`${API_BASE}/health/live`)
      .then((response) => {
        if (!response.ok) throw new Error('API unavailable')
        setApiStatus('online')
      })
      .catch(() => setApiStatus('offline'))
  }, [])

  useEffect(() => {
    if (!mapContainer.current) return

    const map = new maplibregl.Map({
      container: mapContainer.current,
      style: 'https://demotiles.maplibre.org/style.json',
      center: [37.6176, 55.7558],
      zoom: 9,
      renderWorldCopies: false,
      // Do not use full-world maxBounds here. A 360-degree longitude span can make
      // MapLibre's projection matrix singular during resize (maplibre-gl-js#6148).
    })
    mapRef.current = map
    map.addControl(new maplibregl.NavigationControl(), 'top-right')
    map.addControl(new maplibregl.ScaleControl({ unit: 'metric' }), 'bottom-right')

    // The local GIS layers must not depend on the public overview style.
    // Bound startup even when the network hangs, and preserve the ordinary
    // external overview when it is available.
    let initialized = false
    let fallback = false
    const useLocalStyle = (reason: unknown) => {
      if (initialized || fallback) return
      fallback = true
      setBaseMapAvailable(false)
      recordDiagnostic('map.basemap', 'Обзорная подложка недоступна; используется локальный план.', reason, 'info')
      map.setStyle({ version: 8, sources: {}, layers: [] }, { diff: false })
    }
    const startupTimeout = window.setTimeout(() => useLocalStyle('Таймаут загрузки подложки'), 4000)
    map.on('error', event => {
      if (!initialized && !fallback) useLocalStyle(event.error)
      else if (fallback || !baseLayersRef.current.length) {
        recordDiagnostic('map.runtime', 'Ошибка карты', event.error)
      }
    })

    map.once('load', () => {
      initialized = true
      window.clearTimeout(startupTimeout)
      baseLayersRef.current = (map.getStyle().layers ?? []).map(layer => ({
        id: layer.id,
        visibility: map.getLayoutProperty(layer.id, 'visibility') === 'none' ? 'none' : 'visible',
      }))
      map.addLayer({ id: 'workspace-neutral-background', type: 'background',
        paint: { 'background-color': '#f5f6f3' } }, baseLayersRef.current[0]?.id)
      addSourceLayers(map)
      map.addSource(PICK_SOURCE, { type: 'geojson', data: EMPTY_FEATURE_COLLECTION })
      map.addLayer({ id: PICK_LAYERS[0], type: 'line', source: PICK_SOURCE,
        filter: ['!=', ['geometry-type'], 'Point'],
        paint: { 'line-color': '#0f766e', 'line-width': 3, 'line-opacity': 0.95 } })
      map.addLayer({ id: PICK_LAYERS[1], type: 'circle', source: PICK_SOURCE,
        filter: ['==', ['geometry-type'], 'Point'],
        paint: { 'circle-color': '#0f766e', 'circle-radius': 10, 'circle-stroke-color': '#ffffff', 'circle-stroke-width': 2 } })
      map.addSource('demo-area-draft', { type: 'geojson', data: EMPTY_FEATURE_COLLECTION })
      map.addLayer({
        id: 'demo-area-fill', source: 'demo-area-draft', type: 'fill',
        paint: { 'fill-color': '#2563eb', 'fill-opacity': 0.15 },
      })
      map.addLayer({
        id: 'demo-area-line', source: 'demo-area-draft', type: 'line',
        paint: { 'line-color': '#2563eb', 'line-width': 3, 'line-dasharray': [2, 2] },
      })
      setMapReady(true)
    })

    map.on('click', (event) => {
      if (drawingRef.current) return
      const layers = Object.keys(MAP_PICK_LAYERS).filter((id) => map.getLayer(id))
      const feature = map.queryRenderedFeatures(event.point, { layers })[0]
      if (!feature) {
        setSelected(null)
        return
      }
      const layer = MAP_PICK_LAYERS[feature.layer.id]
      if (layer) {
        const mapped = mapGeoJsonFeature(feature, 'source_feature_id', 'name')
        const source = MAP_LAYER_TO_SOURCE[feature.layer.id]
        setSelected({ layer, feature: mapped,
          title: source ? featureTitle(source, mapped) : objectTitle(layer, mapped.properties) })
      }
    })

    map.on('mousemove', (event) => {
      if (drawingRef.current) {
        map.getCanvas().style.cursor = 'crosshair'
        return
      }
      const layers = Object.keys(MAP_PICK_LAYERS).filter((id) => map.getLayer(id))
      const hasHit = map.queryRenderedFeatures(event.point, { layers }).length > 0
      map.getCanvas().style.cursor = hasHit ? 'pointer' : ''
    })

    return () => {
      window.clearTimeout(startupTimeout)
      viewportAbortRef.current?.abort()
      boundaryAbortRef.current?.abort()
      map.remove()
      mapRef.current = null
    }
  }, [])

  useEffect(() => {
    const map = mapRef.current
    if (!map || !mapReady) return
    for (const config of SOURCE_MAP_LEGEND) {
      for (const layerId of MAP_LAYER_IDS[config.key]) {
        if (!map.getLayer(layerId)) continue
        map.setLayoutProperty(
          layerId,
          'visibility',
          visibility[config.layerId] ? 'visible' : 'none',
        )
      }
    }
  }, [mapReady, visibility])

  useEffect(() => {
    const map = mapRef.current
    if (!map || !mapReady) return
    viewportAbortRef.current?.abort()
    for (const layer of SOURCE_LAYER_API_NAMES) {
      collectionsRef.current[layer] = EMPTY_FEATURE_COLLECTION
      setSourceData(map, layer, EMPTY_FEATURE_COLLECTION)
    }
    setLayerStats(EMPTY_STATS)
    if (!context) {
      setLoadStatus('idle')
      setLoadMessage('Выберите DatasetVersion для просмотра исходных слоёв.')
    }
  }, [context, mapReady])

  useEffect(() => {
    const map = mapRef.current
    if (!map || !mapReady) return
    for (const layer of baseLayersRef.current) {
      if (map.getLayer(layer.id)) map.setLayoutProperty(layer.id, 'visibility',
        showBaseMap ? layer.visibility : 'none')
    }
  }, [mapReady, showBaseMap])

  useEffect(() => { setSelected(null) }, [selection.projectId, mapRunId, context])

  useEffect(() => {
    if (selected && !visibility[selected.layer]) setSelected(null)
    const map = mapRef.current
    if (!map || !mapReady) return
    const source = map.getSource(PICK_SOURCE) as GeoJSONSource | undefined
    source?.setData(selected && visibility[selected.layer]
      ? featureCollectionOf(selected.feature) : EMPTY_FEATURE_COLLECTION)
    if (selected) for (const id of PICK_LAYERS) if (map.getLayer(id)) map.moveLayer(id)
  }, [mapReady, selected, visibility])

  const loadViewport = useCallback(async () => {
    const map = mapRef.current
    if (!map || !mapReady || !context) return

    viewportAbortRef.current?.abort()
    const controller = new AbortController()
    viewportAbortRef.current = controller

    const bounds = mapViewportBounds(map)
    const catalog = layerInstancesForContext({
      projectId: context.projectId, datasetVersionId: context.datasetVersionId,
      sourceVersions: context.sourceVersions,
    })
    const requested = SOURCE_LAYER_API_NAMES.filter((layer) => visibility[SOURCE_LAYER_IDS[layer]] &&
      catalog.some((item) => item.definition.id === SOURCE_LAYER_IDS[layer]))
    if (requested.length === 0) {
      setLoadStatus('ready')
      setLoadMessage('Все source layers скрыты.')
      return
    }

    setLoadStatus('loading')
    setLoadMessage(`Загружаю ${requested.length} слоёв для текущего viewport…`)

    const results = await Promise.allSettled(
      requested.map(async (layer) => {
        const entries = catalog.filter((item) => item.definition.id === SOURCE_LAYER_IDS[layer])
        const parts = await Promise.all(entries.map((entry) =>
          fetchVectorViewport(API_BASE, entry, bounds, VIEWPORT_LIMIT, controller.signal),
        ))
        const features = parts.flatMap((part) => part.features)
        return { features: features.slice(0, VIEWPORT_LIMIT),
          truncated: features.length > VIEWPORT_LIMIT || parts.some((part) => part.truncated) }
      }),
    )
    if (controller.signal.aborted) return

    const updates: Partial<LayerStats> = {}
    let failures = 0
    let total = 0

    results.forEach((result, index) => {
      const layer = requested[index]
      if (result.status === 'rejected') {
        failures += 1
        updates[layer] = {
          count: 0,
          truncated: false,
          error: result.reason instanceof Error ? result.reason.message : String(result.reason),
        }
        return
      }

      const collection: GeoJsonFeatureCollection = {
        type: 'FeatureCollection',
        features: result.value.features,
      }
      collectionsRef.current[layer] = collection
      setSourceData(map, layer, collection)
      updates[layer] = {
        count: result.value.features.length,
        truncated: result.value.truncated,
        error: null,
      }
      total += result.value.features.length
    })

    setLayerStats((current) => ({ ...current, ...updates }))
    setLoadStatus(failures ? 'error' : 'ready')
    setLoadMessage(
      failures
        ? `Загружено объектов: ${total}. Ошибок слоёв: ${failures}.`
        : `В viewport загружено объектов: ${total}.`,
    )
  }, [context, mapReady, visibility])

  useEffect(() => {
    const map = mapRef.current
    if (!map || !mapReady || !context) return
    const handleMoveEnd = () => void loadViewport()
    map.on('moveend', handleMoveEnd)
    void loadViewport()
    return () => {
      map.off('moveend', handleMoveEnd)
    }
  }, [context, loadViewport, mapReady])

  useEffect(() => {
    const map = mapRef.current
    if (!map || !mapReady) return

    boundaryAbortRef.current?.abort()
    boundaryRef.current = null
    setBoundaryAvailable(false)
    setSourceData(map, 'boundary', EMPTY_FEATURE_COLLECTION)
    if (!selection.projectId) return

    const controller = new AbortController()
    boundaryAbortRef.current = controller
    const entry = layerInstancesForContext({ projectId: selection.projectId })
      .find((item) => item.definition.id === 'project.boundary')
    if (!entry) return
    const url = catalogReadUrl(API_BASE, entry)

    void fetch(url, { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error(`boundary: HTTP ${response.status} ${await response.text()}`)
        }
        return (await response.json()) as ProjectBoundaryResponse
      })
      .then((boundary) => {
        if (controller.signal.aborted) return
        boundaryRef.current = boundary
        setBoundaryAvailable(boundary.geometry !== null)
        const feature: GeoJsonFeature | null = boundary.geometry
          ? {
              type: 'Feature',
              id: boundary.id,
              geometry: boundary.geometry,
              properties: boundary.properties,
            }
          : null
        setSourceData(map, 'boundary', featureCollectionOf(feature))
        const bounds = geometryBounds(boundary.geometry)
        if (bounds) fitMap(map, bounds)
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return
        setBoundaryAvailable(false)
        setLoadStatus('error')
        setLoadMessage(error instanceof Error ? error.message : String(error))
      })

    return () => {
      controller.abort()
    }
  }, [selection.projectId, mapReady, boundaryRevision])

  function commitWorkspace(next: WorkspaceSelection, nextView: WorkspaceView = view): void {
    const projectChanged = selection.projectId !== next.projectId
    const versionChanged = selection.datasetVersionId !== next.datasetVersionId
    setSelection(next)
    const url = new URL(window.location.href)
    url.search = workspaceSearch(url.search, next, nextView)
    if (projectChanged || versionChanged) {
      setShowDemoArea(false)
      url.searchParams.delete('metrics_run_id')
      url.searchParams.delete('suitability_artifact_id')
      setSuitabilityArtifactId(null)
    }
    window.history.replaceState({}, '', url)
  }

  useEffect(() => {
    const map = mapRef.current
    if (!map || !mapReady) return
    const source = map.getSource('demo-area-draft') as GeoJSONSource
    source.setData(view === 'data' && showDemoArea ? featureCollectionOf({
      type: 'Feature', id: 'demo-area', geometry: rectangleGeometry(demoBounds), properties: {},
    }) : EMPTY_FEATURE_COLLECTION)
  }, [mapReady, demoBounds, view, showDemoArea])

  useEffect(() => {
    const map = mapRef.current
    if (!map || !drawing) return
    const onClick = (event: MapMouseEvent) => {
      const point: Position = [event.lngLat.lng, event.lngLat.lat]
      if (!firstCorner) {
        setFirstCorner(point)
        setDrawError(null)
        return
      }
      const next = rectangle(firstCorner, point)
      const error = ryazanAreaError(next)
      if (error) {
        setDrawError(error)
        setFirstCorner(null)
        return
      }
      setDemoBounds(next)
      setDrawError(null)
      setFirstCorner(null)
      drawingRef.current = false
      setDrawing(false)
    }
    map.getCanvas().style.cursor = 'crosshair'
    map.on('click', onClick)
    return () => {
      map.off('click', onClick)
      map.getCanvas().style.cursor = ''
    }
  }, [drawing, firstCorner])

  function cancelDrawing(): void {
    drawingRef.current = false
    setDrawing(false)
    setFirstCorner(null)
    setDrawError(null)
  }

  function startDrawing(): void {
    const map = mapRef.current
    if (!map || !mapReady) return
    drawingRef.current = true
    setShowDemoArea(true)
    setDrawing(true)
    setFirstCorner(null)
    setDrawError(null)
    fitMap(map, demoBounds)
  }

  function chooseProject(nextProjectId: string): void {
    cancelDrawing()
    setShowDemoArea(false)
    const next = selectProject(selection, nextProjectId)
    setProjectId(next.projectId ?? '')
    setDatasetVersionId(next.datasetVersionId ?? '')
    setContextError(null)
    setSelected(null)
    setView('data')
    commitWorkspace(next, 'data')
  }

  function openDemo(nextProjectId: string, versionIds: string[]): void {
    setShowInputs(true)
    cancelDrawing()
    setShowDemoArea(false)
    setDemoInputs({ projectId: nextProjectId, ids: [...versionIds] })
    const next = selectDatasetVersion(selectProject(selection, nextProjectId), versionIds[0])
    setProjectId(next.projectId ?? '')
    setDatasetVersionId(next.datasetVersionId ?? '')
    setContextError(null)
    setSelected(null)
    setView('generation')
    commitWorkspace(next, 'generation')
  }

  function chooseVersion(versionId: string): void {
    setShowInputs(false)
    cancelDrawing()
    const next = selectDatasetVersion(selection, versionId)
    setDatasetVersionId(next.datasetVersionId ?? '')
    setContextError(null)
    setSelected(null)
    setView('map')
    commitWorkspace(next, 'map')
  }

  function changeView(nextView: WorkspaceView): void {
    if (nextView === 'generation') setShowInputs(true)
    cancelDrawing()
    setView(nextView)
    commitWorkspace(selection, nextView)
  }

  function handleMapRunChange(runId: string | null): void {
    commitWorkspace(selectMapRun(selection, runId))
  }

  function applyContext(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault()
    const project = projectId.trim()
    const version = datasetVersionId.trim()
    if (!isUuid(project) || (version && !isUuid(version))) {
      setContextError('Project ID должен быть UUID; DatasetVersion ID может быть пустым или UUID.')
      return
    }
    const next = selectDatasetVersion(selectProject(selection, project), version || null)
    setContextError(null)
    setSelected(null)
    commitWorkspace(next)
  }

  function updateProjectId(event: ChangeEvent<HTMLInputElement>): void {
    setProjectId(event.target.value)
  }

  function updateDatasetVersionId(event: ChangeEvent<HTMLInputElement>): void {
    setDatasetVersionId(event.target.value)
  }

  function fitVisibleData(): void {
    const map = mapRef.current
    if (!map) return

    let bounds: Bounds | null = null
    if (visibility['project.boundary'] && boundaryRef.current?.geometry) {
      bounds = geometryBounds(boundaryRef.current.geometry)
    }
    for (const layer of SOURCE_LAYER_API_NAMES) {
      if (!visibility[SOURCE_LAYER_IDS[layer]]) continue
      bounds = mergeBounds(bounds, featureCollectionBounds(collectionsRef.current[layer]))
    }
    if (bounds) fitMap(map, bounds)
  }

  const anyTruncated = Object.values(layerStats).some((stat) => stat.truncated)
  const layerCounts: Partial<Record<LayerId, string | number>> = {
    'project.boundary': boundaryAvailable ? 1 : '—',
  }
  for (const layer of SOURCE_LAYER_API_NAMES) {
    const stat = layerStats[layer]
    layerCounts[SOURCE_LAYER_IDS[layer]] = stat.truncated ? `${stat.count}+` : stat.count
  }

  return (
    <main className="layout">
      <aside className="sidebar">
        <header className="brand workspace-brand">
          <div className="workspace-mark" aria-hidden="true">
            <svg viewBox="0 0 32 32" fill="none">
              <path d="M5 26V13l7-4v17M12 26V5h9v21M21 26V15l6 3v8M3 26h26" stroke="currentColor" strokeWidth="2" strokeLinejoin="round" />
              <path d="M16 9h2M16 13h2M16 17h2" stroke="currentColor" strokeWidth="2" />
            </svg>
          </div>
          <div><p className="eyebrow">Urban Development Generator</p>
            <h1>Городская застройка</h1>
          </div>
          <div className={`status status-${apiStatus}`} title={`API: ${apiStatus}`}>
            <span className="status-dot" />
            {apiStatus === 'online' ? 'В сети' : apiStatus === 'checking' ? 'Связь…' : 'Нет связи'}
          </div>
        </header>
        <WorkspaceTabs
          active={view}
          onChange={changeView}
          projectId={selection.projectId}
          datasetVersionId={selection.datasetVersionId}
          runId={mapRunId}
        />

        <div className="workspace-scroll" ref={workspaceScroll}>
        <div className="workspace-section" hidden={view !== 'data'} aria-label="Данные и проекты">
        <div className="workspace-intro">
          <h2>Территория и данные</h2>
          <p>Выберите проект, задайте границу и подготовьте геоданные.</p>
          <div className="workspace-readiness">
            <span className={selection.projectId ? 'ready' : ''}>Проект {selection.projectId ? 'выбран' : 'не выбран'}</span>
            <span className={boundaryAvailable ? 'ready' : ''}>Граница {boundaryAvailable ? 'готова' : 'не задана'}</span>
          </div>
          <button type="button" className="button button-primary" disabled={!selection.projectId || !boundaryAvailable}
            onClick={() => changeView('generation')}>Перейти к генерации</button>
        </div>
        <ProjectPanel
          apiBase={API_BASE}
          selectedProjectId={selection.projectId}
          onProjectSelect={chooseProject}
        />
        <ProjectBoundaryPanel
          key={selection.projectId ?? 'no-project-boundary'}
          apiBase={API_BASE}
          projectId={selection.projectId}
          boundaryAvailable={boundaryAvailable}
          onSaved={() => setBoundaryRevision((value) => value + 1)}
        />

        <UploadPanel
          key={selection.projectId ?? 'no-project-uploads'}
          apiBase={API_BASE}
          projectId={selection.projectId}
          onVersionSelect={chooseVersion}
          selectedVersionId={selection.datasetVersionId}
        />
        <details className="workspace-fold"><summary>Быстрый старт на примере Рязани</summary>
          <div className="workspace-fold-body">
        <LocalDemoPanel apiBase={API_BASE} onOpen={openDemo}
          bounds={demoBounds} mapReady={mapReady} drawing={drawing}
          drawingHint={firstCorner ? 'Укажите противоположный угол.' : 'Укажите первый угол участка.'}
          drawError={drawError} onDraw={startDrawing} onCancelDraw={cancelDrawing}
          onSelectBounds={(bounds) => {
            cancelDrawing()
            setDemoBounds(bounds)
            setShowDemoArea(true)
            if (mapRef.current) fitMap(mapRef.current, bounds)
          }} />
          </div>
        </details>
        <details className="workspace-fold">
          <summary>Открыть по идентификатору (UUID)</summary>
          <form className="context-form" onSubmit={applyContext}>
            <label>
              <span>Project ID</span>
              <input
                value={projectId}
                onChange={updateProjectId}
                placeholder="UUID проекта"
                autoComplete="off"
              />
            </label>
            <label>
              <span>DatasetVersion ID</span>
              <input
                value={datasetVersionId}
                onChange={updateDatasetVersionId}
                placeholder="UUID версии"
                autoComplete="off"
              />
            </label>
            {contextError && <p className="form-error">{contextError}</p>}
            <button className="button button-primary" type="submit">
              Открыть данные
            </button>
          </form>
          <p className="helper-text">Контекст сохраняется в URL и подходит для повторной проверки.</p>
        </details>


        </div>

        <div key={[selection.projectId ?? 'no-project', selection.datasetVersionId ?? 'no-version'].join(':')} className="workspace-section" hidden={view !== 'map'} aria-label="Слои и карта">
        <div className="workspace-intro">
          <h2>Карта и объекты</h2>
          <p>Управляйте видимостью слоёв в одном месте. Подробные свойства и инструменты — ниже.</p>
          <div className="workspace-inline-actions">
            <button type="button" className="button" disabled={!mapRunId} onClick={showDevelopmentLayers}>План застройки</button>
            <button type="button" className="button" onClick={() => showMapMode('source')}>Исходные данные</button>
          </div>
        </div>
        <LayerTree
          selection={{
            projectId: selection.projectId,
            datasetVersionId: selection.datasetVersionId,
            sourceVersions,
            runId: mapRunId,
            suitabilityArtifactId,
          }}
          counts={layerCounts}
          sourceStatus={pinnedInputs?.error ? 'error' : selection.runId && !pinnedInputs ? 'loading' : loadStatus}
          sourceMessage={pinnedInputs?.error ?? (selection.runId && !pinnedInputs
            ? 'Загружаю исходные данные сохранённого запуска…' : loadMessage)}
          sourceTruncated={anyTruncated}
          sourceLimit={VIEWPORT_LIMIT}
          onFitSource={fitVisibleData}
          onRefreshSource={() => void loadViewport()}
        />

        <section className="panel inspector-panel">
          <div className="section-heading">
            <div>
              <p className="section-kicker">Свойства объекта</p>
              <h2>
                {selected
                  ? selected.title
                  : 'Выберите объект на карте'}
              </h2>
            </div>
          </div>
          {selected ? (
            <dl className="property-grid">
              <div>
                <dt>Layer</dt>
                <dd>{LAYER_LABELS[selected.layer]}</dd>
              </div>
              <div>
                <dt>Feature ID</dt>
                <dd>{selected.feature.id}</dd>
              </div>
              {Object.entries(selected.feature.properties)
                .filter(([, value]) => value !== null && value !== undefined)
                .slice(0, 12)
                .map(([key, value]) => (
                  <div key={key}>
                    <dt>{key}</dt>
                    <dd>{printableProperty(value)}</dd>
                  </div>
                ))}
            </dl>
          ) : (
            <p className="helper-text">
              Кликните по дороге, зданию, воде, landuse или границе проекта.
            </p>
          )}
        </section>
        <h3 className="workspace-subheading">Подробности и инструменты</h3>
        {projectMapRuns?.error && <p role="alert">Запуски карты: {projectMapRuns.error}</p>}
        <details className="workspace-fold" data-map-panel="suitability">
          <summary>Пригодность территории</summary>
          <div className="workspace-fold-body">
        <SuitabilityPanel
          key={[selection.projectId ?? 'no-project', selection.datasetVersionId ?? 'no-version'].join(':')}
          apiBase={API_BASE}
          map={mapReady ? mapRef.current : null}
          onArtifactChange={setSuitabilityArtifactId}
        />
          </div>
        </details>
        <details className="workspace-fold" data-map-panel="zones">
          <summary>Функциональные зоны</summary>
          <div className="workspace-fold-body">
        <ZoningPanel
          runs={projectMapRuns?.runs ?? []}
          pinnedRunId={mapRunId}
          onMapRunChange={handleMapRunChange}
          apiBase={API_BASE}
          map={mapReady ? mapRef.current : null}
          projectId={selection.projectId}
        />
          </div>
        </details>
        <details className="workspace-fold" data-map-panel="roads">
          <summary>Дорожная сеть</summary>
          <div className="workspace-fold-body">
        <RoadsPanel
          runs={projectMapRuns?.runs ?? []}
          pinnedRunId={mapRunId}
          onMapRunChange={handleMapRunChange}
          apiBase={API_BASE}
          map={mapReady ? mapRef.current : null}
          projectId={selection.projectId}
        />
          </div>
        </details>
        <details className="workspace-fold" data-map-panel="blocks">
          <summary>Кварталы и участки</summary>
          <div className="workspace-fold-body">
        <BlockParcelsPanel
          runs={projectMapRuns?.runs ?? []}
          pinnedRunId={mapRunId}
          onMapRunChange={handleMapRunChange}
          apiBase={API_BASE}
          map={mapReady ? mapRef.current : null}
          projectId={selection.projectId}
        />
          </div>
        </details>
        <details className="workspace-fold" data-map-panel="buildings">
          <summary>Здания</summary>
          <div className="workspace-fold-body">
        <BuildingsPanel
          runs={projectMapRuns?.runs ?? []}
          pinnedRunId={mapRunId}
          onMapRunChange={handleMapRunChange}
          apiBase={API_BASE}
          map={mapReady ? mapRef.current : null}
          projectId={selection.projectId}
        />
          </div>
        </details>
        <details className="workspace-fold" data-map-panel="demography">
          <summary>Население</summary>
          <div className="workspace-fold-body">
        <DemographyPanel
          pinnedRunId={mapRunId}
          onMapRunChange={handleMapRunChange}
          apiBase={API_BASE}
          map={mapReady ? mapRef.current : null}
          projectId={selection.projectId}
        />
          </div>
        </details>
        <details className="workspace-fold" data-map-panel="infrastructure">
          <summary>Инфраструктура</summary>
          <div className="workspace-fold-body">
        <InfrastructurePanel
          pinnedRunId={mapRunId}
          onMapRunChange={handleMapRunChange}
          apiBase={API_BASE}
          map={mapReady ? mapRef.current : null}
          projectId={selection.projectId}
        />
          </div>
        </details>
        <details className="workspace-fold" data-map-panel="validation">
          <summary>Нарушения и проверка</summary>
          <div className="workspace-fold-body">
        <ViolationsPanel
          pinnedRunId={mapRunId}
          onMapRunChange={handleMapRunChange}
          apiBase={API_BASE}
          map={mapReady ? mapRef.current : null}
          projectId={selection.projectId}
        />
          </div>
        </details>
        </div>

        <div className="workspace-section" hidden={view !== 'generation'} aria-label="Параметры и задания">
        <div className="workspace-intro">
          <h2>Настройка генерации</h2>
          <p>Задайте параметры района и выберите готовые исходные данные. Результат появится на карте автоматически.</p>
          <button type="button" className="button" onClick={() => changeView('data')}>К исходным данным</button>
        </div>
        <RunsPanel
          active={view === 'generation'}
          mapRunId={mapRunId}
          onMapRunChange={handleMapRunChange}
          key={selection.projectId ?? 'no-project'}
          apiBase={API_BASE}
          projectId={selection.projectId}
          datasetVersionId={selection.datasetVersionId}
          onInputsChange={handleInputsChange}
          demoInputIds={demoInputs?.projectId === selection.projectId ? demoInputs?.ids : undefined}
        />

        </div>

        <div className="workspace-section" hidden={view !== 'analysis'} aria-label="Метрики и сравнение">
        <div className="workspace-intro"><h2>Анализ результатов</h2>
          <p>Показатели выбранного запуска, проверка качества и сравнение вариантов.</p></div>
        <MetricsDashboard
          pinnedRunId={mapRunId}
          onMapRunChange={handleMapRunChange}
          apiBase={API_BASE}
          projectId={selection.projectId}
        />

        <details className="workspace-fold" data-analysis-panel="compare">
          <summary>Сравнение вариантов и экспорт</summary>
          <div className="workspace-fold-body">
        <ComparePanel
          key={selection.projectId ?? 'no-compare-project'}
          apiBase={API_BASE}
          projectId={selection.projectId}
          mapRunId={mapRunId}
          onMapRunChange={handleMapRunChange}
        />

          </div>
        </details>
        </div>
        </div>
      </aside>

      <section className="map-shell" aria-label="Карта исходных слоёв и suitability">
        <div className="map-overlay">
          <div className="map-toolbar">
            <div className="map-toolbar-title">
              <span>{mapRunId ? 'Результат · ' + mapRunId.slice(0, 8) : activeMapMode(visibility) === 'source' ? 'Исходная территория' : 'Запуск не закреплён'}</span>
              <small>{activeMapMode(visibility) ? MAP_MODES.find(mode => mode.id === activeMapMode(visibility))?.label : 'Свои слои'}</small>
            </div>
            <div className="map-mode-buttons" role="group" aria-label="Режим карты">
              {MAP_MODES.filter(mode => mode.id === 'source' || mapRunId !== null).map(mode =>
                <button key={mode.id} type="button" aria-pressed={activeMapMode(visibility) === mode.id}
                  onClick={() => showMapMode(mode.id)}>{mode.label}</button>)}
            </div>
            <div className="map-tools-row">
              <button type="button" className="button" disabled={!boundaryAvailable}
                onClick={() => {
                  const map = mapRef.current
                  const geometry = boundaryRef.current?.geometry
                  const bounds = geometry ? geometryBounds(geometry) : null
                  if (map && bounds) fitMap(map, bounds)
                }}>К территории</button>
              <button type="button" className="button" aria-pressed={showBaseMap}
                disabled={!baseMapAvailable}
                title={!baseMapAvailable ? 'Внешняя подложка недоступна. Локальные геоданные работают.' : undefined}
                onClick={() => setBaseMapOverride(!showBaseMap)}>Подложка {baseMapAvailable ? (showBaseMap ? 'вкл.' : 'выкл.') : 'недоступна'}</button>
              <button type="button" className="button" onClick={() => changeView('map')}>Слои</button>
            </div>
          </div>
          <MapLegend visibility={visibility} />
        </div>
        {selected && <MapObjectCard title={selected.title} layer={selected.layer}
          feature={selected.feature} onClose={() => setSelected(null)} />}
        <div className="map-footer-note">{showBaseMap ? 'Обзорная подложка' : 'План · исходные и расчётные геоданные'}{!baseMapAvailable ? ' · без внешней подложки' : ''}{anyTruncated ? ' · часть объектов вне лимита' : ''}</div>
        <div ref={mapContainer} className="map" />
      </section>
    </main>
  )
}

export default App