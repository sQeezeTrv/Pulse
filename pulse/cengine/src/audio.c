#include "engine_internal.h"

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
#if defined(PULSE_HAVE_OBS_SOURCE_MONITORING_ENABLED)
    *out_monitoring = obs_source_get_monitoring_enabled(source->ptr) ? 1 : 0;
#else
    *out_monitoring = obs_source_get_monitoring_type(source->ptr) != OBS_MONITORING_TYPE_NONE;
#endif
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
#if defined(PULSE_HAVE_OBS_SOURCE_MONITORING_ENABLED)
    obs_source_set_monitoring_enabled(source->ptr, enabled != 0);
#else
    obs_source_set_monitoring_type(
        source->ptr,
        enabled ? OBS_MONITORING_TYPE_MONITOR_AND_OUTPUT : OBS_MONITORING_TYPE_NONE
    );
#endif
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
