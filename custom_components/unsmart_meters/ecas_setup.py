"""ECAS-Import in Home Assistant ausführen: Datei lesen, Zähler anlegen.

Die eigentliche Übersetzung der ECAS-Daten steht in ``ecas_import.py``. Hier
geht es nur noch um Home Assistant:

- Datei sicher lesen (Upload oder Pfad im Konfigurationsverzeichnis),
- je ECAS-Zähler einen Config Entry anlegen und die Ablesungen übernehmen,
- bei einem Fehler alles bereits Angelegte wieder entfernen, damit nie ein
  halber Import zurückbleibt.
"""

from __future__ import annotations

import os

from homeassistant.components.file_upload import process_uploaded_file
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ALLOW_DECREASE,
    CONF_DECIMALS,
    CONF_FORMULA,
    CONF_KIND,
    CONF_LOCATION,
    CONF_MEDIUM,
    CONF_METER_NUMBER,
    CONF_NAME,
    CONF_PARENT,
    CONF_UNIT,
    CONF_VARIABLES,
    DEFAULT_DECIMALS,
    DOMAIN,
    KIND_PHYSICAL,
    KIND_VIRTUAL,
    UID_READING,
)
from .ecas_import import EcasMeter, formula_for, load_ecas, summary


async def async_load_plan(
    hass: HomeAssistant, *, path: str | None = None, upload_id: str | None = None
) -> list[EcasMeter]:
    """Importplan aus einem Upload ODER einer Datei im Konfigurationsverzeichnis lesen.

    Hochgeladene Dateien löscht Home Assistant nach dem Lesen wieder. Der Plan
    wird deshalb sofort vollständig in den Speicher geladen und später ohne
    erneuten Dateizugriff ausgeführt.
    """
    tz = dt_util.get_default_time_zone()

    def read() -> list[EcasMeter]:
        """Datei lesen; läuft im Executor-Thread (Datei und SQLite blockieren)."""
        if upload_id:
            with process_uploaded_file(hass, upload_id) as file_path:
                return load_ecas(str(file_path), tz)
        return load_ecas(_resolve_path(hass, path or ""), tz)

    try:
        return await hass.async_add_executor_job(read)
    except ServiceValidationError:
        raise
    except Exception as err:  # noqa: BLE001 – defekte oder fremde Datei
        raise ServiceValidationError(f"Keine lesbare ECAS-Datenbank: {err}") from err


def _resolve_path(hass: HomeAssistant, path: str) -> str:
    """Absoluten Pfad bilden und prüfen.

    Erlaubt sind nur Dateien im Konfigurationsverzeichnis oder in Pfaden, die
    in Home Assistant ausdrücklich freigegeben sind (allowlist_external_dirs).
    """
    full = os.path.realpath(path if os.path.isabs(path) else hass.config.path(path))
    config_dir = os.path.realpath(hass.config.config_dir)
    if not (full.startswith(config_dir + os.sep) or hass.config.is_allowed_path(full)):
        raise ServiceValidationError(f"Pfad nicht erlaubt: {path}")
    if not os.path.isfile(full):
        raise ServiceValidationError(f"Datei nicht gefunden: {path}")
    return full


async def async_import_ecas(
    hass: HomeAssistant,
    path: str | None = None,
    dry_run: bool = True,
    meters: list[EcasMeter] | None = None,
) -> dict:
    """Probelauf oder Import; liefert in beiden Fällen den Bericht.

    Entweder ``path`` (Datei im Konfigurationsverzeichnis) oder einen bereits
    geladenen Plan ``meters`` (z. B. aus einem Upload) übergeben.
    """
    if meters is None:
        meters = await async_load_plan(hass, path=path)
    report = {"dry_run": dry_run, "meters": summary(meters), "skipped_existing": []}
    if dry_run:
        return report

    created: list[str] = []  # entry_ids, die bei einem Fehler wieder entfernt werden
    try:
        await _async_create_meters(hass, meters, report, created)
    except Exception as err:
        for entry_id in created:
            await hass.config_entries.async_remove(entry_id)
        raise ServiceValidationError(
            f"Import abgebrochen, nichts übernommen: {err}"
        ) from err
    return report


