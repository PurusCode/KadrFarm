# KadrFarm — Media Provider Router: архитектурная спецификация

- **Версия:** 0.1
- **Дата:** 09.12.2026
- **Репозиторий:** `PurusCode/KadrFarm`
- **Рабочая ветка:** `feature/autonomous-video-engine-2`
- **Исходная контрольная точка:** `8529ac683a5fb6fbad2f3e785b36e780afc019d3`
- **Статус:** согласованное архитектурное направление; реализация и production-интеграция не приняты.

---

## 1. Назначение

Media Provider Router (MPR) — единая подсистема поиска, оценки, получения, проверки и учёта внешних фото- и видеоматериалов для KadrFarm. Она должна заменить разрозненные provider-specific вызовы в production-потоке единым контрактом, не скрывая происхождение материалов, лицензионные ограничения, ошибки и состояние восстановления.

Цель — не просто получить URL или файл. Для каждого принятого материала KadrFarm должен воспроизводимо знать, **что именно загружено, откуда, на каких условиях, почему материал подходит сцене и каким локальным артефактом он представлен**.

Документ фиксирует архитектурную спецификацию. Он не означает, что адаптеры Openverse, Europeana, Wikimedia Commons или NASA уже реализованы, что их юридические условия окончательно проверены либо что production уже использует Router.

## 2. Исходное состояние и подтверждённые наблюдения

### 2.1. Существующий production path

- В текущем `production_director.py` поиск stock media использует существующий Pixabay-путь (`fetch_pixabay`).
- Ветка `8529ac6` добавила для Pixabay сохранение cooldown и экспоненциальную защиту от повторных HTTP 429. Это ограничение нужно сохранить; Router не должен обходить его через другой CDN hostname, proxy, mirror или дополнительные аккаунты.
- `pixabay_api_key` и `pexels_api_key` уже присутствуют в настройках проекта. Наличие поля или ключа не означает, что соответствующий адаптер включён, его коммерческие права проверены или он может запускаться автоматически.
- В production пока нет единого нормализованного контракта для нескольких внешних media providers и единого provenance/rights gate.

### 2.2. API smoke tests, выполненные владельцем проекта

**Openverse:** OAuth client-credentials token endpoint ответил HTTP 200; поиск изображений через API ответил HTTP 200 и вернул три результата. В тестовой выборке были два результата с CC BY 2.0 и один CC0.

**Europeana:** поиск через Record API с `X-Api-Key` ответил HTTP 200 (`success=true`); API сообщил `totalResults=176343` и вернул три результата. В тестовой выборке были два результата с CC BY 4.0 и один CC0.

Эти тесты подтверждают только доступность авторизации/поиска и получение метаданных в момент проверки. Они **не подтверждают** скачивание оригиналов, действительность прав на конкретный объект, полноту атрибуции, коммерческую допустимость, отсутствие сторонних прав или готовность адаптера к production.

Для Europeana использовался персональный exploration key; перед production требуется оформить и проверить подходящий Project API Key. Для Openverse отдельно нужно подтвердить применимые условия API, допустимые объёмы/частоту запросов и любые возможные сборы. Нельзя использовать scraping вместо официального API.

## 3. Целевые архитектурные границы

MPR располагается между режиссёрским/сценовым запросом `AssetRequest` и локальным asset-management/runtime. Он не должен принимать режиссёрские решения за Global/Scene Directors и не должен менять содержание дикторского текста.

Целевой поток:

1. Scene/shot формирует типизированный `AssetRequest`: предмет поиска, смысловой контекст, media type, желаемые свойства, ограничения и query alternatives.
2. Router выбирает разрешённые providers по конфигурации и policy, применяет лимиты, запускает их адаптеры и получает `ProviderCandidate`.
3. Нормализатор приводит provider metadata к общему формату, сохраняя исходный payload или его fingerprint для аудита.
4. Relevance/quality gate отсеивает семантически неподходящие, технически негодные и дублирующие материалы. Лицензионный gate работает отдельно от relevance score: высокая визуальная релевантность не компенсирует неподтверждённые права.
5. Для выбранного кандидата downloader получает разрешённый media resource, проверяет фактический тип/размер/целостность и атомарно сохраняет файл.
6. Provenance record связывает provider item, исходную страницу, лицензию, атрибуцию, локальный путь и SHA-256.
7. `AssetResolution` возвращается вызывающему слою со статусом `resolved`, `manual_review_required` или явной ошибкой. Неоднозначные права не превращаются в автоматическое разрешение.

