# bus_sim - bus protocol simulator on the two DACs of a classic ESP32

A classic ESP32 (ESP32-D0WDQ6) plays serial bus telegrams as voltage waveforms on its two 8-bit DACs.
No extra parts: **GPIO25 (DAC1) -> scope channel 1, GPIO26 (DAC2) -> scope channel 2.**
Both channels are always driven. Levels: logic 0 = 0 V, logic 1 = about 3.3 V (DAC value 255 is ~3.29 V).
There is no CS, no open-drain pull-up and no real differential level; everything is single-ended 0..3.3 V.

How it works: the telegrams are rendered into a RAM buffer (`render.h`, pure C++, also compiled on the PC for
tests), then the I2S/DMA engine of the DAC (`dac_continuous`, `DAC_CHANNEL_MODE_ALTER`, one byte per channel and
sample) repeats the buffer forever. The picture is therefore exactly periodic, with 2-8 telegrams per period.

Build and flash (Arduino core esp32 3.3.x):

    cd esp32
    arduino-cli compile -b esp32:esp32:esp32 --output-dir build_bus_sim bus_sim
    arduino-cli upload  -p /dev/ttyUSB0 -b esp32:esp32:esp32 --input-dir build_bus_sim bus_sim

## Console (115200 baud, one command per line)

Every change is stored in NVS and the chip restarts (boot takes ~1 s and ends with a `mode=...` status line).

| Command | Meaning |
|---|---|
| `uart` `uart9600` `rs485` `can125` `can500` `dmx` `i2c` `spi` `spi250k` `onewire` `ws2812` `ws2812_slow` `pwm` `burst` `ringing` `glitch` | select the mode (`can` = `can125`) |
| `noise N` | add +-N LSB random noise to every sample (0 = off, max 60). 1 LSB = 13 mV |
| `smooth N` | one-pole low pass over all edges, `y += (x-y)/(N+1)` per sample (0 = off, max 15) |
| `live MS` | re-render with advancing counters every MS ms (0 = off, default) |
| `list` | modes with one-line description |
| `?` | state: `mode= rate= samples= period_ms= noise= smooth= live= clk= swaps= heap=` |

From the PC: `tools/bussim.py`

    import bussim
    bussim.set_mode("can500")
    bussim.set_mode("uart", noise=2, smooth=1)
    bussim.status()          # dict of the '?' line
    # or: python3 tools/bussim.py i2c live=2000

It opens `/dev/ttyUSB0` without toggling DTR/RTS and re-sends the command until the restart banner confirms it.
Use only one program on the port at a time.

## Modes

`rate` is the DAC sample rate per channel (both channels are updated at that rate), `period` the repetition
time of the buffer. Counters ("cnt") increase from frame to frame inside one buffer; with `live` they also
continue across buffers.

| Mode | Ch1 (GPIO25) | Ch2 (GPIO26) | Rate / samples per bit | Period | Content |
|---|---|---|---|---|---|
| `uart` | TX | RTS-like: high from 1 bit before to 1 bit after each telegram | 1.8432 MS/s, 16 / bit | 16.3 ms | 115200 8N1, 8 x `Hello OpenTrace NNNN\r\n` per period (NNNN = counter), 2.7 ms apart |
| `uart9600` | TX | RTS-like | 614.4 kS/s, 64 / bit | 48.8 ms | 9600 8N1, 2 x the same text, 24 ms apart |
| `rs485` | A | B = inverted A | 2 MS/s, 8 / bit | 15 ms | 250 kbaud 8N1, 8 x the same text; idle: A high, B low |
| `can125` / `can500` | logic level (recessive = high) | inverted | 2 MS/s, 16 / 4 per bit | 15 ms | CAN 2.0A data frames, bit stuffing + CRC15 + ACK slot dominant; 8 frames per period alternating ID 0x1A3 (DLC 4: cnt, cnt+1, AA, 55) and ID 0x2B0 (DLC 8: 00, cnt, 0x10+(cnt&15), 20, 30, 40, 50, ~cnt) |
| `dmx` | D+ | D- (inverted) | 2 MS/s, 8 / bit | 15 ms | 4 frames per period: break 100 us, MAB 12 us, start code 0, 24 channels 8N2 at 250 kbaud; channel values are triangle waves (fade) with a phase offset per channel, advancing from frame to frame |
| `i2c` | SDA | SCL | 2 MS/s, 20 / bit | 15 ms | 100 kHz. 6 transactions: (1) `0x48 W`, 0x01, cnt, all ACK; (2) `0x48 W` 0x00, repeated start, `0x48 R`, 0x19, 0x80+cnt (master ACK then NACK); (3) `0x49 W` -> NACK. Bus idle high |
| `spi` | MOSI | CLK | 2 MS/s, 2 / bit | 15 ms | Mode 0 (idle low, sample on rising edge), 1 MHz, MSB first, 8 frames of 4 bytes `9F cnt ~cnt 55`, no CS |
| `spi250k` | MOSI | CLK | 2 MS/s, 8 / bit | 15 ms | same at 250 kHz |
| `onewire` | bus (master AND slave) | master drive only (so slave pulls are only visible on ch1) | 1 MS/s, 1 us | 30 ms | reset 480 us + presence, READ ROM 0x33, ROM `28 11 22 33 44 5x 66 CRC8` (x = counter), standard slot timing (write 1: 6 us low; write 0: 60 us low; slave 0: low for 30 us) |
| `ws2812` | DIN | DOUT of the first LED (same stream without the first 24 bits) | 2.4 MS/s, 3 / bit | 12.4 ms | 4 frames of 8 LEDs GRB, colours rotate; see limits below |
| `ws2812_slow` | DIN | DOUT | 2.4 MS/s, 6 / bit | 12.4 ms | same at 400 kHz (bit 2.5 us, 0 = 0.83 us high, 1 = 1.67 us high) |
| `pwm` | PWM 20 kHz, duty ramps 1 % -> 99 % -> 1 % in 300 periods (1 % steps) | complement with 1 us dead time at both edges | 2 MS/s, 100 / period | 15 ms | |
| `burst` | 1 ms of a 100 kHz square carrier, then 20 ms pause | envelope (high during the burst) | 1.2 MS/s | 21 ms | |
| `ringing` | 20 kHz rectangle (0.8 V / 2.1 V), after each edge a damped 400 kHz oscillation, tau 4 us, overshoot ~ +-75 % of the step | ideal rectangle, same levels | 2 MS/s | 10 ms | |
| `glitch` | 20 kHz rectangle (0.5 V / 2.8 V) with 8 spikes per period, 0.5 or 1 us wide, some full height, some half height (runts) | clean rectangle | 2 MS/s | 10 ms | |

