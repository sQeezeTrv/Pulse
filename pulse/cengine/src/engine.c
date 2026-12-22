#include "engine_internal.h"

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
    engine->media_configured = false;
    engine->modules_loaded = false;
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

pulse_engine_result_t pulse_engine_reset_video(
    pulse_engine_t *engine, const pulse_engine_media_config_t *config)
{
    struct obs_video_info video_info = {0};
    char *graphics_module;
    int result;

    if (engine == NULL || config == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->media_configured)
        return PULSE_ENGINE_ERROR_INVALID_STATE;
    /* Raw callbacks keep the current video output active; detach before reset. */
    if (engine->raw_video_callback_registered)
        return PULSE_ENGINE_ERROR_INVALID_STATE;
    if (!valid_media_config(config))
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    graphics_module = copy_string(config->graphics_module);
    if (graphics_module == NULL)
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;

#if defined(__linux__) || defined(__FreeBSD__) || defined(__OpenBSD__)
    if (config->nix_platform != PULSE_ENGINE_NIX_PLATFORM_UNCHANGED)
        obs_set_nix_platform((enum obs_nix_platform_type)config->nix_platform);
#endif

    video_info.graphics_module = graphics_module;
    video_info.fps_num = config->fps_num;
    video_info.fps_den = config->fps_den;
    video_info.base_width = config->base_width;
    video_info.base_height = config->base_height;
    video_info.output_width = config->output_width;
    video_info.output_height = config->output_height;
    video_info.output_format = VIDEO_FORMAT_NV12;
    video_info.gpu_conversion = true;
    video_info.scale_type = (enum obs_scale_type)config->scale_type;

    result = obs_reset_video(&video_info);
    if (result != OBS_VIDEO_SUCCESS) {
        free(graphics_module);
        return PULSE_ENGINE_ERROR_VIDEO_INIT_FAILED;
    }

    free(engine->graphics_module);
    engine->graphics_module = graphics_module;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_reset_audio(
    pulse_engine_t *engine, uint32_t sample_rate, pulse_engine_speakers_t speakers)
{
    struct obs_audio_info audio_info = {0};
    if (engine == NULL || sample_rate == 0 ||
        (speakers != PULSE_ENGINE_SPEAKERS_MONO &&
         speakers != PULSE_ENGINE_SPEAKERS_STEREO))
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->media_configured)
        return PULSE_ENGINE_ERROR_INVALID_STATE;

    audio_info.samples_per_sec = sample_rate;
    audio_info.speakers = speakers == PULSE_ENGINE_SPEAKERS_MONO
        ? SPEAKERS_MONO : SPEAKERS_STEREO;
    return obs_reset_audio(&audio_info)
        ? PULSE_ENGINE_OK : PULSE_ENGINE_ERROR_AUDIO_INIT_FAILED;
}

static void raw_video_callback(void *param, struct video_data *frame)
{
    pulse_engine_t *engine = param;
    if (engine == NULL || frame == NULL || engine->raw_video_callback == NULL)
        return;
    engine->raw_video_callback(engine->raw_video_callback_param, frame);
}

