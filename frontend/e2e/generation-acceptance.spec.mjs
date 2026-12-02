import { test, expect } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'

const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
const api = process.env.E2E_API_BASE_URL ?? 'http://localhost:8000/api/v1'
const stages = [
  'prepare_snapshot', 'evaluate_constraints', 'suitability', 'zoning', 'roads',
  'blocks_and_parcels', 'buildings', 'demography', 'infrastructure',
  'final_validation', 'metrics', 'persist_manifest',
]

function python(module, ...args) {
  return execFileSync('docker', [
    'compose', 'exec', '-T', 'api', 'uv', 'run', '--no-dev', 'python', '-m', module, ...args,
  ], { cwd: repoRoot, encoding: 'utf8', timeout: 60_000 })
}

async function checked(response, status) {
  const body = await response.text()
  expect(response.status(), response.url() + ': ' + body.slice(0, 2500)).toBe(status)
  return JSON.parse(body)
}

for (const scenario of ['EXPANSION', 'FROM_SCRATCH', 'PLANNING_PROFILE', 'DENSE_PROFILE']) {
const mode = scenario === 'EXPANSION' ? 'EXPANSION' : 'FROM_SCRATCH'
test('real uploads → ingest worker → ' + scenario + ' → all stages → GIS and provenance', async ({ request, page }) => {
  test.setTimeout(300_000)
  // Generate bytes, not DB records. All state changes go through public HTTP routes.
  const input = JSON.parse(python('scripts.generation_acceptance_inputs', '--size-m', ['PLANNING_PROFILE', 'DENSE_PROFILE'].includes(scenario) ? '400' : mode === 'EXPANSION' ? '10' : '100'))
  let config = JSON.parse(python('scripts.generation_smoke_config'))
  // Explicitly exercise the normalized DEM in addition to vector suitability.
  config.stages.suitability.config.suitability.factors.push({
    code: 'slope', weight: 1, normalization: 'INVERTED_MIN_MAX', raw_min: 0, raw_max: 30,
  })
  if (scenario === 'FROM_SCRATCH') {
    // A 20 m road-routing grid avoids over-dense 10 m triangular blocks.
    // Keep the strict nonempty layer checks; tolerances below reflect discrete
    // footprint placement rather than the exact 10 m square smoke fixture.
    config.stages.prepare_snapshot.config.cell_size_m = 20
    config.stages.roads.config.anchor_policy.max_candidates = 36
    config.stages.roads.config.anchor_policy.max_sampled_cells = 200
    config.stages.roads.config.growth_policy.max_iterations = 40
    config.stages.buildings.config.candidate_policy.grid_spacing_m = 2
    config.stages.buildings.config.zone_targets[0].coverage_tolerance = 0.04
    config.stages.buildings.config.zone_targets[0].far_tolerance = 0.08
    config.stages.roads.config.fixed_attachment_policy = null
    config.stages.blocks_and_parcels.config.split_policy.max_area_m2 = 500
  }
  const revision = execFileSync('git', ['rev-parse', 'HEAD'], { cwd: repoRoot, encoding: 'utf8' }).trim()
  const project = await checked(await request.post(api + '/projects', {
    data: { name: 'E2E unseeded ' + scenario + ' ' + Date.now(), working_srid: input.working_srid },
  }), 201)
  const root = api + '/projects/' + project.id
  await checked(await request.put(root + '/boundary', {
    data: { source_srid: 4326, geometry: input.boundary },
  }), 200)

  const ids = []
  for (const kind of (mode === 'EXPANSION'
    ? ['roads', 'landuse', 'facilities', 'dem'] : ['landuse', 'dem'])) {
    const raster = kind === 'dem'
    const upload = await checked(await request.post(api + '/uploads', {
      multipart: { file: {
        name: raster ? 'terrain.tif' : kind + '.geojson',
        mimeType: raster ? 'image/tiff' : 'application/geo+json',
        buffer: raster ? Buffer.from(input.dem_base64, 'base64') : Buffer.from(JSON.stringify(input[kind])),
      } },
    }), 201)
    const ingest = await checked(await request.post(root + '/ingests', {
      data: {
        artifact_id: upload.artifact_id, dataset_kind: kind,
        source_format: raster ? 'geotiff' : 'geojson',
      },
    }), 201)
    ids.push(ingest.dataset_version_id)
    let observed
    await expect.poll(async () => {
      observed = await checked(await request.get(root + '/ingests/' + ingest.dataset_version_id), 200)
      return observed.status === 'ready' ||
        (observed.status === 'failed' && !observed.retry_pending)
    }, { timeout: 60_000, intervals: [500, 1000, 2000], message: 'ingest ' + kind }).toBe(true)
    expect(observed.status, JSON.stringify(observed)).toBe('ready')
    expect(observed.job_status).toBe('succeeded')
  }

  if (scenario === 'PLANNING_PROFILE') {
    // Use actual form/preview, not the test-only JSON or a seeded result.
    await page.route('https://demotiles.maplibre.org/style.json', route => route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({ version: 8, sources: {}, layers: [
        { id: 'background', type: 'background', paint: { 'background-color': '#e8eef4' } },
      ] }),
    }))
    await page.goto('/?project_id=' + project.id)
    await expect(page.locator('.workspace-brand .status-online')).toBeVisible()
    await page.getByRole('button', { name: 'Генерация' }).click()
    const planning = page.locator('.planning-config')
    await planning.getByText('Дополнительные параметры алгоритмов', { exact: true }).click()
    await planning.getByLabel('Размер ячейки, м').fill('40')
    await planning.getByLabel('Целевое население, чел.').fill('300')
    // No preview click: the actual submit must build the profile automatically.
    await expect(page.locator('.run-form textarea')).not.toBeVisible()
  }

  if (scenario === 'DENSE_PROFILE') {
    // User-reported seed 42; default-like grid, then force actual shortlist overflow.
    // Test-only smaller budget ensures this fixture exercises the failure path.
    config = await checked(await request.post(api + '/generation/planning-config', {
      data: { cell_size_m: 10, target_population: 1000 },
    }), 200)
    config.stages.infrastructure.config.candidate_policy.max_results = 4000
  }

  const runtime = await checked(await request.get(api + '/generation/revision'), 200)
  expect(runtime.commit_sha).toBe(revision)
  const mismatch = await request.post(root + '/runs', {
    data: {
      mode, seed: scenario === 'DENSE_PROFILE' ? 42 : 20260919, dataset_version_ids: ids,
      config_schema_version: config.schema_version, config_json: config,
      commit_sha: revision === 'a'.repeat(40) ? 'b'.repeat(40) : 'a'.repeat(40),
    },
  })
  expect(mismatch.status()).toBe(409)
  const before = await checked(await request.get(root + '/runs'), 200)
  expect(before.runs).toHaveLength(0)
  const payload = {
    mode, seed: scenario === 'DENSE_PROFILE' ? 42 : 20260919, dataset_version_ids: ids,
    config_schema_version: config.schema_version, config_json: config, commit_sha: revision,
  }
  let run
  if (scenario === 'PLANNING_PROFILE') {
    const form = page.locator('.run-form')
    await form.getByLabel('Режим').selectOption(mode)
    await form.getByText('Технические настройки и JSON', { exact: true }).click()
    await form.getByLabel('Seed', { exact: true }).fill(String(payload.seed))
    await expect(form.locator('input[pattern="[0-9a-f]{40}"]')).toHaveValue(revision)
    await form.getByRole('checkbox', { name: /dem.*ready/ }).check()
    await form.getByRole('checkbox', { name: /landuse.*ready/ }).check()
    await form.getByText('Технические настройки и JSON', { exact: true }).click()
    const profile = page.waitForResponse(response =>
      response.url().endsWith('/generation/planning-config') && response.request().method() === 'POST')
    const created = page.waitForResponse(response =>
      response.url().endsWith('/projects/' + project.id + '/runs') && response.request().method() === 'POST')
    await form.getByRole('button', { name: 'Создать запуск' }).click()
    const response = await created
    expect(response.status(), await response.text()).toBe(201)
    const built = await profile
    expect(built.status()).toBe(200)
    config = await built.json()
    expect(config.schema_version).toBe('canonical-stage-configs-v5')
    expect(config.stages.roads.config.anchor_policy.spatially_balanced).toBe(true)
    expect(config.stages.roads.config.geometry_simplification_cell_fraction).toBe(0.75)
    expect(config.stages.roads.config.straighten_routes_before_noding).toBe(true)
    expect(config.stages.roads.config.growth_policy.max_anchor_degree).toBeNull()
    expect(config.stages.roads.config.growth_policy.minimum_detour_ratio).toBeNull()
    expect(config.stages.roads.config.reuse_existing_street_corridors).toBe(false)
    expect(config.stages.roads.config.growth_policy.use_existing_network_utility).toBe(false)
    expect(built.request().postDataJSON().building_profile).toBe('urban')
    expect(built.request().postDataJSON().infrastructure_profile).toBe('clinic_school')
    expect(config.stages.buildings.config.building.archetypes.map(item => item.archetype))
      .toEqual(['point', 'bar', 'perimeter', 'courtyard', 'public'])
    expect(config.stages.buildings.config.adaptive_archetype_selection).toBe(true)
    expect(built.request().postDataJSON().target_population).toBe(300)
    expect(built.request().postDataJSON().cell_size_m).toBe(40)
    const sent = response.request().postDataJSON()
    expect(sent.config_json).toEqual(config)
    expect(sent.dataset_version_ids.sort()).toEqual([...ids].sort())
    run = await response.json()
  } else {
    run = await checked(await request.post(root + '/runs', { data: payload }), 201)
  }
  let result
  await expect.poll(async () => {
    result = await checked(await request.get(root + '/runs/' + run.id), 200)
    return ['succeeded', 'failed', 'cancelled'].includes(result.status)
  }, { timeout: scenario === 'DENSE_PROFILE' ? 180_000 : 90_000, intervals: [500, 1000, 2000], message: 'real generation worker' }).toBe(true)
  expect(result.status, JSON.stringify(result)).toBe('succeeded')
  expect(result.job.status).toBe('succeeded')
  expect(result.stages.map((stage) => stage.stage_name).sort()).toEqual([...stages].sort())
  expect(result.stages.every((stage) => stage.status === 'succeeded')).toBe(true)
  expect(result.source_versions.landuse).toEqual([ids[mode === 'EXPANSION' ? 1 : 0]])
  expect(result.source_versions.dem).toBeUndefined()
  if (mode === 'EXPANSION') {
    expect(result.source_versions.roads).toEqual([ids[0]])
    expect(result.source_versions.facilities).toEqual([ids[2]])
  }

  if (scenario === 'PLANNING_PROFILE') {
    await expect(page.locator('.workspace-context-summary')).toContainText(run.id.slice(0, 8))
    expect(new URL(page.url()).searchParams.get('map_run_id')).toBe(run.id)
    await expect(page.locator('.map-result-legend')).toContainText('Новые протяжённые')
    const modes = page.getByRole('group', { name: 'Режим карты' })
    await expect(modes.getByRole('button', { name: 'Застройка', exact: true })).toHaveAttribute('aria-pressed', 'true')
    await modes.getByRole('button', { name: 'Зоны', exact: true }).click()
    await expect(modes.getByRole('button', { name: 'Зоны', exact: true })).toHaveAttribute('aria-pressed', 'true')
    await expect(page.locator('.map-result-legend')).toContainText('Жилая зона')
    await expect(page.locator('.map-result-legend')).not.toContainText('Новые протяжённые')
    await modes.getByRole('button', { name: 'Застройка', exact: true }).click()
    await page.getByRole('button', { name: 'Карта', exact: true }).click()
    await page.locator('[data-map-panel="buildings"] > summary').click()
    const buildingPanel = page.locator('.buildings-panel')
    await expect(buildingPanel.locator('select')).toHaveValue(run.id)
    await expect(buildingPanel.locator('select')).toBeEnabled()
    await expect(buildingPanel.locator('.load-state')).toContainText(/В viewport: [1-9]/)
    // Hiding a generated layer cancels its request; showing it reloads the same run.
    await buildingPanel.getByRole('checkbox').uncheck()
    await expect(buildingPanel.locator('.load-state')).toContainText('Слой скрыт.')
    await expect(buildingPanel.locator('.badge')).toHaveText('0')
    await buildingPanel.getByRole('checkbox').check()
    await expect(buildingPanel.locator('.load-state')).toContainText(/В viewport: [1-9]/)
    // Opening a persisted result directly must restore its development mode
    // and reload the building geometry without a second generation.
    // A single dataset selected in the URL (here DEM) must not replace the
    // persisted multi-input snapshot when a historical run is pinned.
    const historicalUrl = new URL(page.url())
    historicalUrl.searchParams.set('dataset_version_id', ids[1])
    // A real network failure must not block local GIS initialization.
    await page.unroute('https://demotiles.maplibre.org/style.json')
    await page.route('https://demotiles.maplibre.org/style.json', route => route.abort('failed'))
    await page.goto(historicalUrl.toString())
    await expect(page.getByRole('button', { name: 'Подложка недоступна' })).toBeDisabled()
    await expect(page.getByRole('button', { name: 'К территории' })).toBeEnabled()
    await expect(page.locator('.layer-tree-row').filter({ hasText: 'Землепользование' }))
      .toContainText('версия ' + ids[0].slice(0, 8))
    await expect(page.locator('.layer-tree-row').filter({ hasText: 'Существующие здания' }))
      .toContainText('Нет выбранных данных')
    await expect(page.getByRole('group', { name: 'Режим карты' })
      .getByRole('button', { name: 'Застройка', exact: true })).toHaveAttribute('aria-pressed', 'true')
    await page.locator('[data-map-panel="buildings"] > summary').click()
    await expect(buildingPanel.locator('select')).toHaveValue(run.id)
    await expect(buildingPanel.locator('.load-state')).toContainText(/В viewport: [1-9]/)
  }

  if (scenario === 'DENSE_PROFILE') {
    const diagnostics = result.stages.find(stage => stage.stage_name === 'infrastructure').diagnostics
    console.log('DENSE_PROFILE infrastructure diagnostics: ' + JSON.stringify(diagnostics))
    const budget = diagnostics.find(item => item.code === 'infrastructure.candidate_budget')
    expect(budget, 'must exercise real overflow, not only successful small routing').toBeDefined()
    const match = budget.message.match(/selected (\d+) of (\d+) candidates for (\d+) demand rows/)
    expect(match).not.toBeNull()
    const [, kept, offered, demands] = match.map(Number)
    expect(offered * demands).toBeGreaterThan(4000)
    expect(kept * demands).toBeLessThanOrEqual(4000)
    expect(kept).toBeGreaterThan(0)
  }
  // Use a generous geographic viewport enclosing the tiny UTM fixture.
  const bounds = input.boundary.coordinates[0]
  const xs = bounds.map((point) => point[0]), ys = bounds.map((point) => point[1])
  const bbox = [Math.min(...xs) - 0.001, Math.min(...ys) - 0.001,
    Math.max(...xs) + 0.001, Math.max(...ys) + 0.001].join(',')
  const layers = ['zones', 'roads', 'blocks', 'parcels', 'buildings', 'facilities']
  const viewportUrl = (runId, layer) =>
    root + '/vector-layers/generated.' + layer + '/geojson?run_id=' + runId + '&limit=5000&bbox=' + bbox
  const geometries = new Map()
  for (const layer of layers) {
    const collection = await checked(await request.get(
      viewportUrl(run.id, layer),
    ), 200)
    console.log(scenario + ' ' + layer + ': ' + collection.features.length + ' features')
    expect(collection.truncated, 'complete ' + layer + ' viewport').toBe(false)
    geometries.set(layer, collection.features.map(feature => JSON.stringify(feature.geometry)).sort())
    expect(collection.features.length, 'nonempty generated ' + layer).toBeGreaterThan(0)
  }
  const metrics = await checked(await request.get(root + '/metric-runs/' + run.id + '/metrics'), 200)
  expect(metrics.run_id).toBe(run.id)
  expect(metrics.metrics.length).toBeGreaterThan(0)
  expect(metrics.raw_metrics_available).toBe(true)
  const raw = Object.fromEntries(metrics.raw_metrics.map(row => [row.metric_id, row.raw_value]))
  for (const id of ['demography.total_population', 'buildings.far',
    'roads.length_density_km_per_km2', 'infrastructure.population_coverage_ratio']) {
    expect(raw[id], id).toEqual(expect.any(Number))
  }
  expect(raw['demography.total_population']).toBeGreaterThan(0)
  const infraRoot = root + '/infrastructure-runs/' + run.id
  const infra = await checked(await request.get(infraRoot + '/metrics'), 200)
  expect(infra.run_id).toBe(run.id)
  expect(infra.read_model_version).toBe('infrastructure-ui-v1')
  const infraRaw = Object.fromEntries(infra.raw_metrics.map(row => [row.metric_id, row.scalar_value]))
  expect(infraRaw['infrastructure.unmet_demand']).toBeCloseTo(raw['infrastructure.unmet_demand'])
  const demand = await checked(await request.get(viewportUrl(run.id, 'infrastructure_demand')), 200)
  expect(demand.run_id).toBe(run.id)
  expect(demand.truncated).toBe(false)
  expect(demand.features.length).toBeGreaterThan(0)
  expect(demand.features.every(feature => Array.isArray(feature.properties.demands))).toBe(true)
  console.log(scenario + ' actual scalar metrics: ' + JSON.stringify(raw))
  const provenance = await request.get(root + '/exports/provenance/' + run.id)
  const manifest = await checked(provenance, 200)
  expect(manifest.run.status).toBe('succeeded')
  expect(manifest.run.mode).toBe(mode)
  expect(manifest.code.commit_sha).toBe(revision)
  expect(manifest.datasets.map((item) => item.dataset_version_id).sort()).toEqual([...ids].sort())
  expect(manifest.datasets.find((item) => item.kind === 'dem').derived_artifacts).toHaveLength(1)
  expect(manifest.stages.map((item) => item.name).sort()).toEqual([...stages].sort())
  expect(provenance.headers()['x-provenance-checksum']).toMatch(/^sha256:[0-9a-f]{64}$/)

  if (scenario === 'FROM_SCRATCH') {
    // Re-run the same immutable version IDs, config, revision and seed in a
    // new GenerationRun. Run IDs and provenance timestamps must differ;
    // geometry multisets must not.
    const replay = await checked(await request.post(root + '/runs', { data: payload }), 201)
    expect(replay.id).not.toBe(run.id)
    let replayState
    await expect.poll(async () => {
      replayState = await checked(await request.get(root + '/runs/' + replay.id), 200)
      return ['succeeded', 'failed', 'cancelled'].includes(replayState.status)
    }, { timeout: 90_000, intervals: [500, 1000, 2000] }).toBe(true)
    expect(replayState.status, JSON.stringify(replayState)).toBe('succeeded')
    for (const layer of layers) {
      const collection = await checked(await request.get(
        viewportUrl(replay.id, layer),
      ), 200)
      expect(collection.truncated).toBe(false)
      expect(collection.features.map(feature => JSON.stringify(feature.geometry)).sort(),
        'same-seed geometry: ' + layer).toEqual(geometries.get(layer))
    }
    const replayMetrics = await checked(await request.get(root + '/metric-runs/' + replay.id + '/metrics'), 200)
    expect(replayMetrics.metrics).toEqual(metrics.metrics)
    expect(replayMetrics.raw_metrics).toEqual(metrics.raw_metrics)
    expect(replayMetrics.composite_score).toBe(metrics.composite_score)
    console.log('FROM_SCRATCH: same seed geometry and score replay passed')
  }
  if (scenario === 'PLANNING_PROFILE') {
    // The earlier check already proved the automatic pin and loaded geometry.
    // Do not wait for a second manual pin (which would now unpin the result).
    await page.getByRole('button', { name: 'Генерация', exact: true }).click()
    const detail = page.locator('.run-detail')
    await expect(detail.locator('.run-status')).toHaveText('Завершён')
    await expect(detail).toContainText(run.id.slice(0, 8))
    await expect(detail.getByRole('button', { name: 'Открепить от карты' })).toBeVisible()
    expect(new URL(page.url()).searchParams.get('map_run_id')).toBe(run.id)

  }
})
}
