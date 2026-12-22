# C Engine

Отдельная реализация движка Pulse на чистом C. Текущий Python/PySide6 движок остаётся нетронутым и продолжает служить рабочей версией и источником проверенного поведения.

## Главный принцип

Переписываем не «всё сразу», а небольшими вертикальными этапами. Каждый этап должен собираться, иметь проверяемые границы ответственности и не ломать текущий Pulse. C Engine использует публичный C API libobs напрямую; Python пока остаётся приложением/UI и общается с движком через узкий ABI.

## Целевая архитектура

- **Pulse UI (пока Python + PySide6):** интерфейс, пользовательские настройки и команды.
- **C Engine (C):** жизненный цикл, сцены и источники, конфигурация, аудио/видео, выходы, состояние и диагностика.
- **libobs (C):** захват, композиция, обработка и кодирование через существующие механизмы OBS.
- **Граница UI ↔ Engine:** небольшой стабильный C ABI с opaque handles, явными кодами ошибок и событиями. Не передавать внутренние структуры libobs через ABI.

Не переносить UI на C. Qt-интерфейс остаётся отдельным слоем; решение о смене языка UI можно принимать только после стабилизации движка.

## План работ

### 0. Зафиксировать контракт и инвентаризировать текущую реализацию
- Составить карту возможностей текущего Pulse: инициализация, устройства, источники, сцены, микшер, превью, запись, трансляция, настройки и завершение.
- Для каждой возможности определить наблюдаемое поведение и соответствующие API libobs.
- Зафиксировать потоки, владение объектами, порядок создания/освобождения и форматы данных.
- Отделить обязательную совместимость от функций, которые можно добавить позже.

**Результат:** спецификация поведения и таблица соответствия «функция Pulse → API/модуль C Engine».

### 1. Каркас C Engine
- Создать самостоятельную сборку через CMake.
- Подключить заголовки и библиотеки libobs без копирования кода OBS.
- Определить публичный ABI: создание/уничтожение engine, start/stop, получение состояния, ошибки и версия ABI.
- Ввести единый стиль логирования, коды ошибок и безопасную обработку частично созданных объектов.
- Добавить минимальные smoke-тесты и пример небольшого host-клиента.

**Критерий готовности:** библиотека собирается и корректно инициализирует/завершает libobs многократно.

### 2. Жизненный цикл и управление состоянием
- Реализовать явную машину состояний: uninitialized → initialized → running → stopping → stopped, с состоянием ошибки.
- Определить правила потоков и синхронизации.
- Сделать операции запуска и остановки идемпотентными там, где это возможно.
- Обеспечить rollback при ошибке на каждом шаге и освобождение ресурсов в обратном порядке.
- Не освобождать объект, пока его callbacks или рабочие потоки ещё могут к нему обращаться.

**Критерий готовности:** многократные циклы запуска/остановки, ошибки на промежуточных шагах и завершение без зависаний/утечек.

### 3. Сцены, источники и устройства
- Реализовать коллекции сцен, добавление/удаление/переключение сцен и порядок источников.
- Подключить нужные типы источников через штатные libobs-модули.
- Реализовать свойства источников, фильтры и трансформации.
- Добавить перечисление устройств и обработку отключения/повторного подключения.
- Сохранить формат пользовательских коллекций и настроек либо предусмотреть миграцию.

**Критерий готовности:** воспроизводится базовая рабочая сцена, её можно сохранить, загрузить и изменить.

### 4. Аудиотракт
- Подключить аудиовходы/выходы и штатный микшер libobs.
- Реализовать громкость, mute, мониторинг и уровни.
- Проверить каналы, sample rate, форматы и синхронизацию.
- Проверить горячее отключение устройств и восстановление.

**Критерий готовности:** стабильный аудиосигнал в превью/записи/трансляции и корректное освобождение устройств.

### 5. Видеотракт и превью
- Настроить video output, цветовое пространство, разрешение и FPS.
- Сначала получить корректный рабочий preview на наиболее простом поддерживаемом пути.
- Затем отдельно исследовать GPU-native preview через libobs display API и интеграцию с Qt/Wayland.
- Не делать readback GPU→CPU обязательной частью основного пути, если можно использовать нативный display.
- Считать dropped frames, время обработки и задержки; не вводить оптимизации без измерений.

**Критерий готовности:** стабильное превью при изменении сцен и настроек, без блокировки UI и без неограниченного роста очередей.

### 6. Запись и трансляция
- Реализовать конфигурацию encoders, outputs и services через libobs.
- Поддержать запись и RTMP-трансляцию, запуск/остановку и получение состояния.
- Корректно обрабатывать ошибки энкодера, сети и output.
- Проверить приоритет аппаратного H.264 и понятный fallback, не подменяя настройки пользователя молча.
- Разделить управление output и сбор статистики.

