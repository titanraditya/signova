#!/bin/sh
# Build and run the host (PC) unit tests of the watch firmware's pure logic.
set -e
cd "$(dirname "$0")"
g++ -std=c++17 -O2 -Wall -Wextra -o /tmp/signova_watch_tests test_watch.cpp -lm
/tmp/signova_watch_tests
