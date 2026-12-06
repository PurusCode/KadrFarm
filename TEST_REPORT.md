# Отчёт тестирования video-farm

Дата исходного отчёта: 2026-10-16
Актуализация: 2026-10-26 (TTS normalizer v0.2.2; gender-aware forms and punctuation fix)

## Результаты

- Синтаксическая проверка: `python -m compileall -q src tests` — успешно.
- Автоматические тесты после патча v0.2.2: `PYTHONPATH=src python -m pytest -q -rs` — **33 passed, 1 skipped** (real `num2words` integration test skipped because package is unavailable in the network-isolated container).
- Добавлена проверка передачи `PYTHONUTF8=1` и `PYTHONIOENCODING=utf-8` процессу Piper на Windows.
- Добавлены диагностические предупреждения для подозрительно длинной озвучки относительно количества слов.

## Ограничения

Автоматические тесты используют имитацию запуска Piper и не могут оценить слышимое качество русской речи. В пользовательском Windows-запуске четыре WAV были созданы, однако пользователь сообщил, что речь звучит как бессвязные буквы и числа. Этот прогон не считается успешным. Добавлен хотфикс возможного неправильного декодирования UTF-8 в дочернем процессе Windows; требуется повторно синтезировать контрольный сценарий и прослушать результат.

## Воспроизводимая команда на Windows

```powershell
.\.venv\Scripts\python.exe -m video_farm.cli tts --script data/piper_control_script.json --out output/piper-control-fixed --speed 1.0
```

Папка `output/piper-control-fixed` выбрана специально, чтобы сохранить предыдущие WAV для сравнения.


## Обновление от 25.10.2026 — пользовательский Windows-запуск

- `doctor` отработал на Windows 10 / Python 3.13.14 x64. Piper CLI, FFmpeg/FFprobe, Pillow и soundfile обнаружены; ключи YouTube, Pexels, Pixabay и LLM не настроены.
- Уже имеющаяся модель `ru_RU-dmitri-medium.onnx` и JSON-конфигурация были повторно использованы из `piper_test/models`; четыре WAV и `manifest.json` созданы без повторного скачивания модели. SHA-256 модели: `f073356ebc4bd0f80c5af58df2953a5988bd5bdab1eb38635ce960b071fbefcb`; конфигурации: `667ef3117bc642c2892d2ff7690d8bdc8ca4228aeaa783b2dc1416df632855e0d`.
- **Результат качества отрицательный:** пользователь отметил, что контрольные WAV содержат невнятную речь/наборы букв и чисел. Длительность в manifest: 174.451 секунды на 89 слов по полю `word_count`, это требует диагностики. Наличие WAV и статус `complete` в манифесте не считать успехом приёмки.
- Отдельный короткий прямой Piper-тест со фразой «Это контрольный тест русской озвучки» звучал нормально; полный контрольный сценарий через pipeline не прошёл.
- UTF-8 hotfix находится в этой версии кода; фактическое исправление после повторной генерации в новой папке ещё не подтверждено.
- Результат: автотесты (23 passed в отчётном окружении) и синтетический монтажный smoke-test остаются пройденными, но приёмка реального TTS и production-ready E2E **не пройдены**.


## Пользовательский Windows smoke-test — 25.10.2026

- `doctor`: Python 3.13.14 x64; FFmpeg 8.1.1, FFprobe; Pillow 12.3.0; soundfile 0.14.0; Piper TTS 1.8.0 из `.venv\Scripts\piper.EXE`; голос `ru_RU-dmitri-medium` в кэше; YouTube/Pexels/Pixabay и LLM `qwen2.5:3b` отмечены как настроенные (фактические внешние вызовы отдельно не тестировались).
- Запуск `tts` для `data/piper_cli_smoke_script.json` прошёл: 1 WAV, длительность 6.699 с, 22050 Hz, mono/16-bit PCM; manifest записал UTF-8 mode и отсутствие warnings. Синтез занял 4.824 с. Приложенный sample прослушан и звучит разборчиво.
- Вывод: простой русский текст после UTF-8 hotfix подтверждён. Приёмка четырёхблочного контрольного сценария, полный рендер MP4 с реальным звуком и коммерческие права выбранного голоса остаются открытыми.


