import { useEffect, useRef, useState, type ChangeEvent } from 'react'

import { isUuid } from './sourceLayers'
import {
  inferIngestFormat, readIngest, scheduleIngest,
  type DatasetKind, type IngestState,
} from './ingestApi'
import './upload.css'
import {
  fetchDatasetVersions,
  formatUploadSize,
  uploadArtifact,
  UploadRequestError,
  type DatasetVersionPage,
  type UploadOperation,
  type UploadProgress,
  type UploadedArtifact,
} from './uploadApi'

type UploadState = 'idle' | 'uploading' | 'processing' | 'success' | 'error' | 'cancelled'

type Props = {
  apiBase: string
  projectId: string | null
  onVersionSelect: (versionId: string) => void
  selectedVersionId?: string | null
}

export function UploadPanel({ apiBase, projectId, onVersionSelect, selectedVersionId }: Props) {
  const [file, setFile] = useState<File | null>(null)
  const [state, setState] = useState<UploadState>('idle')
  const [progress, setProgress] = useState<UploadProgress | null>(null)
  const [artifact, setArtifact] = useState<UploadedArtifact | null>(null)
  const [datasetKind, setDatasetKind] = useState<DatasetKind>('roads')
  const [ingest, setIngest] = useState<IngestState | null>(null)
  const [ingestBusy, setIngestBusy] = useState(false)
  const [ingestError, setIngestError] = useState<string | null>(null)
  const [error, setError] = useState<UploadRequestError | null>(null)
  const [versionPage, setVersionPage] = useState<DatasetVersionPage | null>(null)
  const [versionError, setVersionError] = useState<string | null>(null)
  const [versionLoading, setVersionLoading] = useState(false)
  const [versionOffset, setVersionOffset] = useState(0)
  const [versionRefresh, setVersionRefresh] = useState(0)
  const requestRef = useRef<UploadOperation | null>(null)
  const serialRef = useRef(0)
  const active = state === 'uploading' || state === 'processing'
  const validProjectId = projectId && isUuid(projectId) ? projectId : null
  const waiting = Boolean(ingest && ingest.status !== 'ready' &&
    (ingest.status !== 'failed' || ingest.retry_pending))
  const locked = active || ingestBusy || waiting

  useEffect(() => () => {
    serialRef.current += 1
    requestRef.current?.cancel()
  }, [])

  useEffect(() => {
    setVersionOffset(0)
  }, [validProjectId])

  useEffect(() => {
    if (!validProjectId) {
      setVersionPage(null)
      setVersionError(null)
      setVersionLoading(false)
      return
    }
    const controller = new AbortController()
    setVersionLoading(true)
    setVersionError(null)
    void fetchDatasetVersions(apiBase, validProjectId, controller.signal, versionOffset)
      .then((result) => {
        if (!controller.signal.aborted) setVersionPage(result)
      })
      .catch((failure: unknown) => {
        if (controller.signal.aborted) return
        setVersionPage(null)
        setVersionError(failure instanceof Error ? failure.message : String(failure))
      })
      .finally(() => {
        if (!controller.signal.aborted) setVersionLoading(false)
      })
    return () => controller.abort()
  }, [apiBase, validProjectId, versionOffset, versionRefresh])

  useEffect(() => {
    if (!ingest || !validProjectId || ingest.status === 'ready' ||
      (ingest.status === 'failed' && !ingest.retry_pending)) return
    const controller = new AbortController()
    let timer: number | undefined
    const versionId = ingest.dataset_version_id
    const owner = validProjectId
    async function poll(): Promise<void> {
      try {
        const current = await readIngest(apiBase, owner, versionId, controller.signal)
        if (controller.signal.aborted) return
        setIngest(current)
        setIngestError(null)
        if (current.status === 'ready' ||
            (current.status === 'failed' && !current.retry_pending)) {
          setVersionRefresh((value) => value + 1)
          return
        }
      } catch (caught: unknown) {
        if (controller.signal.aborted) return
        setIngestError(caught instanceof Error ? caught.message : String(caught))
      }
      if (!controller.signal.aborted) timer = window.setTimeout(() => { void poll() }, 1500)
    }
    void poll()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [apiBase, validProjectId, ingest?.dataset_version_id, ingest?.status, ingest?.retry_pending])

  function chooseFile(event: ChangeEvent<HTMLInputElement>): void {
    const next = event.target.files?.[0] ?? null
    setFile(next)
    event.target.value = ''
    if (next && inferIngestFormat(next.name) === 'geotiff') setDatasetKind('dem')
    else if (datasetKind === 'dem') setDatasetKind('roads')
    setProgress(null)
    setError(null)
    setArtifact(null)
    setIngest(null)
    setIngestError(null)
    setState('idle')
  }

  async function startImport(): Promise<void> {
    if (!file || !validProjectId || locked || ingest) return
    const format = inferIngestFormat(file.name)
    if (!format || (format === 'geotiff') !== (datasetKind === 'dem')) {
      setIngestError('Для высот нужен GeoTIFF; для остальных слоёв — векторный файл.')
      return
    }
    const serial = ++serialRef.current
    setIngestBusy(true)
    setIngestError(null)
    setError(null)
    let saved = artifact
    try {
      // If scheduling failed after upload, reuse the same artifact and manifest.
      // The backend makes that submission idempotent.
      if (!saved) {
        setState('uploading')
        setProgress(null)
        const request = uploadArtifact(apiBase, file, (value) => {
          if (serial !== serialRef.current) return
          setProgress(value)
          setState(value.phase)
        })
        requestRef.current = request
        saved = await request.promise
        if (serial !== serialRef.current) return
        setArtifact(saved)
        setState('success')
        requestRef.current = null
      }
      const scheduled = await scheduleIngest(
        apiBase, validProjectId, saved.artifact_id, datasetKind, format,
      )
      if (serial !== serialRef.current) return
      setIngest(scheduled)
      setVersionOffset(0)
      setVersionRefresh((value) => value + 1)
    } catch (failure: unknown) {
      if (serial !== serialRef.current) return
      if (saved) {
        setIngestError(failure instanceof Error ? failure.message : String(failure))
      } else {
        const requestError = failure instanceof UploadRequestError
          ? failure
          : new UploadRequestError('Неожиданная ошибка загрузки.', 'network')
        setError(requestError)
        setState(requestError.category === 'cancelled' ? 'cancelled' : 'error')
      }
    } finally {
      if (serial === serialRef.current) {
        requestRef.current = null
        setIngestBusy(false)
      }
    }
  }

  const stateMessage: Record<UploadState, string> = {
    idle: 'Выберите файл для загрузки.',
    uploading: progress?.percent === null || progress === null
      ? 'Отправка файла…' : 'Отправка: ' + progress.percent + '%',
    processing: 'Файл передан, сервер сохраняет и проверяет артефакт…',
    success: ingest?.status === 'ready' ? 'Данные готовы.' :
      ingest?.status === 'failed' && !ingest.retry_pending ? 'Импорт не завершён.' :
        'Файл сохранён. Выполняется проверка и импорт.',
    error: error?.message ?? 'Не удалось загрузить файл.',
    cancelled: 'Загрузка отменена.',
  }

  return (
    <section className="panel" aria-label="Загрузка данных">
      <div className="section-heading">
        <h2>Загрузка геоданных</h2>
      </div>
      <div className="upload-controls" aria-label="Импорт в версию данных">
        {!validProjectId && <p className="helper-text">Сначала создайте или выберите проект.</p>}
        <label>Тип данных
          <select value={datasetKind} disabled={!validProjectId || locked || Boolean(artifact)}
            onChange={(event) => setDatasetKind(event.target.value as DatasetKind)}>
            <option value="roads">Дороги</option>
            <option value="buildings">Здания</option>
            <option value="landuse">Землепользование</option>
            <option value="water">Водоёмы</option>
            <option value="facilities">Объекты инфраструктуры</option>
            <option value="constraints">Ограничения</option>
            <option value="dem">Высоты (GeoTIFF)</option>
          </select>
        </label>
        <label className="upload-file-label" htmlFor="source-upload-file">
          Файл GeoJSON, ZIP/Shapefile, GeoPackage или GeoTIFF
        </label>
        <input id="source-upload-file" type="file"
          accept=".geojson,.json,.zip,.gpkg,.tif,.tiff"
          disabled={!validProjectId || locked} onChange={chooseFile} />
        {file && <p className="helper-text">{file.name} · {formatUploadSize(file.size)}</p>}
        <div className="load-state" role="status" aria-live="polite">{stateMessage[state]}</div>
        {active && <progress aria-label="Прогресс отправки файла" className="upload-progress"
          max={100} value={progress?.percent ?? undefined} />}
        {waiting && <progress aria-label="Обработка геоданных" className="upload-progress" />}
        <div className="upload-button-row">
          {active ? <button className="button" type="button"
            onClick={() => requestRef.current?.cancel()}>Отменить отправку</button> :
            <button className="button button-primary" type="button"
              disabled={!validProjectId || !file || locked || Boolean(ingest)}
              onClick={() => { void startImport() }}>
              {ingestBusy ? 'Постановка в очередь…' : artifact ? 'Повторить импорт' : 'Загрузить и импортировать'}
            </button>}
        </div>
        {state === 'error' && <p className="warning-text">
          {error?.canRetry
            ? 'Повтор отправки выполняется вручную: сервер мог сохранить первую копию.'
            : 'Проверьте файл и ограничения сервера.'}
        </p>}
        {ingest && <p role="status" className="helper-text">
          {ingest.status === 'ready' ? 'Слой готов к генерации и просмотру на карте.' :
            ingest.retry_pending ? 'Запланирован повтор обработки.' :
              ingest.status === 'failed' ? 'Ошибка обработки. Выберите исправленный файл.' :
                'Обработка на сервере…'}
          {ingest.error_code ? ` Ошибка: ${ingest.error_code}.` : ''}
          {ingest.error_message ? ` ${ingest.error_message}` : ''}
        </p>}
        {ingestError && <p role="alert" className="form-error">{ingestError}</p>}
        {artifact && <details>
          <summary>Технические сведения о файле</summary>
          <dl className="upload-artifact-details">
            <div><dt>Artifact ID</dt><dd>{artifact.artifact_id}</dd></div>
            <div><dt>SHA-256</dt><dd>{artifact.checksum}</dd></div>
            {ingest && <div><dt>DatasetVersion</dt><dd>{ingest.dataset_version_id} · {ingest.status}</dd></div>}
          </dl>
        </details>}
      </div>
      <div className="upload-versions-heading">
        <strong>Версии данных проекта</strong>
        <button
          type="button"
          className="button"
          disabled={!validProjectId || versionLoading}
          onClick={() => setVersionRefresh((current) => current + 1)}
        >
          Обновить
        </button>
      </div>
      {!validProjectId && <p className="helper-text">Выберите проект для просмотра слоёв.</p>}
      {versionLoading && <p className="helper-text" role="status">Чтение версий…</p>}
      {versionError && <p className="form-error" role="alert">{versionError}</p>}
      {versionPage && (
        <>
          {versionPage.versions.length === 0 && (
            <p className="helper-text">Для этого проекта версий в выбранном диапазоне нет.</p>
          )}
          <ul className="upload-version-list">
            {versionPage.versions.map((version) => (
              <li key={version.id}>
                <div>
                  <strong>{version.dataset_kind} · v{version.version}</strong>
                  <span>{version.status} · {version.id.slice(0, 8)}</span>
                </div>
                <button
                  type="button"
                  className="button"
                  disabled={version.status !== 'ready'}
                  aria-pressed={selectedVersionId === version.id}
                  onClick={() => onVersionSelect(version.id)}
                  title={version.status === 'ready'
                    ? 'Открыть готовую DatasetVersion на карте'
                    : 'Версия ещё не готова к чтению'}
                >
                  Выбрать
                </button>
              </li>
            ))}
          </ul>
          <div className="upload-version-nav">
            <button className="button" disabled={versionLoading || versionOffset === 0}
              onClick={() => setVersionOffset(Math.max(0, versionOffset - 20))}>Назад</button>
            <span>{versionOffset + 1}–{versionOffset + versionPage.versions.length}</span>
            <button className="button" disabled={versionLoading || !versionPage.truncated}
              onClick={() => setVersionOffset(versionOffset + 20)}>Далее</button>
          </div>
        </>
      )}
    </section>
  )
}
