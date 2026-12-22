"""Коллекция сцен: сцены, элементы, источники, переходы и (де)сериализация."""

from __future__ import annotations

import gc
import json
import logging
import time
from dataclasses import replace

from PySide6.QtCore import Signal

from pylibobs import (
    Alignment,
    BoundsType,
    OBSData,
    OBSDataArray,
    Scene,
    SceneItem,
    Source,
    Transition,
    TransformInfo,
    enum_transition_types,
    load_source,
    save_all_sources,
    save_source,
)
from pylibobs._ffi import ffi, get_lib

from pulse.engine.scene_base import SceneCollectionBase
from pulse.engine import geometry
from pulse.engine.util import adopt_borrowed, dispose_source, drop_ref, name_taken, unique_name

log = logging.getLogger(__name__)

DEFAULT_SCENE_NAME = "Сцена"
TRANSITION_NAME = "Pulse: переход"
FIT_RETRY_SECONDS = 15.0
OBS_SOURCE_TYPE_TRANSITION = 2


class ItemRef:
    """Лёгкая обёртка над элементом сцены, удобная для интерфейса."""

    __slots__ = ("item", "id")

    def __init__(self, item: SceneItem):
        self.item = item
        self.id = geometry.item_id(item)

    @property
    def source(self) -> Source:
        return self.item.source

    @property
    def name(self) -> str:
        return self.item.source.name

    @property
    def type_id(self) -> str:
        return self.item.source.id

    @property
    def is_scene(self) -> bool:
        return self.type_id == "scene"

    @property
    def visible(self) -> bool:
        return self.item.visible

    @property
    def locked(self) -> bool:
        return self.item.locked

    def box(self) -> list[geometry.Point]:
        return geometry.item_box(self.item)


