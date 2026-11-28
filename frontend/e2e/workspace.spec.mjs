import { test, expect } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, resolve } from 'node:path'

const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
const apiBase = process.env.E2E_API_BASE_URL ?? 'http://localhost:8000/api/v1'

// Only replace the public background map style. ALL application API calls, binary
// upload, SQL/PostGIS reads, outbox run creation, comparison and CSV are real.
const offlineStyle = {
  version: 8,
  name: 'isolated E2E background',
  sources: {},
  layers: [{ id: 'background', type: 'background', paint: { 'background-color': '#e8eef4' } }],
}

test('create → ready fixture → run → inspect → compare → CSV export', async ({ page }) => {
  await page.route('https://demotiles.maplibre.org/style.json', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(offlineStyle) })
  })

  // Actual project creation through browser and API.
  await page.goto('/')
  await expect(page.locator('.workspace-brand .status-online')).toBeVisible()
  const projectName = 'E2E Browser Acceptance ' + Date.now()
  const projectForm = page.locator('.workspace-create-project')
  await projectForm.getByText('Название').locator('..').locator('input').fill(projectName)
  await projectForm.getByText('Метрический EPSG / working SRID').locator('..').locator('input').fill('32637')
  await projectForm.getByRole('button', { name: 'Создать проект' }).click()
  await expect(page.locator('.workspace-project-item[aria-pressed="true"]')).toContainText(projectName)

  const projectId = new URL(page.url()).searchParams.get('project_id')
  expect(projectId).toMatch(/^[0-9a-f-]{36}$/)

  // The separate ingest.spec verifies actual multipart upload and worker import.
  // This comparison fixture is limited to persisted example outputs.
  const upload = page.locator('section[aria-label="Загрузка данных"]')
  const fixtureText = execFileSync('docker', [
    'compose', 'exec', '-T', '-e', 'UDG_E2E_FIXTURE=1',
    'api', 'uv', 'run', 'python', '-m', 'scripts.seed_browser_e2e',
    '--project-id', projectId,
  ], { cwd: repoRoot, encoding: 'utf8', timeout: 60_000 })
  const fixture = JSON.parse(fixtureText.trim())
  expect(fixture.run_ids).toHaveLength(2)

  await upload.getByRole('button', { name: 'Обновить' }).click()
  const readyVersion = upload.locator('.upload-version-list li').filter({ hasText: 'roads · v1' })
  await expect(readyVersion).toBeVisible()
  await expect(readyVersion).toContainText('ready')
  await readyVersion.getByRole('button', { name: 'Выбрать' }).click()
  await expect(page.locator('.workspace-context-summary')).toContainText(fixture.version_id.slice(0, 8))

  // Reload exercises permalink restoration and refreshes the project boundary.
  const roadResponse = page.waitForResponse((response) =>
    response.url().includes('/source-layers/roads/geojson') &&
    response.url().includes(fixture.version_id) && response.status() === 200,
  )
  await page.reload()
  const roads = await (await roadResponse).json()
  expect(roads.features.some((item) => item.properties.name === 'E2E Avenue')).toBe(true)
  await expect(page.locator('section.map-shell')).toBeVisible()
  await expect(page.locator('.layer-tree-panel')).toContainText('Слои карты')
  await expect(page.locator('.layer-tree-panel')).toContainText('Существующие здания')
  await expect(page.locator('[data-map-panel="buildings"]')).not.toHaveAttribute('open', '')
  await page.locator('[data-map-panel="buildings"] > summary').click()
  await expect(page.locator('.buildings-panel')).toBeVisible()
  await page.locator('[data-map-panel="buildings"] > summary').click()
  await expect(page.locator('.buildings-panel')).toBeHidden()

  await expect(page.getByRole('group', { name: 'Режим карты' }).getByRole('button', { name: 'Исходные' })).toHaveAttribute('aria-pressed', 'true')
  // Real MapLibre feature selection with a fully offline base style.
  await page.waitForTimeout(650) // the source boundary fitBounds animation is 450ms
  const canvas = page.locator('.maplibregl-canvas')
  await expect(canvas).toBeVisible()
  const bounds = await canvas.boundingBox()
  expect(bounds).not.toBeNull()
  await canvas.click({ position: { x: bounds.width / 2, y: bounds.height / 2 } })
  await expect(page.locator('.inspector-panel')).toContainText('E2E Avenue')
  await expect(page.getByRole('region', { name: 'Выбранный объект' })).toContainText('E2E Avenue')
  await page.getByRole('button', { name: 'Закрыть сведения об объекте' }).click()
  await expect(page.getByRole('region', { name: 'Выбранный объект' })).toHaveCount(0)

  // Submit a genuine queued generation job; test does not fabricate worker success.
  await page.getByRole('button', { name: 'Генерация' }).click()
  const planning = page.locator('.planning-config')
  const runForm = page.locator('.run-form')
  await runForm.getByText('Технические настройки и JSON', { exact: true }).click()
  await planning.getByLabel('Жилая зона, %').fill('50')
  await expect(planning.locator('.form-error')).toContainText('Сумма зон: 90%')
  await expect(planning.locator('.planning-zone-bar')).toHaveCount(0)
  await runForm.getByRole('button', { name: 'Сформировать конфигурацию' }).click()
  await expect(page.getByText('Сумма долей зон должна равняться 100%.')).toBeVisible()
  await planning.getByLabel('Смешанная зона, %').fill('30')
  await expect(planning.locator('.planning-total')).toContainText('100%')
  await expect(planning.locator('.planning-zone-bar span')).toHaveCount(4)
  await planning.getByLabel('Этажность', { exact: true }).fill('6')
  const buildingProfile = planning.getByRole('combobox', { name: 'Типы зданий', exact: true })
  const infrastructureProfile = planning.getByRole('combobox', { name: 'Инфраструктура', exact: true })
  await expect(buildingProfile).toHaveValue('point')
  await expect(infrastructureProfile).toHaveValue('clinic')
  await buildingProfile.selectOption('mixed')
  await infrastructureProfile.selectOption('clinic_school')
  await expect(buildingProfile).toHaveValue('mixed')
  await expect(infrastructureProfile).toHaveValue('clinic_school')
  const roadGeometry = planning.getByRole('combobox', { name: 'Геометрия дорог', exact: true })
  await expect(roadGeometry).toHaveValue('street_gaps')
  const utility = planning.getByRole('checkbox', { name: /Учитывать существующую сеть/ })
  await expect(utility).toBeChecked()
  const defaultPreview = page.waitForResponse(response =>
    response.url().endsWith('/generation/planning-config') && response.request().method() === 'POST')
  await runForm.getByRole('button', { name: 'Сформировать конфигурацию' }).click()
  const defaultConfig = (await (await defaultPreview).json()).stages.roads.config
  expect(defaultConfig.screen_existing_street_access).toBe(true)
  expect(defaultConfig.fixed_attachment_policy.prefer_street_extensions).toBe(true)
  expect(defaultConfig.fixed_attachment_policy.prefer_aligned_component_gaps).toBe(true)
  expect(defaultConfig.growth_policy.use_existing_network_utility).toBe(true)
  await runForm.getByLabel('Режим').selectOption('FROM_SCRATCH')
  await expect(roadGeometry).toHaveValue('straight')
  await expect(utility).not.toBeChecked()
  await runForm.getByLabel('Режим').selectOption('EXPANSION')
  await expect(roadGeometry).toHaveValue('street_gaps')
  await roadGeometry.selectOption('street_first')
  await expect(roadGeometry).toHaveValue('street_first')
  const streetPreview = page.waitForResponse(response =>
    response.url().endsWith('/generation/planning-config') && response.request().method() === 'POST')
  await runForm.getByRole('button', { name: 'Сформировать конфигурацию' }).click()
  const streetConfig = await (await streetPreview).json()
  expect(streetConfig.stages.roads.config.screen_existing_street_access).toBe(true)
  await roadGeometry.selectOption('street_extend')
  const extendPreview = page.waitForResponse(response =>
    response.url().endsWith('/generation/planning-config') && response.request().method() === 'POST')
  await runForm.getByRole('button', { name: 'Сформировать конфигурацию' }).click()
  const extendConfig = await (await extendPreview).json()
  expect(extendConfig.stages.roads.config.fixed_attachment_policy.prefer_street_extensions).toBe(true)
  await roadGeometry.selectOption('street_gaps')
  const gapsPreview = page.waitForResponse(response =>
    response.url().endsWith('/generation/planning-config') && response.request().method() === 'POST')
  await runForm.getByRole('button', { name: 'Сформировать конфигурацию' }).click()
  const gapsConfig = await (await gapsPreview).json()
  expect(gapsConfig.stages.roads.config.fixed_attachment_policy.prefer_aligned_component_gaps).toBe(true)
  await expect(utility).toBeChecked()
  await utility.uncheck()
  await utility.check()
  const utilityPreview = page.waitForResponse(response =>
    response.url().endsWith('/generation/planning-config') && response.request().method() === 'POST')
  await runForm.getByRole('button', { name: 'Сформировать конфигурацию' }).click()
  const utilityConfig = await (await utilityPreview).json()
  expect(utilityConfig.stages.roads.config.growth_policy.use_existing_network_utility).toBe(true)
  await utility.uncheck()
  await roadGeometry.selectOption('grid')
  const previewResponse = page.waitForResponse((response) =>
    response.url().endsWith('/generation/planning-config') && response.request().method() === 'POST',
  )
  await runForm.getByRole('button', { name: 'Сформировать конфигурацию' }).click()
  const preview = await previewResponse
  expect(preview.status()).toBe(200)
  const profile = await preview.json()
  expect(profile.stages.roads.config.geometry_simplification_cell_fraction).toBe(0)
  expect(profile.stages.roads.config.straighten_routes_before_noding).toBe(false)
  expect(profile.stages.roads.config.growth_policy.use_existing_network_utility).toBe(false)

  expect(profile.stages.buildings.config.attributes.rules[0].min_floors).toBe(6)
  expect(profile.stages.buildings.config.building.archetypes.map(item => item.archetype))
    .toEqual(['point', 'bar'])
  expect(profile.stages.infrastructure.config.infrastructure_types.map(item => item.code))
    .toContain('school.general')
  await expect(runForm.locator('textarea')).toHaveValue(JSON.stringify(profile, null, 2))
  const inputs = runForm.getByRole('group', { name: /Исходные данные генерации/ })
  await expect(inputs.getByRole('checkbox', { name: /constraints.*uploaded/ })).toBeDisabled()
  const roadsInput = inputs.getByRole('checkbox', { name: /roads.*ready/ })
  const landuseInput = inputs.getByRole('checkbox', { name: /landuse.*ready/ })
  await roadsInput.check()
  const landuseResponse = page.waitForResponse(response => response.ok() &&
    response.url().includes(fixture.landuse_version_id + '/source-layers/landuse/geojson'))
  await landuseInput.check()
  await landuseResponse
  await expect(inputs.locator('legend')).toContainText('2/32')
  await expect(inputs.locator('.run-input-selected li')).toHaveCount(2)
  const revision = execFileSync('git', ['rev-parse', 'HEAD'], { cwd: repoRoot, encoding: 'utf8' }).trim()
  const revisionInput = runForm.locator('input[pattern="[0-9a-f]{40}"]')
  await expect(revisionInput).toHaveValue(revision)
  await expect(revisionInput).not.toBeEditable()
  const configText = execFileSync('docker', [
    'compose', 'exec', '-T', 'api', 'uv', 'run', '--no-dev',
    'python', '-m', 'scripts.generation_smoke_config',
  ], { cwd: repoRoot, encoding: 'utf8', timeout: 60_000 })
  await runForm.getByLabel('Импорт конфигурации (.json)').setInputFiles({
    name: 'invalid-config.json', mimeType: 'application/json', buffer: Buffer.from('{}'),
  })
  await expect(runForm.getByText('Требуется полная конфигурация canonical-stage-configs-v5.')).toBeVisible()
  await runForm.getByLabel('Импорт конфигурации (.json)').setInputFiles({
    name: 'generation-config.json', mimeType: 'application/json', buffer: Buffer.from(configText.trim()),
  })
  await expect(runForm.locator('textarea')).toHaveValue(configText.trim())
  await expect(planning).toHaveAttribute('disabled', '')
  await expect(planning.getByLabel('Этажность', { exact: true })).toBeDisabled()
  await expect(runForm.getByText('Используется импортированный или отредактированный JSON вместо полей района.')).toBeVisible()
  const createRunResponse = page.waitForResponse((response) =>
    response.request().method() === 'POST' &&
    response.url().endsWith('/projects/' + projectId + '/runs'),
  )
  await runForm.getByRole('button', { name: 'Создать запуск' }).click()
  const runResponse = await createRunResponse
  expect(runResponse.status()).toBe(201)
  expect(runResponse.request().postDataJSON().dataset_version_ids.sort()).toEqual(
    [fixture.version_id, fixture.landuse_version_id].sort(),
  )
  const pendingRun = await runResponse.json()
  expect(pendingRun.project_id).toBe(projectId)
  expect(pendingRun.job?.id).toBeTruthy()
  await expect(page.locator('.run-panel')).toContainText(pendingRun.id.slice(0, 8))

  // A failed run's persisted diagnostics must pin the exact owner, not a prior success.
  await page.locator('.run-selector select').selectOption(fixture.failed_run_id)
  const failedDetail = page.locator('.run-detail')
  await expect(failedDetail.locator('.run-status')).toHaveText('Ошибка')
  await failedDetail.getByRole('button', { name: 'Показать диагностику на карте' }).click()
  await expect(page.locator('.workspace-context-summary')).toContainText(fixture.failed_run_id.slice(0, 8))
  await page.getByRole('button', { name: 'Карта', exact: true }).click()
  await page.locator('[data-map-panel="validation"] > summary').click()
  const validationPanel = page.locator('.violations-panel')
  await expect(validationPanel.locator('select')).toHaveValue(fixture.failed_run_id)
  await expect(validationPanel.locator('select')).toBeDisabled()
  await expect(validationPanel.locator('.violations-list')).toContainText('roads.disconnected_components')
  await expect(validationPanel).toContainText(fixture.failed_run_id.slice(0, 8))
  expect(new URL(page.url()).searchParams.get('map_run_id')).toBe(fixture.failed_run_id)

  // Compare two persisted, canonical successful runs without any response mocks.
  await page.getByRole('button', { name: 'Анализ' }).click()
  await page.locator('[data-analysis-panel="compare"] > summary').click()
  const compare = page.locator('section.compare-panel')
  await compare.getByRole('button', { name: 'Обновить' }).click()
  await expect(compare.locator('.compare-option')).toHaveCount(2)
  await compare.locator('.compare-option').filter({ hasText: 'seed 71' }).getByRole('checkbox').check()
  await compare.locator('.compare-option').filter({ hasText: 'seed 72' }).getByRole('checkbox').check()
  await compare.getByRole('button', { name: /Сравнить 2/ }).click()
  await expect(compare.locator('.compare-result')).toContainText('Composite score')
  await expect(compare.locator('.compare-result')).toContainText('land.developed_area_m2')
  await expect(page.locator('.workspace-context-summary')).toContainText(fixture.run_ids[0].slice(0, 8))

  const downloadPromise = page.waitForEvent('download')
  await compare.getByRole('button', { name: 'Скачать CSV сравнения' }).click()
  const download = await downloadPromise
  expect(download.suggestedFilename()).toBe('raw-metrics-2-runs.csv')
  const csvText = readFileSync(await download.path(), 'utf8')
  expect(csvText).toContain('land.developed_area_m2')
  expect(csvText).toContain(fixture.run_ids[0])
  expect(csvText).toContain(fixture.run_ids[1])
  expect(csvText).toContain(projectId)
})