Router — инфраструктурный сервис и не должен зависеть от конкретной темы, выпуска, prompt или шаблона монтажа.

## 4. Контракты данных

### 4.1. `AssetRequest`

Минимальные поля:

- `request_id`, `project_id`, `run_id`, `scene_id`, `shot_id`;
- `requested_media_type` (`image`, `video` и явно поддержанные подтипы);
- `semantic_query`, `search_queries`, `spoken_context` или безопасная ссылка на контекст;
- `must_have`, `must_not_have`, `preferred_visual_role`;
- технические ограничения: минимальное разрешение, ориентация, длительность для видео, допустимые форматы и максимальный размер;
- provider allow-list/deny-list и policy version;
- лимит кандидатов и budget/timeout policy.

В `AssetRequest` нельзя помещать секреты provider API. Полный текст речи не следует отправлять стороннему media provider, если для поиска достаточно короткого запроса или извлечённых ключевых сущностей.

### 4.2. `ProviderCandidate`

Нормализованный кандидат должен содержать как минимум:

- `provider_id`, `provider_item_id`, `canonical_page_url`;
- `title`, `description`, `creator`, `source_name`, `source_url`;
- `media_type`, `mime_type` (если известен), `width`, `height`, `duration`;
- `thumbnail_url`, `download_url` (если API их предоставляет);
- `license_id`, `license_url`, `license_version`, `rights_statement`;
- `attribution_text` и доступные creator/collection credits;
- `provider_retrieved_at`, `metadata_fingerprint`, `raw_metadata_ref`;
- `query_id` и explainable relevance/quality signals.

Адаптер не должен выдумывать отсутствующие поля. Неизвестная лицензия остаётся неизвестной, отсутствующий автор не заменяется названием provider, а preview URL не объявляется URL оригинального файла.

### 4.3. `AssetProvenance`

Перед выдачей production asset фиксируются:

- provider и provider item ID;
- каноническая страница конкретного объекта и источник загрузки;
- точный идентификатор/URI и версия лицензии, текст прав/credit statement;
- автор и полный обязательный текст атрибуции;
- время получения метаданных и файла;
- исходный MIME и фактически определённый MIME;
- локальный относительный путь, размер, ширина/высота/длительность;
- SHA-256 фактически сохранённого файла;
- результат технической, relevance- и rights-проверок;
- версия MPR, provider adapter и policy, а также ссылки на request/run/scene/shot.

Provenance должен быть самодостаточным для последующего audit. URL сам по себе не является доказательством лицензии и не заменяет локальный SHA-256.

### 4.4. `AssetResolution`

Результат включает статус, выбранный asset и provenance либо структурированную причину отказа/ручной проверки. Если нет кандидата, прошедшего все обязательные проверки, возвращается `manual_review_required` или fail-closed результат. Нельзя молча подменять запрос случайной картинкой, generic stock или материалом с неизвестными правами.

## 5. Providers и очередность внедрения

### 5.1. Первая волна

1. **Openverse** — агрегированный поиск изображений через официальный API. Каждый результат всё равно требует собственной проверки source page, license URI/version, автора и attribution. Openverse не проверяет достоверность лицензии конкретного объекта; ответственность за самостоятельную проверку прав и условий использования лежит на пользователе API. Наличие результата в каталоге не является подтверждением коммерческих прав.

   При использовании Openverse API в приложении/сервисе необходимо заметно указать, что продукт создан с использованием Openverse API, но не одобрен и не сертифицирован Openverse. Это отдельное требование к API-интеграции, не заменяющее attribution автора каждого материала. Также Terms of Service оставляют за Openverse право взимать плату за коммерческое использование API и/или интенсивную нагрузку; до production необходимо проверить актуальные условия и возможные ограничения.
