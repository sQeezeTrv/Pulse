# C Engine — аудит текущего Pulse

> Статус: первичный архитектурный аудит, ветка `test/engine`.
> Это карта существующего поведения и рисков перед переносом. Это не подтверждение runtime-стабильности: сборка и интеграционные тесты в рамках аудита не запускались.

## 1. Текущая архитектура

Pulse уже использует настоящий нативный движок OBS — `libobs`. Python не выполняет захват, композицию или кодирование кадров самостоятельно. Он управляет объектами libobs через `pylibobs` (CFFI), а PySide6 отвечает за интерфейс и модель взаимодействия.

Текущая цепочка:

```
pulse.app
  └─ bootstrap.configure() — поиск системного libobs
      └─ Studio — фасад приложения
          ├─ ObsRuntime — obs_startup, video/audio, preview, stats
          ├─ SceneCollection — сцены, источники, переходы, коллекции
          ├─ AudioManager — глобальные входы, микшер, meter/fader
          └─ OutputManager — encoder, service, output, запись/RTMP

PySide6 UI ── вызывает методы Studio / managers
libobs      ── выполняет захват, обработку, композицию, кодирование
```

### Что это означает для переписывания

C Engine должен заменить управляющий слой Pulse, а не функциональность libobs. Не нужно самостоятельно писать PipeWire-захват, видеокомпозитор, аудиомикшер, H.264 encoder или RTMP muxer, если нужная возможность уже доступна через модули и API OBS.

## 2. Инвентаризация модулей

| Текущий модуль | Фактическая ответственность | Что переносится в C Engine |
|---|---|---|
| `runtime.py` | Инициализация/остановка libobs, video/audio reset, callback превью, статистика | Почти вся логика управления runtime и жизненным циклом |
| `scenes.py` | Сцены, элементы, источники, переходы, transforms, copy/duplicate, сериализация | Модель сцен и операции над объектами libobs |
| `audio.py` | Глобальные входы, устройства, уровни, mute, мониторинг, tracks, meter/fader | Управление аудиосистемой и владение объектами |
| `outputs.py` | Выбор энкодеров, настройки, output/service, запуск, остановка, статистика | Полный менеджер записи и трансляции |
| `studio.py` | Связывает подсистемы, коллекции, применение настроек, startup/shutdown | Фасад C Engine и прикладные операции |
| `catalog.py` | Перечень доступных source/filter/transition types, flags и подписи | API каталога типов; отображаемые иконки оставить UI |
| `geometry.py` | Геометрия трансформаций scene item и hit-testing | Нативные запросы transform/box; UI hit-testing может остаться в Python |
| `util.py` | Ссылки на Source, release, уникальные имена, фильтры и settings | Общий слой владения libobs-объектами и вспомогательные функции |
| `config.py` | Dataclass-настройки, валидация, JSON и атомарная запись | Пока оставить в Python; передавать в Engine проверенную конфигурацию через ABI |
| `bootstrap.py` | Поиск и выбор системного `libobs.so` | Перенести проверку/поиск в native loader или оставить загрузчику приложения; решение после анализа сборки |
| `ui/preview.py` | Qt-отрисовка preview, overlay, выделение, перетаскивание и resize | UI-отрисовку оставить в PySide6; источник кадров заменить на native display/preview API |
| `pulse/_preview_bridge.c` | C extension для raw-video callback без GIL, тройной буфер и счётчики | Не переносить как Python extension; использовать как опыт для нативного preview/event pipeline |

## 3. Подсистемы подробнее

### 3.1 Runtime и видео

Сейчас `ObsRuntime.start()` выполняет startup libobs, на Linux/Wayland выбирает NixPlatform, настраивает video и audio, загружает модули и устанавливает raw-video callback.

Видео настраивается через libobs: базовое разрешение, output-разрешение, FPS, NV12 и выбранный scale type. Превью отдельно запрашивает BGRA-кадры через `obs_add_raw_video_callback2`, используя divisor, чтобы не получать каждый output-кадр.

