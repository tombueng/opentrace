// Bus simulator on the two real DACs of a classic ESP32 (8 bit, 0..3.3 V). No extra parts needed.
//
//   GPIO25 (DAC1)  -> scope channel 1
//   GPIO26 (DAC2)  -> scope channel 2
//
// A telegram sequence is rendered into RAM (render.h), then the I2S/DMA engine of the DAC repeats it forever.
//
// Console (115200 baud, one command per line, a change is stored in flash and the chip restarts):
//   <mode>      uart uart9600 rs485 can125 can500 (can = can125) dmx i2c spi spi250k onewire
//               ws2812 ws2812_slow pwm burst ringing glitch
//   noise N     +-N LSB of random noise on every sample (0 = off)
//   smooth N    one-pole low pass over the edges, y += (x-y)/(N+1)  (0 = off)
//   live MS     re-render with advancing counters every MS milliseconds (0 = off, see README: glitch at the swap)
//   list        list the modes
//   ?           print state
#include <Preferences.h>
#include "driver/dac_continuous.h"
#include "esp_heap_caps.h"
#include "render.h"

static Preferences prefs;
static dac_continuous_handle_t dac = nullptr;
static const ModeDef *mode = nullptr;
static uint8_t *buf = nullptr;
static uint32_t seq = 0, liveMs = 0, lastLive = 0, swaps = 0;
static uint8_t noise = 0, smooth = 0;

static void status() {
  Serial.printf("mode=%s rate=%u samples=%u period_ms=%.2f noise=%u smooth=%u live=%u clk=%s swaps=%u heap=%u\n",
                mode->name, (unsigned)mode->f, (unsigned)mode->S, 1000.0 * mode->S / mode->f, noise, smooth,
                (unsigned)liveMs, mode->clk ? "default" : "apll", (unsigned)swaps, (unsigned)ESP.getFreeHeap());
}

static bool renderAndPlay() {
  if (!render_mode(*mode, buf, seq, smooth, noise)) { Serial.println("ERROR: telegram does not fit the buffer"); return false; }
  size_t loaded = 0;
  esp_err_t e = dac_continuous_write_cyclically(dac, buf, 2 * mode->S, &loaded);
  if (e != ESP_OK || loaded != 2 * mode->S) {
    Serial.printf("ERROR: write_cyclically %s loaded %u of %u\n", esp_err_to_name(e), (unsigned)loaded, (unsigned)(2 * mode->S));
    return false;
  }
  return true;
}

static void start() {
  size_t bytes = 2 * (size_t)mode->S;
  // the driver expands every byte to 16 bit, so a cyclic buffer of N bytes needs N/2046 descriptors of 4092 bytes
  dac_continuous_config_t cfg = {
    .chan_mask = DAC_CHANNEL_MASK_ALL, .desc_num = (uint32_t)(bytes / 2046 + 1), .buf_size = 4092, .freq_hz = mode->f,
    .offset = 0, .clk_src = mode->clk ? DAC_DIGI_CLK_SRC_DEFAULT : DAC_DIGI_CLK_SRC_APLL,
    .chan_mode = DAC_CHANNEL_MODE_ALTER,
  };
  // DMA memory first (it needs many blocks), the render buffer takes what is left
  if (dac_continuous_new_channels(&cfg, &dac) != ESP_OK) { Serial.println("ERROR: dac_continuous_new_channels"); return; }
  buf = (uint8_t *)heap_caps_malloc(bytes, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
  if (!buf) { Serial.printf("ERROR: no memory for the buffer (largest block %u)\n", (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL)); return; }
  ESP_ERROR_CHECK(dac_continuous_enable(dac));
  renderAndPlay();
  if (!liveMs) { free(buf); buf = nullptr; }      // the DMA has its own copy
}

static void setStr(const char *key, const String &v) { prefs.putString(key, v); delay(50); ESP.restart(); }
static void setUInt(const char *key, uint32_t v)      { prefs.putUInt(key, v); delay(50); ESP.restart(); }

void setup() {
  Serial.begin(115200);
  prefs.begin("bussim", false);
  String m = prefs.getString("mode", "uart");
  mode = find_mode(m.c_str());
  if (!mode) mode = &MODES[0];
  noise = prefs.getUInt("noise", 0);
  smooth = prefs.getUInt("smooth", 0);
  liveMs = prefs.getUInt("live", 0);
  start();
  Serial.println("bus_sim ready");
  status();
}

void loop() {
  if (liveMs && buf && millis() - lastLive >= liveMs) {
    lastLive = millis();
    seq += mode->seqStep;
    swaps++;
    renderAndPlay();
  }
  if (!Serial.available()) { delay(5); return; }
  String line = Serial.readStringUntil('\n');
  line.trim();
  if (line.length() == 0) return;
  if (line == "can") line = "can125";
  if (find_mode(line.c_str())) setStr("mode", line);
  else if (line.startsWith("noise "))  setUInt("noise", constrain(line.substring(6).toInt(), 0, 60));
  else if (line.startsWith("smooth ")) setUInt("smooth", constrain(line.substring(7).toInt(), 0, 15));
  else if (line.startsWith("live "))   setUInt("live", max(0L, line.substring(5).toInt()));
  else if (line == "list") { for (int i = 0; i < NMODES; i++) Serial.printf("%-12s %s\n", MODES[i].name, MODES[i].desc); }
  else if (line == "?") status();
  else Serial.println("unknown command (modes: 'list', noise N, smooth N, live MS, ?)");
}
