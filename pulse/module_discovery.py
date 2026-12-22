"""Platform-aware discovery of libobs plugin binaries for the native C engine.

The function returns (name, binary_path, data_path) tuples accepted by
pulse_engine_load_modules(). It deliberately discovers files only; loading
and libobs lifecycle remain the C engine's responsibility.
"""

from __future__ import annotations

import os
import platform
import sysconfig
from pathlib import Path

QT_FRONTEND_MODULES = frozenset({
    "frontend-tools",
    "decklink-output-ui",
    "decklink-captions",
    "aja-output-ui",
    "obs-websocket",
})


def _linux_layouts(lib_dir: Path) -> list[tuple[str, Path, str]]:
    multiarch = sysconfig.get_config_var("MULTIARCH") or ""
    lib_subdirs = [f"lib/{multiarch}", "lib"] if multiarch else ["lib"]
    layouts: list[tuple[str, Path, str]] = []

    # Prefer paths adjacent to the actual libobs library, then standard
    # distribution prefixes. This covers /usr/lib, multiarch Debian paths,
    # and /usr/local installations without assuming one package layout.
    if lib_dir.name in {"lib", "lib64"}:
        install_prefix = lib_dir.parent
    elif lib_dir.parent.name in {"lib", "lib64"}:
        install_prefix = lib_dir.parent.parent
    else:
        install_prefix = lib_dir.parent

    layouts.extend([
        ("flat", lib_dir / "obs-modules" / "core",
         str(install_prefix / "share" / "obs" / "obs-modules" / "core" / "%module%")),
        ("flat", lib_dir / "obs-plugins",
         str(install_prefix / "share" / "obs" / "obs-plugins" / "%module%")),
    ])

    for prefix in (Path("/usr/local"), Path("/usr")):
        for lib_subdir in lib_subdirs:
            directory = prefix / lib_subdir
            layouts.extend([
                ("flat", directory / "obs-modules" / "core",
                 str(prefix / "share" / "obs" / "obs-modules" / "core" / "%module%")),
                ("flat", directory / "obs-plugins",
                 str(prefix / "share" / "obs" / "obs-plugins" / "%module%")),
            ])

    # Preserve order while removing duplicate directory entries.
    unique: list[tuple[str, Path, str]] = []
    seen: set[Path] = set()
    for kind, base, data in layouts:
        normalized = base.resolve()
        if normalized not in seen:
            seen.add(normalized)
            unique.append((kind, base, data))
    return unique


def _module_layouts(lib_dir: Path, system: str) -> list[tuple[str, Path, str]]:
    if system == "Windows":
        install_root = lib_dir.parent.parent
        return [
            ("per_dir", lib_dir / "core", str(lib_dir / "core" / "%module%" / "data")),
            ("flat", lib_dir / "obs-plugins", str(lib_dir / "data" / "obs-plugins" / "%module%")),
            ("per_dir", install_root / "core", str(install_root / "core" / "%module%" / "data")),
            ("flat", install_root / "obs-plugins" / "64bit",
             str(install_root / "data" / "obs-plugins" / "%module%")),
        ]

    if system == "Darwin":
        contents_dir = next(
            (parent.parent for parent in (lib_dir, *lib_dir.parents) if parent.name == "Frameworks"),
            None,
        )
        plugin_dirs = [contents_dir / "PlugIns"] if contents_dir is not None else []
        plugin_dirs.extend([
            lib_dir / "PlugIns",
            Path("/Applications/OBS.app/Contents/PlugIns"),
        ])
        layouts = [("macos", directory, "") for directory in plugin_dirs]
        layouts.append(("flat", lib_dir / "obs-plugins",
                        str(lib_dir / "data" / "obs-plugins" / "%module%")))
        return layouts

    return _linux_layouts(lib_dir)


def _scan_layout(
    kind: str,
    base: Path,
    data_template: str,
    suffix: str,
) -> list[tuple[str, str, str]]:
    if not base.is_dir():
        return []

    found: list[tuple[str, str, str]] = []
    if kind == "flat":
        for binary in sorted(base.glob(f"*{suffix}")):
            name = binary.name[:-len(suffix)]
            # OBS directories may also contain helper/dependency libraries.
            if name.startswith("lib") or name in QT_FRONTEND_MODULES:
                continue
            data_path = data_template.replace("%module%", name)
            found.append((name, str(binary), data_path))
    elif kind == "per_dir":
        for module_dir in sorted(path for path in base.iterdir() if path.is_dir()):
            name = module_dir.name
            binary = module_dir / f"{name}{suffix}"
            if binary.is_file() and name not in QT_FRONTEND_MODULES:
                data_path = data_template.replace("%module%", name)
                found.append((name, str(binary), data_path))
    elif kind == "macos":
        for bundle in sorted(base.glob("*.plugin")):
            name = bundle.name[:-len(".plugin")]
            binary = bundle / "Contents" / "MacOS" / name
            if binary.is_file() and name not in QT_FRONTEND_MODULES:
                found.append((name, str(binary), str(bundle / "Contents" / "Resources")))
    return found


def discover_obs_modules(
    libobs_path: str | os.PathLike[str] | None = None,
    *,
    system: str | None = None,
) -> list[tuple[str, str, str]]:
    """Return plugin modules as (name, binary_path, data_path).

    The first existing layout containing modules wins. This avoids mixing
    plugins from different OBS installations or ABI versions. Qt frontend
    plugins are excluded because Pulse does not create OBS's Qt frontend.
    """
    resolved_system = system or platform.system()
    if libobs_path is None:
        libobs_path = os.environ.get("LIBOBS_PATH")
    if not libobs_path:
        raise RuntimeError("LIBOBS_PATH is not set; locate libobs before discovering its modules.")

    lib_dir = Path(libobs_path).expanduser().resolve().parent
    suffix = {"Windows": ".dll", "Darwin": ".dylib"}.get(resolved_system, ".so")

    for kind, base, data_template in _module_layouts(lib_dir, resolved_system):
        modules = _scan_layout(kind, base, data_template, suffix)
        if modules:
            return modules
    return []
