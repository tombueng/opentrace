// Pure rendering code of the bus simulator (no Arduino / ESP-IDF dependencies, so it can be
// compiled and checked on the PC, see extras/).
//
// A rendered telegram buffer is interleaved:  d[2*i] = channel 1 (GPIO25), d[2*i+1] = channel 2 (GPIO26),
// one byte per DAC sample, 0 = 0 V, 255 = ~3.3 V.
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <math.h>

static const uint32_t MAX_S = 30000;   // samples per channel that fit (60 kB buffer + 123 kB DMA copy) next to each other in the 330 kB heap
static const uint8_t LO = 0, HI = 255;

struct Buf {
  uint8_t *d;
  uint32_t cap, n;
  bool ovf;
  // logic levels (0/1) for both channels, k samples
  void put(uint8_t a, uint8_t c, uint32_t k) {
    uint8_t va = a ? HI : LO, vc = c ? HI : LO;
    while (k--) {
      if (n >= cap) { ovf = true; return; }
      d[2 * n] = va; d[2 * n + 1] = vc; n++;
    }
  }
  // raw DAC values
  void raw(uint8_t a, uint8_t c) {
    if (n >= cap) { ovf = true; return; }
    d[2 * n] = a; d[2 * n + 1] = c; n++;
  }
  void padTo(uint32_t end, uint8_t a, uint8_t c) {
    if (n > end) { ovf = true; return; }
    put(a, c, end - n);
  }
  uint32_t slotEnd(uint32_t i, uint32_t T) const { return (uint32_t)((uint64_t)cap * (i + 1) / T); }
};

static uint8_t tri9(uint32_t x) {       // triangle, 512 steps per period, 0..255
  x &= 511;
  return x < 256 ? x : 511 - x;
}

// ---------------------------------------------------------------- UART-style bytes
// c2 = 0xFF: channel 2 = inverted line, otherwise channel 2 is held at the constant c2 (0/1)
static void ubit(Buf &b, uint8_t x, uint32_t spb, uint8_t c2) {
  b.put(x, c2 == 0xFF ? !x : c2, spb);
}
static void ubyte(Buf &b, uint8_t v, uint32_t spb, uint8_t nstop, uint8_t c2) {
  ubit(b, 0, spb, c2);
  for (int i = 0; i < 8; i++) ubit(b, (v >> i) & 1, spb, c2);
  for (int i = 0; i < nstop; i++) ubit(b, 1, spb, c2);
}
static void utext(Buf &b, uint32_t cnt, uint32_t spb, uint8_t c2) {
  char t[40];
  int n = snprintf(t, sizeof t, "Hello OpenTrace %04u\r\n", (unsigned)(cnt % 10000));
  for (int i = 0; i < n; i++) ubyte(b, (uint8_t)t[i], spb, 1, c2);
}

// uart: 115200 8N1, ch2 = RTS-like (high 1 bit before .. 1 bit after the telegram)
static void r_uart(Buf &b, uint32_t seq) {
  const uint32_t spb = 16, T = 8;
  for (uint32_t i = 0; i < T; i++) {
    b.put(1, 1, spb);
    utext(b, seq + i, spb, 1);
    b.put(1, 1, spb);
    b.padTo(b.slotEnd(i, T), 1, 0);
  }
}
// uart9600: 9600 8N1, 64 samples per bit
static void r_uart9600(Buf &b, uint32_t seq) {
  const uint32_t spb = 64, T = 2;
  for (uint32_t i = 0; i < T; i++) {
    b.put(1, 1, spb);
    utext(b, seq + i, spb, 1);
    b.put(1, 1, spb);
    b.padTo(b.slotEnd(i, T), 1, 0);
  }
}
// rs485: 250 kbaud 8N1, ch1 = A, ch2 = B (= !A)
static void r_rs485(Buf &b, uint32_t seq) {
  const uint32_t spb = 8, T = 8;
  for (uint32_t i = 0; i < T; i++) {
    utext(b, seq + i, spb, 0xFF);
    b.padTo(b.slotEnd(i, T), 1, 0);
  }
}

// ---------------------------------------------------------------- DMX512
static const uint32_t DMX_CH = 24;
static void r_dmx(Buf &b, uint32_t seq) {
  const uint32_t spb = 8, T = 4;
  for (uint32_t i = 0; i < T; i++) {
    b.put(0, 1, 25 * spb);                // break 100 us
    b.put(1, 0, 3 * spb);                 // mark after break 12 us
    ubyte(b, 0x00, spb, 2, 0xFF);         // start code
    uint32_t ph = (seq + i) * 6;          // fade speed
    for (uint32_t c = 0; c < DMX_CH; c++) ubyte(b, tri9(ph + c * 21), spb, 2, 0xFF);
    b.padTo(b.slotEnd(i, T), 1, 0);
  }
}

