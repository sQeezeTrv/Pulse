#include "engine_internal.h"

/*
 * libobs has a process-global context, not one independent context per
 * pulse_engine_t. All lifecycle calls are therefore serialized by the host.
 * A future ABI revision can add an internal mutex/event dispatcher.
 */

char * copy_string(const char *value)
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

char * copy_module_binary_path(const char *value)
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

bool is_qt_frontend_module(const char *name)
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

void meter_updated(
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

void remove_registered_sources(pulse_engine_t *engine)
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

void release_scene_source_objects(pulse_engine_t *engine)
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

void release_all_objects(pulse_engine_t *engine)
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

void unlink_output(pulse_output_t *output)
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

void unlink_encoder(pulse_encoder_t *encoder)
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

void unlink_service(pulse_service_t *service)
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

void unlink_meter(pulse_audio_meter_t *meter)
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

void unlink_fader(pulse_audio_fader_t *fader)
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

void unlink_scene(pulse_scene_t *scene)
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

void unlink_source(pulse_source_t *source)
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

bool copy_text(const char *value, char *buffer, size_t capacity)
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

bool find_scene_item(obs_scene_t *scene, obs_sceneitem_t *item, void *param)
{
    scene_item_lookup_t *lookup = param;
    (void)scene;
    if (lookup->target != UINT32_MAX && lookup->index == lookup->target)
        lookup->item = item;
    ++lookup->index;
    ++lookup->count;
    return lookup->item == NULL;
}

bool count_scene_items(obs_scene_t *scene, obs_sceneitem_t *item, void *param)
{
    scene_item_lookup_t *lookup = param;
    (void)scene;
    (void)item;
    ++lookup->count;
    return true;
}

