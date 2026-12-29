"""Unsmart Meters: manuell abgelesene Zähler (Wasser, Gas, Wärme, …) für Home Assistant.

Aufbau der Integration
----------------------
- Jeder Zähler ist ein eigener Config Entry. Sein Laufzeitobjekt
  (``entry.runtime_data``) ist ein :class:`~.manager.MeterManager`.
- Reine Fachlogik ohne Home Assistant (und damit einfach testbar):
  ``readings.py`` (Ablesungen, Zählerwechsel), ``formula.py`` (Formeln),
  ``csv_import.py`` und ``ecas_import.py`` (Import-Formate).
- Home-Assistant-Anbindung: ``manager.py``, ``statistics.py``, ``merge.py``,
  ``ecas_setup.py``, ``config_flow.py`` sowie die Plattformen ``sensor.py`` und
  ``number.py``.

Diese Datei richtet die Config Entries ein und registriert die Aktionen.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from functools import partial

from homeassistant.components.recorder import get_instance
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_ENTITY_ID, Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util
import voluptuous as vol

from . import readings
from .const import (
    ATTR_CSV,
    ATTR_DATE_FORMAT,
    ATTR_DELIMITER,
    ATTR_DISABLE,
    ATTR_DRY_RUN,
    ATTR_NEW_INITIAL,
    ATTR_NEW_NUMBER,
    ATTR_NOTE,
    ATTR_OLD_FINAL,
    ATTR_PATH,
    ATTR_REWIRE_VIRTUAL,
    ATTR_SMART_ENTITY,
    ATTR_TIMESTAMP,
    ATTR_UPDATE_ENERGY,
    ATTR_VALUE,
    CONF_METER_NUMBER,
    DOMAIN,
    SERVICE_DELETE,
    SERVICE_IMPORT,
    SERVICE_IMPORT_ECAS,
    SERVICE_MERGE,
    SERVICE_RECORD,
    SERVICE_REPLACE,
    SIGNAL_UPDATED,
)
from .csv_import import parse_csv
from .ecas_setup import async_import_ecas
from .manager import MeterManager
from .merge import async_apply_merge, async_plan_merge
from .readings import ReadingError

PLATFORMS = [Platform.SENSOR, Platform.NUMBER]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type UnsmartConfigEntry = ConfigEntry[MeterManager]

# --- Schemas der Aktionen ----------------------------------------------------
_TARGET = {vol.Required(ATTR_ENTITY_ID): cv.entity_ids}
SCHEMAS = {
    SERVICE_RECORD: vol.Schema(
        {
            **_TARGET,
            vol.Required(ATTR_VALUE): vol.Coerce(float),
            vol.Optional(ATTR_TIMESTAMP): cv.datetime,
            vol.Optional(ATTR_NOTE, default=""): cv.string,
        }
    ),
    SERVICE_DELETE: vol.Schema({**_TARGET, vol.Required(ATTR_TIMESTAMP): cv.datetime}),
    SERVICE_IMPORT: vol.Schema(
        {
            **_TARGET,
            vol.Required(ATTR_CSV): cv.string,
            vol.Optional(ATTR_DELIMITER): cv.string,
            vol.Optional(ATTR_DATE_FORMAT): cv.string,
        }
    ),
    SERVICE_REPLACE: vol.Schema(
        {
            **_TARGET,
            vol.Required(ATTR_OLD_FINAL): vol.Coerce(float),
            vol.Required(ATTR_NEW_INITIAL): vol.Coerce(float),
            vol.Optional(ATTR_TIMESTAMP): cv.datetime,
            vol.Optional(ATTR_NEW_NUMBER): cv.string,
            vol.Optional(ATTR_NOTE, default=""): cv.string,
        }
    ),
    SERVICE_IMPORT_ECAS: vol.Schema(
        {
            vol.Required(ATTR_PATH): cv.string,
            vol.Optional(ATTR_DRY_RUN, default=True): cv.boolean,
        }
    ),
    SERVICE_MERGE: vol.Schema(
        {
            **_TARGET,
            vol.Required(ATTR_SMART_ENTITY): cv.entity_id,
            vol.Optional(ATTR_DRY_RUN, default=True): cv.boolean,
            vol.Optional(ATTR_REWIRE_VIRTUAL, default=True): cv.boolean,
            vol.Optional(ATTR_UPDATE_ENERGY, default=True): cv.boolean,
            vol.Optional(ATTR_DISABLE, default=True): cv.boolean,
        }
    ),
}


# --- Hilfsfunktionen für die Aktionen ----------------------------------------
def _local(ts: datetime | None) -> datetime | None:
    """Zeitangaben ohne Zeitzone als Ortszeit von Home Assistant interpretieren."""
    if ts is None or ts.tzinfo is not None:
        return ts
    return ts.replace(tzinfo=dt_util.get_default_time_zone())


def _managers(hass: HomeAssistant, call: ServiceCall) -> list[MeterManager]:
    """Die Manager der physischen Zähler, deren Sensoren im Aufruf genannt sind."""
    registry = er.async_get(hass)
    result: list[MeterManager] = []
    for entity_id in call.data[ATTR_ENTITY_ID]:
        ent = registry.async_get(entity_id)
        entry = ent and hass.config_entries.async_get_entry(ent.config_entry_id or "")
        if not entry or entry.domain != DOMAIN or not hasattr(entry, "runtime_data"):
            raise ServiceValidationError(f"{entity_id} gehört nicht zu Unsmart Meters")
        if not entry.runtime_data.is_physical:
            raise ServiceValidationError(f"{entity_id} ist ein virtueller Zähler")
        if entry.runtime_data not in result:  # mehrere Sensoren desselben Zählers
            result.append(entry.runtime_data)
    return result


async def _user_errors(coro: Awaitable):
    """Fachliche Fehler (z. B. unplausible Ablesung) verständlich anzeigen."""
    try:
        return await coro
    except ReadingError as err:
        raise ServiceValidationError(str(err)) from err


# --- Aktionen (Dienste) -----------------------------------------------------
# Jede Aktion bekommt ``hass`` per functools.partial; so bleiben die
# Funktionen einzeln lesbar statt verschachtelt in async_setup.


async def _record(hass: HomeAssistant, call: ServiceCall) -> None:
    """Ablesung erfassen (optional rückdatiert)."""
    for manager in _managers(hass, call):
        await _user_errors(
            manager.async_record(
                _local(call.data.get(ATTR_TIMESTAMP)),
                call.data[ATTR_VALUE],
                call.data[ATTR_NOTE],
            )
        )


async def _delete(hass: HomeAssistant, call: ServiceCall) -> None:
    """Ablesung löschen; bei einer Wechsel-Ablesung den ganzen Zählerwechsel."""
    for manager in _managers(hass, call):
        if not await _user_errors(
            manager.async_delete(_local(call.data[ATTR_TIMESTAMP]))
        ):
            raise ServiceValidationError("Keine Ablesung mit diesem Zeitstempel")


async def _import_readings(hass: HomeAssistant, call: ServiceCall) -> ServiceResponse:
    """Ablesungen aus CSV-Text übernehmen."""
    try:
        rows = parse_csv(
            call.data[ATTR_CSV],
            dt_util.get_default_time_zone(),
            call.data.get(ATTR_DELIMITER),
            call.data.get(ATTR_DATE_FORMAT),
        )
    except ValueError as err:
        raise ServiceValidationError(f"CSV fehlerhaft: {err}") from err
    imported = 0
    for manager in _managers(hass, call):
        imported += await _user_errors(manager.async_import(rows))
    return {"imported": imported, "rows": len(rows)}


async def _replace(hass: HomeAssistant, call: ServiceCall) -> None:
    """Zählerwechsel erfassen (auch rückwirkend), optional neue Zählernummer."""
    for manager in _managers(hass, call):
        await _user_errors(
            manager.async_replace(
                _local(call.data.get(ATTR_TIMESTAMP)),
                call.data[ATTR_OLD_FINAL],
                call.data[ATTR_NEW_INITIAL],
                call.data[ATTR_NOTE],
            )
        )
        if number := call.data.get(ATTR_NEW_NUMBER):
            hass.config_entries.async_update_entry(
                manager.entry,
                options={**manager.entry.options, CONF_METER_NUMBER: number},
            )


async def _import_ecas(hass: HomeAssistant, call: ServiceCall) -> ServiceResponse:
    """ECAS-Datenbank aus dem Konfigurationsverzeichnis importieren/prüfen."""
    return await async_import_ecas(hass, call.data[ATTR_PATH], call.data[ATTR_DRY_RUN])


async def _merge(hass: HomeAssistant, call: ServiceCall) -> ServiceResponse:
    """Manuellen Zähler mit einem Smart Meter zusammenführen (oder Probelauf)."""
    managers = _managers(hass, call)
    if len(managers) != 1:
        raise ServiceValidationError("Bitte genau einen manuellen Zähler angeben")
    plan = await async_plan_merge(hass, managers[0], call.data[ATTR_SMART_ENTITY])
    if call.data[ATTR_DRY_RUN]:
        return {"dry_run": True, **plan.report()}
    return await async_apply_merge(
        hass,
        managers[0],
        plan,
        rewire_virtual=call.data[ATTR_REWIRE_VIRTUAL],
        update_energy=call.data[ATTR_UPDATE_ENERGY],
        disable=call.data[ATTR_DISABLE],
    )


# --- Einrichtung -------------------------------------------------------------
async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Einmal je Home-Assistant-Start: Aktionen registrieren."""
    # Meldungen der reinen Logik (readings.py) sollen Ortszeit zeigen
    readings.DISPLAY_TZ = dt_util.get_default_time_zone()

    # (Name, Funktion, Antwortverhalten, nur für Administratoren)
    # Admin-only sind die Dienste, die über das Erfassen von Ablesungen
    # hinausgehen: Der ECAS-Import liest Dateien aus dem Konfigurations-
    # verzeichnis und legt Config-Einträge an; das Zusammenführen schreibt
    # (nicht rückgängig machbar) Statistiken eines fremden Sensors, ändert
    # das Energie-Dashboard und Formeln und deaktiviert den Zähler.
    services: list[tuple[str, Callable, SupportsResponse, bool]] = [
        (SERVICE_RECORD, partial(_record, hass), SupportsResponse.NONE, False),
        (SERVICE_DELETE, partial(_delete, hass), SupportsResponse.NONE, False),
        (
            SERVICE_IMPORT,
            partial(_import_readings, hass),
            SupportsResponse.OPTIONAL,
            False,
        ),
        (SERVICE_REPLACE, partial(_replace, hass), SupportsResponse.NONE, False),
        (SERVICE_IMPORT_ECAS, partial(_import_ecas, hass), SupportsResponse.ONLY, True),
        (SERVICE_MERGE, partial(_merge, hass), SupportsResponse.ONLY, True),
    ]
    for name, handler, response, admin_only in services:
        if admin_only:
            async_register_admin_service(
                hass, DOMAIN, name, handler, SCHEMAS[name], supports_response=response
            )
        else:
            hass.services.async_register(
                DOMAIN, name, handler, SCHEMAS[name], supports_response=response
            )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: UnsmartConfigEntry) -> bool:
    """Einen Zähler einrichten: Ablesungen laden, Plattformen starten."""
    manager = MeterManager(hass, entry)
    try:
        await manager.async_load()
    except ReadingError as err:  # gespeicherte Daten unstimmig
        raise HomeAssistantError(str(err)) from err
    entry.runtime_data = manager
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(
    hass: HomeAssistant, entry: UnsmartConfigEntry
) -> None:
    """Nach Änderungen im Dialog: Zähler neu laden und alle anderen informieren.

    Die anderen Zähler werden benachrichtigt, weil sich die Hierarchie geändert
    haben kann (Attribut ``sub_meters`` des Hauptzählers).
    """
    await hass.config_entries.async_reload(entry.entry_id)
    for other in hass.config_entries.async_entries(DOMAIN):
        async_dispatcher_send(hass, SIGNAL_UPDATED.format(other.entry_id))


async def async_unload_entry(hass: HomeAssistant, entry: UnsmartConfigEntry) -> bool:
    """Zähler entladen (z. B. beim Neuladen oder Deaktivieren)."""
    entry.runtime_data.async_unload()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: UnsmartConfigEntry) -> None:
    """Zähler gelöscht: auch seine Ablesungen und seine Langzeitstatistik entfernen."""
    manager = MeterManager(hass, entry)
    await manager.async_remove()
    get_instance(hass).async_clear_statistics([manager.statistic_id])
