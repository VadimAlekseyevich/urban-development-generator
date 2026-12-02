import test from 'node:test'
import assert from 'node:assert/strict'
import { mapGeoJsonFeature, mapViewportBounds, mapViewportBbox } from '../src/sourceLayers.ts'

test('all map panels use the same normalized viewport', () => {
  const map = { getBounds: () => ({
    getWest: () => 37.123456789, getSouth: () => 50,
    getEast: () => 38, getNorth: () => 90,
  }) }
  assert.deepEqual(mapViewportBounds(map), [37.123456789, 50, 38, 85])
  assert.equal(mapViewportBbox(map), '37.123457,50,38,85')
})

test('map feature conversion preserves identity and ordered fallback keys', () => {
  const properties = { building_key: 'building-1', block_key: 'block-1' }
  const feature = { properties, layer: { id: 'buildings' }, geometry: {
    type: 'Point', coordinates: [37, 55],
  } }
  assert.equal(mapGeoJsonFeature(feature, 'block_key', 'building_key').id, 'block-1')
  assert.equal(mapGeoJsonFeature({ ...feature, id: 0 }, 'building_key').id, '0')
  assert.equal(mapGeoJsonFeature(feature, 'unknown').id, 'buildings')
  assert.deepEqual(mapGeoJsonFeature(feature).properties, properties)
  assert.notEqual(mapGeoJsonFeature(feature).properties, properties)
})
