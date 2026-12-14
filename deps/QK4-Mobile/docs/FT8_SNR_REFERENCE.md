# Automatic FT8/FT4 signal reports

The reference is **WSJT-X 2.7.0, revision b4f9a4**, matching the installed
`jt9.exe` used for comparison. Reports use signal-to-noise ratio in dB with
a **2500 Hz reference noise bandwidth**. They are not the decoder's sync
score, audio amplitude, ALC or RF power. See the
[WSJT-X user guide](https://wsjt.sourceforge.io/wsjtx-doc/wsjtx-main-2.7.0-rc8.html).

## Source and attribution

`src/ft8/ft8snr.cpp` is a C++ adaptation of the WSJT-X project's GPL-3.0
code, credited to the WSJT-X authors and contributors, under the same
GPL-3.0-or-later terms as QK4 Mobile. Reference files at the pinned revision:

- [get_spectrum_baseline.f90](https://github.com/WSJTX/wsjtx/blob/b4f9a4/lib/ft8/get_spectrum_baseline.f90),
  [baseline.f90](https://github.com/WSJTX/wsjtx/blob/b4f9a4/lib/ft8/baseline.f90)
- [ft8_downsample.f90](https://github.com/WSJTX/wsjtx/blob/b4f9a4/lib/ft8/ft8_downsample.f90),
  [sync8d.f90](https://github.com/WSJTX/wsjtx/blob/b4f9a4/lib/ft8/sync8d.f90),
  [ft8b.f90](https://github.com/WSJTX/wsjtx/blob/b4f9a4/lib/ft8/ft8b.f90)
- [getcandidates4.f90](https://github.com/WSJTX/wsjtx/blob/b4f9a4/lib/ft4/getcandidates4.f90),
  [ft4_baseline.f90](https://github.com/WSJTX/wsjtx/blob/b4f9a4/lib/ft4/ft4_baseline.f90),
  [ft4_decode.f90](https://github.com/WSJTX/wsjtx/blob/b4f9a4/lib/ft4_decode.f90)

FT8 uses the Nuttall-windowed spectrum, ten-segment lower-envelope noise
baseline, fourth-order polynomial fit and +0.65 dB correction. Its 192000-point
FFT is downconverted to 200 samples/second with the reference taper and
normalization. Costas timing/frequency refinement precedes the sum of power
in the 79 decoded tones. The normal `ft8b` estimator is preserved:
`10 log10(xsig / xbase / 3e6 - 1) - 27`, including its guards and -24 dB floor.

FT4 uses 2304-point Nuttall-windowed spectra at 576-sample steps, a 15-bin
smoothed spectrum, the reference lower-envelope baseline, parabolic spectral
peak interpolation and `10 log10(peak / baseline - 1) - 14.8`, floored at
-21 dB. The peak is associated with a CRC-valid decoded station; it is not
the unrelated ft8_lib Costas sync score. Reports are rounded to integer dB
and capped at the protocol's +49 maximum.

The FFT implementation is the existing Kiss FFT. Polynomial coordinates are
scaled for numerical conditioning without changing the unweighted fit.
The fitted frequency range follows this module's 100–3300 Hz audio range;
FT4 retains the reference's 200 Hz lower estimator boundary. Its narrower
reference range is also passed to `jt9` during comparisons. Initial FT8
timing comes from the existing receiver and therefore need not be identical
to WSJT-X's acquisition result. The receiver remains ft8_lib; this change
does not claim WSJT-X decoding sensitivity or advanced-mode support.

*Excerpt from QK4 Mobile, 2026-12-14. The mobile app and test sections are omitted.*
