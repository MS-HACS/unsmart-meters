"""ECAS-Datenbank lesen und in einen Importplan übersetzen (ohne Home Assistant).

Diese Datei enthält nur reine Python-Logik und ist dadurch ohne Home Assistant
testbar. Das Anlegen der Zähler in Home Assistant übernimmt ``ecas_setup.py``.

Aufbau der ECAS-Datenbank (Android-App „ECAS“, SQLite-Export; ermittelt aus
einem echten Export):

- Tabelle ``meter``:   ``_id, name, units, comment, vmsetup, prod``
  - ``comment`` enthält meist ``"<lfd. Nr> - <Zählernummer>"``
  - ``vmsetup`` leer -> physischer Zähler, sonst virtuell:
    ``"id|faktor|id|faktor|…"`` = Summe faktor × Verbrauch(id)
  - ``prod = 1`` -> Produktions-/Einspeisezähler
- Tabelle ``reading``: ``meterid, date, value, comment, first``
  - ``date`` ist lokale Zeit ohne Zeitzone (ISO-Format)
  - ``first = 1`` -> Anfangsstand eines neu eingebauten Zählers

Gespeicherte Werte virtueller Zähler sind nur berechnete Zwischenstände und
werden nicht übernommen – Unsmart Meters berechnet sie selbst.

Sinkende Stände OHNE first-Kennzeichnung werden so behandelt:

- Kommentar nennt Zählerwechsel/Einbau/Ausbau -> Zählerwechsel
- Folgeablesung liegt wieder auf altem Niveau  -> Ausreißer, wird übersprungen
- sonst (Folgewerte setzen niedrig fort)        -> Zählerwechsel, zur Prüfung markiert

Jede dieser Entscheidungen erscheint im Bericht des Probelaufs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, tzinfo
import re
import sqlite3
from typing import Literal, NamedTuple

from .formula import format_number, variable_name

# Kommentare, die einen Zählerwechsel belegen
_REPLACE_WORDS = re.compile(r"zählerwechsel|einbau|ausbau|neuer zähler", re.I)
# ECAS-Einheiten -> Schreibweise in Home Assistant
_UNITS = {"m3": "m³", "m^3": "m³", "l": "L", "kwh": "kWh", "mwh": "MWh"}


class EcasEvent(NamedTuple):
    """Ein Eintrag im Importplan eines physischen Zählers."""

    kind: Literal[
        "reading", "new_meter"
    ]  # normale Ablesung / Anfangsstand neuer Zähler
    ts: datetime
    value: float
    note: str


@dataclass
class EcasMeter:
    """Ein Zähler aus der ECAS-Datenbank samt Importplan."""

    ecas_id: int
    name: str
    unit: str
    medium: str
    meter_number: str
    virtual: bool = False
    factors: dict[int, float] = field(
        default_factory=dict
    )  # nur virtuell: ecas_id -> Faktor
    events: list[EcasEvent] = field(default_factory=list)  # nur physisch
    issues: list[str] = field(default_factory=list)  # Hinweise für den Bericht

    @property
    def var_name(self) -> str:
        """Variablenname dieses Zählers in Formeln, z. B. ``wasser_neben_mum``."""
        return variable_name(self.name)


# ---------------------------------------------------------------------------
# Datenbank lesen
# ---------------------------------------------------------------------------
def load_ecas(path: str, tz: tzinfo) -> list[EcasMeter]:
    """Liest die Datenbank schreibgeschützt und erstellt den Importplan.

    ``tz`` ist die Zeitzone, in der ECAS die Zeitpunkte gespeichert hat
    (in der Praxis die Zeitzone von Home Assistant).
    """
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        meters: list[EcasMeter] = []
        for mid, raw_name, units, comment, vmsetup, prod in con.execute(
            "SELECT _id, name, units, comment, vmsetup, prod FROM meter ORDER BY _id"
        ):
            name = (raw_name or f"Zähler {mid}").strip()
            unit = _UNITS.get((units or "").strip().lower(), (units or "").strip())
            medium = _guess_medium(name, unit)
            if not unit and medium == "electricity":
                unit = "kWh"  # ECAS speichert bei Einspeisezählern teils keine Einheit
            meter = EcasMeter(mid, name, unit, medium, _meter_number(comment))
            if str(prod) == "1":
                meter.issues.append("In ECAS als Produktions-/Einspeisezähler markiert")
            if vmsetup:
                meter.virtual = True
                meter.factors = _parse_vmsetup(vmsetup)
            else:
                rows = con.execute(
                    "SELECT date, value, comment, first FROM reading "
                    "WHERE meterid=? ORDER BY date",
                    (mid,),
                ).fetchall()
                _plan_readings(meter, rows, tz)
            meters.append(meter)
        return meters
    finally:
        con.close()


def _guess_medium(name: str, unit: str) -> str:
    """Medium aus dem Zählernamen ableiten (ECAS kennt kein Medium-Feld)."""
    n = name.lower()
    if "wasser" in n:
        return "water"
    if "gas" in n:
        return "gas"
    if "wärme" in n or "waerme" in n:
        return "heat"
    if "öl" in n or "oel" in n:
        return "oil"
    if "strom" in n or unit.lower() == "kwh":
        return "electricity"
    return "other"


def _meter_number(comment: str | None) -> str:
    """Zählernummer aus dem ECAS-Kommentar: ``'2 -  347125'`` -> ``'347125'``."""
    text = (comment or "").strip()
    match = re.match(r"^\d+\s*-\s*(.*)$", text)
    return (match.group(1) if match else text).strip()


def _parse_vmsetup(vmsetup: str) -> dict[int, float]:
    """``'1|0.0|7|1.0|8|-1'`` -> ``{7: 1.0, 8: -1.0}`` (Faktor 0 = nicht beteiligt)."""
    parts = vmsetup.split("|")
    pairs = ((int(parts[i]), float(parts[i + 1])) for i in range(0, len(parts) - 1, 2))
    return {meter_id: factor for meter_id, factor in pairs if factor != 0}


def _plan_readings(meter: EcasMeter, rows: list, tz: tzinfo) -> None:
    """Ablesungen eines physischen Zählers in Ereignisse übersetzen (s. Modul)."""
    parsed = [
        (
            datetime.fromisoformat(date).replace(tzinfo=tz),
            float(value),
            (comment or "").strip(),
            str(first) not in ("0", ""),
        )
        for date, value, comment, first in rows
        if value is not None
    ]
    level: float | None = None  # zuletzt übernommener Stand
    for i, (ts, value, note, first) in enumerate(parsed):
        if level is None:
            meter.events.append(EcasEvent("reading", ts, value, note))
        elif first:
            meter.events.append(EcasEvent("new_meter", ts, value, note))
        elif value < level:
            following = parsed[i + 1][1] if i + 1 < len(parsed) else None
            previous_note = parsed[i - 1][2]
            if _REPLACE_WORDS.search(note) or _REPLACE_WORDS.search(previous_note):
                meter.events.append(EcasEvent("new_meter", ts, value, note))
                meter.issues.append(
                    f"{_fmt(ts)}: Rückgang {level} → {value} laut "
                    "Kommentar als Zählerwechsel übernommen"
                )
            elif following is not None and following >= level:
                meter.issues.append(
                    f"{_fmt(ts)}: Wert {value} liegt unter {level}, "
                    f"Folgewert {following} wieder darüber → als Ausreißer "
                    "übersprungen"
                )
                continue  # Stand nicht übernehmen, level bleibt
            else:
                meter.events.append(EcasEvent("new_meter", ts, value, note))
                meter.issues.append(
                    f"{_fmt(ts)}: Rückgang {level} → {value} ohne "
                    "Kennzeichnung, Folgewerte setzen fort → als Zählerwechsel "
                    "übernommen (bitte prüfen)"
                )
        else:
            meter.events.append(EcasEvent("reading", ts, value, note))
        level = value


def _fmt(ts: datetime) -> str:
    """Zeitpunkt für den Bericht (bereits in Ortszeit gespeichert)."""
    return ts.strftime("%d.%m.%Y %H:%M")


# ---------------------------------------------------------------------------
# Virtuelle Zähler
# ---------------------------------------------------------------------------
def first_total(meter: EcasMeter) -> float:
    """Erster Stand eines physischen Zählers – Basis des ECAS-Verbrauchs."""
    return meter.events[0].value if meter.events else 0.0


def formula_for(
    meter: EcasMeter, by_id: dict[int, EcasMeter]
) -> tuple[str, dict[int, str]]:
    """Formel und Variablennamen (ecas_id -> Name) eines virtuellen Zählers.

    ECAS rechnet virtuelle Zähler als Summe faktor × *Verbrauch seit dem ersten
    Stand* jedes Quellzählers. Unsmart Meters rechnet mit den Zählerständen.
    Damit die Werte identisch bleiben, wird die Summe faktor × Anfangsstand als
    Konstante abgezogen. Beispiel: ``wasser_haupt - wasser_garten - 6515.521``.
    """
    terms, names = [], {}
    base = 0.0
    for meter_id, factor in meter.factors.items():
        source = by_id.get(meter_id)
        if source is None:
            continue  # Quelle fehlt in der Datenbank -> Term weglassen
        names[meter_id] = source.var_name
        base += factor * first_total(source)
        if factor == 1:
            terms.append(f"+ {source.var_name}")
        elif factor == -1:
            terms.append(f"- {source.var_name}")
        else:
            sign = "-" if factor < 0 else "+"
            terms.append(f"{sign} {format_number(abs(factor))} * {source.var_name}")
    if round(base, 6):
        terms.append(f"{'-' if base > 0 else '+'} {format_number(abs(base))}")
    formula = " ".join(terms).lstrip("+ ").strip()
    return formula, names


# ---------------------------------------------------------------------------
# Bericht
# ---------------------------------------------------------------------------
def summary(meters: list[EcasMeter]) -> list[dict]:
    """Bericht des Probelaufs als Datenstruktur (Antwort der Aktion import_ecas)."""
    by_id = {m.ecas_id: m for m in meters}
    out = []
    for m in meters:
        item = {
            "name": m.name,
            "ecas_id": m.ecas_id,
            "type": "virtual" if m.virtual else "physical",
            "medium": m.medium,
            "unit": m.unit,
            "meter_number": m.meter_number,
        }
        if m.virtual:
            item["formula"] = formula_for(m, by_id)[0]
        else:
            item["readings"] = len(m.events)
            item["meter_changes"] = sum(1 for e in m.events if e.kind == "new_meter")
            if m.events:
                item["period"] = f"{_fmt(m.events[0].ts)} – {_fmt(m.events[-1].ts)}"
        if m.issues:
            item["notes"] = m.issues
        out.append(item)
    return out


def report_text(report: dict) -> str:
    """Bericht des Probelaufs als Markdown für den Einrichtungsdialog."""
    lines = []
    for m in report["meters"]:
        if m["type"] == "virtual":
            lines.append(f"- **{m['name']}** (virtuell, {m['unit']}): `{m['formula']}`")
        else:
            lines.append(
                f"- **{m['name']}** ({m['unit']}): {m.get('readings', 0)} Ablesungen, "
                f"{m.get('meter_changes', 0)} Zählerwechsel, {m.get('period', '')}"
            )
        lines += [f"  - ⚠ {note}" for note in m.get("notes", [])]
    return "\n".join(lines)