pulse_engine_result_t pulse_engine_add_raw_video_callback(
    pulse_engine_t *engine, uint32_t width, uint32_t height,
    uint32_t frame_rate_divisor,
    pulse_engine_raw_video_callback_t callback, void *param)
{
    if (engine == NULL || callback == NULL || width == 0 || height == 0 ||
        frame_rate_divisor == 0)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->media_configured)
        return PULSE_ENGINE_ERROR_INVALID_STATE;
    if (engine->raw_video_callback_registered)
        return PULSE_ENGINE_ERROR_INVALID_STATE;

    engine->raw_video_conversion.format = VIDEO_FORMAT_BGRA;
    engine->raw_video_conversion.width = width;
    engine->raw_video_conversion.height = height;
    engine->raw_video_conversion.range = VIDEO_RANGE_FULL;
    engine->raw_video_conversion.colorspace = VIDEO_CS_DEFAULT;
    engine->raw_video_callback = callback;
    engine->raw_video_callback_param = param;
    obs_add_raw_video_callback2(
        &engine->raw_video_conversion, frame_rate_divisor,
        raw_video_callback, engine);
    engine->raw_video_callback_registered = true;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_remove_raw_video_callback(pulse_engine_t *engine)
{
    if (engine == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (!engine->raw_video_callback_registered)
        return PULSE_ENGINE_OK;
    if (engine->state != PULSE_ENGINE_STATE_STARTED)
        return PULSE_ENGINE_ERROR_INVALID_STATE;

    obs_remove_raw_video_callback(raw_video_callback, engine);
    engine->raw_video_callback_registered = false;
    engine->raw_video_callback = NULL;
    engine->raw_video_callback_param = NULL;
    memset(&engine->raw_video_conversion, 0, sizeof(engine->raw_video_conversion));
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_get_runtime_stats(
    pulse_engine_t *engine, double *out_fps, uint64_t *out_frame_time_ns,
    uint32_t *out_lagged_frames, uint32_t *out_total_frames)
{
    if (engine == NULL || out_fps == NULL || out_frame_time_ns == NULL ||
        out_lagged_frames == NULL || out_total_frames == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED)
        return PULSE_ENGINE_ERROR_NOT_STARTED;
    *out_fps = obs_get_active_fps();
    *out_frame_time_ns = obs_get_average_frame_time_ns();
    *out_lagged_frames = obs_get_lagged_frames();
    *out_total_frames = obs_get_total_frames();
    return PULSE_ENGINE_OK;
}

static bool valid_module_list(
    const pulse_engine_module_t *modules,
    uint32_t module_count)
{
    uint32_t i;

    if (module_count != 0 && modules == NULL)
        return false;

    for (i = 0; i < module_count; ++i) {
        const pulse_engine_module_t *module = &modules[i];

        if (module->struct_size < sizeof(*module) ||
            module->name == NULL || module->name[0] == '\0' ||
            module->binary_path == NULL || module->binary_path[0] == '\0')
            return false;
    }

    return true;
}

pulse_engine_result_t pulse_engine_load_modules(
    pulse_engine_t *engine,
    const pulse_engine_module_t *modules,
    uint32_t module_count,
    pulse_engine_module_summary_t *summary)
{
    pulse_engine_module_summary_t counts = {0};
    uint32_t i;

    if (engine == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->owns_obs_context)
        return PULSE_ENGINE_ERROR_NOT_STARTED;

    if (!engine->media_configured)
        return PULSE_ENGINE_ERROR_INVALID_STATE;

    if (engine->modules_loaded)
        return PULSE_ENGINE_ERROR_INVALID_STATE;

    if (!valid_module_list(modules, module_count))
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    if (summary != NULL && summary->struct_size < sizeof(*summary))
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    counts.struct_size = (uint32_t)sizeof(counts);
    counts.discovered = module_count;

    for (i = 0; i < module_count; ++i) {
        const pulse_engine_module_t *module_info = &modules[i];
        obs_module_t *module = NULL;
        char *binary_path;
        int open_result;

        if (is_qt_frontend_module(module_info->name)) {
            ++counts.skipped;
            continue;
        }

        if (obs_get_module(module_info->name) != NULL) {
            ++counts.already_loaded;
            continue;
        }

        binary_path = copy_module_binary_path(module_info->binary_path);
        if (binary_path == NULL) {
            ++counts.failed;
            blog(LOG_WARNING,
                 "[Pulse] Out of memory while preparing OBS module '%s'",
                 module_info->name);
            continue;
        }

        open_result = obs_open_module(
            &module,
            binary_path,
            module_info->data_path
        );
        free(binary_path);

        if (open_result != 0 || module == NULL) {
            ++counts.failed;
            blog(LOG_WARNING,
                 "[Pulse] Could not open OBS module '%s' (error %d): %s",
                 module_info->name,
                 open_result,
                 module_info->binary_path);
            continue;
        }

        if (!obs_init_module(module)) {
            ++counts.failed;
            blog(LOG_WARNING,
                 "[Pulse] OBS module '%s' returned false from obs_module_load()",
                 module_info->name);
            continue;
        }

        ++counts.loaded;
    }

    /*
     * This notification is required even if individual optional plugins
     * failed: modules that loaded successfully may depend on this boundary.
     */
    obs_post_load_modules();
    engine->modules_loaded = true;

    if (summary != NULL) {
        const uint32_t caller_size = summary->struct_size;
        *summary = counts;
        summary->struct_size = caller_size;
    }

    return counts.failed == 0
        ? PULSE_ENGINE_OK
        : PULSE_ENGINE_ERROR_MODULE_LOAD_FAILED;
}

pulse_engine_result_t pulse_engine_shutdown(pulse_engine_t *engine)
{
    if (engine == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    if (engine->state != PULSE_ENGINE_STATE_STARTED) {
        free(engine->graphics_module);
        engine->graphics_module = NULL;
        engine->media_configured = false;
        engine->modules_loaded = false;
        return PULSE_ENGINE_OK;
    }

    /*
     * Detach raw video callbacks before releasing the engine or shutting
     * libobs down. libobs serializes callback execution and disconnection
     * with the video input mutex, so a successful removal also waits for
     * any in-flight callback to finish before its engine/param can go away.
     */
    if (engine->raw_video_callback_registered) {
        pulse_engine_result_t callback_result =
            pulse_engine_remove_raw_video_callback(engine);
        if (callback_result != PULSE_ENGINE_OK)
            return callback_result;
    }

    release_all_objects(engine);

    if (engine->owns_obs_context && obs_initialized())
        obs_shutdown();

    engine->owns_obs_context = false;
    engine->media_configured = false;
    engine->modules_loaded = false;
    free(engine->graphics_module);
    engine->graphics_module = NULL;
    engine->state = PULSE_ENGINE_STATE_STOPPED;
    return PULSE_ENGINE_OK;
}

void pulse_engine_destroy(pulse_engine_t *engine)
{
    if (engine == NULL)
        return;

    /*
     * Never free the callback context while libobs may still call it. The
     * caller can retry shutdown; leaking this handle is safer than a
     * use-after-free if teardown cannot be completed.
     */
    if (pulse_engine_shutdown(engine) != PULSE_ENGINE_OK)
        return;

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
    case PULSE_ENGINE_ERROR_MODULE_LOAD_FAILED:
        return "one or more OBS modules failed to load";
    default:
        return "unknown error";
    }
}
