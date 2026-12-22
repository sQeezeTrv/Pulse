#include "pulse_engine.h"

#include <stdio.h>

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
    char version[64];

    result = pulse_engine_create("ru-RU", NULL, &first);
    if (result != PULSE_ENGINE_OK)
        return fail("create first", result);

    result = pulse_engine_create("en-US", NULL, &second);
    if (result != PULSE_ENGINE_OK) {
        pulse_engine_destroy(first);
        return fail("create second", result);
    }

    result = pulse_engine_start(first);
    if (result != PULSE_ENGINE_OK) {
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        return fail("start first", result);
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
