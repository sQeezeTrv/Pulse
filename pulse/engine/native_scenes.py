"""Scene collection model backed by Pulse's native C Engine."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace
from typing import Any

from PySide6.QtCore import Signal
from pulse.engine.obs_types import Alignment, BoundsType
from pulse.engine.scene_base import SceneCollectionBase

from pulse.engine import geometry
from pulse.engine.util import name_taken, unique_name
from pulse.native_engine import NativeEngine, NativeScene, NativeSource

log = logging.getLogger(__name__)

DEFAULT_SCENE_NAME = "Сцена"
TRANSITION_NAME = "Pulse: переход"
FIT_RETRY_SECONDS = 15.0


@dataclass
class NativeTransform:
    pos: tuple[float, float] = (0.0, 0.0)
    scale: tuple[float, float] = (1.0, 1.0)
    rotation: float = 0.0
    alignment: int = int(Alignment.LEFT | Alignment.TOP)
    bounds_type: int = int(BoundsType.NONE)
    bounds_alignment: int = 0
    crop_to_bounds: bool = False
    bounds: tuple[float, float] = (0.0, 0.0)
    bounds_crop: tuple[int, int, int, int] = (0, 0, 0, 0)


class NativeSceneItem:
    def __init__(
        self, scene: NativeScene, metadata: dict[str, Any], source: NativeSource
    ):
        self.scene = scene
        self.id = int(metadata["id"])
        self.source = source
        self._visible = bool(metadata["visible"])
        self._locked = bool(metadata["locked"])
        self._order_position = int(metadata["order_position"])

    def box(self) -> list[geometry.Point]:
        return self.scene.box(self.id)

    def get_transform(self) -> NativeTransform:
        raw = self.scene.get_transform(self.id)
        return NativeTransform(
            pos=(float(raw["position_x"]), float(raw["position_y"])),
            scale=(float(raw["scale_x"]), float(raw["scale_y"])),
            rotation=float(raw["rotation"]),
            alignment=int(raw["alignment"]),
            bounds_type=int(raw["bounds_type"]),
            bounds_alignment=int(raw["bounds_alignment"]),
            crop_to_bounds=bool(raw["bounds_crop"]),
            bounds=(float(raw["bounds_width"]), float(raw["bounds_height"])),
            bounds_crop=(
                int(raw["crop_left"]), int(raw["crop_top"]),
                int(raw["crop_right"]), int(raw["crop_bottom"]),
            ),
        )

    def set_transform(self, transform: NativeTransform) -> None:
        self.scene.set_transform(self.id, {
            "position_x": transform.pos[0],
            "position_y": transform.pos[1],
            "scale_x": transform.scale[0],
            "scale_y": transform.scale[1],
            "rotation": transform.rotation,
            "alignment": transform.alignment,
            "bounds_type": transform.bounds_type,
            "bounds_alignment": transform.bounds_alignment,
            "bounds_crop": int(transform.crop_to_bounds),
            "bounds_width": transform.bounds[0],
            "bounds_height": transform.bounds[1],
            "crop_left": transform.bounds_crop[0],
            "crop_top": transform.bounds_crop[1],
            "crop_right": transform.bounds_crop[2],
            "crop_bottom": transform.bounds_crop[3],
        })

    def force_update_transform(self) -> None:
        self.scene.force_item_transform(self.id)

    @property
    def pos(self) -> tuple[float, float]:
        return self.get_transform().pos

    @pos.setter
    def pos(self, value: tuple[float, float]) -> None:
        transform = self.get_transform()
        transform.pos = (float(value[0]), float(value[1]))
        self.set_transform(transform)

    @property
    def scale(self) -> tuple[float, float]:
        return self.get_transform().scale

    @scale.setter
    def scale(self, value: tuple[float, float]) -> None:
        transform = self.get_transform()
        transform.scale = (float(value[0]), float(value[1]))
        self.set_transform(transform)

    @property
    def rotation(self) -> float:
        return self.get_transform().rotation

    @rotation.setter
    def rotation(self, value: float) -> None:
        transform = self.get_transform()
        transform.rotation = float(value)
        self.set_transform(transform)

    @property
    def bounds(self) -> tuple[float, float]:
        return self.get_transform().bounds

    @bounds.setter
    def bounds(self, value: tuple[float, float]) -> None:
        transform = self.get_transform()
        transform.bounds = (float(value[0]), float(value[1]))
        self.set_transform(transform)

    @property
    def visible(self) -> bool:
        return self._visible

    @visible.setter
    def visible(self, value: bool) -> None:
        self.scene.set_visible(self.id, value)
        self._visible = bool(value)

    @property
    def locked(self) -> bool:
        return self._locked

    @locked.setter
    def locked(self, value: bool) -> None:
        self.scene.set_locked(self.id, value)
        self._locked = bool(value)

    @property
    def order_position(self) -> int:
        return self._order_position

    @order_position.setter
    def order_position(self, value: int) -> None:
        self.scene.set_order(self.id, int(value))
        self._order_position = int(value)

    def remove(self) -> None:
        self.scene.remove_item(self.id)


class NativeItemRef:
    __slots__ = ("item", "id")

    def __init__(self, item: NativeSceneItem):
        self.item = item
        self.id = item.id

    @property
    def source(self) -> NativeSource:
        return self.item.source

    @property
    def name(self) -> str:
        return self.source.name

    @property
    def type_id(self) -> str:
        return self.source.id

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
        return self.item.box()


class NativeSceneCollection(SceneCollectionBase):
    """Same UI-facing contract as SceneCollection, implemented via native C ABI."""

    scenes_changed = Signal()
    scene_switched = Signal(str)
    items_changed = Signal()
    transform_changed = Signal()
    selection_changed = Signal()
    transition_changed = Signal()
    changed = Signal()
    error = Signal(str)

    def __init__(
        self, engine: NativeEngine, canvas_size: tuple[int, int], parent=None
    ):
        super().__init__(parent)
        self.engine = engine
        self.canvas_size = canvas_size
        self._scenes: dict[str, NativeScene] = {}
        self._scene_sources: dict[str, NativeSource] = {}
        self._sources: dict[str, NativeSource] = {}
        self._current: str | None = None
        self._selected: int | None = None
        self._transition: NativeSource | None = None
        self._transition_id = "fade_transition"
        self._transition_ms = 300
        self._pending_fit: dict[tuple[str, int], float] = {}
        self._clipboard: str | None = None

    @property
    def current_scene(self) -> str | None:
        return self._current

    def scene_names(self) -> list[str]:
        return list(self._scenes)

    def has_scene(self, name: str) -> bool:
        return name in self._scenes

    def current_scene_obj(self) -> NativeScene | None:
        return self._scenes.get(self._current or "")

    @property
    def selected_id(self) -> int | None:
        return self._selected

    def selected(self) -> NativeItemRef | None:
        return self.find_item(self._selected)

    def input_sources(self) -> list[NativeSource]:
        return list(self._sources.values())

    @property
    def transition_id(self) -> str:
        return self._transition_id

    @property
    def transition_ms(self) -> int:
        return self._transition_ms

    @property
    def transition_source(self) -> NativeSource | None:
        return self._transition

    def _resolve_source(self, scene: NativeScene, metadata: dict[str, Any]) -> NativeSource:
        uuid = metadata["uuid"]
        if metadata["type_id"] == "scene":
            source = self._scene_sources.get(uuid)
            if source is None:
                source = scene.item_source(metadata["id"])
                self._scene_sources[uuid] = source
            return source
        source = self._sources.get(uuid)
        if source is None:
            source = next(
                (candidate for candidate in self.engine.sources
                 if candidate._pointer and candidate.uuid == uuid),
                None,
            )
        if source is None:
            source = scene.item_source(metadata["id"])
        self._sources[uuid] = source
        return source

    def items(self, scene_name: str | None = None) -> list[NativeItemRef]:
        scene = self._scenes.get(scene_name or self._current or "")
        if scene is None:
            return []
        result = [
            NativeItemRef(NativeSceneItem(scene, metadata, self._resolve_source(scene, metadata)))
            for metadata in scene.items()
        ]
        result.reverse()
        return result

    def find_item(self, item_id: int | None) -> NativeItemRef | None:
        if item_id is None:
            return None
        return next((ref for ref in self.items() if ref.id == item_id), None)

    def select(self, item_id: int | None) -> None:
        if item_id == self._selected:
            return
        self._selected = item_id
        self.selection_changed.emit()

    def _register(self, source: NativeSource) -> None:
        uuid = source.uuid
        previous = self._sources.get(uuid)
        if previous is not None and previous is not source:
            source.release()
        else:
            self._sources[uuid] = source

    def _sync_sources(self) -> None:
        for scene in self._scenes.values():
            for metadata in scene.items():
                if metadata["type_id"] == "scene":
                    continue
                uuid = metadata["uuid"]
                if uuid not in self._sources:
                    source = next(
                        (candidate for candidate in self.engine.sources
                         if candidate._pointer and candidate.uuid == uuid),
                        None,
                    )
                    self._sources[uuid] = source or scene.item_source(metadata["id"])

    def _used_uuids(self) -> set[str]:
        used: set[str] = set()
        for scene in self._scenes.values():
            used.update(item["uuid"] for item in scene.items())
        return used

    def _collect_unused_sources(self) -> None:
        used = self._used_uuids()
        for uuid in [key for key in self._sources if key not in used]:
            source = self._sources.pop(uuid)
            try:
                source.remove()
            except Exception:
                log.debug("Не удалось удалить неиспользуемый источник", exc_info=True)

        used_scenes = {
            item["uuid"]
            for scene in self._scenes.values()
            for item in scene.items()
            if item["type_id"] == "scene"
        }
        for uuid in [key for key in self._scene_sources if key not in used_scenes]:
            self._scene_sources.pop(uuid).release()

    def create_scene(self, name: str | None = None) -> str:
        name = unique_name(name or DEFAULT_SCENE_NAME, set(self._scenes), engine=self.engine)
        scene = self.engine.create_scene(name)
        self._scenes[name] = scene
        self.scenes_changed.emit()
        self.changed.emit()
        if self._current is None:
            self.switch_scene(name, cut=True)
        return name

    def rename_scene(self, old: str, new: str) -> bool:
        new = new.strip()
        if not new or new == old or old not in self._scenes:
            return False
        if new in self._scenes or name_taken(new, engine=self.engine):
            self.error.emit(f"Имя «{new}» уже занято.")
            return False
        self._scenes[old].rename(new)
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
        new_name = unique_name(f"{name} (копия)", set(self._scenes), engine=self.engine)
        try:
            self._scenes[new_name] = scene.duplicate(new_name, copy_sources=True)
            self._sync_sources()
        except Exception as exc:
            self.error.emit(str(exc))
            return None
        self.scenes_changed.emit()
        self.changed.emit()
        return new_name

    def remove_scene(self, name: str) -> bool:
        scene = self._scenes.get(name)
        if scene is None:
            return False
        if len(self._scenes) <= 1:
            self.error.emit("Нельзя удалить последнюю сцену.")
            return False

        # A nested scene is still a live source inside its parent scene.
        # Removing it from libobs here would leave the project model with
        # scene items that refer to an object no longer present in the
        # collection. Require those references to be removed first.
        for parent_name, parent_scene in self._scenes.items():
            if parent_scene is scene:
                continue
            if any(
                item["type_id"] == "scene" and item["uuid"] == scene.uuid
                for item in parent_scene.items()
            ):
                self.error.emit(
                    f"Нельзя удалить сцену «{name}»: она используется "
                    f"во вложенной сцене «{parent_name}». "
                    "Сначала удалите её из этой сцены."
                )
                return False

        if self._current == name:
            replacement = next(key for key in self._scenes if key != name)
            self.switch_scene(replacement, cut=True)
        scene = self._scenes.pop(name)
        scene_uuid = scene.uuid
        scene.remove()
        scene_source = self._scene_sources.pop(scene_uuid, None)
        if scene_source is not None:
            scene_source.release()
        self.items_changed.emit()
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
        if self._transition is None:
            scene.set_program()
        elif previous is None or cut or self._transition_ms <= 0:
            self._transition.transition_set_source(scene)
        elif previous != name:
            self._transition.transition_start(scene, self._transition_ms)
        self.scene_switched.emit(name)
        self.items_changed.emit()
        self.selection_changed.emit()
        if previous is not None:
            self.changed.emit()
        return True

    def _ensure_transition(self) -> None:
        if self._transition is None:
            self.set_transition(self._transition_id, self._transition_ms, emit=False)

    def set_transition(self, type_id: str, duration_ms: int, emit: bool = True) -> None:
        old = self._transition
        new = None
        try:
            new = self.engine.create_source(type_id, TRANSITION_NAME)
            new.transition_set_size(*self.canvas_size)
            scene = self._scenes.get(self._current or "")
            if scene is not None:
                new.transition_set_source(scene)
            new.transition_set_program()
        except Exception as exc:
            if new is not None:
                try:
                    new.remove()
                except Exception:
                    log.debug("Не удалось освободить переход после ошибки", exc_info=True)
            self.error.emit(f"Не удалось создать переход: {exc}")
            return
        self._transition = new
        self._transition_id = type_id
        self._transition_ms = max(0, int(duration_ms))
        if old is not None:
            old.remove()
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
            self._transition.transition_set_size(*size)

    def add_source(self, type_id: str, name: str, settings: dict | None = None) -> NativeItemRef | None:
        scene = self.current_scene_obj()
        if scene is None:
            self.error.emit("Нет активной сцены.")
            return None
        name = unique_name(name, set(self._scenes), engine=self.engine)
        source = None
        try:
            source = self.engine.create_source(type_id, name, settings or {})
            self._register(source)
            ref = self._attach(scene, source)
            if ref is None:
                self._collect_unused_sources()
            return ref
        except Exception as exc:
            if source is not None:
                try:
                    source.remove()
                except Exception:
                    log.debug("Не удалось освободить новый источник", exc_info=True)
            self.error.emit(f"Не удалось создать источник: {exc}")
            return None

    def add_existing(self, uuid: str) -> NativeItemRef | None:
        scene = self.current_scene_obj()
        source = self._sources.get(uuid)
        if scene is None or source is None:
            return None
        return self._attach(scene, source)

    def _scene_contains(self, scene: NativeScene, target_uuid: str, visited: set[str]) -> bool:
        scene_uuid = scene.uuid
        if scene_uuid in visited:
            return False
        visited.add(scene_uuid)
        by_uuid = {candidate.uuid: candidate for candidate in self._scenes.values()}
        for item in scene.items():
            if item["type_id"] != "scene":
                continue
            nested_uuid = item["uuid"]
            if nested_uuid == target_uuid:
                return True
            nested_scene = by_uuid.get(nested_uuid)
            if nested_scene is not None and self._scene_contains(nested_scene, target_uuid, visited):
                return True
        return False

    def add_scene_as_source(self, scene_name: str) -> NativeItemRef | None:
        scene = self.current_scene_obj()
        nested = self._scenes.get(scene_name)
        if scene is None or nested is None:
            return None
        if nested is scene or self._scene_contains(nested, scene.uuid, set()):
            self.error.emit("Нельзя добавить сцену: это создаст циклическую вложенность.")
            return None
        item_id = scene.add_scene(nested)
        metadata = next(item for item in scene.items() if item["id"] == item_id)
        ref = NativeItemRef(NativeSceneItem(scene, metadata, self._resolve_source(scene, metadata)))
        self._selected = ref.id
        self._pending_fit[(self._current or "", ref.id)] = time.monotonic() + FIT_RETRY_SECONDS
        self.items_changed.emit()
        self.selection_changed.emit()
        self.changed.emit()
        return ref

    def _attach(self, scene: NativeScene, source: NativeSource) -> NativeItemRef | None:
        try:
            item_id = scene.add_source(source)
            metadata = next(item for item in scene.items() if item["id"] == item_id)
            ref = NativeItemRef(NativeSceneItem(scene, metadata, source))
        except Exception as exc:
            self.error.emit(str(exc))
            return None
        self._pending_fit[(self._current or "", ref.id)] = time.monotonic() + FIT_RETRY_SECONDS
        self._selected = ref.id
        self.items_changed.emit()
        self.selection_changed.emit()
        self.changed.emit()
        return ref

    def existing_sources(self) -> list[NativeSource]:
        scene = self.current_scene_obj()
        present = {item["uuid"] for item in scene.items()} if scene else set()
        return [source for uuid, source in self._sources.items() if uuid not in present]

    def remove_item(self, ref: NativeItemRef) -> None:
        ref.item.remove()
        if self._selected == ref.id:
            self._selected = None
        self.items_changed.emit()
        self.selection_changed.emit()
        self._collect_unused_sources()
        self.changed.emit()

    def rename_source(self, ref: NativeItemRef, new_name: str) -> bool:
        new_name = new_name.strip()
        source = ref.source
        if not new_name or new_name == source.name:
            return False
        if name_taken(new_name, engine=self.engine):
            self.error.emit(f"Имя «{new_name}» уже занято.")
            return False
        if ref.is_scene:
            scene_name = source.name
            target = next((name for name, scene in self._scenes.items() if scene.uuid == source.uuid), None)
            return self.rename_scene(target, new_name) if target else False
        source.rename(new_name)
        self.items_changed.emit()
        self.changed.emit()
        return True

    def set_visible(self, ref: NativeItemRef, visible: bool) -> None:
        ref.item.visible = visible
        self.items_changed.emit()
        self.changed.emit()

    def set_locked(self, ref: NativeItemRef, locked: bool) -> None:
        ref.item.locked = locked
        self.items_changed.emit()
        self.changed.emit()

    def move_item(self, ref: NativeItemRef, delta: int) -> None:
        count = len(self.current_scene_obj().items())
        ref.item.order_position = max(0, min(count - 1, ref.item.order_position + delta))
        self.items_changed.emit()
        self.changed.emit()

    def move_item_to_edge(self, ref: NativeItemRef, top: bool) -> None:
        count = len(self.current_scene_obj().items())
        ref.item.order_position = count - 1 if top else 0
        self.items_changed.emit()
        self.changed.emit()

    def reorder_items(self, ids_top_first: list[int]) -> None:
        by_id = {ref.id: ref for ref in self.items()}
        ordered = [by_id[item_id] for item_id in ids_top_first if item_id in by_id]
        for index, ref in enumerate(ordered):
            ref.item.order_position = len(ordered) - 1 - index
        self.items_changed.emit()
        self.changed.emit()

    def update_source(self, source: NativeSource, settings) -> None:
        source.update(settings)
        self.changed.emit()

    def copy_item(self, ref: NativeItemRef) -> None:
        self._clipboard = ref.source.uuid if not ref.is_scene else None

    def has_clipboard(self) -> bool:
        return self._clipboard in self._sources

    def paste_reference(self) -> NativeItemRef | None:
        return self.add_existing(self._clipboard) if self._clipboard else None

    def duplicate_item(self, ref: NativeItemRef) -> NativeItemRef | None:
        if ref.is_scene:
            return None
        try:
            source = ref.source.duplicate(unique_name(ref.source.name, set(self._scenes), engine=self.engine))
            self._register(source)
            new_ref = self._attach(self.current_scene_obj(), source)
            if new_ref is not None:
                new_ref.item.set_transform(ref.item.get_transform())
                self.transform_changed.emit()
            else:
                self._collect_unused_sources()
            return new_ref
        except Exception as exc:
            self.error.emit(str(exc))
            return None

    def transform_of(self, ref: NativeItemRef) -> NativeTransform:
        return ref.item.get_transform()

    def set_transform(self, ref: NativeItemRef, transform: NativeTransform) -> None:
        ref.item.set_transform(transform)
        self.transform_changed.emit()
        self.changed.emit()

    def _canvas_transform(self, ref: NativeItemRef, bounds_type: BoundsType) -> None:
        width, height = self.canvas_size
        transform = replace(
            ref.item.get_transform(),
            pos=(width / 2, height / 2),
            rotation=0.0,
            alignment=int(Alignment.CENTER),
            bounds_type=int(bounds_type),
            bounds_alignment=int(Alignment.CENTER),
            bounds=(float(width), float(height)),
        )
        self.set_transform(ref, transform)

    def fit_to_screen(self, ref: NativeItemRef) -> None:
        self._canvas_transform(ref, BoundsType.SCALE_INNER)

    def stretch_to_screen(self, ref: NativeItemRef) -> None:
        self._canvas_transform(ref, BoundsType.STRETCH)

    def reset_transform(self, ref: NativeItemRef) -> None:
        self.set_transform(ref, NativeTransform())

    def center(self, ref: NativeItemRef, horizontal: bool = True, vertical: bool = True) -> None:
        left, top, right, bottom = geometry.bounding_rect(ref.box())
        width, height = self.canvas_size
        dx = width / 2 - (left + right) / 2 if horizontal else 0.0
        dy = height / 2 - (top + bottom) / 2 if vertical else 0.0
        x, y = ref.item.pos
        ref.item.pos = (x + dx, y + dy)
        self.transform_changed.emit()
        self.changed.emit()

    def _keep_center(self, ref: NativeItemRef, mutate) -> None:
        left, top, right, bottom = geometry.bounding_rect(ref.box())
        mutate()
        ref.item.force_update_transform()
        l2, t2, r2, b2 = geometry.bounding_rect(ref.box())
        x, y = ref.item.pos
        ref.item.pos = (x + (left + right) / 2 - (l2 + r2) / 2,
                        y + (top + bottom) / 2 - (t2 + b2) / 2)
        self.transform_changed.emit()
        self.changed.emit()

    def flip(self, ref: NativeItemRef, horizontal: bool) -> None:
        def mutate():
            sx, sy = ref.item.scale
            ref.item.scale = (-sx, sy) if horizontal else (sx, -sy)
        self._keep_center(ref, mutate)

    def rotate(self, ref: NativeItemRef, degrees: float) -> None:
        def mutate():
            ref.item.rotation = (ref.item.rotation + degrees) % 360.0
        self._keep_center(ref, mutate)

    def poll_pending(self) -> None:
        now = time.monotonic()
        for key in list(self._pending_fit):
            scene_name, item_id = key
            if now > self._pending_fit[key] or scene_name not in self._scenes:
                del self._pending_fit[key]
                continue
            ref = next((item for item in self.items(scene_name) if item.id == item_id), None)
            if ref is None:
                del self._pending_fit[key]
                continue
            width, height = ref.source.dimensions
            if not width or not height:
                continue
            del self._pending_fit[key]
            if width > self.canvas_size[0] or height > self.canvas_size[1]:
                self.fit_to_screen(ref)
            else:
                self.center(ref)

    def serialize(self) -> dict:
        return {
            "sources": self.engine.save_sources(),
            "scene_order": list(self._scenes),
            "current_scene": self._current,
            "transition": {"id": self._transition_id, "duration": self._transition_ms},
        }

    def restore(self, data: dict) -> list[NativeSource]:
        previous_transition = (self._transition_id, self._transition_ms)
        self.clear()
        scenes, sources = self.engine.load_sources(data.get("sources", []))
        try:
            self._scenes = {scene.name: scene for scene in scenes}
            order = [name for name in data.get("scene_order", []) if name in self._scenes]
            order += [name for name in self._scenes if name not in order]
            self._scenes = {name: self._scenes[name] for name in order}

            used = self._used_uuids()
            leftovers = []
            for source in sources:
                if source.uuid in used:
                    self._register(source)
                else:
                    leftovers.append(source)

            self._sync_sources()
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
        except Exception:
            # The C load has succeeded, but building the Python scene model or
            # selecting its program scene failed. Remove the complete newly
            # loaded graph so callers never observe a half-restored collection.
            self._scenes.clear()
            self._sources.clear()
            self._scene_sources.clear()
            self._current = None
            self._selected = None
            self._transition = None
            self._pending_fit.clear()
            self._transition_id, self._transition_ms = previous_transition
            self.engine.clear_sources()
            raise

    def clear(self) -> None:
        self._pending_fit.clear()
        self._selected = None
        self._current = None
        old_scenes = list(self._scenes.values())
        old_sources = list(self._sources.values())
        old_scene_sources = list(self._scene_sources.values())
        transition = self._transition
        self._scenes.clear()
        self._sources.clear()
        self._scene_sources.clear()
        self._transition = None
        self.engine.clear_program()
        self.items_changed.emit()
        self.selection_changed.emit()
        for scene in old_scenes:
            try:
                scene.remove()
            except Exception:
                log.debug("Не удалось удалить сцену", exc_info=True)
        for source in old_sources:
            try:
                source.remove()
            except Exception:
                log.debug("Не удалось удалить источник", exc_info=True)
        for source in old_scene_sources:
            source.release()
        if transition is not None:
            try:
                transition.remove()
            except Exception:
                log.debug("Не удалось удалить переход", exc_info=True)
        self.scenes_changed.emit()

    def shutdown(self) -> None:
        self._pending_fit.clear()
        self._current = None
        self._selected = None
        self.engine.clear_program()
        # The C Engine owns any remaining handles and releases them during
        # shutdown. Keep the Python model from retaining stale wrappers.
        self._scenes.clear()
        self._sources.clear()
        self._scene_sources.clear()
        self._transition = None
