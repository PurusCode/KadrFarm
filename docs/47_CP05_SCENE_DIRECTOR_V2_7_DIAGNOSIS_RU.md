# CP-05 Scene Director v2.7 — диагностика EP001 s_001

Дата: 06.12.2026

## Краткий вывод

MWS Primary авторизован и доступен: новый API key `sa-inferencer` прошёл минимальный
ping (`OK`, 0,742 с). Global Director v2.4 успешно завершён. Первый Scene Director запрос
для `s_001` (prompt v2.6) завершился штатно (`finish_reason=stop`, 3 772 completion tokens),
но ответ отклонён строгой схемой. Это ошибки контракта/семантики ответа, не сети.

## Состояние recovery

- Семантическая раскадровка: 7/7 блоков завершены; storyboard содержит 45 сцен.
- Global Director v2.3: отклонён из-за исчерпания 8 500 completion tokens.
- Global Director v2.4: completed, result сохранён в `engine/recovery/llm_results`.
- Scene Director v2.6: только `s_001`, один запрос, rejected.
- Остальные 44 Scene Director задачи не создавались/не отправлялись.
- Общая model_call_count в переданном engine state: 4 (Global v2.3, два вызова Global v2.4 включая отказ авторизации, Scene v2.6).

Не удалять `production_run`, `storyboard_recovery`, model call journals или production state.

## Ошибки сырого ответа

1. `user_msg_1`, `user_msg_2`, `user_msg_3` — `continuity_id=null`, `exit_state=visible`,
   но у каждого есть локальный `VisibilityEvent(action=appear)`. Boundary states не нужны:
   локальный переход уже задан событием.
2. В `ai_response.content.emphasis_spans[0]` excerpt `Согласно архивам` (16 символов),
   но модель выдала диапазон `[0,15)`.
3. `shot_01.continuity.outgoing[0]` ссылался на собственный `shot_01/chat_bg`;
   единственный более поздний объект с `continuity_id=chat_interface` находится в `shot_02`.
4. `shot_02` outgoing relation `contrast` на `s_002` содержал будущий `object_id` и
   `continuity_id`, хотя целевой shot ещё неизвестен. Для scene-level non-object relation
   должны остаться только `scene_id`, а shot/object/continuity/state поля — null.
5. Text overlay `ai_response` содержал неподтверждённые имя, год, дату, название публикации,
   архив и URL. Строгий `TextContent` validator правильно отвергает числовой текст без
   trusted `text_source_ref/source_refs`. Сценарий говорит только о примере ответа с точными
   датами/именами/ссылкой, но не утверждает эти вымышленные значения.

## Что делает v2.7

- Prompt version изменён с `scene-director-v2.6` на `scene-director-v2.7`, чтобы отвергнутый
  task ID и raw response не переиспользовались.
- Уточнено: при `continuity_id=null` оба boundary state поля null; visibility transitions
  задаются событиями и `initial_state`. Не генерировать continuity ID ради схемы.
- Усилено правило: видимые надписи не могут содержать придуманные имена, числа, даты,
  архивы, citations, DOI, домены или URL. Для демонстрации hallucination использовать
  маркированные placeholders, например `[имя]`, `[дата]`, `[источник]`, `[ссылка]`, с пометкой
  `Условный пример — данные не проверены`.
- Emphasis offsets: точный уникальный excerpt в `content.text`, char_end exclusive; если
  позиции неясны, список emphasis spans пустой.
- Continuity: запрещены self-references; known same-shot identity may only point in the
  correct direction; future-scene non-object relation without target shot uses scene_id only.

## Что безопасно нормализуется

Response normalizer не меняет видимый текст и не делает fuzzy matching. Допустимы только:

- speech anchor offsets по единственному точному вхождению в authoritative voice_text;
- emphasis offsets по единственному точному вхождению в content.text;
- очистка boundary state только у объекта без continuity_id, если тот же shot содержит
  явное visibility event на этот объект и continuity links его не используют;
- исправление self-reference только если единственный объект с тем же continuity_id находится
  в правильном соседнем направлении;
- для non-object relation без target shot — удаление непроверяемых object_id, continuity_id
  и boundary states при сохранении scene-level relation.

Все изменения записываются в model-call journal; исходный response сохраняется без изменения.
Фактические утверждения, object kinds, события и художественные решения не переписываются.
Числовой и source validation остаются строгими.

## Recovery и следующий запуск

Global Director v2.4 и семь semantic storyboard block checkpoints не изменяются. В task IDs
Scene Director используется `scene-director-v2.7`; только Scene task fingerprint обновляется.
После установки v1.10 единый episode launcher должен переиспользовать семь storyboard
результатов и готовый Global v2.4, затем начать с новой Scene task `s_001` v2.7. После
успешной валидации сцены продолжить последовательно по остальным 44 сценам.

## Проверки

- CP-05 focused: 37 passed.
- `compileall`: PASS.
- Full suite в Linux audit container: 629 passed, 3 skipped, 1 failed из-за отсутствующего
  Playwright Chromium executable в legacy media-render test. При исключении ровно этого
  browser-dependent теста: 629 passed, 3 skipped, 1 deselected.
- Frozen Visual Story contract не менялся.
