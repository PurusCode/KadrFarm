# CP-05 Global Director truncation и compact profile v2.4 — 27.11.2026

## Фактический результат EP001

Первый production-run завершил semantic storyboard и вошёл в `visual_story_global`.
MWS ответил `finish_reason="length"`; причина — исчерпание `max_completion_tokens=8500`.
Движок корректно отклонил неполный JSON и сохранил raw response. До Kokoro, Scene
Directors, медиа, renderer и MP4 процесс не дошёл.

Не требуется менять текст сценария, делить Global режиссуру на части или менять
замороженный Visual Story 2.0 contract. Причина — слишком широкий provider-facing
ответный schema budget в описательных полях Global Plan.

## Изменение v2.4

- Global prompt version: `global-director-v2.4`.
- Output profile: `compact-whole-video-plan-v1.0`.
- Целевой размер Global ответа: 5500 completion tokens.
- Жёсткий предел API оставлен 8500 completion tokens.
- Один Global Director запрос по-прежнему покрывает все source scene IDs в исходном
  порядке. Никакого storyboard splitting или частичных global plans.
- Описательные поля получают компактные maxLength непосредственно в provider-facing
  JSON Schema. Это строгий поднабор Pydantic-контракта; canonical models/validators
  не ослабляются и не меняются.
- Общий стиль описывается один раз. До двух arcs и трёх motifs допустимы только при
  явной режиссёрской пользе. На каждую сцену — короткое purpose, конкретная strategy,
  короткая relation reason.
- Scene Director prompt/schema и лимит 7000 не изменяются.

## Почему не увеличиваем 8500

Увеличение лимита без ограничения объёма модели лишь переносит точку возможного
обрыва и увеличивает максимальную стоимость ответа. Новая схема прямо ограничивает
допустимую длину каждого пояснения и количество необязательных массивов, сохраняя
обязательное покрытие сцен. Цель 5500 оставляет запас до технического предела.

## Восстановление EP001 без повторной оплаты storyboard

1. Не удалять `output/episodes/EP001_NEURAL_NETWORKS_CONFIDENT_ERRORS/production_run`.
2. Не удалять `production_run/storyboard_recovery` и `production_run/engine/recovery`.
3. После установки v2.4 запустить тот же `run_episode_001.ps1`.
4. Local preflight снова будет DRY RUN и не отправит HTTP.
5. После подтверждения того же текста launcher продолжит тот же run.
6. `StructuredLLMRouter` проверяет fingerprint каждого `storyboard:block:<id>` и
   переиспользует сохранённые completed results. При неизменных script, schema,
   prompt, settings и provider эти семь сегментационных запросов повторяться не должны.
7. Failed task `visual_story:global:global-director-v2.3` не имеет валидного cached
   result. v2.4 использует новый task ID/fingerprint и отправит один новый Global
   request. Сцены будут обрабатываться после успешной валидации Global Plan.

Если fingerprint storyboard block не совпадёт, движок не должен молча считать старый
результат валидным. В таком случае запуск следует остановить и разобрать причину до
оплаты новых segmentation requests.

## Проверки офлайн

- CP-05 tests проверяют compact schema limits и один Global payload с 28 scene IDs;
  ни один ID/voice_text не удаляется.
- Проверяется, что provider schema — строгий поднабор canonical schema.
- Существующие проверки one Global call, exact schema transport, primary-only routing,
  resume, rejection of `finish_reason=length` и no SDK retry сохранены.
- Реальные MWS вызовы v2.4 пока не выполнялись.

**Статус:** готово к одному resume Global Director v2.4. Полная production acceptance
будет достигнута только после успешного Global Plan, всех Scene Directors, Kokoro,
renderer, MP4 QC и ручного просмотра ролика.
