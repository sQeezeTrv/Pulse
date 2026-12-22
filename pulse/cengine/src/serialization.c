#include "engine_internal.h"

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
