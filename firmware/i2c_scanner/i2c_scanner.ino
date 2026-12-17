// I2C scanner for the Signova watch (XIAO ESP32-S3 + TCA9548A + MPU6050).
// Scans the main bus, then every TCA9548A channel, every 5 s (or on any key).
// Also reports bus line levels (stuck-low SDA/SCL) and MPU6050 WHO_AM_I.
#include <Wire.h>

#if CONFIG_IDF_TARGET_ESP32C3
// ESP32-C3 SuperMini default I2C: SDA = GPIO8, SCL = GPIO9
constexpr int PIN_SDA = 8;
constexpr int PIN_SCL = 9;
// candidate pins (GPIO 11-17 = flash, 18/19 = USB are skipped)
static const int CAND_GPIO[] = {2, 3, 4, 5, 6, 7, 21, 20, 8, 9, 10, 0, 1};
static const char* CAND_NAME[] = {"D0/G2", "D1/G3", "D2/G4", "D3/G5", "D4/G6", "D5/G7", "D6/G21",
                                  "D7/G20", "D8/G8", "D9/G9", "D10/G10", "G0", "G1"};
#else
// XIAO ESP32-S3: D4 = GPIO5 (SDA), D5 = GPIO6 (SCL)
constexpr int PIN_SDA = 5;
constexpr int PIN_SCL = 6;
static const int CAND_GPIO[] = {1, 2, 3, 4, 5, 6, 43, 44, 7, 8, 9};
static const char* CAND_NAME[] = {"D0/G1", "D1/G2", "D2/G3", "D3/G4", "D4/G5", "D5/G6",
                                  "D6/G43", "D7/G44", "D8/G7", "D9/G8", "D10/G9"};
#endif
static int gSda = PIN_SDA, gScl = PIN_SCL;  // pins in use (auto-detected)
constexpr int N_CAND = sizeof(CAND_GPIO) / sizeof(CAND_GPIO[0]);
constexpr uint32_t I2C_HZ = 100000;  // slow clock: more tolerant of long/bad wiring
constexpr uint8_t TCA_ADDR = 0x70;

static const char* guessName(uint8_t a) {
  switch (a) {
    case 0x68: case 0x69: return "MPU6050";
    case 0x3C: case 0x3D: return "OLED SSD1306";
    case 0x70: case 0x71: case 0x72: case 0x73:
    case 0x74: case 0x75: case 0x76: case 0x77: return "TCA9548A?";
    default: return "?";
  }
}

static bool probe(uint8_t a) {
  Wire.beginTransmission(a);
  return Wire.endTransmission() == 0;
}

static int readReg(uint8_t a, uint8_t reg) {
  Wire.beginTransmission(a);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) return -1;
  if (Wire.requestFrom(a, (uint8_t)1) != 1) return -1;
  return Wire.read();
}

static bool tcaSelect(int ch) {  // ch < 0 -> all channels off
  Wire.beginTransmission(TCA_ADDR);
  Wire.write(ch < 0 ? 0 : (1 << ch));
  return Wire.endTransmission() == 0;
}

static void lineCheck() {
  Wire.end();
  pinMode(gSda, INPUT_PULLUP);
  pinMode(gScl, INPUT_PULLUP);
  delay(2);
  int sda = digitalRead(gSda), scl = digitalRead(gScl);
  Serial.printf("Level jalur: SDA(G%d)=%d SCL(G%d)=%d %s\n", gSda, sda, gScl, scl,
                (sda && scl) ? "(OK, idle HIGH)" : "<-- TERTAHAN LOW: cek korsleting / perangkat macet");
  Wire.begin(gSda, gScl, I2C_HZ);
}

