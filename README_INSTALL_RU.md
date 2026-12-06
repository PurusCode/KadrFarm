# Установка полного проекта KadrFarm

Этот комплект содержит исходный проект целиком в пределах исходного кода, тестов, документации, конфигураций и инструментов. В него включён единый контур Project Orchestrator V2: выбранная тема → сценарий → редакторская проверка → смысловая раскадровка → Global/Scene Directors → CP-03 → Kokoro → CP-06 → Professional Renderer → MP4/QC → пакет ручной проверки перед публикацией.

## Что сохраняется при обновлении

В архив намеренно не входят `.env`, `.git`, `.venv`, `data/models`, `data/audio`, `data/cache`, `data/usage`, `output` и `backups`. Распаковка поверх существующего `D:\my_projects\KadrFarm` не удаляет эти каталоги и не перезаписывает локальный `.env`. Тяжёлые веса Kokoro/RUAccent не распространяются в ZIP.

## Распаковка поверх текущего проекта

Сохрани ZIP в корень `D:\my_projects\KadrFarm`. Из PowerShell, открытого в этом каталоге, выполни:

```powershell
Expand-Archive -LiteralPath .\KadrFarm_FULL_PROJECT_UNIFIED_ENGINE_V2.zip -DestinationPath $PWD -Force
```

Архив содержит файлы проекта с относительными путями (`src`, `tests`, `docs`, `data`, `tools`). Команда обновит исходный код и добавит новые файлы, не удаляя существующие файлы/каталоги, которых нет в архиве. Для дополнительной страховки перед распаковкой можно сделать обычную копию папки проекта.

## Зависимости

Если зависимости уже установлены, сначала проверь их командой `python -m kadr_farm.cli doctor`. Для новой или обновляемой среды запусти из корня проекта:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
.\install.ps1
```

Установщик использует Python 3.12 или 3.13 x64, устанавливает extras `[tts,test,visual]`, проверяет/устанавливает Playwright Chromium и запускает тесты. Если `.env` уже существует, он сохраняется. Сам установщик не скачивает тяжёлые модели Kokoro/RUAccent и не устанавливает FFmpeg.

## Полный рабочий путь

### 1. Получить кандидатов тем (при необходимости)

```powershell
python -m kadr_farm.cli discover --region RU
python -m kadr_farm.cli discover-editor
```

Открой `output\discovery\editor.html`, выбери тему и сохрани редакторский отбор. Поиск использует официальный YouTube API; производные метрики, отключённые политикой проекта, не рассчитываются.

### 2. Подготовить сценарий по выбранной теме

```powershell
python -m kadr_farm.project_orchestrator_v2 prepare `
  --topic "Тема будущего ролика" `
  --run-dir .\output\project_runs\my_first_video `
  --research .\path\to\research_notes.txt
```

`--research` необязателен. Файл исследования должен быть UTF-8. Команда использует только `LLM_PRIMARY`, создаёт `script.json` и `script_review.json`, не запускает TTS или производство видео. Запрос отправляется после явного подтверждения `PREPARE KADRFARM SCRIPT`.

Открой сценарий и проверь факты, источники, числа, формулировки и структуру. Если нужно, отредактируй `script.json`. Кандидатные ссылки и claims от модели не считаются проверенными.

### 3. Полная предварительная проверка

```powershell
python -m kadr_farm.project_orchestrator_v2 run `
  --script .\output\project_runs\my_first_video\script.json `
  --run-dir .\output\project_runs\my_first_video `
  --dry-run
```

DRY RUN не отправляет запросов модели, не синтезирует речь и не создаёт видео. Он проверяет наличие локальных зависимостей, моделей, FFmpeg/FFprobe и Playwright Chromium. Предупреждение об отсутствии `PIXABAY_API_KEY` означает, что если режиссёрский план потребует внешние фото/видео, выполнение остановится до TTS; сохранённые режиссёрские планы можно будет продолжить после добавления ключа.

### 4. Полное производство

После редакторского одобрения сценария:

```powershell
python -m kadr_farm.project_orchestrator_v2 run `
  --script .\output\project_runs\my_first_video\script.json `
  --run-dir .\output\project_runs\my_first_video `
  --approve-editorial `
  --execute
```

Подтверди запуск фразой `RUN FULL KADRFARM PROJECT`. Контур выполняет смысловую раскадровку (с checkpoint на каждый блок), один Global Director, Scene Director по каждой сцене, CP-03, измеренную озвучку Kokoro, CP-06 адаптер, Professional Browser Renderer, MP4/QC и пакет ручной проверки. Используется только `LLM_PRIMARY`; автоматического переключения на SECONDARY нет. Возможны дополнительные вызовы при восстановлении невалидного ответа структурированного storyboard-этапа.

Для продолжения после локальной ошибки используй тот же `--run-dir` и добавь `--resume`:

```powershell
python -m kadr_farm.project_orchestrator_v2 run `
  --script .\output\project_runs\my_first_video\script.json `
  --run-dir .\output\project_runs\my_first_video `
  --approve-editorial `
  --resume `
  --execute
```

Уже сохранённые storyboard, Global/Scene планы и успешные стадии будут переиспользованы по fingerprint; изменённый сценарий после старта производства нельзя подменить внутри того же run.

## Выходы

В `output\project_runs\my_first_video` сохраняются сценарий, рецензия, storyboard, model-call journal, вложенный каталог `engine` с `authoring_bundle.json`, `execution_plan.json`, измеренными WAV, `runtime_plan.json`, `final.mp4`, contact sheet, audit и release gate. В `publication_review` создаётся `project_release_review.json`/`.txt` с claims, правами на материалы и контрольным списком редакторской приёмки.

**Автоматическая загрузка в VK Видео/RuTube выключена.** Перед публикацией нужно просмотреть весь ролик, проверить факты и лицензию каждого внешнего материала, подтвердить атрибуцию и вручную выполнить загрузку.

## Ограничения, которые нельзя скрывать

- В source ZIP нет `.env`, секретов и тяжёлых весов моделей. Используется твой локальный `.env` и `data/models`.
- Полная многосценовая приёмка MWS + Kokoro + Pixabay + Renderer должна быть выполнена в Windows-среде владельца проекта. Один реальный Scene probe `s_001` и короткий renderer smoke не заменяют её.
- Внутренний токен ChatGPT нельзя использовать как API-ключ для локального приложения. KadrFarm работает с настроенным `LLM_PRIMARY`.
- Скрипт/claims, сгенерированные LLM, не являются автоматически фактчекнутыми. Выпуск остаётся `human_review_required` до просмотра человеком.
