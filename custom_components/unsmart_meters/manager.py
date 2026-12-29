"""Laufzeitobjekt eines Zählers (``entry.runtime_data``).

Jeder Config Entry – also jeder Zähler – bekommt einen ``MeterManager``. Er ist
die einzige Stelle, die Ablesungen verändert, und sorgt danach immer für
dieselben drei Schritte (siehe :meth:`MeterManager.async_commit`):

1. Ablesungen in ``.storage/unsmart_meters.<entry_id>`` speichern,
2. Langzeitstatistik neu aufbauen,
3. Entitäten per Dispatcher-Signal zum Aktualisieren auffordern.

Für virtuelle Zähler gibt es keine eigenen Ablesungen; der Manager berechnet
dort nur den Verlauf aus den Quellzählern.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ALLOW_DECREASE,
    CONF_FORMULA,
    CONF_INITIAL,
    CONF_KIND,
    CONF_MEDIUM,
    CONF_UNIT,
    CONF_VARIABLES,
    DOMAIN,
    KIND_PHYSICAL,
    MEDIUMS,
    SIGNAL_UPDATED,
    STORAGE_VERSION,
)
from .formula import FormulaError, evaluate, parse_variables
from .readings import ReadingLog
from .statistics import async_update_statistics

# Wartezeit, bevor ein virtueller Zähler seinen Verlauf neu berechnet. Ändern
# sich mehrere Quellen kurz hintereinander (z. B. beim Import), wird so nur
# einmal gerechnet.
_VIRTUAL_REBUILD_DELAY = 10  # Sekunden


def entry_config(entry: ConfigEntry) -> dict:
    """Konfiguration aus data und options zusammenführen (options gewinnen)."""
    return {**entry.data, **entry.options}


def entry_unit(cfg: dict) -> str:
    """Einheit des Zählers; leer -> Standard-Einheit des Mediums."""
    return cfg.get(CONF_UNIT) or MEDIUMS.get(cfg.get(CONF_MEDIUM, "other"), ("",))[0]


class MeterManager:
    """Ablesungen, Speicher und Verlauf eines Zählers."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.store: Store = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self.log = ReadingLog()
        self._unsubs: list[Callable[[], None]] = []  # beim Entladen abzumelden
        self._pending_rebuild: Callable[[], None] | None = None

    # ------------------------------------------------------------------ Stammdaten
    @property
    def config(self) -> dict:
        """Aktuelle Konfiguration (data + options)."""
        return entry_config(self.entry)

    @property
    def is_physical(self) -> bool:
        """True für manuell abgelesene, False für virtuelle Zähler."""
        return self.config.get(CONF_KIND) == KIND_PHYSICAL

    @property
    def unit(self) -> str:
        """Einheit des Zählers (konfiguriert oder Standard des Mediums)."""
        return entry_unit(self.config)

    @property
    def statistic_id(self) -> str:
        """ID der externen Statistik; aus der entry_id, übersteht also Umbenennen."""
        return f"{DOMAIN}:{self.entry.entry_id.lower()}"

    # ------------------------------------------------------------------ Laden/Entladen
    async def async_load(self) -> None:
        """Beim Einrichten: Ablesungen laden bzw. virtuellen Zähler verdrahten."""
        if not self.is_physical:
            self._async_setup_virtual()
            return
        data = await self.store.async_load() or {}
        allow = bool(self.config.get(CONF_ALLOW_DECREASE, False))
        self.log = ReadingLog.from_list(data.get("readings", []), allow)
        # Anfangsstand aus dem Einrichtungsdialog nur beim allerersten Laden übernehmen
        initial = self.config.get(CONF_INITIAL)
        if not self.log.readings and initial is not None:
            self.log.add(dt_util.utcnow(), float(initial), "Anfangsstand")
            await self.async_commit()

    @callback
    def async_unload(self) -> None:
        """Alle Listener und geplanten Neuberechnungen abmelden."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._pending_rebuild:
            self._pending_rebuild()
            self._pending_rebuild = None

    async def async_remove(self) -> None:
        """Gespeicherte Ablesungen löschen (wenn der Zähler entfernt wird)."""
        await self.store.async_remove()

    # --------------------------------------------------------- Ablesungen ändern
    async def async_record(
        self, ts: datetime | None, value: float, note: str = ""
    ) -> None:
        """Eine Ablesung erfassen; ohne Zeitpunkt gilt „jetzt“."""
        self.log.add(dt_util.as_utc(ts or dt_util.utcnow()), float(value), note)
        await self.async_commit()

    async def async_import(self, rows: list[tuple[datetime, float, str]]) -> int:
        """Mehrere Ablesungen übernehmen; vorhandene Zeitpunkte werden übersprungen.

        Liefert die Anzahl tatsächlich übernommener Ablesungen.
        """
        existing = {r.ts.replace(microsecond=0) for r in self.log.readings}
        count = 0
        for local_ts, value, note in sorted(rows):
            ts = dt_util.as_utc(local_ts)
            if ts.replace(microsecond=0) in existing:
                continue
            self.log.add(ts, value, note)
            count += 1
        await self.async_commit()
        return count

    async def async_delete(self, ts: datetime) -> bool:
        """Ablesung mit genau diesem Zeitpunkt löschen; False, wenn keine existiert."""
        removed = self.log.delete(dt_util.as_utc(ts))
        if removed:
            await self.async_commit()
        return removed

    async def async_replace(
        self, ts: datetime | None, old_final: float, new_initial: float, note: str = ""
    ) -> int:
        """Zählerwechsel erfassen (auch rückwirkend).

        Liefert die Anzahl späterer Ablesungen, die dem neuen Zähler zugeordnet wurden.
        """
        moved = self.log.replace_meter(
            dt_util.as_utc(ts or dt_util.utcnow()), old_final, new_initial, note
        )
        await self.async_commit()
        return moved

    async def async_commit(self) -> None:
        """Nach Änderungen: speichern, Statistik neu bauen, Entitäten informieren."""
        await self.store.async_save({"readings": self.log.to_list()})
        async_update_statistics(self.hass, self)
        async_dispatcher_send(self.hass, SIGNAL_UPDATED.format(self.entry.entry_id))

    # ------------------------------------------------------------------ Verlauf
    def history_span(self) -> tuple[datetime, datetime] | None:
        """Zeitraum, für den ein Verlauf berechnet werden kann, oder None."""
        if self.is_physical:
            readings = self.log.readings
            return (readings[0].ts, readings[-1].ts) if len(readings) >= 2 else None
        sources = self._sources()
        if not sources:
            return None
        return (
            min(m.log.readings[0].ts for m in sources.values()),
            max(m.log.readings[-1].ts for m in sources.values()),
        )

    def total_at(self, ts: datetime) -> float | None:
        """Gesamtstand zum Zeitpunkt ts (interpoliert bzw. per Formel berechnet)."""
        if self.is_physical:
            return self.log.total_at(ts)
        sources = self._sources()
        if not sources:
            return None
        values = {}
        for name, source in sources.items():
            first = source.log.readings[0]
            # Vor der ersten Ablesung einer Quelle zählt deren Anfangsstand,
            # damit die Formel über den ganzen Zeitraum auswertbar bleibt.
            values[name] = source.log.total_at(ts) if ts >= first.ts else first.total
        try:
            return evaluate(self.config.get(CONF_FORMULA, ""), values)
        except FormulaError:
            return None

    def _sources(self) -> dict[str, MeterManager] | None:
        """Quellzähler eines virtuellen Zählers als {Variable: Manager}.

        Nur wenn ALLE Variablen auf physische Unsmart-Meters-Zähler mit
        Ablesungen zeigen, lässt sich ein rückwirkender Verlauf berechnen –
        für Sensoren anderer Integrationen kennen wir keine Historie.
        """
        registry = er.async_get(self.hass)
        result = {}
        for name, entity_id in parse_variables(
            self.config.get(CONF_VARIABLES, "")
        ).items():
            ent = registry.async_get(entity_id)
            entry = ent and self.hass.config_entries.async_get_entry(
                ent.config_entry_id or ""
            )
            is_ours = entry is not None and entry.domain == DOMAIN
            source = getattr(entry, "runtime_data", None) if is_ours else None
            if not (
                isinstance(source, MeterManager)
                and source.is_physical
                and source.log.readings
            ):
                return None
            result[name] = source
        return result or None

    @callback
    def _async_setup_virtual(self) -> None:
        """Virtuell: Verlauf nach dem HA-Start und bei jeder Quelländerung neu bauen."""

        @callback
        def rebuild(_now: datetime) -> None:
            """Statistik des virtuellen Zählers neu berechnen."""
            self._pending_rebuild = None
            async_update_statistics(self.hass, self)

        @callback
        def schedule_rebuild(*_args) -> None:
            """Neuberechnung entprellt planen: eine geplante wird neu angesetzt."""
            if self._pending_rebuild:
                self._pending_rebuild()
            self._pending_rebuild = async_call_later(
                self.hass, _VIRTUAL_REBUILD_DELAY, rebuild
            )

        @callback
        def connect_sources(_hass: HomeAssistant) -> None:
            """Auf Änderungen der Quellzähler reagieren.

            Erst nach dem Start sind alle Zähler geladen und auflösbar.
            """
            registry = er.async_get(self.hass)
            for entity_id in parse_variables(
                self.config.get(CONF_VARIABLES, "")
            ).values():
                ent = registry.async_get(entity_id)
                if ent and ent.platform == DOMAIN and ent.config_entry_id:
                    self._unsubs.append(
                        async_dispatcher_connect(
                            self.hass,
                            SIGNAL_UPDATED.format(ent.config_entry_id),
                            schedule_rebuild,
                        )
                    )
            schedule_rebuild()

        self._unsubs.append(async_at_started(self.hass, connect_sources))
