#!/bin/bash
# Install on an inactive K4 disk from SystemRescue, like the K4 mapper.
set -Eeuo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd -P)
usage() {
    echo "Usage: bash Install-K4-FT8 [--target /dev/sdXN] [--no-reboot] [--disable-ui|--enable-ui|--uninstall]"
    echo "The default installs FT8/FT4 or updates an existing installation in place."
    echo "Updates preserve the logbook, saved app login, settings and calibration."
    echo "Recovery --uninstall removes FT8/FT4, its private data and any unused custom Fn row."
    echo "Use --disable-ui to bypass all custom Fn buttons while retaining data."
    echo "Use --enable-ui to restore the shared Fn row after recovery."
    echo "Each operation requires a typed confirmation on the rescue console."
}
die() { echo "$*" >&2; exit 1; }
original=("$@")
target= action=install reboot_after=1
while (($#)); do
    case "$1" in
        --help) usage; exit 0;;
        --target) [[ $# -gt 1 && -n $2 && -z $target ]] || { usage; exit 2; }
                  target=$2; shift 2;;
        --uninstall|--disable-ui|--enable-ui)
            [[ $action == install ]] || die "Choose one recovery action."
            action=${1#--}; shift;;
        --no-reboot) reboot_after=0; shift;;
        *) usage; exit 2;;
    esac
done
python3 -B "$here/target_partitions.py" --verify "$here"
(( EUID == 0 )) || die "Run from the root console of SystemRescue."
if [[ ${K4_FT8_PRIVATE_NS:-} != "$$" ]]; then
    exec unshare --mount --propagation private bash -c \
        'export K4_FT8_PRIVATE_NS=$$; exec bash "$@"' bash "$here/install.sh" "${original[@]}"
fi
tmp=$(mktemp -d)
root=$tmp/root
mkdir "$root"
cleanup() {
    if mountpoint -q "$root"; then umount -R "$root" || return 1; fi
    rmdir "$root" "$tmp"
}
trap 'cleanup' EXIT
available() {
    lsblk --json --tree --bytes -o PATH,TYPE,SIZE,FSTYPE,TRAN,RM,RO,MOUNTPOINTS |
        python3 -B "$here/target_partitions.py"
}
compatible() {
    local dir
    for dir in run dev proc sys usr usr/sbin etc var; do
        [[ -d $root/$dir && ! -L $root/$dir ]] || return 1
    done
    [[ ! -L $root/opt && ! -L $root/var/local &&
       -x $root/usr/sbin/ksrv && -x $root/usr/sbin/kui && -f $root/etc/passwd &&
       -s $root/etc/hostname && -f $root/etc/fstab && ! -L $root/etc/fstab &&
       ! -L $root/etc/hostname ]] || return 1
    # /var/volatile and /boot are separate on the owner's K4. Neither is
    # an install target. All directories we DO modify must live on this root.
    awk '$1 !~ /^#/ && ($2 ~ /^\/(opt|etc|usr|var\/local)(\/|$)/ || $2 == "/var") {bad=1}
         END {exit bad}' "$root/etc/fstab"
}
install_operation() {
    # Only inspect the location here. The offline installer verifies the
    # managed files, account and startup configuration before any update.
    local app="$root/opt/k4-ft8"
    if [[ -L $app || ( -e $app && ! -d $app ) ]]; then
        die "Unexpected FT8/FT4 installation path. Check the selected disk."
    elif [[ -d $app ]]; then
        [[ ! -L $app/managed.sha256 && -f $app/managed.sha256 ]] ||
            die "Missing or invalid FT8/FT4 installation manifest. Check the selected disk."
        echo update
    else
        echo install
    fi
}
lsblk -e 7 -o PATH,TYPE,SIZE,FSTYPE,MODEL,TRAN,RM,MOUNTPOINTS
options=$(available)
[[ -n $options ]] || die "No available internal ext4 partition. Check the disk list above."
largest= suggested=
while read -r size path; do
    if [[ -z $largest ]]; then largest=$size; suggested=$path
    elif [[ $size == "$largest" ]]; then suggested=
    fi
done <<< "$options"
if [[ -n $suggested ]]; then
    echo "Likely K4 root: $suggested (largest available internal ext4 partition)."
else
    echo "Several partitions tie for largest. Review the disk list before choosing."
