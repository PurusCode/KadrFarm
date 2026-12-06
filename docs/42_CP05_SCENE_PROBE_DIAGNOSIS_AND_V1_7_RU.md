# CP-05 — диагностика MWS Scene probe и corrective candidate v1.7

- Дата: 27.11.2026
- Исходный commit проекта: `41b3e896a8d07e3cc947a5b3e0e99cefaabf3d42`
- Рабочая ветка: `feature/autonomous-video-engine-2`
- CP-05 status: candidate; не принят; production path не изменён

## 1. Что подтверждено диагностикой

Входной архив `KadrFarm_SOURCE_REVIEW_20261127_094313.zip` содержит:
- `scene_probe_summary.json`;
- `recovery/production_state.json`;
- полный raw model-call journal `recovery/model_calls/...json`.

Из journal следует:
- provider: `primary`;
- model: `video-farm-gemma-4-31b-test`;
- формат: prompt-only; `response_format` не отправлялся;
- SDK retries: 0;
- фактических HTTP create attempts: 1;
- `finish_reason=stop`;
- usage: 16 145 prompt tokens, 1 997 completion tokens;
- ответ не был усечён и сохранился целиком.

Следовательно, сетевой вызов завершился штатно. Ошибка возникла в строгой локальной валидации содержимого.

## 2. Ошибка речевых якорей

Authoritative voice_text для `s_001`:

> Нейросеть уверенно отвечает, даже когда ошибается.

Python string length: 50.

| Anchor | text_excerpt length | Returned range | Expected exact range |
|---|---:|---:|---:|
| `anchor_01` | 27 | `[0, 24)` | `[0, 27)` |
| `anchor_02` | 23 | `[25, 51)` | `[27, 50)` |

Оба фрагмента дословно и однозначно находятся в исходной строке; ошибка в предоставленных моделью индексах. Эта часть устранима без изменения текста — через поиск уникального точного подстрочного совпадения. Нечёткий поиск и переписывание `text_excerpt` недопустимы.

## 3. Вторая независимая ошибка композиции

После подстановки математически точных индексов исходный ответ всё равно не проходит `SceneCompositionPlan` validation:

- event: `camera_zoom`;
- action: `zoom`;
- target: `ai_response_text`;
- target kind: `text`;
- contract requires target kind `image` or `video`.

В композиции присутствуют только `shape`, `text`, `shape`; media object, к которому можно было бы привязать zoom, отсутствует. Поэтому нельзя автоматически переназначить событие на другой объект или молча удалить его. Scene Director должен создать совместимый с выбранными объектами план на новом запросе.

## 4. Что изменено в candidate v1.7

1. Добавлен deterministic speech-anchor offset normalizer:
   - сохраняет `text_excerpt` без изменений;
   - ищет точное подстрочное совпадение в authoritative `voice_text`;
   - требует ровно одно вхождение (включая пересекающиеся повторы);
   - вычисляет `char_start` / `char_end` по Python Unicode string indices;
   - отклоняет отсутствующие/повторяющиеся фрагменты;
   - записывает исходные/вычисленные индексы в validation journal;
   - raw provider response сохраняется без изменения.
2. Scene prompt явно запрещает назначать media-only actions `pan`, `zoom`, `ken_burns`, `play`, `freeze_frame`, `crossfade` на text/shape и другие non-media objects.
3. Базовый contract не изменялся и не ослаблялся.
4. Версии изменены: `scene-director-v2.5`, `visual-story-validator-v2.0.3`.
5. Stage journal теперь достоверно сообщает один HTTP create attempt на logical task.
6. Добавлен однократный MWS Scene probe v1.2 с повторной offline-проверкой сохранённого Global Plan.

## 5. Проверки в среде аудита

- `compileall` для изменённых Python modules: PASS.
- CP-05 focused tests: **30 passed**.
- Полный набор: **589 passed, 3 skipped, 1 failed**.
- Единственный failure: `tests/test_autonomous_director_overlay.py::test_media_production_synthesizes_each_exact_phrase_and_renders_fallback`; Playwright сообщил, что Chromium executable отсутствует в среде аудита. Это environment prerequisite, не CP-05 failure, но полный suite здесь не считается полностью зелёным.
- MWS v1.7 re-probe: **не выполнялся**.
- Full Global + sequential Scene run: **не выполнен**.
- CP-06 adapter и CP-07 E2E: **не начаты**, поскольку протокол проекта запрещает переходить дальше до acceptance CP-05.

## 6. Следующая контрольная точка

1. Применить CP-05 v1.7 source changes в рабочем Windows checkout.
2. Выполнить `run_kadrfarm_cp05_mws_prompt_only_scene_probe_v1_2.py` в режиме dry-run, затем один подтверждённый MWS вызов только для `s_001`; Global Plan повторно не генерировать.
3. При успешном ответе выполнить полный CP-05 run: один Global Plan и последовательная обработка всех сцен, включая resume, continuity и bundle validation.
4. Только после этого обсуждать acceptance commit/push CP-05 и переход к CP-06.

Никакие production/CLI/runtime/render/TTS/FFmpeg файлы этим candidate не менялись.