**Критерий готовности:** длительная запись и тестовая трансляция с корректным завершением, без роста задержки и потери управления.

### 7. События, статистика и ABI для UI
- Сделать потокобезопасную очередь событий: состояние, ошибки, уровни, статистика и изменения устройств.
- UI получает снимки состояния и события; callbacks libobs не должны напрямую выполнять тяжёлую работу UI.
- Ограничить ABI простыми типами, строками с явными правилами владения и opaque handles.
- Не отдавать Python указатели на внутренние объекты движка.

**Критерий готовности:** UI может управлять всеми реализованными функциями, не зная внутреннего устройства C Engine.

### 8. Интеграция и сравнение с текущим Pulse
- Подключать C Engine к UI за feature flag/переключателем, не удаляя старый движок.
- Сравнивать одинаковые сценарии: idle, preview, запись, трансляция, смена сцен и устройств.
- Измерять CPU, RAM, GPU, dropped frames, задержку, стабильность и время запуска.
- Исправлять расхождения в поведении до переключения по умолчанию.

**Критерий готовности:** функциональный паритет по согласованному списку и подтверждённая стабильность в реальных длительных сессиях.

### 9. Переключение и уборка
- Сделать C Engine основным только после прохождения тестов и практических сессий.
- Сохранить возможность отката на старый движок на переходный период.
- Удалять старые компоненты только после проверки, что они больше не нужны.
- Документировать сборку, зависимости, ABI и диагностику.

## Правила разработки

1. Один небольшой логически законченный участок за итерацию.
2. Сначала изучить соответствующий код текущего Pulse и API libobs, затем менять.
3. После каждого этапа — сборка и целевые тесты; интеграционные тесты запускать на реальной системе с PipeWire/Wayland и доступным аппаратным энкодером.
4. Не копировать внутренности OBS и не писать собственные захват/кодирование там, где это уже делает libobs.
5. Не оптимизировать «на глаз»: сначала измерение, затем изменение, затем повторное измерение.
6. Старый движок не переписывать и не ломать ради нового.
7. Никаких преждевременных обещаний по производительности: переход на C убирает Python из внутреннего тракта движка и упрощает управление потоками/ресурсами, но сам по себе не гарантирует рост FPS или устранение всех потерь кадров.

## Первый практический шаг

Начать с этапа 0: аудит текущего Pulse и составление таблицы соответствия функций с API libobs. До завершения этой карты не писать большой объём кода и не выбирать окончательную внутреннюю структуру модулей.


---

## Текущий эксперимент: минимальный C Engine

В `pulse/cengine/` добавлен первый самостоятельный C-модуль. Он пока не заменяет Python runtime и не подключён к интерфейсу.

### Что уже реализовано

- Shared library `pulse_cengine` с публичным C ABI.
- Opaque handle `pulse_engine_t`.
- Создание/уничтожение экземпляра.
- Запуск и остановка процесс-глобального контекста libobs через `obs_startup()` / `obs_shutdown()`.
- Чтение версии libobs через ABI.
- Коды ошибок и состояние экземпляра.
- Проверка, что второй handle не захватывает уже инициализированный глобальный libobs.
- Smoke executable проверяет создание двух handles, эксклюзивное владение libobs, повторную остановку и повторный запуск.

### Структура

```
pulse/cengine/
├── CMakeLists.txt
├── include/
│   └── pulse_engine.h
└── src/
    ├── engine.c
    └── smoke.c
```

### Сборка на Linux

Нужны C compiler, CMake, pkg-config, заголовки libobs и development metadata для pkg-config. Сначала можно проверить наличие зависимости:

```bash
pkg-config --modversion libobs
```

Если команда не находит пакет, установленный OBS runtime сам по себе может быть недостаточен: нужны development headers и файл `libobs.pc` из пакета/сборки libobs.

Сборка и запуск smoke test:

```bash
cmake -S pulse/cengine -B build/cengine -DCMAKE_BUILD_TYPE=Debug
cmake --build build/cengine --parallel
ctest --test-dir build/cengine --output-on-failure
```

### Важные ограничения первого прототипа

Это пока проверка C ABI и владения core context, а не полноценный запуск Pulse. Он **не** вызывает `obs_reset_video()`, `obs_reset_audio()`, не загружает OBS modules, не создаёт sources/scenes, не запускает PipeWire capture, preview, recording или streaming.

Документация libobs описывает полный frontend startup как последовательность `obs_startup()`, `obs_reset_video()`, `obs_reset_audio()`, затем загрузка модулей и `obs_post_load_modules()`. Все эти этапы будут добавляться отдельно, с проверкой rollback и порядка освобождения.

