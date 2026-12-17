#include <cstdio>
#include <cstdlib>
#include "wall_clock.h"
// stdin: "epochS tzMin ms elapsedUs" per baris -> cetak "Y M D h m s ms weekday daysInMonth firstWeekday"
int main() {
  unsigned long long e; int tz; unsigned ms; unsigned long long el;
  while (scanf("%llu %d %u %llu", &e, &tz, &ms, &el) == 4) {
    WallClock c; if (!wall_try_set(c, (uint32_t)e, (uint16_t)ms, (int16_t)tz, 5000000ull)) { printf("REJECT\n"); continue; }
    LocalTime t = wall_local(c, 5000000ull + el);
    printf("%d %u %u %u %u %u %u %u %u %u\n", t.year, t.month, t.day, t.hour, t.minute, t.second, t.ms, t.weekday,
           days_in_month(t.year, t.month), first_weekday_of_month(t.year, t.month));
  }
}
