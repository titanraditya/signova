#!/usr/bin/env python3
"""Patch NimBLE-Arduino (2.5.x / 2.6.0) against a memory-corruption bug found on the left glove hub (2026-12-16).

ble_gap.c keeps per-connection data-length values in arrays of size BLE_MAX_CONNECTIONS + 1 (= 4 with the Arduino
core's sdkconfig) and indexes them DIRECTLY with the controller's connection handle. The ESP32-C3 controller hands
out handles >= 4, so the data-length-change event right after a connection writes past g_max_tx_time[] into
ble_gap_update_entries (next in RAM) -> "Guru Meditation ... Load access fault" in ble_gap_update_timer.
The right watch never hit it (one connection, small handle); the hub has three.

Fix: the five handle-indexed arrays get 64 slots and every access is bounds-checked.

    python3 firmware/patch_nimble.py           # patch (idempotent; original kept as ble_gap.c.orig_signova)
    python3 firmware/patch_nimble.py --check   # exit 1 if not patched (build.sh runs this)
    python3 firmware/patch_nimble.py --revert  # restore the original file
"""
import os
import shutil
import sys

LIB = os.path.expanduser(os.environ.get("NIMBLE_DIR", "~/Arduino/libraries/NimBLE-Arduino"))
GAP = os.path.join(LIB, "src/nimble/nimble/host/src/ble_gap.c")
MARK = "SIGNOVA_HANDLE_SLOTS"

EDITS = [
    ("int slave_conn[MYNEWT_VAL(BLE_MAX_CONNECTIONS) + 1];",
     "/* " + MARK + ": arrays below are indexed by the controller's connection handle, which can exceed\n"
     " * BLE_MAX_CONNECTIONS on ESP32-C3 -> sized generously and bounds-checked (Signova patch). */\n"
     "#define SIGNOVA_HANDLE_SLOTS 64\n"
     "int slave_conn[SIGNOVA_HANDLE_SLOTS];"),
    ("uint16_t g_max_tx_time[MYNEWT_VAL(BLE_MAX_CONNECTIONS) + 1];", "uint16_t g_max_tx_time[SIGNOVA_HANDLE_SLOTS];"),
    ("uint16_t g_max_rx_time[MYNEWT_VAL(BLE_MAX_CONNECTIONS) + 1 ];", "uint16_t g_max_rx_time[SIGNOVA_HANDLE_SLOTS];"),
    ("uint16_t g_max_tx_octets[MYNEWT_VAL(BLE_MAX_CONNECTIONS) + 1];", "uint16_t g_max_tx_octets[SIGNOVA_HANDLE_SLOTS];"),
    ("uint16_t g_max_rx_octets[MYNEWT_VAL(BLE_MAX_CONNECTIONS) + 1];", "uint16_t g_max_rx_octets[SIGNOVA_HANDLE_SLOTS];"),
    ("        if (slave_conn[conn_handle]) {",
     "        if (conn_handle < SIGNOVA_HANDLE_SLOTS && slave_conn[conn_handle]) {"),
    ("""    g_max_tx_time[conn_handle] = 0;
    g_max_rx_time[conn_handle] = 0;
    g_max_tx_octets[conn_handle] = 0;
    g_max_rx_octets[conn_handle] = 0;
""", """    if (conn_handle < SIGNOVA_HANDLE_SLOTS) {
        g_max_tx_time[conn_handle] = 0;
        g_max_rx_time[conn_handle] = 0;
        g_max_tx_octets[conn_handle] = 0;
        g_max_rx_octets[conn_handle] = 0;
    }
"""),
    ("""    g_max_tx_octets[conn_handle] = event.data_len_chg.max_tx_octets;
    g_max_rx_octets[conn_handle] = event.data_len_chg.max_rx_octets;
    g_max_tx_time[conn_handle] = event.data_len_chg.max_tx_time;
    g_max_rx_time[conn_handle] = event.data_len_chg.max_rx_time;
""", """    if (conn_handle < SIGNOVA_HANDLE_SLOTS) {
        g_max_tx_octets[conn_handle] = event.data_len_chg.max_tx_octets;
        g_max_rx_octets[conn_handle] = event.data_len_chg.max_rx_octets;
        g_max_tx_time[conn_handle] = event.data_len_chg.max_tx_time;
        g_max_rx_time[conn_handle] = event.data_len_chg.max_rx_time;
    }
"""),
    ("    if (g_max_tx_time[conn_handle] == tx_time && g_max_tx_octets[conn_handle] == tx_octets) {",
     "    if (conn_handle < SIGNOVA_HANDLE_SLOTS &&\n"
     "        g_max_tx_time[conn_handle] == tx_time && g_max_tx_octets[conn_handle] == tx_octets) {"),
]


def main() -> int:
    if not os.path.isfile(GAP):
        print(f"NimBLE-Arduino tidak ditemukan: {GAP} (set NIMBLE_DIR)")
        return 2
    src = open(GAP, encoding="utf-8").read()
    patched = MARK in src
    if "--check" in sys.argv:
        print(("OK: " if patched else "BELUM ditambal: ") + GAP)
        return 0 if patched else 1
    if "--revert" in sys.argv:
        orig = GAP + ".orig_signova"
        if os.path.isfile(orig):
            shutil.copyfile(orig, GAP)
            print("dikembalikan ke asli:", GAP)
        else:
            print("tidak ada cadangan", orig)
        return 0
    if patched:
        print("sudah ditambal:", GAP)
        return 0
    out = src
    for old, new in EDITS:
        if out.count(old) != 1:
            print(f"GAGAL: potongan kode tidak ditemukan tepat sekali (versi NimBLE lain?):\n{old}")
            return 1
        out = out.replace(old, new)
    shutil.copyfile(GAP, GAP + ".orig_signova")
    open(GAP, "w", encoding="utf-8").write(out)
    print("ditambal:", GAP, "(asli: ble_gap.c.orig_signova)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
