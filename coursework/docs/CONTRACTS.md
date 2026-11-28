# Контракты coursework

Единая актуальная спецификация новой версии по [epic #229](https://github.com/VadimAlekseyevich/urban-development-generator/issues/229). CW-01 реализует только GET /api/health и статические ресурсы; всё остальное ниже — контракт для последующих задач, не заявление о готовности.

## Геометрия и границы
- API и GeoJSON — WGS84, координаты [longitude, latitude]. Для небольших районов РФ автоматически выбирать локальную UTM; расчёты всегда в метрах и м², не в градусах. Пользователь не задаёт EPSG. Неподдерживаемая широта/переход через 180° отклоняются.
- Импорт: .osm.pbf, прямоугольный bbox [west,south,east,north], контекст до 25 км². Участок: GeoJSON Polygon, ориентир 0,1–1 км², максимум 1 км²; меньшие допустимы. Проверять конечность координат, валидность, площадь в метрах и вложенность участка в покрытие с достаточным окружением для модели. При недостатке контекста предложить расширить импорт. Генерировать весь контекст нельзя.
- Слои roads, buildings, water, exclusions, schools. Устойчивые идентификаторы OSM с типом объекта и id. Исходные данные неизменяемы. Окно обработки bbox и известное покрытие источника хранить отдельно; неизвестное покрытие явно отмечать, не вычислять по extrema объектов. Пустое место в OSM не доказывает свободную землю.

## Модели данных
- Import: id, filename, SHA-256, bbox и фактическое/известное покрытие, working_crs, counts, warnings, provenance/attribution, status. Исходный файл локально, не в Git.
- Project: id, name, import_id, boundary (Polygon), target_population (целое 1..5000), profile (lowrise/midrise), последний выбранный run_id.
- Job: id, kind (import/generate), status (queued/running/succeeded/failed/cancelled), phase, nullable progress, error {code,message}, result_id, timestamps. POST постановки задания — 202 + job_id. Один дочерний процесс и максимум одна тяжёлая задача одновременно; нет автоматических повторов. После рестарта незавершённые jobs становятся failed с причиной interrupted. Не имитировать прогресс/успех.
- Run: id, project_id, import fingerprint, boundary snapshot, profile snapshot/version, seed, algorithm_version, result GeoJSON, summary, warnings. Неизменяемый результат. При одинаковых входах семантически одинаковые геометрия, атрибуты и метрики; timestamp/UUID не сравнивать.
- summary: target_population, placed_population, unmet_population, residential_capacity, building_count, developed_area_m2, school_demand, school_served, school_unserved, existing_assumed_spare_places, planned_school_count, hard_violation_count, limitation_reasons. Вместимость отдельно от размещённых жителей; счётчики вычисляются из результата.
- Generation outcome: complete/partial/infeasible, отдельно от статуса job. partial — допустимый недобор; infeasible — эвристика не нашла допустимого размещения в своих лимитах, не доказательство глобальной невозможности. Техническая ошибка/невалидный результат — failed.

## HTTP API
| Метод и путь | Назначение |
|---|---|
| GET /api/health | 200, {"status":"ok"} — доступность HTTP-сервиса (реализовано) |
| POST /api/imports | multipart file + bbox JSON, 202 + job_id |
| GET /api/imports/{id} | состояние импорта |
| GET /api/imports/{id}/layers/{layer} | слой GeoJSON |
| GET /api/examples | список примеров |
| POST /api/examples/{id}/open | открыть пример |
| GET /api/jobs/{id} | состояние задачи |
| POST /api/jobs/{id}/cancel | отмена |
| POST /api/projects | создать проект |
| GET /api/projects | список проектов |
| GET /api/projects/{id} | получить проект |
| PUT /api/projects/{id} | обновить проект |
| POST /api/projects/{id}/runs | optional seed, сервер сохраняет snapshot параметров, 202 + job_id |
| GET /api/runs/{id} | метаданные и summary |
| GET /api/runs/{id}/features | результат GeoJSON |
| GET /api/runs/{id}/export?format=geojson/json/csv | экспорт выбранного run |

Routes добавляются по мере реализации, без успешных заглушек. Внешние запросы/ответы описываются простыми Pydantic-моделями в schemas.py по мере появления routes.

## Инварианты модели
- Существующие объекты не изменяются. Настоящие новые здания, пространственные отступы, доступ к существующим дорогам; не создавать дорожную сеть/магистрали. Нет жёстких нарушений в допустимом результате.
- Размещённые жители не превышают вместимость и целевое население, unmet_population = target_population − placed_population. Недобор объясняется.
- Школа: радиус по прямой, не пешеходный маршрут. Доля школьников — явное модельное допущение. Не считать capacity существующей школы свободными местами; неизвестная фактическая загрузка означает вклад 0 по умолчанию, это показывать в UI и отчёте. Не более одной новой школы с реально зарезервированным участком. Финальные жители обеспечены в рамках модели, иначе уменьшить размещение и объяснить недобор.
- Все модельные лимиты, размеры, отступы, коэффициенты — в profiles.py, значимые допущения выводить в результат. Число жителей и тип застройки — два основных параметра; seed скрыт, «Другой вариант» создаёт новый seed, seed и параметры сохраняются/экспортируются.
- Учебная модель, не юридическая оценка возможности строительства. Не входят: нормативная экспертиза, DEM, транспортная симуляция, город с нуля, 3D, дополнительные GIS-форматы, многопользовательский режим и публичный хостинг.

## Хранение и эксплуатация
Один локальный Python-сервис с одним origin, SQLite stdlib и локальные файлы. Исходные PBF и пользовательское storage не удалять. GeoJSON/JSON/CSV экспорт соответствует выбранному run; сохранять OSM-атрибуцию и происхождение. Проверку регионального PBF 876575282 байта и Windows проводить отдельно, не заменять маленьким примером.
