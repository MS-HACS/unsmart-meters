"""CSV-Import von Ablesungen – reine Logik ohne Home Assistant (testbar).

Gedacht für Tabellen aus Excel, anderen Apps oder Versorger-Portalen. (Die
ECAS-App selbst exportiert eine Datenbank; dafür gibt es ``ecas_import.py``.)

Erwartet pro Zeile Datum und Zählerstand, optional eine Notiz. Die Spalten
werden über die Kopfzeile erkannt (z. B. „Datum“, „Zählerstand“, „Notiz“) oder
sonst in der Reihenfolge Datum, Stand, Notiz angenommen. Deutsche Zahlen wie
``1.234,5`` werden verstanden.
"""

from __future__ import annotations

import csv
from datetime import datetime, tzinfo
import io

# Stichwörter in Spaltenüberschriften (Groß-/Kleinschreibung egal)
_DATE_KEYS = ("datum", "date", "zeit", "time", "zeitpunkt")
_VALUE_KEYS = ("stand", "zählerstand", "wert", "value", "reading", "meter")
_NOTE_KEYS = ("notiz", "note", "kommentar", "comment", "bemerkung")
# Probierreihenfolge, wenn kein Datumsformat angegeben ist (deutsch zuerst)
_DATE_FORMATS = (
    "%d.%m.%Y %H:%M:%S",
    "%d.%m.%Y %H:%M",
    "%d.%m.%Y",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
    "%Y-%m-%dT%H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%d/%m/%Y",
)


def _parse_number(text: str) -> float:
    """Akzeptiert '1.234,56', '1234,56' und '1234.56'."""
    text = text.strip().replace(" ", "")
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        text = text.replace(",", ".")
    return float(text)


def _parse_date(text: str, fmt: str | None, tz: tzinfo) -> datetime:
    """Datum mit festem Format oder durch Ausprobieren gängiger Formate lesen."""
    text = text.strip()
    formats = (fmt,) if fmt else _DATE_FORMATS
    for f in formats:
        try:
            dt = datetime.strptime(text, f)
        except ValueError:
            continue
        return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt
    try:
        dt = datetime.fromisoformat(text)
        return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt
    except ValueError as err:
        raise ValueError(f"Datum nicht erkannt: {text!r}") from err


def _find(header: list[str], keys: tuple[str, ...]) -> int | None:
    """Index der ersten Spalte, deren Name eines der Stichwörter enthält."""
    for i, col in enumerate(header):
        if any(k in col.strip().lower() for k in keys):
            return i
    return None


def parse_csv(
    text: str, tz: tzinfo, delimiter: str | None = None, date_format: str | None = None
) -> list[tuple[datetime, float, str]]:
    """CSV-Text in eine Liste (Zeitpunkt, Stand, Notiz) übersetzen.

    - ``delimiter``: Trennzeichen; ohne Angabe aus der ersten Zeile erkannt.
    - ``date_format``: strptime-Format; ohne Angabe werden gängige Formate probiert.
    - Zeitpunkte ohne Zeitzone gelten in ``tz``.

    Fehler werden mit der Zeilennummer der Datei gemeldet.
    """
    text = text.strip().lstrip("\ufeff")  # BOM aus Excel-Exporten entfernen
    if not delimiter:
        delimiter = csv.Sniffer().sniff(text.splitlines()[0], ";,\t").delimiter
    # (Zeilennummer, Spalten) – leere Zeilen auslassen, Nummer aber mitführen
    rows = [
        (number, row)
        for number, row in enumerate(
            csv.reader(io.StringIO(text), delimiter=delimiter), start=1
        )
        if any(row)
    ]
    if not rows:
        return []

    # Spalten über die Kopfzeile erkennen, sonst Reihenfolge Datum, Stand, Notiz
    header = rows[0][1]
    date_col, value_col = _find(header, _DATE_KEYS), _find(header, _VALUE_KEYS)
    note_col = _find(header, _NOTE_KEYS)
    if date_col is not None and value_col is not None:
        rows = rows[1:]
    else:
        date_col, value_col, note_col = 0, 1, (2 if len(header) > 2 else None)
        try:
            _parse_number(header[value_col])
        except (ValueError, IndexError):
            rows = rows[1:]  # Kopfzeile mit unbekannten Spaltennamen

    result = []
    for line_no, row in rows:
        try:
            ts = _parse_date(row[date_col], date_format, tz)
            value = _parse_number(row[value_col])
        except (ValueError, IndexError) as err:
            raise ValueError(f"Zeile {line_no}: {err}") from err
        note = (
            row[note_col].strip()
            if note_col is not None and note_col < len(row)
            else ""
        )
        result.append((ts, value, note))
    return result
