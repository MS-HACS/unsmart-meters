"""Gemeinsame Basisklasse für alle Entitäten eines Zählers."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import (
    CONF_KIND,
    CONF_LOCATION,
    CONF_MEDIUM,
    CONF_METER_NUMBER,
    CONF_NAME,
    CONF_PARENT,
    DOMAIN,
    KIND_VIRTUAL,
    SIGNAL_UPDATED,
)
from .manager import MeterManager

# Modellbezeichnung des Geräts je Medium
_MEDIUM_LABEL = {
    "water": "Wasserzähler",
    "gas": "Gaszähler",
    "electricity": "Stromzähler",
    "heat": "Wärmemengenzähler",
    "oil": "Ölzähler",
    "other": "Zähler",
}


class UnsmartEntity(Entity):
    """Basis aller Entitäten: ein Gerät pro Zähler.

    Unterzähler hängen per ``via_device`` am Hauptzähler und erscheinen auf
    ihrer Geräteseite als „verbunden über <Hauptzähler>“.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, manager: MeterManager, key: str) -> None:
        """``key`` dient als Unique-ID-Suffix und Übersetzungsschlüssel."""
        self.manager = manager
        cfg = manager.config
        self._attr_unique_id = f"{manager.entry.entry_id}_{key}"
        self._attr_translation_key = key
        model = _MEDIUM_LABEL.get(cfg.get(CONF_MEDIUM, "other"), "Zähler")
        if cfg.get(CONF_KIND) == KIND_VIRTUAL:
            model = f"Virtueller {model}"
        info = DeviceInfo(
            identifiers={(DOMAIN, manager.entry.entry_id)},
            name=cfg.get(CONF_NAME),
            manufacturer="Unsmart Meters",
            model=model,
            serial_number=cfg.get(CONF_METER_NUMBER) or None,
            suggested_area=cfg.get(CONF_LOCATION) or None,
        )
        if parent := cfg.get(CONF_PARENT):
            info["via_device"] = (DOMAIN, parent)
        self._attr_device_info = info

    async def async_added_to_hass(self) -> None:
        """Bei Änderungen (Ablesungen, Hierarchie) den Zustand neu schreiben."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_UPDATED.format(self.manager.entry.entry_id),
                self.async_write_ha_state,
            )
        )
