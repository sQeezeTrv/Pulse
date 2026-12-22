#include "engine_internal.h"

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
