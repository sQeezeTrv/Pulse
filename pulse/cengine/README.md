# Pulse VideoEngine — C Engine

Нативная реализация движка Pulse поверх публичного C API **libobs**. Это не отдельная замена OBS: захват устройств, композитинг, фильтры, переходы, кодирование, muxing и RTMP выполняет libobs. Pulse VideoEngine управляет жизненным циклом libobs и предоставляет приложению собственный стабильный C ABI.

## Архитектура

- **Pulse UI:** Python + PySide6. Окна, диалоги, настройки, Qt-сигналы и отображение preview остаются в Python.
- **Python host adapter:** `pulse/native_engine.py` — ctypes-обёртка над C ABI; `pulse/engine/native_*.py` — адаптеры сцен, аудио, outputs и runtime.
- **Pulse VideoEngine:** `libpulse_cengine`, написан на C. Не импортирует Python и не зависит от Qt.
- **libobs:** выполняет работу с медиа и OBS-плагинами.

Python здесь — управляющий слой и UI, а не реализация media engine. Перенос не предполагает переписывание интерфейса на C.

## Структура C-кода

```
pulse/cengine/
├── CMakeLists.txt
├── include/
│   └── pulse_engine.h       публичный C ABI
└── src/
    ├── engine.c             жизненный цикл libobs, media init, module loading
    ├── engine_internal.h    приватные типы, реестры handles и общие объявления
    ├── engine_internal.c    общие функции, владение и освобождение объектов
    ├── catalog.c            каталоги типов OBS и перечисление источников
    ├── serialization.c      сохранение/восстановление графа sources/scenes
    ├── scene.c              сцены, источники, scene items и transforms
    ├── audio.c               аудиоканалы, устройства, meters и faders
    ├── output.c              outputs, encoders, services и их состояние
    ├── properties.c          свойства, фильтры и переходы
    └── smoke.c                C smoke executable
```

Каждый модуль содержит одну область ответственности; внутренние структуры не являются частью ABI. Наружу выдаются opaque handles и функции с кодами результата.

## Путь запуска Native backend

При запуске с `PULSE_ENGINE_BACKEND=native`:

1. `pulse.bootstrap` находит системный `libobs` и фиксирует `LIBOBS_PATH`.
2. `NativeEngine` загружает именно эту библиотеку с глобальной видимостью символов, затем загружает `libpulse_cengine`.
3. C Engine создаёт и запускает контекст libobs.
4. Python host применяет конфигурацию video/audio через C ABI.
5. `pulse.module_discovery.discover_obs_modules()` находит OBS-плагины для соответствующей структуры установки. `NativeEngine.start()` передаёт список в `pulse_engine_load_modules()`.
6. C Engine открывает и инициализирует модули, затем вызывает `obs_post_load_modules()`.
7. Host проверяет, что libobs предоставил типы источников, и регистрирует raw-video callback.
8. `Studio` создаёт native-адаптеры сцен, аудио и outputs. UI продолжает работать с Qt-моделями Pulse.

Для OBS 33 не используется предположение, что `obs_load_all_modules()` самостоятельно просканирует каталоги. Платформенное обнаружение путей находится на стороне host; C Engine получает конкретные пути бинарников и data-каталогов.

## Что уже реализовано в C ABI

- создание handle, запуск/остановка libobs, версия ABI и libobs;
- конфигурация и перенастройка video/audio;
- загрузка OBS-модулей с результатами по каждому модулю;
- каталоги типов источников, фильтров, переходов, outputs, encoders и services, включая capability flags кодировщиков;
- создание, удаление, дублирование и сериализация сцен/источников;
- scene items: порядок, видимость, блокировка и transforms;
- свойства источников, обновление settings, кнопки свойств и фильтры;
- audio channels, mute, monitoring, mixer tracks, meters и faders;
- outputs, video/audio encoders, RTMP services, reconnect и output stats;
- raw-video callback и runtime stats.

