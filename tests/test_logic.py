"""Tests für Ablesungen, Zählerwechsel, Formeln und CSV-Import."""

from datetime import UTC, datetime, timedelta

import pytest

from unsmart_meters.csv_import import parse_csv
from unsmart_meters.formula import (
    FormulaError,
    evaluate,
    format_number,
    parse_variables,
    variable_name,
    variables_in,
)
from unsmart_meters.readings import ReadingError, ReadingLog

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def test_add_and_interpolate():
    log = ReadingLog()
    log.add(T0, 100)
    log.add(T0 + timedelta(days=10), 110)
    assert log.total_at(T0 + timedelta(days=5)) == pytest.approx(105)
    assert log.daily_average() == pytest.approx(1)
    assert log.last_consumption() == 10


def test_backdated_insert_and_monotonic():
    log = ReadingLog()
    log.add(T0, 100)
    log.add(T0 + timedelta(days=10), 120)
    log.add(T0 + timedelta(days=5), 110)  # nachträglich
    assert [r.raw for r in log.readings] == [100, 110, 120]
    with pytest.raises(ReadingError):
        log.add(T0 + timedelta(days=11), 90)
    with pytest.raises(ReadingError):
        log.add(T0 + timedelta(days=2), 130)


def test_replace_meter_keeps_total():
    log = ReadingLog()
    log.add(T0, 500)
    log.replace_meter(T0 + timedelta(days=1), 510, 0)
    log.add(T0 + timedelta(days=2), 5)
    assert log.last.total == 515
    assert log.last.raw == 5


def test_roundtrip():
    log = ReadingLog()
    log.add(T0, 1.5, "x")
    assert ReadingLog.from_list(log.to_list()).last.note == "x"


def test_formula():
    assert evaluate("haupt - garten * 2", {"haupt": 10, "garten": 3}) == 4
    assert variables_in("max(a, b) + 1") == {"a", "b"}
    assert parse_variables("a=sensor.x\nb = sensor.y") == {
        "a": "sensor.x",
        "b": "sensor.y",
    }
    with pytest.raises(FormulaError):
        evaluate("__import__('os')", {})


def test_csv_header_and_german_numbers():
    rows = parse_csv(
        "Datum;Zählerstand;Notiz\n01.01.2026;1.234,5;Start\n02.01.2026 08:00;1240\n",
        UTC,
    )
    assert rows[0][1] == 1234.5 and rows[0][2] == "Start"
    assert rows[1][0] == datetime(2026, 1, 2, 8, 0, tzinfo=UTC)


def test_csv_positional():
    rows = parse_csv("2026-01-01,10.5\n2026-02-01,12\n", UTC)
    assert [r[1] for r in rows] == [10.5, 12]


def test_backdated_replacement_reassigns_later_readings():
    log = ReadingLog()
    log.add(T0, 100)
    log.add(T0 + timedelta(days=10), 110)
    # Wechsel vergessen: neuer Zähler zeigt später 3 und 7. Das würde als
    # unplausibel abgelehnt, daher mit erlaubten Rückgängen nachstellen
    log.allow_decrease = True
    log.add(T0 + timedelta(days=20), 3)
    log.add(T0 + timedelta(days=30), 7)
    log.allow_decrease = False
    moved = log.replace_meter(T0 + timedelta(days=15), 115, 0)
    assert moved == 2
    assert [round(r.total, 3) for r in log.readings] == [100, 110, 115, 115, 118, 122]
    assert len(log.replacements()) == 1


def test_backdated_replacement_inconsistent_is_rejected():
    log = ReadingLog()
    log.add(T0, 100)
    log.add(T0 + timedelta(days=10), 110)
    log.add(T0 + timedelta(days=20), 120)  # gehört eindeutig noch zum alten Zähler
    with pytest.raises(ReadingError):
        log.replace_meter(
            T0 + timedelta(days=15), 105, 50
        )  # 120 -> neuer Zähler ok, aber 105 < 110
    assert len(log.readings) == 3  # unverändert


def test_delete_replacement_restores_old_assignment():
    log = ReadingLog()
    log.add(T0, 100)
    log.replace_meter(T0 + timedelta(days=1), 110, 0)
    log.add(T0 + timedelta(days=2), 5)
    assert log.last.total == 115
    log.allow_decrease = True  # nach Entfernen des Wechsels wäre 5 < 100
    assert log.delete(T0 + timedelta(days=1, seconds=1))
    assert len(log.readings) == 2 and log.last.total == 5


def test_delete_replacement_without_old_final_reading():
    """Wechsel aus dem ECAS-Import haben keinen gespeicherten Endstand alt."""
    log = ReadingLog()
    log.add(T0, 100)
    log.add(T0 + timedelta(days=1), 110)
    log.start_new_meter(T0 + timedelta(days=2), 0)  # wie beim ECAS-Import
    log.add(T0 + timedelta(days=3), 5)
    assert log.last.total == 115
    log.allow_decrease = True  # ohne Wechsel wäre 5 < 110
    assert log.delete(T0 + timedelta(days=2))
    assert [r.total for r in log.readings] == [100, 110, 5]


def test_format_number_and_variable_name():
    assert format_number(597223.154) == "597223.154"  # :g würde auf 597223 runden
    assert format_number(10.85150) == "10.8515"
    assert variable_name("Wasser (Neben MuM)") == "wasser_neben_mum"
    assert variable_name("Kühlraum") == "kuehlraum"
