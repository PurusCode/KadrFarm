# KadrFarm — CP-05 Candidate: Global Director / Scene Directors

- **Статус:** candidate; не принята и не подключена к production
- **Версия candidate:** 1.8 (локальная corrective-версия; не принята)
- **Исходная Git-точка:** `835b7400076cd734e89898725fe09459e4c19e22`
- **Контракт:** `visual_story_contract_v2/` (CP-01)
- **Задача:** реализовать два последовательных прохода режиссуры без изменения действующего runtime/production path.

## 1. Поток

1. Global Director получает полный неизменённый storyboard как одну логическую задачу и возвращает один `VisualStoryPlan`. Storyboard не разбивается на секции.
2. Ответ проверяется схемой и `validate_global_plan_against_storyboard`: SHA-256, точное покрытие и порядок scene IDs.
3. Scene Director вызывается последовательно как одна логическая задача на каждую исходную сцену. Он получает полный Global Plan, текущую сцену, направления соседей, последние две полные валидированные сцены и компактный реестр более ранней истории.
4. Каждый ответ немедленно проверяется Pydantic-контрактом и точными исходными speech anchors.
5. После последней сцены запускается полная bundle/continuity validation.

Никакого деления Global Plan на части, параллельной режиссуры сцен или автоматического перехода к runtime V2 нет.

## 2. Provider policy

Candidate выбирает только ровно один настроенный provider с `name="primary"`. В текущей конфигурации проекта это MWS Primary. Secondary может оставаться настроенным, но candidate его не вызывает. Если primary отсутствует или неоднозначен, run прекращается до сетевого вызова.

OpenAI-compatible клиент создаётся с `max_retries=0` и конечным `timeout_seconds` из конфигурации. Для MWS используется только режим `prompt_only`: точная JSON Schema каждого ответа добавляется в system prompt, а параметр `response_format` не отправляется. Это не fallback и не смена провайдера — каждый запрос сразу использует единственный подтверждённый экспериментом путь. Каждая логическая задача выполняет ровно один HTTP create()-вызов; любые ошибки приводят к fail-fast, без форматных повторов. Автоматического fallback на Ollama или другой endpoint нет.

На данном candidate не реализован повторный запрос для исправления невалидного содержания. Сырой ответ сохраняется, задача получает статус rejected и требует отдельного решения/повторного запуска после изменения реализации или входа. Это fail-fast поведение.

## 3. Fingerprints и журнал

Fingerprint каждого вызова включает модель и endpoint, JSON Schema, system/user prompts, версии prompts, версию семантической validation policy, температуру и лимит токенов. Изменение кода валидатора должно сопровождаться bump `VALIDATION_POLICY_VERSION`, чтобы старые успешные результаты не переиспользовались без новой проверки. SHA-256 текущего voice_text вычисляет Python и передаёт Scene Director готовым полем для точного копирования; модель не должна вычислять хеш самостоятельно. Provider identity также записывается в `ProductionJournal.set_run_context`; возобновление с другим endpoint/model блокируется существующим журналом.

Raw response и метаданные сохраняются через `record_model_call`. Результат попадает в успешный кэш только после схемной и переданной semantic validation. Ошибка semantic validation вызывает `reject_task`; failed/rejected задачи не выдаются `cached_result` как завершённые.

Global task и каждая Scene task имеют отдельные fingerprints/checkpoints. Если вызов сцены N завершился неудачей, завершённые task артефакты предыдущих сцен сохраняются. Повторный запуск с теми же входами может их переиспользовать.

## 4. Границы и ограничения candidate

- Не меняет `visual_story.py`, `visual_story_prompts.py`, `visual_story_v2.py`, renderer, CLI и production pipeline.
- Не вызывает TTS, WAV alignment, asset search, media downloads, renderer, FFmpeg или MP4 assembly.
- Не создаёт authoring → runtime adapter: это CP-06.
- Не подключает Global/Scene Directors к пользовательскому production entrypoint.
- Не содержит видео-специфичных решений: обработка строится по произвольному ordered storyboard.
- Не проверяет истинность фактов за пределами проверок frozen authoring contract.

## 5. Cross-scene continuity и восстановление

