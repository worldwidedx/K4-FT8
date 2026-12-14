"""SystemRescue target discovery, adapted from the K4 MIDI and Keyboard Mapper."""
import hashlib
import json
from pathlib import Path
import re
import sys


def partitions(disks):
    candidates = []
    for disk in disks:
        if (disk["type"] != "disk" or disk["tran"] == "usb" or disk["rm"]
                or disk["ro"]):
            continue
        # Exclude the entire rescue disk, even with unknown USB transport.
        pending = [disk]
        while pending:
            node = pending.pop()
            if "/run/archiso/bootmnt" in (node["mountpoints"] or []):
                break
            pending.extend(node.get("children", []))
        else:
            for part in disk.get("children", []):
                if (part["type"] == "part" and part["fstype"] == "ext4"
                        and not part["ro"] and not part.get("rm")
                        and not any(part["mountpoints"] or [])
                        and not part.get("children")
                        and re.fullmatch(r"/dev/[a-zA-Z0-9_-]+", part["path"])):
                    candidates.append((int(part["size"]), part["path"]))
    return sorted(candidates, reverse=True)


def verify(folder):
    """Check for corrupt or incomplete copies without following manifest paths."""
    manifest = folder / "SHA256SUMS"
    if manifest.is_symlink() or not manifest.is_file():
        raise SystemExit("Missing SHA256SUMS. Extract the complete K4-FT8 package.")
    hashes = {}
    for line in manifest.read_text(encoding="ascii").splitlines():
        match = re.fullmatch(r"([0-9A-Fa-f]{64}) [ *](?:\./)?(.+)", line)
        if not match or match[2] in hashes:
            raise SystemExit("Invalid or duplicate entry in SHA256SUMS.")
        hashes[match[2]] = match[1].lower()
    for name in ("offline.py", "account.py", "payload.tar.gz"):
        path = folder / name
        if (path.is_symlink() or not path.is_file() or not path.stat().st_size
                or hashlib.sha256(path.read_bytes()).hexdigest() != hashes.get(name)):
            raise SystemExit("Missing or damaged " + name + ". Extract the complete K4-FT8 package.")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--verify":
        verify(Path(sys.argv[2]))
    else:
        for size, path in partitions(json.load(sys.stdin)["blockdevices"]):
            print(size, path)
