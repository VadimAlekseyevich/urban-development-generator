# Курсовая — минимальный сервис (CW-01)

Пока доступны только страница статуса и GET /api/health. Карта, импорт, генерация и хранение ещё не реализованы. Активный план: [#229](https://github.com/VadimAlekseyevich/urban-development-generator/issues/229).

## Запуск из корня репозитория

Нужен Python 3.12. Linux:

```bash
python3.12 -m venv .venv-coursework
source .venv-coursework/bin/activate
python -m pip install --only-binary=:all: --no-deps -r coursework/requirements.lock
python -m pip check
python -m coursework
```

Windows PowerShell (команды для будущей проверки на целевом ПК):

```powershell
py -3.12 -m venv .venv-coursework
.\.venv-coursework\Scripts\python.exe -m pip install --only-binary=:all: --no-deps -r coursework/requirements.lock
.\.venv-coursework\Scripts\python.exe -m pip check
.\.venv-coursework\Scripts\python.exe -m coursework
```

Открыть http://127.0.0.1:8000/; API: http://127.0.0.1:8000/api/health. Остановить Ctrl+C. Не запускать одновременно с legacy на том же порту. Docker, Node, .env и внешние сервисы не нужны.

## Проверки в отдельном venv

```bash
python3.12 -m venv .venv-coursework-dev
source .venv-coursework-dev/bin/activate
python -m pip install --only-binary=:all: --no-deps -r coursework/requirements-dev.lock
python -m pip check
python -c "import osmium, shapely, pyproj; assert osmium.SimpleHandler"
python -m ruff check coursework
python -m pytest coursework/tests
```

Тест subprocess использует порт 8000, поэтому сначала остановить сервис. CI на main: [Coursework CI](https://github.com/VadimAlekseyevich/urban-development-generator/actions/workflows/coursework.yml). Lock-файлы содержат фиксированные версии runtime и dev с транзитивными зависимостями для Python 3.12; --no-deps и pip check исключают незаметную установку незакреплённых версий. Playwright только в dev, браузер пока не используется. Старая CI сохраняется. Windows и исходный большой PBF не считать проверенными.

[Контракты](docs/CONTRACTS.md) · [Решение и карта переноса](docs/ADR-001.md).
