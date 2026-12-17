#include "espnow_manager.h"
#include "config.h"
#include <WiFi.h>
#include <esp_wifi.h>
#include <esp_now.h>
#include <esp_mac.h>
#include <atomic>

namespace espnow {

static QueueHandle_t s_rxQ = nullptr;
static std::atomic<uint32_t> s_lastRxMs{0}, s_txCbOk{0}, s_txCbFail{0}, s_txCallFail{0};
static std::atomic<uint32_t> s_rxDrop{0}, s_badMac{0}, s_badFmt{0};

// Dipanggil dari task Wi-Fi (bukan ISR). Hanya validasi ringan + salin ke queue.
static void onRecv(const esp_now_recv_info_t* info, const uint8_t* data, int len) {
  if (!info || !data) return;
  if (memcmp(info->src_addr, MAC_PEER, 6) != 0) { s_badMac++; return; }
  if (len < 2 || data[0] != PROTO_VER) { s_badFmt++; return; }
  s_lastRxMs.store(millis());
  // PING hanya dipakai sebagai tanda hidup, tidak perlu diproses loop()
  if (data[1] == MSG_CMD && len >= (int)sizeof(CmdPkt) && len <= (int)sizeof(RxMsg::data) && data[2] != CMD_PING) {
    static RxMsg m;                       // callback berjalan serial di satu task, aman
    m.len = (uint8_t)len;
    memcpy(m.data, data, len);
    if (xQueueSend(s_rxQ, &m, 0) != pdTRUE) s_rxDrop++;
  }
}

// Signature IDF 5.3 (core 3.1.1): (const uint8_t* mac, esp_now_send_status_t)
static void onSend(const uint8_t* /*mac*/, esp_now_send_status_t status) {
  if (status == ESP_NOW_SEND_SUCCESS) s_txCbOk++; else s_txCbFail++;
}

bool begin() {
  s_rxQ = xQueueCreate(8, sizeof(RxMsg));
  if (!s_rxQ) { Serial.println("[NOW] ERROR: gagal membuat queue"); return false; }

  WiFi.mode(WIFI_STA);                    // tanpa connect: channel tidak dipaksa berubah
  esp_wifi_set_ps(WIFI_PS_NONE);
  esp_err_t e = esp_wifi_set_channel(ESPNOW_CHANNEL, WIFI_SECOND_CHAN_NONE);
  if (e != ESP_OK) { Serial.printf("[NOW] ERROR set_channel: %s\n", esp_err_to_name(e)); return false; }

  uint8_t mac[6];
  esp_read_mac(mac, ESP_MAC_WIFI_STA);
  Serial.printf("[NOW] MAC sendiri %02X:%02X:%02X:%02X:%02X:%02X\n", mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
  if (memcmp(mac, MAC_SELF, 6) != 0) Serial.println("[NOW] WARN: MAC sendiri != MAC_SELF di config.h (board tertukar?)");

  uint8_t ch; wifi_second_chan_t sc;
  esp_wifi_get_channel(&ch, &sc);
  Serial.printf("[NOW] channel aktif = %u (diminta %u)\n", ch, ESPNOW_CHANNEL);

  e = esp_now_init();
  if (e != ESP_OK) { Serial.printf("[NOW] ERROR esp_now_init: %s\n", esp_err_to_name(e)); return false; }
  esp_now_register_recv_cb(onRecv);
  esp_now_register_send_cb(onSend);

  esp_now_peer_info_t peer = {};
  memcpy(peer.peer_addr, MAC_PEER, 6);
  peer.channel = ESPNOW_CHANNEL;
  peer.ifidx = WIFI_IF_STA;
  peer.encrypt = false;
  if (!esp_now_is_peer_exist(MAC_PEER)) {
    e = esp_now_add_peer(&peer);
    if (e != ESP_OK) { Serial.printf("[NOW] ERROR add_peer: %s\n", esp_err_to_name(e)); return false; }
  }
  Serial.println("[NOW] ESP-NOW siap");
  return true;
}

bool send(const void* data, size_t len) {
  esp_err_t e = esp_now_send(MAC_PEER, (const uint8_t*)data, len);
  if (e != ESP_OK) { s_txCallFail++; return false; }
  return true;
}

bool popRx(RxMsg& m) { return s_rxQ && xQueueReceive(s_rxQ, &m, 0) == pdTRUE; }

uint32_t lastRxMs()    { return s_lastRxMs.load(); }
uint32_t txFailTotal() { return s_txCallFail.load() + s_txCbFail.load(); }
uint32_t txCbOk()      { return s_txCbOk.load(); }
uint32_t txCbFail()    { return s_txCbFail.load(); }
uint32_t txCallFail()  { return s_txCallFail.load(); }
uint32_t rxDropped()   { return s_rxDrop.load(); }
uint32_t rxBadMac()    { return s_badMac.load(); }
uint32_t rxBadFmt()    { return s_badFmt.load(); }

}  // namespace espnow
