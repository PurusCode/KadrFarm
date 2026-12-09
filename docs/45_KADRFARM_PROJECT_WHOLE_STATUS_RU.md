# Статус полного проекта KadrFarm — 27.11.2026

## Зачем этот документ

Фиксирует фактическое состояние всех производственных контуров и не позволяет называть технический smoke-test полной приёмкой продукта.

## Функциональные блоки

| Блок | Текущее состояние | Что подтверждено / что остаётся |
|---|---|---|
| Discovery и редакторский отбор | Реализованы | YouTube Discovery, дневной локальный учёт квоты, редакторский HTML export/import. Продвинутые производные метрики YouTube намеренно отключены. |
| Сценарий | Реализован | Генерация по теме/исследовательскому тексту и структурная проверка. Факты и источники остаются на ручной проверке. |
| Смысловая раскадровка | Реализована | Точные непрерывные фрагменты исходной речи, проверка полного покрытия. |
| Visual Story 2.0 contract / CP-01 | Принят в архитектуре | Строгие Pydantic-контракты и continuity references. |
| CP-02 capability registry | Реализован | Регистр возможностей renderer и allow-list исполняемых действий. |
| CP-03 ExecutionPlan compiler | Реализован | Детерминированная компиляция и diagnostics до TTS. |
| CP-04 preview | Реализован | Bounded preview candidate и тесты. |
| CP-05 Global/Scene Directors | Candidate: Global v2.4 + Scene v2.7; acceptance открыта | Global v2.4 для EP001 успешно завершён и сохранён. Scene v2.6 для `s_001` вернул полный, но невалидный план; диагностика закреплена в regression fixture. v2.7 уточняет continuity, emphasis offsets, межсценовые ссылки и grounding экранного текста. Требуется пройти все 45 сцен и bundle validation. |
| Kokoro measured speech | Реализован в integrated candidate | Разбиение по точным speech anchors, реальные WAV durations/SHA-256. Субъективное качество финальной многоминутной озвучки должно быть принято прослушиванием на Windows. |
| CP-06 runtime adapter | Реализован как candidate | Строгая трансляция авторских планов в runtime VisualStoryPlan V2; fail-closed на неподдерживаемой семантике. Multi-scene acceptance pending. |
| CP-07 renderer/QC | Частичный smoke пройден | Реальный однокадровый 2,4-секундный MP4 через новый adapter: H.264 1920×1080/yuv420p/25 fps + AAC 44.1 kHz, geometry QC passed. Полный многосценовый ролик не принят. |
| Project Orchestrator V2 | Реализация добавлена в этот пакет | Соединяет выбранную тему/сценарий → script review → storyboard → Visual Story engine → publication review. Команды `prepare` и `run` зарегистрированы в `pyproject.toml`; тесты покрывают primary-only routing, генерацию/повторное использование сценария, запрет неутверждённого запуска, DRY RUN и пакет ручной приёмки. Нужна Windows/MWS/Kokoro end-to-end acceptance. |
| Пакет перед публикацией | Реализован | Claims, media attribution/rights, release gate, контрольный список редактора. Автопубликации нет. |

## Единый полный маршрут

1. Выбрать тему через `kadr_farm.cli discover` и `discover-editor` либо ввести выбранную тему вручную.
2. Создать черновик сценария `kadr_farm.project_orchestrator_v2 prepare`.
3. Проверить и при необходимости отредактировать `script.json`, проверить источники и факты.
4. Выполнить локальный `run --dry-run`; он не вызывает модель и не синтезирует звук.
5. После явного редакторского одобрения выполнить `run --approve-editorial --execute`.
6. Получить MP4, contact sheet, audit, release gate и `publication_review`.
7. Просмотреть полный ролик, прослушать речь, проверить claims и лицензии. Публиковать вручную после одобрения.

## Технические проверки исходного комплекта

- `python -m compileall -q src tests tools` — PASS после добавления Project Orchestrator V2.
- `python -m pytest -q -rs` в финальной рабочей копии — **625 passed, 3 skipped, 0 failed** (15,35 с).
- Пропуски: один интеграционный тест настоящей `num2words` пропущен, потому что пакет отсутствует в изолированном контейнере; два browser-cache smoke теста намеренно используют отдельный Playwright cache, в котором Chromium не установлен. Остальные browser/render tests прошли после предоставления системного Chromium/FFmpeg ожидаемому Playwright cache.
- CP-05 focused tests: **32 passed**; Project Orchestrator V2: **6 passed**; единый полный набор уже включает оба набора и даёт 625 passed.

## Что ещё обязательно для статуса production-ready

