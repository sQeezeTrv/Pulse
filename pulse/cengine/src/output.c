#include "engine_internal.h"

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
    video_t *video = NULL;
    audio_t *audio = NULL;
    if (engine == NULL || type_id == NULL || name == NULL || out_encoder == NULL ||
        (kind != PULSE_ENGINE_ENCODER_VIDEO && kind != PULSE_ENGINE_ENCODER_AUDIO))
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    *out_encoder = NULL;
    if (engine->state != PULSE_ENGINE_STATE_STARTED || !engine->media_configured ||
        !engine->modules_loaded)
        return PULSE_ENGINE_ERROR_INVALID_STATE;
    if (kind == PULSE_ENGINE_ENCODER_VIDEO) {
        video = obs_get_video();
        if (video == NULL)
            return PULSE_ENGINE_ERROR_INVALID_STATE;
    } else {
        audio = obs_get_audio();
        if (audio == NULL)
            return PULSE_ENGINE_ERROR_INVALID_STATE;
    }
    settings = settings_from_json(settings_json);
    if (settings == NULL)
        return PULSE_ENGINE_ERROR_INVALID_ARGUMENT;
    if (kind == PULSE_ENGINE_ENCODER_VIDEO) {
        encoder = obs_video_encoder_create(type_id, name, settings, NULL);
        if (encoder != NULL)
            obs_encoder_set_video(encoder, video);
    } else {
        encoder = obs_audio_encoder_create(type_id, name, settings, mixer_index, NULL);
        if (encoder != NULL)
            obs_encoder_set_audio(encoder, audio);
    }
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
