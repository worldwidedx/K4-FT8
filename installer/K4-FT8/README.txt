K4 FT8/FT4 | SystemRescue USB installer

Independent beta for the Elecraft K4. No firmware is flashed and no
Elecraft executable is modified or replaced. The installer writes to
the internal Linux disk and adds startup settings that load a plug-in
into the stock display. Keep this USB drive for display recovery.

Full instructions and corresponding source for v0.1.1-beta
https://github.com/worldwidedx/K4-FT8/tree/v0.1.1-beta
See LICENSES/NOTICE.md for third-party credits and licenses.

Extract the K4-FT8 folder to the root of a bootable SystemRescue USB
stick. If K4-Install is already present, keep both folders side by side.
The mapper and a K4 Linux login are optional. Use the SystemRescue console.

1. Export any contacts you want to keep to a separate USB drive. If you
   have station settings or calibration values only in a one-boot trial,
   note them before powering down. The trial's RAM files vanish at reboot.
   An existing FT8/FT4 disk log and saved app login are preserved.
2. Boot SystemRescue on the K4 using the default option. Run

   bash /run/archiso/bootmnt/K4-FT8/Install-K4-FT8

3. Check the disk and hostname. Enter the internal K4 root partition path,
   then type the exact INSTALL confirmation printed on the console.
   After successful installation press Enter and boot the internal disk.
4. Tap Fn. Hold FT8/FT4 to enter Setup. Check Remote Password, station
   identity and per-band calibration. Tapping FT8/FT4 opens the receiver.
   The installer and boot process never enable TX.

All K4 firmware releases are eligible. The installer checks for the expected
x86-64 K4 executables, system tools, disk layout and compatible Fn host.
It stops if it finds a conflicting UI override or an unrecognized row.
An installation can pass these checks even when a firmware change breaks
the Fn layout, audio or radio commands. Check reception first. Keep TX
disabled until the radio's behavior on that firmware has been verified.
It reuses the mapper's limited k4user account or creates a locked one
if missing. On a fresh radio that will also use the existing MIDI mapper,
install the mapper first. Its earlier installer expects to create k4user.

FT8/FT4 starts at every internal boot. Repeating this install verifies a
matching installation. It will not overwrite a different FT8/FT4 package. The Fn
row is shared. A compatible existing API 1 row is reused.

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
Export All first. Disable TX and hold FT8/FT4 in Fn. Choose Uninstall
FT8/FT4, confirm, then keep or remove the row. Cancel is available at
either screen. The row stays when another registered app uses it.
Do not interrupt power during removal. The stock Globe password, keyboard
and MIDI mapper, USB exports and shared locked account are preserved.

To uninstall from SystemRescue even when the display is unavailable, use
the command below. It deletes FT8/FT4 data and removes an empty Fn row.
It requires a separate typed confirmation.

   bash /run/archiso/bootmnt/K4-FT8/Install-K4-FT8 --uninstall
