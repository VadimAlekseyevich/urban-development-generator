# Urban Development Generator

Информационная система для процедурной генерации и моделирования развития городской застройки с учётом пространственных, инфраструктурных и демографических ограничений.

Основной сценарий — **расширение существующего города**. Дополнительный режим — генерация городской структуры с нуля на том же алгоритмическом ядре.

## Что должен уметь продукт

Система должна поддерживать полный 2D GIS-конвейер:

1. создание проекта и загрузку геоданных;
2. импорт GeoJSON, Shapefile, GeoPackage, GeoTIFF и подготовленных данных OSM/Overture;
3. нормализацию CRS и валидацию геометрий;
4. анализ пригодности территории;
5. функциональное зонирование;
6. расширение/генерацию дорожной сети;
7. выделение и разбиение кварталов;
8. процедурное размещение зданий без внутренней планировки помещений;
9. расчёт населения и спроса на инфраструктуру;
10. размещение инфраструктуры с учётом сетевой доступности;
11. проверку ограничений и расчёт метрик;
12. генерацию нескольких вариантов с фиксированным seed;
13. сравнение сценариев на интерактивной карте;
14. экспорт пространственных результатов и метрик.

3D-визуализация, поэтажные планы и внутренняя планировка зданий не входят в обязательный объём.

## Архитектура

Монорепозиторий состоит из четырёх основных частей:

- `backend/` — FastAPI, REST API, проекты, загрузки, запуски и экспорт;
- `core/` — независимое Python-ядро пространственного анализа и генерации;
- `worker/` — выполнение тяжёлых GIS-задач вне HTTP-процесса;
- `frontend/` — React + TypeScript + MapLibre GL JS.

Хранилище — PostgreSQL + PostGIS. Redis используется как брокер/хранилище состояния фоновых задач.

## Быстрый старт

Для использования приложения достаточно Docker Desktop (или Docker Engine с Compose v2) и Git. Python и Node.js на хосте нужны только для разработки вне контейнеров.

### Windows

Запустите Docker Desktop, затем откройте `build_and_run.bat` из корня репозитория. Скрипт сохраняет существующий `.env`, передаёт ревизию Git при сборке и открывает интерфейс после готовности Compose. Для остановки без удаления данных выполните `docker compose stop`.

### Linux / macOS

```bash
[ -f .env ] || cp .env.example .env
export GENERATION_BUILD_REVISION=$(git rev-parse HEAD)
docker compose up --build
```

После запуска:

- API: `http://localhost:8000`
- Swagger: `http://localhost:8000/docs`
- Frontend: `http://localhost:5173`
- PostgreSQL: `localhost:5432`

Проверка готовности backend и его зависимостей:

```bash
curl http://localhost:8000/api/v1/health/ready
```

Для production-like развёртывания с **внешними** PostgreSQL/Redis/S3 и
непривилегированными контейнерами используйте `compose.production.yml`;
сохраните секреты в локальном `.env.production`, не публикуйте их в Git.
Подробности: [docs/PRODUCTION_COMPOSE.md](docs/PRODUCTION_COMPOSE.md).

## Реальный демонстрационный пример

[Подготовка комплекта и пакетный импорт Рязани](docs/REAL_DATA_DEMO.md). После запуска приложения откройте «Данные» → «Быстрый старт: Рязань» → «Загрузить данные Рязани». Дополнительные BAT — резервный вариант.

## Разработка

Python-зависимости фиксируются в `uv.lock`; установка должна быть воспроизводимой. Для PyCharm на Windows установите [uv](https://docs.astral.sh/uv/getting-started/installation/), затем из корня проекта в PowerShell выполните:

```powershell
uv python install 3.12
uv sync --frozen --dev --python 3.12
```

В настройках Python Interpreter выберите существующий `.venv\Scripts\python.exe`. Старое окружение `.venv-coursework` от отменённого плана не используйте. Не устанавливайте зависимости по одной из подсказок IDE: используйте `uv sync`. Для запуска через BAT эти действия не нужны.

Команды разработчика:

```bash
make install
make check
```

Эквивалентные команды:

```bash
uv sync --frozen --dev
uv run ruff check .
uv run mypy backend core worker
uv run pytest
```

Frontend-зависимости фиксируются в `frontend/package-lock.json`:

```bash
make frontend-install
make frontend-check
```

Для запуска frontend отдельно:

```bash
cd frontend
npm ci --no-audit --no-fund
npm run dev
```

## Quality gates

Required CI проверяет Python lint/typecheck/tests, полный Alembic `upgrade → downgrade → upgrade`, frontend typecheck/build и smoke-запуск полного Docker Compose stack. Work item не считается завершённым при красном HEAD CI.

## Статус приложения (25.11.2026)

**Рабочий сквозной генератор ещё не готов.** Основная ветка — исходный GIS-проект.
Сборка Compose, проект/граница, загрузка и импорт данных через реальный ingest
worker, карта, API управления запусками и все 12 Stage реализованы.
Production generation worker подключён в #216; интеграционный тест подтверждает
генерацию на подготовленных записях PostGIS, но не полный пользовательский
сценарий загрузки и генерации (#202).

В локальном интерфейсе можно создать проект, загрузить границу GeoJSON
(EPSG:4326), загрузить векторные данные или DEM GeoTIFF, запустить импорт и
выбрать готовый DatasetVersion. Публичный анонимный deployment не поддерживается.
Генерация и сравнение реальных новых результатов пока не являются завершённым
пользовательским сценарием. Seeded demo — тестовая демонстрация, не результат
загрузки пользователя.

## Документация

- [Текущий статус и план доведения до рабочего приложения](docs/WORKING_APPLICATION.md) — единственная точка входа для текущих приоритетов.
- [Постановка ВКР](docs/PROJECT_DESCRIPTION.md) и [ТЗ](docs/DEVELOPMENT_PLAN.md) — целевой продукт.
- [API](docs/API.md), [модель данных](docs/DATA_MODEL.md), [архитектура](docs/ARCHITECTURE.md) и [Stage-контракт](docs/02-architecture/PIPELINE_MODEL.md).
- [Импорт](docs/INGEST_SUBMISSION.md), [интерфейс](docs/WORKSPACE_UI.md), [управление запусками](docs/RUN_CONTROL.md), [браузерные тесты](docs/PLAYWRIGHT_E2E.md).
- [Исторические планы и инженерные решения](docs/07-planning/README.md), [ADR](docs/adr/).
- [Операционное развёртывание](docs/PRODUCTION_COMPOSE.md) — профиль инфраструктуры, не свидетельство релизной готовности.
