"""Sensoren je Zähler.

Physischer Zähler: Zählerstand (Hauptsensor), Zeitpunkt der letzten Ablesung,
Verbrauch seit der vorherigen Ablesung und drei Tagesdurchschnitte.
Virtueller Zähler: ein Sensor mit dem Ergebnis der Formel.

Alle Werte stammen aus dem MeterManager; die Sensoren berechnen nichts selbst
(Ausnahme: der virtuelle Sensor wertet seine Formel live aus).
"""

from __future__ import annotations

from datetime import datetime
import logging

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event

from .const import (
    CONF_DECIMALS,
    CONF_FORMULA,
    CONF_LOCATION,
    CONF_MEDIUM,
    CONF_MERGED_INTO,
    CONF_METER_NUMBER,
    CONF_PARENT,
    CONF_VARIABLES,
    DEFAULT_DECIMALS,
    DOMAIN,
    MEDIUMS,
    UID_READING,
    UID_VIRTUAL,
)
from .entity import UnsmartEntity
from .formula import FormulaError, evaluate, parse_variables
from .manager import MeterManager

_LOGGER = logging.getLogger(__name__)


# Einheiten, an denen sich die Geräteklasse festmacht (für das Energie-Dashboard)
_ENERGY_UNITS = {"Wh", "kWh", "MWh", "GJ", "MJ"}
_VOLUME_UNITS = {"m³", "L", "ft³", "gal"}


def _device_class(manager: MeterManager) -> SensorDeviceClass | None:
    """Geräteklasse passend zu Medium UND Einheit (z. B. Gas in kWh -> Energie)."""
    unit = manager.unit
    if unit in _ENERGY_UNITS:
        return SensorDeviceClass.ENERGY
    dc = MEDIUMS.get(manager.config.get(CONF_MEDIUM, "other"), ("", None))[1]
    if dc in ("water", "gas") and unit in _VOLUME_UNITS:
        return SensorDeviceClass(dc)
    if unit in _VOLUME_UNITS:
        if dc == "volume_storage":  # Heizöl: Vorrat statt Durchfluss
            return SensorDeviceClass.VOLUME_STORAGE
        return SensorDeviceClass.VOLUME
    return None


async def async_setup_entry(
    hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback
) -> None:
    """Sensoren für einen Zähler anlegen."""
    manager: MeterManager = entry.runtime_data
    if manager.is_physical:
        async_add_entities(
            [
                ReadingSensor(manager),
                LastReadingTimeSensor(manager),
                LastConsumptionSensor(manager),
                DailyAverageSensor(manager, None),  # gesamter Zeitraum
                DailyAverageSensor(manager, 30),
                DailyAverageSensor(manager, 365),
            ]
        )
    else:
        async_add_entities([VirtualMeterSensor(manager)])


def _title(hass: HomeAssistant, entry_id: str | None) -> str | None:
    """Name des Zählers mit dieser entry_id (für das Attribut parent)."""
    entry = hass.config_entries.async_get_entry(entry_id) if entry_id else None
    return entry.title if entry else None


def _children(hass: HomeAssistant, entry_id: str) -> list[str]:
    """Namen aller Zähler, die diesen Zähler als übergeordneten Zähler haben."""
    return sorted(
        e.title
        for e in hass.config_entries.async_entries(DOMAIN)
        if {**e.data, **e.options}.get(CONF_PARENT) == entry_id
    )


class _ValueSensor(UnsmartEntity, SensorEntity):
    """Basis für Sensoren mit Zahlenwert in der Einheit des Zählers."""

    def __init__(self, manager: MeterManager, key: str) -> None:
        super().__init__(manager, key)
        self._attr_native_unit_of_measurement = manager.unit or None
        self._attr_suggested_display_precision = int(
            manager.config.get(CONF_DECIMALS, DEFAULT_DECIMALS)
        )


