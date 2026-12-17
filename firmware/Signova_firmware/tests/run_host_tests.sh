#!/bin/bash
# Uji logika murni di PC (tanpa hardware). Jalankan dari folder tests/:  bash run_host_tests.sh
set -e
B=../DeviceB
g++ -std=c++17 -Wall -Wextra -I$B -o /tmp/signova_test_logic test_logic.cpp && /tmp/signova_test_logic
g++ -std=c++17 -Wall -Wextra -I$B -o /tmp/signova_test_tracker test_tracker.cpp && /tmp/signova_test_tracker
g++ -std=c++17 -Wall -Wextra -I$B -o /tmp/signova_clock_cli clock_cli.cpp && python3 test_clock_diff.py /tmp/signova_clock_cli
python3 ../tools/gen_vocab.py ../tools/vocabulary.csv   # validasi CSV