После каждой сцены проверяются все incoming-ссылки уже доступного префикса и все outgoing-ссылки, чьи целевые сцены уже созданы. Ссылки на известные будущие scene_id откладываются до появления их целевых планов. Outgoing-ссылка на более поздний shot внутри той же текущей сцены проверяется сразу, поскольку весь SceneCompositionPlan уже доступен. Как только target другой сцены становится доступен, outgoing-ссылка проверяется отдельно; при ошибке отклоняется именно task исходной сцены, создавшей эту ссылку. Ошибка incoming-ссылки отклоняет текущую сцену. Это сохраняет независимый валидированный префикс и не оставляет семантически отклонённую задачу в успешном кэше. После последней сцены всё равно выполняется полная bundle validation.

Целевые тесты проверяют same-scene переход к более позднему shot, отказ неверной incoming/outgoing-ссылки, сохранение валидного соседнего checkpoint, отсутствие повторного использования rejected task и отсутствие fallback при сетевой ошибке Primary.

## 6. Приёмка
- [ ] Штатный Chat Completions payload использует документированный `max_completion_tokens`; `max_tokens` не отправляется.
- [ ] Global и Scene имеют независимые `reasoning_effort` из environment settings; значения записываются в run context, запрос, request fingerprint и raw call journal.

- [ ] Целевые тесты CP-05 проходят, включая fingerprints validation/request policy, prompt-only schema transport и Markdown-wrapped JSON parsing.
- [ ] Полный набор тестов проекта проходит.
- [ ] Проверено отсутствие изменений production/CLI/runtime.
- [ ] Проверено реальное обращение к MWS Primary на небольшом контролируемом storyboard.
- [ ] Подтверждены raw responses, fingerprints, восстановление и отсутствие provider fallback.
- [ ] Принятие CP-05 отдельно записано в master plan, затем отдельный commit/push.

До закрытия этих пунктов candidate не считается готовой production-функцией.


## Дополнение v1.4 — bounded history и размер запросов

Scene Director больше не получает все предыдущие планы в полном виде. История содержит:

- компактный positional ledger более ранних сцен в исходном порядке: scene_id, короткое
  назначение сцены, shot_id, короткое визуальное описание, объекты с continuity_id и
  идентификаторы входящих/исходящих continuity-связей;
- последние две проверенные SceneCompositionPlan полностью.

Формат кортежей описан в поле `older_ledger_tuple_format` и в system prompt. Старые
object_id для continuity доступны только тогда, когда объект имел continuity_id в
валидированном плане. Ранний план не пересылается как полная композиция; краткое описание
не даёт модели права додумывать отсутствующие детали.

Компактная история ограничена 48 000 UTF-8 bytes; полный Scene Director user prompt —
90 000 UTF-8 bytes. Для любого structured-запроса действует общий preflight budget
220 000 UTF-8 bytes, включающий system prompt, user prompt и JSON Schema. Превышение
останавливает задачу до HTTP-вызова, без молчаливого удаления истории.

JSON Schema не дублируется в обычном user prompt: при штатном режиме она передаётся
через `response_format=json_schema`. Structured payload кодируется компактным JSON без
лишних отступов, чтобы не расходовать контекст на пробелы. Если endpoint явно отвергает этот режим, схема
добавляется в system prompt при переходе к `json_object` или prompt-only. Это уменьшает
обычный запрос, сохраняя инструкцию схемы для совместимых fallback-режимов.

Версии Global/Scene prompts и history policy изменены, поэтому старые checkpoints не
считаются идентичными запросами. Все лимиты измеряются в UTF-8 bytes, а не токенах:
кастомный MWS alias не предоставляет здесь tokenizer/context-limit metadata. Точные
prompt/completion token usage будут подтверждены в контролируемом MWS smoke-test.

Синтетическая проверка 43 сцен (по 2 shots и 4 объекта на сцену, один continuity object
на shot) помещается в лимит истории и полного Scene Director prompt; отдельный тест
гарантирует fail-closed поведение
при чрезмерно большой истории или полном запросе.


## Дополнение v1.5 — MWS Chat Completions request policy

Штатный structured request использует документированный MWS параметр `max_completion_tokens`; прежний `max_tokens` больше не передаётся. Уровень рассуждений задаётся отдельно для двух задач через переменные окружения, которые могут поступать из `.env` после `load_settings()`:

