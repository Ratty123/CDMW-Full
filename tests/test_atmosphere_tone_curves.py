"""The Approximate preview's curve and grade maths (pure, no Qt)."""

from __future__ import annotations

import pytest

from cdmw.domain.atmosphere import tone_curves as curves


@pytest.mark.parametrize("curve", [curves.ACES, curves.HABLE, curves.GT])
def test_curves_start_at_black_rise_and_stay_in_range(curve) -> None:
    params = curves.curve_parameters(curve, {})
    points = curves.curve_points(curve, params, count=64)
    assert points[0] == (0.0, 0.0)
    values = [value for _x, value in points]
    assert all(0.0 <= value <= 1.0 for value in values)
    assert all(b >= a - 1e-9 for a, b in zip(values, values[1:]))
    assert values[-1] > 0.95


def test_published_reference_values() -> None:
    assert curves.aces(1.0) == pytest.approx(0.8038, abs=1e-3)  # Narkowicz fit
    assert curves.hable(1.0 / 2.0) == pytest.approx(curves.hable(0.5))
    assert curves.gt(1.0) == pytest.approx(0.8278, abs=1e-3)  # Uchimura shoulder at P = 1


def test_a_preset_parameter_overrides_the_default() -> None:
    stored = {"AcesFilmicToneMappingParam._aa": 3.0, "GTToneMappingParam._contrast": 1.4,
              "AcesFilmicToneMappingParam._bb": "not a number"}
    assert curves.curve_parameters(curves.ACES, stored)["_aa"] == 3.0
    assert curves.curve_parameters(curves.ACES, stored)["_bb"] == curves.ACES_DEFAULTS["_bb"]
    assert curves.curve_parameters(curves.GT, stored)["_contrast"] == 1.4


def test_grading_moves_the_image_in_the_edits_direction() -> None:
    neutral = curves.grade_from_values({})
    brighter = curves.grade_from_values({"ScenePostProcessing._exposureCompensation": 1.0})
    redder = curves.grade_from_values({"ScenePostProcessing._slopeRed": 1.5})
    grey = curves.grade_from_values({"ScenePostProcessing._saturation": 0.0})
    mid = (128, 96, 64)
    base = curves.grade_pixel(neutral, mid)
    assert curves.grade_pixel(brighter, mid)[1] > base[1]
    assert curves.grade_pixel(redder, mid)[0] > base[0]
    flat = curves.grade_pixel(grey, mid)
    assert max(flat) - min(flat) <= 1
    assert curves.grade_pixel(neutral, (0, 0, 0)) == (0, 0, 0)


def test_srgb_round_trip() -> None:
    for value in (0.0, 0.002, 0.2, 0.5, 1.0):
        assert curves.linear_to_srgb(curves.srgb_to_linear(value)) == pytest.approx(value, abs=1e-9)