## Дополнение 25.10.2026 — оценка естественности и подготовка A/B-стенда

- По сообщению пользователя, предоставленный фрагмент `01_russian_phonetics.wav` звучит явно синтетически и не проходит требование естественности. Это ручная качественная оценка, не автоматический тест; конкретный манифест фрагмента не был приложен.
- Добавлены `data/tts_quality_benchmark_script.json`, `tools/kokoro_onnx_benchmark.py`, `requirements-kokoro-onnx-test.txt` и `docs/08_tts_quality_benchmark.md`. Они готовят изолированный A/B-тест, но не означают, что Kokoro уже установлен или прошёл аудиоприёмку.
- Скрипт Kokoro проверен только на синтаксис (`py_compile`); загрузка весов и запуск инференса на Windows в нашей среде не выполнялись. Нельзя утверждать, что зависимости совместимы без пробного запуска.
- `python -m compileall -q src tests tools` успешно; `PYTHONPATH=src python -m pytest -q`: **30 passed**. Автотесты проекта не измеряют естественность TTS и не подтверждают лицензию.


## Kokoro-ru v2 ONNX — первый пользовательский Windows inference, 25.10.2026

- В отдельном `.kokoro-venv` установлены тестовые зависимости; `misaki 0.9.4` был установлен из upstream GitHub `main.zip` для обхода PyPI Python-version metadata issue. Для запуска включён UTF-8 mode (`-X utf8`) из-за чтения `kokoro-config.json` с системной кодировкой Windows.
- Скрипт первоначально остановился на внутреннем ограничении: IPA 587 символов для `narrative` превышала лимит 510. После замены скрипта на вариант с автоматическим разбиением длинных блоков запуск прошёл успешно.
- Результат: 4/4 блока, 4 WAV и `manifest.json`, revision `d649c57`, ONNX Runtime 1.31.0, модель hash `e5bc91f0b15fa85886a82a4fb87e2345fc3de3e6025820a059dde215eb154071`, voice pack hash `e774e8859604164aa27c393fa4393c3a4ff2162d37911a39574551edbc801dcb`.
- Общая длительность WAV: 87.13 с; фактическое время синтеза: 26.91 с; RTF ≈0.309. Пиковая RAM не измерена.
- Предупреждение `[transformers] PyTorch was not found` присутствует, но не блокирует ONNX Runtime inference; не считать это ошибкой текущего прогона.
- **Статус:** техническая генерация пройдена; субъективная аудиоприёмка не выполнена. Следующий шаг — прослушать все четыре WAV и оценить naturalness, intelligibility, stress/pronunciation, pauses; затем запустить Piper на том же исходном JSON для A/B. Лицензия/production status не меняются на основании технического результата.


## Пользовательская оценка A/B TTS — 25.10.2026

- Kokoro-ru v2 Dima: 3,5/5. Пользователь отмечает немного детский тембр и неправильное склонение/чтение чисел. Технический inference не равен принятию аудио; требование ≥4/5 не выполнено.
- Piper Dmitri: 2,5/5. Пользователь отмечает проглатывание окончаний, ошибки склонения чисел и частые неправильные ударения. Критерий приёмки не выполнен.
- Ни одна модель не принята в качестве производственной. Для следующего эксперимента добавлен `data/tts_numbers_prenormalized_script.json` с датой, временем, процентом, температурой, размером и стоимостью, заранее записанными словами и контекстно согласованными окончаниями. Запустить его на обоих движках, чтобы отделить ошибки произношения цифр от качества тембра/просодии.
- Отдельные юридические блокеры остаются открытыми: права конкретных голосов Piper и выполнение flow-down условия OpenRAIL/Dialogs для публичных выходов Kokoro.


## Дополнение 25.10.2026 — ручной тест произносимого текста

