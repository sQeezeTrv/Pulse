#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUILD_DIR="${ROOT}/build/cengine"

cmake -S "${ROOT}/pulse/cengine" -B "${BUILD_DIR}" -DCMAKE_BUILD_TYPE=Debug
cmake --build "${BUILD_DIR}" --parallel

# The C smoke test explicitly uses X11/EGL. Use Xvfb on Wayland-only or
# headless hosts so this test does not accidentally select the desktop backend.
if [[ -n "${DISPLAY:-}" ]]; then
    ctest --test-dir "${BUILD_DIR}" --output-on-failure
elif command -v xvfb-run >/dev/null 2>&1; then
    xvfb-run -a env -u WAYLAND_DISPLAY XDG_SESSION_TYPE=x11 \
        LIBGL_ALWAYS_SOFTWARE=1 \
        ctest --test-dir "${BUILD_DIR}" --output-on-failure
else
    echo "C Engine smoke test needs DISPLAY or xvfb-run (X11/EGL)." >&2
    exit 1
fi

# The Python package build must compile the callback bridge; do not silently
# accept pytest.importorskip() as evidence that native preview is available.
(
    cd "${ROOT}"
    python setup.py build_ext --inplace
    python -c "from pulse._preview_bridge import PreviewBridge; print(PreviewBridge)"
    python -m pytest -q tests/test_preview_bridge.py
)

# Exercise the complete native runtime against the host's real libobs and
# OBS modules. On a desktop this uses the current display (including Wayland);
# on headless hosts it falls back to Xvfb/X11.
run_real_libobs_smoke() {
    (
        cd "${ROOT}"
        PULSE_RUN_REAL_LIBOBS_TEST=1 \
            PULSE_ENGINE_BACKEND=native \
            PULSE_CENGINE_PATH="${BUILD_DIR}/libpulse_cengine.so" \
            python -m pytest -q tests/test_native_runtime_real_libobs.py
    )
}
if [[ -n "${DISPLAY:-}" || -n "${WAYLAND_DISPLAY:-}" ]]; then
    run_real_libobs_smoke
elif command -v xvfb-run >/dev/null 2>&1; then
    (
        cd "${ROOT}"
        xvfb-run -a env -u WAYLAND_DISPLAY XDG_SESSION_TYPE=x11 \
            LIBGL_ALWAYS_SOFTWARE=1 \
            PULSE_RUN_REAL_LIBOBS_TEST=1 \
            PULSE_ENGINE_BACKEND=native \
            PULSE_CENGINE_PATH="${BUILD_DIR}/libpulse_cengine.so" \
            python -m pytest -q tests/test_native_runtime_real_libobs.py
    )
else
    echo "Skipping real libobs runtime smoke test: no display or xvfb-run."
fi

# Verify that an independent CMake project can consume the installed package.
PACKAGE_PREFIX="${ROOT}/build/cengine-package"
CONSUMER_BUILD="${ROOT}/build/cengine-consumer"
cmake --install "${BUILD_DIR}" --prefix "${PACKAGE_PREFIX}"
cmake -S "${ROOT}/tests/cmake_consumer" -B "${CONSUMER_BUILD}" \
    -DCMAKE_PREFIX_PATH="${PACKAGE_PREFIX}"
cmake --build "${CONSUMER_BUILD}" --parallel

if python -c "import pylibobs" >/dev/null 2>&1; then
    (cd "${ROOT}" && python -m pytest -q)
else
    echo "pylibobs is absent; running native-backend regression tests only."
    (
        cd "${ROOT}"
        PULSE_ENGINE_BACKEND=native \
            PULSE_CENGINE_PATH="${BUILD_DIR}/libpulse_cengine.so" \
            python -m pytest -q \
                tests/test_native_runtime_isolation.py \
                tests/test_studio_collection_validation.py
    )
fi
