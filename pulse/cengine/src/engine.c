#include "pulse_engine.h"

#include <obs.h>
#include <obs-audio-controls.h>
#include <obs-properties.h>
#include <obs-nix-platform.h>
#include <graphics/matrix4.h>
#include <media-io/audio-io.h>
#include <media-io/video-io.h>
#include <util/base.h>
#if defined(__linux__) || defined(__FreeBSD__) || defined(__OpenBSD__)
#include <obs-nix-platform.h>
#endif

#include <stdbool.h>
#include <stdatomic.h>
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
    bool modules_loaded;
    bool raw_video_callback_registered;
    struct video_scale_info raw_video_conversion;
    pulse_engine_raw_video_callback_t raw_video_callback;
    void *raw_video_callback_param;
    struct pulse_scene *scenes;
    struct pulse_source *sources;
    struct pulse_audio_meter *meters;
    struct pulse_audio_fader *faders;
    struct pulse_output *outputs;
    struct pulse_encoder *encoders;
    struct pulse_service *services;
};

struct pulse_scene {
    pulse_engine_t *owner;
    obs_scene_t *ptr;
    struct pulse_scene *next;
};

struct pulse_source {
    pulse_engine_t *owner;
    obs_source_t *ptr;
    struct pulse_source *next;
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

static char *copy_module_binary_path(const char *value)
{
    char *copy = copy_string(value);

#if defined(_WIN32)
    if (copy != NULL) {
        char *cursor;
        for (cursor = copy; *cursor != '\0'; ++cursor) {
            if (*cursor == '\\')
                *cursor = '/';
        }
    }
#endif

    return copy;
}

static bool is_qt_frontend_module(const char *name)
{
    static const char *const skipped[] = {
        "frontend-tools",
        "decklink-output-ui",
        "decklink-captions",
        "aja-output-ui",
        "obs-websocket"
    };
    size_t i;

    for (i = 0; i < sizeof(skipped) / sizeof(skipped[0]); ++i) {
        if (strcmp(name, skipped[i]) == 0)
            return true;
    }

    return false;
}

struct pulse_audio_meter {
    pulse_engine_t *owner;
    obs_volmeter_t *ptr;
    obs_volmeter_updated_t callback;
    atomic_flag lock;
    float magnitude[MAX_AUDIO_CHANNELS];
    float peak[MAX_AUDIO_CHANNELS];
    float input_peak[MAX_AUDIO_CHANNELS];
    uint32_t channels;
    struct pulse_audio_meter *next;
};

struct pulse_audio_fader {
    pulse_engine_t *owner;
    obs_fader_t *ptr;
    struct pulse_audio_fader *next;
};

struct pulse_output {
    pulse_engine_t *owner;
    obs_output_t *ptr;
    struct pulse_output *next;
};

struct pulse_encoder {
    pulse_engine_t *owner;
    obs_encoder_t *ptr;
    pulse_engine_encoder_kind_t kind;
    struct pulse_encoder *next;
};

struct pulse_service {
    pulse_engine_t *owner;
    obs_service_t *ptr;
    struct pulse_service *next;
};

static void meter_updated(
    void *param, const float magnitude[MAX_AUDIO_CHANNELS],
    const float peak[MAX_AUDIO_CHANNELS], const float input_peak[MAX_AUDIO_CHANNELS])
{
    pulse_audio_meter_t *meter = param;
    uint32_t i;
    while (atomic_flag_test_and_set_explicit(&meter->lock, memory_order_acquire)) {
    }
    for (i = 0; i < MAX_AUDIO_CHANNELS; ++i) {
        meter->magnitude[i] = magnitude[i];
        meter->peak[i] = peak[i];
        meter->input_peak[i] = input_peak[i];
    }
    atomic_flag_clear_explicit(&meter->lock, memory_order_release);
}

static void remove_registered_sources(pulse_engine_t *engine)
{
    struct pulse_scene *scene;
    struct pulse_source *source;
    struct pulse_source *previous;

    /*
     * A scene source can also have a pulse_source_t handle (for example,
     * when Python obtains it through scene_get_item_source()). Multiple
     * source handles can likewise reference the same libobs source.
     * Remove each globally registered OBS source only once.
     *
     * Releasing our references alone does not unregister objects loaded
     * through obs_load_sources().
     */
    for (scene = engine->scenes; scene != NULL; scene = scene->next) {
        if (scene->ptr != NULL)
            obs_source_remove(obs_scene_get_source(scene->ptr));
    }

    for (source = engine->sources; source != NULL; source = source->next) {
        bool already_removed = false;

        if (source->ptr == NULL)
            continue;

        for (scene = engine->scenes; scene != NULL; scene = scene->next) {
            if (scene->ptr != NULL &&
                obs_scene_get_source(scene->ptr) == source->ptr) {
                already_removed = true;
                break;
            }
        }

        for (previous = engine->sources;
             !already_removed && previous != source;
             previous = previous->next) {
            if (previous->ptr == source->ptr)
                already_removed = true;
        }

        if (!already_removed)
            obs_source_remove(source->ptr);
    }
}

static void release_scene_source_objects(pulse_engine_t *engine)
{
    struct pulse_scene *scene = engine->scenes;
    struct pulse_source *source = engine->sources;
    struct pulse_audio_meter *meter = engine->meters;
    struct pulse_audio_fader *fader = engine->faders;

    engine->scenes = NULL;
    engine->sources = NULL;
    engine->meters = NULL;
    engine->faders = NULL;

    while (meter != NULL) {
        struct pulse_audio_meter *next = meter->next;
        if (meter->ptr != NULL) {
            obs_volmeter_remove_callback(meter->ptr, meter->callback, meter);
            obs_volmeter_detach_source(meter->ptr);
            obs_volmeter_destroy(meter->ptr);
        }
        free(meter);
        meter = next;
    }

    while (fader != NULL) {
        struct pulse_audio_fader *next = fader->next;
        if (fader->ptr != NULL) {
            obs_fader_detach_source(fader->ptr);
            obs_fader_destroy(fader->ptr);
        }
        free(fader);
        fader = next;
    }

    while (scene != NULL) {
        struct pulse_scene *next = scene->next;
        if (scene->ptr != NULL)
            obs_scene_release(scene->ptr);
        free(scene);
        scene = next;
    }

    while (source != NULL) {
        struct pulse_source *next = source->next;
        if (source->ptr != NULL)
            obs_source_release(source->ptr);
        free(source);
        source = next;
    }
}

static void release_all_objects(pulse_engine_t *engine)
{
    struct pulse_output *output = engine->outputs;
    struct pulse_encoder *encoder = engine->encoders;
    struct pulse_service *service = engine->services;

    engine->outputs = NULL;
    engine->encoders = NULL;
    engine->services = NULL;

    while (output != NULL) {
        struct pulse_output *next = output->next;
        if (output->ptr != NULL)
            obs_output_release(output->ptr);
        free(output);
        output = next;
    }

    while (encoder != NULL) {
        struct pulse_encoder *next = encoder->next;
        if (encoder->ptr != NULL)
            obs_encoder_release(encoder->ptr);
        free(encoder);
        encoder = next;
    }

    while (service != NULL) {
        struct pulse_service *next = service->next;
        if (service->ptr != NULL)
            obs_service_release(service->ptr);
        free(service);
        service = next;
    }

    release_scene_source_objects(engine);
}

static void unlink_output(pulse_output_t *output)
{
    pulse_output_t **cursor;
    if (output == NULL || output->owner == NULL)
        return;
    cursor = &output->owner->outputs;
    while (*cursor != NULL && *cursor != output)
        cursor = &(*cursor)->next;
    if (*cursor == output)
        *cursor = output->next;
}

static void unlink_encoder(pulse_encoder_t *encoder)
{
    pulse_encoder_t **cursor;
    if (encoder == NULL || encoder->owner == NULL)
        return;
    cursor = &encoder->owner->encoders;
    while (*cursor != NULL && *cursor != encoder)
        cursor = &(*cursor)->next;
    if (*cursor == encoder)
        *cursor = encoder->next;
}

static void unlink_service(pulse_service_t *service)
{
    pulse_service_t **cursor;
    if (service == NULL || service->owner == NULL)
        return;
    cursor = &service->owner->services;
    while (*cursor != NULL && *cursor != service)
        cursor = &(*cursor)->next;
    if (*cursor == service)
        *cursor = service->next;
}

static void unlink_meter(pulse_audio_meter_t *meter)
{
    pulse_audio_meter_t **cursor;
    if (meter == NULL || meter->owner == NULL)
        return;
    cursor = &meter->owner->meters;
    while (*cursor != NULL && *cursor != meter)
        cursor = &(*cursor)->next;
    if (*cursor == meter)
        *cursor = meter->next;
}

static void unlink_fader(pulse_audio_fader_t *fader)
{
    pulse_audio_fader_t **cursor;
    if (fader == NULL || fader->owner == NULL)
        return;
    cursor = &fader->owner->faders;
    while (*cursor != NULL && *cursor != fader)
        cursor = &(*cursor)->next;
    if (*cursor == fader)
        *cursor = fader->next;
}

static void unlink_scene(pulse_scene_t *scene)
{
    pulse_scene_t **cursor;
    if (scene == NULL || scene->owner == NULL)
        return;
    cursor = &scene->owner->scenes;
    while (*cursor != NULL && *cursor != scene)
        cursor = &(*cursor)->next;
    if (*cursor == scene)
        *cursor = scene->next;
}

static void unlink_source(pulse_source_t *source)
{
    pulse_source_t **cursor;
    if (source == NULL || source->owner == NULL)
        return;
    cursor = &source->owner->sources;
    while (*cursor != NULL && *cursor != source)
        cursor = &(*cursor)->next;
    if (*cursor == source)
        *cursor = source->next;
}

static bool copy_text(const char *value, char *buffer, size_t capacity)
{
    size_t required;
    if (value == NULL || buffer == NULL || capacity == 0)
        return false;
    required = strlen(value) + 1;
    if (capacity < required)
        return false;
    memcpy(buffer, value, required);
    return true;
}

typedef struct scene_item_lookup {
    uint32_t target;
    uint32_t index;
    obs_sceneitem_t *item;
    uint32_t count;
} scene_item_lookup_t;

static bool find_scene_item(obs_scene_t *scene, obs_sceneitem_t *item, void *param)
{
    scene_item_lookup_t *lookup = param;
    (void)scene;
    if (lookup->target != UINT32_MAX && lookup->index == lookup->target)
        lookup->item = item;
    ++lookup->index;
    ++lookup->count;
    return lookup->item == NULL;
}

static bool count_scene_items(obs_scene_t *scene, obs_sceneitem_t *item, void *param)
{
    scene_item_lookup_t *lookup = param;
    (void)scene;
    (void)item;
    ++lookup->count;
    return true;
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

static bool enumerate_type(
    pulse_engine_type_category_t category, size_t index,
    const char **id, const char **unversioned_id)
{
    if (unversioned_id != NULL)
        *unversioned_id = NULL;
    switch (category) {
    case PULSE_ENGINE_TYPE_INPUT:
        return obs_enum_input_types2(index, id, unversioned_id);
    case PULSE_ENGINE_TYPE_FILTER:
        return obs_enum_filter_types(index, id);
    case PULSE_ENGINE_TYPE_TRANSITION:
        return obs_enum_transition_types(index, id);
    case PULSE_ENGINE_TYPE_OUTPUT:
        return obs_enum_output_types(index, id);
    case PULSE_ENGINE_TYPE_ENCODER:
        return obs_enum_encoder_types(index, id);
    case PULSE_ENGINE_TYPE_SERVICE:
        return obs_enum_service_types(index, id);
    default:
        return false;
    }
}

static const char *type_display_name(
    pulse_engine_type_category_t category, const char *id)
{
    switch (category) {
    case PULSE_ENGINE_TYPE_INPUT:
    case PULSE_ENGINE_TYPE_FILTER:
    case PULSE_ENGINE_TYPE_TRANSITION:
        return obs_source_get_display_name(id);
    case PULSE_ENGINE_TYPE_OUTPUT:
        return obs_output_get_display_name(id);
    case PULSE_ENGINE_TYPE_ENCODER:
        return obs_encoder_get_display_name(id);
    case PULSE_ENGINE_TYPE_SERVICE:
        return obs_service_get_display_name(id);
    default:
        return NULL;
    }
}

pulse_engine_result_t pulse_engine_type_count(
    pulse_engine_t *engine, pulse_engine_type_category_t category, uint32_t *out_count)
{
    size_t index = 0;
    uint32_t count = 0;
    const char *id = NULL;
    const char *unversioned = NULL;

    if (engine == NULL || out_count == NULL ||
        category < PULSE_ENGINE_TYPE_INPUT || category > PULSE_ENGINE_TYPE_SERVICE)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->modules_loaded)
        return PULSE_ENGINE_ERROR_INVALID_STATE;

    while (enumerate_type(category, index, &id, &unversioned)) {
        ++count;
        ++index;
    }
    *out_count = count;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_type_get(
    pulse_engine_t *engine, pulse_engine_type_category_t category, uint32_t index,
    char *type_id, size_t type_capacity,
    char *display_name, size_t display_name_capacity,
    uint32_t *out_flags)
{
    const char *id = NULL;
    const char *unversioned = NULL;
    const char *display;

    if (engine == NULL || type_id == NULL || display_name == NULL || out_flags == NULL ||
        category < PULSE_ENGINE_TYPE_INPUT || category > PULSE_ENGINE_TYPE_SERVICE)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->modules_loaded)
        return PULSE_ENGINE_ERROR_INVALID_STATE;
    if (!enumerate_type(category, index, &id, &unversioned))
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    display = type_display_name(category, id);
    if (!copy_text(id, type_id, type_capacity) ||
        !copy_text(display != NULL ? display : id, display_name, display_name_capacity))
        return PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL;
    if (category <= PULSE_ENGINE_TYPE_TRANSITION)
        *out_flags = obs_get_source_output_flags(id);
    else if (category == PULSE_ENGINE_TYPE_ENCODER)
        *out_flags = (uint32_t)obs_get_encoder_type(id);
    else
        *out_flags = 0;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_input_type_count(
    pulse_engine_t *engine, uint32_t *out_count)
{
    size_t index = 0;
    const char *id = NULL;
    const char *unversioned = NULL;
    uint32_t count = 0;

    if (engine == NULL || out_count == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->modules_loaded)
        return PULSE_ENGINE_ERROR_INVALID_STATE;

    while (obs_enum_input_types2(index, &id, &unversioned)) {
        ++count;
        ++index;
    }
    *out_count = count;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_input_type_get(
    pulse_engine_t *engine, uint32_t index,
    char *type_id, size_t type_capacity,
    char *unversioned_id, size_t unversioned_capacity,
    char *display_name, size_t display_name_capacity,
    uint32_t *out_flags)
{
    const char *id = NULL;
    const char *unversioned = NULL;
    const char *display;

    if (engine == NULL || type_id == NULL || unversioned_id == NULL ||
        display_name == NULL || out_flags == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->modules_loaded)
        return PULSE_ENGINE_ERROR_INVALID_STATE;
    if (!obs_enum_input_types2(index, &id, &unversioned))
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    display = obs_source_get_display_name(id);
    if (!copy_text(id, type_id, type_capacity) ||
        !copy_text(unversioned, unversioned_id, unversioned_capacity) ||
        !copy_text(display != NULL ? display : id, display_name, display_name_capacity))
        return PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL;
    *out_flags = obs_get_source_output_flags(id);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_count(
    pulse_engine_t *engine, uint32_t *out_count)
{
    pulse_scene_t *scene;
    uint32_t count = 0;
    if (engine == NULL || out_count == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    for (scene = engine->scenes; scene != NULL; scene = scene->next)
        ++count;
    *out_count = count;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_get(
    pulse_engine_t *engine, uint32_t index, pulse_scene_t **out_scene)
{
    pulse_scene_t *scene;
    if (engine == NULL || out_scene == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_scene = NULL;
    for (scene = engine->scenes; scene != NULL && index > 0; scene = scene->next)
        --index;
    if (scene == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_scene = scene;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_count(
    pulse_engine_t *engine, uint32_t *out_count)
{
    pulse_source_t *source;
    uint32_t count = 0;
    if (engine == NULL || out_count == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    for (source = engine->sources; source != NULL; source = source->next)
        ++count;
    *out_count = count;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_get(
    pulse_engine_t *engine, uint32_t index, pulse_source_t **out_source)
{
    pulse_source_t *source;
    if (engine == NULL || out_source == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_source = NULL;
    for (source = engine->sources; source != NULL && index > 0; source = source->next)
        --index;
    if (source == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_source = source;
    return PULSE_ENGINE_OK;
}

static bool keep_collection_source(void *param, obs_source_t *source)
{
    (void)param;
    return obs_source_get_type(source) != OBS_SOURCE_TYPE_TRANSITION;
}

typedef struct source_load_context {
    pulse_engine_t *engine;
    bool allocation_failed;
    uint32_t scene_count;
    uint32_t source_count;
} source_load_context_t;

static void register_loaded_source(void *param, obs_source_t *source)
{
    source_load_context_t *context = param;
    const char *id = obs_source_get_id(source);

    if (context->allocation_failed) {
        obs_source_remove(source);
        return;
    }
    if (id == NULL || obs_source_get_type(source) == OBS_SOURCE_TYPE_TRANSITION ||
        strcmp(id, "group") == 0)
        return;

    if (strcmp(id, "scene") == 0) {
        obs_scene_t *raw_scene = obs_scene_from_source(source);
        obs_scene_t *scene_ref;
        pulse_scene_t *handle;
        if (raw_scene == NULL) {
            context->allocation_failed = true;
            obs_source_remove(source);
            return;
        }
        scene_ref = obs_scene_get_ref(raw_scene);
        handle = calloc(1, sizeof(*handle));
        if (scene_ref == NULL || handle == NULL) {
            if (scene_ref != NULL)
                obs_scene_release(scene_ref);
            free(handle);
            context->allocation_failed = true;
            obs_source_remove(source);
            return;
        }
        handle->owner = context->engine;
        handle->ptr = scene_ref;
        handle->next = context->engine->scenes;
        context->engine->scenes = handle;
        ++context->scene_count;
    } else {
        obs_source_t *source_ref = obs_source_get_ref(source);
        pulse_source_t *handle = calloc(1, sizeof(*handle));
        if (source_ref == NULL || handle == NULL) {
            if (source_ref != NULL)
                obs_source_release(source_ref);
            free(handle);
            context->allocation_failed = true;
            obs_source_remove(source);
            return;
        }
        handle->owner = context->engine;
        handle->ptr = source_ref;
        handle->next = context->engine->sources;
        context->engine->sources = handle;
        ++context->source_count;
    }
}

pulse_engine_result_t pulse_engine_save_sources_json(
    pulse_engine_t *engine, char *buffer, size_t capacity)
{
    obs_data_array_t *array;
    obs_data_t *root;
    const char *json;
    bool copied;

    if (engine == NULL || buffer == NULL || capacity == 0)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED)
        return PULSE_ENGINE_ERROR_NOT_STARTED;

    array = obs_save_sources_filtered(keep_collection_source, NULL);
    if (array == NULL)
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    root = obs_data_create();
    if (root == NULL) {
        obs_data_array_release(array);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }
    obs_data_set_array(root, "sources", array);
    json = obs_data_get_json(root);
    copied = copy_text(json, buffer, capacity);
    obs_data_release(root);
    obs_data_array_release(array);
    return copied ? PULSE_ENGINE_OK : PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL;
}

pulse_engine_result_t pulse_engine_load_sources_json(
    pulse_engine_t *engine, const char *json,
    uint32_t *out_scene_count, uint32_t *out_source_count)
{
    obs_data_t *root;
    obs_data_array_t *array;
    source_load_context_t context;
    uint32_t scene_count;
    uint32_t source_count;

    if (engine == NULL || json == NULL || out_scene_count == NULL || out_source_count == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->modules_loaded)
        return PULSE_ENGINE_ERROR_INVALID_STATE;
    root = obs_data_create_from_json(json);
    if (root == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    array = obs_data_get_array(root, "sources");
    obs_data_release(root);
    if (array == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    context.engine = engine;
    context.allocation_failed = false;
    context.scene_count = 0;
    context.source_count = 0;
    obs_load_sources(array, register_loaded_source, &context);
    obs_data_array_release(array);

    if (context.allocation_failed) {
        remove_registered_sources(engine);
        release_scene_source_objects(engine);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }

    scene_count = context.scene_count;
    source_count = context.source_count;
    *out_scene_count = scene_count;
    *out_source_count = source_count;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_clear_sources(pulse_engine_t *engine)
{
    uint32_t channel;

    if (engine == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED)
        return PULSE_ENGINE_ERROR_NOT_STARTED;

    for (channel = 0; channel < 64u; ++channel)
        obs_set_output_source(channel, NULL);

    remove_registered_sources(engine);
    release_scene_source_objects(engine);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_set_name(
    pulse_scene_t *scene, const char *name)
{
    if (scene == NULL || scene->ptr == NULL || name == NULL || name[0] == '\0')
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_source_set_name(obs_scene_get_source(scene->ptr), name);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_duplicate(
    pulse_scene_t *scene, const char *new_name, int copy_sources,
    pulse_scene_t **out_scene)
{
    pulse_scene_t *handle;
    obs_scene_t *duplicate;
    if (scene == NULL || scene->ptr == NULL || new_name == NULL ||
        new_name[0] == '\0' || out_scene == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_scene = NULL;
    handle = calloc(1, sizeof(*handle));
    if (handle == NULL)
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;

    duplicate = obs_scene_duplicate(
        scene->ptr, new_name,
        copy_sources ? OBS_SCENE_DUP_COPY : OBS_SCENE_DUP_REFS
    );
    if (duplicate == NULL) {
        free(handle);
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;
    }
    handle->owner = scene->owner;
    handle->ptr = duplicate;
    handle->next = scene->owner->scenes;
    scene->owner->scenes = handle;
    *out_scene = handle;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_add_scene(
    pulse_scene_t *scene, pulse_scene_t *nested_scene, int64_t *out_item_id)
{
    obs_sceneitem_t *item;
    if (scene == NULL || nested_scene == NULL || out_item_id == NULL ||
        scene->ptr == NULL || nested_scene->ptr == NULL ||
        scene->owner != nested_scene->owner || scene == nested_scene)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    item = obs_scene_add(scene->ptr, obs_scene_get_source(nested_scene->ptr));
    if (item == NULL)
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;
    *out_item_id = obs_sceneitem_get_id(item);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_duplicate(
    pulse_source_t *source, const char *new_name, pulse_source_t **out_source)
{
    obs_data_t *data;
    obs_source_t *duplicate;
    pulse_source_t *handle;
    if (source == NULL || source->ptr == NULL || new_name == NULL ||
        new_name[0] == '\0' || out_source == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_source = NULL;

    data = obs_save_source(source->ptr);
    if (data == NULL)
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;
    obs_data_set_string(data, "name", new_name);
    obs_data_unset_user_value(data, "uuid");
    duplicate = obs_load_source(data);
    obs_data_release(data);
    if (duplicate == NULL)
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;

    handle = calloc(1, sizeof(*handle));
    if (handle == NULL) {
        obs_source_remove(duplicate);
        obs_source_release(duplicate);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }
    handle->owner = source->owner;
    handle->ptr = duplicate;
    handle->next = source->owner->sources;
    source->owner->sources = handle;
    *out_source = handle;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_load_json(
    pulse_engine_t *engine, const char *source_json, pulse_source_t **out_source)
{
    obs_data_t *data;
    obs_source_t *source;
    pulse_source_t *handle;
    if (engine == NULL || source_json == NULL || out_source == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_source = NULL;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->modules_loaded)
        return PULSE_ENGINE_ERROR_INVALID_STATE;
    data = obs_data_create_from_json(source_json);
    if (data == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    source = obs_load_source(data);
    obs_data_release(data);
    if (source == NULL)
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;
    handle = calloc(1, sizeof(*handle));
    if (handle == NULL) {
        obs_source_remove(source);
        obs_source_release(source);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }
    handle->owner = engine;
    handle->ptr = source;
    handle->next = engine->sources;
    engine->sources = handle;
    *out_source = handle;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_save_json(
    const pulse_source_t *source, char *buffer, size_t capacity)
{
    obs_data_t *data;
    const char *json;
    bool copied;
    if (source == NULL || source->ptr == NULL || buffer == NULL || capacity == 0)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    data = obs_save_source(source->ptr);
    if (data == NULL)
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;
    json = obs_data_get_json(data);
    copied = copy_text(json, buffer, capacity);
    obs_data_release(data);
    return copied ? PULSE_ENGINE_OK : PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL;
}

static obs_data_t *settings_from_json(const char *settings_json)
{
    return settings_json != NULL ? obs_data_create_from_json(settings_json) : obs_data_create();
}

pulse_engine_result_t pulse_engine_output_create(
    pulse_engine_t *engine, const char *type_id, const char *name,
    const char *settings_json, pulse_output_t **out_output)
{
    pulse_output_t *handle;
    obs_data_t *settings;
    obs_output_t *output;
    if (engine == NULL || type_id == NULL || name == NULL || out_output == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_output = NULL;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->modules_loaded)
        return PULSE_ENGINE_ERROR_INVALID_STATE;
    settings = settings_from_json(settings_json);
    if (settings == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    output = obs_output_create(type_id, name, settings, NULL);
    obs_data_release(settings);
    if (output == NULL)
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;
    handle = calloc(1, sizeof(*handle));
    if (handle == NULL) {
        obs_output_release(output);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }
    handle->owner = engine;
    handle->ptr = output;
    handle->next = engine->outputs;
    engine->outputs = handle;
    *out_output = handle;
    return PULSE_ENGINE_OK;
}

void pulse_engine_output_release(pulse_output_t *output)
{
    if (output == NULL)
        return;
    unlink_output(output);
    if (output->ptr != NULL)
        obs_output_release(output->ptr);
    free(output);
}

pulse_engine_result_t pulse_engine_encoder_create(
    pulse_engine_t *engine, pulse_engine_encoder_kind_t kind,
    const char *type_id, const char *name, const char *settings_json,
    uint32_t mixer_index, pulse_encoder_t **out_encoder)
{
    pulse_encoder_t *handle;
    obs_data_t *settings;
    obs_encoder_t *encoder;
    if (engine == NULL || type_id == NULL || name == NULL || out_encoder == NULL ||
        (kind != PULSE_ENGINE_ENCODER_VIDEO && kind != PULSE_ENGINE_ENCODER_AUDIO))
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_encoder = NULL;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->media_configured ||
        !engine->modules_loaded)
        return PULSE_ENGINE_ERROR_INVALID_STATE;
    settings = settings_from_json(settings_json);
    if (settings == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (kind == PULSE_ENGINE_ENCODER_VIDEO)
        encoder = obs_video_encoder_create(type_id, name, settings, NULL);
    else
        encoder = obs_audio_encoder_create(type_id, name, settings, mixer_index, NULL);
    obs_data_release(settings);
    if (encoder == NULL)
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;
    handle = calloc(1, sizeof(*handle));
    if (handle == NULL) {
        obs_encoder_release(encoder);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }
    handle->owner = engine;
    handle->ptr = encoder;
    handle->kind = kind;
    handle->next = engine->encoders;
    engine->encoders = handle;
    *out_encoder = handle;
    return PULSE_ENGINE_OK;
}

void pulse_engine_encoder_release(pulse_encoder_t *encoder)
{
    if (encoder == NULL)
        return;
    unlink_encoder(encoder);
    if (encoder->ptr != NULL)
        obs_encoder_release(encoder->ptr);
    free(encoder);
}

pulse_engine_result_t pulse_engine_service_create(
    pulse_engine_t *engine, const char *type_id, const char *name,
    const char *settings_json, pulse_service_t **out_service)
{
    pulse_service_t *handle;
    obs_data_t *settings;
    obs_service_t *service;
    if (engine == NULL || type_id == NULL || name == NULL || out_service == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_service = NULL;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->modules_loaded)
        return PULSE_ENGINE_ERROR_INVALID_STATE;
    settings = settings_from_json(settings_json);
    if (settings == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    service = obs_service_create(type_id, name, settings, NULL);
    obs_data_release(settings);
    if (service == NULL)
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;
    handle = calloc(1, sizeof(*handle));
    if (handle == NULL) {
        obs_service_release(service);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }
    handle->owner = engine;
    handle->ptr = service;
    handle->next = engine->services;
    engine->services = handle;
    *out_service = handle;
    return PULSE_ENGINE_OK;
}

void pulse_engine_service_release(pulse_service_t *service)
{
    if (service == NULL)
        return;
    unlink_service(service);
    if (service->ptr != NULL)
        obs_service_release(service->ptr);
    free(service);
}

pulse_engine_result_t pulse_engine_output_set_video_encoder(
    pulse_output_t *output, pulse_encoder_t *encoder)
{
    if (output == NULL || encoder == NULL || output->ptr == NULL || encoder->ptr == NULL ||
        output->owner != encoder->owner || encoder->kind != PULSE_ENGINE_ENCODER_VIDEO)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_output_set_video_encoder(output->ptr, encoder->ptr);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_output_set_audio_encoder(
    pulse_output_t *output, pulse_encoder_t *encoder, uint32_t mixer_index)
{
    if (output == NULL || encoder == NULL || output->ptr == NULL || encoder->ptr == NULL ||
        output->owner != encoder->owner || encoder->kind != PULSE_ENGINE_ENCODER_AUDIO)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_output_set_audio_encoder(output->ptr, encoder->ptr, mixer_index);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_output_set_service(
    pulse_output_t *output, pulse_service_t *service)
{
    if (output == NULL || service == NULL || output->ptr == NULL || service->ptr == NULL ||
        output->owner != service->owner)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_output_set_service(output->ptr, service->ptr);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_output_set_reconnect(
    pulse_output_t *output, int retry_count, int retry_seconds)
{
    if (output == NULL || output->ptr == NULL || retry_count < 0 || retry_seconds < 0)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_output_set_reconnect_settings(output->ptr, retry_count, retry_seconds);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_output_start(pulse_output_t *output)
{
    if (output == NULL || output->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    return obs_output_start(output->ptr)
        ? PULSE_ENGINE_OK : PULSE_ENGINE_ERROR_STARTUP_FAILED;
}

pulse_engine_result_t pulse_engine_output_stop(pulse_output_t *output)
{
    if (output == NULL || output->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_output_stop(output->ptr);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_output_force_stop(pulse_output_t *output)
{
    if (output == NULL || output->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_output_force_stop(output->ptr);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_output_get_stats(
    pulse_output_t *output, int *out_active, int *out_reconnecting,
    uint64_t *out_total_bytes, int *out_frames_dropped,
    int *out_total_frames, float *out_congestion,
    char *last_error, size_t last_error_capacity)
{
    const char *error;
    if (output == NULL || output->ptr == NULL || out_active == NULL ||
        out_reconnecting == NULL || out_total_bytes == NULL ||
        out_frames_dropped == NULL || out_total_frames == NULL ||
        out_congestion == NULL || last_error == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    error = obs_output_get_last_error(output->ptr);
    if (!copy_text(error != NULL ? error : "", last_error, last_error_capacity))
        return PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL;
    *out_active = obs_output_active(output->ptr) ? 1 : 0;
    *out_reconnecting = obs_output_reconnecting(output->ptr) ? 1 : 0;
    *out_total_bytes = obs_output_get_total_bytes(output->ptr);
    *out_frames_dropped = obs_output_get_frames_dropped(output->ptr);
    *out_total_frames = obs_output_get_total_frames(output->ptr);
    *out_congestion = obs_output_get_congestion(output->ptr);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_set_audio_channel(
    pulse_engine_t *engine, uint32_t channel, pulse_source_t *source)
{
    if (engine == NULL || channel >= 64u)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED)
        return PULSE_ENGINE_ERROR_NOT_STARTED;
    if (source != NULL && (source->ptr == NULL || source->owner != engine))
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_set_output_source(channel, source != NULL ? source->ptr : NULL);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_get_balance(
    const pulse_source_t *source, float *out_balance)
{
    if (source == NULL || source->ptr == NULL || out_balance == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_balance = obs_source_get_balance_value(source->ptr);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_set_balance(
    pulse_source_t *source, float balance)
{
    if (source == NULL || source->ptr == NULL || balance < 0.0f || balance > 1.0f)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_source_set_balance_value(source->ptr, balance);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_get_sync_offset(
    const pulse_source_t *source, int64_t *out_offset_ns)
{
    if (source == NULL || source->ptr == NULL || out_offset_ns == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_offset_ns = obs_source_get_sync_offset(source->ptr);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_set_sync_offset(
    pulse_source_t *source, int64_t offset_ns)
{
    if (source == NULL || source->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_source_set_sync_offset(source->ptr, offset_ns);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_get_audio_state(
    const pulse_source_t *source, int *out_muted, int *out_monitoring,
    uint32_t *out_mixers, float *out_volume)
{
    if (source == NULL || source->ptr == NULL || out_muted == NULL ||
        out_monitoring == NULL || out_mixers == NULL || out_volume == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_muted = obs_source_muted(source->ptr) ? 1 : 0;
    *out_monitoring = obs_source_get_monitoring_enabled(source->ptr) ? 1 : 0;
    *out_mixers = obs_source_get_audio_mixers(source->ptr);
    *out_volume = obs_source_get_volume(source->ptr);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_get_dimensions(
    const pulse_source_t *source, uint32_t *out_width, uint32_t *out_height)
{
    if (source == NULL || source->ptr == NULL || out_width == NULL || out_height == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_width = obs_source_get_width(source->ptr);
    *out_height = obs_source_get_height(source->ptr);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_set_muted(pulse_source_t *source, int muted)
{
    if (source == NULL || source->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_source_set_muted(source->ptr, muted != 0);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_set_monitoring(pulse_source_t *source, int enabled)
{
    if (source == NULL || source->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_source_set_monitoring_enabled(source->ptr, enabled != 0);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_set_mixers(pulse_source_t *source, uint32_t mixers)
{
    if (source == NULL || source->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_source_set_audio_mixers(source->ptr, mixers);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_set_volume(pulse_source_t *source, float volume)
{
    if (source == NULL || source->ptr == NULL || volume < 0.0f)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_source_set_volume(source->ptr, volume);
    return PULSE_ENGINE_OK;
}

typedef struct audio_device_lookup {
    uint32_t target;
    uint32_t index;
    uint32_t count;
    const char *name;
    const char *id;
} audio_device_lookup_t;

static bool enumerate_audio_device(void *param, const char *name, const char *id)
{
    audio_device_lookup_t *lookup = param;
    if (lookup->target == UINT32_MAX || lookup->target == lookup->index) {
        lookup->name = name;
        lookup->id = id;
    }
    ++lookup->index;
    ++lookup->count;
    return lookup->target == UINT32_MAX || lookup->name == NULL;
}

pulse_engine_result_t pulse_engine_audio_monitoring_available(
    pulse_engine_t *engine, int *out_available)
{
    if (engine == NULL || out_available == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED)
        return PULSE_ENGINE_ERROR_NOT_STARTED;
    *out_available = obs_audio_monitoring_available() ? 1 : 0;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_audio_monitoring_device_count(
    pulse_engine_t *engine, uint32_t *out_count)
{
    audio_device_lookup_t lookup = {UINT32_MAX, 0, 0, NULL, NULL};
    if (engine == NULL || out_count == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED)
        return PULSE_ENGINE_ERROR_NOT_STARTED;
    if (!obs_audio_monitoring_available()) {
        *out_count = 0;
        return PULSE_ENGINE_OK;
    }
    obs_enum_audio_monitoring_devices(enumerate_audio_device, &lookup);
    *out_count = lookup.count;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_audio_monitoring_device_get(
    pulse_engine_t *engine, uint32_t index,
    char *name, size_t name_capacity, char *device_id, size_t id_capacity)
{
    audio_device_lookup_t lookup = {index, 0, 0, NULL, NULL};
    if (engine == NULL || name == NULL || device_id == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED)
        return PULSE_ENGINE_ERROR_NOT_STARTED;
    if (!obs_audio_monitoring_available())
        return PULSE_ENGINE_ERROR_INVALID_STATE;
    obs_enum_audio_monitoring_devices(enumerate_audio_device, &lookup);
    if (lookup.name == NULL || lookup.id == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (!copy_text(lookup.name, name, name_capacity) ||
        !copy_text(lookup.id, device_id, id_capacity))
        return PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_audio_monitoring_set(
    pulse_engine_t *engine, const char *name, const char *device_id)
{
    if (engine == NULL || name == NULL || device_id == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED)
        return PULSE_ENGINE_ERROR_NOT_STARTED;
    if (!obs_audio_monitoring_available())
        return PULSE_ENGINE_ERROR_INVALID_STATE;
    return obs_set_audio_monitoring_device(name, device_id)
        ? PULSE_ENGINE_OK : PULSE_ENGINE_ERROR_STARTUP_FAILED;
}

pulse_engine_result_t pulse_engine_audio_meter_create(
    pulse_source_t *source, pulse_engine_fader_type_t mapping,
    pulse_engine_peak_type_t peak_type, pulse_audio_meter_t **out_meter)
{
    pulse_audio_meter_t *meter;
    if (source == NULL || source->ptr == NULL || out_meter == NULL ||
        mapping < PULSE_ENGINE_FADER_CUBIC || mapping > PULSE_ENGINE_FADER_LOG ||
        peak_type < PULSE_ENGINE_PEAK_SAMPLE || peak_type > PULSE_ENGINE_PEAK_TRUE)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_meter = NULL;
    meter = calloc(1, sizeof(*meter));
    if (meter == NULL)
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    atomic_flag_clear(&meter->lock);
    meter->owner = source->owner;
    meter->ptr = obs_volmeter_create((enum obs_fader_type)mapping);
    meter->callback = meter_updated;
    if (meter->ptr == NULL) {
        free(meter);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }
    obs_volmeter_set_peak_meter_type(
        meter->ptr, peak_type == PULSE_ENGINE_PEAK_TRUE
            ? TRUE_PEAK_METER : SAMPLE_PEAK_METER
    );
    if (!obs_volmeter_attach_source(meter->ptr, source->ptr)) {
        obs_volmeter_destroy(meter->ptr);
        free(meter);
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;
    }
    meter->channels = (uint32_t)obs_volmeter_get_nr_channels(meter->ptr);
    obs_volmeter_add_callback(meter->ptr, meter->callback, meter);
    meter->next = meter->owner->meters;
    meter->owner->meters = meter;
    *out_meter = meter;
    return PULSE_ENGINE_OK;
}

void pulse_engine_audio_meter_release(pulse_audio_meter_t *meter)
{
    if (meter == NULL)
        return;
    unlink_meter(meter);
    if (meter->ptr != NULL) {
        obs_volmeter_remove_callback(meter->ptr, meter->callback, meter);
        obs_volmeter_detach_source(meter->ptr);
        obs_volmeter_destroy(meter->ptr);
    }
    free(meter);
}

pulse_engine_result_t pulse_engine_audio_meter_get_levels(
    const pulse_audio_meter_t *meter, float *magnitude, float *peak,
    float *input_peak, uint32_t channel_capacity, uint32_t *out_channels)
{
    pulse_audio_meter_t *mutable_meter = (pulse_audio_meter_t *)meter;
    uint32_t channels;
    if (meter == NULL || meter->ptr == NULL || magnitude == NULL ||
        peak == NULL || input_peak == NULL || out_channels == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    channels = meter->channels;
    if (channel_capacity < channels)
        return PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL;
    while (atomic_flag_test_and_set_explicit(&mutable_meter->lock, memory_order_acquire)) {
    }
    memcpy(magnitude, meter->magnitude, channels * sizeof(float));
    memcpy(peak, meter->peak, channels * sizeof(float));
    memcpy(input_peak, meter->input_peak, channels * sizeof(float));
    atomic_flag_clear_explicit(&mutable_meter->lock, memory_order_release);
    *out_channels = channels;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_audio_meter_set_peak_type(
    pulse_audio_meter_t *meter, pulse_engine_peak_type_t peak_type)
{
    if (meter == NULL || meter->ptr == NULL ||
        peak_type < PULSE_ENGINE_PEAK_SAMPLE || peak_type > PULSE_ENGINE_PEAK_TRUE)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_volmeter_set_peak_meter_type(
        meter->ptr, peak_type == PULSE_ENGINE_PEAK_TRUE
            ? TRUE_PEAK_METER : SAMPLE_PEAK_METER
    );
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_audio_fader_create(
    pulse_source_t *source, pulse_engine_fader_type_t type,
    pulse_audio_fader_t **out_fader)
{
    pulse_audio_fader_t *fader;
    if (source == NULL || source->ptr == NULL || out_fader == NULL ||
        type < PULSE_ENGINE_FADER_CUBIC || type > PULSE_ENGINE_FADER_LOG)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_fader = NULL;
    fader = calloc(1, sizeof(*fader));
    if (fader == NULL)
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    fader->owner = source->owner;
    fader->ptr = obs_fader_create((enum obs_fader_type)type);
    if (fader->ptr == NULL) {
        free(fader);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }
    if (!obs_fader_attach_source(fader->ptr, source->ptr)) {
        obs_fader_destroy(fader->ptr);
        free(fader);
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;
    }
    fader->next = fader->owner->faders;
    fader->owner->faders = fader;
    *out_fader = fader;
    return PULSE_ENGINE_OK;
}

void pulse_engine_audio_fader_release(pulse_audio_fader_t *fader)
{
    if (fader == NULL)
        return;
    unlink_fader(fader);
    if (fader->ptr != NULL) {
        obs_fader_detach_source(fader->ptr);
        obs_fader_destroy(fader->ptr);
    }
    free(fader);
}

pulse_engine_result_t pulse_engine_audio_fader_set_db(pulse_audio_fader_t *fader, float db)
{
    if (fader == NULL || fader->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    return obs_fader_set_db(fader->ptr, db)
        ? PULSE_ENGINE_OK : PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
}

pulse_engine_result_t pulse_engine_audio_fader_set_deflection(
    pulse_audio_fader_t *fader, float deflection)
{
    if (fader == NULL || fader->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    return obs_fader_set_deflection(fader->ptr, deflection)
        ? PULSE_ENGINE_OK : PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
}

pulse_engine_result_t pulse_engine_audio_fader_get(
    const pulse_audio_fader_t *fader, float *out_db, float *out_deflection)
{
    if (fader == NULL || fader->ptr == NULL || out_db == NULL || out_deflection == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_db = obs_fader_get_db(fader->ptr);
    *out_deflection = obs_fader_get_deflection(fader->ptr);
    return PULSE_ENGINE_OK;
}

static void set_property_list_value(
    obs_data_t *item, obs_property_t *property, size_t index, enum obs_combo_format format)
{
    switch (format) {
    case OBS_COMBO_FORMAT_INT:
        obs_data_set_int(item, "value", obs_property_list_item_int(property, index));
        break;
    case OBS_COMBO_FORMAT_FLOAT:
        obs_data_set_double(item, "value", obs_property_list_item_float(property, index));
        break;
    case OBS_COMBO_FORMAT_BOOL:
        obs_data_set_bool(item, "value", obs_property_list_item_bool(property, index));
        break;
    case OBS_COMBO_FORMAT_STRING: {
        const char *value = obs_property_list_item_string(property, index);
        obs_data_set_string(item, "value", value != NULL ? value : "");
        break;
    }
    default:
        obs_data_set_string(item, "value", "");
        break;
    }
}

pulse_engine_result_t pulse_engine_source_properties_json(
    pulse_engine_t *engine, const char *type_id, const char *settings_json,
    char *buffer, size_t capacity)
{
    obs_data_t *settings = NULL;
    obs_data_t *root = NULL;
    obs_data_array_t *array = NULL;
    obs_properties_t *properties;
    obs_property_t *property;
    const char *json;
    bool copied;

    if (engine == NULL || type_id == NULL || buffer == NULL || capacity == 0)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->modules_loaded)
        return PULSE_ENGINE_ERROR_INVALID_STATE;

    properties = obs_get_source_properties(type_id);
    if (properties == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (settings_json != NULL) {
        settings = obs_data_create_from_json(settings_json);
        if (settings == NULL) {
            obs_properties_destroy(properties);
            return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
        }
        obs_properties_apply_settings(properties, settings);
    }

    root = obs_data_create();
    array = obs_data_array_create();
    if (root == NULL || array == NULL) {
        if (root != NULL)
            obs_data_release(root);
        if (array != NULL)
            obs_data_array_release(array);
        if (settings != NULL)
            obs_data_release(settings);
        obs_properties_destroy(properties);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }

    property = obs_properties_first(properties);
    while (property != NULL) {
        obs_data_t *entry = obs_data_create();
        const char *name = obs_property_name(property);
        const char *description = obs_property_description(property);
        const char *long_description = obs_property_long_description(property);
        enum obs_property_type type = obs_property_get_type(property);

        if (entry == NULL) {
            obs_data_release(root);
            obs_data_array_release(array);
            if (settings != NULL)
                obs_data_release(settings);
            obs_properties_destroy(properties);
            return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
        }

        obs_data_set_string(entry, "name", name != NULL ? name : "");
        obs_data_set_string(entry, "description", description != NULL ? description : "");
        obs_data_set_string(entry, "long_description",
                            long_description != NULL ? long_description : "");
        obs_data_set_int(entry, "type", (long long)type);
        obs_data_set_bool(entry, "enabled", obs_property_enabled(property));
        obs_data_set_bool(entry, "visible", obs_property_visible(property));

        switch (type) {
        case OBS_PROPERTY_INT:
            obs_data_set_int(entry, "min", obs_property_int_min(property));
            obs_data_set_int(entry, "max", obs_property_int_max(property));
            obs_data_set_int(entry, "step", obs_property_int_step(property));
            break;
        case OBS_PROPERTY_FLOAT:
            obs_data_set_double(entry, "min", obs_property_float_min(property));
            obs_data_set_double(entry, "max", obs_property_float_max(property));
            obs_data_set_double(entry, "step", obs_property_float_step(property));
            break;
        case OBS_PROPERTY_TEXT:
            obs_data_set_int(entry, "text_type", obs_property_text_type(property));
            obs_data_set_bool(entry, "monospace", obs_property_text_monospace(property));
            break;
        case OBS_PROPERTY_PATH: {
            const char *filter = obs_property_path_filter(property);
            const char *default_path = obs_property_path_default_path(property);
            obs_data_set_int(entry, "path_type", obs_property_path_type(property));
            obs_data_set_string(entry, "filter", filter != NULL ? filter : "");
            obs_data_set_string(entry, "default_path", default_path != NULL ? default_path : "");
            break;
        }
        case OBS_PROPERTY_LIST: {
            enum obs_combo_format format = obs_property_list_format(property);
            size_t count = obs_property_list_item_count(property);
            size_t index;
            obs_data_array_t *items = obs_data_array_create();
            obs_data_set_int(entry, "list_type", obs_property_list_type(property));
            obs_data_set_int(entry, "list_format", format);
            if (items == NULL) {
                obs_data_release(entry);
                obs_data_release(root);
                obs_data_array_release(array);
                if (settings != NULL)
                    obs_data_release(settings);
                obs_properties_destroy(properties);
                return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
            }
            for (index = 0; index < count; ++index) {
                obs_data_t *option = obs_data_create();
                const char *label = obs_property_list_item_name(property, index);
                if (option == NULL) {
                    obs_data_array_release(items);
                    obs_data_release(entry);
                    obs_data_release(root);
                    obs_data_array_release(array);
                    if (settings != NULL)
                        obs_data_release(settings);
                    obs_properties_destroy(properties);
                    return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
                }
                obs_data_set_string(option, "name", label != NULL ? label : "");
                set_property_list_value(option, property, index, format);
                obs_data_set_bool(option, "disabled",
                                  obs_property_list_item_disabled(property, index));
                obs_data_array_push_back(items, option);
                obs_data_release(option);
            }
            obs_data_set_array(entry, "items", items);
            obs_data_array_release(items);
            break;
        }
        default:
            break;
        }

        obs_data_array_push_back(array, entry);
        obs_data_release(entry);
        if (!obs_property_next(&property))
            break;
    }

    obs_data_set_array(root, "properties", array);
    json = obs_data_get_json(root);
    copied = copy_text(json, buffer, capacity);

    obs_data_release(root);
    obs_data_array_release(array);
    if (settings != NULL)
        obs_data_release(settings);
    obs_properties_destroy(properties);
    return copied ? PULSE_ENGINE_OK : PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL;
}

pulse_engine_result_t pulse_engine_source_get_settings_json(
    const pulse_source_t *source, char *buffer, size_t capacity)
{
    obs_data_t *settings;
    const char *json;
    bool copied;
    if (source == NULL || source->ptr == NULL || buffer == NULL || capacity == 0)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    settings = obs_source_get_settings(source->ptr);
    if (settings == NULL)
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;
    json = obs_data_get_json(settings);
    copied = copy_text(json, buffer, capacity);
    obs_data_release(settings);
    return copied ? PULSE_ENGINE_OK : PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL;
}

pulse_engine_result_t pulse_engine_source_defaults_json(
    pulse_engine_t *engine, const char *type_id, char *buffer, size_t capacity)
{
    obs_data_t *settings;
    const char *json;
    bool copied;
    if (engine == NULL || type_id == NULL || buffer == NULL || capacity == 0)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->modules_loaded)
        return PULSE_ENGINE_ERROR_INVALID_STATE;
    settings = obs_get_source_defaults(type_id);
    if (settings == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    json = obs_data_get_json(settings);
    copied = copy_text(json, buffer, capacity);
    obs_data_release(settings);
    return copied ? PULSE_ENGINE_OK : PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL;
}

pulse_engine_result_t pulse_engine_transition_set_source(
    pulse_source_t *transition, pulse_scene_t *scene)
{
    if (transition == NULL || scene == NULL || transition->ptr == NULL ||
        scene->ptr == NULL || transition->owner != scene->owner ||
        obs_source_get_type(transition->ptr) != OBS_SOURCE_TYPE_TRANSITION)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_transition_set(transition->ptr, obs_scene_get_source(scene->ptr));
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_transition_start(
    pulse_source_t *transition, pulse_scene_t *scene, uint32_t duration_ms)
{
    if (transition == NULL || scene == NULL || transition->ptr == NULL ||
        scene->ptr == NULL || transition->owner != scene->owner ||
        obs_source_get_type(transition->ptr) != OBS_SOURCE_TYPE_TRANSITION)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    return obs_transition_start(
        transition->ptr, OBS_TRANSITION_MODE_AUTO, duration_ms,
        obs_scene_get_source(scene->ptr)
    ) ? PULSE_ENGINE_OK : PULSE_ENGINE_ERROR_STARTUP_FAILED;
}

pulse_engine_result_t pulse_engine_transition_set_size(
    pulse_source_t *transition, uint32_t width, uint32_t height)
{
    if (transition == NULL || transition->ptr == NULL || width == 0 || height == 0 ||
        obs_source_get_type(transition->ptr) != OBS_SOURCE_TYPE_TRANSITION)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_transition_set_size(transition->ptr, width, height);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_transition_set_program(pulse_source_t *transition)
{
    if (transition == NULL || transition->ptr == NULL ||
        obs_source_get_type(transition->ptr) != OBS_SOURCE_TYPE_TRANSITION)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_set_output_source(0, transition->ptr);
    return PULSE_ENGINE_OK;
}

typedef struct filter_lookup {
    uint32_t target;
    uint32_t index;
    obs_source_t *found;
} filter_lookup_t;

static void find_filter_by_index(
    obs_source_t *parent, obs_source_t *child, void *param)
{
    filter_lookup_t *lookup = param;
    (void)parent;
    if (lookup->index == lookup->target)
        lookup->found = child;
    ++lookup->index;
}

pulse_engine_result_t pulse_engine_source_output_flags(
    const pulse_source_t *source, uint32_t *out_flags)
{
    if (source == NULL || source->ptr == NULL || out_flags == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_flags = obs_source_get_output_flags(source->ptr);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_get_enabled(
    const pulse_source_t *source, int *out_enabled)
{
    if (source == NULL || source->ptr == NULL || out_enabled == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_enabled = obs_source_enabled(source->ptr) ? 1 : 0;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_set_enabled(
    pulse_source_t *source, int enabled)
{
    if (source == NULL || source->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_source_set_enabled(source->ptr, enabled != 0);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_filter_count(
    const pulse_source_t *source, uint32_t *out_count)
{
    size_t count;
    if (source == NULL || source->ptr == NULL || out_count == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    count = obs_source_filter_count(source->ptr);
    if (count > UINT32_MAX)
        return PULSE_ENGINE_ERROR_INVALID_STATE;
    *out_count = (uint32_t)count;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_filter_get(
    pulse_source_t *source, uint32_t index, pulse_source_t **out_filter)
{
    filter_lookup_t lookup = {index, 0, NULL};
    obs_source_t *filter_ref;
    pulse_source_t *handle;
    if (source == NULL || source->ptr == NULL || out_filter == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_filter = NULL;
    obs_source_enum_filters(source->ptr, find_filter_by_index, &lookup);
    if (lookup.found == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    filter_ref = obs_source_get_ref(lookup.found);
    if (filter_ref == NULL)
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;
    handle = calloc(1, sizeof(*handle));
    if (handle == NULL) {
        obs_source_release(filter_ref);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }
    handle->owner = source->owner;
    handle->ptr = filter_ref;
    handle->next = source->owner->sources;
    source->owner->sources = handle;
    *out_filter = handle;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_add_filter(
    pulse_source_t *source, pulse_source_t *filter)
{
    if (source == NULL || filter == NULL || source->ptr == NULL || filter->ptr == NULL ||
        source->owner != filter->owner ||
        obs_source_get_type(filter->ptr) != OBS_SOURCE_TYPE_FILTER)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_source_filter_add(source->ptr, filter->ptr);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_remove_filter(
    pulse_source_t *source, pulse_source_t *filter)
{
    if (source == NULL || filter == NULL || source->ptr == NULL || filter->ptr == NULL ||
        source->owner != filter->owner ||
        obs_source_get_type(filter->ptr) != OBS_SOURCE_TYPE_FILTER)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_source_filter_remove(source->ptr, filter->ptr);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_set_filter_index(
    pulse_source_t *source, pulse_source_t *filter, uint32_t index)
{
    if (source == NULL || filter == NULL || source->ptr == NULL || filter->ptr == NULL ||
        source->owner != filter->owner ||
        obs_source_get_type(filter->ptr) != OBS_SOURCE_TYPE_FILTER)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_source_filter_set_index(source->ptr, filter->ptr, index);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_set_name(
    pulse_source_t *source, const char *name)
{
    if (source == NULL || source->ptr == NULL || name == NULL || name[0] == '\0')
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_source_set_name(source->ptr, name);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_clear_program(pulse_engine_t *engine)
{
    if (engine == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED)
        return PULSE_ENGINE_ERROR_NOT_STARTED;
    obs_set_output_source(0, NULL);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_set_program(pulse_scene_t *scene)
{
    if (scene == NULL || scene->ptr == NULL || scene->owner == NULL ||
        scene->owner->state != PULSE_ENGINE_STATE_STARTED)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_set_output_source(0, obs_scene_get_source(scene->ptr));
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_create(
    pulse_engine_t *engine, const char *name, pulse_scene_t **out_scene)
{
    pulse_scene_t *handle;
    obs_scene_t *scene;

    if (out_scene == NULL || name == NULL || name[0] == '\0')
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_scene = NULL;
    if (engine == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->media_configured)
        return PULSE_ENGINE_ERROR_NOT_STARTED;

    handle = calloc(1, sizeof(*handle));
    if (handle == NULL)
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    scene = obs_scene_create(name);
    if (scene == NULL) {
        free(handle);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }
    handle->owner = engine;
    handle->ptr = scene;
    handle->next = engine->scenes;
    engine->scenes = handle;
    *out_scene = handle;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_remove(pulse_scene_t *scene)
{
    if (scene == NULL || scene->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_source_remove(obs_scene_get_source(scene->ptr));
    pulse_engine_scene_release(scene);
    return PULSE_ENGINE_OK;
}

typedef struct scene_item_array {
    obs_sceneitem_t **items;
    size_t count;
    size_t capacity;
    bool failed;
} scene_item_array_t;

static bool collect_scene_item(obs_scene_t *scene, obs_sceneitem_t *item, void *param)
{
    scene_item_array_t *array = param;
    obs_sceneitem_t **grown;
    size_t capacity;
    (void)scene;

    if (array->count == array->capacity) {
        capacity = array->capacity == 0 ? 8 : array->capacity * 2;
        grown = realloc(array->items, capacity * sizeof(*grown));
        if (grown == NULL) {
            array->failed = true;
            return false;
        }
        array->items = grown;
        array->capacity = capacity;
    }
    obs_sceneitem_addref(item);
    array->items[array->count++] = item;
    return true;
}

pulse_engine_result_t pulse_engine_scene_clear(pulse_scene_t *scene)
{
    scene_item_array_t array = {NULL, 0, 0, false};
    size_t index;
    if (scene == NULL || scene->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    obs_scene_enum_items(scene->ptr, collect_scene_item, &array);
    if (array.failed) {
        for (index = 0; index < array.count; ++index)
            obs_sceneitem_release(array.items[index]);
        free(array.items);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }

    for (index = 0; index < array.count; ++index) {
        obs_sceneitem_remove(array.items[index]);
        obs_sceneitem_release(array.items[index]);
    }
    free(array.items);
    return PULSE_ENGINE_OK;
}

void pulse_engine_scene_release(pulse_scene_t *scene)
{
    if (scene == NULL)
        return;
    unlink_scene(scene);
    if (scene->ptr != NULL)
        obs_scene_release(scene->ptr);
    scene->ptr = NULL;
    scene->owner = NULL;
    free(scene);
}

pulse_engine_result_t pulse_engine_scene_get_info(
    const pulse_scene_t *scene, char *name, size_t name_capacity,
    char *uuid, size_t uuid_capacity)
{
    obs_source_t *source;
    if (scene == NULL || scene->ptr == NULL || name == NULL || uuid == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    source = obs_scene_get_source(scene->ptr);
    if (!copy_text(obs_source_get_name(source), name, name_capacity) ||
        !copy_text(obs_source_get_uuid(source), uuid, uuid_capacity))
        return PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_get_name(
    const pulse_scene_t *scene, char *buffer, size_t capacity)
{
    if (scene == NULL || scene->ptr == NULL || buffer == NULL || capacity == 0)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    return copy_text(obs_source_get_name(obs_scene_get_source(scene->ptr)), buffer, capacity)
        ? PULSE_ENGINE_OK : PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL;
}

pulse_engine_result_t pulse_engine_source_create(
    pulse_engine_t *engine, const char *type_id, const char *name,
    const char *settings_json, pulse_source_t **out_source)
{
    pulse_source_t *handle;
    obs_data_t *settings = NULL;
    obs_source_t *source;

    if (out_source == NULL || type_id == NULL || type_id[0] == '\0' ||
        name == NULL || name[0] == '\0')
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_source = NULL;
    if (engine == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->media_configured ||
        !engine->modules_loaded)
        return PULSE_ENGINE_ERROR_INVALID_STATE;

    if (settings_json != NULL) {
        settings = obs_data_create_from_json(settings_json);
        if (settings == NULL)
            return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    }
    handle = calloc(1, sizeof(*handle));
    if (handle == NULL) {
        if (settings != NULL)
            obs_data_release(settings);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }

    source = obs_source_create(type_id, name, settings, NULL);
    if (settings != NULL)
        obs_data_release(settings);
    if (source == NULL) {
        free(handle);
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;
    }
    handle->owner = engine;
    handle->ptr = source;
    handle->next = engine->sources;
    engine->sources = handle;
    *out_source = handle;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_remove(pulse_source_t *source)
{
    if (source == NULL || source->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_source_remove(source->ptr);
    pulse_engine_source_release(source);
    return PULSE_ENGINE_OK;
}

void pulse_engine_source_release(pulse_source_t *source)
{
    if (source == NULL)
        return;
    unlink_source(source);
    if (source->ptr != NULL)
        obs_source_release(source->ptr);
    source->ptr = NULL;
    source->owner = NULL;
    free(source);
}

pulse_engine_result_t pulse_engine_scene_add_source(
    pulse_scene_t *scene, pulse_source_t *source, int64_t *out_item_id)
{
    obs_sceneitem_t *item;
    if (scene == NULL || source == NULL || out_item_id == NULL ||
        scene->ptr == NULL || source->ptr == NULL || scene->owner != source->owner)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    item = obs_scene_add(scene->ptr, source->ptr);
    if (item == NULL)
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;
    *out_item_id = obs_sceneitem_get_id(item);
    return PULSE_ENGINE_OK;
}


typedef struct scene_item_id_lookup {
    int64_t id;
    obs_sceneitem_t *item;
} scene_item_id_lookup_t;

static bool find_scene_item_id(obs_scene_t *scene, obs_sceneitem_t *item, void *param)
{
    scene_item_id_lookup_t *lookup = param;
    (void)scene;
    if (obs_sceneitem_get_id(item) == lookup->id) {
        lookup->item = item;
        return false;
    }
    return true;
}

static obs_sceneitem_t *lookup_scene_item(obs_scene_t *scene, int64_t item_id)
{
    scene_item_id_lookup_t lookup = {item_id, NULL};
    obs_scene_enum_items(scene, find_scene_item_id, &lookup);
    return lookup.item;
}

pulse_engine_result_t pulse_engine_scene_remove_item(pulse_scene_t *scene, int64_t item_id)
{
    obs_sceneitem_t *item;
    if (scene == NULL || scene->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    item = lookup_scene_item(scene->ptr, item_id);
    if (item == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_sceneitem_remove(item);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_set_item_visible(
    pulse_scene_t *scene, int64_t item_id, int visible)
{
    obs_sceneitem_t *item;
    if (scene == NULL || scene->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    item = lookup_scene_item(scene->ptr, item_id);
    if (item == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_sceneitem_set_visible(item, visible != 0);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_set_item_locked(
    pulse_scene_t *scene, int64_t item_id, int locked)
{
    obs_sceneitem_t *item;
    if (scene == NULL || scene->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    item = lookup_scene_item(scene->ptr, item_id);
    if (item == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_sceneitem_set_locked(item, locked != 0);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_set_item_order(
    pulse_scene_t *scene, int64_t item_id, int32_t position)
{
    obs_sceneitem_t *item;
    if (scene == NULL || scene->ptr == NULL || position < 0)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    item = lookup_scene_item(scene->ptr, item_id);
    if (item == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_sceneitem_set_order_position(item, position);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_get_item_source(
    pulse_scene_t *scene, int64_t item_id, pulse_source_t **out_source)
{
    obs_sceneitem_t *item;
    obs_source_t *source_ref;
    pulse_source_t *handle;
    if (scene == NULL || scene->ptr == NULL || out_source == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_source = NULL;
    item = lookup_scene_item(scene->ptr, item_id);
    if (item == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    source_ref = obs_source_get_ref(obs_sceneitem_get_source(item));
    if (source_ref == NULL)
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;
    handle = calloc(1, sizeof(*handle));
    if (handle == NULL) {
        obs_source_release(source_ref);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }
    handle->owner = scene->owner;
    handle->ptr = source_ref;
    handle->next = scene->owner->sources;
    scene->owner->sources = handle;
    *out_source = handle;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_force_item_transform(
    pulse_scene_t *scene, int64_t item_id)
{
    obs_sceneitem_t *item;
    if (scene == NULL || scene->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    item = lookup_scene_item(scene->ptr, item_id);
    if (item == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_sceneitem_force_update_transform(item);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_get_item_box(
    const pulse_scene_t *scene, int64_t item_id, double corners_xy[8])
{
    obs_sceneitem_t *item;
    float matrix[16];
    uint32_t index;
    const float points[8] = {0.0f, 0.0f, 1.0f, 0.0f, 1.0f, 1.0f, 0.0f, 1.0f};

    if (scene == NULL || scene->ptr == NULL || corners_xy == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    item = lookup_scene_item(scene->ptr, item_id);
    if (item == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_sceneitem_get_box_transform(item, (struct matrix4 *)matrix);
    for (index = 0; index < 4; ++index) {
        const float u = points[index * 2];
        const float v = points[index * 2 + 1];
        corners_xy[index * 2] =
            (double)(matrix[0] * u + matrix[4] * v + matrix[12]);
        corners_xy[index * 2 + 1] =
            (double)(matrix[1] * u + matrix[5] * v + matrix[13]);
    }
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_get_item_transform(
    const pulse_scene_t *scene, int64_t item_id, pulse_engine_transform_t *transform)
{
    obs_sceneitem_t *item;
    struct vec2 position;
    struct vec2 scale;
    struct vec2 bounds;
    struct obs_sceneitem_crop crop;

    if (scene == NULL || scene->ptr == NULL || transform == NULL ||
        transform->struct_size < sizeof(*transform))
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    item = lookup_scene_item(scene->ptr, item_id);
    if (item == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    obs_sceneitem_get_pos(item, &position);
    obs_sceneitem_get_scale(item, &scale);
    obs_sceneitem_get_bounds(item, &bounds);
    obs_sceneitem_get_crop(item, &crop);
    transform->position_x = position.x;
    transform->position_y = position.y;
    transform->scale_x = scale.x;
    transform->scale_y = scale.y;
    transform->rotation = obs_sceneitem_get_rot(item);
    transform->alignment = obs_sceneitem_get_alignment(item);
    transform->bounds_type = (int32_t)obs_sceneitem_get_bounds_type(item);
    transform->bounds_alignment = obs_sceneitem_get_bounds_alignment(item);
    transform->bounds_crop = obs_sceneitem_get_bounds_crop(item) ? 1 : 0;
    transform->bounds_width = bounds.x;
    transform->bounds_height = bounds.y;
    transform->crop_left = crop.left;
    transform->crop_top = crop.top;
    transform->crop_right = crop.right;
    transform->crop_bottom = crop.bottom;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_set_item_transform(
    pulse_scene_t *scene, int64_t item_id, const pulse_engine_transform_t *transform)
{
    obs_sceneitem_t *item;
    struct vec2 position;
    struct vec2 scale;
    struct vec2 bounds;
    struct obs_sceneitem_crop crop;

    if (scene == NULL || scene->ptr == NULL || transform == NULL ||
        transform->struct_size < sizeof(*transform))
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    item = lookup_scene_item(scene->ptr, item_id);
    if (item == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    position.x = (float)transform->position_x;
    position.y = (float)transform->position_y;
    scale.x = (float)transform->scale_x;
    scale.y = (float)transform->scale_y;
    bounds.x = (float)transform->bounds_width;
    bounds.y = (float)transform->bounds_height;
    crop.left = transform->crop_left;
    crop.top = transform->crop_top;
    crop.right = transform->crop_right;
    crop.bottom = transform->crop_bottom;

    obs_sceneitem_set_pos(item, &position);
    obs_sceneitem_set_scale(item, &scale);
    obs_sceneitem_set_rot(item, (float)transform->rotation);
    obs_sceneitem_set_alignment(item, transform->alignment);
    obs_sceneitem_set_bounds_type(item, (enum obs_bounds_type)transform->bounds_type);
    obs_sceneitem_set_bounds_alignment(item, transform->bounds_alignment);
    obs_sceneitem_set_bounds_crop(item, transform->bounds_crop != 0);
    obs_sceneitem_set_bounds(item, &bounds);
    obs_sceneitem_set_crop(item, &crop);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_update_json(
    pulse_source_t *source, const char *settings_json)
{
    obs_data_t *settings;
    if (source == NULL || source->ptr == NULL || settings_json == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    settings = obs_data_create_from_json(settings_json);
    if (settings == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_source_update(source->ptr, settings);
    obs_data_release(settings);
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_click_property_button(
    pulse_source_t *source, const char *property_name, int *out_clicked)
{
    obs_properties_t *properties;
    obs_property_t *property;
    bool clicked;

    if (out_clicked == NULL || source == NULL || source->ptr == NULL ||
        property_name == NULL || property_name[0] == '\0')
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    *out_clicked = 0;

    properties = obs_source_properties(source->ptr);
    if (properties == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    property = obs_properties_get(properties, property_name);
    if (property == NULL || obs_property_get_type(property) != OBS_PROPERTY_BUTTON) {
        obs_properties_destroy(properties);
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    }

    clicked = obs_property_button_clicked(property, source->ptr);
    obs_properties_destroy(properties);
    *out_clicked = clicked ? 1 : 0;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_source_get_info(
    const pulse_source_t *source, char *name, size_t name_capacity,
    char *type_id, size_t type_capacity, char *uuid, size_t uuid_capacity)
{
    if (source == NULL || source->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (!copy_text(obs_source_get_name(source->ptr), name, name_capacity) ||
        !copy_text(obs_source_get_id(source->ptr), type_id, type_capacity) ||
        !copy_text(obs_source_get_uuid(source->ptr), uuid, uuid_capacity))
        return PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_get_item_count(
    const pulse_scene_t *scene, uint32_t *out_count)
{
    scene_item_lookup_t lookup = {UINT32_MAX, 0, NULL, 0};
    if (scene == NULL || scene->ptr == NULL || out_count == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_scene_enum_items(scene->ptr, count_scene_items, &lookup);
    *out_count = lookup.count;
    return PULSE_ENGINE_OK;
}

pulse_engine_result_t pulse_engine_scene_get_item(
    const pulse_scene_t *scene, uint32_t index, int64_t *out_item_id,
    char *source_name, size_t source_name_capacity,
    char *source_type, size_t source_type_capacity,
    char *source_uuid, size_t source_uuid_capacity,
    int *out_order_position, int *out_visible, int *out_locked)
{
    scene_item_lookup_t lookup = {index, 0, NULL, 0};
    obs_sceneitem_t *item;
    obs_source_t *source;
    if (scene == NULL || scene->ptr == NULL || out_item_id == NULL ||
        source_name == NULL || source_type == NULL || source_uuid == NULL ||
        out_order_position == NULL || out_visible == NULL || out_locked == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    obs_scene_enum_items(scene->ptr, find_scene_item, &lookup);
    item = lookup.item;
    if (item == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    source = obs_sceneitem_get_source(item);
    if (!copy_text(obs_source_get_name(source), source_name, source_name_capacity) ||
        !copy_text(obs_source_get_id(source), source_type, source_type_capacity) ||
        !copy_text(obs_source_get_uuid(source), source_uuid, source_uuid_capacity))
        return PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL;
    *out_item_id = obs_sceneitem_get_id(item);
    *out_order_position = obs_sceneitem_get_order_position(item);
    *out_visible = obs_sceneitem_visible(item) ? 1 : 0;
    *out_locked = obs_sceneitem_locked(item) ? 1 : 0;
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
