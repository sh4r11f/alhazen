"""The synthetic generators: a Gabor and Walsh/Hadamard patterns."""

from __future__ import annotations

import numpy as np
import pytest

from alhazen.errors import ConfigError
from alhazen.stimuli.generators import gabor, hadamard_matrix, walsh_matrix, walsh_pattern


class TestGabor:
    def test_it_is_deterministic(self):
        first = gabor(64, 4.0, orientation_deg=30.0, spatial_frequency_cpd=2.0, phase_deg=45.0)
        second = gabor(64, 4.0, orientation_deg=30.0, spatial_frequency_cpd=2.0, phase_deg=45.0)
        assert first.dtype == np.float64 and first.shape == (64, 64)
        assert np.array_equal(first, second)

    def test_it_stays_inside_the_range_about_its_mean(self):
        patch = gabor(64, 4.0, contrast=1.0, mean=0.5)
        assert 0.0 <= patch.min() < 0.5 < patch.max() <= 1.0
        # Cosine phase: symmetric about the centre.
        assert np.allclose(patch, patch[::-1, ::-1])

    def test_the_spatial_frequency_is_in_cycles_per_degree(self):
        # Vertical bars, 2 cycles per degree on 4 degrees: 8 cycles across,
        # so the row through the centre peaks at 8 cycles in its spectrum.
        patch = gabor(256, 4.0, spatial_frequency_cpd=2.0, sigma_dva=10.0)
        row = patch[128] - patch[128].mean()
        assert int(np.argmax(np.abs(np.fft.rfft(row)))) == 8

    def test_orientation_turns_the_bars(self):
        vertical = gabor(64, 4.0, orientation_deg=0.0, sigma_dva=10.0)
        horizontal = gabor(64, 4.0, orientation_deg=90.0, sigma_dva=10.0)
        # Vertical bars do not change down a column; horizontal ones do not
        # change along a row.
        assert np.ptp(vertical[:, 10]) < 0.02 < np.ptp(vertical[10, :])
        assert np.ptp(horizontal[10, :]) < 0.02 < np.ptp(horizontal[:, 10])

    def test_phase_moves_the_carrier(self):
        cosine = gabor(64, 4.0, phase_deg=0.0)
        sine = gabor(64, 4.0, phase_deg=90.0)
        assert cosine[31:33, 31:33].mean() > 0.9
        assert sine[31:33, 31:33].mean() == pytest.approx(0.5, abs=0.2)

    def test_the_envelope_sigma_is_in_degrees(self):
        narrow = gabor(128, 4.0, sigma_dva=0.25)
        # Two degrees out is eight sigma: nothing left of the carrier.
        assert np.abs(narrow[:, 0] - 0.5).max() < 1e-6

    @pytest.mark.parametrize(
        "kwargs, said",
        [
            ({"spatial_frequency_cpd": 100.0}, "two pixels per cycle"),
            ({"contrast": 1.5}, "0 to 1"),
            ({"mean": 0.8, "contrast": 1.0}, "leaves 0..1"),
            ({"sigma_dva": 0.0}, "sigma_dva"),
        ],
    )
    def test_what_cannot_be_drawn_is_refused(self, kwargs, said):
        with pytest.raises(ConfigError, match=said):
            gabor(64, 4.0, **kwargs)


class TestWalsh:
    def test_the_hadamard_matrix_is_orthogonal(self):
        matrix = hadamard_matrix(8).astype(int)
        assert np.array_equal(matrix @ matrix.T, 8 * np.eye(8, dtype=int))

    def test_rows_are_in_sequency_order(self):
        walsh = walsh_matrix(16)
        changes = [int(np.count_nonzero(np.diff(row))) for row in walsh]
        assert changes == list(range(16))

    def test_a_pattern_has_its_two_sequencies(self):
        pattern = walsh_pattern(8, 2, 3, 64)
        assert pattern.shape == (64, 64)
        assert set(np.unique(pattern)) == {0.0, 1.0}
        assert np.count_nonzero(np.diff(pattern[0])) == 2
        assert np.count_nonzero(np.diff(pattern[:, 0])) == 3
        # Every cell is one block of 8 px.
        assert np.array_equal(pattern, np.kron(pattern[::8, ::8], np.ones((8, 8))))

    def test_it_is_deterministic_and_zero_zero_is_uniform(self):
        assert np.array_equal(walsh_pattern(8, 5, 1, 32), walsh_pattern(8, 5, 1, 32))
        assert np.ptp(walsh_pattern(8, 0, 0)) == 0.0

    def test_every_other_pattern_is_half_light(self):
        for sx in range(4):
            for sy in range(4):
                if (sx, sy) != (0, 0):
                    assert walsh_pattern(4, sx, sy).mean() == 0.5

    @pytest.mark.parametrize(
        "args, said",
        [
            ((6, 0, 0), "power of two"),
            ((8, 8, 0), "0 to 7"),
            ((8, 0, -1), "0 to 7"),
            ((8, 1, 1, 60), "whole multiple"),
        ],
    )
    def test_what_is_not_a_walsh_pattern_is_refused(self, args, said):
        with pytest.raises(ConfigError, match=said):
            walsh_pattern(*args)