fi
explicit=$target
while true; do
    if [[ -z $target ]]; then
        read -r -p "Type the target partition path, or q to cancel: " target || die "Cancelled."
        [[ $target != q ]] || die "Cancelled."
    fi
    dev=$(readlink -e -- "$target") || dev=
    reason=
    if [[ -z $dev ]] || ! cut -d ' ' -f 2 <<< "$options" | grep -Fxq -- "$dev"; then
        reason="Choose an available internal ext4 partition from the disk list."
    elif ! mount -t ext4 -o ro,noload,nodev,nosuid "$dev" "$root"; then
        reason="Could not open $dev read-only."
    elif ! compatible; then
        reason="Missing Elecraft K4 files or unsupported partition layout on $dev."
    else
        break
    fi
    if mountpoint -q "$root"; then umount "$root"; fi
    [[ -z $explicit ]] || die "$reason"
    echo "$reason" >&2
    target=
done
printf 'Selected %s, hostname ' "$dev"
cat "$root/etc/hostname"
echo
operation=$action
if [[ $action == uninstall ]]; then
    echo "WARNING: permanently remove FT8/FT4 from $dev."
    echo "If another app uses the custom Fn row, you will be asked to remove FT8/FT4 only."
    echo "Otherwise the empty Fn row will be removed. The shared k4user account is kept by default."
    echo "If the account is unused, you can choose to remove it too."
    echo "This deletes the app's internal logbook, saved app login, settings, ALLCALL and support files."
    echo "Your K4 Globe password, USB exports and MIDI/keyboard mapper stay unchanged."
    echo "To keep the log, cancel and export it before continuing."
    confirmation="UNINSTALL FT8/FT4 $dev"
elif [[ $action == disable-ui || $action == enable-ui ]]; then
    echo "This affects the shared custom Fn row and ALL apps on it."
    echo "App services, settings, saved login and logbook stay in place."
    if [[ $action == disable-ui ]]; then
        echo "Use only the stock Fn menu on the next and subsequent boots."
        confirmation="DISABLE UI $dev"
    else
        echo "Load the shared custom Fn row again on subsequent boots."
        confirmation="ENABLE UI $dev"
    fi
else
    operation=$(install_operation)
    if [[ $operation == update ]]; then
        echo "Existing FT8/FT4 installation found on $dev."
        echo "Update in place, or verify the installation if it is already current."
        echo "Your logbook, saved app login, settings and per-band calibration will be preserved."
        confirmation="UPDATE $dev"
    else
        echo "Install FT8/FT4 for automatic startup on $dev using a limited k4user account."
        confirmation="INSTALL $dev"
    fi
    echo "All K4 firmware releases are eligible. Display and radio compatibility may vary."
    echo "If the displays fail, boot this USB again and run Install-K4-FT8 --disable-ui."
fi
printf 'Type %s to continue: ' "$confirmation"
IFS= read -r answer || die "Cancelled before writing."
[[ $answer == "$confirmation" ]] || die "Cancelled before writing."
umount "$root"
available | cut -d ' ' -f 2 | grep -Fxq -- "$dev" || die "Target is no longer available."
mount -t ext4 "$dev" "$root"
compatible || die "Target failed the second K4 filesystem check."
if [[ $action == install ]]; then
    current=$(install_operation)
    [[ $current == "$operation" ]] || die "FT8/FT4 installation changed since confirmation. Run the installer again."
fi
for dir in dev proc sys; do
    mount --rbind "/$dir" "$root/$dir"
    mount --make-rslave "$root/$dir"
done
mount -t tmpfs -o mode=0755,nosuid,nodev tmpfs "$root/run"
stage="$root/run/k4-ft8-installer"
mkdir -m 755 "$stage"
for file in offline.py account.py payload.tar.gz SHA256SUMS; do
    install -m 0644 "$here/$file" "$stage/$file"
done
python3 -B "$here/target_partitions.py" --verify "$stage"
chroot "$root" /usr/bin/python3 -B /run/k4-ft8-installer/offline.py "$action"
sync -f "$root"
cleanup
trap - EXIT
echo "FT8/FT4 $operation completed. Unmounted $dev."
if (( reboot_after )); then
    echo "Rebooting. Select the internal K4 disk at boot."
    systemctl reboot
fi
