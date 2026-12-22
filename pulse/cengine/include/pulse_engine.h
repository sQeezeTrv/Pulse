#ifndef PULSE_ENGINE_H
#define PULSE_ENGINE_H

#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PULSE_ENGINE_ABI_VERSION 1u

typedef struct pulse_engine pulse_engine_t;

typedef enum pulse_engine_result {
    PULSE_ENGINE_OK = 0,
    PULSE_ENGINE_ERROR_INVALID_ARGUMENT = 1,
    PULSE_ENGINE_ERROR_OUT_OF_MEMORY = 2,
    PULSE_ENGINE_ERROR_ALREADY_INITIALIZED = 3,
    PULSE_ENGINE_ERROR_STARTUP_FAILED = 4,
    PULSE_ENGINE_ERROR_NOT_STARTED = 5,
    PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL = 6
} pulse_engine_result_t;

typedef enum pulse_engine_state {
    PULSE_ENGINE_STATE_CREATED = 0,
    PULSE_ENGINE_STATE_STARTED = 1,
    PULSE_ENGINE_STATE_STOPPED = 2
} pulse_engine_state_t;

/*
 * Creates a Pulse engine handle. This does not initialize libobs.
 * A NULL locale selects "ru-RU". module_config_path may be NULL.
 */
pulse_engine_result_t pulse_engine_create(
    const char *locale,
    const char *module_config_path,
    pulse_engine_t **out_engine
);

/* Initializes the process-global libobs context. Calls must be serialized. */
pulse_engine_result_t pulse_engine_start(pulse_engine_t *engine);

/* Shuts down libobs if this handle successfully started it. */
pulse_engine_result_t pulse_engine_shutdown(pulse_engine_t *engine);

/* Safe to call after start; performs shutdown before freeing the handle. */
void pulse_engine_destroy(pulse_engine_t *engine);

pulse_engine_state_t pulse_engine_get_state(const pulse_engine_t *engine);
unsigned int pulse_engine_get_abi_version(void);

/*
 * Copies the current libobs version string into caller-owned storage.
 * Returns BUFFER_TOO_SMALL when capacity is insufficient.
 */
pulse_engine_result_t pulse_engine_get_obs_version(
    const pulse_engine_t *engine,
    char *buffer,
    size_t capacity
);

const char *pulse_engine_result_string(pulse_engine_result_t result);

#ifdef __cplusplus
}
#endif

#endif
