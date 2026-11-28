import { useEffect, useState } from 'react'
import type { Bounds } from './sourceLayers'
import { DEFAULT_RYAZAN_AREA } from './territorySelection'

type DemoState = {
  status: 'idle' | 'preparing' | 'importing' | 'ready' | 'failed' | 'interrupted'
  attempt_id?: string
  bbox?: Bounds
  project_id?: string
  dataset_version_ids?: string[]
  error?: string
  warnings?: string[]
  layers_total?: number
  layers_ready?: number
  log_tail?: string
}

type Props = {
  apiBase: string
  onOpen: (projectId: string, versionIds: string[]) => void
  bounds: Bounds
  mapReady: boolean
  drawing: boolean
  drawingHint: string
  drawError: string | null
  onDraw: () => void
  onCancelDraw: () => void
  onSelectBounds: (bounds: Bounds) => void
}

const LABELS: Record<DemoState['status'], string> = {
  idle: 'Данные ещё не подготовлены.',
  preparing: 'Скачивание и подготовка геоданных…',
  importing: 'Импорт данных в проект…',
  ready: 'Данные готовы. Можно переходить к генерации.',
  failed: 'Не удалось подготовить проект.',
  interrupted: 'Подготовка прервана перезапуском сервера.',
}

export function LocalDemoPanel({ apiBase, onOpen, bounds, mapReady, drawing, drawingHint,
  drawError, onDraw, onCancelDraw, onSelectBounds }: Props) {
  const [state, setState] = useState<DemoState | null>(null)
  const [disabled, setDisabled] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const url = apiBase.replace(/\/$/, '') + '/local-demo/ryazan'
  useEffect(() => {
    const controller = new AbortController()
    let timer: number | undefined
    async function poll() {
      try {
        const response = await fetch(url, { signal: controller.signal })
        if (controller.signal.aborted) return
        if (response.status === 404) {
          setDisabled(true)
          return
        }
        if (!response.ok) throw new Error('HTTP ' + response.status)
        const next = await response.json() as DemoState
        if (!controller.signal.aborted) {
          setState(next)
          setError(null)
        }
      } catch (caught) {
        if (!controller.signal.aborted) setError(String(caught))
      }
      if (!controller.signal.aborted) timer = window.setTimeout(() => { void poll() }, 3000)
    }
    void poll()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [url])

  async function start() {
    if (busy || drawing) return
    setBusy(true)
    setError(null)
    try {
      const response = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm: true, bbox: bounds }),
      })
      if (!response.ok) throw new Error('HTTP ' + response.status + ': ' + (await response.text()).slice(0, 200))
      setState(await response.json() as DemoState)
    } catch (caught) {
      setError(String(caught))
    } finally {
      setBusy(false)
    }
  }

  if (disabled) return null
  const running = state?.status === 'preparing' || state?.status === 'importing'
  const sameArea = (state?.bbox ?? DEFAULT_RYAZAN_AREA).every((value, i) => value === bounds[i])
  const ready = state?.status === 'ready' && sameArea && Boolean(state.project_id && state.dataset_version_ids?.length)
  return (
    <section className="panel" aria-label="Реальные данные Рязани">
      <div className="section-heading">
        <h2>Быстрый старт: Рязань</h2>
      </div>
      <p className="helper-text">
        Выберите участок Рязани. Дороги, здания, землепользование и высоты из реальных
        источников. Первое скачивание OSM может занимать значительное время и место на диске.
      </p>
      <div className="upload-button-row">
        <button className="button" type="button" disabled={!mapReady || busy || running}
          onClick={drawing ? onCancelDraw : onDraw}>
          {drawing ? 'Отменить выбор' : 'Выбрать участок на карте'}
        </button>
        <button className="button" type="button" disabled={!mapReady || busy || running}
          onClick={() => onSelectBounds(DEFAULT_RYAZAN_AREA)}>Пример участка</button>
      </div>
      {state?.bbox && !sameArea && <button type="button" className="button"
        disabled={!mapReady || busy || drawing} onClick={() => onSelectBounds(state.bbox!)}>
        Последний выбранный участок
      </button>}
      {drawing && <p className="helper-text" role="status">{drawingHint}</p>}
      {drawError && <p role="alert" className="form-error">{drawError}</p>}
      <p className="helper-text">Участок: {bounds.map(value => value.toFixed(5)).join(', ')}</p>
      <p role="status" className="helper-text">
        {state?.status === 'ready' && !sameArea ? 'Выбран новый участок. Предыдущий проект сохранён.' :
          state ? LABELS[state.status] : 'Проверка готовности…'}
      </p>
      {running && (state?.layers_total
        ? <progress aria-label="Импорт слоёв" max={state.layers_total} value={state.layers_ready ?? 0} />
        : <progress aria-label="Подготовка данных" />)}
      {state?.layers_total !== undefined && <p className="helper-text">
        Готовые слои: {state.layers_ready ?? 0} из {state.layers_total}
      </p>}
      {error && <p role="alert" className="form-error">{error}</p>}
      {state?.error && <p role="alert" className="form-error">{state.error}</p>}
      {running && state?.log_tail && <p className="helper-text" role="status">
        {state.log_tail.trim().split('\n').slice(-1)[0]}
      </p>}
      {state?.attempt_id && (state.error || state.log_tail) && <details>
        <summary>Журнал попытки</summary>
        <p className="helper-text">
          storage/demo/browser/attempts/{state.attempt_id}/process.log
        </p>
        {state.log_tail && <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
          {state.log_tail}
        </pre>}
        {state.error && <p className="helper-text">
          Повтор создаёт новый проект, если прежний импорт не завершён.
        </p>}
      </details>}
      {ready && state?.project_id && state.dataset_version_ids && <button
        className="button button-primary" type="button" disabled={drawing || busy}
        onClick={() => onOpen(state.project_id!, state.dataset_version_ids!)}>
        Открыть проект и перейти к генерации
      </button>}
      {!ready && <button className="button button-primary" type="button"
        disabled={!state || busy || running || drawing} onClick={() => { void start() }}>
        {state?.status === 'failed' || state?.status === 'interrupted'
          ? 'Повторить подготовку' : 'Загрузить данные Рязани'}
      </button>}
      {ready && <p className="helper-text">
        Источники: © OpenStreetMap contributors (ODbL), Copernicus DEM.
        Отсутствие объектов в OSM не означает отсутствие ограничений.
      </p>}
    </section>
  )
}
