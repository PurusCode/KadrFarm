# KadrFarm — Native Visual Story Pilot 02: reliability and QC recovery

- Версия пакета: 1.0.1
- Дата: 12.12.2026
- Базовая ветка: `feature/autonomous-video-engine-2`
- Базовый HEAD: `b442bcb6e72d2b8970f8e3b62120df17dadd55cc`
- Область: только изолированный runner/recovery для Native Visual Story Pilot 02

## 1. Почему создан этот пакет

Pilot 02 уже прошёл Chromium preflight по всем десяти сценам и записал/закодировал все десять сегментов. После сборки MP4 процесс остановился на извлечении семантических кадров для контактного листа. Исходная реализация формировала одно длинное FFmpeg `select=eq(n,...)` выражение примерно на 112 точных индексов. На целевой машине FFmpeg не смог разобрать/инициализировать это выражение.

Предыдущий пакет исправления также останавливался до изменения файлов: его установщик закреплял SHA общего `visual_professional_qc_v2.py` жёстким значением и не показывал фактические хеши локального файла и локального манифеста. Такой baseline gate оказался недостаточно диагностируемым и чрезмерно хрупким.

## 2. Решение

Пакет **не изменяет** `visual_professional_qc_v2.py`, `visual_professional_pipeline_v2.py`, `visual_professional_renderer_v2.py`, `visual_story_v2.py`, CP-06 adapter, Production Director или EP001.

Новый модуль `native_visual_story_pilot_v2_reliable.py` предоставляет два безопасных пути:

1. `--repair-existing-run`: завершает QC для уже созданного Pilot 02 MP4. Повторно использует MP4, WAV, `VisualStoryPlan`, preflight-отчёт и per-shot geometry JSON. Не запускает Chromium, TTS, FFmpeg video encode и не переписывает готовый MP4.
2. Обычный запуск: передаёт существующему `visual_professional_pipeline_v2` новую функцию извлечения контактных кадров только внутри процесса Python, затем вызывает существующий Pilot 02. Runtime `VisualStoryPlan 2.0` и `Professional Browser Renderer V2` остаются прежними.

### 2.1. Пакетное извлечение

Точные frame index извлекаются пакетами по 16 кадров. Сохраняются исходные индексы, порядок, shot IDs и semantic states. Для каждого пакета проверяется ожидаемое количество файлов. Все JPG декодируются через Pillow до публикации финальных файлов. Временные файлы создаются во временной папке того же тома. Если пакет завершается ошибкой, частичный набор удаляется, а предыдущий набор semantic frames восстанавливается.

Это не прореживание contact sheet: запрошенные кадры не отбрасываются и не заменяются приблизительными.

### 2.2. Recovery существующего MP4

Перед созданием contact sheet recovery:

- проверяет наличие исходного MP4, runtime plan, измеряемых WAV, design audit и preflight report;
- требует `preflight.status=passed` и успех каждой сцены;
- проверяет видео- и аудиопотоки, H.264, разрешение и длительность;
- проверяет точное число видеокадров через FFprobe относительно скомпилированного runtime timeline;
- требует geometry JSON для каждого сегмента и отсутствие geometry errors;
- заново строит event timeline и список точных semantic frame requests;
- создает `video.contact.jpg`, `video.audit.json`, `run_manifest.json` и `contact_frame_recovery.json`.

MP4 и WAV остаются неизменными. SHA-256 исходного MP4 записывается в recovery report.

## 3. Профиль целевой машины

Профиль рассчитан на Windows, Intel Core i5-11400, 32 ГБ RAM без дискретной GPU, FFmpeg/FFprobe и установленный KadrFarm Playwright/Chromium:

- графика остаётся HTML/CSS/SVG и рендерится существующим Chromium;
- видео остаётся 1920×1080 при 25 FPS, если это указано в plan;
- извлечение семантических кадров ограничивает filter worker threads одним потоком и держит одну небольшую группу точных индексов на FFmpeg invocation;
- не добавляются внешние media API, стоки, GPU SDK, новые модели или автоматический fallback;
- голосовой режим продолжает использовать закреплённый Kokoro Dima со скоростью 0.9 через существующий Pilot 02 code path.

Использование software H.264/CRF и умеренного профиля рендера оставлено существующему Pipeline V2. Пакет не пытается автоматически включать аппаратное ускорение, которое на этой машине недоступно/не гарантировано.

## 4. Применённые практики и ограничения