Текущий preview path:
1. libobs формирует raw video callback;
2. C extension копирует строки кадра в один из трёх заранее выделенных буферов;
3. GUI забирает самый свежий кадр;
4. создаётся Python bytes и QImage;
5. Qt рисует QImage и интерактивный overlay.

**Архитектурный вывод:** первый прототип C Engine не должен автоматически наследовать этот путь как окончательный. Нужно сравнить:
- raw callback + CPU copy;
- libobs display API с GPU/native rendering;
- возможность корректно встроить display в Qt/Wayland без GPU readback.

Это отдельное исследование, а не обещание, что переход на C сам устранит потери кадров. Сам C Engine также не должен выполнять тяжёлую работу внутри callback libobs.

### 3.2 Сцены и источники

`SceneCollection` владеет сценами и отдельными ссылками на входы источников. Он управляет:
- созданием, удалением, переименованием, дублированием и переключением сцен;
- добавлением существующих и новых источников;
- порядком, видимостью, блокировкой и удалением scene items;
- фильтрами/настройками источников через libobs;
- transform, fit, stretch, center, flip и rotate;
- переходом между сценами;
- сериализацией через `save_all_sources()` и восстановлением через `load_source()`.

Важная особенность: Pulse хранит не только список сцен, но и собственные правила владения ссылками на источники. `AudioManager` также может держать ссылки на источники. При переносе необходимо явно описать, кто владеет каждым ref и в каком порядке снимаются meter/fader, scene item и source.

**Решение для C:** opaque handles и централизованные правила retain/release. Не отдавать Python внутренние `obs_source_t*` или `obs_sceneitem_t*` как публичный контракт.

### 3.3 Аудио

`AudioManager` использует штатные типы Pulse/PipeWire capture для desktop и microphone, назначает их на глобальные каналы libobs, собирает аудиоисточники сцен, создаёт VolumeMeter и Fader, обрабатывает уровни, mute, monitoring и mixer tracks.

Параметры sample rate и mono/stereo задаются на runtime. Изменение части параметров требует перезапуска.

**Для C Engine:** не реализовывать свой микшер. Перенести создание/обновление источников, управление каналами и meter/fader. Нужно отдельно проверить callback lifetime измерителей и поведение при отключении устройств.

### 3.4 Запись и трансляция

`OutputManager` создаёт VideoEncoder, AudioEncoder, Output и при трансляции Service. Запись использует соответствующий output/muxer для выбранного формата. Трансляция использует RTMP output, service settings и reconnect settings.

Автоматический выбор видеокодировщика фильтрует доступные типы до H.264-кандидатов и пробует их по приоритету. Сигналы libobs переводятся в состояния starting/active/reconnecting/stopping/idle; скорость оценивается по приросту total_bytes.

**Проверка контракта остановки (исходники pylibobs и libobs):** `Output.force_stop()` только вызывает `obs_output_force_stop()` и сам не ждёт завершения. `Output.release()` при активном output также вызывает force-stop, затем `obs_output_release()`. В libobs `obs_output_destroy()` ожидает `stopping_event` и присоединяет завершающий поток захвата данных до уничтожения implementation data и освобождения связанных encoder refs. Поэтому исходный код libobs предусматривает барьер при уничтожении; утверждать, что текущий порядок автоматически вызывает use-after-free, нельзя. Реальный оставшийся риск другой: таймаут `OutputManager` не является строгой верхней границей времени завершения — последующий `release()` может ждать завершения output внутри libobs. Это нужно проверить на используемых muxer/RTMP-плагинах и не выполнять потенциально блокирующее уничтожение в GUI-потоке. Signal `stop` остаётся надёжным событием завершения для обычного управления состоянием.

### 3.5 Studio и коллекции

`Studio` создаёт подсистемы, загружает коллекцию, восстанавливает сцены и глобальные аудиовходы, применяет настройки и выполняет shutdown в определённом порядке. Коллекции Pulse хранят сериализованные sources, scene order, current scene, transition и audio channel map.

Это не низкоуровневая функция libobs, а прикладной контракт Pulse. Формат коллекций желательно сохранить совместимым, чтобы C Engine мог открыть текущие проекты без конвертации.