// ---------------------------------------------------------------- CAN 2.0A
static uint16_t can_crc15(const uint8_t *bits, int n) {
  uint16_t crc = 0;
  for (int i = 0; i < n; i++) {
    uint16_t nx = bits[i] ^ ((crc >> 14) & 1);
    crc = (crc << 1) & 0x7FFF;
    if (nx) crc ^= 0x4599;
  }
  return crc;
}
static void can_frame(Buf &b, uint16_t id, const uint8_t *data, uint8_t dlc, uint32_t spb) {
  uint8_t bits[160];
  int nb = 0;
  auto add = [&](uint32_t v, int n) { for (int i = n - 1; i >= 0; i--) bits[nb++] = (v >> i) & 1; };
  add(0, 1);            // SOF
  add(id, 11);
  add(0, 1);            // RTR
  add(0, 1);            // IDE
  add(0, 1);            // r0
  add(dlc, 4);
  for (int k = 0; k < dlc; k++) add(data[k], 8);
  add(can_crc15(bits, nb), 15);
  auto emit = [&](uint8_t x) { b.put(x, !x, spb); };
  int run = 0, last = -1;
  for (int i = 0; i < nb; i++) {                // stuffing from SOF to the end of the CRC
    uint8_t x = bits[i];
    emit(x);
    if (x == last) run++; else { run = 1; last = x; }
    if (run == 5) { emit(!x); last = !x; run = 1; }
  }
  emit(1);              // CRC delimiter
  emit(0);              // ACK slot (dominant: a receiver acknowledged)
  emit(1);              // ACK delimiter
  for (int i = 0; i < 7 + 3; i++) emit(1);      // EOF + intermission
}
static void r_can_n(Buf &b, uint32_t seq, uint32_t spb) {
  const uint32_t T = 8;
  for (uint32_t i = 0; i < T; i++) {
    uint8_t cnt = (uint8_t)(seq + i);
    if ((i & 1) == 0) {
      uint8_t d[4] = {cnt, (uint8_t)(cnt + 1), 0xAA, 0x55};
      can_frame(b, 0x1A3, d, 4, spb);
    } else {
      uint8_t d[8] = {0x00, cnt, (uint8_t)(0x10 + (cnt & 0x0F)), 0x20, 0x30, 0x40, 0x50, (uint8_t)~cnt};
      can_frame(b, 0x2B0, d, 8, spb);
    }
    b.padTo(b.slotEnd(i, T), 1, 0);
  }
}
static void r_can125(Buf &b, uint32_t seq) { r_can_n(b, seq, 16); }
static void r_can500(Buf &b, uint32_t seq) { r_can_n(b, seq, 4); }

// ---------------------------------------------------------------- I2C 100 kHz, ch1 = SDA, ch2 = SCL
static const uint32_t IQ = 5;   // quarter bit = 2.5 us at 2 MS/s
static void i2c_start(Buf &b) { b.put(1, 1, IQ); b.put(0, 1, IQ); b.put(0, 0, IQ); }
static void i2c_sr(Buf &b)    { b.put(1, 0, IQ); b.put(1, 1, IQ); b.put(0, 1, IQ); b.put(0, 0, IQ); }
static void i2c_stop(Buf &b)  { b.put(0, 0, IQ); b.put(0, 1, IQ); b.put(1, 1, IQ); }
static void i2c_bit(Buf &b, uint8_t v) { b.put(v, 0, IQ); b.put(v, 1, 2 * IQ); b.put(v, 0, IQ); }
static void i2c_byte(Buf &b, uint8_t v, uint8_t ack) {   // ack: 0 = ACK (SDA low), 1 = NACK
  for (int i = 7; i >= 0; i--) i2c_bit(b, (v >> i) & 1);
  i2c_bit(b, ack);
}
static void r_i2c(Buf &b, uint32_t seq) {
  const uint32_t T = 6;
  for (uint32_t i = 0; i < T; i++) {
    uint8_t cnt = (uint8_t)(seq + i);
    switch (i % 3) {
      case 0:                                   // write 0x48: pointer 0x01, value cnt
        i2c_start(b); i2c_byte(b, 0x90, 0); i2c_byte(b, 0x01, 0); i2c_byte(b, cnt, 0); i2c_stop(b); break;
      case 1:                                   // write pointer 0x00, repeated start, read 2 bytes (master ACK, then NACK)
        i2c_start(b); i2c_byte(b, 0x90, 0); i2c_byte(b, 0x00, 0);
        i2c_sr(b); i2c_byte(b, 0x91, 0); i2c_byte(b, 0x19, 0); i2c_byte(b, (uint8_t)(0x80 + cnt), 1); i2c_stop(b); break;
      case 2:                                   // address 0x49: nobody answers -> NACK
        i2c_start(b); i2c_byte(b, 0x92, 1); i2c_stop(b); break;
    }
    b.padTo(b.slotEnd(i, T), 1, 1);
  }
}

