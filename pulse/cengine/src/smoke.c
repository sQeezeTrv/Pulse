#include "pulse_engine.h"

#include <stdio.h>
#include <string.h>

static int fail(const char *step, pulse_engine_result_t result)
{
    fprintf(stderr, "%s: %s\n", step, pulse_engine_result_string(result));
    return 1;
}

int main(void)
{
    pulse_engine_t *first = NULL;
    pulse_engine_t *second = NULL;
    pulse_engine_result_t result;
    pulse_engine_media_config_t media;
    char version[64];
    uint32_t encoder_caps = 0;

    if (pulse_engine_get_abi_version() != PULSE_ENGINE_ABI_VERSION) {
        fprintf(stderr, "C Engine ABI version mismatch\\n");
        return 1;
    }

    result = pulse_engine_create("ru-RU", NULL, &first);
    if (result != PULSE_ENGINE_OK)
        return fail("create first", result);

    result = pulse_engine_create("en-US", NULL, &second);
    if (result != PULSE_ENGINE_OK) {
        pulse_engine_destroy(first);
        return fail("create second", result);
    }

    memset(&media, 0, sizeof(media));
    media.struct_size = (uint32_t)sizeof(media);

    result = pulse_engine_configure_media(first, &media);
    if (result != PULSE_ENGINE_ERROR_NOT_STARTED) {
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        return fail("reject media setup before startup", result);
    }

    result = pulse_engine_load_modules(first, NULL, 0, NULL);
    if (result != PULSE_ENGINE_ERROR_NOT_STARTED) {
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        return fail("reject module loading before startup", result);
    }

    result = pulse_engine_start(first);
    if (result != PULSE_ENGINE_OK) {
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        return fail("start first", result);
    }

    /* Encoder capabilities are unavailable until OBS modules are loaded. */
    result = pulse_engine_encoder_get_caps(first, "obs_x264", &encoder_caps);
    if (result != PULSE_ENGINE_ERROR_INVALID_STATE) {
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        return fail("reject encoder capability query before module loading", result);
    }

    /* Media setup must precede plugin loading. */
    result = pulse_engine_load_modules(first, NULL, 0, NULL);
    if (result != PULSE_ENGINE_ERROR_INVALID_STATE) {
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        return fail("reject module loading before media setup", result);
    }

    /* An incomplete configuration must be rejected without tearing down libobs. */
    result = pulse_engine_configure_media(first, &media);
    if (result != PULSE_ENGINE_ERROR_INVALID_ARGUMENT) {
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        return fail("reject incomplete media config", result);
    }

    result = pulse_engine_start(second);
    if (result != PULSE_ENGINE_ERROR_ALREADY_INITIALIZED) {
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        return fail("reject second libobs owner", result);
    }

    result = pulse_engine_get_obs_version(first, version, sizeof(version));
    if (result != PULSE_ENGINE_OK) {
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        return fail("read libobs version", result);
    }

    printf("Pulse C Engine ABI: %u\n", pulse_engine_get_abi_version());
    printf("libobs version: %s\n", version);

    result = pulse_engine_shutdown(first);
    if (result != PULSE_ENGINE_OK) {
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        return fail("shutdown first", result);
    }

    /* A second shutdown must be harmless. */
    result = pulse_engine_shutdown(first);
    if (result != PULSE_ENGINE_OK) {
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        return fail("repeat shutdown", result);
    }

    result = pulse_engine_start(second);
    if (result != PULSE_ENGINE_OK) {
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        return fail("restart through second handle", result);
    }

    pulse_engine_destroy(first);
    pulse_engine_destroy(second);

    puts("C Engine lifecycle smoke test: OK");
    return 0;
}
