"""ECAS-Import mit einer künstlich erzeugten Datenbank (keine echten Daten)."""

from datetime import UTC
import sqlite3

from unsmart_meters.ecas_import import formula_for, load_ecas
from unsmart_meters.readings import ReadingLog

SCHEMA = """
CREATE TABLE meter(_id INTEGER PRIMARY KEY, name, units, comment, vmsetup,
                   prod DEFAULT '0');
CREATE TABLE reading(_id INTEGER PRIMARY KEY, meterid, date, value, comment,
                     first DEFAULT '0');
"""


def _db(tmp_path):
    path = tmp_path / "ecas.db"
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    con.executemany(
        "INSERT INTO meter VALUES (?,?,?,?,?,?)",
        [
            (1, "Wasser Haupt", "m3", "1 -  123", None, "0"),
            (2, "Wasser Garten", "m3", "", None, "0"),
            (3, "Wasser Haus", "m3", "", "1|1|2|-1", "0"),
        ],
    )
    con.executemany(
        "INSERT INTO reading(meterid,date,value,comment,first) VALUES (?,?,?,?,?)",
        [
            (1, "2024-01-01T00:00:00", 100, "", 0),
            (1, "2024-02-01T00:00:00", 110, "Ausbau", 0),
            (1, "2024-02-01T01:00:00", 0, "Einbau", 1),  # gekennzeichneter Wechsel
            (1, "2024-03-01T00:00:00", 5, "", 0),
            (1, "2024-03-02T00:00:00", 0.05, "", 0),  # Tippfehler -> Ausreißer
            (1, "2024-04-01T00:00:00", 9, "", 0),
            (2, "2024-01-01T00:00:00", 50, "", 0),
            (2, "2024-03-01T00:00:00", 900, "", 0),
            (2, "2024-04-01T00:00:00", 2, "", 0),  # ungekennzeichneter Wechsel
            (2, "2024-05-01T00:00:00", 3, "", 0),
        ],
    )
    con.commit()
    con.close()
    return str(path)


def test_ecas_plan(tmp_path):
    meters = {m.ecas_id: m for m in load_ecas(_db(tmp_path), UTC)}
    haupt, garten, haus = meters[1], meters[2], meters[3]
    assert (
        haupt.meter_number == "123" and haupt.unit == "m³" and haupt.medium == "water"
    )
    assert [e[0] for e in haupt.events].count("new_meter") == 1
    assert len(haupt.events) == 5 and any("Ausreißer" in i for i in haupt.issues)
    assert [e[0] for e in garten.events].count("new_meter") == 1 and garten.issues

    log = ReadingLog()
    for kind, ts, value, note in haupt.events:
        (log.add if kind == "reading" else log.start_new_meter)(ts, value, note)
    assert log.last.total == 119  # 110 + 9

    formula, names = formula_for(haus, meters)
    assert formula == "wasser_haupt - wasser_garten - 50"  # 100 - 50 als Basis
