# KadrFarm — Native Visual History Design V1 / Pilot 02

- **Версия:** 1.0
- **Дата:** 12.12.2026
- **Статус:** изолированный эксперимент; не production и не acceptance CP-06/CP-07
- **Базовый HEAD:** `b442bcb6e72d2b8970f8e3b62120df17dadd55cc`

## 1. Цель

Pilot 01 подтвердил работоспособность собственного native graphics пути: шесть коротких сцен, локальная озвучка Kokoro Dima, существующий `VisualStoryPlan 2.0`, Professional Browser Renderer V2, Chromium и FFmpeg сформировали MP4 без внешних изображений и API.

Pilot 02 проверяет следующий вопрос: можно ли управлять визуальным развитием всего ролика как единой историей, а не собирать независимые композиции по одной сцене.

Пилот содержит десять смысловых beats на тему «От догадки к проверенному решению». Повторяющийся сигнал-точка, кольцо контекста и линия рассуждения получают устойчивые `continuity_id`, меняют положение и участвуют в разных смысловых состояниях.

## 2. Граница архитектуры

```text
Authored Visual History Design V1
  ├─ Global visual thesis / arc
  ├─ Beat-level editorial purpose / composition
  ├─ Explicit motif identity / continuity
  └─ Relative event intent (0..1)
              │
              ▼  after real WAV measurement
Visual History Design Compiler V1
  ├─ measured WAV duration + SHA-256
  ├─ resolve relative event progress to seconds
  ├─ validate motif references / recurrence / evolution
  └─ compile to existing VisualStoryPlan 2.0
              │
              ▼
Existing Professional Browser Renderer V2
              │
              ▼
Chromium → FFmpeg → MP4 / contact sheet / QC audit
```

Новый слой не является renderer и не создаёт собственный таймлайн-видеокомпозитор. Вызов существующего `render_professional_plan()` сохраняется. Runtime-модели `VisualStoryPlan`, `Shot`, `VisualObject`, `VisualEvent`, а также Pipeline V2 и renderer не меняются.

Это не CP-06 authoring adapter и не подключение к замороженному `visual_story_contract_v2`. Документы CP-01/CP-06 сохраняют свою область ответственности. Пилот прямо фиксирует `cp06_authoring_adapter_used=false` и `production_pipeline_modified=false`.

## 3. Модель whole-video design

`VisualHistoryDesign` содержит:

- центральный визуальный тезис и краткое описание всей дуги;
- общий формат кадра и визуальный стиль;
- список явно объявленных continuity motifs;
- 8–12 упорядоченных `VisualBeat`;
- точный текст речи для каждого beat;
- editorial purpose, visual summary и связь с предыдущим beat;
- типизированный список runtime `VisualObject`;
- семантические `MotionCue` с относительным progress и длительностью.

`MotifDefinition.min_occurrences`, `min_spatial_delta` и `min_motion_events_per_beat` — **локальные требования конкретного design brief / пилотного acceptance target**, а не глобальные квоты KadrFarm. Пустой список motifs и отсутствие повторяющихся объектов остаются допустимыми в других проектах, если это следует из режиссёрского замысла. Это согласуется с ограничениями frozen authoring contract: нельзя навязывать всем роликам минимальную долю developing scenes или обязательный recurring motif.

## 4. Время и речь

В Visual History Design событие хранит нормализованный `progress` внутри речевого beat, а не абсолютные секунды. Compiler получает фактическую длительность WAV и SHA-256 каждого файла, рассчитывает offset/duration и создаёт `SpeechAnchor` в существующем runtime V2.

Продолжительность речи не выводится из числа символов/слов. При отсутствии полного измеренного audio manifest compilation блокируется. В `--silent-preview` создаются явно помеченные синтетические WAV фиксированной длительности; этот режим годится только для проверки графики и не считается озвученным acceptance run.

## 5. Continuity и движение

Пилот определяет три смысловых мотива:

1. `motif.signal_dot` — отдельное наблюдение, проходящее через всю историю.
2. `motif.signal_ring` — контекст/рамка проверки.
3. `motif.signal_path` — путь рассуждения.

Идентичность мотива задаётся через `VisualObject.continuity_id`. Положение, размер, соседние объекты и события могут меняться между сценами, но компилятор проверяет устойчивый runtime kind и выполнение явно заданных требований текущего brief.

Пилотный профиль требует минимум одного не-fade события в каждом beat. Используются уже существующие действия runtime V2: `move`, `scale`, `draw`, `highlight`, `fade_in`. Семантические операции, которых нет в runtime allow-list, здесь не имитируются и не подменяются.

Границы сцен в существующем pipeline остаются монтажными cuts. Пилот может визуально продолжать мотив через соседние композиции, но не заявляет реальный cross-shot morph или переход, которого runtime renderer не исполняет.

## 6. Нативная графика и ограничения

- Только HTML/CSS/SVG и объекты существующего runtime V2.
- `image` и `video` objects запрещены компилятором пилота.
- Внешние media/API requests не выполняются.
- Озвучка — локальный закреплённый Kokoro Dima, speed 0.9; fallback на другую voice запрещён.
- Рендер — существующий Professional Browser Renderer V2 / Chromium / FFmpeg.
- Разрешение 1920×1080, 25 FPS.
- Все сцены проходят общий all-shots preflight; при провале ни один MP4 segment не записывается.

## 7. Запуск

```powershell
python -m kadr_farm.native_visual_story_pilot_v2 `
    --output-dir .\output\native_visual_story_pilot_v2
```

Явный графический preview без диктора:

```powershell
python -m kadr_farm.native_visual_story_pilot_v2 `
    --output-dir .\output\native_visual_story_pilot_v2_silent `
    --silent-preview
```

Ожидаемые артефакты каждого уникального run directory:

- `video.mp4`;
- `video.contact.jpg`;
- `video.audit.json`;
- `preflight` и browser geometry reports;
- `visual_story_plan.json` — существующий runtime contract;
- `visual_history_design.json` — авторский whole-video design;
- `visual_history_design_audit.json` — continuity, beats, event inventory и scope;
- `run_manifest.json` и локальные WAV.

## 8. Acceptance gates Pilot 02

1. Compiler unit tests проходят на целевой Windows среде.
2. Речь полностью покрывает десять beats, WAV hashes сохранены, длительность взята из ffprobe/реальных WAV.
3. Все десять сцен проходят Chromium AutoFit и geometry QC без warnings/errors.
4. Каждый сегмент записан в полном ожидаемом количестве кадров; общий MP4 проходит ffprobe и audio/video duration gate.
5. Внешних медиа и API запросов — ноль.
6. Contact sheet и полный MP4 просматриваются человеком: связность мотива, читаемость, разнообразие композиций, уместность движения, отсутствие ощущения набора статичных слайдов.
7. Отдельно проверяется, что движение действительно меняет смысловую подачу, а не является декором.

Unit tests и успешная сборка MP4 не означают, что художественное качество принято или что KadrFarm production-ready.

## 9. За пределами этого пилота

Не включаются: LLM Global/Scene Director; frozen authoring contract integration; CP-06 adapter; изменение runtime VisualStoryPlan; изменение renderer/capability registry; общая политика motif quotas; production orchestrator/EP001; внешние assets; публикация.

Следующий архитектурный шаг после оценки пилота — отдельно решить, какие поля Visual History Design должны быть авторитетным результатом Global Director и как они проверяемо проходят через существующие CP-06/ExecutionPlan границы. Не вводить второй source of truth для сценария, storyboard или редакторского плана.
