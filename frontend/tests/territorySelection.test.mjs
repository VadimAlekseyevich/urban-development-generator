import test from 'node:test'
import assert from 'node:assert/strict'
import { rectangle, rectangleGeometry, ryazanAreaError } from '../src/territorySelection.ts'

test('opposite corners create ordered closed polygon in longitude/latitude', () => {
  const bounds = rectangle([39.66, 54.66], [39.65, 54.65])
  assert.deepEqual(bounds, [39.65, 54.65, 39.66, 54.66])
  assert.equal(ryazanAreaError(bounds), null)
  const ring = rectangleGeometry(bounds).coordinates[0]
  assert.equal(ring.length, 5)
  assert.deepEqual(ring[0], ring[4])
})

test('invalid, out of region and city-wide selections are rejected', () => {
  for (const bounds of [[39.65,54.65,39.65,54.66], [0,0,1,1],
    [39.5,54.5,39.95,54.75], [NaN,54.65,39.66,54.66]]) {
    assert.ok(ryazanAreaError(bounds))
  }
})