static int scanBus(const char* label, bool skipTca) {
  int n = 0;
  Serial.printf("%s:", label);
  for (uint8_t a = 1; a < 127; a++) {
    if (skipTca && a == TCA_ADDR) continue;
    if (!probe(a)) continue;
    n++;
    Serial.printf(" 0x%02X(%s", a, guessName(a));
    if (a == 0x68 || a == 0x69) {
      int who = readReg(a, 0x75), pwr = readReg(a, 0x6B);
      Serial.printf(" WHO=0x%02X PWR=0x%02X", who & 0xFF, pwr & 0xFF);
    }
    Serial.print(")");
  }
  Serial.println(n ? "" : " -- kosong --");
  return n;
}


static void pinFinder() {
  Wire.end();
  Serial.print("Level pin (pull-up internal):");
  for (int i = 0; i < N_CAND; i++) {
    pinMode(CAND_GPIO[i], INPUT_PULLUP);
    delay(1);
    Serial.printf(" %s=%d", CAND_NAME[i], digitalRead(CAND_GPIO[i]));
  }
  Serial.println();
  Serial.print("Cari MPU di semua pasangan pin (SDA,SCL):");
  int hits = 0, bestS = -1, bestC = -1;
  bool bestTca = false;
  for (int s = 0; s < N_CAND; s++)
    for (int c = 0; c < N_CAND; c++) {
      if (s == c) continue;
      Serial.flush();
      Wire.begin(CAND_GPIO[s], CAND_GPIO[c], I2C_HZ);
      Wire.setTimeOut(5);
      for (uint8_t a = 1; a < 127; a++)
        if (probe(a)) {
          Serial.printf(" [SDA=%s SCL=%s -> 0x%02X %s]", CAND_NAME[s], CAND_NAME[c], a, guessName(a));
          hits++;
          bool isTca = (a == TCA_ADDR);
          if (bestS < 0 || (isTca && !bestTca)) { bestS = s; bestC = c; bestTca = isTca; }
        }
      Wire.end();
    }
  Serial.println(hits ? "" : " tidak ditemukan di pasangan mana pun");
  if (bestS >= 0) {
    gSda = CAND_GPIO[bestS]; gScl = CAND_GPIO[bestC];
    Serial.printf("-> scan detail memakai SDA=GPIO%d SCL=GPIO%d\n", gSda, gScl);
  }
  Wire.begin(gSda, gScl, I2C_HZ);
  Wire.setTimeOut(20);
}

static void fullScan() {
  Serial.println("\n========== I2C SCAN ==========");
  pinFinder();
  lineCheck();
  bool tca = probe(TCA_ADDR);
  if (tca) tcaSelect(-1);
  scanBus("Bus utama (semua channel TCA mati)", false);
  if (!tca) {
    Serial.printf("TCA9548A TIDAK menjawab di 0x%02X -> cek VCC/GND TCA, SDA/SCL, pin RESET (harus HIGH), A0-A2 (harus GND)\n", TCA_ADDR);
    return;
  }
  Serial.printf("TCA9548A OK di 0x%02X\n", TCA_ADDR);
  int mpus = 0;
  for (int ch = 0; ch < 8; ch++) {
    char label[24];
    snprintf(label, sizeof label, "  TCA ch%d", ch);
    if (!tcaSelect(ch)) { Serial.printf("%s: gagal memilih channel\n", label); continue; }
    delay(1);
    scanBus(label, true);
    if (probe(0x68) || probe(0x69)) mpus++;
  }
  tcaSelect(-1);
  Serial.printf("Total channel berisi MPU6050: %d (jam kanan harus 6: ch2-ch7)\n", mpus);
}

void setup() {
  Serial.begin(115200);
  uint32_t t0 = millis();
  while (!Serial && millis() - t0 < 3000) delay(10);
  Wire.begin(gSda, gScl, I2C_HZ);
  Wire.setTimeOut(20);
  Serial.println("\nSignova I2C scanner. Tekan tombol apa saja untuk scan ulang.");
}

void loop() {
  static uint32_t last = 0;
  bool key = false;
  while (Serial.available()) { Serial.read(); key = true; }
  if (key || last == 0 || millis() - last >= 5000) {
    fullScan();
    last = millis();
  }
  delay(20);
}