// ---------------------------------------------------------------- SPI mode 0, ch1 = MOSI, ch2 = CLK (no CS)
static void r_spi_n(Buf &b, uint32_t seq, uint32_t half) {  // half = samples per half clock period
  const uint32_t T = 8;
  for (uint32_t i = 0; i < T; i++) {
    uint8_t cnt = (uint8_t)(seq + i);
    uint8_t d[4] = {0x9F, cnt, (uint8_t)~cnt, 0x55};
    b.put(0, 0, 2 * half);
    uint8_t last = 0;
    for (int k = 0; k < 4; k++)
      for (int j = 7; j >= 0; j--) {
        last = (d[k] >> j) & 1;
        b.put(last, 0, half);
        b.put(last, 1, half);
      }
    b.put(0, 0, half);
    b.padTo(b.slotEnd(i, T), 0, 0);
  }
}
static void r_spi(Buf &b, uint32_t seq)    { r_spi_n(b, seq, 1); }   // 1 MHz at 2 MS/s
static void r_spi250(Buf &b, uint32_t seq) { r_spi_n(b, seq, 4); }   // 250 kHz

// ---------------------------------------------------------------- 1-Wire, 1 MS/s: ch1 = bus, ch2 = master drive only
static uint8_t crc8_dallas(const uint8_t *p, int n) {
  uint8_t c = 0;
  for (int i = 0; i < n; i++) {
    uint8_t x = p[i];
    for (int k = 0; k < 8; k++) { uint8_t m = (c ^ x) & 1; c >>= 1; if (m) c ^= 0x8C; x >>= 1; }
  }
  return c;
}
static void ow_write(Buf &b, uint8_t v) {
  for (int i = 0; i < 8; i++) {
    if ((v >> i) & 1) { b.put(0, 0, 6); b.put(1, 1, 64); }
    else              { b.put(0, 0, 60); b.put(1, 1, 10); }
  }
}
static void ow_read(Buf &b, uint8_t v) {         // slave sends v, LSB first
  for (int i = 0; i < 8; i++) {
    b.put(0, 0, 6);
    if ((v >> i) & 1) b.put(1, 1, 64);
    else { b.put(0, 1, 24); b.put(1, 1, 40); }
  }
}
static void r_onewire(Buf &b, uint32_t seq) {
  const uint32_t T = 3;
  for (uint32_t i = 0; i < T; i++) {
    uint8_t rom[8] = {0x28, 0x11, 0x22, 0x33, 0x44, (uint8_t)(0x50 + ((seq + i) & 0x0F)), 0x66, 0};
    rom[7] = crc8_dallas(rom, 7);
    b.put(0, 0, 480); b.put(1, 1, 30); b.put(0, 1, 120); b.put(1, 1, 330);   // reset + presence
    ow_write(b, 0x33);                                                      // READ ROM
    for (int k = 0; k < 8; k++) ow_read(b, rom[k]);
    b.padTo(b.slotEnd(i, T), 1, 1);
  }
}

