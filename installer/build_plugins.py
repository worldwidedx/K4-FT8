"""Cross-build both Qt plug-ins for x86-64 Linux from an arm64 Linux host."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def build(sdk, runtime, output):
    qt = sdk / "5.14.2/gcc_64"
    cross = sdk / "cross/usr"
    cxx = cross / "bin/x86_64-linux-gnu-g++-13"
    gcc = cross / "lib/gcc-cross/x86_64-linux-gnu/13"
    env = dict(os.environ, LD_LIBRARY_PATH=str(cross / "lib/aarch64-linux-gnu"))
    moc = ["qemu-x86_64", "-L", runtime, runtime / "lib/ld-linux-x86-64.so.2",
           "--library-path", f"{runtime}/usr/lib:{runtime}/lib", qt / "bin/moc"]
    output.mkdir(parents=True, exist_ok=True)
    for key, name in (("k4fnrow", "fnrow"), ("k4ft8", "ft8")):
        src = ROOT / (name + ".cpp")
        modules = ["Core", "Gui", "Widgets"]
        libs = ["Qt5Widgets.so.5", "Qt5Gui.so.5", "Qt5Core.so.5",
                "stdc++.so.6", "gcc_s.so.1", "c.so.6"]
        if key == "k4ft8":
            modules.append("Network")
            libs.append("Qt5Network.so.5")
        with tempfile.TemporaryDirectory(prefix="k4-qt-") as tmp:
            includes = [f"-I{qt}/include", *(f"-I{qt}/include/Qt{m}" for m in modules),
                        f"-I{ROOT}", f"-I{tmp}"]
            subprocess.run([*moc, *includes, src, "-o", Path(tmp) / (name + ".moc")], check=True)
            target = output / ("lib" + key + ".so")
            subprocess.run([cxx, "-O2", "-fPIC", "-shared", "-std=c++14", *includes,
                            "-DQT_NO_DEBUG", *(f"-DQT_{m.upper()}_LIB" for m in modules),
                            "-nostdlib", gcc / "crtbeginS.o", src, f"-L{runtime}/usr/lib",
                            f"-L{runtime}/lib", *("-l:lib" + lib for lib in libs),
                            gcc / "crtendS.o", "-o", target], check=True, env=env)
            print(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, default=Path("/var/tmp/k4-ft8-sdk"))
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ROOT)
    args = parser.parse_args()
    build(args.sdk, args.runtime.resolve(), args.output)
