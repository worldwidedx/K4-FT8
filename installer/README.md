# K4 FT8/FT4 USB package

The [operator instructions](K4-FT8/README.txt) are included in the [SystemRescue overlay ZIP](../dist/K4-FT8-Install.zip). The package can be extracted alongside the mapper's K4-Install folder. It contains no operator credentials, station settings, contact data or factory binaries.

## Boot and ownership

- The offline installer accepts any firmware release with the expected x86-64 K4 executables, system tools and disk layout. It reads executable headers without launching the radio's software. Package and shared row checksums still protect against damaged or inconsistent files. It reuses the locked mapper account without changing its UID, groups, shell, home, device permissions, linger configuration or existing user services. On a fresh disk it creates a locked system account. It never enables an interactive login.
- If the display cannot start, the USB launcher's `--disable-ui` action renames only the verified shared Qt startup entry. This hides all custom Fn buttons until `--enable-ui` restores the entry. FT8/FT4 services and private data remain installed. The separate `--uninstall` action removes FT8/FT4 and its data even with the row disabled.
- Both system services explicitly use `User=k4user` and `Group=k4user`. The controller owns the volatile socket directory. RX depends on the controller and stops first. Only the controller can release the runtime directory on shutdown, after its recovery handler exits. No audio stream is opened until a display subscribes.
- The [shared Fn host](../FN-ROW.md) is a root-owned Qt plugin loaded by stock KUI. Its startup entry is separate from the FT8/FT4 registration. The installer recognizes API 1 by its marker, host library digest, directory ownership and startup entry. A recognized row stays in place. Unrecognized installations stop the install. The package registers FT8/FT4 as `10-ft8.app`. Removing the last app can leave a reusable empty row.
- The only writable permanent FT8/FT4 state for the controller and receiver is under `/var/local/k4-ft8`. It includes the log, login digest, confirmed mode, audio calibrations and downloaded ALLCALL update. Other processes using the same OS account share that file access. KUI writes station identity, practice calibration and sequencing under `/var/local/k4-ft8-panel`, readable by the service group.
- Mounting and verifying an ADIF export uses a separate on-demand helper. The USB socket accepts the limited account and restricts requests to drive detection and validated ADIF. The root-only uninstall socket serves the KUI confirmation screens. The program checks that the controller is idle, verifies the current file inventory, and rechecks the requested display layout before deleting data. The keyboard mapper and exported contacts are retained.
- Both uninstallers check the other entries in `/opt/k4-fn-row/apps.d` and the installed `/opt/k4-*/plugins/generic/libk4*.so` libraries. This also covers Winlink between plug-in installation and button registration. When another app is present, the operator can confirm removal of FT8/FT4, its data and its button, or cancel. A change to the detected apps requires fresh confirmation. Account removal is a separate opt-in. The touchscreen checkbox starts clear and the USB prompt defaults to keeping `k4user`. Both paths recheck dependencies before deleting the account.
- On a radio with only a one-boot trial, powering down loses any settings or calibration stored only under `/run`. The on-disk trial log and saved app login are migrated without reading the credential. The permanent install keeps settings and calibration across subsequent boots.

## Updating an installed radio

### From FT8/FT4 Setup

The root-only Setup socket also handles front USB updates. It mounts a
single front-port FAT volume read-only in a private mount namespace and
reads only `K4-FT8-Install.zip` (up to 8 MiB). The installed verifier
authenticates the signed version and ZIP with Ed25519 before parsing
the archive. It checks a fixed file inventory, the installed layout
and shared Fn host. No installer script from the USB drive runs.

The operator confirms a newer version on the same connection. Setup
checks the drive identity, package bytes, installed app and idle state
again. A transient service verifies the signed copy held in RAM, swaps
the app directories and restarts only affected processes. It checks the
services and which plug-in each display loaded. It attempts to restore the
prior directory if those checks fail. Keep the SystemRescue drive for
recovery after a power interruption or a failed display restart.

Setup compares the signed app files with the installed files before
confirmation. The worker repeats that comparison before making changes.
Codecs and on-demand helpers load on their next invocation. Changes to
receiver-only code or station data restart the receiver. The receiver
depends on the audio controller, so a controller change restarts both.
Only a changed display plug-in triggers an LCD and HDMI restart. For
unchanged displays the swap keeps the original plug-in directory at
its installed path with the same mapped inode. Setup checks for an
explicit success signal from the worker and verifies the installed
manifest before showing **Update complete**.

### From SystemRescue

Run the same launcher for a first install and an update. It checks for an
installation on the read-only mount, asks for `INSTALL` or `UPDATE` plus the
partition path, then checks again before continuing. An update requires
the existing locked account, verified app inventory and hashes, compatible
Fn host and registration, intact startup configuration and private directories.
An already matching package only needs verification. A disabled row stays disabled.

The update stages a new program directory beside `/opt/k4-ft8`, verifies
its files, and swaps the directories in one Linux `RENAME_EXCHANGE` operation.
It checks the installed files, boot links and private file metadata again
before discarding the prior directory. If verification fails, the installer
swaps the prior program back. If rollback cannot be confirmed, it retains
both directories and reports their paths. A system without directory
exchange support stops before replacing the app.

The installer never copies, reads the contents of, or rewrites the private
files during an update. The shared Fn host, other app registrations, system
services and account also stay in place. This path supports forward updates
with the same program layout and compatible data formats. Unknown builds,
downgrades and modified installations stop for inspection.

## Building and tests

Follow the [build instructions](../BUILDING.md) to rebuild and test the package.
The [builder](build.py) packages four x86-64 ELF files, scripts and station
data. It checks Python 3.8 syntax, tests the ZIP and writes a companion
SHA-256 file. The checksum detects corruption. Official release ZIPs
also carry an Ed25519 signature for the front USB updater. For boot
installations verify the downloaded ZIP checksum before extraction.

The [installer tests](tests/) use simulated disks, mock accounts and local
sockets. The checks cover partition selection, confirmation, cancellation,
display recovery, uninstall options, account creation and reuse, USB export,
program replacement, data preservation and rollback.