2. **Europeana** — архивные, музейные и исторические материалы. `edmPreview` рассматривается как preview/thumbnail, а не оригинал; `edmIsShownBy` и другие ссылки проверяются по конкретной записи и фактической доступности. Права и credit statement устанавливаются для каждого объекта отдельно. Условия Europeana предупреждают, что корректность rights metadata не гарантируется; если запись не содержит rights information, необходимо обратиться к сайту исходного поставщика объекта.

### 5.2. Следующая волна

3. **Wikimedia Commons** — через официальный API и с информативным User-Agent, содержащим контакт оператора; соблюдать актуальные rate limits. Согласно текущим рекомендациям Wikimedia API (проверены 09.12.2026), параллельность следует ограничивать тремя запросами или менее и уважать `Retry-After` при HTTP 429. Лицензия и attribution считываются для каждой конкретной media page; лимиты нужно перепроверять при реализации адаптера.
4. **NASA Images and Video Library** — использовать официальные интерфейсы. Не считать все материалы автоматически public domain: отдельно проверять item-level rights, сторонний контент, узнаваемых людей, trademarks, NASA identifiers и credits. Для монетизируемых редакционных/информационных роликов сверять действующие NASA Media Usage Guidelines: не создавать впечатление endorsement; материал с отметкой third-party copyright требует разрешения правообладателя; отдельно оценивать promotional use и права на изображённых лиц.

### 5.3. Существующий provider

**Pixabay** остаётся существующим production adapter на переходном этапе. Его текущий cooldown/backoff и recovery state должны сохраниться при миграции на общий Router. Переход не должен обнулять уже записанное состояние ограничений и не должен создавать параллельные запросы к тому же provider.

### 5.4. Коммерческие providers — не включены

Pexels, Storyblocks, Shutterstock и Adobe Stock не входят в первую production-очередь. До разработки и включения каждого адаптера требуется отдельная проверка API access, условий автоматизированного использования, commercial/editorial rights, downstream distribution, attribution, rate limits и стоимости. Настроенный API key сам по себе не является разрешением на автоматическое использование.

## 6. Rights и license gate

MPR обязан разделять три независимых вопроса: (1) релевантен ли материал сцене; (2) технически ли он пригоден; (3) разрешено ли использовать его в предполагаемом выпуске и канале распространения.

Консервативная начальная политика автоматического production selection:

| Права/лицензия | Начальная политика |
|---|---|
| Подтверждённый CC0 | Разрешить после проверки конкретной записи и исключений third-party rights |
| Подтверждённый Public Domain | Разрешить только при сохранённом доказательстве статуса и проверке ограничений |
| Подтверждённый CC BY | Разрешить при формировании полной обязательной атрибуции и сохранении source page |
| CC BY-SA | Направить на ручную проверку совместимости и требований share-alike |
| CC BY-NC, CC BY-ND, неизвестная/отсутствующая лицензия, противоречивые права | Не выбирать автоматически; fail closed / manual review |

Проверка должна использовать canonical license URI/версию и конкретные rights metadata, а не поиск подстроки `CC`, `free` или `public`. Версии CC 2.0 и 4.0 не взаимозаменяются без проверки исходной записи. Любое исключение фиксируется как явное редакторское решение, а не как скрытая настройка.

Даже CC0/Public Domain не исключают возможные права третьих лиц: изображение людей, произведения искусства, trademarks, privacy/publicity rights, музейные условия доступа и другие ограничения подлежат отдельной проверке, когда применимо.

## 7. Throttling, retries и provider protection

