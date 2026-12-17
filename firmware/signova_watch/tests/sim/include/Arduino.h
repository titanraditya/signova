#pragma once
// PC stand-in for Arduino.h + the FreeRTOS calls the firmware uses. Real threads, real time.
// The simulated hardware behind these calls lives in tests/sim/sim_world.cpp (namespace simhw).
#include <cstdint>
#include <cstddef>
#include <cstdio>
#include <cstdarg>
#include <cstring>
#include <cctype>
#include <cstdlib>
#include <cmath>
#include <mutex>
#include <string>

// ---------------------------------------------------------------- simulated hardware hooks
namespace simhw {
uint64_t nowUs();
int pinRead(int pin);
void pinWrite(int pin, int v);
// I2C: returns 0 = ACK, 2 = address NACK (like Wire.endTransmission)
int i2cWrite(uint8_t addr, const uint8_t* d, size_t n);
size_t i2cRead(uint8_t addr, uint8_t* d, size_t n);
void i2cBegin();   // a transaction starts (concurrency check)
void i2cEnd();
void serialOut(const std::string& line);
int serialInAvailable();
int serialInRead();
void uartWrite(const uint8_t* d, size_t n);
int uartAvailable();
int uartRead();
}  // namespace simhw

// ---------------------------------------------------------------- Arduino core
#define HIGH 1
#define LOW 0
#define INPUT 0
#define OUTPUT 1
#define INPUT_PULLUP 2
#define SERIAL_8N1 0x800001c

inline unsigned long millis() { return (unsigned long)(simhw::nowUs() / 1000); }
inline unsigned long micros() { return (unsigned long)(uint32_t)simhw::nowUs(); }
void delay(unsigned long ms);
void delayMicroseconds(unsigned int us);
inline void pinMode(int, int) {}
inline int digitalRead(int pin) { return simhw::pinRead(pin); }
inline void digitalWrite(int pin, int v) { simhw::pinWrite(pin, v); }

class Print {
 public:
  virtual ~Print() {}
  virtual void emit(const char* s) = 0;
  size_t printf(const char* fmt, ...) __attribute__((format(printf, 2, 3))) {
    char buf[1024];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    emit(buf);
    return n > 0 ? (size_t)n : 0;
  }
  size_t print(const char* s) { emit(s); return strlen(s); }
  size_t println(const char* s = "") { emit(s); emit("\n"); return strlen(s) + 1; }
};

class SimUsbSerial : public Print {
 public:
  void begin(unsigned long) {}
  explicit operator bool() const { return true; }
  int available() { return simhw::serialInAvailable(); }
  int read() { return simhw::serialInRead(); }
  void emit(const char* s) override;
 private:
  std::string _line;
  std::mutex _m;
};

class SimUart {
 public:
  void begin(unsigned long, uint32_t, int, int) {}
  void end() {}
  size_t write(const uint8_t* d, size_t n) { simhw::uartWrite(d, n); return n; }
  int available() { return simhw::uartAvailable(); }
  int read() { return simhw::uartRead(); }
};

extern SimUsbSerial Serial;
extern SimUart Serial1;

// ---------------------------------------------------------------- FreeRTOS subset
typedef uint32_t TickType_t;
typedef int BaseType_t;
#define pdTRUE 1
#define pdFALSE 0
#define pdMS_TO_TICKS(ms) ((TickType_t)(ms))

struct SimSemaphore;
struct SimQueue;
typedef SimSemaphore* SemaphoreHandle_t;
typedef SimQueue* QueueHandle_t;
typedef void* TaskHandle_t;

SemaphoreHandle_t xSemaphoreCreateMutex();
BaseType_t xSemaphoreTake(SemaphoreHandle_t s, TickType_t ticks);
BaseType_t xSemaphoreGive(SemaphoreHandle_t s);
QueueHandle_t xQueueCreate(uint32_t len, uint32_t itemSize);
BaseType_t xQueueSend(QueueHandle_t q, const void* item, TickType_t ticks);
BaseType_t xQueueReceive(QueueHandle_t q, void* item, TickType_t ticks);
BaseType_t xTaskCreatePinnedToCore(void (*fn)(void*), const char* name, uint32_t stack, void* arg,
                                   uint32_t prio, TaskHandle_t* handle, int core);
BaseType_t xTaskCreate(void (*fn)(void*), const char* name, uint32_t stack, void* arg, uint32_t prio, TaskHandle_t* handle);
void vTaskDelay(TickType_t ticks);
TickType_t xTaskGetTickCount();
void vTaskDelayUntil(TickType_t* last, TickType_t period);

struct portMUX_TYPE { std::mutex m; };
#define portMUX_INITIALIZER_UNLOCKED {}
#define portENTER_CRITICAL(mux) (mux)->m.lock()
#define portEXIT_CRITICAL(mux) (mux)->m.unlock()
