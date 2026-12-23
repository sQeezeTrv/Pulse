"""Мелкие помощники для работы с libobs-объектами."""

from __future__ import annotations

import json
from typing import Any

def _legacy_bindings():
    """Импортировать pylibobs только при фактическом вызове legacy-помощника."""
    from pylibobs import OBSData, Source
    from pylibobs._ffi import ffi, get_lib
    return OBSData, Source, ffi, get_lib


def name_taken(name: str, engine=None) -> bool:
    """Есть ли в libobs источник с таким именем, через активный backend."""
    if engine is not None:
        return bool(engine.source_name_exists(name))
    _, _, ffi, get_lib = _legacy_bindings()
    lib = get_lib()
    ptr = lib.obs_get_source_by_name(name.encode())
    if ptr == ffi.NULL:
        return False
    lib.obs_source_release(ptr)
    return True


def unique_name(
    base: str, extra: set[str] | None = None, *, engine=None
) -> str:
    base = base.strip() or "Без названия"
    taken = extra or set()
    if not name_taken(base, engine=engine) and base not in taken:
        return base
    index = 2
    while True:
        candidate = f"{base} {index}"
        if not name_taken(candidate, engine=engine) and candidate not in taken:
            return candidate
        index += 1


def adopt_borrowed(source: Source) -> Source:
    """Взять сильную ссылку на заимствованный Source (например, item.source)."""
    _, Source, ffi, get_lib = _legacy_bindings()
    ptr = get_lib().obs_source_get_ref(source._ptr)
    if ptr == ffi.NULL:
        raise RuntimeError("Источник уже уничтожается")
    return Source(ptr, owned=True)


def drop_ref(source: Source) -> None:
    """Отпустить ссылку БЕЗ obs_source_remove (в отличие от Source.release())."""
    _, _, ffi, get_lib = _legacy_bindings()
    if source._ptr != ffi.NULL:
        get_lib().obs_source_release(source._ptr)
    source._ptr = ffi.NULL
    source._owned = False


def list_filters(source: Source) -> list[Source]:
    """Фильтры источника в порядке применения. Ссылки сильные: после использования
    их нужно отпустить через release_refs(), иначе утечка."""
    _, Source, ffi, get_lib = _legacy_bindings()
    lib = get_lib()
    result: list[Source] = []

    @ffi.callback("void(obs_source_t *, obs_source_t *, void *)")
    def on_filter(_parent, child, _param):
        if child != ffi.NULL:
            ref = lib.obs_source_get_ref(child)
            if ref != ffi.NULL:
                result.append(Source(ref, owned=True))

    lib.obs_source_enum_filters(source._ptr, on_filter, ffi.NULL)
    return result


def release_refs(sources: list[Source]) -> None:
    """Отпустить ссылки, полученные от list_filters() (без obs_source_remove)."""
    for item in sources:
        drop_ref(item)
    sources.clear()


def dispose_source(source: Source) -> None:
    """Пометить источник удалённым и отпустить его владеющую ссылку."""
    native_remove = getattr(source, "remove", None)
    if callable(native_remove):
        native_remove()
    else:
        source.release()


def read_settings(source: Source) -> dict[str, Any]:
    """Настройки источника (пользовательские значения) как словарь."""
    data = source.get_settings()
    try:
        return json.loads(data.to_json())
    except ValueError:
        return {}


def settings_snapshot(source: Source) -> str:
    return source.get_settings().to_json()


def restore_settings(source: Source, snapshot: str) -> None:
    OBSData, _, _, _ = _legacy_bindings()
    source.update(OBSData.from_json(snapshot))
