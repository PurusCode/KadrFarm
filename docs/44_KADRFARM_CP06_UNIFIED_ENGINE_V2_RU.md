# KadrFarm Unified Video Engine V2 — CP-06/CP-07 интеграционный кандидат

- **Дата:** 27.11.2026
- **Статус:** интеграционный кандидат; полная многосценовая приёмка на Windows/MWS ещё не выполнена
- **Основа:** frozen Visual Story 2.0 authoring contract, CP-03 ExecutionPlan, Kokoro-ru v2 и Professional Browser Renderer V2
- **Ключевой модуль:** `src/kadr_farm/unified_video_engine_v2.py`

## 1. Назначение

Этот контур соединяет существующие компоненты в один ограниченный production workflow. Он не заменяет legacy CLI и не переключает основной production path.

Входом пока является проверенный storyboard JSON. Исследование темы, fact-check и редакционное написание сценария остаются отдельными входными стадиями существующего KadrFarm и не объявляются завершёнными этим модулем. Полная целевая студия дополнительно требует общего Project/Run Orchestrator и редакционного QC.

## 2. Полный путь выполнения

1. Загрузка и хеширование storyboard (`scenes[].id`, `scenes[].voice_text`). Порядок сцен сохраняется; пустые и повторные ID запрещены.
2. CP-05: один Global Director запрос, затем Scene Director по каждой сцене последовательно. Используется только `LLM_PRIMARY`; автоматического fallback и SDK retry нет. Соседние сцены и уже принятые scene plans передаются в continuity-контекст.
3. Проверка полного Global/Scene bundle и сохранение `authoring_bundle.json`. После успешной валидации bundle повторно используется без новых LLM-запросов.
4. CP-03: детерминированная компиляция в `ExecutionPlan`. Неготовый plan прекращает run до TTS.
5. Проверка необходимости Pixabay. Если есть image/video objects, а `PIXABAY_API_KEY` отсутствует, run приостанавливается до синтеза. После добавления ключа можно продолжить тот же run; сохранённые режиссёрские планы повторно не оплачиваются.
6. Kokoro-ru v2 Dima: речь режется на непрерывные фрагменты по авторским speech anchors. Каждый фрагмент синтезируется отдельно; окончательный WAV проверяется как 24 kHz mono PCM16, измеряется длительность и вычисляется SHA-256. Символьные индексы не переводятся во время пропорцией.
7. CP-06: strict adapter преобразует authoring bundle + ExecutionPlan + измеренные WAV + подтверждённые reference values в runtime `VisualStoryPlan` V2. Неподдерживаемые semantics отклоняются; тихое удаление/подмена запрещены.
8. CP-07: существующий `render_professional_plan()` разрешает assets, выполняет preflight всех shots, AutoFit/Geometry QC, рендерит browser compositions и собирает H.264/AAC MP4.
9. Формируются audit, contact sheet, release gate и единый workflow report. Публикация автоматически не запускается.

## 3. Контракт входного storyboard

Минимальная структура:

```json
{
  "title": "Название ролика",
  "scenes": [
    {
      "id": "s_001",
      "voice_text": "Полный текст первой смысловой сцены."
    },
    {
      "id": "s_002",
      "voice_text": "Полный текст следующей смысловой сцены."
    }
  ]
}
```

Это не просто список титров. `voice_text` — авторитетный текст диктора; планы обязаны ссылаться на него точными speech anchors. Содержательные факты и необходимые источники должны быть проверены до передачи storyboard в production engine.

## 4. Внешние зависимости и предварительная проверка

Перед любым MWS запросом `--dry-run` проверяет:

- ровно один настроенный `LLM_PRIMARY` (другие provider settings могут существовать, но не используются этим runner);
- `TTS_ENGINE=kokoro`, русский язык и голос `dima`;
- зависимости NumPy, ONNX Runtime, Hugging Face Hub, SoundFile и RUAccent;
- локальные Kokoro ONNX/G2P/voice assets, RUAccent dictionaries/models и `data/kokoro_stress_config.json`;
- SHA-256 ONNX модели и voice pack для pinned `zaakirio/kokoro-ru@d649c57`;
- запуск FFmpeg и FFprobe;
- установленный Playwright Chromium и локальный browser smoke test.

Тяжёлые веса моделей в source/install ZIP не включаются. Их нужно иметь в `data/models/` до старта. При полном наборе локальных файлов соответствующий Kokoro runtime использует их без повторного обращения к Hugging Face; несовпадение контрольной суммы блокирует синтез.

Любой авторский image/video object текущего frozen authoring contract требует поиска по Pixabay; для таких сцен обязателен `PIXABAY_API_KEY`. Если storyboard не содержит внешних image/video objects, ключ Pixabay необязателен. Секреты остаются только в локальном `.env`.

