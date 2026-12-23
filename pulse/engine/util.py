"""Мелкие помощники для работы с libobs-объектами."""

from __future__ import annotations


def name_taken(name: str, engine) -> bool:
    """Проверить имя через активный C Engine."""
    return bool(engine.source_name_exists(name))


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


def dispose_source(source: Source) -> None:
    """Пометить источник удалённым и отпустить его владеющую ссылку."""
    native_remove = getattr(source, "remove", None)
    if callable(native_remove):
        native_remove()
    else:
        source.release()
