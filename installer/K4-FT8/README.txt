K4 FT8/FT4 | USB installer and app update

Independent beta for the Elecraft K4. No firmware is flashed and no
Elecraft executable is modified or replaced. The installer writes to
the internal Linux disk and adds startup settings that load a plug-in
into the stock display. Keep this USB drive for display recovery.

Published installers, instructions and source
https://github.com/worldwidedx/K4-FT8/releases
See LICENSES/NOTICE.md for third-party credits and licenses.

FRONT USB UPDATES

Use the front USB port only. The updater ignores the rear ports.
Copy K4-FT8-Install.zip to the top level of a single-volume FAT32
drive. Leave the ZIP intact. With the K4 in receive and TX disabled
on both displays, insert the drive in the front USB port. Open Fn,
tap FT8/FT4, then SETUP and Update from Front USB. If the Fn key shows
SETUP beneath FT8/FT4 on an older installation, hold it to open Setup.
Review the versions and what will restart, then choose Install Update
or Cancel. Keep power on and leave the drive inserted until Update
complete appears or both displays return. Only a display plug-in change
restarts the displays. The radio stays on. Reopen the same page to check
the installed version. The K4 checks the signature offline and accepts
only newer, compatible app releases.

FIRST INSTALL OR BOOT-DRIVE UPDATE

Use this method for a first install, to update v0.1.0-beta through
v0.1.2-beta or when Setup directs you to use the boot USB installer.
Extract the K4-FT8 folder to the root of a bootable SystemRescue USB
stick. If K4-Install is already present, keep both folders side by side.
The mapper and a K4 Linux login are optional. Use the SystemRescue console.

UPDATING AN EXISTING INSTALLATION

Run the same command as a first installation. Do not uninstall first.
This build updates v0.1.0-beta through v0.1.2-beta in place. You keep your
internal log and export history, saved app login, callsign, grid, mode,
sequencing, per-band calibration and downloaded ALLCALL data. An existing
custom Fn row stays enabled or disabled as you left it.

INSTALL OR UPDATE

1. For a backup, export your contacts to a separate USB drive. If you
   have station settings or calibration values only in a one-boot trial,
   note them before powering down. The trial's RAM files vanish at reboot.
   An existing FT8/FT4 disk log and saved app login are preserved.
2. Boot SystemRescue on the K4 using the default option. Run

   bash /run/archiso/bootmnt/K4-FT8/Install-K4-FT8

3. Check the disk and hostname. Enter the internal K4 root partition path,
   then type the exact confirmation printed on the console. Expect INSTALL
   for a new installation or UPDATE for an existing one. If you expected
   an update and see INSTALL, cancel and check the disk. Keep power on
   until the installer finishes. Press Enter and boot the internal disk.
4. Tap Fn, then FT8/FT4. Tap SETUP at the top right to check Remote
   Password, station identity and per-band calibration. Tap Back to operate.
   The installer and boot process never enable TX.

If the K4 cannot confirm UTC synchronization, TX Enable briefly displays
a reminder to check the clock. You can operate offline. Check UTC against
a reliable source since clock error can affect both RX and TX. If the clock
jumps while TX is enabled, check the time and enable TX again.

All K4 firmware releases are eligible. The installer checks for the expected
x86-64 K4 executables, system tools, disk layout and compatible Fn host.
It stops if it finds a conflicting UI override or an unrecognized row.
An installation can pass these checks even when a firmware change breaks
the Fn layout, audio or radio commands. Check reception first. Keep TX
disabled until the radio's behavior on that firmware has been verified.
It reuses the mapper's limited k4user account or creates a locked one
if missing. On a fresh radio that will also use the existing MIDI mapper,
install the mapper first. Its earlier installer expects to create k4user.

FT8/FT4 starts at every internal boot. The installer checks the existing
program, startup entries and limited account before replacing any files.
If an update stops, keep the console output and check the reported problem.
Do not uninstall to retry. Uninstall deletes your app data.

DISPLAY RECOVERY

If the K4 displays fail, boot SystemRescue and run

   bash /run/archiso/bootmnt/K4-FT8/Install-K4-FT8 --disable-ui

Confirm the displayed disk and boot normally. This skips the custom Fn
row and all its buttons on subsequent boots. The app services, files,
settings, saved login and contacts stay in place. To restore the row,
boot SystemRescue again and use --enable-ui. These steps address a display
plugin problem. They cannot fix a failure outside that plugin.

PERMANENT UNINSTALL

Removal permanently deletes the FT8/FT4 log, app login and settings.
Export All first. Disable TX and tap SETUP on the FT8/FT4 screen. Choose Uninstall
FT8/FT4. If Winlink or another app uses the row, confirm "Uninstall FT8/FT4
only?" to remove FT8/FT4, its private data and its own Fn button. The other
app keeps its button and the row. If FT8/FT4 is the only Fn app, choose
Keep Fn Row or Remove Fn Row. Cancel is available on either screen.
The "Remove k4user" checkbox starts unchecked. Select it to remove
the unused locked account as part of uninstalling FT8/FT4. Winlink, the
keyboard/MIDI mapper or another account dependency keeps k4user in place.
Do not interrupt power during removal. The stock Globe password, keyboard
and MIDI mapper, and USB exports are preserved.

To uninstall from SystemRescue even when the display is unavailable, use
the command below. It deletes FT8/FT4 data and removes an unused Fn row.
If another app uses the row, type REMOVE FT8 ONLY when prompted to keep
the row and uninstall FT8/FT4. Press Enter at that prompt to cancel.
If account removal is available, the USB installer asks a separate
yes/no question. Press Enter to keep k4user.

   bash /run/archiso/bootmnt/K4-FT8/Install-K4-FT8 --uninstall