- `KADRFARM_CP05_GLOBAL_REASONING_EFFORT` — уровень Global Director;
- `KADRFARM_CP05_SCENE_REASONING_EFFORT` — уровень Scene Director.

Значение по умолчанию для обоих этапов — `none`. До подтверждения базовой модели deployment alias candidate разрешает только `none` и `medium`, поскольку именно эти значения документированы MWS для каталожной `gemma-4-31b-it`. Соответствие alias `video-farm-gemma-4-31b-test` этой модели отдельно не подтверждено; `none` выбран по умолчанию и уже был принят endpoint в диагностическом запросе. `medium` не следует включать до проверки alias.

Фактические значения и имя параметра лимита входят в run context; `reasoning_effort` и `max_completion_tokens` входят в stage/task fingerprints и request journal. Переключение reasoning level не переиспользует завершённые результаты, созданные при другом уровне. Все варианты JSON-format negotiation получают один и тот же budget/reasoning policy. Автоматический provider fallback и SDK retries остаются выключенными.

Это изменение обеспечивает сопоставимость будущих экспериментов и соответствие документированному API. Оно само по себе не доказывает, что аномалия whitespace-output устранена; её причина остаётся отдельной диагностической задачей.

Дополнительная защита v1.5: если provider возвращает `finish_reason="length"`, ответ явно
классифицируется как усечённый из-за исчерпания `max_completion_tokens`; raw response
сохраняется, задача отклоняется и не попадает в успешный cache. Тесты изолируют CP-05
reasoning environment variables, чтобы глобальное окружение и `.env` не делали результаты
unit tests недетерминированными. Для текущего MWS Gemma deployment разрешены только
`none` и `medium`; `medium` не следует включать до подтверждения соответствия alias
каталожной модели `gemma-4-31b-it`.


## Дополнение v1.6 — MWS prompt-only request protocol

