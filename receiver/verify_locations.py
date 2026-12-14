"""Offline FT8 sender and DXCC/grid regression tests."""

from pathlib import Path
import unittest

from locations import Countries, GridStates, describe, grid, sender


FIXTURE = b"""United States: 05: 08: NA: 37.53: 91.67: 5.0: K:
  K,W,N,W6(3)[6],=K1ABC(4),=K1ABC/P(3);
Canary Islands: 33: 36: AF: 28.32: 15.85: 0.0: EA8:
  EA8,=K2ABC;
Spain: 14: 37: EU: 40.37: 4.88: -1.0: EA:
  EA;
Guantanamo Bay: 08: 11: NA: 20: 75: 5: KG4:
  KG4;
Alaska: 01: 01: NA: 63: 152: 9: KL:
  KL;
Canada: 05: 09: NA: 44: 70: 5: VE:
  VE,VE6(4)[2],=VER20261130;
Italy: 15: 28: EU: 42: -12: -1: I:
  I,=IT9ABC;
Sicily: 15: 28: EU: 37: -14: -1: *IT9:
  IT9,=IT9ABC;
"""


class TestLocations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.countries = Countries.parse(FIXTURE, require_complete=False)
        cls.grids = GridStates.parse(b"CM<87:CA>\nFN<42:CT-RI-MA-NH,35:NY-VY>", require_complete=False)

    def test_bundled_files(self):
        folder = Path(__file__).resolve().parent
        countries = Countries.parse((folder / "cty.dat").read_bytes())
        # The official WSJT-X distribution has its own update schedule.
        self.assertGreaterEqual(countries.version, "20250115")
        self.assertEqual(countries.lookup("DL1ABC")["prefix"], "DL")
        states = GridStates.parse((folder / "grid.dat").read_bytes())
        self.assertEqual(states.lookup("EM10"), "TX")
        self.assertEqual(states.lookup("FN32"), "NY/CT/MA/VT/NH")
        self.assertEqual(states.lookup("FN35"), "NY/VT")

    def test_exact_before_prefix_and_modifiers(self):
        self.assertEqual(self.countries.version, "20261130")
        self.assertEqual(self.countries.lookup("K1ABC")["zone"], 4)
        self.assertEqual(self.countries.lookup("K1ABC/P")["zone"], 3)
        self.assertEqual(self.countries.lookup("K1ABC/P/QRP")["zone"], 3)
        self.assertEqual(self.countries.lookup("K2ABC/P")["prefix"], "EA8")
        self.assertEqual(self.countries.lookup("K2ABCD")["prefix"], "K")
        self.assertEqual(self.countries.lookup(" <ve6abc> "),
                         {"country": "Canada", "zone": 4, "prefix": "VE"})
        self.assertEqual(self.countries.lookup("EA1ABC")["country"], "Spain")
        self.assertEqual(self.countries.lookup("EA8ABC")["country"], "Canary Islands")
        self.assertEqual(self.countries.lookup("IT9ABC")["country"], "Italy")
        self.assertEqual(self.countries.lookup("IT9XYZ")["country"], "Italy")

    def test_operating_prefix_and_suffix(self):
        for call in ("EA8/W1ABC", "W1ABC/EA8", "EA8/W1ABC/P", "W1ABC/EA8/M"):
            self.assertEqual(self.countries.lookup(call)["prefix"], "EA8", call)
        for call in ("W6ABC/P", "W6ABC/QRP", "W6ABC/2"):
            self.assertEqual(self.countries.lookup(call)["zone"], 3, call)
        for call in ("<...>", "", "RR73", "W6ABC/MM", "W6ABC/AM", "QX0XYZ", "W1ABC//X"):
            self.assertEqual(self.countries.lookup(call), {}, call)
        self.assertEqual(self.countries.lookup("KG4AB")["prefix"], "KG4")
        self.assertEqual(self.countries.lookup("KG4ABC")["prefix"], "K")

    def test_ft8_sender(self):
        for line in ("CQ W1ABC FN42", "CQ DX W1ABC FN42", "CQ 123 W1ABC FN42",
                     "CQ POTA W1ABC", "CQ_TEST W1ABC FN42", "QRZ W1ABC",
                     "K2XYZ <W1ABC> R-15", "<...> W1ABC 73", "DE W1ABC FN42"):
            self.assertEqual(sender(line), "W1ABC", line)
        self.assertEqual(sender("CQ EA8/W1ABC"), "EA8/W1ABC")
        for line in ("CQ <...> FN42", "K1ABC <...> RR73", "CQ", "HELLO WORLD", "CQ DX"):
            self.assertEqual(sender(line), "", line)
        self.assertEqual(grid("CQ DX W1ABC FN42"), "FN42")
        self.assertEqual(grid("W1ABC K2XYZ RR73"), "")
        self.assertEqual(grid("W1ABC K2XYZ R+03"), "")

    def test_state_ambiguity_and_entity_scope(self):
        self.assertEqual(self.grids.lookup("cm87ba"), "CA")
        self.assertEqual(self.grids.lookup("FN42"), "CT/RI/MA/NH")
        self.assertEqual(self.grids.lookup("ZZ99"), "")
        self.assertEqual(self.grids.lookup("RR73"), "")
        self.assertEqual(describe("W6ABC", self.countries, "CA", include_zone=True), "CA")
        self.assertEqual(describe("KL7ABC", self.countries, "CA"), "CA")
        self.assertEqual(describe("VE6ABC", self.countries, "CA", include_zone=True), "Canada · 04")
        self.assertEqual(describe("W6ABC", self.countries, include_zone=True), "USA · 03")
        self.assertEqual(describe("EA8/W6ABC", self.countries, "CA", compact=True), "EA8")
        self.assertEqual(describe("W1ABC", None), "")

    def test_reject_bad_or_partial_downloads(self):
        # A valid first record alone and a complete but tiny dataset both
        # pass basic syntax, but neither is a usable Big CTY refresh.
        for data in (FIXTURE, FIXTURE.split(b";")[0] + b";", b"", b"<html>Error</html>"):
            with self.assertRaises(ValueError):
                Countries.parse(data)
        for data in (FIXTURE.rstrip()[:-1], FIXTURE.replace(b"(4)", b"(41)"),
                     FIXTURE.replace(b"91.67", b"NaN"), FIXTURE.replace(b"20261130", b"20261131"),
                     FIXTURE.replace(b"N,W6", b"N,,W6")):
            with self.assertRaises(ValueError):
                Countries.parse(data, require_complete=False)
        for data in (b"FN<42:MA>", b"FN<42:MA", b"FN<42:MA,42:CA>", b"FN<42:MA-123>"):
            with self.assertRaises(ValueError):
                GridStates.parse(data)


if __name__ == "__main__":
    unittest.main()
