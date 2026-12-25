# 11. FFT, spectrum, histogram, trend

## Purpose

Four analysis popups that float over the grid (the traces keep running behind them without flicker): the **level histogram** (is it digital, DC or analog, and at which levels), the **spectrum** (a 512-point FFT of CH1, CH2 or M), the **peak table** (the five largest spectral lines with frequency and level, and the THD) and the
**trend** (the last ten minutes of one measurement).

| Part | Status |
|---|---|
| Peak table and THD | **[device]**: 10 kHz square wave (1 us per sample, Hann): 10.01 kHz and harmonics at 30.03 / 50.05 / 69.95 / 89.97 kHz of **-9.6 / -14.1 / -16.9 / -18.7 dB** (theory -9.5 / -14.0 / -16.9 / -19.1 dB), **THD 38.89 %** (theory 38.9 %), read over the link |
| Histogram and spectrum popups, trend | **[host]** (PC simulation and tests); the cost of the spectrum on the ARM is an estimate (3.4 ms for one channel via the link) |

![Histogram and spectrum popups (simulation)](../img/otd_ui_popups.png)

*Simulation: histogram (top right) and spectrum (left of it).*

## Steps

1. **Histogram:** Display page (`MENU-DISPLAY`) > **HISTOGRAM**. 200 x 120 px, both channels overlaid in 64 bins of 4 counts, peaks marked with a triangle, and the text `digital +2.40 V / -2.40 V` (high / low level), `DC +0.90 V` or `analog (no levels)`.
   Classification: one peak holding 90 % (±3 bins) = **DC**; two peaks that together hold 75 % with an empty valley between them = **digital** with high and low level (relative to the zero-volt line); anything else = **analog**. A sine has two maxima but plenty of samples between them, so it stays analog.
2. **Spectrum:** Display page > **SPECTRUM** (or the Spectrum page F0). 512 points from the middle of the record (samples 1766 .. 2277), mean removed, Hann window, radix-2 FFT, log scale of 16 units per octave shown over **60 dB**, the peak frequency per channel in text. The frequency resolution is `fs / 512` (4.9 kHz at 2.5 MS/s, 1.95 kHz at 1 us per sample); the interpolated peak is good to a few percent; peaks in the first two bins are not reported.
3. **Peak table:** `VT-MATH-MENU` three times: the **Spectrum** page: **PEAK TABLE** (second row, left), **WINDOW** Hann / Rect, **SOURCE** CH1 / CH2 / M, **FFT TIME** (information). The table lists the **five largest peaks** with the frequency (sub-bin interpolation with a parabola through three log values) and the level in dB against the largest, and `THD 2..5` in percent.
4. **Trend:** `VT-MATH-MENU` four times: **TREND** popup, **CHANNEL** CH1 / CH2 / M, **MEASURE** (any of the 14), **RESTART**, VALUES n / 600, MEAN. One value per second of the *stable* measurement, 600 values = **10 minutes**, newest at the right edge, a gap where there was no usable value, min / max / mean below, the mean as a dotted line. **A new selection restarts the ring** (the other measurements were not recorded).

![The peak table (simulation)](../img/otd_ui_peaks.png)

![The trend popup (simulation)](../img/otd_ui_trend.png)

Close popups with `FN-MZERO` or the entry again. The spectrum is computed at most every 500 ms (and not more often than every 20 times its measured time, up to 5 s when it is slow); a record that arrives in between only marks the result as dirty.

## Details worth knowing

* **Windows:** Hann (default) and Rect are scaled to the same coherent gain, so a tone has the same bin value with both and the levels compare. With the Rect window leakage lobes at -23 dB and below can show up as peaks; Hann is the default.
* **THD** assumes the largest peak is the fundamental, takes the 2nd .. 5th harmonic (the largest bin within ±2 bins of `h x f1`), skips harmonics above Nyquist, and includes noise (THD + N): a clean sine gives 1 to 4 %, a square wave 38.9 %. Host figures: sine 10 kHz at 4 us per sample: peak 9979 Hz, THD 0.37 % (Hann) and 3.9 % (rectangle).
* **Levels are relative** (dB to the largest peak); the spectrum does not depend on the vertical scale.
* Sources: CH1, CH2 and M (the filtered view); the raw record in the history stays raw.
* The same numbers over the link: `Scope.spectrum_peaks(source, window)` (`peaks`: freq_hz, level_db, magnitude, bin; `thd_percent`; `harmonics`; `bin_hz`), `spectrum_bins()`, `trend_read()` ([chapter 17](17-remote.md)).

## Tips

* To read a harmonic series, choose a time base with several periods in the record and at least ten samples per period of the highest harmonic you care about; the bin width is the fixed `fs / 512`, so a slower time base gives coarser frequency steps.
* With the `uart` simulator source the table shows five peaks of nearly equal size (data, no harmonic series): the table does not know what a signal "should" look like.
* For long observations use the trend (10 minutes in RAM, nothing written to flash) or the measurement log (a file, [chapter 7](07-measure.md)).

## Limits

* 512 points, a 60 dB display range; no spectrogram (open), no zoom into a band.
* The trend of a selection exists only from the moment of its selection; it is RAM only (gone after a restart).
* The ARM costs are estimates: FFT about 2.5 ms per channel, three channels about 9.6 ms; only the link query (one channel, 3.4 ms) was timed on the device.
* While peak-table queries ran over the link the waveforms per second stayed in the range 39 .. 85 depending on the signal; the popups themselves are not part of the performance measurements.
