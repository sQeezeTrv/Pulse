#ifndef PULSE_ENGINE_H
#define PULSE_ENGINE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PULSE_ENGINE_ABI_VERSION 7u

#if defined(_WIN32)
#  if defined(PULSE_ENGINE_BUILD)
#    define PULSE_ENGINE_API __declspec(dllexport)
#  else
#    define PULSE_ENGINE_API __declspec(dllimport)
#  endif
#else
#  define PULSE_ENGINE_API __attribute__((visibility("default")))
#endif

typedef struct pulse_engine pulse_engine_t;
typedef struct pulse_scene pulse_scene_t;
typedef struct pulse_source pulse_source_t;
typedef struct pulse_audio_meter pulse_audio_meter_t;
typedef struct pulse_audio_fader pulse_audio_fader_t;
typedef struct pulse_output pulse_output_t;
typedef struct pulse_encoder pulse_encoder_t;
typedef struct pulse_service pulse_service_t;

typedef enum pulse_engine_result {
    PULSE_ENGINE_OK = 0,
    PULSE_ENGINE_ERROR_INVALID_ARGUMENT = 1,
    PULSE_ENGINE_ERROR_OUT_OF_MEMORY = 2,
    PULSE_ENGINE_ERROR_ALREADY_INITIALIZED = 3,
    PULSE_ENGINE_ERROR_STARTUP_FAILED = 4,
    PULSE_ENGINE_ERROR_NOT_STARTED = 5,
    PULSE_ENGINE_ERROR_BUFFER_TOO_SMALL = 6,
    PULSE_ENGINE_ERROR_VIDEO_INIT_FAILED = 7,
    PULSE_ENGINE_ERROR_AUDIO_INIT_FAILED = 8,
    PULSE_ENGINE_ERROR_INVALID_STATE = 9,
    PULSE_ENGINE_ERROR_MODULE_LOAD_FAILED = 10
} pulse_engine_result_t;

typedef enum pulse_engine_state {
    PULSE_ENGINE_STATE_CREATED = 0,
    PULSE_ENGINE_STATE_STARTED = 1,
    PULSE_ENGINE_STATE_STOPPED = 2
} pulse_engine_state_t;

typedef enum pulse_engine_scale_type {
    PULSE_ENGINE_SCALE_DISABLE = 0,
    PULSE_ENGINE_SCALE_POINT = 1,
    PULSE_ENGINE_SCALE_BICUBIC = 2,
    PULSE_ENGINE_SCALE_BILINEAR = 3,
    PULSE_ENGINE_SCALE_LANCZOS = 4,
    PULSE_ENGINE_SCALE_AREA = 5
} pulse_engine_scale_type_t;

#define PULSE_ENGINE_MAX_AUDIO_CHANNELS 8u

typedef enum pulse_engine_encoder_kind {
    PULSE_ENGINE_ENCODER_VIDEO = 0,
    PULSE_ENGINE_ENCODER_AUDIO = 1
} pulse_engine_encoder_kind_t;

typedef enum pulse_engine_fader_type {
    PULSE_ENGINE_FADER_CUBIC = 0,
    PULSE_ENGINE_FADER_IEC = 1,
    PULSE_ENGINE_FADER_LOG = 2
} pulse_engine_fader_type_t;

typedef enum pulse_engine_peak_type {
    PULSE_ENGINE_PEAK_SAMPLE = 0,
    PULSE_ENGINE_PEAK_TRUE = 1
} pulse_engine_peak_type_t;

typedef enum pulse_engine_type_category {
    PULSE_ENGINE_TYPE_INPUT = 0,
    PULSE_ENGINE_TYPE_FILTER = 1,
    PULSE_ENGINE_TYPE_TRANSITION = 2,
    PULSE_ENGINE_TYPE_OUTPUT = 3,
    PULSE_ENGINE_TYPE_ENCODER = 4,
    PULSE_ENGINE_TYPE_SERVICE = 5
} pulse_engine_type_category_t;

typedef enum pulse_engine_speakers {
    PULSE_ENGINE_SPEAKERS_MONO = 1,
    PULSE_ENGINE_SPEAKERS_STEREO = 2
} pulse_engine_speakers_t;