## 5. Проверенные значения и источники

Числа, графики, таблицы и формулы не должны выдумываться renderer. Когда authoring plan ссылается на `value_ref`, `content_ref` или иные проверяемые значения, передайте отдельный JSON через `--reference-values`.

Шаблон: `examples/unified_video_engine_v2_reference_values.template.json`.

Каждое фактическое значение должно иметь `display_value`, `source_ref`, `verified: true`; для арифметики/графиков/счётчиков также нужен корректный `numeric_value`. Иллюстративные данные должны явно маркироваться самим authoring contract как illustrative и не маскироваться под факты.

## 6. Команды Windows PowerShell

Предварительная проверка:

```powershell
python -m kadr_farm.unified_video_engine_v2 `
  --storyboard .\path\to\storyboard.json `
  --run-dir .\output\unified_runs\my_run `
  --dry-run
```

Полное выполнение после успешного DRY RUN:

```powershell
python -m kadr_farm.unified_video_engine_v2 `
  --storyboard .\path\to\storyboard.json `
  --run-dir .\output\unified_runs\my_run `
  --execute
```

Для продолжения после исправления локальной ошибки используется та же папка запуска:

```powershell
python -m kadr_farm.unified_video_engine_v2 `
  --storyboard .\path\to\storyboard.json `
  --run-dir .\output\unified_runs\my_run `
  --resume --execute
```

`--resume` требует исходную папку run и тот же storyboard hash. Завершённый run повторно не рендерится: возвращается существующий отчёт. Для другого storyboard нужен новый `--run-dir`.

Запросы к Global/Scene Directors тарифицируются отдельно: один Global запрос + по одному запросу на сцену, если их fingerprints ещё не имеют валидного кэшированного результата. Каждое логическое обращение выполняется один раз, без автоматического SDK retry/fallback. Перед стартом требуется точная фраза `RUN FULL KADRFARM VIDEO ENGINE`.

## 7. Выходные артефакты

Внутри `--run-dir`:

- `source_storyboard.json`, `run_manifest.json`;
- `authoring_bundle.json` — Global Plan + все Scene Plans;
- `execution_plan.json`, `execution_checkpoint.json`;
- `audio_alignment/` с Kokoro cache, измеренными WAV units и `speech_alignment_manifest.json`;
- `runtime_plan.json`, `runtime_adapter_report.json`;
- `final.mp4`, contact sheet, renderer work/preflight;
- renderer audit, `release_gate.json`;
- `recovery/production_state.json`, request/response journals, `unified_video_engine_report.json`.

`release_status=review_required` означает, что технический MP4 сформирован, но rights/editorial approval ещё требуется. Автоматическая публикация отключена.

## 8. Жёсткие ограничения CP-06

Адаптер не делает вид, будто новый authoring contract и runtime V2 идентичны. Любое неподдерживаемое действие, композиция, overlap policy, state transition, вложенный media asset или неподтверждённая числовая ссылка блокирует run с адресной диагностикой. Не ослаблять schema и не добавлять автоматическую подмену только ради получения MP4.

Эта версия поддерживает согласованное подмножество Professional Browser Renderer V2. Всё, что не покрыто capability registry и адаптером, должно быть добавлено отдельным исполнителем/контрактным расширением с тестами.

## 9. Статус приёмки на 27.11.2026

- CP-05: реальный MWS prompt-only probe `s_001` / один shot на v1.8 — passed. Полный Global + все Scene Directors на многосценовом исходном storyboard ещё не принят.
- CP-06: strict runtime adapter и speech alignment adapter реализованы как candidate; focused tests проходят.
- CP-07: выполнен реальный короткий renderer smoke через CP-06 с измеренным WAV-файлом, one-shot, 2.4 секунды, H.264 1920×1080/yuv420p/25 fps + AAC 44.1 kHz. Это проверяет реальный мост CP-06 → renderer, но не доказывает полноценный Kokoro/MWS/assets multi-scene production.
- Полный набор перед упаковкой: **619 passed, 3 skipped, 0 failed**. Skip: `num2words` не установлен (1 тест) и два browser-cache smoke не нашли отдельный Playwright Chromium executable в изолированном pytest cache. CP-05 focused: **32 passed**; unified runner focused: **7 passed**.
- Целевая Windows acceptance обязательна: локальный `--dry-run` должен проверить фактические модели Kokoro/RUAccent, FFmpeg/FFprobe и установленный Chromium; затем требуется один полный многосценовый run.

**Итог:** это единый исполняемый кандидат для полного пути storyboard → final MP4/QC, а не заявление о завершённой универсальной студии. До acceptance одного настоящего многосценового Windows run и редакторского просмотра production path остаётся неизменным.
