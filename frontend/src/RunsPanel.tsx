import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'

import {
  cancelRun,
  createRun,
  fetchGenerationRevision,
  retryRun,
  type RunLifecycleStatus,
  type RunState,
} from './runApi'
import { useRunPolling } from './runPolling'
import { showDevelopmentLayers, showMapMode } from './layerVisibility'
import { buildPlanningConfig, initialPlanningValues, PlanningConfigPanel } from './PlanningConfigPanel'
import { fetchDatasetVersions, type DatasetVersionInfo, type DatasetVersionPage } from './uploadApi'
import './runs.css'

type RunsPanelProps = {
  apiBase: string
  projectId: string | null
  datasetVersionId: string | null
  demoInputIds?: string[]
  onInputsChange?: (projectId: string, versions: DatasetVersionInfo[]) => void
  active: boolean
  mapRunId: string | null
  onMapRunChange: (runId: string | null) => void
}

const LABEL: Record<RunLifecycleStatus, string> = {
  queued: 'В очереди',
  running: 'Выполняется',
  succeeded: 'Завершён',
  failed: 'Ошибка',
  cancelled: 'Отменён',
}

function dateLabel(value: string | null): string {
  return value ? new Date(value).toLocaleString('ru-RU') : '—'
}

function shortId(value: string): string {
  return value.slice(0, 8)
}

function runOption(run: RunState): string {
  return `${shortId(run.id)} · ${LABEL[run.status]} · seed ${run.seed}`
}

