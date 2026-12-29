"""Ablesungen und Zählerwechsel – reine Logik ohne Home Assistant (testbar).

Kernidee: Jede Ablesung speichert den abgelesenen Rohwert (``raw``) und einen
``offset`` aus früheren Zählerwechseln. Der fortlaufende Gesamtstand ist
``raw + offset``. So läuft der Verbrauch über einen Zählertausch hinweg ohne
Sprung weiter.

Beispiel: Alter Zähler endet bei 510, neuer beginnt bei 0. Der neue Zähler
bekommt den Offset 510; zeigt er später 5, ist der Gesamtstand 515.

Ein Zählerwechsel besteht immer aus zwei Ablesungen: Endstand alt
(``event = "replace_old"``) und eine Sekunde später Anfangsstand neu
(``event = "replace_new"``).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, tzinfo

EVENT_REPLACE_OLD = "replace_old"  # Endstand des ausgebauten Zählers
EVENT_REPLACE_NEW = "replace_new"  # Anfangsstand des eingebauten Zählers


@dataclass
class Reading:
    """Eine einzelne Ablesung."""

    ts: datetime  # Zeitpunkt, zeitzonenbewusst (UTC)
    raw: float  # Wert, der auf dem Zähler stand
    offset: float = 0.0  # Summe aus früheren Zählerwechseln
    note: str = ""
    event: str = (
        ""  # "" = normale Ablesung, sonst EVENT_REPLACE_OLD / EVENT_REPLACE_NEW
    )

    @property
    def total(self) -> float:
        """Fortlaufender Gesamtstand."""
        return self.raw + self.offset

    def to_dict(self) -> dict:
        """Für die Speicherung in .storage (JSON)."""
        data = asdict(self)
        data["ts"] = self.ts.isoformat()
        return data

    @classmethod
    def from_dict(cls, data: dict) -> Reading:
        """Gegenstück zu to_dict; fehlende Felder bekommen Standardwerte."""
        return cls(
            ts=datetime.fromisoformat(data["ts"]),
            raw=float(data["raw"]),
            offset=float(data.get("offset", 0.0)),
            note=data.get("note", ""),
            event=data.get("event", ""),
        )


# Zeitzone für Fehlermeldungen. Dieses Modul kennt Home Assistant nicht;
# __init__.async_setup setzt hier die Zeitzone der Instanz.
DISPLAY_TZ: tzinfo | None = None


def _fmt(ts: datetime, with_time: bool = True) -> str:
    """Zeitpunkt für Meldungen in Ortszeit formatieren."""
    local = ts.astimezone(DISPLAY_TZ) if DISPLAY_TZ else ts
    return local.strftime("%d.%m.%Y %H:%M" if with_time else "%d.%m.%Y")


class ReadingError(ValueError):
    """Ablesung oder Zählerwechsel unplausibel; Meldung für Menschen formuliert."""


@dataclass
class ReadingLog:
    """Alle Ablesungen eines Zählers, stets chronologisch sortiert."""

    readings: list[Reading] = field(default_factory=list)
    allow_decrease: bool = False  # True: sinkende Stände erlaubt (z. B. Tankfüllstand)

    # ---------- Abfragen ----------
    @property
    def last(self) -> Reading | None:
        """Jüngste Ablesung oder None."""
        return self.readings[-1] if self.readings else None

    def offset_at(self, ts: datetime) -> float:
        """Offset, der für eine Ablesung zum Zeitpunkt ts gilt."""
        offset = 0.0
        for r in self.readings:
            if r.ts > ts:
                break
            offset = r.offset
        return offset

    def total_at(self, ts: datetime) -> float | None:
        """Linear interpolierter Gesamtstand zum Zeitpunkt ts."""
        if not self.readings or ts < self.readings[0].ts:
            return None
        prev = self.readings[0]
        for r in self.readings[1:]:
            if r.ts >= ts:
                span = (r.ts - prev.ts).total_seconds()
                if span <= 0:
                    return r.total
                frac = (ts - prev.ts).total_seconds() / span
                return prev.total + frac * (r.total - prev.total)
            prev = r
        return prev.total  # nach der letzten Ablesung: Stand halten

    def daily_average(self, days: int | None = None) -> float | None:
        """Durchschnittsverbrauch pro Tag (gesamt oder über die letzten n Tage)."""
        if len(self.readings) < 2:
            return None
        last = self.readings[-1]
        first = self.readings[0]
        if days is not None:
            start = last.ts - timedelta(days=days)
            candidates = [r for r in self.readings if r.ts <= start]
            first = candidates[-1] if candidates else self.readings[0]
        span = (last.ts - first.ts).total_seconds() / 86400
        if span <= 0:
            return None
        return (last.total - first.total) / span

    def last_consumption(self) -> float | None:
        """Verbrauch zwischen den letzten beiden Ablesungen."""
        if len(self.readings) < 2:
            return None
        return self.readings[-1].total - self.readings[-2].total

    # ---------- Änderungen ----------
    def add(self, ts: datetime, raw: float, note: str = "") -> Reading:
        """Fügt eine Ablesung chronologisch ein und prüft Plausibilität."""
        reading = Reading(ts=ts, raw=raw, offset=self.offset_at(ts), note=note)
        self._check_monotonic(reading)
        self.readings.append(reading)
        self.readings.sort(key=lambda r: r.ts)
        return reading

    def replace_meter(
        self, ts: datetime, old_final: float, new_initial: float, note: str = ""
    ) -> int:
        """Zählerwechsel: Endstand alt + Anfangsstand neu (eine Sekunde später).

        Darf auch in der Vergangenheit liegen. Alle Ablesungen NACH dem
        Wechselzeitpunkt gelten dann als Werte des neuen Zählers: ihr Offset
        wird so verschoben, dass der Gesamtstand ohne Sprung weiterläuft.
        Ist das Ergebnis nicht stimmig (z. B. ein späterer Wert kleiner als der
        Anfangsstand), wird nichts geändert und ein Fehler ausgelöst.

        Liefert die Anzahl der Ablesungen, die dem neuen Zähler zugeordnet wurden.
        """
        if any(abs((r.ts - ts).total_seconds()) < 2 for r in self.readings):
            raise ReadingError("Zu diesem Zeitpunkt existiert bereits eine Ablesung")
        backup = [
            Reading(**vars(r)) for r in self.readings
        ]  # tiefe Kopie für Rücknahme
        old_offset = self.offset_at(ts)
        old = Reading(ts, old_final, old_offset, note, EVENT_REPLACE_OLD)
        new = Reading(
            ts + timedelta(seconds=1),
            new_initial,
            old.total - new_initial,
            note,
            EVENT_REPLACE_NEW,
        )
        delta = new.offset - old_offset
        later = [r for r in self.readings if r.ts > ts]
        for r in later:
            r.offset += delta
        self.readings += [old, new]
        self.readings.sort(key=lambda r: r.ts)
        try:
            self.validate()
        except ReadingError:
            self.readings = backup
            raise
        return len(later)

    def validate(self) -> None:
        """Prüft die gesamte Reihe auf nicht sinkende Gesamtstände."""
        if self.allow_decrease:
            return
        for a, b in zip(self.readings, self.readings[1:], strict=False):
            if b.total < a.total - 1e-9:
                raise ReadingError(
                    f"Unstimmig: Stand {b.raw} vom {_fmt(b.ts)} ist kleiner als "
                    f"{a.raw} vom {_fmt(a.ts)} (Rohwerte; Zählerwechsel prüfen)"
                )

    def _previous(self, reading: Reading) -> Reading | None:
        """Die Ablesung unmittelbar vor ``reading`` oder None."""
        index = next(i for i, r in enumerate(self.readings) if r is reading)
        return self.readings[index - 1] if index > 0 else None

    def replacements(self) -> list[tuple[Reading | None, Reading]]:
        """Alle Zählerwechsel als Paare (Endstand alt, Anfangsstand neu).

        Bei Wechseln aus dem ECAS-Import fehlt der Endstand alt (None) – dort
        ist die Ablesung davor der letzte Stand des alten Zählers.
        """
        pairs, pending = [], None
        for r in self.readings:
            if r.event == EVENT_REPLACE_OLD:
                pending = r
            elif r.event == EVENT_REPLACE_NEW:
                pairs.append((pending, r))
                pending = None
        return pairs

    def start_new_meter(self, ts: datetime, raw: float, note: str = "") -> Reading:
        """Anfangsstand eines neuen Zählers nach der letzten Ablesung (Endstand alt)."""
        if self.last is None:
            return self.add(ts, raw, note)
        if ts <= self.last.ts:
            raise ReadingError("Neuer Zähler muss nach der letzten Ablesung beginnen")
        new = Reading(ts, raw, self.last.total - raw, note, EVENT_REPLACE_NEW)
        self.readings.append(new)
        return new

    def delete(self, ts: datetime) -> bool:
        """Löscht die Ablesung mit genau diesem Zeitstempel (sekundengenau).

        Gehört sie zu einem Zählerwechsel, wird der ganze Wechsel (Endstand alt
        und Anfangsstand neu) entfernt und spätere Ablesungen wieder dem alten
        Zähler zugeordnet.
        """
        target = next(
            (r for r in self.readings if abs((r.ts - ts).total_seconds()) < 1), None
        )
        if target is None:
            return False
        if not target.event:  # normale Ablesung: einfach entfernen
            self.readings.remove(target)
            return True
        for old, new in self.replacements():
            if target is old or target is new:
                self._remove_replacement(old, new)
                return True
        self.readings.remove(target)
        return True

    def _remove_replacement(self, old: Reading | None, new: Reading) -> None:
        """Einen Zählerwechsel (Endstand alt + Anfangsstand neu) rückgängig machen.

        Beim Wechsel wurden alle späteren Ablesungen um ``delta`` verschoben,
        damit der Gesamtstand weiterläuft. Diese Verschiebung wird hier wieder
        abgezogen. Bezug ist der Offset VOR dem Wechsel: beim Endstand alt
        gespeichert oder – bei Wechseln ohne Endstand (ECAS-Import) – an der
        Ablesung davor. Ist das Ergebnis unstimmig, bleibt alles unverändert.
        """
        before = old if old is not None else self._previous(new)
        delta = new.offset - (before.offset if before else 0.0)
        backup = [Reading(**vars(r)) for r in self.readings]  # tiefe Kopie
        self.readings = [r for r in self.readings if r is not old and r is not new]
        for r in self.readings:
            if r.ts > new.ts:  # wieder dem alten Zähler zuordnen
                r.offset -= delta
        try:
            self.validate()
        except ReadingError:
            self.readings = backup
            raise

    def _check_monotonic(self, new: Reading) -> None:
        """Neue Ablesung muss zwischen ihren zeitlichen Nachbarn liegen."""
        if self.allow_decrease:
            return
        earlier = [r for r in self.readings if r.ts <= new.ts]
        later = [r for r in self.readings if r.ts > new.ts]
        if earlier and new.total < earlier[-1].total:
            raise ReadingError(
                f"Stand {new.raw} ist kleiner als die vorherige Ablesung "
                f"{earlier[-1].raw} vom {_fmt(earlier[-1].ts, False)}"
            )
        if later and new.total > later[0].total:
            raise ReadingError(
                f"Stand {new.raw} ist größer als die spätere Ablesung "
                f"{later[0].raw} vom {_fmt(later[0].ts, False)}"
            )

    # ---------- Persistenz ----------
    def to_list(self) -> list[dict]:
        """Alle Ablesungen für die Speicherung."""
        return [r.to_dict() for r in self.readings]

    @classmethod
    def from_list(cls, data: list[dict], allow_decrease: bool = False) -> ReadingLog:
        """Aus gespeicherten Daten aufbauen (sortiert zur Sicherheit erneut)."""
        readings = sorted((Reading.from_dict(d) for d in data), key=lambda r: r.ts)
        return cls(readings, allow_decrease)