1. На целевой Windows машине выполнить `doctor` и единый `run --dry-run`, чтобы проверить именно локальные MWS, модель/voice pack Kokoro, RUAccent, FFmpeg/FFprobe, Chromium и Pixabay.
2. Запустить хотя бы один настоящий multi-scene сценарий через Project Orchestrator с Global Director и всеми Scene Directors. Убедиться, что resume не оплачивает повторно уже принятые tasks.
3. Проверить реальные WAV каждого смыслового фрагмента, русское ударение/числительные, длительность и соответствие речи.
4. Просмотреть весь MP4: смысловое развитие визуальных мотивов, композицию, текст, переходы, геометрию, отсутствие выдуманных чисел/источников и технических дефектов.
5. Проверить каждую внешнюю фотографию/видеозапись и лицензии на распространение, подтвердить атрибуцию.
6. Провести отдельную правовую проверку требований площадок и вручную одобрить публикационный пакет.

**Честный статус:** исходный код всех контуров и единый запусковой маршрут собраны в этом комплекте. На дату документа проект является интеграционным production candidate, но не может быть назван полностью принятым до реального много-сценового Windows acceptance и редакторского просмотра итогового видео.


## Дополнение 27.11.2026 — EP001 Global Director truncation

На первом платном запуске EP001 сценарий и семь блоков были приняты; semantic storyboard
был собран, затем Global Director v2.3 исчерпал `max_completion_tokens=8500` и был
отклонён как неполный. Scene Directors, Kokoro и renderer не запускались. Не повторять
запуск до установки compact Global profile v2.4. Сохранённый run directory обязателен
для resume; не удалять журналы. Техническое исправление описано в
`docs/46_CP05_GLOBAL_DIRECTOR_TRUNCATION_AND_V2_4_RU.md`.


## Дополнение 06.12.2026 — Scene Director EP001 s_001

После замены истёкшего MWS API key минимальный ping вернул `OK` за 0,742 с.
При повторном запуске EP001 Global Director v2.4 завершился и сохранил один целостный
Global Plan для storyboard из 45 сцен. Затем был отправлен ровно один Scene Director v2.6
запрос — для `s_001`; он вернул два shots, но был отклонён strict validation. Ни одна
из сцен `s_002..s_045` ещё не была запрошена. Семь semantic storyboard results и Global
v2.4 сохранены; не удалять `production_run` и `storyboard_recovery`.

Подготовлен CP-05 Scene compliance v1.10 / prompt `scene-director-v2.7`: однозначное
исправление offset metadata и ссылок, более строгая инструкция на состояния continuity,
межсценовые связи и отказ от вымышленных источников в экранном тексте. Числовые утверждения
без trusted sources остаются заблокированы; fabricated text не исправляется автоматически.
После установки и тестов единый launcher должен переиспользовать seven storyboard
checkpoints и Global v2.4; новая сцена `s_001` будет отдельной задачей v2.7, затем
последовательно запрашиваются остальные scene plans.
## Дополнение 09.12.2026 — Media Provider Router и EP001 recovery

### Media Provider Router

В рамках подготовки архитектурной спецификации MPR v0.1 владелец проекта выполнил ограниченные API smoke tests:

- Openverse: OAuth client-credentials и image search вернули HTTP 200; получены три записи (две с CC BY 2.0 и одна CC0).
- Europeana: Record API search с `X-Api-Key` вернул HTTP 200 (`success=true`), сообщил `totalResults=176343` и вернул три записи (две с CC BY 4.0 и одна CC0).

Это только подтверждение доступа к API и получения metadata. Не подтверждены скачивание оригиналов, item-level права, полнота attribution, коммерческая допустимость, безопасный downloader или production-интеграция. Для Europeana перед production нужен подходящий Project API Key; условия и ограничения Openverse также должны быть проверены до production. Секреты и значения ключей в документ не включаются.

Спецификация: `docs/49_KADRFARM_MEDIA_PROVIDER_ROUTER_SPEC_RU.md`. На текущем checkpoint MPR является архитектурным планом, не реализованным production-контуром. Pixabay остаётся текущим production-путём; commit `8529ac6` содержит persisted exponential backoff для HTTP 429. Нельзя обходить его через CDN hostname, proxy, mirror или дополнительные аккаунты.

### Последнее подтверждённое состояние EP001

Последний зафиксированный production recovery state: 45 сцен, 90/90 WAV проверены и повторно используются; 32 visual checkpoints сохранены до `s_015_b03`. Run остановился на `s_016/b01` после повторных Pixabay CDN HTTP 429. Последний записанный cooldown завершался 08.12.2026 16:28:28 (+03:00); в рамках этой спецификации новый production resume не выполнялся и его результат не заявляется. Существующие WAV, checkpoints, journals, storyboard и output directories должны сохраняться без изменений при работе над MPR.
