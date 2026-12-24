# Что перенять из ha-iletcomfort

Исследование от 8 декабря 2026 года. Внешний срез: `main`, commit
[`218b8c93452374eae9b1be09722f25ff1fd02d55`](https://github.com/tgenov/ha-iletcomfort/commit/218b8c93452374eae9b1be09722f25ff1fd02d55)
от 7 декабря 2026, 20:54 UTC; последний опубликованный релиз —
[`v0.55.2`](https://github.com/tgenov/ha-iletcomfort/releases/tag/v0.55.2),
7 декабря, 20:55 UTC. Локальный срез: holabrain-ha `0.19.1`,
`10052d1bf432755a26a895cdc8b476de40eceff4`.

| Приоритет | Что перенять | Первый конкретный шаг |
| --- | --- | --- |
| Высокий | Парные диагностические захваты + проверенный аппаратный корпус | Snapshot `a/b` с обезличиванием; idle/running одного реального прибора как regression fixture. |
| Высокий | Раздельная свежесть transport/status/устройства | Добавить диагностические timestamps и возраст, сохранив текущую cooperative-политику. |
| Средний | Ротация MQTT X.509 с сохранением старого транспорта | Проверить срок сертификата и гарантии create, затем тестировать renew/rollback. |
| Средний | Загрузчик Dollin-плагина и офлайн-каталог | Проверить `EP_PLUGIN_LATEST` нашим OEM signer на известной модели. |
| Условный | Импорт почасовой истории энергии | Сначала подтвердить API, единицы, календарь и HA-совместимость на HolaBrain. |

## Что нового у них

| Дата | Изменение | Практическое значение |
| --- | --- | --- |
| 4 декабря, [v0.52.0](https://github.com/tgenov/ha-iletcomfort/releases/tag/v0.52.0) | `getEnergyLatest`: электрическая и тепловая мощность из облака | Новый источник показаний, когда аппаратная телеметрия их не дает. |
| 5 декабря, [v0.53.0](https://github.com/tgenov/ha-iletcomfort/releases/tag/v0.53.0) / [PR 441](https://github.com/tgenov/ha-iletcomfort/pull/441) | Строгая типизация, внедрение HA websession, переводы сущностей/ошибок, reauth/reconfigure, архитектурные проверки | Работа под требования Gold/Platinum IQS; это заявление о соответствии правилам, а не свидетельство официально присвоенного уровня. |
| 5 декабря, [v0.54.0](https://github.com/tgenov/ha-iletcomfort/releases/tag/v0.54.0) | Восемь европейских локализаций и CI-проверки | Расширение аудитории; у нас механизм синхронизации переводов уже есть. |
| 7 декабря, [v0.55.0](https://github.com/tgenov/ha-iletcomfort/releases/tag/v0.55.0) | Cool для ATW, удаление неподдерживаемого Boost, дополнительный запрос температуры KJRH-120L | Исправления конкретных диалектов тепловых насосов, а не готовые возможности для наших приборов. |
| 7 декабря, [PR 455](https://github.com/tgenov/ha-iletcomfort/pull/455) | Удаление синхронного HTTP из HA runtime | Полезна проверка архитектуры; у нас уже асинхронный клиент. |
| 7 декабря, [v0.55.2](https://github.com/tgenov/ha-iletcomfort/releases/tag/v0.55.2) | Импорт HA-констант из публичных модулей платформ | Пример проверки совместимости с минимальной поддерживаемой HA, а не повод механически менять наши импорты. |

Некоторые полезные механизмы ниже появились раньше этой недели. Даты выше относятся
к реально опубликованным релизам, а не ко всем перечисленным идеям.

## Приоритет 1: парные диагностические захваты и аппаратный корпус

У них есть HA-действие `iletcomfort.capture_probe`: обычный snapshot, страницы,
подтипы и профиль температуры из статистики. Snapshot можно сохранить в слот `a` или
`b` с подписью состояния. В режиме сосуществования с приложением snapshot берется
из кэша/MQTT, остальные облачные пробы отклоняются. Результаты сохраняются для
последующего экспорта диагностики. Это снижает порог получения воспроизводимых
данных от владельца прибора.
Источники: [`services.yaml`](https://github.com/tgenov/ha-iletcomfort/blob/218b8c93452374eae9b1be09722f25ff1fd02d55/custom_components/iletcomfort/services.yaml),
[`async_run_probe`](https://github.com/tgenov/ha-iletcomfort/blob/218b8c93452374eae9b1be09722f25ff1fd02d55/custom_components/iletcomfort/probe_capture.py#L436).

Для HolaBrain стоит начать с `holabrain.capture_snapshot`: устройство, слот, подпись,
время и источник состояния; затем сравнение двух обезличенных снимков. Не переносить
C3-перебор подтипов на неизвестные наши приборы. Существующую редакцию данных из
[diagnostics.py](../../custom_components/holabrain/diagnostics.py) нужно применять
к захватам до экспорта.

У них реальные очищенные кадры лежат в `tests/corpus/`, отдельный контракт фиксирует
декодирование, `unique_id`, единицы и классы статистики; golden diagnostics сравниваются
для poll/push и конфликтующих источников.
Источники: [аппаратный контракт](https://github.com/tgenov/ha-iletcomfort/blob/218b8c93452374eae9b1be09722f25ff1fd02d55/tests/test_hardware_corpus.py),
[golden diagnostics](https://github.com/tgenov/ha-iletcomfort/blob/218b8c93452374eae9b1be09722f25ff1fd02d55/tests/test_diagnostics_golden.py).

У нас полезно дополнить существующие transport-level fake-тесты небольшим корпусом
проверенных приборов: idle/running/finished/offline, app value в момент захвата,
модель, происхождение и подтвержденные ожидаемые значения. Проверять сущности и
семантику, а не закреплять случайный порядок JSON-ключей.

## Приоритет 2: свежесть состояния отдельно от соединения

Их `HealthSnapshot` разделяет `mqtt_transport_connected` и `mqtt_status_fresh`;
контроль heartbeat включается только для диалектов с периодическим status push.
Редкие событийные сообщения не считаются универсальным heartbeat.
Источники: [`HealthSnapshot`](https://github.com/tgenov/ha-iletcomfort/blob/218b8c93452374eae9b1be09722f25ff1fd02d55/custom_components/iletcomfort/health.py#L66),
[`_tracks_status_freshness`](https://github.com/tgenov/ha-iletcomfort/blob/218b8c93452374eae9b1be09722f25ff1fd02d55/custom_components/iletcomfort/health.py#L636),
[исправление v0.51.1](https://github.com/tgenov/ha-iletcomfort/releases/tag/v0.51.1).

У нас [_handle_push](../../custom_components/holabrain/coordinator.py#L840) обновляет
общую метку на любой кадр, а [_push_is_healthy](../../custom_components/holabrain/coordinator.py#L302)
по этой метке подавляет polling. Heartbeat одного прибора поэтому не доказывает
свежесть показаний другого. Это сознательно закреплено
[test_push_first.py](../../tests/test_push_first.py), а не установленный сбой.

Переносимая идея: метки `last_status_at`/`state_age`/`state_source` для каждого устройства
и диагностический признак устаревания. Политику доступности и редких HTTP-проверок
нужно выбирать с учетом типов приборов и cooperative-режима; автоматически включать
частый polling нельзя. Прибор с событийной отправкой может долго не изменяться,
оставаясь online: один возраст последнего кадра еще не обосновывает TTL доступности.

## Приоритет 3: жизненный цикл MQTT-сертификата

`renewal_delay_seconds` читает X.509 expiry и назначает обновление заранее;
`MqttCredentialRotator.async_renew` сначала подключает новый транспорт, затем
отключает старый. При ошибке сохраняет рабочий транспорт, очищает временные данные
и назначает повторную попытку. Есть защита от параллельного renew.
Источник: [`mqtt_credentials.py`](https://github.com/tgenov/ha-iletcomfort/blob/218b8c93452374eae9b1be09722f25ff1fd02d55/custom_components/iletcomfort/mqtt_credentials.py#L343).

У нас сертификат создается при [_async_start_push](../../custom_components/holabrain/coordinator.py#L799),
но плановая ротация по X.509 expiry не обнаружена. Это хороший отдельный модуль
`aiodollin`, с тестами на expiry, неудачный connect, unload во время renew и сохранение
старого соединения. Обновление сертификата может потребовать account token: необходимо
сохранить действующую политику сессий, особенно cooperative. Гарантии vendor create
при параллельной работе старого сертификата проверить отдельно перед переносом.

## Приоритет 4: загрузчик Dollin-плагина и офлайн-каталог возможностей

Их dev-утилита вызывает `/v1/product/upgrade/plugin/get/latest` с `model`, `type`,
`version`, `sdkVersion`, `firmwareVersion`. Версия `0.0.0` запрашивает доступный пакет.
Из Weex JS отдельный extractor собирает семантический каталог операций с происхождением.
Источник: [`build_plugin_request`](https://github.com/tgenov/ha-iletcomfort/blob/218b8c93452374eae9b1be09722f25ff1fd02d55/scripts/fetch_plugin.py#L107),
[матрица фактической совместимости](https://github.com/tgenov/ha-iletcomfort/blob/218b8c93452374eae9b1be09722f25ff1fd02d55/docs/SEMANTIC_COMPATIBILITY.md).

У нас путь уже объявлен как `EP_PLUGIN_LATEST` в
[aiodollin/const.py](../../custom_components/holabrain/aiodollin/const.py), а
[fetch_lua_codecs.py](../../scripts/fetch_lua_codecs.py) работает через MSmartHome.
Полезно исследовать аналогичный загрузчик именно HolaBrain/Dollin и сохранять
каталоги по `device_type + sn8 + plugin_version`.

Это инструмент исследования: у них многие модели получают `2200004`/`2200007`,
динамические вызовы не разрешаются статически, endpoint semantic parser не восстановлен.
Плагин или совпадение имени поля сами по себе не подтверждают команду на приборе.

## Энергетическая история: перспективно, но совместимость не установлена

Их импорт пишет внешнюю почасовую статистику в recorder: backfill с checkpoints,
перезапись часов без дублей, повторная загрузка последних трех дней, ограничение
частоты и отдельная обработка календаря/часового пояса. Опция отключена по умолчанию;
документация требует HA 2025.11+.
Источники: [README — energy history](https://github.com/tgenov/ha-iletcomfort/blob/218b8c93452374eae9b1be09722f25ff1fd02d55/README.md#energy-history-import),
[`energy_statistics.py`](https://github.com/tgenov/ha-iletcomfort/blob/218b8c93452374eae9b1be09722f25ff1fd02d55/custom_components/iletcomfort/energy_statistics.py).

Облака родственны, но маршруты и OEM-контекст различаются:

| Уровень | ha-iletcomfort | Значение для HolaBrain |
| --- | --- | --- |
| Основное облако | `us.dollin.net`, `eu.dollin.net`; OEM app key `btri`, app id `8010` | Сходство Dollin не означает общий OEM-доступ. Наш signer и регионы сохранять. |
| Сессия | `14005`/`12001`: single-flight повторный login; MQTT-сертификат живет отдельно | Сама идея уже есть у нас; наш `token/extend` не следует заменять повторным login. |
| Сертификат | `/v1/certificate/create/app/cert`, v1 IoT-подпись и `accessToken` | Потенциально общий протокол, полезна ротация как механизм. |
| Energy host | `us.ibuildinghvac.com`; EU: `eu.ibuildinghvac.com` → `hbtapp-prod.mideaibp.com` | Подтверждено для iLetComfort US/EU, для HolaBrain не проверено. |
| Latest/history | `/api/apps-oem/v3/energy/{getEnergyLatest,getHourInfoList,getAllInfoList,...}`; поиск начала `/api/apps-oem/energyStatistics/check/getStartDateForSn` | Тело содержит полный `sn` и `app=iLetComfort`, подпись v1 app key плюс `accessToken`. Нельзя подставлять чужой OEM-контекст в наш клиент. |
| Наша статистика | `/v1/statistics/data/report/{day,month,year}` с `thingCode` | Уже другой интерфейс; проверить детализацию и семантику имеющегося API прежде нового сервиса. |

Внешние источники: [`const.py`](https://github.com/tgenov/ha-iletcomfort/blob/218b8c93452374eae9b1be09722f25ff1fd02d55/custom_components/iletcomfort/const.py#L17),
[`cloud.py`](https://github.com/tgenov/ha-iletcomfort/blob/218b8c93452374eae9b1be09722f25ff1fd02d55/custom_components/iletcomfort/cloud.py#L520),
[`EnergyEndpoint` и `build_headers`](https://github.com/tgenov/ha-iletcomfort/blob/218b8c93452374eae9b1be09722f25ff1fd02d55/custom_components/iletcomfort/energy_cloud.py#L142),
[`session.py`](https://github.com/tgenov/ha-iletcomfort/blob/218b8c93452374eae9b1be09722f25ff1fd02d55/custom_components/iletcomfort/session.py#L31).
Локальные: [StatisticsApi](../../custom_components/holabrain/aiodollin/api/statistics.py),
[consumption.py](../../custom_components/holabrain/consumption.py).

Следующий шаг здесь — отдельная явно запрошенная read-only проба с нашим аккаунтным
контекстом и проверкой единиц/времени. Данные в recorder допустимы только после этого.
Нужен выбор минимальной HA-версии или узкий compatibility adapter для
`unit_class`/`mean_type`: см. [официальное изменение recorder API](https://contributors.home-assistant.io/blog/2025/10/16/recorder-statistics-api-changes/).

## Что уже есть у нас и что не стоит переносить автоматически

Push-first MQTT, cooperative/exclusive, продление токена, capability resolver/cache,
read-only неизвестные ключи, диагностика с обезличиванием, session sensors, переводы,
reauth/reconfigure и асинхронный клиент уже реализованы; сравнение не объявляет их
новыми возможностями. Сводка: [CLAUDE.md](../../CLAUDE.md).

У ha-iletcomfort специализация на C3-тепловых насосах и `sn8`-диалектах. Их byte offsets,
команды, `hvac_action`, энергетические sentinel-правила и часовой пояс нельзя переносить
на наши E1/E2/AC/B1/DB/13 без подтверждения. Собственной frontend-панели у них в срезе
нет: README предлагает встроенные HA-карточки. Нашу `www/` заменять нечем.
Источник: [README](https://github.com/tgenov/ha-iletcomfort/blob/218b8c93452374eae9b1be09722f25ff1fd02d55/README.md).

Код опубликован под [MIT](https://github.com/tgenov/ha-iletcomfort/blob/218b8c93452374eae9b1be09722f25ff1fd02d55/LICENSE);
при существенном копировании сохранять copyright и текст разрешения.

Ограничения исследования: выполнено чтение репозитория и первичных GitHub-источников;
облачные запросы с пользовательскими учетными данными и команды приборам не выполнялись,
тесты внешнего проекта не запускались. Некоторые protocol docs отстают от релизов
(например, запрет Cool в старой матрице); свежие выводы сверены с release/PR.