The telegram text is `Hello OpenTrace NNNN` (counter 0000 ...).

## Limits (read this before measuring)

* **Maximum sample rate: 2 MS/s per channel.** `dac_continuous` in `ALTER` mode outputs one byte per channel and
  sample, measured throughput of the DMA = 2 x the requested rate in bytes/s, accuracy better than 0.02 % up to
  2 MS/s on the APLL clock. Above 2.0 MHz the APLL clock source hangs; the default clock source works up to about
  2.45 MS/s (3 MS/s and more are refused by the driver, and the ESP-IDF header advises against > 2 MHz because of
  distortion). Resolution in time: 0.5 us at 2 MS/s; shortest possible pulse = one sample.
* **Analog bandwidth was not measured.** The ESP32 DAC and its output buffer are not specified for 1-2 MHz square
  waves; expect rounded edges, finite slew and (for 1-sample pulses) reduced amplitude. The SPI 1 MHz mode
  (1 sample high, 1 sample low per clock) and `ws2812` are the most affected; `spi250k` is the safe variant. Use
  `smooth` / `noise` only to make the signal look worse on purpose; they are not needed for realism.
* **WS2812 at 800 kHz** needs a 1.25 us bit with 0.4 us / 0.8 us high times. At 2 MS/s that is 2.5 samples per
  bit and the two pulse widths cannot be told apart. The only integer solution is 3 samples per bit at 2.4 MS/s
  (bit 1.25 us, 0 = 0.42 us, 1 = 0.83 us, which is inside the WS2812 tolerances). That rate is above the 2 MHz
  the driver recommends and needs the default clock source: the requested 2.43 MHz gives about 2.4007 MHz
  (measured, the driver quantises the divider). Whether the DAC output swings fully for a 0.42 us pulse is
  unverified - treat `ws2812` as experimental. `ws2812_slow` (400 kHz, 6 samples per bit) has timing that is easy
  to resolve and is the dependable variant.
* **Ringing** at about 2 MHz is impossible (Nyquist 1 MS/s); the ring frequency is 400 kHz (5 samples per cycle).
* **Period / memory:** the DMA keeps its own 16-bit copy of the buffer (~2.05 bytes per byte), so a buffer is
  limited to 30000 samples per channel (60 kB) in the 330 kB heap. At 2 MS/s that is 15 ms; slow modes
  are limited by time instead (uart9600 48.8 ms). The repetition time is therefore 10-50 ms; a 4k-sample record
  at 100 MS/s (40 us) sees at most one frame of the faster protocols.
* **Single-ended only:** RS485 A/B, CAN H/L and DMX D+/D- are 0..3.3 V logic-level signals, not +-V
  differential and not 2.5 V +- 1 V. CAN: ch1 is the bus logic (high = recessive), ch2 its inverse.
  The ACK slot is always dominant.
* **I2C** has no pull-up behaviour: rising edges are as fast as falling ones and the slave ACK appears as a clean
  low bit.
* **`live MS`** re-renders and rewrites the cyclic buffer while the DMA runs (the driver accepts that). The swap
  happens at an arbitrary position of the running buffer, so one telegram may be cut or duplicated at every swap;
  use `live 2000` or slower and leave it off (default) for clean captures. It keeps the 60 kB render buffer in RAM.
* Mode changes restart the chip (outputs drop for ~1 s). The mode, noise, smooth and live are in NVS namespace `bussim`
  (the older `dac_demo` sketch uses namespace `gen`).

## Checks

`extras/host_render.cpp` renders every mode on the PC, `extras/check_host.py` decodes the buffers (UART text,
CAN destuffing + CRC15, DMX break/MAB/slots, I2C START/STOP/ACK, SPI bytes, 1-Wire ROM + CRC8, WS2812 pulse
widths, PWM duty). Build and run:

    g++ -O2 -std=c++17 -o ../../build_bus_sim/host/host_render extras/host_render.cpp
    ../../build_bus_sim/host/host_render ../../build_bus_sim/host
    python3 extras/check_host.py ../../build_bus_sim/host

The analog waveforms on the pins have not been looked at with an oscilloscope.
