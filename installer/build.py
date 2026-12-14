"""Create a reproducible, data-free SystemRescue overlay on the build PC."""
import ast
import gzip
import hashlib
import io
from pathlib import Path
import tarfile
import zipfile

from runtime import layout

HERE = Path(__file__).resolve().parent
SRC = HERE.parent
MEDIA = HERE / "K4-FT8"
DIST = SRC / "dist"
ZIP = DIST / "K4-FT8-Install.zip"


def content(path):
    data = path.read_bytes()
    if path.suffix in (".py", ".sh", ".txt") or path.name == "Install-K4-FT8":
        data = data.replace(b"\r\n", b"\n")
    if path.suffix == ".py":
        ast.parse(data.decode(), feature_version=(3, 8))
    if path.suffix == ".so" or path.name.startswith("k4-ft8-"):
        if data[:6] != b"\x7fELF\x02\x01" or data[18:20] != b"\x3e\x00":
            raise ValueError("Expected a K4 x86-64 binary: " + str(path))
    return data


def payload():
    out = io.BytesIO()
    programs = {}
    with tarfile.open(fileobj=out, mode="w") as tar:
        for name in sorted(layout.FILES | {"libk4fnrow.so"}):
            if name.endswith(".so") or name == "trial.py":
                path = SRC / Path(name).name
            elif name in ("admin.py", "layout.py", "usb_bridge.py"):
                path = HERE / "runtime" / name
            else:
                path = SRC / "receiver" / name
            data = content(path)
            if name in layout.FILES:
                programs[name] = data
            info = tarfile.TarInfo(name)
            info.mode = 0o755 if name.startswith("k4-ft8-") else 0o644
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    print("SHA-256 of managed.sha256:", layout.sha(layout.manifest(programs).encode("ascii")))
    return gzip.compress(out.getvalue(), mtime=0)


def build():
    names = ("Install-K4-FT8", "install.sh", "account.py", "offline.py", "target_partitions.py", "README.txt")
    files = {name: content(MEDIA / name) for name in names}
    files["payload.tar.gz"] = payload()
    # The distribution notices travel with the USB files, outside the radio's
    # managed payload. A missing attribution must fail the build.
    for name in ("NOTICE.md", "GPL-3.0-or-later.txt", "MIT-ft8_lib.txt",
                 "BSD-3-Clause-KISS-FFT.txt", "cty.dat_copyright.txt"):
        files["LICENSES/" + name] = (SRC / "LICENSES" / name).read_bytes()
    files["SHA256SUMS"] = "".join(layout.sha(files[n])+"  "+n+"\n" for n in sorted(files)).encode("ascii")
    DIST.mkdir(exist_ok=True)
    with zipfile.ZipFile(ZIP, "w") as package:
        for name, data in files.items():
            info = zipfile.ZipInfo("K4-FT8/" + name)
            info.create_system = 3
            info.external_attr = (0o100755 if name in names[:2] else 0o100644) << 16
            package.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(ZIP) as package:
        assert package.testzip() is None
        assert all(package.read("K4-FT8/" + n) == data for n, data in files.items())
    digest = hashlib.sha256(ZIP.read_bytes()).hexdigest()
    ZIP.with_suffix(".zip.sha256").write_bytes((digest + "  " + ZIP.name + "\n").encode())
    print(ZIP, ZIP.stat().st_size, digest)


if __name__ == "__main__":
    build()
