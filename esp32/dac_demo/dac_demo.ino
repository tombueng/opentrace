// Signal generator on the two real DACs of a classic ESP32 (8 bit, 0..3.3 V). No extra parts needed.
//
//   GPIO25 (DAC1)  signal
//   GPIO26 (DAC2)  reference
//
// Console (115200 baud, one command per line):
//   sine      GPIO25 sine, GPIO26 cosine (an XY plot of the pair is a circle)
//   am        GPIO25 amplitude-modulated carrier (swells in and out), GPIO26 the modulating wave
//   fm        GPIO25 frequency-modulated carrier (the waves squeeze and stretch), GPIO26 the modulating wave
//   rate N    set the DAC sample rate request in Hz (stored in flash, the chip restarts)
//   ?         print state
//
// The waveform is a table that the DAC's DMA engine repeats forever.
#include <Preferences.h>
#include "driver/dac_continuous.h"

static const int N = 2000;                          // samples per channel in the table (am, fm)
static const int N_SINE = 200;                      // samples per channel for sine / cosine
static uint8_t table[N * 2];                        // interleaved: ch0, ch1, ch0, ch1, ...
static size_t tableLen = 0;
static uint32_t rateReq = 20000;
static String mode = "sine";
static Preferences prefs;
static dac_continuous_handle_t dac = nullptr;

static inline uint8_t u8(double v) {                // -1..1 -> 0..255
  v = constrain(v, -1.0, 1.0);
  return (uint8_t)(127.5 + 127.0 * v);
}

static void build() {
  if (mode == "sine") {
    for (int i = 0; i < N_SINE; i++) {
      double p = 2.0 * PI * i / N_SINE;
      table[2 * i] = u8(sin(p));
      table[2 * i + 1] = u8(cos(p));
    }
    tableLen = N_SINE * 2;
    return;
  }
  // am / fm: one modulation period fills the whole table
  const double CARRIER_CYCLES = 20;                 // carrier periods in the table
  const double MOD_CYCLES = 1;                      // modulation periods in the table
  for (int i = 0; i < N; i++) {
    double t = (double)i / N;                       // 0..1 over the table
    double mod = sin(2.0 * PI * MOD_CYCLES * t);
    double out;
    if (mode == "am") {
      out = (0.5 + 0.5 * mod) * sin(2.0 * PI * CARRIER_CYCLES * t);
    } else {                                        // fm: phase = carrier + 12 * sin(modulation) -> frequency swings +-60 %
      out = sin(2.0 * PI * CARRIER_CYCLES * t + 12.0 * sin(2.0 * PI * MOD_CYCLES * t));
    }
    table[2 * i] = u8(out);
    table[2 * i + 1] = u8(mod);
  }
  tableLen = N * 2;
}

static void start() {
  build();
  dac_continuous_config_t cfg = {
    .chan_mask = DAC_CHANNEL_MASK_ALL, .desc_num = 4, .buf_size = 2048, .freq_hz = rateReq,
    .offset = 0, .clk_src = DAC_DIGI_CLK_SRC_APLL, .chan_mode = DAC_CHANNEL_MODE_ALTER,
  };
  ESP_ERROR_CHECK(dac_continuous_new_channels(&cfg, &dac));
  ESP_ERROR_CHECK(dac_continuous_enable(dac));
  ESP_ERROR_CHECK(dac_continuous_write_cyclically(dac, table, tableLen, NULL));
  Serial.printf("mode=%s rate=%u table=%u bytes\n", mode.c_str(), (unsigned)rateReq, (unsigned)tableLen);
}

void setup() {
  Serial.begin(115200);
  prefs.begin("gen", false);
  mode = prefs.getString("mode", "sine");
  rateReq = prefs.getUInt("rate", 20000);
  start();                                          // a fresh start is the only reliable way to change the table
}

void loop() {
  if (!Serial.available()) { delay(10); return; }
  String line = Serial.readStringUntil('\n');
  line.trim();
  if (line == "sine" || line == "am" || line == "fm") { prefs.putString("mode", line); ESP.restart(); }
  else if (line.startsWith("rate ")) { prefs.putUInt("rate", line.substring(5).toInt()); ESP.restart(); }
  else if (line == "?") Serial.printf("mode=%s rate=%u\n", mode.c_str(), (unsigned)rateReq);
}
