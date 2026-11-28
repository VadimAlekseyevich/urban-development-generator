import { type WorkspaceView } from './workspaceContext'

const NAV_VIEWS: readonly WorkspaceView[] = ['data', 'generation', 'map', 'analysis']
const TITLES: Record<WorkspaceView, string> = {
  data: 'Данные', map: 'Карта', generation: 'Генерация', analysis: 'Анализ',
}

type Props = {
  active: WorkspaceView
  onChange: (next: WorkspaceView) => void
  projectId: string | null
  datasetVersionId: string | null
  runId: string | null
}

export function WorkspaceTabs({ active, onChange, projectId, datasetVersionId, runId }: Props) {
  return (
    <div className="workspace-navigation">
      <nav className="workspace-tabs" aria-label="Разделы рабочего пространства">
        {NAV_VIEWS.map((view, index) => (
          <button key={view} type="button" className="workspace-tab"
            aria-current={view === active ? 'page' : undefined}
            aria-label={TITLES[view]} onClick={() => onChange(view)}>
            <span className="workspace-tab-number" aria-hidden="true">{index + 1}</span>
            {TITLES[view]}</button>
        ))}
      </nav>
      <div className="workspace-context-summary" aria-live="polite">
        <span>Проект: {projectId ? projectId.slice(0, 8) : 'не выбран'}</span>
        <span>Версия: {datasetVersionId ? datasetVersionId.slice(0, 8) : 'не выбрана'}</span>
        <span>Запуск: {runId ? runId.slice(0, 8) : 'не закреплён'}</span>
      </div>
    </div>
  )
}
