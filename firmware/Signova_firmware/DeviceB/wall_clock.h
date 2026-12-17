#pragma once
// Jam dinding berbasis sinkronisasi dari aplikasi. Logika murni (tanpa Arduino), diuji di PC terhadap Python datetime.
//  - Tidak ada mode konfigurasi jam: satu-satunya sumber waktu adalah aplikasi (ACMD_SET_TIME).
//  - Setelah sinkron, jam berjalan dari timer internal (esp_timer, 64 bit, tanpa wrap) walau aplikasi terputus.
//  - Waktu TIDAK disimpan saat daya mati: setelah restart jam kembali "belum sinkron" sampai aplikasi terhubung lagi.
#include <stdint.h>

struct WallClock {
  bool     valid = false;
  int16_t  tzMin = 0;              // offset zona waktu lokal terhadap UTC, menit (dari ponsel saat sinkron)
  uint64_t anchorEpochMs = 0;      // waktu UTC (ms sejak 1970) pada saat anchorUs
  uint64_t anchorUs = 0;           // esp_timer_get_time() saat paket sinkron diterima
  uint64_t lastSyncUs = 0;
  uint32_t syncCount = 0;
};

struct LocalTime {
  int      year;
  uint8_t  month, day, hour, minute, second;   // month 1..12, day 1..31
  uint16_t ms;
  uint8_t  weekday;                            // 0 = Minggu ... 6 = Sabtu
};

constexpr uint32_t WALL_MIN_EPOCH = 1577836800u;   // 2020-01-01 00:00:00 UTC
constexpr uint32_t WALL_MAX_EPOCH = 4102444800u;   // 2100-01-01 00:00:00 UTC

inline bool wall_valid_input(uint32_t epochS, uint16_t ms, int16_t tzMin) {
  return epochS >= WALL_MIN_EPOCH && epochS < WALL_MAX_EPOCH && ms < 1000 && tzMin >= -720 && tzMin <= 840;
}

// rxUs = esp_timer_get_time() saat paket sinkron diterima. Return false (jam tidak berubah) jika masukan tidak masuk akal.
inline bool wall_try_set(WallClock& c, uint32_t epochS, uint16_t ms, int16_t tzMin, uint64_t rxUs) {
  if (!wall_valid_input(epochS, ms, tzMin)) return false;
  c.valid = true; c.tzMin = tzMin;
  c.anchorEpochMs = (uint64_t)epochS * 1000u + ms;
  c.anchorUs = rxUs; c.lastSyncUs = rxUs; c.syncCount++;
  return true;
}

inline int64_t wall_epoch_ms(const WallClock& c, uint64_t nowUs) {
  uint64_t el = nowUs >= c.anchorUs ? (nowUs - c.anchorUs) / 1000u : 0;
  return (int64_t)(c.anchorEpochMs + el);
}

// ---- kalender (algoritma days_from_civil / civil_from_days, domain publik)
inline int64_t days_from_civil(int y, unsigned m, unsigned d) {
  y -= m <= 2;
  const int64_t era = (y >= 0 ? y : y - 399) / 400;
  const unsigned yoe = (unsigned)(y - era * 400);
  const unsigned doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
  const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return era * 146097 + (int64_t)doe - 719468;
}
inline void civil_from_days(int64_t z, int& y, unsigned& m, unsigned& d) {
  z += 719468;
  const int64_t era = (z >= 0 ? z : z - 146096) / 146097;
  const unsigned doe = (unsigned)(z - era * 146097);
  const unsigned yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
  y = (int)yoe + (int)(era * 400);
  const unsigned doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
  const unsigned mp = (5 * doy + 2) / 153;
  d = doy - (153 * mp + 2) / 5 + 1;
  m = mp < 10 ? mp + 3 : mp - 9;
  y += (m <= 2);
}
inline uint8_t weekday_from_days(int64_t z) { return (uint8_t)(z >= -4 ? (z + 4) % 7 : (z + 5) % 7 + 6); }   // 1970-01-01 = Kamis (4)
inline bool is_leap(int y) { return (y % 4 == 0 && y % 100 != 0) || y % 400 == 0; }
inline uint8_t days_in_month(int y, unsigned m) {
  static const uint8_t dm[12] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
  return (uint8_t)((m == 2 && is_leap(y)) ? 29 : dm[m - 1]);
}
inline uint8_t first_weekday_of_month(int y, unsigned m) { return weekday_from_days(days_from_civil(y, m, 1)); }

inline LocalTime wall_local_from_epoch_ms(int64_t epochMs, int16_t tzMin) {
  int64_t localMs = epochMs + (int64_t)tzMin * 60000;
  int64_t sec = localMs / 1000;                          // epoch lokal >= 2020: tidak negatif
  LocalTime t;
  t.ms = (uint16_t)(localMs % 1000);
  int64_t days = sec / 86400;
  uint32_t rem = (uint32_t)(sec % 86400);
  unsigned m, d; int y;
  civil_from_days(days, y, m, d);
  t.year = y; t.month = (uint8_t)m; t.day = (uint8_t)d;
  t.hour = (uint8_t)(rem / 3600); t.minute = (uint8_t)((rem % 3600) / 60); t.second = (uint8_t)(rem % 60);
  t.weekday = weekday_from_days(days);
  return t;
}
inline LocalTime wall_local(const WallClock& c, uint64_t nowUs) { return wall_local_from_epoch_ms(wall_epoch_ms(c, nowUs), c.tzMin); }

inline const char* weekday_name(uint8_t w)  { static const char* n[7] = {"Minggu", "Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu"}; return n[w % 7]; }
inline const char* weekday_short(uint8_t w) { static const char* n[7] = {"Min", "Sen", "Sel", "Rab", "Kam", "Jum", "Sab"}; return n[w % 7]; }
inline const char* month_short(uint8_t m)   { static const char* n[12] = {"Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"}; return n[(m + 11) % 12]; }
