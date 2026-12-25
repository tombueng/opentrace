"""Timebase and trigger formulas (tools/tbtrig.py) against the register table tools/data/timebase_table.json."""
import json
from pathlib import Path

import pytest

import tbtrig

ROOT = Path(__file__).resolve().parents[2]
TABLE = json.loads((ROOT / "tools" / "data" / "timebase_table.json").read_text())
# registers that are reproduced exactly
COMPARED = (0x00, 0x01, 0x02, 0x03, 0x0a, 0x0b, 0x0d, 0x0e, 0x0f, 0x10, 0x11, 0x12, 0x13, 0x14, 0x15)


@pytest.mark.parametrize("idx", range(tbtrig.TB_MIN, tbtrig.TB_MAX + 1))
def test_timebase_image_matches_table(idx):
    mine, ref = tbtrig.timebase_image(idx), TABLE[str(idx)]
    for reg in COMPARED:
        assert mine[reg] == ref[reg], f"timebase {idx}, register {reg:#04x}"


def test_check_table_reports_no_difference():
    assert tbtrig.check_table() == 0


def test_table_covers_every_supported_index():
    assert {str(i) for i in range(tbtrig.TB_MIN, tbtrig.TB_MAX + 1)} <= set(TABLE)


def test_time_per_division_ladder():
    # 2 us, 4 us, 8 us, 20 us ... 40 s per division, in picoseconds
    assert [tbtrig.tb_ps(i) for i in (9, 10, 11, 12)] == [2_000_000, 4_000_000, 8_000_000, 20_000_000]
    assert tbtrig.tb_ps(tbtrig.TB_MAX) == 40_000_000_000_000


def test_sample_period_is_multiple_of_10_ns():
    for idx in range(tbtrig.TB_MIN, tbtrig.TB_MAX + 1):
        assert tbtrig.sample_period_ns(idx) % 10 == 0
    assert tbtrig.sample_period_ns(14) == 400          # 80 us/div, 200 points per division


def test_divider_register_holds_n_minus_one():
    img = tbtrig.timebase_image(14)
    n = tbtrig.sample_period_ns(14) // 10
    assert (img[0x03] << 16 | img[0x02]) == n - 1


def test_slope_and_scan_bits():
    assert tbtrig.timebase_image(14, slope=0)[0x00] == 0x8000
    assert tbtrig.timebase_image(14, slope=1)[0x00] == 0x8008
    assert tbtrig.timebase_image(22)[0x00] & 0x80 == 0           # index < 23: no scan bit
    assert tbtrig.timebase_image(23)[0x00] & 0x80 == 0x80        # index >= 23: scan mode


@pytest.mark.parametrize("idx", [tbtrig.TB_MIN - 1, tbtrig.TB_MAX + 1, 0, -1])
def test_unsupported_timebase_is_refused(idx):
    with pytest.raises(ValueError):
        tbtrig.timebase_image(idx)


def test_level_to_dac_anchor_points():
    # level_counts == LEVEL_AT_ZERO gives the DAC zero
    assert tbtrig.level_to_dac(tbtrig.LEVEL_AT_ZERO) == tbtrig.DAC_ZERO == 19347
    assert tbtrig.level_to_dac(0) == 19347 + (-5) * 70


def test_level_to_dac_slope_and_direction():
    # 70 DAC steps per ADC count, and the level rises when the code falls
    assert tbtrig.level_to_dac(1) - tbtrig.level_to_dac(0) == -70
    assert tbtrig.level_to_dac(-10) > tbtrig.level_to_dac(10)
    assert tbtrig.level_to_dac(25) - tbtrig.level_to_dac(0) == -25 * 70     # one division


def test_level_to_dac_is_integer():
    assert isinstance(tbtrig.level_to_dac(3.4), int)


def test_default_sensitivity_is_larger_than_reference_value():
    assert tbtrig.SENS_DEFAULT == 0x5500 > 0x39c0


def test_dominant_freq_finds_a_sine():
    import numpy as np
    period_ns = 400
    t = np.arange(tbtrig.NSAMP) * period_ns * 1e-9
    sig = np.round(100 * np.sin(2 * np.pi * 10_000 * t)).astype(np.int8)
    assert tbtrig.dominant_freq(sig, period_ns) == pytest.approx(10_000, rel=1e-3)


def test_dominant_freq_flat_signal_is_none():
    import numpy as np
    assert tbtrig.dominant_freq(np.zeros(tbtrig.NSAMP, dtype=np.int8), 400) is None
