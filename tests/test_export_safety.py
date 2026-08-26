"""Export hardening. The scout sheet carries text scraped off public web pages
straight into a spreadsheet, and the export path comes from a request body."""

import csv

import pytest

from cutup import scout

MALICIOUS = "=cmd|'/c calc'!A1"


def _rows(**tags):
    base = {"play_no": 1, "film": "G", "down": "1"}
    base.update(tags)
    return [base]


# -- formula injection -----------------------------------------------------


def test_a_scraped_formula_is_defused_in_csv(tmp_path):
    out = scout.to_csv(_rows(pbp_text=MALICIOUS), tmp_path / "s.csv")
    line = list(csv.reader(out.open(encoding="utf-8-sig")))[1]
    cell = next(c for c in line if "cmd" in c)
    assert cell.startswith("'"), "a spreadsheet would run this on open"


@pytest.mark.parametrize("evil", ["=1+1", "+1+1", "@SUM(A1)", "-2+3+cmd|' /c calc'!A0",
                                  "\tSUM(A1)", "\rSUM(A1)"])
def test_every_formula_lead_character_is_defused(evil):
    assert scout._defuse(evil).startswith("'")


@pytest.mark.parametrize("number", ["-7", "-0.5", "3", "0", "12.5"])
def test_real_negative_numbers_are_left_alone(number):
    """A -7 yard gain must stay a number a coach can sort and total."""
    assert scout._defuse(number) == number


def test_ordinary_text_is_untouched():
    assert scout._defuse("Trips Right") == "Trips Right"
    assert scout._defuse("") == ""
    assert scout._defuse(None) == ""


def test_xlsx_marks_a_formula_cell_as_text_without_an_apostrophe(tmp_path):
    """xlsx can flag the cell type, so it needs no cosmetic prefix."""
    openpyxl = pytest.importorskip("openpyxl")
    out = scout.to_xlsx(_rows(pbp_text=MALICIOUS), tmp_path / "s.xlsx")
    ws = openpyxl.load_workbook(out).active
    cell = next(c for c in ws[2] if c.value and "cmd" in str(c.value))
    assert cell.data_type == "s", "cell would be evaluated as a formula"
    assert cell.value == MALICIOUS          # value preserved, no apostrophe added


def test_xlsx_leaves_normal_values_as_they_were(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    out = scout.to_xlsx(_rows(gain="-7", off_form="Trips"), tmp_path / "s.xlsx")
    ws = openpyxl.load_workbook(out).active
    values = [c.value for c in ws[2]]
    assert "-7" in values and "Trips" in values


# -- serving beyond this machine -------------------------------------------

from cutup.cli import public_bind_warning      # noqa: E402


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", "LOCALHOST", " 127.0.0.1 "])
def test_loopback_binds_say_nothing(host):
    assert public_bind_warning(host) == []


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.50", "::", "10.0.0.4"])
def test_a_public_bind_is_called_out(host):
    lines = public_bind_warning(host)
    assert lines, f"{host} exposes the library with no password and said nothing"
    joined = " ".join(lines)
    assert "no password" in joined and host in joined
