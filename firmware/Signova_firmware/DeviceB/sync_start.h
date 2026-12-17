#pragma once
// Menyelaraskan awal sampling sensor lokal B dengan awal sampling Device A. Logika murni (diuji di PC).
// A mulai saat memproses CMD_START dan mengirim ACK segera: saat itu ≈ (rx ACK di B) - RTT/2.
// Frame pertama A diambil satu periode setelah itu; B menjadwalkan frame pertamanya pada waktu yang sama.
#include <stdint.h>
struct SyncResult { uint32_t firstDueUs; bool precise; uint32_t rttUs; };

inline SyncResult sync_first_due(uint32_t ackRxUs, uint32_t sentUs, uint8_t tries, uint32_t periodUs) {
  uint32_t rtt = ackRxUs - sentUs;
  if (tries == 1 && rtt < 2 * periodUs) return SyncResult{ackRxUs - rtt / 2 + periodUs, true, rtt};
  return SyncResult{ackRxUs + periodUs, false, rtt};     // dengan retry, waktu proses A tidak diketahui
}