class SceneCollection(SceneCollectionBase):
    """Модель сцен. Все вызовы — из потока GUI."""

    scenes_changed = Signal()           # список сцен/порядок/имена
    scene_switched = Signal(str)        # активная сцена изменилась
    items_changed = Signal()            # состав/порядок/видимость элементов активной сцены
    transform_changed = Signal()        # положение/размер элементов (лёгкое событие)
    selection_changed = Signal()
    transition_changed = Signal()
    changed = Signal()                  # нужно сохранить проект
    error = Signal(str)

    def __init__(self, canvas_size: tuple[int, int], parent=None):
        super().__init__(parent)
        self.canvas_size = canvas_size
        self._scenes: dict[str, Scene] = {}
        self._sources: dict[str, Source] = {}   # uuid -> владеющая ссылка на вход
        self._current: str | None = None
        self._selected: int | None = None
        self._transition: Transition | None = None
        self._transition_id = "fade_transition"
        self._transition_ms = 300
        self._pending_fit: dict[tuple[str, int], float] = {}
        self._clipboard: str | None = None

    # ==================================================================
    # Запросы
    # ==================================================================

    @property
    def current_scene(self) -> str | None:
        return self._current

    def scene_names(self) -> list[str]:
        return list(self._scenes)

    def has_scene(self, name: str) -> bool:
        return name in self._scenes

    def current_scene_obj(self) -> Scene | None:
        return self._scenes.get(self._current) if self._current else None

    def items(self, scene_name: str | None = None) -> list[ItemRef]:
        """Элементы сцены сверху вниз (как в панели «Источники»)."""
        scene = self._scenes.get(scene_name or self._current or "")
        if scene is None:
            return []
        refs = [ItemRef(item) for item in scene.items()]
        refs.reverse()
        return refs

    def find_item(self, item_id: int | None) -> ItemRef | None:
        if item_id is None:
            return None
        for ref in self.items():
            if ref.id == item_id:
                return ref
        return None

    @property
    def selected_id(self) -> int | None:
        return self._selected

    def selected(self) -> ItemRef | None:
        ref = self.find_item(self._selected)
        if ref is None and self._selected is not None:
            self._selected = None
        return ref

    def input_sources(self) -> list[Source]:
        return list(self._sources.values())

    @property
    def transition_id(self) -> str:
        return self._transition_id

    @property
    def transition_ms(self) -> int:
        return self._transition_ms

    @property
    def transition_source(self) -> Source | None:
        return self._transition

    # ==================================================================
    # Выделение
    # ==================================================================

    def select(self, item_id: int | None) -> None:
        if item_id == self._selected:
            return
        self._selected = item_id
        self.selection_changed.emit()

    # ==================================================================
    # Сцены
    # ==================================================================

    def create_scene(self, name: str | None = None) -> str:
        name = unique_name(name or DEFAULT_SCENE_NAME, set(self._scenes))
        self._scenes[name] = Scene.create(name)
        self.scenes_changed.emit()
        self.changed.emit()
        if self._current is None:
            self.switch_scene(name, cut=True)
        return name

    def rename_scene(self, old: str, new: str) -> bool:
        new = new.strip()
        if not new or new == old or old not in self._scenes:
            return False
        if new in self._scenes or name_taken(new):
            self.error.emit(f"Имя «{new}» уже занято.")
            return False
        self._scenes[old].as_source().name = new
        self._scenes = {(new if key == old else key): scene for key, scene in self._scenes.items()}
        if self._current == old:
            self._current = new
        self.scenes_changed.emit()
        self.changed.emit()
        return True

    def duplicate_scene(self, name: str) -> str | None:
        scene = self._scenes.get(name)
        if scene is None:
            return None
        new_name = unique_name(f"{name} (копия)", set(self._scenes))
        try:
            # OBS_SCENE_DUP_COPY (1): источники копируются, а не разделяются.
            duplicate = scene.duplicate(new_name, dup_type=1)
        except RuntimeError as exc:
            self.error.emit(str(exc))
            return None
        self._scenes[new_name] = duplicate
        self._sync_sources()
        self.scenes_changed.emit()
        self.changed.emit()
        return new_name

    def remove_scene(self, name: str) -> bool:
        if name not in self._scenes:
            return False
        if len(self._scenes) <= 1:
            self.error.emit("Нельзя удалить последнюю сцену.")
            return False
        if self._current == name:
            replacement = next(key for key in self._scenes if key != name)
            self.switch_scene(replacement, cut=True)
        scene = self._scenes.pop(name)
        get_lib().obs_source_remove(scene.as_source()._ptr)
        scene.release()
        self._collect_unused_sources()
        self.scenes_changed.emit()
        self.changed.emit()
        return True

    def move_scene(self, name: str, delta: int) -> bool:
        names = list(self._scenes)
        if name not in names:
            return False
        index = names.index(name)
        target = index + delta
        if not 0 <= target < len(names):
            return False
        names.insert(target, names.pop(index))
        self._scenes = {key: self._scenes[key] for key in names}
        self.scenes_changed.emit()
        self.changed.emit()
        return True

    def switch_scene(self, name: str, cut: bool = False) -> bool:
        scene = self._scenes.get(name)
        if scene is None:
            return False
        previous = self._current
        self._current = name
        self._selected = None
        self._ensure_transition()
        dest = scene.as_source()
        if self._transition is None:
            # Transition creation can fail (for example, a missing OBS
            # transition module). Keep scene switching functional by
            # assigning the program output directly.
            get_lib().obs_set_output_source(0, dest._ptr)
        elif previous is None or cut or self._transition_ms <= 0:
            self._transition.set_source(dest)
        elif previous != name:
            self._transition.start(dest, self._transition_ms)
        self.scene_switched.emit(name)
        self.items_changed.emit()
        self.selection_changed.emit()
        if previous is not None:
            self.changed.emit()
        return True

    # ==================================================================
    # Переходы
    # ==================================================================

    def _ensure_transition(self) -> None:
        if self._transition is None:
            self.set_transition(self._transition_id, self._transition_ms, emit=False)

    def set_transition(self, type_id: str, duration_ms: int, emit: bool = True) -> None:
        old = self._transition
        try:
            new = Transition.create(type_id, TRANSITION_NAME if old is None else TRANSITION_NAME + " ")
        except RuntimeError as exc:
            self.error.emit(f"Не удалось создать переход: {exc}")
            return
        new.set_size(*self.canvas_size)
        scene = self._scenes.get(self._current or "")
        if scene is not None:
            new.set_source(scene.as_source())
        get_lib().obs_set_output_source(0, new._ptr)
        self._transition = new
        self._transition_id = type_id
        self._transition_ms = max(0, int(duration_ms))
        if old is not None:
            dispose_source(old)
            new.name = TRANSITION_NAME
        if emit:
            self.transition_changed.emit()
            self.changed.emit()

    def set_transition_duration(self, duration_ms: int) -> None:
        self._transition_ms = max(0, int(duration_ms))
        self.transition_changed.emit()
        self.changed.emit()

    def set_canvas_size(self, size: tuple[int, int]) -> None:
        self.canvas_size = size
        if self._transition is not None:
            self._transition.set_size(*size)

    # ==================================================================
    # Источники и элементы
    # ==================================================================

    def _register(self, source: Source) -> None:
        uuid = source.uuid
        if uuid in self._sources:
            drop_ref(source)
        else:
            self._sources[uuid] = source

    def _sync_sources(self) -> None:
        """Взять во владение входы, появившиеся неявно (дублирование сцены)."""
        for scene in self._scenes.values():
            for item in scene.items():
                source = item.source
                if source.id == "scene" or source.uuid in self._sources:
                    continue
                self._sources[source.uuid] = adopt_borrowed(source)

    def _used_uuids(self) -> set[str]:
        used = set()
        for scene in self._scenes.values():
            for item in scene.items():
                used.add(item.source.uuid)
        return used

    def _collect_unused_sources(self) -> None:
        used = self._used_uuids()
        for uuid in [key for key in self._sources if key not in used]:
            dispose_source(self._sources.pop(uuid))

    def add_source(self, type_id: str, name: str, settings: dict | None = None) -> ItemRef | None:
        scene = self.current_scene_obj()
        if scene is None:
            self.error.emit("Нет активной сцены.")
            return None
        name = unique_name(name, set(self._scenes))
        try:
            source = Source.create(type_id, name, settings or {})
        except RuntimeError as exc:
            self.error.emit(f"Не удалось создать источник: {exc}")
            return None
        self._register(source)
        ref = self._attach(scene, source)
        if ref is None:
            self._collect_unused_sources()
        return ref

    def add_existing(self, uuid: str) -> ItemRef | None:
        scene = self.current_scene_obj()
        source = self._sources.get(uuid)
        if scene is None or source is None:
            return None
        return self._attach(scene, source)

    def add_scene_as_source(self, scene_name: str) -> ItemRef | None:
        scene = self.current_scene_obj()
        other = self._scenes.get(scene_name)
        if scene is None or other is None:
            return None
        if scene_name == self._current:
            self.error.emit("Сцену нельзя добавить саму в себя.")
            return None
        return self._attach(scene, other.as_source())

    def _attach(self, scene: Scene, source: Source) -> ItemRef | None:
        try:
            item = scene.add(source)
        except RuntimeError as exc:
            self.error.emit(str(exc))
            return None
        ref = ItemRef(item)
        self._pending_fit[(self._current, ref.id)] = time.monotonic() + FIT_RETRY_SECONDS
        self._selected = ref.id
        self.items_changed.emit()
        self.selection_changed.emit()
        self.changed.emit()
        return ref

    def existing_sources(self) -> list[Source]:
        """Входы, которых ещё нет в активной сцене (для «Добавить существующий»)."""
        scene = self.current_scene_obj()
        present = {item.source.uuid for item in scene.items()} if scene else set()
        return [src for uuid, src in self._sources.items() if uuid not in present]

    def remove_item(self, ref: ItemRef) -> None:
        ref.item.remove()
        if self._selected == ref.id:
            self._selected = None
        # Let AudioManager detach meters/faders and drop its borrowed-source
        # refs before the owning source is marked removed and released.
        self.items_changed.emit()
        self.selection_changed.emit()
        self._collect_unused_sources()
        self.changed.emit()

    def rename_source(self, ref: ItemRef, new_name: str) -> bool:
        new_name = new_name.strip()
        source = ref.source
        if not new_name or new_name == source.name:
            return False
        if name_taken(new_name):
            self.error.emit(f"Имя «{new_name}» уже занято.")
            return False
        if ref.is_scene:
            return self.rename_scene(source.name, new_name)
        source.name = new_name
        self.items_changed.emit()
        self.changed.emit()
        return True

    def set_visible(self, ref: ItemRef, visible: bool) -> None:
        ref.item.visible = visible
        self.items_changed.emit()
        self.changed.emit()

    def set_locked(self, ref: ItemRef, locked: bool) -> None:
        ref.item.locked = locked
        self.items_changed.emit()
        self.changed.emit()

    def move_item(self, ref: ItemRef, delta: int) -> None:
        """delta > 0 — выше по Z-порядку (как «вверх» в списке)."""
        count = len(self._scenes[self._current].items())
        position = ref.item.order_position + delta
        ref.item.order_position = max(0, min(count - 1, position))
        self.items_changed.emit()
        self.changed.emit()

    def move_item_to_edge(self, ref: ItemRef, top: bool) -> None:
        count = len(self._scenes[self._current].items())
        ref.item.order_position = count - 1 if top else 0
        self.items_changed.emit()
        self.changed.emit()

    def reorder_items(self, ids_top_first: list[int]) -> None:
        """Применить порядок, заданный перетаскиванием в списке."""
        by_id = {ref.id: ref for ref in self.items()}
        ordered = [by_id[i] for i in ids_top_first if i in by_id]
        total = len(ordered)
        for index, ref in enumerate(ordered):
            ref.item.order_position = total - 1 - index
        self.items_changed.emit()
        self.changed.emit()

    def update_source(self, source: Source, settings: dict | OBSData) -> None:
        source.update(settings)
        self.changed.emit()

    # -- копирование -----------------------------------------------------

    def copy_item(self, ref: ItemRef) -> None:
        self._clipboard = ref.source.uuid if not ref.is_scene else None

    def has_clipboard(self) -> bool:
        return self._clipboard in self._sources

    def paste_reference(self) -> ItemRef | None:
        return self.add_existing(self._clipboard) if self._clipboard else None

    def duplicate_item(self, ref: ItemRef) -> ItemRef | None:
        """Независимая копия источника (с настройками и фильтрами) в активной сцене."""
        scene = self.current_scene_obj()
        if scene is None or ref.is_scene:
            return None
        source = ref.source
        data = save_source(source)
        data["name"] = unique_name(source.name, set(self._scenes))
        del data["uuid"]  # у копии должен появиться собственный UUID
        try:
            clone = load_source(data)
        except RuntimeError as exc:
            self.error.emit(str(exc))
            return None
        self._register(clone)
        new_ref = self._attach(scene, clone)
        if new_ref is None:
            self._collect_unused_sources()
            return None
        new_ref.item.set_transform(ref.item.get_transform())
        self.transform_changed.emit()
        return new_ref

    # ==================================================================
    # Преобразования
    # ==================================================================

    def transform_of(self, ref: ItemRef) -> TransformInfo:
        return ref.item.get_transform()

    def set_transform(self, ref: ItemRef, transform: TransformInfo) -> None:
        ref.item.set_transform(transform)
        self.transform_changed.emit()
        self.changed.emit()

    def _canvas_transform(self, ref: ItemRef, bounds_type: BoundsType) -> None:
        width, height = self.canvas_size
        tr = replace(
            ref.item.get_transform(),
            pos=(width / 2, height / 2),
            rotation=0.0,
            alignment=int(Alignment.CENTER),
            bounds_type=int(bounds_type),
            bounds_alignment=int(Alignment.CENTER),
            bounds=(float(width), float(height)),
        )
        self.set_transform(ref, tr)

    def fit_to_screen(self, ref: ItemRef) -> None:
        self._canvas_transform(ref, BoundsType.SCALE_INNER)

    def stretch_to_screen(self, ref: ItemRef) -> None:
        self._canvas_transform(ref, BoundsType.STRETCH)

    def reset_transform(self, ref: ItemRef) -> None:
        self.set_transform(ref, TransformInfo())

    def center(self, ref: ItemRef, horizontal: bool = True, vertical: bool = True) -> None:
        left, top, right, bottom = geometry.bounding_rect(ref.box())
        width, height = self.canvas_size
        dx = (width / 2 - (left + right) / 2) if horizontal else 0.0
        dy = (height / 2 - (top + bottom) / 2) if vertical else 0.0
        x, y = ref.item.pos
        ref.item.pos = (x + dx, y + dy)
        self.transform_changed.emit()
        self.changed.emit()

    def _keep_center(self, ref: ItemRef, mutate) -> None:
        left, top, right, bottom = geometry.bounding_rect(ref.box())
        mutate()
        ref.item.force_update_transform()
        l2, t2, r2, b2 = geometry.bounding_rect(ref.box())
        x, y = ref.item.pos
        ref.item.pos = (x + (left + right) / 2 - (l2 + r2) / 2, y + (top + bottom) / 2 - (t2 + b2) / 2)
        self.transform_changed.emit()
        self.changed.emit()

    def flip(self, ref: ItemRef, horizontal: bool) -> None:
        def mutate():
            sx, sy = ref.item.scale
            ref.item.scale = (-sx, sy) if horizontal else (sx, -sy)

        self._keep_center(ref, mutate)

    def rotate(self, ref: ItemRef, degrees: float) -> None:
        def mutate():
            ref.item.rotation = (ref.item.rotation + degrees) % 360.0

        self._keep_center(ref, mutate)

    # ==================================================================
    # Автоподгонка крупных источников под холст (как в OBS)
    # ==================================================================

    def poll_pending(self) -> None:
        if not self._pending_fit:
            return
        now = time.monotonic()
        width, height = self.canvas_size
        for key in list(self._pending_fit):
            scene_name, item_id = key
            if now > self._pending_fit[key] or scene_name not in self._scenes:
                del self._pending_fit[key]
                continue
            ref = next((r for r in self.items(scene_name) if r.id == item_id), None)
            if ref is None:
                del self._pending_fit[key]
                continue
            src_w, src_h = ref.source.width, ref.source.height
            if not src_w or not src_h:
                continue
            del self._pending_fit[key]
            if src_w > width or src_h > height:
                self.fit_to_screen(ref)
            else:
                self.center(ref)

    # ==================================================================
    # Сериализация
    # ==================================================================

    def serialize(self) -> dict:
        array = save_all_sources()
        try:
            sources = json.loads(array.to_json())
        finally:
            array.release()
        transition_ids = set(enum_transition_types())
        sources = [item for item in sources if item.get("id") not in transition_ids]
        return {
            "sources": sources,
            "scene_order": list(self._scenes),
            "current_scene": self._current,
            "transition": {"id": self._transition_id, "duration": self._transition_ms},
        }

    def restore(self, data: dict) -> list[Source]:
        """Загрузить сцены. Возвращает входы, не привязанные ни к одной сцене
        (глобальные аудиоисточники) — их забирает AudioManager."""
        self.clear()
        scenes, inputs = _load_sources(data.get("sources", []))
        for scene in scenes:
            self._scenes[scene.as_source().name] = scene
        order = [name for name in data.get("scene_order", []) if name in self._scenes]
        order += [name for name in self._scenes if name not in order]
        self._scenes = {name: self._scenes[name] for name in order}

        used = self._used_uuids()
        leftovers = []
        for source in inputs:
            if source.uuid in used:
                self._register(source)
            else:
                leftovers.append(source)

        transition = data.get("transition") or {}
        self._transition_id = str(transition.get("id", self._transition_id))
        self._transition_ms = int(transition.get("duration", self._transition_ms))
        if not self._scenes:
            self.create_scene(DEFAULT_SCENE_NAME)
        wanted = data.get("current_scene")
        target = wanted if wanted in self._scenes else next(iter(self._scenes))
        self._current = None
        self.scenes_changed.emit()
        self.switch_scene(target, cut=True)
        self.transition_changed.emit()
        return leftovers

    def clear(self) -> None:
        """Удалить все сцены и источники (кроме глобального аудио, его ведёт AudioManager)."""
        self._pending_fit.clear()
        self._selected = None
        self._current = None
        lib = get_lib()
        if self._transition is not None:
            self._transition.clear()
        for scene in self._scenes.values():
            lib.obs_source_remove(scene.as_source()._ptr)
        for scene in list(self._scenes.values()):
            scene.release()
        self._scenes.clear()
        # Refresh the mixer while source owners are still alive: its meters
        # and faders detach first, then we release the collection's source refs.
        self.items_changed.emit()
        for source in self._sources.values():
            dispose_source(source)
        self._sources.clear()
        gc.collect()
        for _ in range(10):                # дождаться реального уничтожения, иначе имена ещё заняты
            if not lib.obs_wait_for_destroy_queue():
                break

    def shutdown(self) -> None:
        """Освободить всё перед остановкой libobs (без сигналов)."""
        self._pending_fit.clear()
        lib = get_lib()
        lib.obs_set_output_source(0, ffi.NULL)
        if self._transition is not None:
            self._transition.clear()
            dispose_source(self._transition)
            self._transition = None
        for scene in list(self._scenes.values()):
            scene.release()
        self._scenes.clear()
        for source in self._sources.values():
            dispose_source(source)
        self._sources.clear()