Эксперимент 27.11.2026 с тем же сохранённым Global Director storyboard подтвердил, что MWS Primary способен вернуть полный `VisualStoryPlan` при следующих параметрах: `max_completion_tokens=2500`, `reasoning_effort=none`, `response_format` не отправляется, JSON Schema передана в system prompt. Ответ завершился с `finish_reason=stop` за 8.91 s; usage — 2394 prompt tokens и 1031 completion token. Ответ пришёл в Markdown fence ` ```json `; штатный `parse_json_response()` KadrFarm корректно извлёк JSON. Офлайн-проверка подтвердила Pydantic schema, storyboard SHA-256, точное покрытие двух сцен и порядок.

На основании этого результата v1.6 фиксирует prompt-only как единственный транспорт structured output для Global и Scene Directors: schema помещается в system prompt, `response_format` не передаётся, один HTTP-вызов выполняется на одну логическую задачу. JSON parsing продолжает использовать штатный `parse_json_response()`, поддерживающий Markdown fence. Request format mode/version и фактический system prompt входят в fingerprint и journal; task IDs получают новые версии Global `v2.3` и Scene `v2.4`, чтобы предыдущие checkpoints не переиспользовались. Лимиты `max_completion_tokens` 8500/7000 и `reasoning_effort=none` сохранены.

Успешный Global smoke на двух сценах подтверждён. Отдельная реальная проверка Scene Director в prompt-only режиме и полноценный CP-05 smoke (Global + все последовательные Scene tasks) остаются обязательными до приёмки. CP-05 остаётся изолированным candidate и не подключён к production.



## Дополнение v1.7 — точные речевые якоря и совместимость событий

Диагностика единственного реального Scene Director ответа MWS от 27.11.2026 показала
две отдельные ошибки результата, а не сетевой сбой:

1. Оба `text_excerpt` были дословными фрагментами исходной речи, но модель ошиблась
   в числовых границах. Для `s_001` первый anchor имел диапазон `[0, 24)` при длине
   фрагмента 27 символов; второй — `[25, 51)` при длине 23 символа. Точные исходные
   диапазоны вычисляются как `[0, 27)` и `[27, 50)`.
2. В том же ответе событие `zoom` ссылалось на объект `ai_response_text` типа `text`.
   Замороженный contract разрешает `zoom` только для объектов `image` или `video`.

v1.7 вводит строго ограниченную детерминированную нормализацию offsets перед Pydantic
validation. Для каждого anchor код ищет `text_excerpt` в неизменённом `voice_text`:
- принимается только точное совпадение;
- совпадение должно быть единственным, включая проверку пересекающихся вхождений;
- `text_excerpt` не меняется, не обрезается, не нормализуется и не перефразируется;
- при отсутствии или неоднозначности совпадения задача отклоняется;
- вычисленные `char_start` / `char_end` и исходные значения записываются в журнал
  вместе с сохранённым неизменённым raw response;
- Pydantic и `validate_scene_composition_plan` продолжают проверять строгую схему,
  SHA-256 исходной речи, точный диапазон и границы слов.

Это не ослабление speech-anchor contract: индексы вычисляются программно из точного
текста, а не принимаются на веру от модели. Versioning обновлён до
`scene-director-v2.5` и `visual-story-validator-v2.0.3`, поэтому старые task cache
не переиспользуются.

Prompt дополнительно запрещает назначать `pan`, `zoom`, `ken_burns`, `play`,
`freeze_frame` и `crossfade` текстовым/shape/прочим немедиа-объектам. Эти события
по-прежнему проверяются замороженной схемой и должны ссылаться на реальные
`image`/`video` объекты; код не удаляет и не переназначает несовместимые события.

Добавлен probe `run_kadrfarm_cp05_mws_prompt_only_scene_probe_v1_2.py`, который
переиспользует сохранённый и повторно валидируемый Global Plan, делает ровно один
запрос Scene Director для первой сцены и применяет v1.7 normalizer перед strict
validation. Он не запускает Global повторно, не обращается к Ollama и не запускает
рендер/медиа/TTS/FFmpeg.

**Результат офлайн-проверок локального candidate v1.7:** `30 passed` в целевых
CP-05 тестах; `compileall` прошёл. Полный suite: `589 passed, 3 skipped, 1 failed`.
Единственный failure в среде аудита — Playwright не нашёл установленный Chromium
executable; это не ошибка CP-05, но полный набор в этой среде не зелёный. Целевая
Windows-приёмка остаётся обязательной.

**Статус:** v1.7 — corrective candidate, не acceptance. Новый реальный MWS Scene
probe ещё не выполнялся. Необходимо получить один валидный v1.7 Scene response,
после чего проверить полноценный sequential Global + все Scene tasks, recovery,
continuity и bundle validation. Production path не изменён и не переключён.


## Дополнение v1.8 — строгие правила состояний, событий и fallback

Реальный MWS Scene probe v1.2 от 27.11.2026 для `s_001` был выполнен ровно одним
запросом и завершился `finish_reason=stop` (16 343 prompt / 2 176 completion tokens).
Ответ был полным, но strict Pydantic validation отклонил три независимых нарушения:

1. `composition.objects[1].entry_state="fade_in"`: `entry_state` — состояние объекта,
   а не анимационное действие. Контракт принимает только `hidden`, `visible`,
   `emphasized`, `dimmed`, `collapsed`, `expanded`, `transformed`, `removed`.
   Для нового объекта без предшествующего состояния следует вернуть `null`.
2. Событие `action="reveal"` содержало `progress_intent="to_complete"`. Это поле
   доступно только `GraphicEvent(action="fill_progress")`; VisibilityEvent не принимает
   его. Reveal сам по себе раскрывает объект.
3. `approved_visual_substitution=true` использовался совместно с
   `asset_miss="retry_search"`. Такая комбинация противоречит frozen FallbackPolicy.
   Для `retry_search` или `manual_review` substitution должен быть `false`;
   `true` допустим только с `alternative_asset` или `revise_director_plan`.

v1.8 не добавляет post-processing, который молча меняет семантику ответа. Вместо этого
Scene system prompt получает явные допустимые перечисления и согласованные комбинации,
а версия задачи обновляется до `scene-director-v2.6`; fingerprints и task IDs не
переиспользуют rejected v2.5 ответ. Contract и validator остаются неизменными.

Исходный ответ сохранён в regression fixture
`tests/fixtures/visual_story_directors_v2/mws_scene_s001_response_invalid_v2_5.json`.
Fixture содержит только raw JSON ответа, без system/user prompt, endpoint, API key,
request headers или provider credentials. Тест воспроизводит исходные три ошибки и
проверяет отдельно валидный вариант после явного смыслового решения:
`entry_state=null`, убрать progress_intent из reveal и поставить
`approved_visual_substitution=false` при сохранении `retry_search`.

**Офлайн-проверки candidate v1.8:** `compileall` — PASS; CP-05 focused tests —
**32 passed**; полный набор — **591 passed, 3 skipped, 1 failed** из-за отсутствующего
Chromium executable Playwright в Linux-среде аудита. Если исключить ровно этот browser-
dependent тест, получено **591 passed, 3 skipped**. Установщик на отдельной копии
прошёл DRY RUN, APPLY и повторный DRY RUN (ALREADY APPLIED).

**Реальные MWS вызовы после v1.8 не выполнялись.** До успешного re-probe CP-05 остаётся
candidate. Один новый probe должен повторно использовать сохранённый Global Plan и
запросить только `s_001`; Global, production, renderer, media, TTS и FFmpeg не запускаются.


## Дополнение v2.4 — компактный Global Plan после production-run EP001

Первый полный запуск EP001 27.11.2026 дошёл до Global Director, но MWS завершил ответ с
`finish_reason="length"`: исчерпан лимит `max_completion_tokens=8500`. Это не тайм-аут,
не ошибка storyboard и не ошибка Scene Director. Ответ Global Plan был неполным и не
может быть принят или кэширован.

v2.4 сохраняет архитектурное требование: один Global Director запрос создаёт один
целостный план всего ролика и покрывает каждую исходную сцену строго в исходном порядке.
Storyboard не делится на независимые глобальные планы. Вместо этого provider-facing
JSON Schema задаёт компактный поднабор неизменного Pydantic-контракта:

- visual_thesis до 180 символов, arc_summary до 360;
- visual_purpose до 120, visual_strategy до 170 символов на сцену;
- relation reason до 90 символов, не более двух dominant visual modes;
- не более двух visual arcs и трёх мотивов; они добавляются только при реальной
  режиссёрской необходимости;
- общий visual style описывается один раз, не повторяется в каждой сцене;
- целевой ответ — до 5500 completion tokens; технический жёсткий предел MWS остаётся
  8500, не увеличивается.

Pydantic-контракт `VisualStoryPlan` и semantic validators не изменены. Ограничения
v2.4 являются строгим подмножеством допустимого контракта и применяются только к
ответу Global Director. Scene Director schema не меняется. Version/task ID обновлён
до `global-director-v2.4`; rejected/partial v2.3 response не переиспользуется.

**Recovery EP001:** предыдущий запуск остановился после завершения `project_storyboard`
и на неуспешном `visual_story_global`. Семь завершённых semantic segmentation block
results хранятся в `storyboard_recovery` и при повторном запуске должны быть переиспользованы
по прежним task fingerprints. Новая MWS оплата на следующем запуске требуется для одной
новой задачи Global Director; затем последуют Scene Director задачи по всем storyboard
scenes. Не удалять `production_run`, `storyboard_recovery`, model_calls и production state.

Офлайн-проверки compact profile проверяют 28-сценный storyboard: все 28 scene IDs и
voice_text остаются в одном Global request payload, provider schema сокращает только
длины описательных полей и не меняет `minItems`/`maxItems` покрытия scenes. Полный CP-05
acceptance остаётся открытым до успешного Global v2.4, всех Scene Directors и bundle
validation.


## Дополнение v2.7 — фактический отказ Scene Director EP001 s_001 от 06.12.2026

На первом возобновлённом многосценовом запуске после успешного Global Director v2.4
MWS ответил для `s_001` за один запрос (`finish_reason=stop`, 3 772 completion tokens).
Ответ был полным, содержал два shots, но strict validation отклонил композицию.
Диагностика выявила четыре исходных нарушения и дополнительные нарушения, которые
проявились при полном офлайн-повторении: 

1. Три локальных объекта `user_msg_1..3` имели `exit_state=visible` при
   `continuity_id=null`. У каждого уже было собственное событие `appear`, поэтому
   переход внутри кадра описан событием, а граничные `entry_state/exit_state` не нужны.
2. У `TextContent.emphasis_spans[0]` диапазон был `[0,15)`, хотя точный уникальный
   фрагмент `Согласно архивам` занимает 16 символов.
3. Outgoing object continuity у `shot_01` ссылался на сам `shot_01`. В `shot_02` существует
   ровно один объект с тем же `continuity_id=chat_interface`, поэтому ссылка однозначно
   исправляется на `shot_02/chat_bg`.
4. Межсценовая связь `contrast` на будущую `s_002` включала `object_id` и
   `continuity_id`, хотя целевой shot/object ещё не известен (`shot_id=null`). Для
   non-object relation сохраняется только scene-level reference на `scene_id`;
   неподтверждённые object/continuity identifiers и состояния очищаются.
5. В экранный текст `ai_response` модель добавила неподтверждённые сведения: год 1924,
   имя A. Smith, название «Основы структуры», National Library Archive и URL
   `archive.org/smith_1924_foundations`. Это иллюстрация ошибки нейросети, но на экране
   она не была обозначена как вымышленная; числовой текст без trusted source refs
   закономерно отклоняется контрактом. Автоматически менять этот текст запрещено.

v2.7 обновляет Scene Director до `scene-director-v2.7` и добавляет точные правила:

- без `continuity_id` оба `entry_state` и `exit_state` должны быть null; локальную
  видимость управляют `initial_state` и события текущего shot;
- emphasis offsets задаются по точному `content.text`; если индексы ненадёжны,
  `emphasis_spans` следует оставить пустыми;
- для межсценовой non-object связи без известного целевого shot указывается только
  `scene_id`, без `object_id` и `continuity_id`;
- весь видимый текст подчиняется grounding: нельзя изобретать числа, имена, источники,
  архивы или URL; иллюстративный ошибочный ответ должен явно маркироваться как
  «Условный пример — данные не проверены» и использовать очевидные placeholders
  `[имя]`, `[дата]`, `[источник]`, `[ссылка]`.

Response normalizer v2.0 применяет только однозначные технические нормализации:
(а) speech/emphasis offsets пересчитываются по единственному точному совпадению;
(б) boundary states у локального объекта очищаются только при наличии соответствующего
visibility event и отсутствии continuity reference; (в) self-reference корректируется
только при единственном объекте с тем же continuity_id в правильном направлении;
(г) object details удаляются из scene-level non-object relation без target shot.
Исходный ответ MWS сохраняется в journal. Нормализатор не переписывает visible text,
не добавляет источники, не создаёт continuity IDs и не ослабляет Pydantic contract.

Реальный ответ v2.6 закреплён в fixtures
`mws_scene_s001_response_invalid_v2_6.json` и
`mws_scene_s001_source_scene.json`. Regression test доказывает две вещи: точные метаданные
нормализуются и plan проходит frozen contract после явной editorial замены выдуманной
вставки на маркированные placeholders; первоначальный текст с неподтверждёнными
числами по-прежнему отклоняется.

Новая версия scene prompt создаёт новые task IDs только для Scene Director. Сохранённый
Global Plan v2.4 и семь semantic storyboard block checkpoints не меняются и должны
переиспользоваться по прежним fingerprints. По production journal на момент отказа
был отправлен только один Scene Director запрос — `s_001` (v2.6); остальные 44 сцены
ещё не вызывались. Resume с v2.7 начнёт с новой задачи `s_001`, затем пойдёт
последовательно по остальным сценам.

**Проверки candidate v1.10:** CP-05 targeted — 37 passed; `compileall` — PASS;
общий набор без одного Chromium-dependent legacy теста — 629 passed, 3 skipped,
1 deselected. Полный прогон без фильтра показал ещё один инфраструктурный failure:
`test_media_production_synthesizes_each_exact_phrase_and_renders_fallback` не смог
запустить отсутствующий в Linux audit container Playwright Chromium executable.
Это не связано с Scene Director или изменениями v1.10; на Windows целевой browser test
должен запускаться с установленным Chromium.

**Статус CP-05 остаётся candidate до успешного v2.7 для всех 45 сцен, bundle validation
и проверки непрерывности.**
