#include "i2c_bus.h"
#include <freertos/semphr.h>

namespace i2cbus {
static SemaphoreHandle_t s_mutex = nullptr;
bool begin() { s_mutex = xSemaphoreCreateMutex(); return s_mutex != nullptr; }
bool lock(uint32_t timeoutMs) { return s_mutex && xSemaphoreTake(s_mutex, pdMS_TO_TICKS(timeoutMs)) == pdTRUE; }
void unlock() { if (s_mutex) xSemaphoreGive(s_mutex); }
}
