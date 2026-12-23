#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUILD_DIR="${ROOT}/build/cengine"

cmake -S "${ROOT}/pulse/cengine" -B "${BUILD_DIR}" -DCMAKE_BUILD_TYPE=Debug
cmake --build "${BUILD_DIR}" --parallel
ctest --test-dir "${BUILD_DIR}" --output-on-failure

# The Python package build must compile the callback bridge; do not silently
# accept pytest.importorskip() as evidence that native preview is available.
(
    cd "${ROOT}"
    python -c "from pulse._preview_bridge import PreviewBridge; print(PreviewBridge)"
    python -m pytest -q tests/test_preview_bridge.py
)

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