Все вызовы lifecycle API в этом прототипе должны быть сериализованы вызывающим приложением. Потокобезопасная очередь событий и внутренняя синхронизация ещё не реализованы.

**Проверка сборки в CI/на машине пользователя пока не подтверждена.** Файлы созданы в репозитории, но без результата реальной сборки нельзя утверждать, что конкретная версия установленного libobs и её pkg-config metadata подходят без дополнительных корректировок.


## Native media initialization (ABI v2)

The first vertical runtime slice now exposes `pulse_engine_configure_media()`. It mirrors the media setup performed by the current `ObsRuntime`:

1. The host starts the engine with `pulse_engine_start()`.
2. The host supplies the graphics module, base/output dimensions, FPS, sample rate, channel layout, scaling mode, and optional Linux windowing platform.
3. The engine selects the requested Linux platform before video initialization.
4. The engine calls `obs_reset_video()` with NV12 output and GPU conversion enabled.
5. The engine calls `obs_reset_audio()`.
6. If either media initialization step fails, the engine shuts down the partially initialized libobs context and returns a specific error.

The engine copies and retains the graphics module name until libobs shutdown. This is intentional: the current `pylibobs.OBSContext` also retains the backing string because `obs_video_info.graphics_module` may outlive the call to `obs_reset_video()`.

The media config is a versioned C struct. Callers must set `struct_size = sizeof(pulse_engine_media_config_t)`. The current implementation accepts NV12 only and requires even base/output dimensions. Set `nix_platform` to `PULSE_ENGINE_NIX_PLATFORM_UNCHANGED` when the host should not override libobs platform selection; on Linux use `PULSE_ENGINE_NIX_PLATFORM_WAYLAND` for a Wayland session.

Example configuration:

```c
pulse_engine_media_config_t media = {
    .struct_size = sizeof(pulse_engine_media_config_t),
    .graphics_module = "libobs-opengl",
    .base_width = 1920,
    .base_height = 1080,
    .output_width = 1920,
    .output_height = 1080,
    .fps_num = 30,
    .fps_den = 1,
    .sample_rate = 48000,
    .scale_type = PULSE_ENGINE_SCALE_BICUBIC,
    .speakers = PULSE_ENGINE_SPEAKERS_STEREO,
    .nix_platform = PULSE_ENGINE_NIX_PLATFORM_WAYLAND,
};

pulse_engine_start(engine);
pulse_engine_configure_media(engine, &media);
```

This slice now has an explicit module-loading ABI (v3), but it still does not provide source types, PipeWire capture, encoders, outputs, or a usable Pulse session until the host supplies actual plugin paths and the runtime is tested on a desktop. The engine deliberately does not guess platform install paths: OBS 33 uses different plugin layouts on Linux, Windows, and macOS, so discovery belongs in the launcher/packaging layer.

The smoke test validates lifecycle and media-config rejection paths only. It intentionally does not initialize graphics, because that requires a real graphics session and an installed matching graphics module. A successful compile or smoke test is not yet evidence that video/audio initialization works on the target desktop.


## Explicit OBS module loading (ABI v3)

The host now supplies a list of discovered plugin binaries through
`pulse_engine_load_modules()`. Each `pulse_engine_module_t` contains:

- `name`: the exact key used by `obs_get_module()`;
- `binary_path`: the full path to the module binary;
- `data_path`: the module's data directory, or NULL if it has none.

The engine opens each plugin with `obs_open_module()`, initializes it with
`obs_init_module()`, and calls `obs_post_load_modules()` once after the
pass. Known Qt frontend-only modules are skipped because Pulse does not create
an OBS frontend QApplication: `frontend-tools`, `decklink-output-ui`,
`decklink-captions`, `aja-output-ui`, and `obs-websocket`.

A `pulse_engine_module_summary_t` reports supplied, loaded, already-loaded,
skipped, and failed counts. Loading continues after an individual plugin
failure so one optional plugin does not prevent other modules from becoming
available. The function returns `PULSE_ENGINE_ERROR_MODULE_LOAD_FAILED`
when at least one plugin fails; details are also written to the libobs log.

**Important boundary:** this stage does not discover plugin directories or
construct platform-specific layouts. The launcher must locate the correct
OBS 33 module layout and pass concrete paths. This is intentional: Linux
flat plugin directories, Windows per-module directories, and macOS plugin
bundles cannot be safely represented by one hard-coded directory convention.
The next task is to implement and test that host-side discovery against the
actual Pulse packaging strategy.

The smoke test only verifies that module loading is rejected before startup
and before media initialization. It does not load real plugins because that
requires a functioning graphics/audio runtime and a matching libobs install.
