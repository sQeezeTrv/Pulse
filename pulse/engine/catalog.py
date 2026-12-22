"""Каталог типов источников и фильтров, доступных в установленном libobs."""

from __future__ import annotations

import re
from dataclasses import dataclass


def _legacy_bindings():
    """Load pylibobs only when a legacy catalog query is actually requested."""
    from pylibobs import (
        enum_filter_types,
        enum_input_types2,
        enum_transition_types,
        get_source_display_name,
    )
    from pylibobs._ffi import get_lib
    return enum_filter_types, enum_input_types2, enum_transition_types, get_source_display_name, get_lib


# obs_source_info.output_flags
FLAG_VIDEO = 1 << 0
FLAG_AUDIO = 1 << 1
FLAG_ASYNC = 1 << 2
FLAG_DEPRECATED = 1 << 8
FLAG_CAP_DISABLED = 1 << 10

CATEGORY_CAPTURE = "capture"
CATEGORY_AUDIO = "audio"
CATEGORY_OTHER = "other"
CATEGORY_TITLES = {
    CATEGORY_CAPTURE: "Захват",
    CATEGORY_AUDIO: "Звук",
    CATEGORY_OTHER: "Медиа и оформление",
}

_HIDDEN_TYPES = {"audio_line", "scene", "group"}
_VERSION_RE = re.compile(r"_v(\d+)$")

# (подстрока идентификатора, иконка Material Design Icons)
_ICON_RULES = (
    ("pulse_input", "mdi6.microphone"),
    ("alsa_input", "mdi6.microphone"),
    ("coreaudio_input", "mdi6.microphone"),
    ("pulse_output", "mdi6.volume-high"),
    ("jack", "mdi6.volume-high"),
    ("audio", "mdi6.volume-high"),
    ("window", "mdi6.application-outline"),
    ("xcomposite", "mdi6.application-outline"),
    ("camera", "mdi6.webcam"),
    ("v4l2", "mdi6.webcam"),
    ("dshow", "mdi6.webcam"),
    ("game", "mdi6.controller"),
    ("desktop", "mdi6.monitor"),
    ("screen", "mdi6.monitor"),
    ("monitor", "mdi6.monitor"),
    ("xshm", "mdi6.monitor"),
    ("slideshow", "mdi6.image-multiple"),
    ("image", "mdi6.image"),
    ("color", "mdi6.palette"),
    ("text", "mdi6.format-text"),
    ("ffmpeg_source", "mdi6.play-box-outline"),
    ("vlc", "mdi6.play-box-outline"),
    ("browser", "mdi6.web"),
    ("scene", "mdi6.layers-outline"),
)
DEFAULT_ICON = "mdi6.shape-outline"


@dataclass(frozen=True)
class SourceType:
    id: str
    name: str
    category: str
    icon: str
    has_video: bool
    has_audio: bool


def icon_for(type_id: str) -> str:
    lowered = type_id.lower()
    for needle, icon in _ICON_RULES:
        if needle in lowered:
            return icon
    return DEFAULT_ICON


def output_flags(type_id: str, engine=None) -> int:
    """Return source output flags, using the native engine when supplied."""
    if engine is not None:
        for category in ("input", "filter", "transition"):
            for item in engine.catalog(category):
                if item["id"] == type_id:
                    return int(item["flags"])
        return 0
    *_, get_lib = _legacy_bindings()
    return int(get_lib().obs_get_source_output_flags(type_id.encode()))


def _version(type_id: str) -> int:
    match = _VERSION_RE.search(type_id)
    return int(match.group(1)) if match else 1