- FFmpeg: bounded batches вместо одного большого expression; точный `-frames:v`; `-fps_mode passthrough`; отдельная проверка количества полученных файлов. Это делает post-render QC ограниченным по памяти и диагностируемым.
- Playwright/Chromium: переиспользуется готовый browser recording path и штатный video context lifecycle; пакет не открывает дополнительные параллельные браузеры.
- Качество: geometry/preflight и event timing не ослабляются. Recovery требует успешные исходные проверки и не объявляет QC успешным, если кадры/geometry/таймлайн не совпали.
- CSS-анимации: MDN отмечает, что `left`, `top`, `font-size` и другие геометрические свойства могут вызывать layout/repaint, тогда как `transform` и `opacity` обычно лучше подходят для плавного движения. В общем Renderer V2 действие `move` исторически использует `left/top`. Этот пакет его не меняет, потому что это общий renderer и потребовался бы отдельный renderer-level regression suite. Это зафиксированная следующая оптимизация, а не скрытое изменение поведения.
- Видеоэстетика: техническая приёмка не является художественной. После recovery нужен просмотр всего MP4, оценка смысловой связи кадра с речью, читаемости, темпа, разнообразия композиций и развития мотивов.

## 4.1. Исправление 1.0.1 — import cache consistency

Результат первого локального install regression выявил, что `from . import visual_professional_qc_v2` мог взять устаревший атрибут из package namespace, когда актуальный объект модуля уже был подменён в `sys.modules`. В таких условиях smoke-hook и тест видят разные объекты модулей: Pipeline patch применяется не к тем модулям, которые реально используются в процессе.

`patch_pipeline_contact_extractor()` теперь разрешает оба модуля через `importlib.import_module()` и дополнительно проверяет, что обе текущие module references используют одну и ту же batched-функцию. Regression-тест сначала создаёт stale package attributes, затем устанавливает актуальные test doubles в `sys.modules`, что воспроизводит исходную последовательность и подтверждает выбор актуальных объектов. Общие файлы QC/Pipeline на диске не изменяются.

## 5. Установка

Установщик проверяет ветку/HEAD, staged changes, committed manifest entries и актуальные Pilot 02 файлы по локальному `SHA256SUMS.txt`. Он не требует, чтобы общий QC-модуль совпадал с отдельным хешем, взятым из удалённого baseline: файл QC не изменяется. Если этот файл отличается от локального SHA manifest, установщик показывает оба значения и сохраняет файл без изменений; runtime pytest/import затем проверяет совместимость.

Перед добавлением файлов создаётся backup `SHA256SUMS.txt`. При ошибке удаляются только созданные этим пакетом файлы и восстанавливается только манифест из этого backup. Старые `??`-файлы и каталоги не удаляются.

## 6. Команды

### Сначала восстановить QC-артефакты уже созданного Pilot 02

```powershell
python -m kadr_farm.native_visual_story_pilot_v2_reliable `
    --repair-existing-run .\output\native_visual_story_pilot_v2_silent\run_20261212_145028_000705
```

Это предпочтительный первый шаг: исходный лог показывает, что MP4-сегменты были созданы и проблема случилась после их записи, на извлечении contact frames.

### Если файл MP4 в предыдущем run отсутствует или проверка recovery обнаружит несоответствие

```powershell
python -m kadr_farm.native_visual_story_pilot_v2_reliable `
    --silent-preview `
    --output-dir .\output\native_visual_story_pilot_v2_reliable_silent
```

### После просмотра silent video — настоящая озвучка

```powershell
python -m kadr_farm.native_visual_story_pilot_v2_reliable `
    --output-dir .\output\native_visual_story_pilot_v2_voice
```

Только последний режим запускает локальный Kokoro Dima. Внешние LLM/API и media sources не вызываются.

## 7. Что считается успешным результатом

Для repair:

- `run_manifest.json` содержит `status=complete` и `recovered_without_rerender=true`;
- `contact_frame_recovery.json` содержит одинаковые `requested_frames` и `extracted_frames`;
- `video_sha256_before_recovery` и `video_sha256_after_recovery` совпадают, а `video_sha256_unchanged=true`;
- `video.contact.jpg` и `video.audit.json` созданы;
- исходные preflight и geometry reports остаются passing.

Для нового render — дополнительно все сцены должны пройти Chromium preflight, все сегменты должны пройти geometry QC, frame count и audio/video duration gates, а semantic contact frames должны быть извлечены полностью.

## 8. Источники практик

- MDN, CSS and JavaScript animation performance: https://developer.mozilla.org/en-US/docs/Web/Performance/Guides/CSS_JavaScript_animation_performance
- MDN, Animation performance and frame rate: https://developer.mozilla.org/en-US/docs/Web/Performance/Guides/Animation_performance_and_frame_rate
- FFmpeg filters documentation: https://ffmpeg.org/ffmpeg-filters.html
- FFmpeg codecs / libx264 options: https://ffmpeg.org/ffmpeg-codecs.html
- Playwright Python videos: https://playwright.dev/python/docs/videos

Эти документы описывают общие практики браузерной анимации, FFmpeg и записи страниц. Они не подтверждают субъективное качество именно KadrFarm MP4.