### 3.6 Интерфейс и граница движка

UI сейчас тесно связан с Python-объектами managers и Qt signals. При переносе нельзя просто заменить импорт `pulse.engine` на библиотеку C: понадобится адаптер, который сохранит привычный для UI контракт либо постепенно переведёт UI на новый API.

На первом этапе PySide6 остаётся. UI продолжает отвечать за окна, виджеты, диалоги, выделение и визуальные трансформации. Движок отвечает за состояние libobs и операции над ним.

## 4. Предлагаемая граница C ABI

Публичный ABI должен быть небольшим и не зависеть от Python, C++ или Qt:

- opaque `pulse_engine_t*` и opaque handles для объектов;
- `pulse_engine_create / start / stop / destroy`;
- функции управления сценами, источниками, аудио и output;
- структуры данных с явным `struct_size`/ABI version для расширяемости;
- фиксированные integer enums и result codes;
- строки с чётким правилом владения (предпочтительно caller-provided buffers или отдельные copy/free функции);
- event queue, которую host опрашивает, либо строго документированный callback-контракт;
- никаких исключений, C++ типов, Python объектов или внутренних указателей libobs через границу.

Не следует сразу проектировать весь API на сотни функций. Сначала нужен минимальный ABI для создания движка, запуска libobs, чтения состояния и безопасного завершения. Остальное расширяется по мере реализации подсистем.

## 5. Приоритеты и риски

| Приоритет | Вопрос | Почему важен |
|---|---|---|
| P0 | Безопасное завершение output и callback lifetime | Ошибка может повредить память или завершить процесс |
| P0 | Владение ref-counted объектами libobs | Ошибки retain/release дают утечки и use-after-free |
| P0 | Потоки и правила вызова libobs API | UI thread, video/audio threads и callbacks имеют разный жизненный цикл |
| P1 | Preview architecture: raw callback vs display API | Потенциально самый значимый архитектурный выбор для видео |
| P1 | Совместимость формата коллекций и настроек | Позволяет не терять проекты при переключении движка |
| P1 | События и статистика для UI | Нужны для корректного интерфейса без прямого доступа к внутренним объектам |
| P2 | Каталог типов и различия версий libobs | Состав доступных модулей зависит от установки OBS |
| P2 | Кросс-дистрибутивная загрузка/сборка | Пути библиотек и модули различаются между системами |

## 6. Что пока не подтверждено

- Полная матрица функций UI и всех мест, где UI обращается к managers напрямую.
- Точные гарантии libobs по синхронизации `obs_remove_raw_video_callback` и завершению in-flight callback.
- Точный контракт `Output.force_stop()` и безопасный момент освобождения связанных объектов.
- Потокобезопасность каждой используемой операции libobs, а не API в целом.
- Совместимость текущей версии `pylibobs` с системными версиями libobs и доступность всех необходимых C API.
- Работоспособность GPU-native preview на целевой комбинации Qt/Wayland.
- Полная поддержка Windows/macOS: текущий bootstrap и захват устройств явно ориентированы прежде всего на Linux.

Эти пункты требуют адресного чтения исходников OBS/pylibobs и проверки на целевой системе; их нельзя считать решёнными только по текущему Python-коду.

## 7. Рекомендуемый порядок переноса

1. Закончить карту UI → Studio/managers и составить список внешне наблюдаемого поведения.
2. Проверить P0 риски: output teardown, callback lifetime, source refs и потоки.
3. Подготовить минимальный CMake-проект, который линковается с системным libobs.
4. Сделать минимальный lifecycle ABI и тест многократного startup/shutdown.
5. Добавить базовую сцену и один источник, затем сохранение/восстановление.
6. Добавить audio и output как независимые вертикальные этапы.
7. Отдельно решить preview/display API на реальной Wayland-системе.
8. Подключить C ABI к Python UI через тонкий адаптер и сравнить поведение с текущим движком.

## 8. Файлы, просмотренные в первичном аудите