def list_input_types(engine=None) -> list[SourceType]:
    """Все доступные типы источников без устаревших и дубликатов версий."""
    if engine is not None:
        entries = engine.input_types()
        get_name = lambda item: item["name"]
        get_id = lambda item: item["id"]
        get_base = lambda item: item["unversioned_id"]
        get_flags = lambda item: int(item["flags"])
    else:
        _, enum_input_types2, _, get_source_display_name, _ = _legacy_bindings()
        entries = enum_input_types2()
        get_name = lambda item: get_source_display_name(item.id) or item.id
        get_id = lambda item: item.id
        get_base = lambda item: item.unversioned_id
        get_flags = lambda item: output_flags(item.id)

    best: dict[str, object] = {}
    for item in entries:
        type_id = get_id(item)
        base_id = get_base(item)
        if base_id in _HIDDEN_TYPES or type_id in _HIDDEN_TYPES:
            continue
        current = best.get(base_id)
        if current is None or _version(type_id) > _version(get_id(current)):
            best[base_id] = item

    result: list[SourceType] = []
    for item in best.values():
        type_id = get_id(item)
        flags = get_flags(item) if engine is not None else get_flags(item)
        if flags & (FLAG_DEPRECATED | FLAG_CAP_DISABLED):
            continue
        has_video = bool(flags & FLAG_VIDEO)
        has_audio = bool(flags & FLAG_AUDIO)
        lowered = type_id.lower()
        if has_audio and not has_video:
            category = CATEGORY_AUDIO
        elif lowered.startswith(("ffmpeg_source", "vlc_source")):
            category = CATEGORY_OTHER
        elif (flags & FLAG_ASYNC) or any(
            key in lowered for key in ("capture", "camera", "v4l2", "xshm", "xcomposite", "dshow")
        ):
            category = CATEGORY_CAPTURE
        else:
            category = CATEGORY_OTHER
        result.append(
            SourceType(
                id=type_id,
                name=get_name(item) or type_id,
                category=category,
                icon=icon_for(type_id),
                has_video=has_video,
                has_audio=has_audio,
            )
        )
    order = {CATEGORY_CAPTURE: 0, CATEGORY_AUDIO: 1, CATEGORY_OTHER: 2}
    result.sort(key=lambda t: (order[t.category], t.name.lower()))
    return result


def list_filter_types(audio: bool | None = None, engine=None) -> list[tuple[str, str]]:
    """Фильтры (id, имя); engine включает перечисление через нативный API."""
    if engine is not None:
        entries = engine.catalog("filter")
        result = []
        for item in entries:
            type_id, name, flags = item["id"], item["name"], int(item["flags"])
            if flags & (FLAG_DEPRECATED | FLAG_CAP_DISABLED):
                continue
            if audio is True and not flags & FLAG_AUDIO:
                continue
            if audio is False and not flags & FLAG_VIDEO:
                continue
            result.append((type_id, name))
    else:
        enum_filter_types, _, _, get_source_display_name, _ = _legacy_bindings()
        result = []
        for type_id in enum_filter_types():
            flags = output_flags(type_id)
            if flags & (FLAG_DEPRECATED | FLAG_CAP_DISABLED):
                continue
            if audio is True and not flags & FLAG_AUDIO:
                continue
            if audio is False and not flags & FLAG_VIDEO:
                continue
            result.append((type_id, get_source_display_name(type_id) or type_id))
    # оставляем только последнюю версию каждого фильтра
    latest: dict[str, tuple[str, str]] = {}
    for type_id, name in result:
        base = _VERSION_RE.sub("", type_id)
        if base not in latest or _version(type_id) > _version(latest[base][0]):
            latest[base] = (type_id, name)
    return sorted(latest.values(), key=lambda pair: pair[1].lower())


def list_transition_types(engine=None) -> list[tuple[str, str]]:
    """Переходы через native catalog либо legacy bindings."""
    if engine is not None:
        return [(item["id"], item["name"]) for item in engine.catalog("transition")]
    _, _, enum_transition_types, get_source_display_name, _ = _legacy_bindings()
    return [
        (type_id, get_source_display_name(type_id) or type_id)
        for type_id in enum_transition_types()
    ]


def source_has_audio(flags: int) -> bool:
    return bool(flags & FLAG_AUDIO)


def source_has_video(flags: int) -> bool:
    return bool(flags & FLAG_VIDEO)