// ---------------------------------------------------------------- WS2812 (2.4 MS/s)
// ch1 = DIN, ch2 = DOUT of the first LED (the same stream without the first 24 bits)
static void r_ws_n(Buf &b, uint32_t seq, uint32_t unit) {   // unit = samples per third of a bit (1: 800 kHz, 2: 400 kHz)
  const uint32_t T = 4, LEDS = 8;
  for (uint32_t i = 0; i < T; i++) {
    uint32_t ph = (seq + i) * 16;
    for (uint32_t l = 0; l < LEDS; l++) {
      uint32_t p = ph + l * 64;
      uint8_t grb[3] = {(uint8_t)(tri9(p) >> 2), (uint8_t)(tri9(p + 170) >> 2), (uint8_t)(tri9(p + 340) >> 2)};
      for (int k = 0; k < 3; k++)
        for (int j = 7; j >= 0; j--) {
          uint8_t bit = (grb[k] >> j) & 1;
          uint32_t h = (bit ? 2 : 1) * unit, lw = (bit ? 1 : 2) * unit;
          b.put(1, l > 0, h);
          b.put(0, 0, lw);
        }
    }
    b.padTo(b.slotEnd(i, T), 0, 0);       // >= 80 us reset (latch) is guaranteed by the slot length
  }
}
static void r_ws2812(Buf &b, uint32_t seq)      { r_ws_n(b, seq, 1); }
static void r_ws2812_slow(Buf &b, uint32_t seq) { r_ws_n(b, seq, 2); }

// ---------------------------------------------------------------- PWM / burst / ringing / glitch (2 MS/s)
// pwm: 20 kHz, duty ramps 1 % .. 99 % .. 1 % (300 periods); ch2 = complementary output with 1 us dead time
static void r_pwm(Buf &b, uint32_t) {
  const uint32_t P = 100, N = 300;
  for (uint32_t k = 0; k < N; k++) {
    uint32_t kk = k < N / 2 ? k : N - 1 - k;
    uint32_t duty = 1 + kk * 98 / (N / 2 - 1);
    for (uint32_t i = 0; i < P; i++) b.put(i < duty, i >= duty + 2 && i < P - 2, 1);
  }
}
// burst: 1 ms of 100 kHz carrier (1.2 MS/s), then 20 ms pause. ch2 = envelope
static void r_burst(Buf &b, uint32_t) {
  for (int c = 0; c < 100; c++) { b.put(1, 1, 6); b.put(0, 1, 6); }
  b.padTo(b.cap, 0, 0);
}
// ringing: 20 kHz rectangle 25 %..65 %, a damped 400 kHz oscillation (tau 4 us) after every edge. ch2 = ideal rectangle
static void r_ringing(Buf &b, uint32_t) {
  const uint8_t lo = 64, hi = 164;
  const float w = 2.0f * 3.14159265f / 5.0f, a = 1.0f / 8.0f;   // per sample
  const uint32_t half = 100;
  uint32_t periods = b.cap / (2 * half);
  for (uint32_t p = 0; p < periods; p++)
    for (int e = 0; e < 2; e++) {
      float from = e ? hi : lo, to = e ? lo : hi;
      for (uint32_t i = 0; i < half; i++) {
        float t = (float)i;
        float y = to + (from - to) * expf(-a * t) * (cosf(w * t) + (a / w) * sinf(w * t));
        if (y < 0) y = 0;
        if (y > 255) y = 255;
        b.raw((uint8_t)(y + 0.5f), to > 100 ? 164 : 64);
      }
    }
}
// glitch: 20 kHz rectangle, 8 narrow spikes (1-2 samples, some only half height) per buffer. ch2 = clean copy
static void r_glitch(Buf &b, uint32_t) {
  const uint8_t lo = 40, hi = 215;
  const uint32_t half = 100;
  uint32_t periods = b.cap / (2 * half);
  for (uint32_t p = 0; p < periods; p++)
    for (int e = 0; e < 2; e++)
      for (uint32_t i = 0; i < half; i++) b.raw(e ? lo : hi, e ? lo : hi);
  uint32_t r = 12345;
  for (int g = 0; g < 8; g++) {
    r = r * 1664525u + 1013904223u;
    uint32_t pos = 200 + (r >> 8) % (b.cap - 400);
    uint32_t w = 1 + ((r >> 5) & 1);
    bool runt = (r >> 3) & 1;
    for (uint32_t k = 0; k < w; k++) {
      uint8_t v = b.d[2 * (pos + k)];
      bool high = v > 128;
      b.d[2 * (pos + k)] = high ? (runt ? 128 : 0) : (runt ? 128 : 255);
    }
  }
  b.n = b.cap;
}

