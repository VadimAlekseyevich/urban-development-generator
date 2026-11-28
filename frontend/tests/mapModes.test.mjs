import test from 'node:test'
import assert from 'node:assert/strict'
import { MAP_MODES, activeMapMode } from '../src/mapModes.ts'
import { LAYER_REGISTRY } from '../src/layerRegistry.ts'

test('map modes contain only known unique layers and are recognized exactly', () => {
  for (const mode of MAP_MODES) {
    assert.equal(new Set(mode.layers).size, mode.layers.length)
    for (const id of mode.layers) assert.ok(LAYER_REGISTRY.some(layer => layer.id === id))
    const visibility = Object.fromEntries(LAYER_REGISTRY.map(layer => [layer.id, mode.layers.includes(layer.id)]))
    assert.equal(activeMapMode(visibility), mode.id)
    visibility['project.boundary'] = false
    assert.equal(activeMapMode(visibility), null)
  }
})

test('development view hides analytical overlays, source view excludes generated runs', () => {
  const development = MAP_MODES.find(mode => mode.id === 'development').layers
  assert.ok(development.includes('generated.buildings'))
  assert.ok(development.includes('generated.facilities'))
  assert.ok(!development.includes('generated.zones'))
  assert.ok(!development.includes('generated.blocks'))
  const source = MAP_MODES.find(mode => mode.id === 'source').layers
  assert.ok(source.every(id => !id.startsWith('generated.') && !id.startsWith('run.')))
})
