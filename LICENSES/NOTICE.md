# K4-FT8 third-party notices

[Download the source for v0.1.6-beta](https://github.com/worldwidedx/K4-FT8/archive/refs/tags/v0.1.6-beta.zip)
or [read the build instructions](https://github.com/worldwidedx/K4-FT8/blob/v0.1.6-beta/BUILDING.md).

## Encoder and decoder

The `k4-ft8-decode` and `k4-ft8-encode` programs are distributed under
the [GNU General Public License, version 3 or later](GPL-3.0-or-later.txt).
They come without warranty. You may redistribute or modify them under
that license. The source archive for the same K4-FT8 release contains
the entry points and build script in `receiver/` and the required
third-party source files in `deps/QK4-Mobile/`.

## QK4 Mobile and WSJT-X

[QK4 Mobile](https://github.com/worldwidedx/QK4-Mobile) is based on
[QK4](https://github.com/mikeg-dal/QK4) by Mike Garcia, KF5O.
QK4 copyright © 2025–2026 Mike Garcia. The Android adaptation and
phone interface are by worldwideDX.com.

K4-FT8 uses QK4 Mobile's signal report estimator, waveform generator
and required headers from revision
`141233895392f25d1587f3ee016147226986af27`. The signal report estimator
adapts work by the [WSJT-X authors and contributors](https://github.com/WSJTX/wsjtx/tree/b4f9a4)
from WSJT-X 2.7.0, revision `b4f9a4`. The source archive includes
the original algorithm references in `deps/QK4-Mobile/docs/FT8_SNR_REFERENCE.md`.

## ft8_lib and KISS FFT

- [ft8_lib](https://github.com/kgoba/ft8_lib/tree/9fec6ca39886edbf96f4f5e71edc76da5074e871),
  copyright © 2018 Kārlis Goba, uses the [MIT license](MIT-ft8_lib.txt).
  QK4 Mobile's portability adjustment to `ft8/message.c` is documented
  in `deps/QK4-Mobile/third_party/ft8_lib/UPSTREAM.md`.
- [KISS FFT](https://github.com/mborgerding/kissfft), copyright ©
  2003–2010 Mark Borgerding, uses the
  [BSD 3-Clause license](BSD-3-Clause-KISS-FFT.txt).

## Station data

The three original files in `receiver/` come from the
[WSJT-X source tree](https://github.com/WSJTX/wsjtx/tree/967c85a6119110788b0df3782cf796485b2cee14).

- `cty.dat` is the country and prefix database by Jim Reisert, AD1C.
  See its [copyright and permission notice](cty.dat_copyright.txt).
- `grid.dat` lists grid-to-state mappings contributed by Uwe Risse.
- `ALLCALL7.TXT` is the June 19, 2025 edition distributed with WSJT-X.
  The original file header credits JTDX and observations from PSK Reporter.
  The app checks the official WSJT-X repository for updates.

The distribution includes the [GNU GPL version 3](GPL-3.0-or-later.txt)
for the material from WSJT-X and retains the data files' original headers.