typedef enum pulse_engine_nix_platform {
    PULSE_ENGINE_NIX_PLATFORM_UNCHANGED = -1,
    PULSE_ENGINE_NIX_PLATFORM_INVALID = 0,
    PULSE_ENGINE_NIX_PLATFORM_X11_EGL = 1,
    PULSE_ENGINE_NIX_PLATFORM_WAYLAND = 2
} pulse_engine_nix_platform_t;

/*
 * First native media configuration. NV12 is currently the only supported
 * output format because it matches the existing Pulse runtime.
 *
 * graphics_module must name an installed libobs graphics module, normally
 * "libobs-opengl" on Linux. The engine keeps its copy alive until shutdown
 * because libobs may retain the pointer supplied in obs_video_info.
 *
 * nix_platform is PULSE_ENGINE_NIX_PLATFORM_UNCHANGED on non-Unix hosts or
 * when the host does not need to override libobs platform detection.
 */
typedef struct pulse_engine_media_config {
    uint32_t struct_size;
    const char *graphics_module;
    uint32_t base_width;
    uint32_t base_height;
    uint32_t output_width;
    uint32_t output_height;
    uint32_t fps_num;
    uint32_t fps_den;
    uint32_t sample_rate;
    pulse_engine_scale_type_t scale_type;
    pulse_engine_speakers_t speakers;
    pulse_engine_nix_platform_t nix_platform;
} pulse_engine_media_config_t;

/*
 * A single OBS plugin discovered by the host/launcher.
 *
 * name is the exact key used by obs_get_module(). On most platforms this is
 * the module filename without its extension. binary_path is the full path
 * to the plugin binary. data_path may be NULL when the plugin has no data.
 */
typedef struct pulse_engine_module {
    uint32_t struct_size;
    const char *name;
    const char *binary_path;
    const char *data_path;
} pulse_engine_module_t;

/* Summary of one module-loading pass. All counters are counts, not booleans. */
typedef struct pulse_engine_module_summary {
    uint32_t struct_size;
    uint32_t discovered;
    uint32_t loaded;
    uint32_t already_loaded;
    uint32_t skipped;
    uint32_t failed;
} pulse_engine_module_summary_t;

/*
 * Creates a Pulse engine handle. This does not initialize libobs.
 * A NULL locale selects "ru-RU". module_config_path may be NULL.
 */
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_create(
    const char *locale,
    const char *module_config_path,
    pulse_engine_t **out_engine
);

/* Initializes the process-global libobs context. Calls must be serialized. */
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_start(pulse_engine_t *engine);

/*
 * Initializes libobs video and audio using Pulse settings. This is a
 * one-shot operation for a started engine. On failure, the partially
 * initialized libobs context is shut down and the engine becomes stopped.
 */
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_configure_media(
    pulse_engine_t *engine,
    const pulse_engine_media_config_t *config
);

/*
 * Loads the plugin binaries supplied by the host. Call only after media
 * initialization. The engine opens and initializes each module, skips known
 * Qt frontend-only plugins, then calls obs_post_load_modules().
 *
 * Individual plugin failures do not abort the pass: the summary is filled,
 * the failure is logged by libobs, and MODULE_LOAD_FAILED is returned if any
 * plugin failed. A zero module_count is valid and still completes the
 * post-load notification.
 */
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_reset_video(
    pulse_engine_t *engine, const pulse_engine_media_config_t *config);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_reset_audio(
    pulse_engine_t *engine, uint32_t sample_rate, pulse_engine_speakers_t speakers);
/*
 * Raw video callback bridge. The callback runs on libobs' video thread.
 * frame is an opaque pointer to libobs struct video_data and is valid only
 * for the duration of the callback. The callback must not retain it; copy
 * required plane data before returning. Remove the callback before resetting
 * video. The engine also removes it automatically during shutdown.
 */
typedef void (*pulse_engine_raw_video_callback_t)(
    void *param, const void *frame);

PULSE_ENGINE_API pulse_engine_result_t pulse_engine_add_raw_video_callback(
    pulse_engine_t *engine, uint32_t width, uint32_t height,
    uint32_t frame_rate_divisor,
    pulse_engine_raw_video_callback_t callback, void *param);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_remove_raw_video_callback(
    pulse_engine_t *engine);

PULSE_ENGINE_API pulse_engine_result_t pulse_engine_get_runtime_stats(
    pulse_engine_t *engine, double *out_fps, uint64_t *out_frame_time_ns,
    uint32_t *out_lagged_frames, uint32_t *out_total_frames);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_load_modules(
    pulse_engine_t *engine,
    const pulse_engine_module_t *modules,
    uint32_t module_count,
    pulse_engine_module_summary_t *summary
);