export function RunsPanel({
  apiBase, projectId, datasetVersionId, demoInputIds, active, mapRunId, onMapRunChange, onInputsChange,
}: RunsPanelProps) {
  const [refreshKey, setRefreshKey] = useState(0)
  const { runs, truncated, loading, error } = useRunPolling(apiBase, projectId, refreshKey)
  const [selectedRunId, setSelectedRunId] = useState('')
  const autoShowRun = useRef<string | null>(null)
  const [mode, setMode] = useState<RunState['mode']>('EXPANSION')
  const [seed, setSeed] = useState('42')
  const configVersion = 'canonical-stage-configs-v5'
  const [configText, setConfigText] = useState('')
  const [customConfig, setCustomConfig] = useState(false)
  const [planningValues, setPlanningValues] = useState(initialPlanningValues)
  const [source, setSource] = useState('slope')
  const [configLoading, setConfigLoading] = useState(false)
  const [configFileError, setConfigFileError] = useState<string | null>(null)
  const [commitSha, setCommitSha] = useState(import.meta.env.VITE_GENERATION_COMMIT_SHA ?? '')
  const [revision, setRevision] = useState<string | null>(null)
  const [revisionReady, setRevisionReady] = useState(false)
  const [revisionError, setRevisionError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const [actionMessage, setActionMessage] = useState<string | null>(null)
  const [inputPage, setInputPage] = useState<DatasetVersionPage | null>(null)
  const [inputOffset, setInputOffset] = useState(0)
  const [inputRefresh, setInputRefresh] = useState(0)
  const [inputLoading, setInputLoading] = useState(false)
  const [inputError, setInputError] = useState<string | null>(null)
  const [chosenInputs, setChosenInputs] = useState<DatasetVersionInfo[]>([])
  const appliedDemo = useRef<string[] | undefined>(undefined)

  useEffect(() => {
    if (projectId) onInputsChange?.(projectId, chosenInputs)
  }, [projectId, chosenInputs, onInputsChange])

  useEffect(() => {
    if (!projectId || !active) return
    const controller = new AbortController()
    setInputLoading(true)
    setInputError(null)
    setInputPage(null)
    void fetchDatasetVersions(apiBase, projectId, controller.signal, inputOffset)
      .then((page) => {
        if (!controller.signal.aborted) setInputPage(page)
      })
      .catch((caught: unknown) => {
        if (!controller.signal.aborted) {
          setInputError(caught instanceof Error ? caught.message : String(caught))
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setInputLoading(false)
      })
    return () => controller.abort()
  }, [apiBase, projectId, active, inputOffset, inputRefresh])

  useEffect(() => {
    if (!demoInputIds || appliedDemo.current === demoInputIds || !inputPage || inputOffset !== 0) return
    const versions = inputPage.versions.filter(
      (version) => version.status === 'ready' && demoInputIds.includes(version.id),
    )
    if (versions.length === demoInputIds.length && versions.length <= 32) {
      appliedDemo.current = demoInputIds
      setChosenInputs(versions)
    }
  }, [demoInputIds, inputPage, inputOffset])

  useEffect(() => {
    if (!active) return
    const controller = new AbortController()
    setRevisionReady(false)
    setRevisionError(null)
    void fetchGenerationRevision(apiBase, controller.signal).then((result) => {
      if (controller.signal.aborted) return
      setRevision(result.commit_sha)
      if (result.commit_sha) setCommitSha(result.commit_sha)
      if (!result.commit_sha && result.required) {
        setRevisionError('Сборка сервера не содержит ревизию. Генерация недоступна.')
      } else {
        setRevisionReady(true)
      }
    }).catch((caught: unknown) => {
      if (!controller.signal.aborted) {
        setRevisionError(caught instanceof Error ? caught.message : String(caught))
      }
    })
    return () => controller.abort()
  }, [apiBase, active])

  function toggleInput(version: DatasetVersionInfo): void {
    if (version.status !== 'ready') return
    setChosenInputs((current) => current.some((item) => item.id === version.id)
      ? current.filter((item) => item.id !== version.id)
      : current.length < 32 ? [...current, version] : current)
  }

  const selected = useMemo(
    () => runs.find((run) => run.id === selectedRunId) ?? runs[0] ?? null,
    [runs, selectedRunId],
  )

  // Pin only a run created/retried here, never an unrelated historical run.
  useEffect(() => {
    const run = runs.find((item) => item.id === autoShowRun.current)
    if (!run || run.status === 'queued' || run.status === 'running') return
    autoShowRun.current = null
    if (run.status !== 'succeeded' || selectedRunId !== run.id) return
    showDevelopmentLayers()
    onMapRunChange(run.id)
    setActionMessage(`Запуск ${shortId(run.id)} завершён и показан на карте.`)
  }, [runs, selectedRunId, onMapRunChange])

  async function importConfig(file: File): Promise<void> {
    setConfigFileError(null)
    if (file.size > 1024 * 1024) {
      setConfigFileError('Файл конфигурации должен быть не больше 1 МиБ.')
      return
    }
    setConfigLoading(true)
    try {
      const content = await file.text()
      const parsed: unknown = JSON.parse(content)
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed) ||
        !('schema_version' in parsed) || parsed.schema_version !== configVersion ||
        !('stages' in parsed) || !parsed.stages || typeof parsed.stages !== 'object' ||
        Array.isArray(parsed.stages)) {
        throw new Error('Требуется полная конфигурация canonical-stage-configs-v5.')
      }
      setConfigText(content)
      setCustomConfig(true)
    } catch (caught: unknown) {
      setConfigFileError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      setConfigLoading(false)
    }
  }

  async function previewConfig(): Promise<void> {
    setActionError(null)
    setConfigLoading(true)
    try {
      const config = await buildPlanningConfig(apiBase, planningValues, source)
      setConfigText(JSON.stringify(config, null, 2))
      setCustomConfig(false)
      setConfigFileError(null)
    } catch (caught: unknown) {
      setActionError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      setConfigLoading(false)
    }
  }

  function refresh(): void {
    setRefreshKey((current) => current + 1)
  }

  async function submitCreate(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault()
    if (!projectId || chosenInputs.length === 0 || busy || configLoading || !revisionReady) return
    setActionError(null)
    setActionMessage(null)
    if (!/^\d+$/.test(seed) || !Number.isSafeInteger(Number(seed))) {
      setActionError('Seed должен быть целым неотрицательным числом.')
      return
    }
    if (!/^[0-9a-f]{40}$/.test(commitSha.trim())) {
      setActionError('Не удалось определить ревизию сборки. Проверьте технические настройки.')
      return
    }
    setBusy(true)
    try {
      let config: unknown
      if (customConfig) {
        try {
          config = JSON.parse(configText)
        } catch {
          throw new Error('Конфигурация должна быть корректным JSON-объектом.')
        }
        if (!config || Array.isArray(config) || typeof config !== 'object') {
          throw new Error('Конфигурация должна быть JSON-объектом.')
        }
      } else {
        // Always build from current fields; an old preview is never submitted silently.
        config = await buildPlanningConfig(apiBase, planningValues, source)
        setConfigText(JSON.stringify(config, null, 2))
      }
      const run = await createRun(apiBase, projectId, {
        mode,
        seed: Number(seed),
        dataset_version_ids: chosenInputs.map((item) => item.id),
        config_json: config as Record<string, unknown>,
        config_schema_version: configVersion,
        commit_sha: commitSha.trim(),
      })
      autoShowRun.current = run.id
      setSelectedRunId(run.id)
      setActionMessage(`Запуск ${shortId(run.id)} поставлен в очередь.`)
      refresh()
    } catch (caught: unknown) {
      setActionError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      setBusy(false)
    }
  }

  async function act(kind: 'cancel' | 'retry'): Promise<void> {
    if (!projectId || !selected || busy) return
    setBusy(true)
    setActionError(null)
    setActionMessage(null)
    try {
      const result = kind === 'cancel'
        ? await cancelRun(apiBase, projectId, selected.id)
        : await retryRun(apiBase, projectId, selected.id)
      if (kind === 'retry') autoShowRun.current = result.id
      setSelectedRunId(result.id)
      setActionMessage(
        kind === 'cancel'
          ? result.status === 'running'
            ? 'Запрос отмены сохранён. Worker завершит запуск на безопасной границе.'
            : `Текущее состояние: ${LABEL[result.status]}.`
          : `Создан или найден повторный запуск ${shortId(result.id)}; исходный не изменён.`,
      )
      refresh()
    } catch (caught: unknown) {
      setActionError(caught instanceof Error ? caught.message : String(caught))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="panel run-panel" aria-label="Управление генерацией">
      <div className="section-heading">
        <h2>Генерация района</h2>
      </div>
      <form className="run-form" noValidate onSubmit={(event) => { void submitCreate(event) }}>
        <label>
          Режим
          <select value={mode} onChange={(event) => {
            const next = event.target.value as RunState['mode']
            setMode(next)
            // Use the recommended profile when changing the planning mode.
            setPlanningValues(current => ({
              ...current, road_geometry_profile: next === 'EXPANSION' ? 'integrated' : 'straight',
            }))
          }}>
            <option value="EXPANSION">Расширение города</option>
            <option value="FROM_SCRATCH">С нуля</option>
          </select>
        </label>
        <PlanningConfigPanel values={planningValues} source={source}
          disabled={!projectId || busy || configLoading || customConfig}
          onChange={setPlanningValues} onSourceChange={setSource} />
        {customConfig && <p className="warning-text">Используется импортированный или отредактированный JSON вместо полей района.</p>}
        {revisionError && <p role="alert" className="form-error">{revisionError}</p>}
        <fieldset className="run-inputs" disabled={!projectId || busy}>
          <legend>Исходные данные генерации ({chosenInputs.length}/32)</legend>
          <p className="helper-text">
            Выберите готовые версии всех необходимых слоёв. Отмеченные векторные слои отображаются вместе на карте.
          </p>
          <button type="button" className="button" disabled={inputLoading}
            onClick={() => setInputRefresh((value) => value + 1)}>Обновить исходные данные</button>
          {inputLoading && <p role="status" className="helper-text">Загрузка наборов данных…</p>}
          {inputError && <p role="alert" className="form-error">{inputError}</p>}
          {inputPage?.versions.length === 0 && <p className="helper-text">На этой странице нет наборов данных.</p>}
          <div className="run-input-options">
          {inputPage?.versions.map((version) => {
            const checked = chosenInputs.some((item) => item.id === version.id)
            return (
              <label className="run-input-option" key={version.id}>
                <input type="checkbox" checked={checked}
                  disabled={version.status !== 'ready' || (!checked && chosenInputs.length >= 32)}
                  onChange={() => toggleInput(version)} />
                <span>{version.dataset_kind} · v{version.version} · {shortId(version.id)} · {version.status}
                  {version.id === datasetVersionId ? ' · на карте' : ''}</span>
              </label>
            )
          })}
          </div>
          <div className="upload-version-nav">
            <button type="button" className="button" disabled={inputLoading || inputOffset === 0}
              onClick={() => setInputOffset((value) => Math.max(0, value - 20))}>Назад</button>
            <span>Страница {Math.floor(inputOffset / 20) + 1}</span>
            <button type="button" className="button" disabled={inputLoading || !inputPage?.truncated}
              onClick={() => setInputOffset((value) => value + 20)}>Далее</button>
          </div>
          {chosenInputs.length > 0 && <ul className="run-input-selected">
            {chosenInputs.map((version) => <li key={version.id}>
              <span>{version.dataset_kind} · v{version.version} · {shortId(version.id)}</span>
              <button type="button" className="button" aria-label={`Удалить ${version.id}`}
                onClick={() => toggleInput(version)}>Убрать</button>
            </li>)}
          </ul>}
        </fieldset>
        <details className="run-advanced">
          <summary>Технические настройки и JSON</summary>
        <label>
          Seed
          <input type="number" min="0" max="9223372036854775807" step="1" value={seed}
            onChange={(event) => setSeed(event.target.value)} required />
        </label>
        <label>
          Версия схемы config
          <input value={configVersion} readOnly />
        </label>
        <label>
          Исполняемый commit SHA (40 hex)
          <input value={commitSha} pattern="[0-9a-f]{40}" maxLength={40}
            onChange={(event) => setCommitSha(event.target.value)} readOnly={revision !== null}
            placeholder="Commit worker-сборки" required />
          {revisionReady && !revision && <span className="helper-text">Локальная сборка: ревизия не подтверждена сервером.</span>}
        </label>
        <label>
          Импорт конфигурации (.json)
          <input type="file" accept=".json,application/json" disabled={busy || configLoading}
            onChange={(event) => {
              const file = event.target.files?.[0]
              event.target.value = ''
              if (file) void importConfig(file)
            }} />
        </label>
        {configFileError && <p className="form-error" role="alert">{configFileError}</p>}
        <label>
          Полная конфигурация (JSON)
          <textarea rows={4} value={configText} placeholder="Вставьте полную конфигурацию v5"
            onChange={(event) => { setConfigText(event.target.value); setCustomConfig(true) }}
            disabled={configLoading || busy} spellCheck={false} />
        </label>
          <button type="button" className="button" disabled={!projectId || busy || configLoading}
            onClick={() => { void previewConfig() }}>Сформировать конфигурацию</button>
          {customConfig && <button type="button" className="button" disabled={busy || configLoading}
            onClick={() => { setCustomConfig(false); setConfigText(''); setConfigFileError(null) }}>
            Использовать параметры района
          </button>}
        </details>
        <p className="helper-text">Конфигурация строится автоматически при запуске. {customConfig ? 'Выбран ручной JSON.' : 'Технические настройки можно оставить без изменений.'}</p>
        <button className="button button-primary" disabled={!projectId || chosenInputs.length === 0 || busy || configLoading || !revisionReady}
          type="submit">{busy ? 'Подготовка запуска…' : 'Создать запуск'}</button>
      </form>

      <div className="run-list-header">
        <strong>Запуски проекта</strong>
        <button className="button" type="button" onClick={refresh} disabled={!projectId || busy}>
          Обновить
        </button>
      </div>
      {loading && <p className="helper-text" role="status">Загружаю состояния из PostgreSQL…</p>}
      {error && <p className="form-error" role="alert">{error}</p>}
      {truncated && <p className="warning-text">Показаны 50 последних записей. Список ограничен.</p>}
      <label className="run-selector">
        Выбранный запуск
        <select value={selected?.id ?? ''} disabled={runs.length === 0}
          onChange={(event) => {
            autoShowRun.current = null
            setSelectedRunId(event.target.value)
          }}>
          {runs.length === 0 && <option value="">Нет запусков</option>}
          {runs.map((run) => <option value={run.id} key={run.id}>{runOption(run)}</option>)}
        </select>
      </label>

      {selected && (
        <div className="run-detail" aria-live="polite">
          <div className="run-state-heading">
            <strong className={`run-status run-status-${selected.status}`}>{LABEL[selected.status]}</strong>
            <code title={selected.id}>{shortId(selected.id)}</code>
          </div>
          <p className="helper-text">
            {selected.mode} · seed {selected.seed} · создан {dateLabel(selected.created_at)}
          </p>
          {selected.rerun_source_id && <p className="helper-text">
            Повтор исходного запуска: {shortId(selected.rerun_source_id)}
          </p>}
          <p className="helper-text">
            Job: {selected.job ? `${LABEL[selected.job.status]} · попыток ${selected.job.attempt_count}/${selected.job.max_attempts}` : 'нет записи'}
          </p>
          {selected.job?.cancel_requested_at && <p className="warning-text">
            Отмена запрошена: {dateLabel(selected.job.cancel_requested_at)}
          </p>}
          {selected.error_message && <p className="form-error">{selected.error_message}</p>}
          {selected.job?.error_code && <p className="form-error">
            {selected.job.error_class}: {selected.job.error_code}
          </p>}
          <div className="run-actions">
            <button className="button" type="button"
              disabled={!['succeeded', 'failed'].includes(selected.status)}
              aria-pressed={mapRunId === selected.id}
              onClick={() => {
                autoShowRun.current = null
                if (mapRunId !== selected.id) {
                  if (selected.status === 'succeeded') showDevelopmentLayers()
                  else if (selected.status === 'failed') showMapMode('validation')
                }
                onMapRunChange(mapRunId === selected.id ? null : selected.id)
              }}>
              {mapRunId === selected.id ? 'Открепить от карты'
                : selected.status === 'failed' ? 'Показать диагностику на карте' : 'Показать на карте'}
            </button>
            <button className="button" type="button" disabled={busy || !selected.job
              || !['queued', 'running'].includes(selected.status)
              || selected.job.cancel_requested_at !== null}
              onClick={() => { void act('cancel') }}>Отменить</button>
            <button className="button" type="button" disabled={busy
              || !['failed', 'cancelled'].includes(selected.status)}
              onClick={() => { void act('retry') }}>Повторить</button>
          </div>
          {selected.status === 'failed' && <p className="warning-text">
            Доступны только сохранённые результаты этапов. Это не успешная генерация.
          </p>}
          <div className="run-progress-summary">
            <span>Выполнено этапов</span><strong>{selected.stages.filter(stage => stage.status === 'succeeded').length} / 12</strong>
            <progress max={12} value={selected.stages.filter(stage => stage.status === 'succeeded').length} aria-label="Выполнено этапов" />
          </div>
          <details className="run-advanced" open={selected.status === 'failed'}>
            <summary>Подробности этапов · {selected.stages.length}</summary>
          {selected.stages.length === 0 && <p className="helper-text">
            Worker ещё не опубликовал прогресс этапов.
          </p>}
          <ol className="run-stage-list">
            {selected.stages.map((stage) => (
              <li key={stage.stage_name}>
                <span><strong>{stage.stage_name}</strong><small>{stage.status} · v{stage.stage_version}</small></span>
                <progress max={100} value={stage.progress_percent}
                  aria-label={`${stage.stage_name}: ${stage.progress_percent}%`} />
                <small>{stage.progress_percent}%</small>
                {stage.diagnostics?.map((diagnostic, index) => (
                  <small key={diagnostic.code + ':' + index}
                    className={diagnostic.level === 'WARNING' ? 'warning-text' : 'helper-text'}
                    style={{ gridColumn: '1 / -1' }}>
                    {diagnostic.message}
                  </small>
                ))}
              </li>
            ))}
          </ol>
          </details>
        </div>
      )}
      {actionError && <p className="form-error" role="alert">{actionError}</p>}
      {actionMessage && <p className="load-state load-state-ready" role="status">{actionMessage}</p>}
    </section>
  )
}
