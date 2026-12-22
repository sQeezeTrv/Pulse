#include "pulse_engine.h"

#include <obs.h>
#if defined(__linux__) || defined(__FreeBSD__) || defined(__OpenBSD__)
#include <obs-nix-platform.h>
#endif

#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct pulse_engine {
    char *locale;
    char *module_config_path;
    char *graphics_module;
    pulse_engine_state_t state;
    bool owns_obs_context;
    bool media_configured;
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

static bool valid_media_config(const pulse_engine_media_config_t *config)
{
    if (config == NULL || config->struct_size < sizeof(*config))
        return false;

    if (config->graphics_module == NULL || config->graphics_module[0] == '\0')
        return false;

    /* NV12 requires even dimensions; reject invalid values before libobs. */
    if (config->base_width < 2 || config->base_height < 2 ||
        config->output_width < 2 || config->output_height < 2 ||
        (config->base_width & 1u) != 0 || (config->base_height & 1u) != 0 ||
        (config->output_width & 1u) != 0 || (config->output_height & 1u) != 0)
        return false;

    if (config->fps_num == 0 || config->fps_den == 0 || config->sample_rate == 0)
        return false;

    if (config->scale_type < PULSE_ENGINE_SCALE_DISABLE ||
        config->scale_type > PULSE_ENGINE_SCALE_AREA)
        return false;

    if (config->speakers != PULSE_ENGINE_SPEAKERS_MONO &&
        config->speakers != PULSE_ENGINE_SPEAKERS_STEREO)
        return false;

    if (config->nix_platform < PULSE_ENGINE_NIX_PLATFORM_UNCHANGED ||
        config->nix_platform > PULSE_ENGINE_NIX_PLATFORM_WAYLAND)
        return false;

#if !defined(__linux__) && !defined(__FreeBSD__) && !defined(__OpenBSD__)
    if (config->nix_platform != PULSE_ENGINE_NIX_PLATFORM_UNCHANGED)
        return false;
#endif

    return true;
}

pulse_engine_result_t pulse_engine_configure_media(
    pulse_engine_t *engine,
    const pulse_engine_media_config_t *config)
{
    struct obs_video_info video_info = {0};
    struct obs_audio_info audio_info = {0};
    int video_result;

    if (engine == NULL || config == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->owns_obs_context)
        return PULSE_ENGINE_ERROR_NOT_STARTED;

    if (engine->media_configured)
        return PULSE_ENGINE_ERROR_INVALID_STATE;

    if (!valid_media_config(config))
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    engine->graphics_module = copy_string(config->graphics_module);
    if (engine->graphics_module == NULL)
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;

#if defined(__linux__) || defined(__FreeBSD__) || defined(__OpenBSD__)
    if (config->nix_platform != PULSE_ENGINE_NIX_PLATFORM_UNCHANGED)
        obs_set_nix_platform((enum obs_nix_platform_type)config->nix_platform);
#endif

    /*
     * Keep graphics_module owned by the engine: libobs retains the pointer
     * from obs_video_info until its video subsystem has been shut down.
     */
    video_info.graphics_module = engine->graphics_module;
    video_info.fps_num = config->fps_num;
    video_info.fps_den = config->fps_den;
    video_info.base_width = config->base_width;
    video_info.base_height = config->base_height;
    video_info.output_width = config->output_width;
    video_info.output_height = config->output_height;
    video_info.output_format = VIDEO_FORMAT_NV12;
    video_info.gpu_conversion = true;
    video_info.scale_type = (enum obs_scale_type)config->scale_type;

    video_result = obs_reset_video(&video_info);
    if (video_result != OBS_VIDEO_SUCCESS) {
        (void)pulse_engine_shutdown(engine);
        return PULSE_ENGINE_ERROR_VIDEO_INIT_FAILED;
    }

    audio_info.samples_per_sec = config->sample_rate;
    audio_info.speakers = config->speakers == PULSE_ENGINE_SPEAKERS_MONO
        ? SPEAKERS_MONO
        : SPEAKERS_STEREO;

    if (!obs_reset_audio(&audio_info)) {
        (void)pulse_engine_shutdown(engine);
        return PULSE_ENGINE_ERROR_AUDIO_INIT_FAILED;
    }

    engine->media_configured = true;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_shutdown(pulse_engine_t *engine)
{
    if (engine == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    if (engine->state != PULSE_ENGINE_STATE_STARTED) {
        free(engine->graphics_module);
        engine->graphics_module = NULL;
        engine->media_configured = false;
        return PULSE_ENGINE_OK;
    }

    if (engine->owns_obs_context && obs_initialized())
        obs_shutdown();

    engine->owns_obs_context = false;
    engine->media_configured = false;
    free(engine->graphics_module);
    engine->graphics_module = NULL;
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
    case PULSE_ENGINE_ERROR_VIDEO_INIT_FAILED:
        return "libobs video initialization failed";
    case PULSE_ENGINE_ERROR_AUDIO_INIT_FAILED:
        return "libobs audio initialization failed";
    case PULSE_ENGINE_ERROR_INVALID_STATE:
        return "operation is invalid in the current engine state";
    default:
        return "unknown error";
    }
}
