#define _POSIX_C_SOURCE 200809L

#include "pulse_engine.h"

#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

static void count_video_frame(void *param, const void *frame)
{
    atomic_uint *counter = param;
    if (counter != NULL && frame != NULL)
        atomic_fetch_add_explicit(counter, 1u, memory_order_relaxed);
}

static int wait_for_video_frames(atomic_uint *counter)
{
    const struct timespec delay = {0, 10 * 1000 * 1000};
    for (unsigned int attempt = 0; attempt < 200; attempt++) {
        if (atomic_load_explicit(counter, memory_order_relaxed) >= 3u)
            return 1;
        (void)nanosleep(&delay, NULL);
    }
    return atomic_load_explicit(counter, memory_order_relaxed) >= 3u;
}

static int fail(const char *step, pulse_engine_result_t result)
{
    fprintf(stderr, "%s: %s\n", step, pulse_engine_result_string(result));
    return 1;
}

int main(void)
{
    pulse_engine_t *first = NULL;
    pulse_engine_t *second = NULL;
    pulse_scene_t *name_probe = NULL;
    pulse_engine_result_t result;
    pulse_engine_media_config_t media;
    char version[64];
    uint32_t encoder_caps = 0;
    atomic_uint preview_frames = ATOMIC_VAR_INIT(0);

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

    /*
     * Exercise the real libobs video output and raw callback path. CI runs
     * this under Xvfb with software GL; no OBS source plugin is required.
     */
    memset(&media, 0, sizeof(media));
    media.struct_size = (uint32_t)sizeof(media);
    media.graphics_module = "libobs-opengl";
    media.base_width = 320;
    media.base_height = 180;
    media.output_width = 320;
    media.output_height = 180;
    media.fps_num = 30;
    media.fps_den = 1;
    media.sample_rate = 48000;
    media.scale_type = PULSE_ENGINE_SCALE_BILINEAR;
    media.speakers = PULSE_ENGINE_SPEAKERS_STEREO;
    media.nix_platform = PULSE_ENGINE_NIX_PLATFORM_X11_EGL;

    result = pulse_engine_configure_media(first, &media);
    if (result != PULSE_ENGINE_OK) {
        (void)pulse_engine_shutdown(first);
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        return fail("configure real libobs video output", result);
    }

    result = pulse_engine_add_raw_video_callback(
        first, 160, 90, 1, count_video_frame, &preview_frames);
    if (result != PULSE_ENGINE_OK) {
        (void)pulse_engine_shutdown(first);
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        return fail("register real libobs raw video callback", result);
    }

    if (!wait_for_video_frames(&preview_frames)) {
        (void)pulse_engine_remove_raw_video_callback(first);
        (void)pulse_engine_shutdown(first);
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        fprintf(stderr, "libobs raw video callback did not receive frames\n");
        return 1;
    }

    printf("libobs raw video callback frames: %u\n",
           atomic_load_explicit(&preview_frames, memory_order_relaxed));

    result = pulse_engine_scene_create(first, "Pulse C Engine Name Probe", &name_probe);
    if (result != PULSE_ENGINE_OK) {
        (void)pulse_engine_remove_raw_video_callback(first);
        (void)pulse_engine_shutdown(first);
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        return fail("create source-name probe scene", result);
    }

    {
        int exists = 0;
        result = pulse_engine_source_name_exists(
            first, "Pulse C Engine Name Probe", &exists);
        if (result != PULSE_ENGINE_OK || !exists) {
            (void)pulse_engine_scene_remove(name_probe);
            (void)pulse_engine_remove_raw_video_callback(first);
            (void)pulse_engine_shutdown(first);
            pulse_engine_destroy(second);
            pulse_engine_destroy(first);
            if (result != PULSE_ENGINE_OK)
                return fail("query existing source name", result);
            fprintf(stderr, "libobs source-name query missed an existing scene\n");
            return 1;
        }

        result = pulse_engine_source_name_exists(
            first, "Pulse C Engine Missing Probe", &exists);
        if (result != PULSE_ENGINE_OK || exists) {
            (void)pulse_engine_scene_remove(name_probe);
            (void)pulse_engine_remove_raw_video_callback(first);
            (void)pulse_engine_shutdown(first);
            pulse_engine_destroy(second);
            pulse_engine_destroy(first);
            if (result != PULSE_ENGINE_OK)
                return fail("query missing source name", result);
            fprintf(stderr, "libobs source-name query reported a missing scene\n");
            return 1;
        }
    }

    result = pulse_engine_scene_remove(name_probe);
    name_probe = NULL;
    if (result != PULSE_ENGINE_OK) {
        (void)pulse_engine_remove_raw_video_callback(first);
        (void)pulse_engine_shutdown(first);
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        return fail("remove source-name probe scene", result);
    }

    result = pulse_engine_remove_raw_video_callback(first);
    if (result != PULSE_ENGINE_OK) {
        (void)pulse_engine_shutdown(first);
        pulse_engine_destroy(second);
        pulse_engine_destroy(first);
        return fail("remove real libobs raw video callback", result);
    }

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