- `pulse/engine/runtime.py`
- `pulse/engine/studio.py`
- `pulse/engine/scenes.py`
- `pulse/engine/audio.py`
- `pulse/engine/outputs.py`
- `pulse/engine/catalog.py`
- `pulse/engine/geometry.py`
- `pulse/engine/util.py`
- `pulse/_preview_bridge.c`
- `pulse/ui/preview.py`
- `pulse/bootstrap.py`
- `pulse/config.py`
- `pulse/app.py`
- `pyproject.toml`, `requirements.txt`, `setup.py`
- Текущие тесты в `tests/`



## 9. Уточнения после изучения pylibobs и актуального libobs

### 9.1 Владение Output

- Python `Output.force_stop()` не является wait/barrier.
- `Output.release()` вызывает force-stop, если output ещё активен, затем освобождает strong reference.
- В актуальном libobs `obs_output_destroy()` ждёт `stopping_event`; если завершается поток end-data-capture, он также присоединяется до освобождения implementation data и encoder refs.
- Следовательно, нельзя на основании одного вызова `force_stop()` заявлять, что остановка завершена. Но и прежний вывод о безусловном use-after-free был бы слишком сильным: destructor libobs содержит собственную синхронизацию.
- Практический риск текущего менеджера — потенциально блокирующий `release()` после истечения таймаута. Нужно проверить конкретные output plugins и вынести ожидание/teardown из GUI-потока, если оно действительно может задерживаться.

### 9.2 Точный контракт текущего runtime

`ObsRuntime.start()` использует следующие параметры:
- NV12, GPU conversion enabled;
- базовый размер из `VideoConfig`;
- output size рассчитывается с сохранением aspect ratio и округлением до чётных размеров;
- FPS: `fps_num = config.video.fps`, `fps_den = 1`;
- масштабирование: bicubic/bilinear/lanczos/area;
- sample rate: 44.1 или 48 kHz;
- mono/stereo;
- на Linux Wayland выбирается `OBS_NIX_PLATFORM_WAYLAND` до `obs_reset_video()`.

`pylibobs.OBSContext.set_video()` также удерживает backing buffer для `graphics_module`, потому что libobs может сохранить указатель из `obs_video_info`. C Engine теперь копирует это имя и хранит до `obs_shutdown()`.

### 9.3 Загрузка модулей — отдельная задача

Нельзя просто полагаться на `obs_load_all_modules()`: pylibobs явно учитывает OBS 33, где старый автоматический сканер не выполняет прежнюю загрузку. Его реализация обнаруживает plugin binaries и вручную вызывает `obs_open_module()` + `obs_init_module()`, пропуская Qt frontend plugins, затем вызывает `obs_post_load_modules()`.

Для C Engine выбран ABI-контракт, при котором launcher передаёт найденные
модули как `name`, `binary_path` и `data_path`. Загрузку выполняет C Engine
через `obs_open_module()` / `obs_init_module()`, затем вызывает
`obs_post_load_modules()`. Один `obs_load_all_modules()` не используется:
в OBS 33 он больше не выполняет прежнее автоматическое сканирование.


### 9.4 Решение по загрузке модулей в C Engine

Для первого ABI выбран контракт, при котором launcher передаёт движку уже
обнаруженные модули как пары `binary_path` / `data_path` плюс точный
`name` для `obs_get_module()`. Сам C Engine отвечает только за открытие,
инициализацию, учёт результата и вызов `obs_post_load_modules()`.

Это отделяет платформенную структуру установки OBS от runtime:
- Linux OBS 33 может использовать плоский `obs-modules/core`;
- Windows OBS 33 использует `core/<module>/<module>.dll`;
- macOS использует bundle `.plugin` с исполняемым файлом внутри.

Автоматическое сканирование одного каталога в C Engine было бы неверным
обобщением. В `pulse/module_discovery.py` добавлен host-side discovery для
Linux, Windows и macOS: он учитывает плоский Linux layout, per-module layout
Windows и macOS `.plugin` bundles, формирует соответствующие data paths и
исключает Qt frontend-only модули. Для Linux поиск ограничен prefix, из
которого загружен выбранный libobs, чтобы случайно не смешивать плагины
разных установок OBS.

