"""Regression for the wrong-side key, with nominal measurements from the brief."""

from pathlib import Path
import sys

import pytest
from build123d import Rot

from check_fit import measure_fit
from fit import overlap_volume

sys.path.insert(0, str(Path(__file__).parent / "parts"))
from dummy_panel import make_panel
from keyed_insert import make_insert


@pytest.fixture(scope="module")
def panel():
    return make_panel()


def test_wrong_side_key_clashes_with_the_panel(panel):
    insert = make_insert("bad")
    result = measure_fit(insert, panel)

    assert result.profile_max_x == pytest.approx(9.7, abs=0.001)
    assert result.profile_max_y == pytest.approx(12.3, abs=0.001)
    assert result.seated_overlap == pytest.approx(27.6, abs=0.001)
    assert not result.passed


def test_corrected_key_seats_and_the_stops_engage(panel):
    insert = make_insert("corrected")
    result = measure_fit(insert, panel)

    assert result.profile_max_x == pytest.approx(12.3, abs=0.001)
    assert result.profile_max_y == pytest.approx(9.7, abs=0.001)
    assert result.seated_overlap == pytest.approx(0.0, abs=0.001)
    assert result.overtravel_overlap == pytest.approx(118.01, abs=0.001)
    assert result.approaching_overlap > 0.5
    assert result.passed


def test_only_the_key_moves_and_rotating_the_flange_cannot_fix_it(panel):
    bad = make_insert("bad")
    corrected = make_insert("corrected")

    # The non-shared volume is the key projection beyond the square guide.
    common_volume = overlap_volume(bad, corrected)
    assert bad.volume - common_volume == pytest.approx(33.28, abs=0.001)
    assert corrected.volume - common_volume == pytest.approx(33.28, abs=0.001)

    # Turn the whole v1 insert so the key points towards +X. The flange now clashes.
    rotated_result = measure_fit(Rot(Z=-90) * bad, panel)
    assert rotated_result.seated_overlap > 100.0
    assert not rotated_result.passed