class ReadingSensor(_ValueSensor):
    """Fortlaufender Zählerstand (Gesamtstand über alle Zählerwechsel hinweg).

    Der Wert auf dem aktuell eingebauten Zähler steht im Attribut raw_reading.
    """

    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, manager: MeterManager) -> None:
        super().__init__(manager, UID_READING)
        self._attr_device_class = _device_class(manager)
        self._attr_name = None  # Hauptentität trägt den Gerätenamen

    @property
    def native_value(self) -> float | None:
        """Gesamtstand der letzten Ablesung."""
        last = self.manager.log.last
        return round(last.total, 6) if last else None

    @property
    def extra_state_attributes(self) -> dict:
        """Stammdaten, Hierarchie und die letzten Ablesungen."""
        cfg, log = self.manager.config, self.manager.log
        last = log.last
        return {
            "meter_number": cfg.get(CONF_METER_NUMBER),
            "location": cfg.get(CONF_LOCATION),
            "parent": _title(self.hass, cfg.get(CONF_PARENT)),
            "sub_meters": _children(self.hass, self.manager.entry.entry_id),
            "raw_reading": last.raw if last else None,
            "last_note": last.note if last else None,
            "readings_count": len(log.readings),
            "statistic_id": self.manager.statistic_id,
            "merged_into": cfg.get(CONF_MERGED_INTO),
            # die letzten 10 Ablesungen für Dashboard-Karten
            "recent_readings": [
                {"ts": r.ts.isoformat(), "value": r.raw, "note": r.note}
                for r in log.readings[-10:]
            ],
        }


class LastReadingTimeSensor(UnsmartEntity, SensorEntity):
    """Zeitpunkt der letzten Ablesung."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, manager: MeterManager) -> None:
        super().__init__(manager, "last_reading_time")

    @property
    def native_value(self) -> datetime | None:
        """Zeitpunkt der letzten Ablesung oder None."""
        last = self.manager.log.last
        return last.ts if last else None


class LastConsumptionSensor(_ValueSensor):
    """Verbrauch zwischen den beiden letzten Ablesungen."""

    def __init__(self, manager: MeterManager) -> None:
        super().__init__(manager, "last_consumption")

    @property
    def native_value(self) -> float | None:
        """Differenz der letzten beiden Gesamtstände."""
        return self.manager.log.last_consumption()


class DailyAverageSensor(_ValueSensor):
    """Durchschnittlicher Tagesverbrauch über den gesamten Zeitraum, 30 oder 365 Tage.

    Grundlage ist die letzte Ablesung vor Beginn des Zeitraums – bei seltenen
    Ablesungen kann der tatsächliche Zeitraum daher länger sein.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, manager: MeterManager, days: int | None) -> None:
        super().__init__(manager, f"daily_average_{days or 'total'}")
        self._days = days
        if manager.unit:
            self._attr_native_unit_of_measurement = f"{manager.unit}/d"

    @property
    def native_value(self) -> float | None:
        """Verbrauch pro Tag."""
        return self.manager.log.daily_average(self._days)


class VirtualMeterSensor(_ValueSensor):
    """Formelbasierter Zähler, z. B. 'haupt - garten' oder 'a + b'.

    Variablen dürfen auf beliebige numerische Entitäten zeigen – also auch
    auf "smarte" Zähler anderer Integrationen.
    """

    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, manager: MeterManager) -> None:
        super().__init__(manager, UID_VIRTUAL)
        self._attr_device_class = _device_class(manager)
        self._attr_name = None
        cfg = manager.config
        self._formula = cfg.get(CONF_FORMULA, "")
        self._vars = parse_variables(cfg.get(CONF_VARIABLES, ""))
        self._error: str | None = None

    async def async_added_to_hass(self) -> None:
        """Auf Änderungen aller Quell-Entitäten reagieren."""
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, list(self._vars.values()), self._on_change
            )
        )
        self._recalculate()

    @callback
    def _on_change(self, event: Event) -> None:
        """Eine Quelle hat sich geändert: neu rechnen und Zustand schreiben."""
        self._recalculate()
        self.async_write_ha_state()

    @callback
    def _recalculate(self) -> None:
        """Formel mit den aktuellen Werten der Quellen auswerten.

        Ist eine Quelle nicht verfügbar oder nicht numerisch, wird der Sensor
        als nicht verfügbar gemeldet statt einen falschen Wert zu zeigen; der
        Grund steht im Attribut error.
        """
        values: dict[str, float] = {}
        for name, entity_id in self._vars.items():
            state = self.hass.states.get(entity_id)
            try:
                values[name] = float(state.state)  # type: ignore[union-attr]
            except (AttributeError, ValueError):
                self._attr_available = False
                self._error = f"{entity_id} nicht verfügbar"
                return
        try:
            self._attr_native_value = round(evaluate(self._formula, values), 6)
            self._attr_available, self._error = True, None
        except FormulaError as err:
            self._attr_available, self._error = False, str(err)
            _LOGGER.warning("Formel '%s' fehlerhaft: %s", self._formula, err)

    @property
    def extra_state_attributes(self) -> dict:
        """Formel, Variablen, letzter Fehler und übergeordneter Zähler."""
        return {
            "formula": self._formula,
            "variables": self._vars,
            "error": self._error,
            "parent": _title(self.hass, self.manager.config.get(CONF_PARENT)),
        }