/* Shuts down libobs if this handle successfully started it. */
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_shutdown(pulse_engine_t *engine);

/*
 * Performs shutdown before freeing the handle. If shutdown cannot detach an
 * active callback, the handle is retained rather than freeing live callback
 * state; the caller should retry shutdown.
 */
PULSE_ENGINE_API void pulse_engine_destroy(pulse_engine_t *engine);

PULSE_ENGINE_API pulse_engine_state_t pulse_engine_get_state(const pulse_engine_t *engine);
PULSE_ENGINE_API unsigned int pulse_engine_get_abi_version(void);

/*
 * Copies the current libobs version string into caller-owned storage.
 * Returns BUFFER_TOO_SMALL when capacity is insufficient.
 */
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_get_obs_version(
    const pulse_engine_t *engine,
    char *buffer,
    size_t capacity
);

typedef struct pulse_engine_transform {
    uint32_t struct_size;
    double position_x;
    double position_y;
    double scale_x;
    double scale_y;
    double rotation;
    uint32_t alignment;
    int32_t bounds_type;
    uint32_t bounds_alignment;
    int32_t bounds_crop;
    double bounds_width;
    double bounds_height;
    int32_t crop_left;
    int32_t crop_top;
    int32_t crop_right;
    int32_t crop_bottom;
} pulse_engine_transform_t;

/*
 * Scene/source handles are opaque and owned by the engine. They are
 * automatically invalidated when the engine shuts down. Callers may release
 * them earlier; release functions accept NULL.
 *
 * The host must serialize engine API calls that create, mutate, enumerate or
 * release handles. The C handle registries are not internally locked. The
 * libobs may invoke raw-video and audio-meter callbacks concurrently on
 * its own threads. These callbacks only touch callback-owned state and must
 * not call back into the engine API.
 */
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_type_count(
    pulse_engine_t *engine, pulse_engine_type_category_t category, uint32_t *out_count);
/*
 * out_flags contains OBS source output flags for input/filter/transition
 * categories, encoder kind (0=audio, 1=video) for encoders, and zero for
 * output/service categories.
 */
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_type_get(
    pulse_engine_t *engine, pulse_engine_type_category_t category, uint32_t index,
    char *type_id, size_t type_capacity,
    char *display_name, size_t display_name_capacity,
    uint32_t *out_flags);

/* Raw libobs encoder capability bits; used to hide deprecated/internal encoders. */
#define PULSE_ENGINE_ENCODER_CAP_DEPRECATED (1u << 0)
#define PULSE_ENGINE_ENCODER_CAP_INTERNAL   (1u << 3)

PULSE_ENGINE_API pulse_engine_result_t pulse_engine_encoder_get_caps(
    pulse_engine_t *engine, const char *type_id, uint32_t *out_caps);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_input_type_count(
    pulse_engine_t *engine, uint32_t *out_count);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_input_type_get(
    pulse_engine_t *engine, uint32_t index,
    char *type_id, size_t type_capacity,
    char *unversioned_id, size_t unversioned_capacity,
    char *display_name, size_t display_name_capacity,
    uint32_t *out_flags);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_clear_program(pulse_engine_t *engine);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_set_program(
    pulse_scene_t *scene);

PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_create(
    pulse_engine_t *engine, const char *name, pulse_scene_t **out_scene);
PULSE_ENGINE_API void pulse_engine_scene_release(pulse_scene_t *scene);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_remove(pulse_scene_t *scene);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_clear(pulse_scene_t *scene);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_get_info(
    const pulse_scene_t *scene, char *name, size_t name_capacity,
    char *uuid, size_t uuid_capacity);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_get_name(
    const pulse_scene_t *scene, char *buffer, size_t capacity);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_create(
    pulse_engine_t *engine, const char *type_id, const char *name,
    const char *settings_json, pulse_source_t **out_source);