Наличие функции в ABI не означает, что все её сценарии уже подтверждены на реальном desktop-сеансе. Функциональный паритет с legacy backend оценивается отдельными интеграционными проверками.

## Сборка

На Linux нужны C compiler, CMake, pkg-config, заголовки libobs и `libobs.pc`. Сначала проверьте, что pkg-config видит libobs:

```bash
pkg-config --modversion libobs
```

Сборка библиотеки и C smoke test:

```bash
cmake -S pulse/cengine -B build/cengine -DCMAKE_BUILD_TYPE=Debug
cmake --build build/cengine --parallel
ctest --test-dir build/cengine --output-on-failure
```

Установка библиотеки, заголовка и CMake package:

```bash
cmake --install build/cengine --prefix /usr/local
```

После установки другой CMake-проект может подключить движок без ручного указания
путей к заголовку и библиотеке:

```cmake
find_package(PulseCEngine CONFIG REQUIRED)
target_link_libraries(my_app PRIVATE Pulse::pulse_cengine)
```

В C-коде подключается публичный заголовок:

```c
#include <pulse/pulse_engine.h>
```

Пакет экспортирует target `Pulse::pulse_cengine`; внутренние исходники и
приватные структуры C Engine не устанавливаются как публичный API.

Для проверки Python host adapter и регрессионных тестов:

```bash
pip install -e '.[dev]'
bash scripts/validate-native.sh
```

Запуск Native backend:

```bash
PULSE_ENGINE_BACKEND=native python -m pulse
```

Библиотека ищется в `build/cengine/libpulse_cengine.so` и `pulse/cengine/build/libpulse_cengine.so`. Можно задать точный путь через `PULSE_CENGINE_PATH`. Системный libobs задаётся через `LIBOBS_PATH`, если его нельзя обнаружить автоматически.

## ABI и правила потоков

Текущая версия ABI — **6**. Host обязан проверять ABI при загрузке библиотеки.

- Вызовы C Engine API, которые создают, изменяют, перечисляют или освобождают handles, должны быть сериализованы host-приложением. Реестры handles не являются внутренне потокобезопасными.
- libobs может вызывать raw-video и audio-meter callbacks из собственных потоков. Callback не должен вызывать обратно C Engine API или обращаться к Qt.
- Preview callback должен быть снят до перенастройки video и до завершения движка.
- Указатель на кадр libobs действителен только в течение callback. Его нельзя сохранять; необходимые данные копируются до возврата.
- Handles принадлежат движку и становятся недействительными после shutdown. Не следует хранить или использовать внутренние указатели libobs за пределами ABI.
- Если C Engine не может безопасно отсоединить активный callback, shutdown возвращает ошибку, а host обязан сохранить handle и callback state до успешного повторного завершения.

## Что ещё требует проверки

- Полный запуск на целевой CachyOS/Wayland-системе: graphics init, PipeWire portal, камера и аудиоустройства.
- Длительные preview, запись и RTMP-трансляция; корректное поведение при остановке, сетевых ошибках и смене устройств.
- Сравнение CPU/RAM/GPU, dropped frames и задержки с Python backend на одинаковых сценариях.
- Проверка совместимости бинарников OBS-плагинов с выбранной системной версией libobs.
- Полный функциональный паритет UI и Native backend.
- Сборка и упаковка вне Linux. Наличие платформенных веток в module discovery не является подтверждением готовности Windows/macOS.

Текущий preview использует raw-video callback и отдельный C preview bridge с ограниченным буфером последних кадров. Это рабочая промежуточная архитектура, а не GPU-native display path. Возможный переход на libobs display API нужно оценивать отдельно на реальном Qt/Wayland backend.

**Статус проверок:** исходники, CMake target, smoke executable и Python regression tests находятся в репозитории. Сборка и реальные media-сценарии на пользовательской машине не считаются пройденными, пока не получен фактический результат запуска.
