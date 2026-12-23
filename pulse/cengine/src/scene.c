#include "engine_internal.h"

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
#ifdef PULSE_HAVE_OBS_SCENEITEM_BOUNDS_CROP
    transform->bounds_crop = obs_sceneitem_get_bounds_crop(item) ? 1 : 0;
#else
    transform->bounds_crop = 0;
#endif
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
#ifdef PULSE_HAVE_OBS_SCENEITEM_BOUNDS_CROP
    obs_sceneitem_set_bounds_crop(item, transform->bounds_crop != 0);
#endif
    obs_sceneitem_set_bounds(item, &bounds);
    obs_sceneitem_set_crop(item, &crop);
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
