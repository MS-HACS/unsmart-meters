"""Langzeitstatistik (Energie-Dashboard) aus manuellen Ablesungen.

Home Assistant zeichnet Statistiken normalerweise selbst auf – aber nur ab dem
Moment, in dem ein Sensor existiert. Manuelle Ablesungen werden dagegen oft
nachgetragen oder importiert. Deshalb erzeugt Unsmart Meters für jeden Zähler
zusätzlich eine *externe* Statistik (ID ``unsmart_meters:<entry_id>``), die
den kompletten Verlauf enthält und bei jeder Änderung neu aufgebaut wird.

Auflösung: ein Wert pro Tag (Stand um Mitternacht Ortszeit). Zwischen zwei
Ablesungen wird linear interpoliert. Eine stündliche Auflösung wäre bei
manuellen Ablesungen nicht aussagekräftig und würde bei 13 Jahren Historie
rund 115.000 statt 4.700 Zeilen pro Zähler bedeuten.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import async_add_external_statistics
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from .const import CONF_NAME, DOMAIN

if TYPE_CHECKING:  # nur für Typprüfung – vermeidet einen Import-Kreis
    from .manager import MeterManager

try:  # seit HA 2025.x Pflichtfeld in den Metadaten
    from homeassistant.components.recorder.models import StatisticMeanType
except ImportError:  # ältere Versionen kennen das Feld nicht
    StatisticMeanType = None


def daily_points(first: datetime, end: datetime) -> Iterator[datetime]:
    """Liefert die Startzeiten (UTC) der Statistikzeilen zwischen first und end.

    Eine Statistikzeile mit Start ``h`` beschreibt den Stand am *Ende* der
    Stunde ``h``. Für einen Tageswert um Mitternacht wird deshalb jeweils die
    Stunde 23:00–24:00 Ortszeit verwendet. Die Rechnung läuft in Ortszeit,
    damit Sommer-/Winterzeit korrekt berücksichtigt werden.

    Zum Schluss folgt die Stunde, in der ``end`` liegt, damit der aktuellste
    Stand im Verlauf sichtbar ist.
    """
    last = None
    day = dt_util.as_local(first).replace(hour=0, minute=0, second=0, microsecond=0)
    while (midnight := day + timedelta(days=1)) <= end:
        last = dt_util.as_utc(midnight) - timedelta(hours=1)
        yield last
        day = midnight
    final = dt_util.as_utc(end).replace(minute=0, second=0, microsecond=0)
    if last is None or last < final:
        yield final


def build_metadata(statistic_id: str, name: str, unit: str | None, source: str) -> dict:
    """Metadaten einer Zähler-Statistik (Summe, kein Mittelwert)."""
    metadata = {
        "has_mean": False,
        "has_sum": True,
        "name": name,
        "source": source,
        "statistic_id": statistic_id,
        "unit_of_measurement": unit or None,
    }
    if StatisticMeanType is not None:
        metadata["mean_type"] = StatisticMeanType.NONE
        metadata["unit_class"] = None
    return metadata


@callback
def async_update_statistics(hass: HomeAssistant, manager: MeterManager) -> None:
    """Baut die externe Statistik eines Zählers komplett neu auf.

    Die Aufträge (löschen, schreiben) landen in der Warteschlange des
    Recorders und werden dort in dieser Reihenfolge abgearbeitet.
    """
    recorder = get_instance(hass)
    span = manager.history_span()
    if span is None:
        if manager.is_physical:
            # Zu wenige Ablesungen für einen Verlauf -> alte Statistik entfernen
            recorder.async_clear_statistics([manager.statistic_id])
        # Virtuell ohne rein manuelle Quellen (z. B. nach Umstellung auf einen
        # Smart Meter): bisherigen Verlauf nicht löschen, sondern einfrieren.
        return

    first, end = span
    base = manager.total_at(first)
    if base is None:
        return
    rows = []
    for hour_start in daily_points(first, end):
        total = manager.total_at(min(hour_start + timedelta(hours=1), end))
        if total is not None:
            # "sum" ist der Verbrauch seit Beginn – nur dessen Differenzen
            # wertet das Energie-Dashboard aus.
            rows.append({"start": hour_start, "state": total, "sum": total - base})

    recorder.async_clear_statistics([manager.statistic_id])
    if rows:
        metadata = build_metadata(manager.statistic_id,
                                  f"{manager.config.get(CONF_NAME)} (Ablesungen)",
                                  manager.unit, DOMAIN)
        async_add_external_statistics(hass, metadata, rows)
