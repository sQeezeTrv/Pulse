cmake_minimum_required(VERSION 3.16)
project(PulseCEngineConsumer LANGUAGES C)

find_package(PulseCEngine CONFIG REQUIRED)

add_executable(pulse_cengine_consumer main.c)
target_link_libraries(pulse_cengine_consumer PRIVATE Pulse::pulse_cengine)
