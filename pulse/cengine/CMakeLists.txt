cmake_minimum_required(VERSION 3.16)

project(PulseCEngine
    VERSION 0.1.0
    DESCRIPTION "Native C engine for Pulse, backed by libobs"
    LANGUAGES C
)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)

include(FetchContent)

find_package(PkgConfig REQUIRED)
pkg_check_modules(LIBOBS REQUIRED IMPORTED_TARGET libobs)

include(CheckSymbolExists)
set(CMAKE_REQUIRED_INCLUDES ${LIBOBS_INCLUDE_DIR} ${LIBOBS_INCLUDE_DIRS})
set(CMAKE_REQUIRED_LIBRARIES PkgConfig::LIBOBS)
check_symbol_exists(
    obs_sceneitem_get_bounds_crop "obs.h"
    PULSE_HAVE_OBS_SCENEITEM_BOUNDS_CROP_GET
)
check_symbol_exists(
    obs_sceneitem_set_bounds_crop "obs.h"
    PULSE_HAVE_OBS_SCENEITEM_BOUNDS_CROP_SET
)
check_symbol_exists(
    obs_source_get_monitoring_enabled "obs.h"
    PULSE_HAVE_OBS_SOURCE_MONITORING_ENABLED
)
unset(CMAKE_REQUIRED_INCLUDES)
unset(CMAKE_REQUIRED_LIBRARIES)

# Some libobs pkg-config files omit the nested include directory even though
# the public headers are installed under <prefix>/include/obs.
find_path(LIBOBS_INCLUDE_DIR
    NAMES obs.h
    PATH_SUFFIXES obs
    REQUIRED
)

# libobs exposes sse-intrin.h, which includes SIMDe headers on non-MSVC
# platforms. Some distro packages do not declare this header-only build
# dependency through libobs.pc, so discover it and fetch a pinned fallback.
find_path(SIMDE_INCLUDE_DIR
    NAMES simde/x86/sse2.h
)

if(NOT SIMDE_INCLUDE_DIR)
    message(STATUS "SIMDe headers not found; fetching SIMDe v0.8.2")
    FetchContent_Declare(
        simde
        GIT_REPOSITORY https://github.com/simd-everywhere/simde.git
        GIT_TAG v0.8.2
        GIT_SHALLOW TRUE
    )
    FetchContent_MakeAvailable(simde)
    set(SIMDE_INCLUDE_DIR "${simde_SOURCE_DIR}")
endif()

add_library(pulse_cengine SHARED
    src/engine.c
    src/engine_internal.c
    src/catalog.c
    src/serialization.c
    src/output.c
    src/audio.c
    src/properties.c
    src/scene.c
)

target_compile_definitions(pulse_cengine PRIVATE PULSE_ENGINE_BUILD)

if(PULSE_HAVE_OBS_SCENEITEM_BOUNDS_CROP_GET AND PULSE_HAVE_OBS_SCENEITEM_BOUNDS_CROP_SET)
    target_compile_definitions(pulse_cengine PRIVATE PULSE_HAVE_OBS_SCENEITEM_BOUNDS_CROP)
endif()
if(PULSE_HAVE_OBS_SOURCE_MONITORING_ENABLED)
    target_compile_definitions(pulse_cengine PRIVATE PULSE_HAVE_OBS_SOURCE_MONITORING_ENABLED)
endif()
set_target_properties(pulse_cengine PROPERTIES
    C_VISIBILITY_PRESET hidden
    VISIBILITY_INLINES_HIDDEN YES
)

target_include_directories(pulse_cengine
    PUBLIC
        $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
        $<INSTALL_INTERFACE:include>
)

# Third-party headers are system includes: keep strict diagnostics for Pulse
# code without promoting upstream extension warnings to build failures.
target_include_directories(pulse_cengine SYSTEM PRIVATE
    ${LIBOBS_INCLUDE_DIR}
    ${SIMDE_INCLUDE_DIR}
)

target_link_libraries(pulse_cengine
    PRIVATE
        PkgConfig::LIBOBS
)

if(CMAKE_C_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(pulse_cengine PRIVATE -Wall -Wextra -Wpedantic -Werror)
endif()

add_executable(pulse_cengine_smoke
    src/smoke.c
)

target_link_libraries(pulse_cengine_smoke
    PRIVATE
        pulse_cengine
)

enable_testing()
add_test(NAME cengine_lifecycle_smoke COMMAND pulse_cengine_smoke)

include(GNUInstallDirs)
include(CMakePackageConfigHelpers)

install(TARGETS pulse_cengine
    EXPORT PulseCEngineTargets
    LIBRARY DESTINATION ${CMAKE_INSTALL_LIBDIR}
    RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR}
    ARCHIVE DESTINATION ${CMAKE_INSTALL_LIBDIR}
)

install(FILES include/pulse_engine.h
    DESTINATION ${CMAKE_INSTALL_INCLUDEDIR}/pulse
)

set(PULSE_CENGINE_INSTALL_CMAKEDIR
    "${CMAKE_INSTALL_LIBDIR}/cmake/PulseCEngine"
)

configure_package_config_file(
    cmake/PulseCEngineConfig.cmake.in
    "${CMAKE_CURRENT_BINARY_DIR}/PulseCEngineConfig.cmake"
    INSTALL_DESTINATION "${PULSE_CENGINE_INSTALL_CMAKEDIR}"
)

write_basic_package_version_file(
    "${CMAKE_CURRENT_BINARY_DIR}/PulseCEngineConfigVersion.cmake"
    VERSION "${PROJECT_VERSION}"
    COMPATIBILITY SameMajorVersion
)

install(EXPORT PulseCEngineTargets
    FILE PulseCEngineTargets.cmake
    NAMESPACE Pulse::
    DESTINATION "${PULSE_CENGINE_INSTALL_CMAKEDIR}"
)

install(FILES
    "${CMAKE_CURRENT_BINARY_DIR}/PulseCEngineConfig.cmake"
    "${CMAKE_CURRENT_BINARY_DIR}/PulseCEngineConfigVersion.cmake"
    DESTINATION "${PULSE_CENGINE_INSTALL_CMAKEDIR}"
)