def _load_sources(sources_json: list) -> tuple[list[Scene], list[Source]]:
    """obs_load_sources + удержание ссылок (pylibobs.load_all_sources их теряет)."""
    lib = get_lib()
    scenes: list[Scene] = []
    inputs: list[Source] = []
    array = OBSDataArray.from_json(json.dumps(sources_json))

    @ffi.callback("void(void *, obs_source_t *)")
    def on_source(_param, source):
        if lib.obs_source_get_type(source) == OBS_SOURCE_TYPE_TRANSITION:
            return  # переход создаётся движком заново, из проекта он не нужен
        raw_id = lib.obs_source_get_id(source)
        source_id = ffi.string(raw_id).decode() if raw_id != ffi.NULL else ""
        if source_id == "scene":
            scene_ptr = lib.obs_scene_from_source(source)
            ref = lib.obs_scene_get_ref(scene_ptr)
            if ref != ffi.NULL:
                scenes.append(Scene(ref, owned=True))
        elif source_id != "group":
            ref = lib.obs_source_get_ref(source)
            if ref != ffi.NULL:
                inputs.append(Source(ref, owned=True))

    try:
        lib.obs_load_sources(array._ptr, on_source, ffi.NULL)
    except BaseException:
        # obs_load_sources may invoke the callback several times before it
        # fails. Those callbacks already acquired owned references, so release
        # every wrapper accumulated so far before propagating the failure.
        for scene in scenes:
            try:
                scene.release()
            except Exception:
                log.exception("Не удалось освободить частично загруженную сцену")
        for source in inputs:
            try:
                dispose_source(source)
            except Exception:
                log.exception("Не удалось освободить частично загруженный источник")
        raise
    finally:
        array.release()
    return scenes, inputs