Добавлены изолированные unit-тесты трёх платформенных layouts и пустого
результата. Передача результата discovery уже подключена в
`NativeEngine.start()`: Python формирует массив ABI-структур
`pulse_engine_module_t`, удерживает кодированные строки на время вызова и
передаёт список в `pulse_engine_load_modules()`. Это закрывает именно
интеграционный разрыв Python↔C ABI; фактическая загрузка модулей на целевой
системе всё ещё требует runtime-проверки.

C Engine пропускает известные Qt frontend-only плагины, которые нельзя
безопасно загружать без соответствующего Qt frontend application. Ошибки
отдельных модулей не прерывают весь проход: счётчики попадают в summary,
подробности записываются в libobs log, а после прохода вызывается
`obs_post_load_modules()`.

**Не подтверждено runtime-тестом:** корректность путей на целевых системах,
совместимость бинарников плагинов с выбранной libobs, поведение каждого
плагина при инициализации и достаточность списка исключений.

## 10. Установка и подключение внешним CMake host

В CMake добавлен install/export package:
- `PulseCEngineConfig.cmake` и version-файл устанавливаются в
  `<prefix>/lib/cmake/PulseCEngine` (с учётом `GNUInstallDirs`);
- библиотека экспортируется как target `Pulse::pulse_cengine`;
- публичный заголовок устанавливается в `include/pulse/pulse_engine.h`.

Добавлен отдельный consumer fixture в `tests/cmake_consumer/`. Скрипт
`scripts/validate-native.sh` устанавливает собранную библиотеку во временный
prefix, конфигурирует независимый CMake-проект через `find_package()` и
собирает его. Это проверяет не только внутренний target, но и install/export
контракт, которым будет пользоваться внешнее приложение.

**Пока не подтверждено запуском:** корректность генерации/установки package
на реальном CMake окружении. Consumer build добавлен в validation script,
но сам скрипт здесь не выполнялся.

## 11. Сверка публичного ABI с реализациями и ctypes

Выполнена статическая сверка текущего заголовка, C-исходников и Python host adapter:

- в публичном заголовке найдено 112 функций `pulse_engine_*`;
- все 112 имеют реализацию в C-модулях, лишних/необъявленных публичных реализаций не найдено;
- все 112 имён имеют настройку ctypes `argtypes/restype` в `NativeEngine._configure_abi()`; часть настроек задаётся циклами, поэтому простая проверка только прямых присваиваний даёт ложные пропуски;
- вручную сверены порядок полей и типы четырёх ABI-структур: media config, transform, module и module summary.

Это статический аудит исходников, не проверка ABI через реально загруженную shared library. Отдельно остаётся полезным runtime-тест на собранной библиотеке и проверка на всех поддерживаемых архитектурах.

## 12. Исправления синтаксиса и чистоты C-исходников

При повторной проверке модульного слоя обнаружено и исправлено:
- восемь определений приватных структур в `engine_internal.h` не завершались обязательной точкой с запятой;
- в `engine_internal.c` находились пять лишних одиночных точек с запятой на уровне файла, вызывавших предупреждения `-Wpedantic`.

После правки выполнен повторный статический просмотр всех девяти C-файлов и обоих заголовков: определения структур заканчиваются корректно; других строк, состоящих только из одиночной точки с запятой, не осталось.

Это статическая проверка текста. Полная компиляция CMake-проекта ещё не запускалась, поэтому отсутствие других ошибок компиляции не утверждается.

## 13. Устранение lazy pylibobs-зависимости в NativeAudioManager

При трассировке не только импортов, но и реального вызова `NativeAudioManager.refresh()`
обнаружен legacy fallback: менеджер вызывал общий `output_flags(type_id)` без
native engine. Функция в таком случае лениво загружала `pylibobs`, хотя сам
Native backend при простом импорте оставался чистым.

Исправление: native audio manager теперь читает `source.output_flags` прямо
из native source handle через C ABI. Это также убирает повторное перечисление
каталогов типов при каждом обновлении микшера.