Пользователь сообщил, что числа стали звучать правильно, когда были заранее преобразованы в слова с согласованными окончаниями. Это ручной/изоляционный тест на входном тексте, а не новый автоматический тест и не доказательство внедрённого нормализатора. Добавлены unit-тесты ограниченного числового нормализатора, поэтому общее число тестов выросло до 30. В текущем контейнере `num2words` не установлен (сетевой доступ к PyPI недоступен); числовые unit-тесты используют детерминированный тестовый двойник. Реальное поведение `num2words`, нормализованный текст и повторное аудио на Windows должны быть подтверждены отдельно. Это не меняет ручные оценки качества: Kokoro Dima 3,5/5, Piper Dmitri 2,5/5; ни один голос не принят.


## Автоматическая нормализация `voice_text` — 25.10.2026

- Добавлен `src/video_farm/text_normalization.py` v0.2.0 и зависимость `num2words>=0.5.14,<0.6` в extra `[tts]`/`[test]`.
- Поддерживаются явные шаблоны: даты, время, проценты, валюты, распространённые единицы измерения и отдельные названия моделей. Необработанные числа остаются в тексте и передаются в manifest как `unconverted_numeric_tokens`, не выдаются за успешно нормализованные.
- Piper manifest записывает исходный/нормализованный `voice_text`, хеши и версию/backend нормализатора; `doctor` сообщает, доступна ли зависимость.
- Проверки: `python -m compileall -q src tests tools` — успешно; `PYTHONPATH=src python -m pytest -q` — **30 passed**. Эти тесты запускаются с тестовым двойником `num2words`, так как зависимость нельзя установить в текущем контейнере.
- Статус: реализация и unit-тесты выполнены; автоматическая озвучка с настоящим `num2words` и сравнение WAV не выполнены. Не объявлять нормализатор принятым до пользовательской проверки на Windows.


## Автоматическая нормализация текста TTS v0.2.1 — 25.10.2026

- Вызовы русской локали стандартизированы на коротких кодах `case` `n/g/d/a/i/p`. Исходный код `num2words 0.5.14` также принимает английские aliases, поэтому прежний код не считаем доказанной причиной runtime-сбоя. Mock-тесты теперь используют единый канонический формат.
- Моки тестов приведены к публичному API пакета. Добавлен интеграционный тест, который автоматически проверяет реальный `num2words`, когда он установлен; в окружении без доступа к PyPI он пропускается.
- `PYTHONPATH=src python -m compileall -q src tests tools` и `PYTHONPATH=src python -m pytest -q`: результат будет указан после повторного прогона. Этот контейнер не имеет доступа к PyPI, поэтому настоящий пакет здесь не удалось установить; проверка его реального результата остаётся обязательной на Windows.


## Текущее состояние нормализатора v0.2.1 — 25.10.2026

- Вызовы русской локали стандартизированы на коротких кодах `n/g/d/a/i/p`. Исходный код версии 0.5.14 также принимает английские aliases, поэтому это явная канонизация аргументов, а не доказательство runtime-ошибки прежнего варианта. Моки приведены к каноническому формату.
- Добавлен интеграционный тест реальной зависимости для даты, времени, процентов, температуры, размера файла и валюты.
- Проверки в изолированном контейнере: `python -m compileall -q src tests tools` успешно; `PYTHONPATH=src python -m pytest -q` — **30 passed, 1 skipped**. Skip ожидаемый, потому что контейнер не имеет доступа к PyPI и `num2words` отсутствует.
- **Не подтверждено:** интеграция с реальным `num2words` и генерация/прослушивание WAV после автоматической нормализации на Windows. Требуется выполнить `docs/10_windows_normalizer_validation.md`.


## Нормализатор v0.2.2 — 26.10.2026

