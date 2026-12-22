#include "pulse_engine.h"

#include <stdio.h>

int main(void)
{
    pulse_engine_t *engine = NULL;
    pulse_engine_result_t result;
    char version[64];

    result = pulse_engine_create("ru-RU", NULL, &engine);
    if (result != PULSE_ENGINE_OK) {
        fprintf(stderr, "create: %s\n", pulse_engine_result_string(result));
        return 1;
    }

    result = pulse_engine_start(engine);
    if (result != PULSE_ENGINE_OK) {
        fprintf(stderr, "start: %s\n", pulse_engine_result_string(result));
        pulse_engine_destroy(engine);
        return 2;
    }

    result = pulse_engine_get_obs_version(engine, version, sizeof(version));
    if (result != PULSE_ENGINE_OK) {
        fprintf(stderr, "version: %s\n", pulse_engine_result_string(result));
        pulse_engine_destroy(engine);
        return 3;
    }

    printf("Pulse C Engine ABI: %u\n", pulse_engine_get_abi_version());
    printf("libobs version: %s\n", version);

    result = pulse_engine_shutdown(engine);
    if (result != PULSE_ENGINE_OK) {
        fprintf(stderr, "shutdown: %s\n", pulse_engine_result_string(result));
        pulse_engine_destroy(engine);
        return 4;
    }

    pulse_engine_destroy(engine);
    puts("C Engine lifecycle smoke test: OK");
    return 0;
}
