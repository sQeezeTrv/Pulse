#include "engine_internal.h"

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

pulse_engine_result_t pulse_engine_encoder_get_caps(
    pulse_engine_t *engine, const char *type_id, uint32_t *out_caps)
{
    size_t index = 0;
    const char *registered_id = NULL;

    if (engine == NULL || type_id == NULL || type_id[0] == '\0' || out_caps == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->modules_loaded)
        return PULSE_ENGINE_ERROR_INVALID_STATE;

    while (obs_enum_encoder_types(index, &registered_id)) {
        if (strcmp(registered_id, type_id) == 0) {
            *out_caps = obs_get_encoder_caps(type_id);
            return PULSE_ENGINE_OK;
        }
        ++index;
    }

    return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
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
    pulse_scene_t *handle;
    obs_scene_t *scene_ref;

    if (engine == NULL || out_scene == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_scene = NULL;
    for (scene = engine->scenes; scene != NULL && index > 0; scene = scene->next)
        --index;
    if (scene == NULL || scene->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    scene_ref = obs_scene_get_ref(scene->ptr);
    if (scene_ref == NULL)
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;
    handle = calloc(1, sizeof(*handle));
    if (handle == NULL) {
        obs_scene_release(scene_ref);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }

    handle->owner = engine;
    handle->ptr = scene_ref;
    handle->next = engine->scenes;
    engine->scenes = handle;
    *out_scene = handle;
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
    pulse_source_t *handle;
    obs_source_t *source_ref;

    if (engine == NULL || out_source == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_source = NULL;
    for (source = engine->sources; source != NULL && index > 0; source = source->next)
        --index;
    if (source == NULL || source->ptr == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;

    source_ref = obs_source_get_ref(source->ptr);
    if (source_ref == NULL)
        return PULSE_ENGINE_ERROR_STARTUP_FAILED;
    handle = calloc(1, sizeof(*handle));
    if (handle == NULL) {
        obs_source_release(source_ref);
        return PULSE_ENGINE_ERROR_OUT_OF_MEMORY;
    }

    handle->owner = engine;
    handle->ptr = source_ref;
    handle->next = engine->sources;
    engine->sources = handle;
    *out_source = handle;
    return PULSE_ENGINE_OK;
}


pulse_engine_result_t pulse_engine_source_name_exists(
    pulse_engine_t *engine, const char *name, int *out_exists)
{
    obs_source_t *source;

    if (engine == NULL || name == NULL || name[0] == '\0' || out_exists == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (engine->state != PULSE_ENGINE_STATE_STARTED)
        return PULSE_ENGINE_ERROR_NOT_STARTED;

    source = obs_get_source_by_name(name);
    *out_exists = source != NULL;
    if (source != NULL)
        obs_source_release(source);
    return PULSE_ENGINE_OK;
}
