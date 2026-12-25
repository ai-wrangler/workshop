"""Spec comparison and text folding: no database needed."""
import pytest

from app import specs
from app.text import fold, query_terms, stem


@pytest.mark.parametrize("req,value,expected", [
    ("3.3V", "3.3-5 V", "ok"),
    ("3.3V", "5 V", "differs"),
    ("5V", "3.3V", "differs"),
    (">=2A", "3 A", "ok"),
    (">=2A", "500 mA", "differs"),
    (">=2000mAh", "2600 mAh", "ok"),
    (">=2000mAh", "1200mAh", "differs"),
    ("<=40mm", "38 mm", "ok"),
    ("<= 40 mm", "4.5 cm", "differs"),
    ("I2C", "I2C/SPI", "ok"),
    ("SPI or I2C", "I2C", "ok"),
    ("I2C", "1-Wire", "differs"),
    ("3.3-5V", "1.8-5.5V", "ok"),
    ("3.3-5V", "3.3V", "differs"),
    (">=150x150x100mm", "220x220x250 mm", "ok"),
    (">=250x250x250mm", "220x220x250 mm", "differs"),
    ("PETG", "PLA, PETG, TPU", "ok"),
    ("10k", "10 kΩ", "ok"),
    ("0.96 inch", "0.96\"", "ok"),
])
def test_check(req, value, expected):
    assert specs.check(req, value)[0] == expected, specs.check(req, value)


def test_unknown_when_missing():
    assert specs.check("3.3V", None)[0] == "unknown"


def test_find_value_synonyms():
    found = specs.find_value({"supply_voltage": {"value": "3-5.5 V", "source": "label"}}, "voltage")
    assert found == ("supply_voltage", "3-5.5 V", "label")


def test_fold_and_stem():
    assert fold("Skrūves Ģērbšanās") == "skruves gerbsanas"
    assert stem("rezistori") == "rezistor"
    assert stem("skruves") == "skruv"


def test_query_terms_translate():
    terms = query_terms("rezistori")
    assert any("resistor" in t for t in terms[0])
    assert any("skruv" in t for t in query_terms("screws")[0])
