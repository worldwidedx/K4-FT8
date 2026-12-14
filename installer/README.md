# K4 FT8/FT4 USB package

The [operator instructions](K4-FT8/README.txt) are included in the [SystemRescue overlay ZIP](../dist/K4-FT8-Install.zip). The package can be extracted alongside the mapper's K4-Install folder. It contains no operator credentials, station settings, contact data or factory binaries.

## Boot and ownership

- The offline installer accepts any firmware release with the expected x86-64 K4 executables, system tools and disk layout. It reads executable headers without launching the radio's software. Package and shared row checksums still protect against damaged or inconsistent files. It reuses the locked mapper account without changing its UID, groups, shell, home, device permissions, linger configuration or existing user services. On a fresh disk it creates a locked system account. It never enables an interactive login.
- If the display cannot start, the USB launcher's `--disable-ui` action renames only the verified shared Qt startup entry. This hides all custom Fn buttons until `--enable-ui` restores the entry. FT8/FT4 services and private data remain installed. The separate `--uninstall` action removes FT8/FT4 and its data even with the row disabled.
- Both system services explicitly use `User=k4user` and `Group=k4user`. The controller owns the volatile socket directory. RX depends on the controller and stops first. Only the controller can release the runtime directory on shutdown, after its recovery handler exits. No audio stream is opened until a display subscribes.
- The [shared Fn host](../FN-ROW.md) is a root-owned Qt plugin loaded by stock KUI. Its startup entry is separate from the FT8/FT4 registration. The installer recognizes API 1 by its marker, host library digest, directory ownership and startup entry. A recognized row stays in place. Unrecognized installations stop the install. The package registers FT8/FT4 as `10-ft8.app`. Removing the last app can leave a reusable empty row.
- The only writable permanent FT8/FT4 state for the controller and receiver is under `/var/local/k4-ft8`. It includes the log, login digest, confirmed mode, audio calibrations and downloaded ALLCALL update. Other processes using the same OS account share that file access. KUI writes station identity, practice calibration and sequencing under `/var/local/k4-ft8-panel`, readable by the service group.
- Mounting and verifying an ADIF export uses a separate on-demand helper. The USB socket accepts the limited account and restricts requests to drive detection and validated ADIF. The root-only uninstall socket serves the KUI confirmation screens. The program checks that the controller is idle, verifies the current file inventory, and rechecks the requested display layout before deleting data. The keyboard mapper, shared account and exported contacts are retained.
- On a radio with only a one-boot trial, powering down loses any settings or calibration stored only under `/run`. The on-disk trial log and saved app login are migrated without reading the credential. The permanent install keeps settings and calibration across subsequent boots.

## Building and tests

Follow the [build instructions](../BUILDING.md) to rebuild and test the package.
The [builder](build.py) packages four x86-64 ELF files, scripts and station
data. It checks Python 3.8 syntax, tests the ZIP and writes a companion
SHA-256 file. The checksum detects corruption. The ZIP is unsigned.

The [installer tests](tests/) use simulated disks, mock accounts and local
sockets. The checks cover partition selection, confirmation, cancellation,
display recovery, uninstall options, account creation and reuse, and USB export.