Добавлен regression test с запретом legacy catalog path. Он должен подтвердить,
что обновление микшера получает audio flags от native source handle без
обращения к `pylibobs`. Тест добавлен, но не запускался в этой среде.

## 14. Encoder capability parity (ABI v6)

В legacy backend список доступных кодировщиков исключает типы с флагами
`OBS_ENCODER_CAP_DEPRECATED` и `OBS_ENCODER_CAP_INTERNAL`. До этой правки
Native catalog возвращал только тип кодировщика (audio/video), поэтому
native-настройки могли показывать служебные и устаревшие варианты, а
автоматический выбор H.264 мог рассматривать их как обычные варианты.

В ABI v6 добавлена функция `pulse_engine_encoder_get_caps()`, которая
возвращает capability mask из `obs_get_encoder_caps()`. Python host adapter
предоставляет `NativeEngine.encoder_caps()`; native settings и auto-selection
теперь отбрасывают deprecated/internal encoders тем же правилом, что legacy
backend.

Добавлены unit test для ctypes-вызова новой функции, проверка фильтрации
скрытых кодировщиков в Native auto-selection и C smoke-проверка, что запрос
capability отклоняется до загрузки OBS-модулей. CMake build и runtime-проверка
на libobs пока не выполнялись.

## 15. Удаление оставшейся eager pylibobs-зависимости из native scenes

Native scene adapter импортировал общий `geometry.py`, а тот на уровне модуля
импортировал `SceneItem` и FFI из `pylibobs`. Сам native-путь использует
`NativeSceneItem.box()` и `NativeSceneItem.id`, поэтому legacy FFI нужен
только для Python backend.

Импорт `pylibobs` перенесён внутрь fallback-веток `item_box()` и `item_id()`.
Также в `Studio` добавлена возможность внедрить готовый runtime, что позволяет
тестировать операции с коллекциями без неявного создания legacy runtime.

В Python CI:
- `tests/test_native_runtime_isolation.py` и
  `tests/test_studio_collection_validation.py` прошли: **27 passed**;
- тест импорта теперь включает `pulse.engine.native_scenes`, чтобы ловить
  повторное появление eager pylibobs import.

Это подтверждает изоляцию импортов и выбранные regression paths, но не заменяет
полный UI тест и реальный запуск Native backend.

## 16. CI: полный Linux build + regression gate

Успешный GitHub Actions run `51207455490` подтвердил на Ubuntu 24.04
с libobs 30.0.2:

- C Engine компилируется без ошибок;
- C lifecycle smoke test проходит под Xvfb;
- install/export package собирается и подключается независимым consumer-проектом;
- Python regression suite проходит: **27 passed**.

Эта проверка покрывает libobs 30 и headless CI. Она не подтверждает пока
совместимость с libobs 33 из CachyOS, реальный Wayland/PipeWire capture,
длительный preview, запись или RTMP.

## 17. Native preview bridge build and lifecycle integration gate

Python package CI теперь не может молча пропустить нативный preview bridge:
- `pip install -e ".[dev]"` собирает `pulse._preview_bridge`;
- отдельный import check требует реально импортируемое расширение;
- `tests/test_preview_bridge.py` проверяет выдачу последнего кадра, padded source
  stride и отказ от кадра с некорректным stride;
- `NativeObsRuntime` integration test использует собранный C bridge и callback
  с тем же ctypes ABI, что и `NativeEngine`: регистрирует callback, передаёт
  тестовый `video_data`, получает `Frame`, затем выполняет shutdown и повторный
  запуск на новом экземпляре runtime.

GitHub Actions run `51209240483` на commit
`c7c90c9d34e49f5ba83c901e16d8d07a8457ac7d` завершился успешно:
- C Engine build, lifecycle smoke test и внешний CMake consumer — success;
- preview bridge import check — success;
- Python regression suite — **33 passed**.

**Граница подтверждения:** кадр проходит через настоящий скомпилированный C
callback bridge, но libobs в этом integration test заменён тестовым NativeEngine.
Это проверяет ABI-мост и runtime handoff, а не реальную генерацию кадров libobs,
Wayland/PipeWire capture или рендер в запущенном окне Pulse. Следующий этап —
smoke test на реальном libobs и desktop runtime.

