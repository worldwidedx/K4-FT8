"""Build the dual-mode FT8/FT4 decoder or encoder against the K4 firmware runtime."""

import argparse
import os
import subprocess
import tempfile
from pathlib import Path


def build(sdk, mobile, runtime, output, *, encode=False):
    cross = sdk / "cross/usr"
    prefix = cross / "bin/x86_64-linux-gnu"
    cc = str(prefix) + "-gcc-13"
    cxx = str(prefix) + "-g++-13"
    gcc = cross / "lib/gcc-cross/x86_64-linux-gnu/13"
    crt = cross / "x86_64-linux-gnu/lib"
    qt = sdk / "5.14.2/gcc_64/include"
    codec = mobile / "third_party/ft8_lib"
    ft8 = mobile / "src/ft8"
    env = dict(os.environ, LD_LIBRARY_PATH=str(cross / "lib/aarch64-linux-gnu"))
    flags = ["-O2", "-fPIC", "-march=x86-64", "-I" + str(codec)]
    codec_sources = [
        "common/monitor.c", "fft/kiss_fft.c", "fft/kiss_fftr.c", "ft8/constants.c",
        "ft8/crc.c", "ft8/decode.c", "ft8/encode.c", "ft8/ldpc.c", "ft8/message.c", "ft8/text.c",
    ]
    sources = [Path(__file__).with_name("decode.cpp"), ft8 / "ft8snr.cpp"]
    link_options = []
    if encode:
        codec_sources = ["ft8/constants.c", "ft8/crc.c", "ft8/encode.c", "ft8/message.c", "ft8/text.c"]
        sources = [Path(__file__).with_name("encode.cpp"), ft8 / "ft8transmitter.cpp"]
        # Keep Mobile's exact waveform generator. Discard its QObject transmitter,
        # which belongs to the Android audio thread and has no role in this worker.
        flags += ["-ffunction-sections", "-fdata-sections", "-fvisibility=hidden", "-I" + str(mobile / "src")]
        link_options = ["-Wl,--gc-sections"]
    with tempfile.TemporaryDirectory(prefix="k4-ft8-build-") as temp:
        if encode:
            local_symbols = Path(temp) / "encoder.map"
            local_symbols.write_text("{ local: *; };\n")
            link_options.append("-Wl,--version-script=" + str(local_symbols))
        objects = []
        for name in codec_sources:
            obj = Path(temp) / (Path(name).name + ".o")
            subprocess.run([cc, *flags, "-std=gnu99", "-c", codec / name, "-o", obj], env=env, check=True)
            objects.append(obj)
        for source in sources:
            obj = Path(temp) / (source.stem + ".o")
            subprocess.run([cxx, *flags, "-std=c++17", "-DQT_NO_DEBUG", "-I" + str(ft8),
                            "-I" + str(qt), "-I" + str(qt / "QtCore"), "-c", source, "-o", obj],
                           env=env, check=True)
            objects.append(obj)
        # Resolve versions against firmware libraries, including libc_start_main.
        subprocess.run([cxx, "-pie", "-nostdlib", *link_options, "-Wl,--dynamic-linker=/lib/ld-linux-x86-64.so.2",
                        crt / "Scrt1.o", crt / "crti.o",
                        gcc / "crtbeginS.o", *objects, "-L" + str(runtime / "usr/lib"),
                        "-L" + str(runtime / "lib"), "-Wl,--allow-shlib-undefined",
                        "-l:libQt5Core.so.5", "-l:libstdc++.so.6", "-l:libgcc_s.so.1",
                        "-l:libm.so.6", "-l:libc.so.6", gcc / "crtendS.o", crt / "crtn.o",
                        "-o", output], env=env, check=True)


if __name__ == "__main__":
    project = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, default=Path("/var/tmp/k4-ft8-sdk"))
    parser.add_argument("--mobile", type=Path, default=project / "deps/QK4-Mobile")
    parser.add_argument("--runtime", type=Path, required=True, help="Root of the compatible x86-64 Linux runtime")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--encode", action="store_true", help="build the K4 FT8/FT4 waveform generator")
    args = parser.parse_args()
    name = "k4-ft8-encode" if args.encode else "k4-ft8-decode"
    build(args.sdk, args.mobile, args.runtime, args.output or Path(__file__).with_name(name), encode=args.encode)