def _reading_sensor(hass: HomeAssistant, entry_id: str) -> str | None:
    """entity_id des Zählerstand-Sensors eines Unsmart-Meters-Eintrags."""
    return er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry_id}_{UID_READING}"
    )


async def _async_create_meters(
    hass: HomeAssistant, meters: list[EcasMeter], report: dict, created: list[str]
) -> None:
    """Legt alle Zähler an – erst physische, dann virtuelle (die auf jene verweisen).

    Zähler, deren Name schon existiert, werden übersprungen und im Bericht
    unter ``skipped_existing`` genannt. Virtuelle Zähler verweisen dann auf den
    vorhandenen gleichnamigen Zähler.
    """
    existing = {
        e.title.strip().lower(): e for e in hass.config_entries.async_entries(DOMAIN)
    }
    sensor_of: dict[int, str] = {}  # ecas_id -> entity_id des Zählerstand-Sensors

    for meter in (m for m in meters if not m.virtual):
        if (entry := existing.get(meter.name.lower())) is not None:
            report["skipped_existing"].append(meter.name)
            entry_id = entry.entry_id
        else:
            entry_id = await _async_create_physical(hass, meter, created)
        if entity_id := _reading_sensor(hass, entry_id):
            sensor_of[meter.ecas_id] = entity_id

    by_id = {m.ecas_id: m for m in meters}
    for meter in (m for m in meters if m.virtual):
        if meter.name.lower() in existing:
            report["skipped_existing"].append(meter.name)
            continue
        await _async_create_virtual(hass, meter, by_id, sensor_of, created)


async def _async_create_physical(
    hass: HomeAssistant, meter: EcasMeter, created: list[str]
) -> str:
    """Physischen Zähler anlegen und seine Ablesungen übernehmen; liefert entry_id.

    Die entry_id landet sofort nach dem Anlegen in ``created``. Scheitern danach
    das Laden oder die Ablesungen, entfernt der Aufrufer den Eintrag wieder;
    sonst bliebe ein halber Zähler zurück, den ein zweiter Versuch als
    „vorhanden“ überspringen würde.
    """
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_KIND: KIND_PHYSICAL,
            CONF_NAME: meter.name,
            CONF_MEDIUM: meter.medium,
            CONF_UNIT: meter.unit,
            CONF_METER_NUMBER: meter.meter_number,
            CONF_LOCATION: "",
            CONF_PARENT: "",
            CONF_DECIMALS: DEFAULT_DECIMALS,
            CONF_ALLOW_DECREASE: False,
        },
    )
    entry = result["result"]
    created.append(entry.entry_id)
    # Das Anlegen richtet den Eintrag sofort ein; erst dann gibt es runtime_data
    if entry.state is not ConfigEntryState.LOADED:
        raise RuntimeError(f"Zähler {meter.name} konnte nicht geladen werden")
    # Ablesungen direkt ins Protokoll schreiben und einmal speichern
    # (statt je Ablesung einen Dienstaufruf mit eigenem Speichervorgang)
    manager = entry.runtime_data
    for event in meter.events:
        if event.kind == "new_meter":
            manager.log.start_new_meter(event.ts, event.value, event.note)
        else:
            manager.log.add(event.ts, event.value, event.note)
    await manager.async_commit()
    return entry.entry_id


async def _async_create_virtual(
    hass: HomeAssistant,
    meter: EcasMeter,
    by_id: dict[int, EcasMeter],
    sensor_of: dict[int, str],
    created: list[str],
) -> None:
    """Virtuellen Zähler mit Formel auf die physischen Sensoren anlegen."""
    formula, names = formula_for(meter, by_id)
    # Eine Zeile "variable=entity_id" je verwendetem physischen Zähler
    variables = "\n".join(
        f"{names[ecas_id]}={sensor_of[ecas_id]}"
        for ecas_id in names
        if ecas_id in sensor_of
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_KIND: KIND_VIRTUAL,
            CONF_NAME: meter.name,
            CONF_MEDIUM: meter.medium,
            CONF_UNIT: meter.unit,
            CONF_PARENT: "",
            CONF_VARIABLES: variables,
            CONF_FORMULA: formula,
            CONF_DECIMALS: DEFAULT_DECIMALS,
        },
    )
    created.append(result["result"].entry_id)