- На Windows пользователь установил `num2words 0.5.14` в основное и Kokoro-окружение и запустил нормализатор v0.2.1. Реальная строка была сформирована, но пользователь отметил, что согласование не всегда верно.
- Из кода выявлена проблема: числительное не выбирало женский род для счётных слов `минута`, `секунда`, `миллисекунда`, в том числе в записи времени `HH:MM`. Также `normalize_for_speech` глобально заменял тире на запятую.
- Патч v0.2.2 изменяет выбор рода для известных женских единиц и минут, сохраняет тире и добавляет regression tests.
- Локальный контейнерный прогон после патча: `PYTHONPATH=src pytest -q -rs` — **33 passed, 1 skipped**; `compileall` прошёл. Пропущен тест реальной библиотеки `num2words`, недоступной в контейнере.
- **Не проверено:** запуск v0.2.2 в Windows с настоящим `num2words 0.5.14`, результат фактической нормализации и аудио. Не присваивать нормализатору статус принятого до этого прогона.


---

# Финальная проверка полного комплекта Unified Engine V2 — 27.11.2026

Эта запись относится к текущему исходному пакету, в котором добавлен `project_orchestrator_v2.py`, новые тесты оркестратора и единая установка Visual Renderer. Более ранние исторические результаты выше не являются итоговым статусом текущего комплекта.

- `python -m compileall -q src tests tools` — PASS.
- `python -m pytest -q -rs` — **625 passed, 3 skipped, 0 failed** (15,35 секунды).
- Пропуск `tests/test_text_normalization.py`: отсутствует реальный пакет `num2words` в изолированной среде; тест реальной зависимости ожидаемо пропущен.
- Два пропуска browser-cache smoke tests (`tests/test_visual_professional_layout_v2.py`, `tests/test_visual_story_preview_v2.py`): эти тесты используют отдельный временный Playwright browser cache без Chromium. Остальные тесты браузерного рендера в основном cache прошли.
- `PYTHONPATH=src python -m kadr_farm.project_orchestrator_v2 --help` — PASS; доступны команды `prepare` и `run`.
- `tests/test_project_orchestrator_v2.py` — 6 passed; покрыты только primary provider, fingerprints/resume, редакторский approval gate, DRY RUN без побочных эффектов и ручной release-review package.
- Реальный MWS probe: одна сцена `s_001`, один shot, Scene Director prompt v2.6 — passed согласно пользовательскому Windows логу. Это не является приёмкой всех сцен.
- Реальный renderer smoke: один короткий 2,4-секундный MP4, 1920×1080, H.264/yuv420p, 25 fps, AAC 44,1 кГц; geometry QC passed. Это не является полным production E2E.

**Не подтверждено этим отчётом:** полная многосценовая генерация через MWS, длительная Kokoro-озвучка на локальных весах, разрешение реальных Pixabay-ассетов, пользовательская проверка естественности голоса и просмотр финального ролика. Для статуса production-ready нужна сквозная приёмка на Windows с локальным `.env` и моделями. Автоматическая публикация выключена.

## 2026-12-06 — CP-05 Scene Director v2.7 candidate (offline replay)

- `python -m compileall -q src tests tools` — PASS.
- `tests/test_visual_story_directors_v2.py` — **37 passed**.
- Full suite, excluding the one browser-dependent legacy test
  `test_media_production_synthesizes_each_exact_phrase_and_renders_fallback` —
  **629 passed, 3 skipped, 1 deselected**.
- Unfiltered full-suite run — **629 passed, 3 skipped, 1 failed**. The sole failure is
  the same legacy media-render test attempting to launch a Playwright Chromium binary
  absent from this isolated Linux audit container. This is an environment limitation,
  not a CP-05 code assertion failure.
- Regression replay uses the actual saved MWS `s_001` v2.6 response. The normalizer
  corrects only uniquely grounded indices and unambiguous continuity references. The
  response remains rejected while its ungrounded fabricated numeric overlay is present;
  after an explicit editorial replacement with labelled placeholders, the frozen
  SceneCompositionPlan contract passes.
- No live MWS calls were made for v2.7. The completed Global v2.4 and seven storyboard
  checkpoints are preserved; the new scene prompt version changes Scene task IDs only.
