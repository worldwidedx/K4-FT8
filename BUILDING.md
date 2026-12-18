# Building K4-FT8

For radio installation use the [prebuilt USB installer](README.md#installation).
These instructions are for developers rebuilding the four Linux binaries
and the ZIP. Run the commands from the root of this source tree.

## Source and toolchain

The source archive includes the Qt plug-ins, the Python services, the
installer, the FT8/FT4 codec entry points and the required subset of
QK4 Mobile under [deps/QK4-Mobile](deps/QK4-Mobile). See the
[third-party notices](LICENSES/NOTICE.md). Building requires a suitable
compiler, Qt development files and compatible Linux system libraries.
Elecraft programs, firmware images, operator settings and credentials
are excluded from the repository.

The release build runs on arm64 Linux with Python 3, QEMU user-mode
emulation (`qemu-x86_64`) and an x86-64 Linux cross compiler. The
scripts expect the following layout.

| Location | Required files |
| --- | --- |
| `$SDK/5.14.2/gcc_64` | Qt 5.14.2 x86-64 headers and `bin/moc` |
| `$SDK/cross/usr` | GCC and G++ 13 for x86_64-linux-gnu, startup objects, C and C++ headers and compiler support libraries in the Debian cross-toolchain layout |
| `$RUNTIME/lib`, `$RUNTIME/usr/lib` | Compatible x86-64 dynamic loader, libc, libm, libgcc, libstdc++ and Qt 5 Core, Gui, Widgets and Network libraries, plus their dependencies |

Set `SDK` and `RUNTIME` to absolute paths. Use libraries compatible with
the target system. Linking against newer libraries may produce a binary
the K4 cannot load. Neither build script needs to run a K4 program.

## Build the release

```sh
export QT_QPA_PLATFORM=offscreen
python3 -B installer/build_plugins.py --sdk "$SDK" --runtime "$RUNTIME"
python3 -B receiver/build_decode.py --sdk "$SDK" --runtime "$RUNTIME"
python3 -B receiver/build_decode.py --sdk "$SDK" --runtime "$RUNTIME" --encode
python3 -B installer/build.py
(cd dist && sha256sum -c K4-FT8-Install.zip.sha256)
```

The first command after the environment setting writes `libk4fnrow.so` and
`libk4ft8.so` in the project root. The codec builds write `k4-ft8-decode`
and `k4-ft8-encode` in `receiver/`. The packager uses those binaries
and writes the USB ZIP and checksum under `dist/`. The ZIP includes
license notices outside the radio payload. A change to the instructions
or notices can change the ZIP checksum without changing the installed files.

### Signing front USB updates

The default build produces an unsigned SystemRescue package. For a
release, set `VERSION` in `installer/runtime/updates.py`, build the app,
register the resulting manifest as described below and run the packager
with OpenSSL 3 and the release signing key outside the source tree.

```sh
python3 -B installer/build.py --sign-key /path/to/release-ed25519.pem
```

Only the public key belongs in `updates.py`. The builder signs the ZIP
and version using a fixed-size ZIP comment, then runs the device verifier
before replacing the distribution. Repacking the ZIP invalidates its
signature. A fork needs its own key pair and an initial SystemRescue
install that trusts its public key. Keep a secure backup of the private
key for future releases. No private key is required to run the tests.

For a new app release with the same installation layout and compatible
data formats, append the SHA-256 of its generated `managed.sha256` to
`BUILDS` in `installer/K4-FT8/offline.py` and rebuild the ZIP. The entries
are ordered by release. Installer-only changes reuse the current entry.
The installer tests check the ZIP against the last entry. A change to the
file inventory, services or data formats needs an explicit migration and tests.

For a native Qt 5 development build of just the plug-ins, use
`cmake -S . -B build` followed by `cmake --build build`. These outputs go
to `build/plugins/generic/`. They are only suitable for a compatible host.

## Offline tests

On a native Qt 5.14 or 5.15 development system, the offscreen touchscreen
tests exercise the Fn launcher, ribbon touch targets, and Setup navigation
with simulated radio services. They also cover USB updates and shared Fn row uninstall confirmation.

```sh
export QT_QPA_PLATFORM=offscreen
cmake -S . -B build -DK4_BUILD_TESTS=ON
cmake --build build --target updatepage_test ribbon_test stockpage_test
(cd build && ctest --output-on-failure)
```

Run these as an unprivileged Linux user with Python 3.11 or later.
They use temporary storage, simulated radios and local test sockets.

```sh
python3 -B -m unittest discover -s receiver -p 'verify_*.py'
python3 -B receiver/verify_rx_pause.py
python3 -B -m unittest discover -s installer/tests -p 'test_*.py'
```

The rescue console and upgrade tests need a simulated root identity. On Linux with
unprivileged user namespaces, run the installer suite with
`unshare -Ur python3 -B -m unittest discover -s installer/tests -p 'test_*.py'`.
The tests substitute disk tools and reboot commands with fixtures. They
do not boot a radio or validate a particular firmware version.
