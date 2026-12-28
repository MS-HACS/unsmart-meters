"""Eingabefeld „Neue Ablesung“: Zählerstand direkt im Dashboard eintragen.

Das Feld zeigt den Wert, der auf dem aktuell eingebauten Zähler steht (Rohwert,
nicht den fortlaufenden Gesamtstand). Ein neuer Wert wird mit dem aktuellen
Zeitpunkt gespeichert. Kleinere Werte als die letzte Ablesung werden
abgewiesen – ein Zählerwechsel muss ausdrücklich erfasst werden.
"""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_DECIMALS, DEFAULT_DECIMALS
from .entity import UnsmartEntity
from .manager import MeterManager
from .readings import ReadingError


async def async_setup_entry(hass: HomeAssistant, entry,
                            async_add_entities: AddEntitiesCallback) -> None:
    """Eingabefeld nur für physische Zähler anlegen."""
    manager: MeterManager = entry.runtime_data
    if manager.is_physical:
        async_add_entities([NewReadingNumber(manager)])


class NewReadingNumber(UnsmartEntity, NumberEntity):
    """Zeigt den zuletzt abgelesenen Rohwert; Setzen erfasst eine neue Ablesung (jetzt)."""

    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = 999_999_999

    def __init__(self, manager: MeterManager) -> None:
        super().__init__(manager, "new_reading")
        self._attr_native_unit_of_measurement = manager.unit or None
        self._attr_native_step = 10 ** -int(manager.config.get(CONF_DECIMALS, DEFAULT_DECIMALS))

    @property
    def native_value(self) -> float | None:
        """Rohwert der letzten Ablesung."""
        last = self.manager.log.last
        return last.raw if last else None

    async def async_set_native_value(self, value: float) -> None:
        """Neuen Wert als Ablesung „jetzt“ speichern."""
        try:
            await self.manager.async_record(None, value)
        except ReadingError as err:
            raise ServiceValidationError(str(err)) from err
