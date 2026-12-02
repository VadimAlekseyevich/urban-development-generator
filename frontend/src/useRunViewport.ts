import { useCallback, useEffect, useRef, useState } from 'react'
import type { Map as MapLibreMap } from 'maplibre-gl'
import { fetchRunViewport, layerDefinition, type LayerId } from './layerRegistry'
import { installCatalogGeoJson, setSourceData } from './mapLayerAdapter'
import { EMPTY_FEATURE_COLLECTION, mapViewportBounds } from './sourceLayers'

type LoadStatus = 'idle' | 'loading' | 'ready' | 'error'
type ViewportOptions = {
  apiBase: string
  map: MapLibreMap | null
  projectId: string | null
  runId: string
  layer: LayerId
  visible: boolean
  limit: number
}

/** One request lifecycle for a single generated map layer. */
export function useRunViewport({
  apiBase, map, projectId, runId, layer, visible, limit,
}: ViewportOptions) {
  const sourceId = layerDefinition(layer).sourceId
  const abortRef = useRef<AbortController | null>(null)
  const [count, setCount] = useState(0)
  const [truncated, setTruncated] = useState(false)
  const [loadStatus, setLoadStatus] = useState<LoadStatus>('idle')
  const [loadMessage, setLoadMessage] = useState('Выберите контекст проекта.')

  useEffect(() => {
    abortRef.current?.abort()
    setCount(0)
    setTruncated(false)
    if (map) setSourceData(map, sourceId, EMPTY_FEATURE_COLLECTION)
  }, [map, projectId, runId, sourceId])

  useEffect(() => {
    if (!map) return
    for (const id of installCatalogGeoJson(map, layer)) {
      map.setLayoutProperty(id, 'visibility', visible ? 'visible' : 'none')
    }
  }, [map, layer, visible])

  useEffect(() => {
    if (map) return () => setSourceData(map, sourceId, EMPTY_FEATURE_COLLECTION)
  }, [map, sourceId])

  const loadViewport = useCallback(async () => {
    abortRef.current?.abort()
    if (!map || !projectId || !runId || !visible) {
      if (map) setSourceData(map, sourceId, EMPTY_FEATURE_COLLECTION)
      setCount(0)
      setTruncated(false)
      setLoadStatus('idle')
      setLoadMessage(!projectId ? 'Выберите контекст проекта.' :
        !runId ? 'Выберите запуск для всей карты.' : 'Слой скрыт.')
      return
    }

    const controller = new AbortController()
    abortRef.current = controller
    setLoadStatus('loading')
    setLoadMessage('Загружаю данные для текущего viewport…')
    try {
      const result = await fetchRunViewport(
        apiBase, projectId, runId, layer, mapViewportBounds(map), limit, controller.signal,
      )
      if (controller.signal.aborted) return
      setSourceData(map, sourceId, { type: 'FeatureCollection', features: result.features })
      setCount(result.features.length)
      setTruncated(result.truncated)
      setLoadStatus('ready')
      setLoadMessage(layer === 'generated.buildings'
        ? `В viewport: ${result.features.length}${result.truncated ? '+' : ''} зданий.`
        : `Viewport: generated ${result.features.length}${result.truncated ? '+' : ''}.`)
    } catch (error: unknown) {
      if (controller.signal.aborted) return
      setLoadStatus('error')
      setLoadMessage(error instanceof Error ? error.message : String(error))
    }
  }, [apiBase, map, projectId, runId, layer, sourceId, visible, limit])

  useEffect(() => {
    const refresh = () => void loadViewport()
    map?.on('moveend', refresh)
    refresh()
    return () => {
      map?.off('moveend', refresh)
      abortRef.current?.abort()
    }
  }, [map, loadViewport])

  return { count, truncated, loadStatus, loadMessage, loadViewport }
}