// ---------------------------------------------------------------- mode table
struct ModeDef {
  const char *name;
  uint32_t f;          // requested DAC rate per channel in Hz
  uint8_t clk;         // 0 = APLL (exact, <= 2 MHz), 1 = default PLL (needed above 2 MHz)
  uint32_t S;          // samples per channel
  void (*fn)(Buf &, uint32_t);
  uint32_t seqStep;    // counter advance per live refresh
  const char *desc;
};
static const ModeDef MODES[] = {
  {"uart",         1843200, 0, 30000, r_uart,        8, "115200 8N1 'Hello OpenTrace NNNN', ch2 = RTS-like"},
  {"uart9600",      614400, 0, 30000, r_uart9600,    2, "9600 8N1 same text, ch2 = RTS-like"},
  {"rs485",        2000000, 0, 30000, r_rs485,       8, "250 kbaud 8N1, ch1 = A, ch2 = B (inverted)"},
  {"can125",       2000000, 0, 30000, r_can125,      8, "CAN 2.0A 125 kbit/s, ch1 = logic, ch2 = inverted"},
  {"can500",       2000000, 0, 30000, r_can500,      8, "CAN 2.0A 500 kbit/s, ch1 = logic, ch2 = inverted"},
  {"dmx",          2000000, 0, 30000, r_dmx,         4, "DMX512 250 kbaud 8N2, 24 channels fading, ch1 = D+, ch2 = D-"},
  {"i2c",          2000000, 0, 30000, r_i2c,         6, "I2C 100 kHz addr 0x48 W/R + NACK, ch1 = SDA, ch2 = SCL"},
  {"spi",          2000000, 0, 30000, r_spi,         8, "SPI mode 0, 1 MHz, 4 bytes, ch1 = MOSI, ch2 = CLK"},
  {"spi250k",      2000000, 0, 30000, r_spi250,      8, "SPI mode 0, 250 kHz, 4 bytes, ch1 = MOSI, ch2 = CLK"},
  {"onewire",      1000000, 0, 30000, r_onewire,     3, "1-Wire READ ROM, ch1 = bus, ch2 = master drive"},
  {"ws2812",       2430000, 1, 30000, r_ws2812,      4, "WS2812 800 kHz (3 samples/bit at 2.4 MS/s, experimental), ch2 = DOUT"},
  {"ws2812_slow",  2430000, 1, 30000, r_ws2812_slow, 4, "WS2812-like 400 kHz (6 samples/bit), ch2 = DOUT"},
  {"pwm",          2000000, 0, 30000, r_pwm,         1, "20 kHz PWM, duty ramp 1..99..1 %, ch2 = complementary + dead time"},
  {"burst",        1200000, 0, 25200, r_burst,       1, "1 ms of 100 kHz, 20 ms pause, ch2 = envelope"},
  {"ringing",      2000000, 0, 20000, r_ringing,     1, "20 kHz rectangle, 400 kHz damped ringing after edges, ch2 = ideal"},
  {"glitch",       2000000, 0, 20000, r_glitch,      1, "20 kHz rectangle with 8 rare 0.5-1 us spikes, ch2 = clean"},
};
static const int NMODES = sizeof(MODES) / sizeof(MODES[0]);

static const ModeDef *find_mode(const char *name) {
  for (int i = 0; i < NMODES; i++) if (!strcmp(MODES[i].name, name)) return &MODES[i];
  return nullptr;
}

// optional analog post-processing: smooth = 1-pole low pass (y += (x-y)/(smooth+1)), noise = +-noise LSB
static void post(uint8_t *d, uint32_t S, uint8_t smooth, uint8_t noise) {
  if (smooth) {
    for (int ch = 0; ch < 2; ch++) {
      int32_t y = (int32_t)d[2 * (S - 1) + ch] << 8;
      for (uint32_t i = 0; i < S; i++) {
        int32_t x = (int32_t)d[2 * i + ch] << 8;
        y += (x - y) / (int32_t)(smooth + 1);
        d[2 * i + ch] = (uint8_t)(y >> 8);
      }
    }
  }
  if (noise) {
    uint32_t r = 0x1234567;
    for (uint32_t i = 0; i < 2 * S; i++) {
      r ^= r << 13; r ^= r >> 17; r ^= r << 5;
      int v = d[i] + (int)(r % (2u * noise + 1)) - noise;
      d[i] = v < 0 ? 0 : v > 255 ? 255 : v;
    }
  }
}

// renders a mode into d (2*S bytes); returns false if the telegram did not fit
static bool render_mode(const ModeDef &m, uint8_t *d, uint32_t seq, uint8_t smooth, uint8_t noise) {
  Buf b = {d, m.S, 0, false};
  m.fn(b, seq);
  if (b.n < b.cap && !b.ovf) b.padTo(b.cap, 1, 1);
  if (b.ovf) return false;
  post(d, m.S, smooth, noise);
  return true;
}