PULSE_ENGINE_API void pulse_engine_source_release(pulse_source_t *source);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_remove(pulse_source_t *source);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_add_source(
    pulse_scene_t *scene, pulse_source_t *source, int64_t *out_item_id);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_remove_item(
    pulse_scene_t *scene, int64_t item_id);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_set_item_visible(
    pulse_scene_t *scene, int64_t item_id, int visible);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_set_item_locked(
    pulse_scene_t *scene, int64_t item_id, int locked);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_get_item_count(
    const pulse_scene_t *scene, uint32_t *out_count);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_set_item_order(
    pulse_scene_t *scene, int64_t item_id, int32_t position);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_get_item_source(
    pulse_scene_t *scene, int64_t item_id, pulse_source_t **out_source);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_force_item_transform(
    pulse_scene_t *scene, int64_t item_id);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_get_item_box(
    const pulse_scene_t *scene, int64_t item_id, double corners_xy[8]);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_get_item_transform(
    const pulse_scene_t *scene, int64_t item_id, pulse_engine_transform_t *transform);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_set_item_transform(
    pulse_scene_t *scene, int64_t item_id, const pulse_engine_transform_t *transform);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_count(
    pulse_engine_t *engine, uint32_t *out_count);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_get(
    pulse_engine_t *engine, uint32_t index, pulse_scene_t **out_scene);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_count(
    pulse_engine_t *engine, uint32_t *out_count);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_get(
    pulse_engine_t *engine, uint32_t index, pulse_source_t **out_source);
/* Query a source name without exposing or transferring a libobs reference. */
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_name_exists(
    pulse_engine_t *engine, const char *name, int *out_exists);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_save_sources_json(
    pulse_engine_t *engine, char *buffer, size_t capacity);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_load_sources_json(
    pulse_engine_t *engine, const char *json,
    uint32_t *out_scene_count, uint32_t *out_source_count);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_clear_sources(
    pulse_engine_t *engine);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_set_name(
    pulse_scene_t *scene, const char *name);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_duplicate(
    pulse_scene_t *scene, const char *new_name, int copy_sources,
    pulse_scene_t **out_scene);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_add_scene(
    pulse_scene_t *scene, pulse_scene_t *nested_scene, int64_t *out_item_id);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_duplicate(
    pulse_source_t *source, const char *new_name, pulse_source_t **out_source);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_load_json(
    pulse_engine_t *engine, const char *source_json, pulse_source_t **out_source);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_save_json(
    const pulse_source_t *source, char *buffer, size_t capacity);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_output_create(
    pulse_engine_t *engine, const char *type_id, const char *name,
    const char *settings_json, pulse_output_t **out_output);
PULSE_ENGINE_API void pulse_engine_output_release(pulse_output_t *output);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_encoder_create(
    pulse_engine_t *engine, pulse_engine_encoder_kind_t kind,
    const char *type_id, const char *name, const char *settings_json,
    uint32_t mixer_index, pulse_encoder_t **out_encoder);
PULSE_ENGINE_API void pulse_engine_encoder_release(pulse_encoder_t *encoder);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_service_create(
    pulse_engine_t *engine, const char *type_id, const char *name,
    const char *settings_json, pulse_service_t **out_service);
PULSE_ENGINE_API void pulse_engine_service_release(pulse_service_t *service);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_output_set_video_encoder(
    pulse_output_t *output, pulse_encoder_t *encoder);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_output_set_audio_encoder(
    pulse_output_t *output, pulse_encoder_t *encoder, uint32_t mixer_index);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_output_set_service(
    pulse_output_t *output, pulse_service_t *service);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_output_set_reconnect(
    pulse_output_t *output, int retry_count, int retry_seconds);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_output_start(pulse_output_t *output);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_output_stop(pulse_output_t *output);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_output_force_stop(pulse_output_t *output);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_output_get_stats(
    pulse_output_t *output, int *out_active, int *out_reconnecting,
    uint64_t *out_total_bytes, int *out_frames_dropped,
    int *out_total_frames, float *out_congestion,
    char *last_error, size_t last_error_capacity);