## 18. Real libobs → NativeObsRuntime preview integration

CI installs the distro OBS plugin package and executes the compiled native runtime
under Xvfb/software GL with the system libobs:
- `NativeObsRuntime.start()` creates the real C Engine, configures media, discovers
  and loads OBS modules, and registers the compiled preview bridge callback;
- the test waits for a frame delivered by libobs, validates dimensions/stride and
  constructs a `QImage` using the same pixel format and backing-buffer lifetime
  contract as `PreviewWidget.set_frame()`;
- runtime shutdown is verified after frame delivery.

GitHub Actions run `51209823642` passed on commit
`9811a898443664d3c7246c854a73077676123af0`: real libobs integration **1 passed**,
C raw-video callback smoke test passed, and the separate Python regression job
passed. This confirms the real libobs → C callback → compiled bridge → Python
`Frame` → Qt `QImage` data path on Ubuntu/libobs 30.0.2 under Xvfb.

It does not yet verify the user's CachyOS/libobs 33 environment, Wayland/PipeWire
capture devices, physical audio devices, actual window painting on a desktop, or
recording/RTMP outputs. A further integration test now exercises full `Studio`
construction and native scene/audio/output manager startup on the same real backend.

## 19. Backend-neutral source-name lookup and full Studio startup

A real Native backend startup exposed a remaining `pylibobs` dependency: the
shared `unique_name()` helper called `obs_get_source_by_name()` through CFFI even
when used by `NativeSceneCollection` and `NativeAudioManager`. The helper now
accepts the active backend, and native scene/audio/UI call sites route the query
through the C ABI instead.

Added `pulse_engine_source_name_exists()` to the public C ABI and
`NativeEngine.source_name_exists()` to its ctypes adapter. The C implementation
uses `obs_get_source_by_name()` and immediately releases the returned reference;
no raw OBS pointer crosses the ABI. ABI version is now **7**.

Coverage includes:
- C smoke test: existing and missing global source-name lookup;
- Python adapter test for the new ABI function;
- backend-neutral `unique_name()` test proving native lookup does not import
  `pylibobs`;
- real libobs integration test that starts `Studio` with the Native backend,
  creates its scene collection and audio/output managers, and receives a frame.

GitHub Actions run `51210784529` passed on commit
`dfce0d653f101fc3d2462b3eaccabe79008b6fbb`; the real libobs integration tests
reported **2 passed in 2.01s**, and both CI jobs succeeded. This verifies Studio
construction on Ubuntu/libobs 30.0.2 with the C backend and without installing
`pylibobs`.

The follow-up revision also verifies duplicate/rename scene-name handling
through the new ABI and rejects empty names at the C boundary. GitHub Actions
run `51210936736` passed on commit
`aec267db7b7afcffadde65f9becabdd7cf218d9a`; the real libobs integration tests
reported **2 passed in 1.67s**, and both CI jobs succeeded.

## 20. Native scene and input-source lifecycle integration

The real-libobs Studio integration test now exercises more than startup:
- creates and renames a second scene using C-backed global name lookup;
- attaches that scene as a nested scene item, checks its native source wrapper,
  removes the item, then removes the nested scene;
- discovers an available simple video input type (`color_source` or
  `image_source`), obtains native defaults, creates the source through the C ABI,
  attaches it to the active scene, validates its identity/name, and removes it;
- receives a real libobs frame through the preview bridge and verifies the Qt
  image handoff before shutting Studio down.

GitHub Actions run `51211339179` passed on commit
`e3c804dd0846f979a971fe29dfefdbef8ed7f855`. The real libobs/Studio integration
reported **2 passed in 1.71s**, the C Engine build and raw callback smoke test
passed, and the Python regression job passed. This now covers actual scene and
basic input-source creation/removal on the native backend, not just the frame
transport path.

Remaining validation: target system libobs 33 on CachyOS, real Wayland/PipeWire
capture devices, physical audio I/O, sustained preview stability, and recording
or streaming outputs.

