import random

from fleetrune.enricher.trend import Trend, time_to_threshold


def test_linear_rise_forecast_is_accurate():
    tr = Trend(window_s=120)
    fit = None
    for t in range(60):
        fit = tr.update(t, 95 + 0.05 * t)
    assert fit is not None and fit.r2 > 0.99
    fc = time_to_threshold(fit, 110, rising=True)
    assert fc is not None
    assert 230 <= fc.ttt_s <= 260
    assert fc.lo_s <= fc.ttt_s <= (fc.hi_s or 1e9)
    assert abs(fc.slope_per_min - 3.0) < 0.05


def test_noise_has_no_significant_trend():
    rng = random.Random(1)
    tr = Trend()
    fit = None
    for t in range(90):
        fit = tr.update(t, 90 + rng.gauss(0, 0.3))
    assert fit is not None
    assert fit.t_stat < 4


def test_falling_signal_and_no_crossing():
    tr = Trend()
    for t in range(40):
        fit = tr.update(t, 2.0 - 0.01 * t)
    assert time_to_threshold(fit, 1.0, rising=False).ttt_s > 0
    assert time_to_threshold(fit, 3.0, rising=True) is None


def test_already_past_threshold_is_zero():
    tr = Trend()
    for t in range(10):
        fit = tr.update(t, 111 + 0.01 * t)
    assert time_to_threshold(fit, 110, rising=True).ttt_s == 0