- Лимиты ведутся отдельно по provider и, когда необходимо, endpoint/credential scope.
- Сохраняются concurrency limit, интервал запросов, retry budget, timeout и persisted cooldown.
- HTTP 429 и rate-limit responses обрабатываются с уважением к `Retry-After`; при его отсутствии применяется bounded exponential backoff с jitter и максимальным пределом.
- Сетевой повтор не должен бесконечно повторять один и тот же task. Retry budget и итоговая ошибка записываются в журнал.
- Во время cooldown новые вызовы к соответствующему provider блокируются до разрешённого времени.
- Запрещены обходы cooldown через другой hostname/CDN, proxy, mirror, чередование ключей или дополнительные аккаунты. Разрешённый переход к другому независимому provider — отдельное policy-решение, а не способ обойти ограничение того же provider.
- Ошибки 4xx, кроме явно временных rate-limit cases, не повторяются автоматически без основания.

## 8. Безопасное получение и хранение файлов

Downloader обязан:

1. Принимать только разрешённые HTTPS ресурсы и контролировать redirects; не допускать перехода к localhost/private-network адресам или произвольным схемам.
2. Использовать конечные connect/read timeouts, streaming download и жёсткий лимит байтов.
3. Не доверять расширению или заявленному Content-Type; определять фактический формат по содержимому и валидировать поддерживаемые декодеры.
4. Проверять размеры/разрешение/длительность, а также повреждённые и пустые файлы.
5. Сохранять сначала во временный `.part` файл, затем выполнять проверку SHA-256 и atomic rename только после успеха.
6. Не перезаписывать ранее принятый asset при неуспешной повторной загрузке.
7. Вести дедупликацию по provider item ID и/или content SHA-256; одинаковый бинарный файл не должен повторно занимать место без причины.
8. Сохранять canonical page URL, фактический download source и все обязательные attribution fields рядом с локальным asset.

Preview и оригинал — разные сущности. Загруженный thumbnail нельзя автоматически использовать как production asset, если он не удовлетворяет техническим требованиям и не имеет собственной корректной provenance.

## 9. Cache, checkpoints и resume

Ключи cache должны учитывать provider, item ID, metadata fingerprint, policy/license verification version и параметры запроса, влияющие на пригодность файла. Повторный запуск может использовать только полностью валидированный результат с совместимым fingerprint.

Состояния должны различать как минимум: `discovered`, `metadata_validated`, `rights_approved`, `downloaded`, `technical_validated`, `resolved`, `rejected`, `manual_review_required`, `retry_wait` и `failed`.

Сбой одной записи не должен повреждать уже проверенные assets. Resume возобновляет незавершённые tasks, не повторяя успешные downloads и не теряя provider cooldown. Смена license policy или существенного metadata fingerprint требует повторной проверки; прежний approval не копируется автоматически.

## 10. Конфигурация, секреты и наблюдаемость

- Provider enable/disable, приоритеты, concurrency, retry, timeout, allowed media types и license policy задаются конфигурацией с версионированием.
- API keys и OAuth secrets хранятся только в локальном secret store / `.env`, исключённом из Git. Они не попадают в prompt, exception dumps, reports, audit archives и manifest.
- Логи содержат provider, operation, status, elapsed time, retry count, cooldown, item ID, request/run IDs и безопасную причину отказа. Authorization headers, access tokens и client secrets маскируются до логирования.
- Сбор метрик не должен требовать передачи полных приватных текстов сценария provider'ам.
- Для каждого resolved asset доступна объяснимая цепочка: запрос → provider candidate → rights decision → download validation → локальный файл.

## 11. План реализации и контрольные точки MPR

MPR — параллельное архитектурное направление по asset management. Оно не заменяет Stage I CP-05/CP-06/CP-07 и не разрешает обходить их acceptance gates.

