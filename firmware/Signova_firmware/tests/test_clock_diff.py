#!/usr/bin/env python3
"""Uji diferensial konversi waktu firmware (wall_clock.h) terhadap Python datetime. Dipanggil dari run_host_tests.sh."""
import calendar, random, subprocess, sys
from datetime import datetime, timedelta, timezone
exe = sys.argv[1]
random.seed(5)
cases = [(1577836800,0,0,0), (1709164800+3600*23+59*60+59,0,999,0), (1740787200,0,0,0), (4102444799,0,0,0),
         (1795564800,420,0,0), (1800000000,-480,500,1234567), (1800000000,840,0,0), (1800000000,-720,999,999999)]
for _ in range(4000):
    cases.append((random.randint(1577836800, 4102444799), random.choice([0,420,480,540,-300,-480,330,345,840,-720,60,-60,525]),
                  random.randint(0,999), random.choice([0, random.randint(0,10**9), random.randint(0,10**13)])))
out = subprocess.run([exe], input=''.join(f"{e} {tz} {ms} {el}\n" for e,tz,ms,el in cases), capture_output=True, text=True).stdout.strip().split('\n')
bad = 0
for (e,tz,ms,el), o in zip(cases, out):
    loc = datetime(1970,1,1,tzinfo=timezone.utc) + timedelta(milliseconds=e*1000+ms+el//1000) + timedelta(minutes=tz)
    exp = f"{loc.year} {loc.month} {loc.day} {loc.hour} {loc.minute} {loc.second} {loc.microsecond//1000} {(loc.weekday()+1)%7} {calendar.monthrange(loc.year, loc.month)[1]} {(datetime(loc.year, loc.month, 1).weekday()+1)%7}"
    if o != exp:
        bad += 1
        if bad <= 5: print("BEDA", (e,tz,ms,el), o, exp)
rej = subprocess.run([exe], input="1000 0 0 0\n1577836799 0 0 0\n4102444800 0 0 0\n1700000000 0 1000 0\n1700000000 900 0 0\n1700000000 -721 0 0\n", capture_output=True, text=True).stdout.split()
print(f"[jam] {len(cases)} kasus vs Python datetime: {bad} berbeda; 6 masukan tidak valid ditolak: {rej == ['REJECT']*6}")
sys.exit(1 if bad or rej != ['REJECT']*6 else 0)
