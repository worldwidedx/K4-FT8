# K4-FT8

**Operate FT8 and FT4 directly from your Elecraft K4 touchscreen.** Open **Fn → FT8/FT4** to see the waterfall, decode signals, answer a CQ and log contacts. Once installed, the app runs on the K4’s internal processor. You can operate with the touchscreen or a mouse, without a separate computer or USB audio cable.

**[Download v0.1.6-beta](https://github.com/worldwidedx/K4-FT8/releases/download/v0.1.6-beta/K4-FT8-Install.zip)** · [SHA-256 checksum](https://github.com/worldwidedx/K4-FT8/releases/download/v0.1.6-beta/K4-FT8-Install.zip.sha256) · [Screenshots](#on-the-k4-screen) · [Updating](#updating-an-existing-installation) · [Installation](#installation) · [Recovery](#removal-and-recovery) · [Release notes](https://github.com/worldwidedx/K4-FT8/releases/tag/v0.1.6-beta)

**New in v0.1.6-beta** — FT8/FT4 uninstall now has a **Remove k4user** checkbox. It starts unchecked. If Winlink, the keyboard/MIDI mapper or another app needs the account, the uninstaller keeps it. When the Fn row is shared, uninstall removes FT8/FT4, its data and its own button. This beta replaces v0.1.5-beta and supports an in-place update from that version.

To upgrade from **v0.1.3-beta or later**, use **Update from Front USB**. For **v0.1.2-beta or earlier**, use the bootable SystemRescue USB. [Update instructions](#updating-an-existing-installation)

> **No Elecraft code is patched or replaced. No firmware is flashed.** The download contains no Elecraft firmware or programs. K4-FT8 is an independent, removable add-on. It writes its own files to the K4’s internal Linux disk and adds startup settings so the original display program loads a Qt plug-in. The plug-in adds a second Fn row and keeps all seven original buttons available.

This is a **public beta**. The plug-in runs inside the display program, so a firmware change can affect the display or radio controls. Keep the installer USB for recovery. The original installation, removal, reinstallation and split Practice panel were tested on a K4. We tested in-place updates on simulated installations of all three earlier betas. Compatibility across all K4 hardware and firmware releases is unverified.

## What you can do

- Switch between **FT8** and **FT4** and choose a band from the mode’s frequency list.
- Follow stations on the waterfall. Green CQs are new to your log, light red CQs are from stations already logged, and yellow rows are addressed to you.
- See incoming signals alongside the exchange. Choose odd or even CQ periods, use automatic sequencing or select the next message manually.
- Practice and Live exchanges, save a measured TX audio level per band, and export FT8 and FT4 contacts as ADIF.

## On the K4 screen

The first two screenshots show the new layout at the K4’s 1024 × 600 display size, using the front-panel application with a simulated radio. The transmit example was captured on a physical K4 running an earlier build.

### Custom Fn menu

Tap **FT8/FT4** below the seven original Fn buttons to open the operating screen. **Back** from Setup returns here with the current band, mode and selected station. **Back** from the operating screen returns to Fn.

![K4 Fn menu showing the FT8/FT4 button below the seven original Fn buttons](screenshots/fn-menu.png)

### FT8 operating screen

The ribbon shows the band, receive or transmit state, dial frequency and UTC beside **SETUP**. Tap a decoded station to follow it. The green RX marker shows its signal on the waterfall. The orange TX marker shows the selected transmit audio frequency. [Live 20 m reception on an earlier release](screenshots/ft8-receive.png)

![FT8 on 60 m with Back at the left of the ribbon and the band selector, Receive Only, frequency, clock and yellow SETUP at the right](screenshots/ft8-ribbon.png)

### FT8 transmit exchange

Watch incoming decodes on the left and the TX exchange on the right. The orange row shows the message being sent. **Hide** expands the receive list while the sequence continues. **TX Sequence** brings the panel back.

![FT8 Practice on the K4 showing live reception beside the simulated TX and RX message history](screenshots/ft8-practice-tx.png)

## Updating an existing installation

**Keep the app installed.** Both update methods preserve your FT8/FT4 log and export history, saved app login, callsign, grid, sequencing, selected mode, per-band calibrations and downloaded ALLCALL data. They leave the shared Fn row and other apps in place. For a backup, use **Setup → Logbook → Export All** on a separate drive.

### Updating from the front USB port

1. Copy **K4-FT8-Install.zip** to the top level of a single-volume FAT32 flash drive. **Leave the ZIP intact** and keep the exact filename. You don’t need a bootable drive.
2. With the K4 in receive and TX disabled on both displays, insert the drive in the **front USB port**. On **v0.1.3-beta**, tap **Fn**, hold **FT8/FT4**, then tap **Update from Front USB**. On **v0.1.4-beta and later**, tap **Fn → FT8/FT4 → SETUP → Update from Front USB**.
3. Review both versions and which parts of the app will restart. Choose **Install Update** or **Cancel**. Leave the drive connected and keep the K4 powered on.
4. If the displays stay on, wait for **Update complete** before removing the drive. If the display plug-in changed, wait for both displays to return, then reopen **Update from Front USB** to confirm the installed version.

Front USB updates leave the K4 running. New encoder and decoder programs take effect on their next use. Changes to station lookup files restart only the FT8/FT4 receiver. Changes to the shared audio controller restart both the controller and its receiver. The LCD and HDMI displays restart only when their FT8/FT4 plug-in changes.

The updater checks only the front USB port. It verifies the digital signature offline. A damaged, unsigned or older ZIP won’t install. If the update requires a change to the installation layout or the shared Fn host, use the boot drive.

### If you’re on v0.1.0-beta through v0.1.2-beta

These releases need one more boot-drive update to add **Update from Front USB** to Setup and receive the offline clock fix. Extract the new installer ZIP to the root of your SystemRescue USB, replacing the files in **K4-FT8**. Follow [the installation steps](#installation) and expect **UPDATE** when you confirm the disk. If you see **INSTALL** instead, cancel and check the disk selection.

The installer verifies the current app before replacing it and restores the previous program if the new installation fails verification. If it stops, save the console output. **Do not uninstall to retry.** Uninstall deletes the app’s private data.

## Before you install

Have a USB keyboard, a display that shows the K4 boot menu, and a spare USB drive of at least 2 GB. Use a computer to prepare the drive. The installer runs from SystemRescue, so you do not need a K4 Linux password, SSH access, a compiler or another add-on.

You will need your **K4 Remote password** from the radio’s globe menu and an available remote client slot. The app shares one audio connection over the K4’s own loopback interface on port 9205. No router port forwarding is needed.

If you also plan to install the [K4 MIDI and Keyboard Mapper](https://github.com/worldwidedx/K4-MIDI-Keyboard-Mapper) on a clean radio, install the mapper first. Its original installer expects to create the shared account. K4-FT8 can create or reuse that account.

## Installation

### 1. Prepare the USB drive

If you already have a writable SystemRescue stick, skip to step 3 below. **Creating a new bootable stick erases the selected USB drive.**

1. Download the [SystemRescue amd64 ISO](https://www.system-rescue.org/Download/) and verify its checksum. The test stick used SystemRescue 13.03.
2. Follow the [official USB instructions](https://www.system-rescue.org/Installing-SystemRescue-on-a-USB-memory-stick/). On Windows, use [Rufus](https://rufus.ie/), select the intended drive and ISO, keep the ISO volume label and choose **ISO Image mode** for a writable drive. On Linux, use SystemRescue USB Writer.
3. Download **K4-FT8-Install.zip** from the link above. Compare its SHA-256 hash with the published checksum. On Windows, run `Get-FileHash .\K4-FT8-Install.zip -Algorithm SHA256` in PowerShell from the download folder.
4. Extract the ZIP to the top level of the USB drive. Check that **K4-FT8** contains **Install-K4-FT8**, **payload.tar.gz** and **SHA256SUMS**. Keep all the extracted files together. The folder can sit beside an existing **K4-Install** folder. Eject the drive.

GitHub’s **Source code** archives are for developers. The ready-to-run ZIP contains the prebuilt programs and installation files.

### 2. Install on the K4

1. Shut down the K4 normally. Connect the USB keyboard, display and installer drive. Power up, choose the USB drive in the one-time boot menu, and select **Boot SystemRescue using default options**.
2. At the SystemRescue console, enter this command exactly.

   ```bash
   bash /run/archiso/bootmnt/K4-FT8/Install-K4-FT8
   ```

3. Review the disk list. Enter the path of the K4’s **internal ext4 root partition**. The suggested partition is a starting point. The installer checks the selected partition read-only and displays its path and hostname. If you cannot identify the K4 disk, cancel with **Ctrl+C**.
4. Once you have verified both values, type the exact confirmation shown. A new installation asks for **INSTALL** followed by the partition path. An existing installation asks for **UPDATE** followed by the path. Keep power connected until the installer reports completion.
5. Press **Enter** to reboot. Boot from the internal drive and put the installer USB aside for recovery. Open **Fn** and look for **FT8/FT4** below the original buttons.

### 3. Set up and check reception

After an update you can skip the first two steps if your saved login and station settings are already in place.

1. Tap **Fn → FT8/FT4**. On a supported band, opening the app selects **DATA A** and tunes the main receiver to a digital calling frequency. Tap **SETUP → Remote Password**, enter the existing K4 globe password and tap **Save Password**.
2. Open **Station Setup**, enter your callsign and grid, and tap **Save**. Review **TX Sequencing**.
3. Tap **Back** to return to the operating screen. Check the selected mode, band and frequency.
4. Leave **TX Enable** off. Check for a moving waterfall, accurate UTC and decoded signals on an active band.

### Callsign and location data

When you open **Fn → FT8/FT4**, the app checks the [official WSJT-X repository](https://github.com/WSJTX/wsjtx/blob/master/ALLCALL7.TXT) in the background for a newer `ALLCALL7.TXT` callsign list. If an update is available, choose **Download** to use it immediately or **Later** to keep your current list. If the K4 is offline or the list is current, no prompt appears.

The installer also includes two WSJT-X data files for the receive list. `cty.dat` maps callsign prefixes to countries and CQ zones. `grid.dat` maps grid squares to U.S. states. Both `.dat` files work offline and receive updates through the installer. Only `ALLCALL7.TXT` is checked online at startup.

## First exchange

The app opens with transmission disabled. The **Live RF** selector and **TX Enable** are separate controls. Choose **Practice** to try sequencing without transmitting. Tap a station to follow it. Hold its row or double-click to prepare a reply. Tap the waterfall for RX, or hold it or right-click to position the TX marker.

Before using **Live RF**, verify the band, frequency, station settings, power and clock. In **Setup → TX Audio Calibration**, run **Calibrate in K4 TEST** and check that the band shows a saved measurement. **TEST calibration can switch an external amplifier relay.** A practice calibration is simulated.

**Operating offline?** If you see “UTC sync unconfirmed. Check the K4 clock.” when you tap **TX Enable**, compare the K4 clock with a reliable UTC source. The reminder clears on its own. Accurate timing still matters for decoding and transmitting. If the clock jumps while TX is enabled, the app stops transmission and you’ll need to check the time and enable TX again.

With live transmission enabled, selecting a reply can start it immediately. **Halt** stops the current attempt and leaves TX enabled. **Hide** leaves sequencing active. Use the header control to return to **Receive Only** when finished.

## Removal and recovery

**Export your log first.** Insert a separate, single-volume FAT32 drive in the front USB port and choose **Setup → Logbook → Export All**. Verify your ADIF file before removal.

**From the touchscreen** — Return to receive and turn TX off. Tap **SETUP → Uninstall FT8/FT4**. If Winlink or another app uses the custom Fn row, Setup names the other app and asks **Uninstall FT8/FT4 only?** Confirm to remove FT8/FT4, its private data and its own Fn button, or tap **Cancel**. If FT8/FT4 is the only Fn app, you can choose **Keep Fn Row** or **Remove Fn Row**. Both displays restart during removal.

Uninstall permanently deletes the app, its internal log, saved app login, settings, calibrations and station files. It preserves the K4 globe password, exported logs and the keyboard/MIDI mapper. The **Remove k4user** checkbox starts unchecked. Select it to remove the unused locked service account and its private group along with FT8/FT4. Winlink, the mapper or another account dependency prevents removal of `k4user`.

**If the display fails to start** — Boot the SystemRescue stick again. To restore the stock Fn menu while preserving the log, settings and installed services, run this command and follow the disk confirmation prompts.

```bash
bash /run/archiso/bootmnt/K4-FT8/Install-K4-FT8 --disable-ui
```

This disables **all** custom Fn buttons across reboots. Use the same command with `--enable-ui` to restore them. Use `--uninstall` for permanent FT8/FT4 removal. If another app uses the row, the USB uninstaller requires you to type `REMOVE FT8 ONLY` to proceed. Press Enter at that prompt to cancel.

## Source and credits

[Build and test instructions](BUILDING.md) · [Installer details](installer/README.md) · [Shared Fn row](FN-ROW.md) · [Third-party notices and licenses](LICENSES/NOTICE.md)

K4-FT8 uses work from QK4 Mobile, WSJT-X, ft8_lib and KISS FFT. The [matching source archive](https://github.com/worldwidedx/K4-FT8/archive/refs/tags/v0.1.6-beta.zip) includes the codec sources and build scripts. This repository is published for reading and downloading. Public pull requests and issues are disabled.
