# iLetComfort: MQTT-каналы, режимы отчётности и отличие E1

Проверено 24 декабря 2026 года по первичному коду `tgenov/ha-iletcomfort`, commit [`80d58dbbb70c249d8ccd14f866c188a507c1bd09`](https://github.com/tgenov/ha-iletcomfort/commit/80d58dbbb70c249d8ccd14f866c188a507c1bd09) от 21 декабря. GitHub API и исходники прочитаны через подключённый GitHub; код репозитория не запускался. Машине не отправлялись команды.

**Главный результат:** в исследованной цепочке запуска iLetComfort нет команды, включающей report mode на самом приборе. Есть включение MQTT-слушателя на стороне HA. При этом iLetComfort слушает другой топик и разбирает другой формат, чем сохранённый E1-плагин HolaBrain. Эти различия дают диагностический эксперимент, но не готовую E1-команду для копирования.

## Что именно делает iLetComfort

| Участок | Первичный код |
|---|---|
| Выдача сертификата | `/v1/certificate/create/app/cert`, тело `{}`. Ответ содержит `endpoint`, `port`, сертификат и приватный ключ; значения секретов при исследовании не нужны. [Builder](https://github.com/tgenov/ha-iletcomfort/blob/80d58dbbb70c249d8ccd14f866c188a507c1bd09/custom_components/iletcomfort/dollin_protocol.py#L284-L295), [parser](https://github.com/tgenov/ha-iletcomfort/blob/80d58dbbb70c249d8ccd14f866c188a507c1bd09/custom_components/iletcomfort/dollin_protocol.py#L351-L360). |
| MQTT endpoint | Берётся из ответа сертификата, не жёстко задан. Порт по умолчанию 8883, keepalive 60 секунд. [Connect](https://github.com/tgenov/ha-iletcomfort/blob/80d58dbbb70c249d8ccd14f866c188a507c1bd09/custom_components/iletcomfort/mqtt.py#L251-L284), [const](https://github.com/tgenov/ha-iletcomfort/blob/80d58dbbb70c249d8ccd14f866c188a507c1bd09/custom_components/iletcomfort/const.py#L85-L88). |
| Client ID / версия MQTT | Создаётся `mqtt.Client()` без явных `client_id` и `protocol`: используются defaults Paho. Это не ID прибора, подставленный в Client ID. [Constructor](https://github.com/tgenov/ha-iletcomfort/blob/80d58dbbb70c249d8ccd14f866c188a507c1bd09/custom_components/iletcomfort/mqtt.py#L251-L259). |
| TLS | Проверка сертификата брокера и hostname; контекст ограничен TLS 1.2. Это особенность их обработки отказов при ротации сертификата, не доказанная причина отсутствия сообщений на нашем HA. [TLS context](https://github.com/tgenov/ha-iletcomfort/blob/80d58dbbb70c249d8ccd14f866c188a507c1bd09/custom_components/iletcomfort/mqtt.py#L196-L220). |
| Production-топик | **`{region}/midea/dev/{appliance_code}`**, подписка QoS 0. Не `eu/eu_<id>/dev` и не wildcard. [Topic builder](https://github.com/tgenov/ha-iletcomfort/blob/80d58dbbb70c249d8ccd14f866c188a507c1bd09/custom_components/iletcomfort/mqtt.py#L71-L77), [subscribe](https://github.com/tgenov/ha-iletcomfort/blob/80d58dbbb70c249d8ccd14f866c188a507c1bd09/custom_components/iletcomfort/mqtt.py#L309-L340). |
| Payload | JSON с `messageType: "status"` либо отсутствующим типом и `data.commandHex`. Далее извлекается бинарное тело C3; status subtype `0x01`, некоторые другие кадры передаются обработчику энергии. Это не плоские E1 `power/runState/query/change`. [Parser](https://github.com/tgenov/ha-iletcomfort/blob/80d58dbbb70c249d8ccd14f866c188a507c1bd09/custom_components/iletcomfort/mqtt.py#L91-L141), [decoder](https://github.com/tgenov/ha-iletcomfort/blob/80d58dbbb70c249d8ccd14f866c188a507c1bd09/custom_components/iletcomfort/mqtt.py#L175-L194). |

Production `async_start` создаёт push-client и запускает его; push-client запускает ротационный объект, который получает сертификат и соединяется с брокером. Между этими шагами нет HTTP SET на прибор, публикации MQTT-команды или настройки `reportType`. Опции `enable_mqtt_push` / `ha_primary_push` управляют HA-слушателем, а не режимом устройства ([supervisor startup](https://github.com/tgenov/ha-iletcomfort/blob/80d58dbbb70c249d8ccd14f866c188a507c1bd09/custom_components/iletcomfort/push_supervisor.py#L601-L630), [push-client startup](https://github.com/tgenov/ha-iletcomfort/blob/80d58dbbb70c249d8ccd14f866c188a507c1bd09/custom_components/iletcomfort/mqtt.py#L514-L516), [создание транспорта](https://github.com/tgenov/ha-iletcomfort/blob/80d58dbbb70c249d8ccd14f866c188a507c1bd09/custom_components/iletcomfort/mqtt.py#L548-L561), [опции](https://github.com/tgenov/ha-iletcomfort/blob/80d58dbbb70c249d8ccd14f866c188a507c1bd09/custom_components/iletcomfort/const.py#L42-L65)).

Дополнительно поиск по исходникам GitHub не нашёл `report_mode`, `enable_report`, `set_report`, `reportType` и вызовов `publish(`. Это вспомогательная проверка; основной вывод ограничен проверенной production-цепочкой запуска, а не утверждением о любых возможностях прошивки.

### «Режим push» зависит от модели

`AtwAdapter` для `171H120F` задаёт `periodic_status_push = False`: от этого семейства ожидаются спорадические уведомления `0x04`, а не периодические полные `0x01`. `supports_primary_push = True` разрешает слушатель рядом с HTTP polling. Это декларации возможностей и правил свежести, не команды, включающие передачу на машине ([adapter](https://github.com/tgenov/ha-iletcomfort/blob/80d58dbbb70c249d8ccd14f866c188a507c1bd09/custom_components/iletcomfort/protocols/atw/adapter.py#L62-L72)).

В отдельном диагностическом `scripts/capture_mqtt.py` автор добавляет к основному C3-топику кандидат `{region}/{region}_{id}/hbt`, прямо называя его формой heartbeat **другого семейства Dollin**. То есть сам исходник различает эти пространства имён ([скрипт](https://github.com/tgenov/ha-iletcomfort/blob/80d58dbbb70c249d8ccd14f866c188a507c1bd09/scripts/capture_mqtt.py#L112-L118)).

Из недавних изменений MQTT релевантны журналирование SUBACK и однопроходный parser. Они не добавляли приборную команду включения отчётности ([SUBACK fix, 9 декабря](https://github.com/tgenov/ha-iletcomfort/commit/b20eb201ad4c99976d0bce795075c72df281ea7b), [parser refactor, 12 декабря](https://github.com/tgenov/ha-iletcomfort/commit/4788f2b07e9d2f7620a152bc1b34d99e471a8041)).

## Важное уточнение по исходникам приложения HolaBrain E1

Сохранённый E1-плагин принимает состояние из **двух независимых входов**: события MQTT-топика `/dev` и native-события `DeviceStatusChange`. Нельзя считать любое обновление экрана официального приложения доказательством MQTT.

`DeviceStatusChange` имеет подтверждённый **Firebase Cloud Messaging** путь:

```mermaid
sequenceDiagram
    participant FCM as Firebase Messaging
    participant Native as OEMPushService / PushManager
    participant Handler as AppliancesHandlerService
    participant E1 as E1 React Native plugin
    FCM->>Native: RemoteMessage.data
    Native->>Handler: PushMessageData, thing/status/sync
    Handler->>E1: DeviceStatusChange {thingCode, deviceStatus}
    E1->>E1: UPDATE_MQTT_CACHE → FLUSH_DATA
```

Название `MQTT_CACHE` в JS не доказывает MQTT-транспорт: тот же callback и reducer обслуживают native-событие FCM.

Первичные точки цепочки:

- `AbstractPushService extends FirebaseMessagingService`, `onMessageReceived` вызывает `onReceiveMessage` ([class](/home/dzerik/IdeaProjects/holabrain-re/decompiled/jadx-base/sources/com/midea/iot/oem/firebase/service/AbstractPushService.java:16), [callback](/home/dzerik/IdeaProjects/holabrain-re/decompiled/jadx-base/sources/com/midea/iot/oem/firebase/service/AbstractPushService.java:54)).
- `OEMPushService.onReceiveMessage` передаёт `remoteMessage.getData()` в `PushManager.dispatchPushMessage`, тот вызывает `handlerPushMessage` ([OEM service](/home/dzerik/IdeaProjects/holabrain-re/decompiled/jadx-base/sources/com/midea/iot/oem/firebase/service/OEMPushService.java:61), [dispatch](/home/dzerik/IdeaProjects/holabrain-re/decompiled/jadx-base/sources/com/midea/iot/oem/firebase/PushManager.java:530)).
- В bytecode `PushManager.handlerPushMessage` после маршрутизации обращается к `/Appliances/service/push` и `IPushHandlerService.handlePushMessage`. Этот участок неполно декомпилирован в Java; проверен в `classes9.dex`, исходные строки Kotlin 267–268. Временный разбор — `/tmp/holabrain-re-mqtt-fcmpush/com/midea/iot/oem/firebase/PushManager.smali`, строки 1495–1506.
- `AppliancesHandlerService` маршрутизирует `thing/status/sync` и `thing/alert/fault`; `handleDeviceStatusChange` отправляет React Native событие с `thingCode` и `deviceStatus: JSONObject`. `thing/online/on` и `/off` также формируют `DeviceStatusChange` ([dispatcher](/home/dzerik/IdeaProjects/holabrain-re/decompiled/jadx-base/sources/com/midea/oem/iot/appliances/serviceimpl/AppliancesHandlerService.java:55), [state event](/home/dzerik/IdeaProjects/holabrain-re/decompiled/jadx-base/sources/com/midea/oem/iot/appliances/serviceimpl/AppliancesHandlerService.java:153), [online/offline](/home/dzerik/IdeaProjects/holabrain-re/decompiled/jadx-base/sources/com/midea/oem/iot/appliances/serviceimpl/AppliancesHandlerService.java:123)).
- E1 Index слушает и `DeviceStatusChange`, и три appliance-топика ([bundle](/home/dzerik/IdeaProjects/holabrain-re/plugin_e1/index.android.bundle:393)).

Отдельный `OEMDeviceModule.subscribeMqtt`, когда вызывается, строит прежний `<prefix>/<prefix>_<id>/dev` и использует AWS MQTT service. В сохранённом E1 bundle прямого вызова `subscribeMqtt` не найдено: подписки создаёт `RNIndexActivityObserve` при открытии экрана. Его receiver отправляет `CrossModuleEvent`, а не `DeviceStatusChange` ([subscribe](/home/dzerik/IdeaProjects/holabrain-re/decompiled/jadx-base/sources/com/midea/iot/oem/rn/pkg/module/OEMDeviceModule.java:93), [receiver](/home/dzerik/IdeaProjects/holabrain-re/decompiled/jadx-base/sources/com/midea/iot/oem/rn/pkg/module/OEMDeviceModule.java:48), [автоподписки](/home/dzerik/IdeaProjects/holabrain-re/decompiled/jadx-base/sources/com/midea/iot/oem/rn/ui/RNIndexActivityObserve$onResume$1.java:43)).

## Практический вывод для 760EY179

1. **Готовой report-enable команды для переноса не найдено.** Нельзя отправлять C3 бинарные команды посудомойке E1 или объявлять переключатель HA настройкой прибора.
2. `{region}/midea/dev/{id}` — конкретный, известный из другого Dollin-семейства кандидат для **пассивной** четвёртой подписки. Если проверять его на собственном ID, сначала только журналировать принятые сообщения. Поддержка этого канала на `760EY179` пока не доказана; C3 decoder к E1 неприменим.
3. Нельзя публиковать свои данные в `/dev` и затем считать echo обновлением от машины. Полезный результат эксперимента — PUBLISH от облака с доказуемым временем и transport metadata.
4. Нулевой PUBLISH на прежних трёх подписках даже во время мойки не объясняется nested-JSON parser. Найденный FCM путь — существенное альтернативное объяснение обновлений официального приложения, но текущий используемый канал нужно подтвердить наблюдением на телефоне. Разбор кода сам по себе не доказывает, что сегодняшний аппарат работает исключительно через FCM.

Этот отчёт не требует получения Firebase-токенов, чтения сертификатов или изменения программы мойки. Он фиксирует границу доказательств и кандидаты для дальнейшего наблюдения.
