# Рабочее приложение — статус и план приёмки

Обновлено 28.11.2026. Источник текущих инженерных задач:
[GitHub issue #202](https://github.com/VadimAlekseyevich/urban-development-generator/issues/202).
Цель — реально работающий локальный 2D GIS-сервис для ВКР, а не количество
закрытых задач. Основной режим EXPANSION, второй FROM_SCRATCH; одно ядро.
Исторические планы доступны в истории Git; действующие приоритеты описаны здесь.

## Что подтверждено

| Возможность | Уровень доказательства |
|---|---|
| Compose, API, React/MapLibre | CI запускает полный стек |
| Проекты, граница, импорт | Реальный browser ingest без seeded DatasetVersion, #201/#207 |
| Векторные данные | GeoJSON, GeoPackage, ZIP/Shapefile; OSM PBF отдельным импортом |
| Рельеф | GeoTIFF с CRS; нормализация, чтение готового DEM и расчёт уклонов (#208) |
| Ограничения, дороги | Run-scoped source adapters, алгоритмы и тесты |
| Землепользование/существующие здания | #209 merged; exact PR CI green |
| Конфигурация | v5, проверка совместимости исходных данных (#221), профиль и импорт JSON; профиль требует отдельной сквозной приёмки |
| Worker orchestration | #220/#222: оба режима прошли реальный unseeded API/Compose тест, 12/12 Stage |
| Реальная генерация EXPANSION | Рязань, локальный пользовательский запуск: 12/12 этапов, 0 нарушений, связная сеть |
| Карта, сравнение и экспорт | API/UI работают над готовыми persisted outputs; приёмка сравнения и экспорта реальных результатов ещё требуется |

Основная ревизия с полным runtime: `cf7f78f`; точная PR-ревизия #216
`2a28eb3` прошла все пять [CI-проверок](https://github.com/VadimAlekseyevich/urban-development-generator/actions/runs/45609533065).
Оба smoke-режима подтвердились в #222 ([CI 45684956177](https://github.com/VadimAlekseyevich/urban-development-generator/actions/runs/45684956177)): FROM_SCRATCH 88 дорожных элементов, 52 квартала, 52 участка, 192 здания и одна facility на искусственном квадрате 100 м. Это не доказательство градостроительного качества или масштабируемости.

## Ближайшие приоритеты

1. Проверить новые профили на контрольной территории Рязани отдельно
   (сначала типы зданий, затем инфраструктуру), не меняя остальные параметры.
2. Исследовать чрезмерное дробление дорог и кварталов, связь кварталов с зонами,
   пригодность участков и достижение целей размещения зданий.
3. Улучшать визуализацию и метрики качества; не считать оценку только по HARD
   нарушениям показателем градостроительного качества.
4. Проверить сравнение, экспорт реальных результатов и воспроизводимость.
5. Проверить другие территории и масштабирование по критериям #202.

Не планируются публичное развёртывание, облачное хранение и промышленное
масштабирование. Цель — понятное локальное приложение для исследования.

## Как проверить сейчас

Запустите Docker Desktop, затем `build_and_run.bat`.
Откройте [интерфейс](http://localhost:5173). В «Данные» доступен
«Быстрый старт: Рязань»; после импорта перейдите к генерации.
Подробности и ограничения: [REAL_DATA_DEMO.md](REAL_DATA_DEMO.md).
Сквозная генерация на одном реальном участке Рязани подтверждена (см. ниже).
Это не подтверждает все варианты автоматического импорта, сравнения и экспорта.
Собственные данные по-прежнему можно загрузить через обычный импорт.

## Контрольный эксперимент — Рязань, 28.11.2026

Источник: [подтверждённый отчёт в #202](https://github.com/VadimAlekseyevich/urban-development-generator/issues/202#issuecomment-7242626977).
Проект `46a29a61-9a63-4668-938a-bdd16636357a`, контрольный запуск
`65275295-65fe-42b3-b253-b4ebe70a30eb`, ревизия runtime `92df65e`.
Границы приблизительно 39.640, 54.650, 39.653, 54.657 (WGS84),
рабочая CRS EPSG:32637; входы roads, buildings, landuse, DEM.
Хранить исходные DatasetVersion и сам запуск; не перезаписывать результаты.

| Показатель | Контроль |
|---|---:|
| Успешные этапы | 12/12 |
| HARD / все нарушения | 0 / 0 |
| Компоненты / узлы / рёбра дорог | 1 / 903 / 1197 |
| Зоны / кварталы / участки | 16 / 298 / 84 |
| Принятые новые здания | 119 |
| Новые жители / цель | 1000 / 1000 |
| Модельные рабочие места | 357.12 |
| Объекты инфраструктуры | 1 |
| Время worker, с | 9.64 |
| Кварталы без связи с зоной | 99 |
| Недостигнутые цели размещения зданий | 213 |
| Заблокированные оболочки застройки | 11 |

Ещё два запуска завершились успешно: `a9fbb660-59e9-4e02-835a-2e17618036fa`
и `07425e6c-7420-4d55-8d53-61d73ca22dfb`. Их точные конфигурации,
версии входов и отпечатки результатов не сопоставлены: детерминизм не доказан.
Полный CI исходной ревизии 92df65e выявил ошибку порядка импортов
в тесте; исправление f702c3c без изменения runtime прошло все пять проверок.

### Контролируемое сравнение профилей

Базовые параметры: EXPANSION, seed 42, население 1000, 4 этажа, покрытие
0.25, ячейка 10 м, пригодность по уклону, доли зон 60/20/10/10.
Перед сравнением подтвердить сохранённую конфигурацию всех этапов и версии
входов, не считать приблизительную границу или значения формы достаточными.
Если конфигурации либо ревизии алгоритмов отличаются, записать это как
ограничение сравнения или получить новый контроль на той же ревизии.

| Вариант | Типы зданий | Инфраструктура |
|---|---|---|
| A — контроль | point | clinic |
| B — здания | mixed | clinic |
| C — школа | point | clinic_school |

B меняет только конфигурацию этапа buildings; C — только infrastructure.
Сначала оценить B, затем C отдельно; комбинированный вариант не заменяет
эти проверки. Не импортировать данные заново без необходимости.
После каждого запуска сохранить ID, ревизию, конфигурацию, итоговую валидацию,
диагностику этапов, геометрию и метрики. Для B проверить фактическое наличие BAR,
число зданий, GFA/FAR, покрытие, население, невыполненные цели и визуальное
качество. Для C — наличие допустимых участков, school.general, вместимость,
сетевую доступность, удовлетворённый и остаточный спрос отдельно по типам.
Отсутствие допустимого участка не является основанием принудительно разместить школу.
Параметры школы — модельные допущения, а не нормативы. Нулевые нарушения
обязательны, но сами по себе не доказывают улучшение.

## Карта кода

Главный алгоритмический маршрут определён в
`core/urban_generator/stages/catalog.py`.
Сборка всех этапов — `backend/app/adapters/complete_generation_runtime.py`;
исполнение фоновых заданий — `worker/tasks.py` и `worker/settings.py`.

| Этап (в порядке выполнения) | Файл в core/urban_generator/stages/ |
|---|---|
| Подготовка входного снимка | prepare_snapshot.py |
| Проверка ограничений | constraints.py |
| Пригодность территории | suitability.py |
| Функциональное зонирование | zoning.py |
| Дорожная сеть | roads.py |
| Кварталы и участки | blocks.py |
| Размещение зданий | buildings.py |
| Население | demography.py |
| Инфраструктура | infrastructure.py |
| Итоговая валидация | final_evaluation.py |
| Метрики | final_evaluation.py |
| Сохранение манифеста | persist_manifest.py |

Модули этапов связывают специализированные алгоритмы и данные;
не следует считать каждый файл полной самостоятельной реализацией.
Математические модели остаются в `core/urban_generator/`.
API: `backend/app/api/v1/router.py`, интерфейс: `frontend/src/App.tsx`.
Быстрый старт: `frontend/src/LocalDemoPanel.tsx` →
`backend/app/api/v1/endpoints/local_demo.py` →
`scripts/prepare_ryazan_bundle.py` и `scripts/import_demo_bundle.py`.
Входные и выходные файлы — `storage/`, геометрия и метаданные — PostGIS.

## Критерий «рабочее приложение»

- Пользователь загружает собственные входы и задаёт территорию и параметры.
- Реальный deployed worker завершает запуск, все обязательные Stage имеют
  достоверный результат, ошибок/исключений без фиктивного success нет.
- Новые зоны, дороги, кварталы и здания, инфраструктура, население, метрики
  и нарушения сохранены с принадлежностью к этому запуску, видны на карте.
- В EXPANSION существующие источники не изменены; FROM_SCRATCH использует
  тот же DAG. Повтор с теми же входами/seed проверяем, результаты доступны для
  сравнения и экспорта.
- На exact merged head зелёные обязательные CI, включая не подменённый
  сквозной браузерный тест. Синтетические тестовые входы допустимы для
  регрессии, но не могут заменить пользовательский сценарий и реальную
  территорию.

## Карта документации

[README](../README.md) — запуск и статус; [ТЗ](DEVELOPMENT_PLAN.md) — цель;
[ARCHITECTURE](ARCHITECTURE.md), [PIPELINE_MODEL](02-architecture/PIPELINE_MODEL.md)
и [STAGE_CATALOG](02-architecture/STAGE_CATALOG.md) — архитектурные контракты;
[DATA_MODEL](DATA_MODEL.md), [API](API.md) — схема и транспорт;
[RUN_CONTROL](RUN_CONTROL.md), [WORKSPACE_UI](WORKSPACE_UI.md),
[PLAYWRIGHT_E2E](PLAYWRIGHT_E2E.md) — пользовательские границы;
[07-planning](07-planning/README.md) — исторический контекст.
Подсистемные документы в docs/ сохраняются как технические справочники;
название sprint/work item в них не является заявлением о готовности продукта.

### Documentation review scope (25.11.2026)

Inventory: 166 existing Markdown documents (including README) plus this page.
All 167 were retrieved and screened for stale issue #178, conflicting explicit
next-task statements, misleading production-readiness phrases and missing
relative Markdown link targets. The main navigation, readiness, run/ingest
contracts, browser-test descriptions and affected subsystem notes were
reviewed and corrected. This is a targeted consistency review, not a claim
that every historical algorithm specification has been revalidated against
all current source code. Preserve contract evidence; correct subsystem details
as part of the corresponding functional changes.


### User-reported infrastructure routing failure (2026-11-25)

Manual local run at main `4fde175`, seed 42, failed at infrastructure after
39.38 seconds: 4,775,310 candidate-demand pairs > 1,000,000 result budget.
Exact user's form values are not confirmed. The candidate fix retains all
block demand rows and all existing capacity accounting; when the dense matrix
would exceed configured result/routing bounds it selects a deterministic
spatially distributed candidate shortlist, targeting at most 250,000 pairs
when feasible. The existing exact calculation and hard validity checks still
apply to shortlisted sites; approximate search can miss feasible alternatives.
Stage diagnostics disclose the shortlist. A new unseeded 400 m, 10 m grid,
seed 42, 1000 residents regression exercises the default-like configuration.
A second user run (seed 20260919) also failed: 4,188,528 > 1,000,000.
CI 45698917851 completed six browser tests but the dense profile did not
trigger the shortlist; the corrected regression forces a 4,000-pair test
budget and asserts the diagnostic and actual pair counts. A separate unit
case checks a 4.8 million pair input against the production default budget.
The previously suggested 40 m / 300 residents workaround also failed locally.
Do not request further manual reruns before the corrected overflow gate passes.
Exact local configuration and source-normalization differences remain unverified.


### Manual acceptance — quality and metrics

A user successfully displayed run 92d4bb0f locally after #226. The screenshot
shows over-triangulated roads/blocks, sparse buildings, overlapping map layers,
and only one score criterion (hard violations). A 1.0 score means only that
this criterion passed, not satisfactory urban quality. The dashboard fix
persists all already-calculated canonical scalar metrics during final validation
and displays them separately from the score. Old successful runs are immutable
and explicitly lack the new envelope; no fabricated or retroactive metric data.
Population attainment, road geometry and land-use quality remain open work.
