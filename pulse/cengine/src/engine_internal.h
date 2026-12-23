#ifndef PULSE_ENGINE_INTERNAL_H
#define PULSE_ENGINE_INTERNAL_H

#include "pulse_engine.h"

#include <obs.h>
#include <obs-audio-controls.h>
#include <obs-properties.h>
#include <obs-nix-platform.h>
#include <graphics/matrix4.h>
#include <media-io/audio-io.h>
#include <media-io/video-io.h>
#include <util/base.h>

#include <stdbool.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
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

typedef struct scene_item_lookup {
    uint32_t target;
    uint32_t index;
    obs_sceneitem_t *item;
    uint32_t count;
} scene_item_lookup_t;

obs_data_t *settings_from_json(const char *settings_json);

/* Shared private helpers; hidden from the public dynamic-library ABI. */
char *copy_string(const char *value);
char *copy_module_binary_path(const char *value);
bool is_qt_frontend_module(const char *name);
void meter_updated(void *param, const float magnitude[MAX_AUDIO_CHANNELS],
    const float peak[MAX_AUDIO_CHANNELS], const float input_peak[MAX_AUDIO_CHANNELS]);
void remove_registered_sources(pulse_engine_t *engine);
void release_scene_source_objects(pulse_engine_t *engine);
void release_all_objects(pulse_engine_t *engine);
void unlink_output(pulse_output_t *output);
void unlink_encoder(pulse_encoder_t *encoder);
void unlink_service(pulse_service_t *service);
void unlink_meter(pulse_audio_meter_t *meter);
void unlink_fader(pulse_audio_fader_t *fader);
void unlink_scene(pulse_scene_t *scene);
void unlink_source(pulse_source_t *source);
bool copy_text(const char *value, char *buffer, size_t capacity);
bool find_scene_item(obs_scene_t *scene, obs_sceneitem_t *item, void *param);
bool count_scene_items(obs_scene_t *scene, obs_sceneitem_t *item, void *param);

#endif
