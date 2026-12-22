from pathlib import Path

from pulse.module_discovery import discover_obs_modules


def test_linux_prefers_obs33_core_layout_and_filters_frontend_plugins(tmp_path):
    lib_dir = tmp_path / "usr" / "lib"
    core = lib_dir / "obs-modules" / "core"
    core.mkdir(parents=True)
    for name in ("obs-ffmpeg", "linux-pipewire", "frontend-tools", "libcef"):
        (core / f"{name}.so").touch()

    legacy = lib_dir / "obs-plugins"
    legacy.mkdir()
    (legacy / "legacy-capture.so").touch()

    modules = discover_obs_modules(lib_dir / "libobs.so", system="Linux")

    assert [name for name, _, _ in modules] == ["linux-pipewire", "obs-ffmpeg"]
    assert modules[0][2] == str(
        tmp_path / "usr" / "share" / "obs" / "obs-modules" / "core" / "linux-pipewire"
    )
    assert all("obs-plugins" not in binary for _, binary, _ in modules)


def test_windows_obs33_per_module_layout(tmp_path):
    lib_dir = tmp_path / "OBS" / "bin" / "64bit"
    module_dir = lib_dir / "core" / "obs-ffmpeg"
    module_dir.mkdir(parents=True)
    binary = module_dir / "obs-ffmpeg.dll"
    binary.touch()

    modules = discover_obs_modules(lib_dir / "obs.dll", system="Windows")

    assert modules == [(
        "obs-ffmpeg",
        str(binary),
        str(lib_dir / "core" / "obs-ffmpeg" / "data"),
    )]


def test_macos_plugin_bundle_layout(tmp_path):
    lib_dir = (
        tmp_path / "OBS.app" / "Contents" / "Frameworks"
        / "libobs.framework" / "Versions" / "A"
    )
    bundle = tmp_path / "OBS.app" / "Contents" / "PlugIns" / "mac-capture.plugin"
    binary = bundle / "Contents" / "MacOS" / "mac-capture"
    binary.parent.mkdir(parents=True)
    binary.touch()
    (bundle / "Contents" / "Resources").mkdir()

    modules = discover_obs_modules(lib_dir / "libobs", system="Darwin")

    assert modules == [(
        "mac-capture",
        str(binary),
        str(bundle / "Contents" / "Resources"),
    )]


def test_missing_module_layout_returns_empty_list(tmp_path):
    assert discover_obs_modules(tmp_path / "libobs.so", system="Linux") == []
