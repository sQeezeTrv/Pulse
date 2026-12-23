#include <pulse/pulse_engine.h>

int main(void)
{
    return pulse_engine_get_abi_version() == PULSE_ENGINE_ABI_VERSION ? 0 : 1;
}
