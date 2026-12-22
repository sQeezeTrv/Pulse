#include "pulse_engine.h"

#include <obs.h>

#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct pulse_engine {
    char *locale;
    char *module_config_path;
    pulse_engine_state_t state;
    bool owns_obs_context;
};

/*
 * libobs has a process-global context, not one independent context per
 * pulse_engine_t. All lifecycle calls are therefore serialized by the host.
 * A future ABI revision can add an internal mutex/event dispatcher.
 */

static char *copy_string(const char *value)
{
    size_t length;
    char *copy;

    if (value == NULL)
        return NULL;

    length = strlen(value) + 1;
    copy = malloc(length);
    if (copy != NULL)
        memcpy(copy, value, length);

    return copy;
}

pulse_engine_result_t pulse_engine_create(
    const char *locale,
    const char *module_config_path,
    pulse_engine_t **out_engine)
{
    pulse_engine_t *engine;

    if (out_engine == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    *out_engine = NULL;
    engine = calloc(1, sizeof(*engine));
    if (engine == NULL)
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;

    engine->locale = copy_string(locale != NULL ? locale : "ru-RU");
    engine->module_config_path = copy_string(module_config_path);

    if (engine->locale == NULL ||
        (module_config_path != NULL && engine->module_config_path == NULL)) {
        free(engine->locale);
        free(engine->module_config_path);
        free(engine);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }

    engine->state = PULSE_ENGINE_STATE_CREATED;
    *out_engine = engine;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_start(pulse_engine_t *engine)
{
    if (engine == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    if (engine->state == PULSE_ENGINE_STATE_STARTED)
        return PULSE_ENGINE_OK;

    /*
     * obs_startup() rejects a second global context. Check first so the
     * caller gets a deterministic error and we never claim another host's
     * libobs instance.
     */
    if (obs_initialized())
        return PULSE_ENGINE_ERROR_ALREADY_INITIALIZED;

    if (!obs_startup(engine->locale, engine->module_config_path, NULL))
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;

    engine->owns_obs_context = true;
    engine->state = PULSE_ENGINE_STATE_STARTED;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_shutdown(pulse_engine_t *engine)
{
    if (engine == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    if (engine->state != PULSE_ENGINE_STATE_STARTED)
        return PULSE_ENGINE_OK;

    if (engine->owns_obs_context && obs_initialized())
        obs_shutdown();

    engine->owns_obs_context = false;
    engine->state = PULSE_ENGINE_STATE_STOPPED;
    return PULSE_ENGINE_OK;
}

void pulse_engine_destroy(pulse_engine_t *engine)
{
    if (engine == NULL)
        return;

    (void)pulse_engine_shutdown(engine);
    free(engine->locale);
    free(engine->module_config_path);
    free(engine);
}

pulse_engine_state_t pulse_engine_get_state(const pulse_engine_t *engine)
{
    if (engine == NULL)
        return PULSE_ENGINE_STATE_STOPPED;

    return engine->state;
}

unsigned int pulse_engine_get_abi_version(void)
{
    return PULSE_ENGINE_ABI_VERSION;
}

pulse_engine_result_t pulse_engine_get_obs_version(
    const pulse_engine_t *engine,
    char *buffer,
    size_t capacity)
{
    const char *version;
    size_t required;

    if (engine == NULL || buffer == NULL || capacity == 0)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    if (engine->state != PULSE_ENGINE_STATE_STARTED)
        return PULSE_ENGINE_ERROR_NOT_STARTED;

    version = obs_get_version_string();
    if (version == NULL)
        version = "unknown";

    required = strlen(version) + 1;
    if (capacity < required)
        return PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL;

    memcpy(buffer, version, required);
    return PULSE_ENGINE_OK;
}

const char *pulse_engine_result_string(pulse_engine_result_t result)
{
    switch (result) {
    case PULSE_ENGINE_OK:
        return "success";
    case PULSE_ENGINE_ERROR_INVALID_ARGUMENT:
        return "invalid argument";
    case PULSE_ENGINE_ERROR_OUT_OF_MEMORY:
        return "out of memory";
    case PULSE_ENGINE_ERROR_ALREADY_INITIALIZED:
        return "libobs is already initialized by another owner";
    case PULSE_ENGINE_ERROR_STARTUP_FAILED:
        return "libobs startup failed";
    case PULSE_ENGINE_ERROR_NOT_STARTED:
        return "engine is not started";
    case PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL:
        return "output buffer is too small";
    default:
        return "unknown error";
    }
}