| Этап | Результат | Критерий выхода |
|---|---|---|
| MPR-01 — contracts/policy | Типизированные request/candidate/provenance/resolution, license policy и provider interface | Контракты, unit tests, fixtures; никакого production routing |
| MPR-02 — Openverse adapter | OAuth/search metadata adapter с безопасным секретом | API tests, metadata mapping, rights-negative tests, rate-limit tests |
| MPR-03 — Europeana adapter | Record search, preview/original distinction, project key configuration | Item-level rights/attribution fixtures, no thumbnail/original confusion |
| MPR-04 — Commons/NASA | Адаптеры следующих источников | Commons: актуальный User-Agent, concurrency ≤3 и Retry-After; NASA: rights/credits, third-party copyright, people, marks и endorsement checks |
| MPR-05 — storage/recovery | Safe downloader, hashes, dedupe, persisted cooldown/cache/checkpoints | Fault injection, interrupted downloads, retry/resume tests |
| MPR-06 — production integration | Router adapter в текущий asset resolution path | E2E multi-scene run, provenance audit, no hidden fallback, Windows acceptance |

Каждый этап — отдельный reviewable change set с preflight, tests и обновлением статуса. Нельзя отмечать этап реализованным по одному API smoke test.

## 12. Приёмка и обязательные запреты

Production acceptance должна показать:

- корректный поиск и нормализацию нескольких providers на реальных записях;
- reject неизвестных/запрещённых лицензий и обязательную атрибуцию разрешённых;
- контроль релевантности и технических свойств;
- отсутствие загрузки thumbnail вместо оригинала без явного решения;
- безопасные interrupted downloads, SHA-256, deduplication и resume;
- соблюдение rate limits, persisted cooldown и bounded retry;
- отсутствие секретов в logs/reports/archives;
- provenance для каждого материала в финальном release audit;
- отказ от автоматической замены при отсутствии приемлемого кандидата.

Запрещены scraping, обход rate limit, скрытый provider fallback, ослабление license gate ради завершения ролика, фиктивные attribution fields и объявление production-ready по smoke тесту.

## 13. Явно исключено из текущего объёма

- API Kandinsky и любая локальная генерация изображений/видео.
- Подмена MWS/LLM или изменение Visual Story Directors.
- Изменение frozen Visual Story authoring/runtime contracts.
- Переписывание/замена `production_director.py` до отдельного MPR-06 review.
- Автоматическая публикация и автоматическое юридическое толкование лицензий.
- Включение Pexels/Storyblocks/Shutterstock/Adobe Stock без отдельного допуска.

## 14. Безопасность текущего production

До прохождения MPR-06 существующий Pixabay production path сохраняется. MPR-01—MPR-05 не должны изменять production defaults.

Изменения не должны удалять или пересобирать существующие EP001 recovery artifacts, 90 принятых WAV, visual checkpoints, journals или output directories. При разработке и тестировании используется отдельный test output. Любое изменение/миграция production assets требует собственного recovery plan и явного одобрения владельца проекта.

---



## 15. Официальные policy references providers

Условия API и правила повторного использования могут меняться. Перед реализацией соответствующего адаптера необходимо повторно проверить первоисточник и зафиксировать дату проверки.

- Openverse API Terms of Service: https://docs.openverse.org/terms_of_service/ — самостоятельная проверка лицензий, запрет scraping/обхода лимитов, указание использования API и возможные fees для commercial/heavy use.
- Europeana API keys: https://www.europeana.eu/en/how-to-register-for-and-manage-an-api-key — различие Personal и Project API keys.
- Europeana Terms of Use: https://www.europeana.eu/en/rights/terms-of-use — item-level rights, отсутствие гарантии полной корректности rights metadata, правила API keys.
- Wikimedia API rate limits: https://www.mediawiki.org/wiki/Wikimedia_APIs/Rate_limits — User-Agent, concurrency и Retry-After.
- NASA Images and Media Usage Guidelines: https://www.nasa.gov/nasa-brand-center/images-and-media/ — copyright exceptions, third-party content, marks, endorsement и identifiable persons.

Дата внешней policy-проверки: 09.12.2026.

**Итоговый статус:** MPR v0.1 — архитектурная спецификация. API smoke tests Openverse и Europeana пройдены на уровне поиска метаданных; адаптеры, загрузка, rights gate, provenance storage и production integration ещё не реализованы и не приняты.
