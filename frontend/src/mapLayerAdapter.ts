/** MapLibre transport adapter for the declarative catalog. No HTTP/read-model logic.
 * GeoJSON uses a current viewport collection, and suitability uses
 * georeferenced image coordinates from artifact metadata.
 */
import type { GeoJSONSource, LayerSpecification, Map as MapLibreMap } from 'maplibre-gl'
import { EMPTY_FEATURE_COLLECTION, type GeoJsonFeatureCollection } from './sourceLayers'
import {
  LAYER_REGISTRY,
  layerDefinition,
  type LayerId,
} from './layerRegistry'
import { MAP_LAYER_STYLES, type LayerStylePart } from './layerStyles'
import type { SuitabilityImageCoordinates } from './suitabilityLayer'

/** Update an already-installed GeoJSON source; a removed source is a no-op. */
export function setSourceData(
  map: MapLibreMap,
  sourceId: string,
  data: GeoJsonFeatureCollection,
): void {
  const source = map.getSource(sourceId) as GeoJSONSource | undefined
  source?.setData(data)
}

function nextLayerId(map: MapLibreMap, id: LayerId): string | undefined {
  const index = LAYER_REGISTRY.findIndex((entry) => entry.id === id)
  for (const entry of LAYER_REGISTRY.slice(index + 1)) {
    for (const style of MAP_LAYER_STYLES[entry.id as LayerId]) {
      if (map.getLayer(style.id)) return style.id
    }
  }
  return undefined
}
function addStyles(
  map: MapLibreMap,
  id: LayerId,
  sourceId: string,
  options: { visible?: boolean } = {},
): readonly string[] {
  const definition = layerDefinition(id)
  const layerIds: string[] = []
  for (const part of MAP_LAYER_STYLES[id]) {
    const layerId = part.id
    if (!map.getLayer(layerId)) {
      const spec: Record<string, unknown> = {
        id: layerId,
        type: part.type,
        source: sourceId,
        paint: part.paint,
        layout: {
          visibility: (options.visible ?? definition.defaultVisible) ? 'visible' : 'none',
        },
      }
      if (part.filter) spec.filter = part.filter
      // Run panels retain their existing mount order (notably demand under facilities).
      const before = definition.ownerScope === 'run' ? undefined : nextLayerId(map, id)
      map.addLayer(spec as unknown as LayerSpecification, before)
    }
    layerIds.push(layerId)
  }
  return layerIds
}
/** Stable existing source IDs keep the current MapLibre inspector and panel bindings. */
export function installCatalogGeoJson(
  map: MapLibreMap,
  id: LayerId,
  data: GeoJsonFeatureCollection = EMPTY_FEATURE_COLLECTION,
): readonly string[] {
  const definition = layerDefinition(id)
  if (definition.deliveryKind === 'artifact_image') throw new Error('Raster is not GeoJSON')
  if (!map.getSource(definition.sourceId)) {
    map.addSource(definition.sourceId, { type: 'geojson', data })
  }
  return addStyles(map, id, definition.sourceId)
}
export function layerStyleIds(id: LayerId): readonly string[] {
  return MAP_LAYER_STYLES[id].map((part: LayerStylePart) => part.id)
}
export function removeCatalogImage(map: MapLibreMap): void {
  const definition = layerDefinition('analysis.suitability')
  for (const style of MAP_LAYER_STYLES['analysis.suitability']) {
    if (map.getLayer(style.id)) map.removeLayer(style.id)
  }
  if (map.getSource(definition.sourceId)) map.removeSource(definition.sourceId)
}
/** Suitability preview is an image source, not a pretend bbox/GeoJSON layer. */
export function installCatalogImage(
  map: MapLibreMap,
  url: string,
  coordinates: SuitabilityImageCoordinates,
  visible = true,
  opacity = 0.62,
): void {
  if (!Number.isFinite(opacity) || opacity < 0 || opacity > 1) {
    throw new Error('Raster opacity must be 0..1')
  }
  if (!coordinates.every((coordinate) =>
    coordinate.length === 2 && coordinate.every(Number.isFinite)
    && coordinate[0] >= -180 && coordinate[0] <= 180
    && coordinate[1] >= -90 && coordinate[1] <= 90
  )) throw new Error('Raster preview requires four WGS84 image corners')
  removeCatalogImage(map)
  const descriptor = layerDefinition('analysis.suitability')
  map.addSource(descriptor.sourceId, { type: 'image', url, coordinates })
  const layerId = addStyles(map, 'analysis.suitability', descriptor.sourceId, { visible })[0]
  map.setPaintProperty(layerId, 'raster-opacity', opacity)
}
