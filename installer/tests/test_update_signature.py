"""Use a disposable OpenSSL key and simulated releases. Never touch dist/."""
import contextlib
import gzip
import io
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import build
from runtime import layout, updates


def archive(entries):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, content in entries:
            member = tarfile.TarInfo(name)
            if content is None:
                member.type = tarfile.SYMTYPE
                member.linkname = "updates.py"
                tar.addfile(member)
            else:
                member.size = len(content)
                tar.addfile(member, io.BytesIO(content))
    return gzip.compress(buffer.getvalue(), mtime=0)


def package(data):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("K4-FT8/payload.tar.gz", data)
        z.writestr("K4-FT8/offline.py", b"raise RuntimeError('Never import USB code')")
    return buffer.getvalue()


class Format(unittest.TestCase):
    def test_release_order(self):
        versions = ("v0.1.2", "v0.1.3-beta", "v0.1.3", "v0.1.10-beta", "v0.11.0", "v1.0.0")
        self.assertEqual(sorted(reversed(versions), key=updates._order), list(versions))
        for invalid in ("1.2.3", "v1.2.3-alpha", "v1.02.3", "v1.0", "v1.0.0\n"):
            with self.subTest(invalid=invalid), self.assertRaises(RuntimeError):
                updates._order(invalid)

    def test_unsigned_or_oversize(self):
        for data in (b"", package(b"unsigned"), bytes(updates.MAX_ZIP + 1)):
            with self.assertRaisesRegex(RuntimeError, "Unsigned"):
                updates.verify(data)


@unittest.skipUnless(shutil.which("openssl"), "OpenSSL 3 needed for disposable release signatures")
class Signed(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not subprocess.check_output(["openssl", "version"]).startswith(b"OpenSSL 3."):
            raise unittest.SkipTest("OpenSSL 3 needed for disposable release signatures")
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.key = Path(temp.name) / "ephemeral.pem"
        subprocess.run(["openssl", "genpkey", "-algorithm", "Ed25519", "-out", str(cls.key)], check=True)
        public = subprocess.check_output(["openssl", "pkey", "-in", str(cls.key), "-pubout", "-outform", "DER"])
        pin = patch.object(updates, "PUBLIC_KEY", public[-32:])
        pin.start()
        cls.addClassCleanup(pin.stop)
        cls.files = {name: name.encode() for name in layout.FILES | {"libk4fnrow.so"}}
        cls.files["updates.py"] = Path(updates.__file__).read_bytes().replace(b"\r\n", b"\n")
        cls.payload = archive(cls.files.items())
        cls.raw = package(cls.payload)
        cls.signed = build.sign(cls.raw, cls.key)

    def test_signed_zip_and_payload(self):
        self.assertEqual(build.sign(self.raw, self.key), self.signed)
        with zipfile.ZipFile(io.BytesIO(self.signed)) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(z.read("K4-FT8/payload.tar.gz"), self.payload)
        self.assertEqual(updates.verify(self.signed, current="v0.0.0-beta"), (updates.VERSION, self.files))
        with self.assertRaisesRegex(RuntimeError, "already installed"):
            updates.verify(self.signed)
        with self.assertRaisesRegex(RuntimeError, "older"):
            updates.verify(self.signed, current="v999999.999999.999999")

    def test_modified_input_rejected_before_archive_parsing(self):
        data = self.signed
        with patch.object(zipfile, "ZipFile", side_effect=AssertionError("Parsed unsigned ZIP")):
            for index in (0, 100, len(data) - updates.COMMENT - 1,
                          data.rindex(updates.VERSION.encode()) + 1, len(data) - 1):
                changed = data[:index] + (b"1" if data[index] == 48 else b"0") + data[index + 1:]
                with self.subTest(index=index), self.assertRaisesRegex(RuntimeError, "Unsigned"):
                    updates.verify(changed)
            for altered in (b"x" + data, data[:-1], data + b"x"):
                with self.assertRaisesRegex(RuntimeError, "Unsigned"):
                    updates.verify(altered)
            with patch.object(updates, "PUBLIC_KEY", bytes(range(32))), self.assertRaises(RuntimeError):
                updates.verify(data)
            with patch.object(updates, "DOMAIN", b"Other app"), self.assertRaisesRegex(RuntimeError, "Unsigned"):
                updates.verify(data)
            with patch.object(updates, "PUBLIC_KEY", bytes(32)), self.assertRaisesRegex(RuntimeError, "cannot verify"):
                updates.verify(data)
            with patch.object(updates.ct, "CDLL", side_effect=OSError), self.assertRaisesRegex(RuntimeError, "cannot verify"):
                updates.verify(data)

    def test_invalid_signed_payload_rejected_by_device_verifier(self):
        original = list(self.files.items())
        bad = dict(self.files)
        bad["updates.py"] = b"VERSION = 'v9.9.9'\n"
        for entries in (original[:-1], original + original[:1], original + [("../other", b"x")],
                        list(bad.items()), [(original[0][0], None)] + original[1:]):
            with self.assertRaisesRegex(RuntimeError, "Incompatible"):
                build.sign(package(archive(entries)), self.key)
        with patch.object(updates, "MAX_TAR", 1024), self.assertRaisesRegex(RuntimeError, "Incompatible"):
            build.sign(self.raw, self.key)
        with self.assertRaisesRegex(RuntimeError, "damaged"):
            build.sign(package(b"bad gzip"), self.key)

    def test_packager_outputs_and_failed_signing(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(io.StringIO()):
            path = Path(temp) / "K4-FT8-Install.zip"
            with patch.multiple(build, DIST=Path(temp), ZIP=path, payload=lambda: self.payload):
                build.build()
                with self.assertRaisesRegex(RuntimeError, "Unsigned"):
                    updates.verify(path.read_bytes())
                build.build(self.key)
                data = path.read_bytes()
                self.assertEqual(updates.verify(data, current="v0.0.0-beta")[1], self.files)
                checksum = path.with_suffix(".zip.sha256")
                self.assertEqual(checksum.read_text(), layout.sha(data) + "  " + path.name + "\n")
                with patch.object(updates, "PUBLIC_KEY", bytes(32)), self.assertRaises(RuntimeError):
                    build.build(self.key)
                self.assertEqual(path.read_bytes(), data)