PULSE_ENGINE_API pulse_engine_result_t pulse_engine_set_audio_channel(
    pulse_engine_t *engine, uint32_t channel, pulse_source_t *source);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_get_balance(
    const pulse_source_t *source, float *out_balance);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_set_balance(
    pulse_source_t *source, float balance);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_get_sync_offset(
    const pulse_source_t *source, int64_t *out_offset_ns);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_set_sync_offset(
    pulse_source_t *source, int64_t offset_ns);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_get_audio_state(
    const pulse_source_t *source, int *out_muted, int *out_monitoring,
    uint32_t *out_mixers, float *out_volume);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_get_dimensions(
    const pulse_source_t *source, uint32_t *out_width, uint32_t *out_height);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_set_muted(
    pulse_source_t *source, int muted);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_set_monitoring(
    pulse_source_t *source, int enabled);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_set_mixers(
    pulse_source_t *source, uint32_t mixers);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_set_volume(
    pulse_source_t *source, float volume);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_audio_monitoring_available(
    pulse_engine_t *engine, int *out_available);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_audio_monitoring_device_count(
    pulse_engine_t *engine, uint32_t *out_count);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_audio_monitoring_device_get(
    pulse_engine_t *engine, uint32_t index,
    char *name, size_t name_capacity, char *device_id, size_t id_capacity);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_audio_monitoring_set(
    pulse_engine_t *engine, const char *name, const char *device_id);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_audio_meter_create(
    pulse_source_t *source, pulse_engine_fader_type_t mapping,
    pulse_engine_peak_type_t peak_type, pulse_audio_meter_t **out_meter);
PULSE_ENGINE_API void pulse_engine_audio_meter_release(pulse_audio_meter_t *meter);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_audio_meter_get_levels(
    const pulse_audio_meter_t *meter, float *magnitude, float *peak,
    float *input_peak, uint32_t channel_capacity, uint32_t *out_channels);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_audio_meter_set_peak_type(
    pulse_audio_meter_t *meter, pulse_engine_peak_type_t peak_type);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_audio_fader_create(
    pulse_source_t *source, pulse_engine_fader_type_t type,
    pulse_audio_fader_t **out_fader);
PULSE_ENGINE_API void pulse_engine_audio_fader_release(pulse_audio_fader_t *fader);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_audio_fader_set_db(
    pulse_audio_fader_t *fader, float db);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_audio_fader_set_deflection(
    pulse_audio_fader_t *fader, float deflection);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_audio_fader_get(
    const pulse_audio_fader_t *fader, float *out_db, float *out_deflection);

PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_properties_json(
    pulse_engine_t *engine, const char *type_id, const char *settings_json,
    char *buffer, size_t capacity);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_get_settings_json(
    const pulse_source_t *source, char *buffer, size_t capacity);
/* Invoke a source property's button callback. out_clicked is nonzero when
 * the callback reports that the property layout should be refreshed. */
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_click_property_button(
    pulse_source_t *source, const char *property_name, int *out_clicked);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_defaults_json(
    pulse_engine_t *engine, const char *type_id, char *buffer, size_t capacity);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_transition_set_source(
    pulse_source_t *transition, pulse_scene_t *scene);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_transition_start(
    pulse_source_t *transition, pulse_scene_t *scene, uint32_t duration_ms);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_transition_set_size(
    pulse_source_t *transition, uint32_t width, uint32_t height);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_transition_set_program(
    pulse_source_t *transition);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_output_flags(
    const pulse_source_t *source, uint32_t *out_flags);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_get_enabled(
    const pulse_source_t *source, int *out_enabled);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_set_enabled(
    pulse_source_t *source, int enabled);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_filter_count(
    const pulse_source_t *source, uint32_t *out_count);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_filter_get(
    pulse_source_t *source, uint32_t index, pulse_source_t **out_filter);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_add_filter(
    pulse_source_t *source, pulse_source_t *filter);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_remove_filter(
    pulse_source_t *source, pulse_source_t *filter);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_set_filter_index(
    pulse_source_t *source, pulse_source_t *filter, uint32_t index);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_set_name(
    pulse_source_t *source, const char *name);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_update_json(
    pulse_source_t *source, const char *settings_json);
PULSE_ENGINE_API pulse_engine_result_t pulse_engine_source_get_info(
    const pulse_source_t *source, char *name, size_t name_capacity,
    char *type_id, size_t type_capacity, char *uuid, size_t uuid_capacity);

PULSE_ENGINE_API pulse_engine_result_t pulse_engine_scene_get_item(
    const pulse_scene_t *scene, uint32_t index, int64_t *out_item_id,
    char *source_name, size_t source_name_capacity,
    char *source_type, size_t source_type_capacity,
    char *source_uuid, size_t source_uuid_capacity,
    int *out_order_position, int *out_visible, int *out_locked);

PULSE_ENGINE_API const char *pulse_engine_result_string(pulse_engine_result_t result);

#ifdef __cplusplus
}
#endif

#endif
