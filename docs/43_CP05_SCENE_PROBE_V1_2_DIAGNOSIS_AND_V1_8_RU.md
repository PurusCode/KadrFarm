# CP-05 Scene probe v1.2 — диагностика и corrective candidate v1.8

Дата: 27.11.2026  
Статус: локальный candidate; не принят; production path не изменён.

## 1. Источник и сетевой результат

Получен диагностический ZIP `cp05_mws_scene_probe_20261127T080851Z_61a35a06.zip`.
Он содержит `scene_probe_summary.json`, `recovery/production_state.json` и полный
model-call journal. Вызов выполнен к MWS Primary, model
`video-farm-gemma-4-31b-test`; `request_format_mode=prompt_only`, без `response_format`,
SDK retries = 0, HTTP create attempts = 1, timeout = 600 секунд.

Ответ завершился `finish_reason=stop`: 16 343 prompt tokens, 2 176 completion tokens.
Это не timeout, не truncation и не provider failure. `raw_response` сохранён без
изменения в model-call journal; production/source/config/CLI/Git не менялись.

## 2. Точные ошибки полученного JSON

1. `shots[0].composition.objects[1].entry_state` имел значение `fade_in`. Поле описывает
   состояние объекта и допускает только `hidden`, `visible`, `emphasized`, `dimmed`,
   `collapsed`, `expanded`, `transformed`, `removed`. `fade_in` — действие, не состояние.
2. `shots[0].events[0]` имел `action="reveal"` и дополнительное поле
   `progress_intent="to_complete"`. Это поле определено только для GraphicEvent с
   `action="fill_progress"`; VisibilityEvent `reveal` его не принимает.
3. `fallback_policy` имел `approved_visual_substitution=true` вместе с
   `asset_miss="retry_search"`. Валидатор разрешает substitution=true только с
   `alternative_asset` или `revise_director_plan`.

## 3. Речевой anchor

Исходный `voice_text` сцены `s_001`:

> Нейросеть уверенно отвечает, даже когда ошибается.

Модель указала anchor `[0,48)`, хотя точный текстовый excerpt имеет длину 50.
Candidate v1.7 exact unique-substring normalizer вычислил `[0,50)` без изменения
`text_excerpt`. Это единственная автоматическая нормализация: она математически
выводима из точного уникального фрагмента. Три смысловые ошибки выше автоматически
не меняются.

## 4. Офлайн replay

Сохранённый raw JSON помещён в regression fixture:

`tests/fixtures/visual_story_directors_v2/mws_scene_s001_response_invalid_v2_5.json`

Из fixture исключены prompt, endpoint, provider metadata, HTTP request, заголовки и
секреты. Повторный запуск `SceneCompositionPlan.model_validate` после anchor normalizer
воспроизводит те же три ошибки. Явно скорректированный тестовый вариант проходит
Pydantic и `validate_scene_composition_plan` после следующих предметных решений:

- новый объект без предыдущего состояния: `entry_state=null`;
- `reveal` не получает `progress_intent`;
- при `asset_miss="retry_search"` используется `approved_visual_substitution=false`.

Это не runtime autocorrect: изменения выполняются только в regression test, чтобы
доказать, что сам frozen contract допускает корректную комбинацию.

## 5. Candidate v1.8

Изменён только Scene prompt. Он явно описывает:

- список допустимых значений ObjectState и разницу между состоянием и действием;
- поле `progress_intent` только для `GraphicEvent(fill_progress)`;
- согласованные сочетания `FallbackPolicy`.

`SCENE_PROMPT_VERSION` обновлён с `scene-director-v2.5` до `scene-director-v2.6`,
чтобы не переиспользовать fingerprint/rejected task предыдущего prompt. JSON Schema,
Pydantic models, validators, validation policy, Global Plan, renderer, runtime, CLI,
production path, TTS и FFmpeg не изменены. Никакого fallback и post-processing
семантических полей не добавлено.

## 6. Проверки в рабочей среде аудита и следующий шаг

- `python -m compileall -q src tests tools` — PASS.
- `pytest -q tests/test_visual_story_directors_v2.py` — **32 passed**.
- Полный набор — **591 passed, 3 skipped, 1 failed**. Единственный failure:
  `tests/test_autonomous_director_overlay.py::test_media_production_synthesizes_each_exact_phrase_and_renders_fallback`;
  Playwright не нашёл Chromium executable в Linux-среде аудита
  (`chrome-headless-shell` отсутствует). Это prerequisite окружения, а не CP-05 assertion.
- Полный набор без этого единственного browser-dependent теста — **591 passed, 3 skipped**
  (1 deselected).
- Установщик v1.8 проверен на отдельной временной копии: DRY RUN PASS, INSTALL PASS,
  повторный DRY RUN распознал ALREADY APPLIED для всех семи файлов; после установки
  CP-05 tests — **32 passed**.

До установки и проверки в целевом Windows checkout v1.8 не считается принятой.
Следующий шаг — применить candidate, запустить compileall и полный Windows suite. Затем
допускается один подтверждённый MWS Scene probe только для `s_001` с сохранённым Global
Plan. При успешной строгой валидации необходимо выполнить полный последовательный
Global + Scene run, проверить resume, continuity и bundle validation. CP-06 и CP-07
не начаты.
