# Правила разработки coursework

Активный план: [#229](https://github.com/VadimAlekseyevich/urban-development-generator/issues/229), CW-01 → CW-20. Перед работой читать issue, этот план и [CONTRACTS.md](docs/CONTRACTS.md), проверять зависимости по коду. Один issue за раз, обычный fast-forward в main без force. Не закрывать без содержательных проверок и зелёной CI на отправленной ревизии; фиксировать SHA, результаты, ограничения, следующий issue и checklist epic.

Python 3.12, FastAPI/Uvicorn, Shapely/pyproj/osmium, SQLite и локальные файлы, HTML/CSS/JS + MapLibre. Один локальный пользователь, два параметра, PBF, участок, объяснимый результат и экспорт. Не переносить Stage, RunContext, PostGIS, Redis, брокер, S3, React, DI и многослойные абстракции из legacy. Старые правила Stage/PostGIS/RunContext относятся только к старому runtime. Не удалять его или данные до CW-17.

Простые функции, русские docstrings к главным предметным функциям и пояснения формул. Не добавлять заглушки с успешным результатом. Не выдавать синтетику за реальную OSM-проверку, отсутствие проверки Windows и большого PBF отражать явно. При изменении контракта одновременно править всех существующих потребителей и CONTRACTS. Команды проверок — [README](README.md).
