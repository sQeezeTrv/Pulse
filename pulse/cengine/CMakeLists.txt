cmake_minimum_required(VERSION 3.16)

project(PulseCEngine
    VERSION 0.1.0
    DESCRIPTION "Native C engine for Pulse, backed by libobs"
    LANGUAGES C
)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)

find_package(PkgConfig REQUIRED)
pkg_check_modules(LIBOBS REQUIRED IMPORTED_TARGET libobs)

add_library(pulse_cengine SHARED
    src/engine.c
)

target_compile_definitions(pulse_cengine PRIVATE PULSE_ENGINE_BUILD)

target_include_directories(pulse_cengine
    PUBLIC
        $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
        $<INSTALL_INTERFACE:include>
)

target_link_libraries(pulse_cengine
    PRIVATE
        PkgConfig::LIBOBS
)

if(CMAKE_C_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(pulse_cengine PRIVATE -Wall -Wextra -Wpedantic)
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
