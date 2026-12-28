"""Manuellen Zähler mit einem (neuen) Smart Meter zusammenführen.

Ablauf:
1. Der erste Langzeitstatistik-Eintrag des Smart Meters bestimmt den
   Übergabezeitpunkt T (ab dann misst der Smart Meter selbst).
2. Die manuellen Ablesungen VOR T werden als Langzeitstatistik der
   Smart-Meter-Entität nachgetragen (ein Wert pro Tag, wie bei Unsmart Meters
   üblich). Summe und Stand werden so verschoben, dass sie bei T nahtlos in
   die vorhandenen Werte des Smart Meters übergehen. Einheiten werden
   umgerechnet (m³ ↔ L, Wh ↔ kWh ↔ MWh).
3. Optional:
   - virtuelle Zähler, die den manuellen Zähler verwenden, auf den Smart Meter
     umstellen (Formel wird so angepasst, dass die Werte gleich bleiben),
   - im Energie-Dashboard die Statistik des manuellen Zählers durch die des
     Smart Meters ersetzen,
   - den manuellen Zähler deaktivieren (Ablesungen bleiben gespeichert).

Vorhandene Smart-Meter-Werte ab T werden nie verändert.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import (
    async_import_statistics, get_metadata, statistics_during_period,
)
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import (
    CONF_FORMULA, CONF_KIND, CONF_MERGE_CUTOVER, CONF_MERGED_AT, CONF_MERGED_INTO,
    CONF_VARIABLES, DOMAIN, KIND_VIRTUAL, UID_READING,
)
from .formula import format_number, parse_variables
from .manager import MeterManager
from .statistics import daily_points

try:  # Energie-Integration ist Teil von default_config, aber nicht zwingend vorhanden
    from homeassistant.components.energy.data import async_get_manager as _energy_manager
except ImportError:  # pragma: no cover
    _energy_manager = None

# Bereiche der Energie-Einstellungen, in denen Statistik-IDs vorkommen können
_ENERGY_KEYS = ("energy_sources", "device_consumption",
                "device_consumption_water", "device_consumption_gas")

# Umrechnungsfaktor alte Einheit -> Einheit des Smart Meters
_FACTORS = {
    ("m³", "L"): 1000.0, ("L", "m³"): 0.001,
    ("kWh", "Wh"): 1000.0, ("Wh", "kWh"): 0.001,
    ("kWh", "MWh"): 0.001, ("MWh", "kWh"): 1000.0,
    ("Wh", "MWh"): 1e-6, ("MWh", "Wh"): 1e6,
}


@dataclass
class MergePlan:
    """Ergebnis des Probelaufs; wird für die Ausführung unverändert wiederverwendet.

    Rechenmodell (alle Summen in der Einheit des Smart Meters):

    - ``ref_sum``/``ref_state`` sind Summe und Stand des Smart Meters am Ende
      seiner ersten Stunde (``cutover`` + 1 h), ``old_total_ref`` der Stand des
      manuellen Zählers zum selben Zeitpunkt (bzw. seine letzte Ablesung).
    - Für jede nachgetragene Zeile gilt
      ``sum = ref_sum - factor × (old_total_ref - alter_Stand_zur_Zeile)``,
      d. h. die Summe läuft rückwärts genau um den manuellen Verbrauch.
      Dadurch schließt sie bei ``cutover`` ohne Sprung an den Smart Meter an.
    """

    smart_entity_id: str
    metadata: dict  # vorhandene Statistik-Metadaten des Smart Meters
    cutover: datetime  # Beginn der ersten Stunde, die der Smart Meter selbst gemessen hat
    factor: float  # Einheit manuell -> Einheit Smart Meter (z. B. m³ -> L = 1000)
    unit_old: str
    unit_smart: str
    ref_sum: float
    ref_state: float
    old_total_ref: float
    rows: list[dict] = field(default_factory=list)  # nachzutragende Statistikzeilen
    gap_days: float = 0.0  # Tage zwischen letzter manueller Ablesung und cutover
    # betroffene virtuelle Zähler als (entry_id, Titel, Variablenname)
    virtual_entries: list[tuple[str, str, str]] = field(default_factory=list)
    energy_refs: int = 0  # Verweise auf den manuellen Zähler im Energie-Dashboard

    @property
    def offset(self) -> float:
        """Alter Gesamtstand = Smart-Stand / Faktor + offset (in alter Einheit)."""
        return self.old_total_ref - self.ref_state / self.factor

    def report(self) -> dict:
        """Zusammenfassung für Vorschau und Antwort der Aktion."""
        first = self.rows[0]["start"] if self.rows else None
        return {
            "smart_entity_id": self.smart_entity_id,
            "cutover": dt_util.as_local(self.cutover).strftime("%d.%m.%Y %H:%M"),
            "history_from": dt_util.as_local(first).strftime("%d.%m.%Y") if first else None,
            "rows": len(self.rows),
            "unit": self.unit_old if self.factor == 1 else
                    f"{self.unit_old} → {self.unit_smart} (× {self.factor:g})",
            "gap_days": round(self.gap_days, 1),
            "virtual_meters": [t for _, t, _ in self.virtual_entries],
            "energy_dashboard_references": self.energy_refs,
        }


async def _first_smart_row(hass: HomeAssistant, entity_id: str) -> dict | None:
    """Erster stündlicher Statistik-Eintrag (erst Monate, dann Stunden suchen)."""
    recorder = get_instance(hass)
    start = datetime(2000, 1, 1, tzinfo=timezone.utc)
    months = await recorder.async_add_executor_job(
        statistics_during_period, hass, start, None, {entity_id}, "month", None, {"sum"})
    if not months.get(entity_id):
        return None
    month_start = dt_util.utc_from_timestamp(months[entity_id][0]["start"])
    hours = await recorder.async_add_executor_job(
        statistics_during_period, hass, month_start, month_start + timedelta(days=32),
        {entity_id}, "hour", None, {"sum", "state"})
    rows = hours.get(entity_id) or []
    return rows[0] if rows else None


def _energy_replace(obj, old: str, new: str) -> tuple[object, int]:
    """Ersetzt rekursiv alle Vorkommen der Statistik-ID ``old`` durch ``new``."""
    if isinstance(obj, dict):
        count, out = 0, {}
        for k, v in obj.items():
            out[k], c = _energy_replace(v, old, new)
            count += c
        return out, count
    if isinstance(obj, list):
        count, out = 0, []
        for v in obj:
            nv, c = _energy_replace(v, old, new)
            out.append(nv)
            count += c
        return out, count
    return (new, 1) if obj == old else (obj, 0)


async def _energy_prefs(hass: HomeAssistant) -> tuple[object | None, dict]:
    """Energie-Manager und aktuelle Einstellungen (oder None, {} ohne Energie-Integration)."""
    if _energy_manager is None:
        return None, {}
    manager = await _energy_manager(hass)
    return manager, dict(manager.data or {})


async def async_plan_merge(hass: HomeAssistant, manager: MeterManager,
                           smart_entity_id: str) -> MergePlan:
    """Probelauf: prüft alle Voraussetzungen und berechnet die nachzutragenden Werte.

    Verändert nichts. Jede verletzte Voraussetzung wird als verständliche
    ServiceValidationError gemeldet und im Dialog angezeigt.
    """
    # --- Voraussetzungen am manuellen Zähler ---
    if not manager.is_physical:
        raise ServiceValidationError("Nur physische Zähler können zusammengeführt werden")
    log = manager.log
    if done := manager.config.get(CONF_MERGED_INTO):
        raise ServiceValidationError(
            f"Dieser Zähler wurde bereits am {manager.config.get(CONF_MERGED_AT, '?')} mit {done} "
            "zusammengeführt. Ein zweiter Durchlauf würde den nachgetragenen Verlauf für "
            "Smart-Meter-Daten halten. Zum Wiederholen ein Backup von vorher zurückspielen.")
    if not log.readings:
        raise ServiceValidationError("Der manuelle Zähler hat keine Ablesungen")
    # --- Voraussetzungen am Smart Meter ---
    ent = er.async_get(hass).async_get(smart_entity_id)
    if ent is None or ent.platform == DOMAIN:
        raise ServiceValidationError(
            f"{smart_entity_id} ist keine Entität einer anderen Integration")

    meta = await get_instance(hass).async_add_executor_job(
        lambda: get_metadata(hass, statistic_ids={smart_entity_id}))
    if smart_entity_id not in meta:
        raise ServiceValidationError(
            f"{smart_entity_id} hat noch keine Langzeitstatistik. Der Sensor braucht eine "
            "state_class (total/total_increasing) und muss mindestens eine volle Stunde "
            "aufgezeichnet sein.")
    metadata = dict(meta[smart_entity_id][1])
    if not metadata.get("has_sum"):
        raise ServiceValidationError(
            f"{smart_entity_id} ist kein Zähler (keine Summen-Statistik)")

    unit_old, unit_smart = manager.unit, metadata.get("unit_of_measurement") or ""
    factor = 1.0 if unit_old == unit_smart else _FACTORS.get((unit_old, unit_smart))
    if factor is None:
        raise ServiceValidationError(
            f"Einheiten passen nicht zusammen: {unit_old} und {unit_smart}")

    # --- Übergabezeitpunkt und Bezugswerte ---
    first = await _first_smart_row(hass, smart_entity_id)
    if first is None or first.get("sum") is None or first.get("state") is None:
        raise ServiceValidationError(f"Keine Statistikwerte für {smart_entity_id} gefunden")
    cutover = dt_util.utc_from_timestamp(first["start"])
    ref_time = cutover + timedelta(hours=1)

    readings_before = [r for r in log.readings if r.ts < cutover]
    if not readings_before:
        raise ServiceValidationError(
            "Es gibt keine manuellen Ablesungen vor dem Start des Smart Meters")
    old_total_ref = log.total_at(min(ref_time, log.readings[-1].ts))

    plan = MergePlan(
        smart_entity_id=smart_entity_id, metadata=metadata, cutover=cutover,
        factor=factor, unit_old=unit_old, unit_smart=unit_smart,
        ref_sum=float(first["sum"]), ref_state=float(first["state"]),
        old_total_ref=old_total_ref,
        gap_days=max(0.0, (cutover - readings_before[-1].ts).total_seconds() / 86400),
    )

    # --- Nachzutragende Zeilen (Rechenmodell siehe MergePlan) ---
    def row(hour_start: datetime) -> dict:
        total = log.total_at(hour_start + timedelta(hours=1))
        diff = (old_total_ref - total) * factor
        # Summe: nahtlos an den Smart Meter angeschlossen (zählt fürs Energie-Dashboard)
        # Stand: echter historischer Gesamtstand des manuellen Zählers
        return {"start": hour_start, "sum": plan.ref_sum - diff, "state": total * factor}

    # Letzte Zeile = die Stunde direkt vor dem Smart Meter (endet genau bei T)
    plan.rows = [row(hour) for hour in daily_points(log.readings[0].ts,
                                                    cutover - timedelta(hours=1))]

    # --- Was zusätzlich betroffen ist (nur für Vorschau und Ausführung) ---
    reading_entity = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{manager.entry.entry_id}_{UID_READING}")
    for e in hass.config_entries.async_entries(DOMAIN):
        cfg = {**e.data, **e.options}
        if cfg.get(CONF_KIND) != KIND_VIRTUAL:
            continue
        for var, entity_id in parse_variables(cfg.get(CONF_VARIABLES, "")).items():
            if entity_id == reading_entity:
                plan.virtual_entries.append((e.entry_id, e.title, var))

    # Verweise im Energie-Dashboard
    _, prefs = await _energy_prefs(hass)
    for key in _ENERGY_KEYS:
        plan.energy_refs += _energy_replace(prefs.get(key, []), manager.statistic_id,
                                            smart_entity_id)[1]
    return plan


async def async_apply_merge(hass: HomeAssistant, manager: MeterManager, plan: MergePlan, *,
                            rewire_virtual: bool, update_energy: bool, disable: bool) -> dict:
    """Führt einen zuvor berechneten Plan aus und liefert einen Bericht."""
    # 1) Verlauf nachtragen – nur Zeiträume VOR dem Smart Meter, dessen eigene
    #    Werte bleiben unberührt. Quelle muss "recorder" sein, da es sich um die
    #    Statistik einer Entität handelt (nicht um eine externe Statistik).
    async_import_statistics(hass, {**plan.metadata, "source": "recorder"}, plan.rows)

    rewired = _rewire_virtual_meters(hass, plan) if rewire_virtual else []
    energy_changed = await _update_energy_dashboard(hass, manager, plan) if update_energy else 0

    # Vermerk am manuellen Zähler; verhindert einen zweiten Durchlauf (siehe
    # async_plan_merge). Das Speichern lädt den Zähler kurz neu – unkritisch.
    hass.config_entries.async_update_entry(manager.entry, options={
        **manager.entry.options,
        CONF_MERGED_INTO: plan.smart_entity_id,
        CONF_MERGED_AT: dt_util.now().strftime("%d.%m.%Y %H:%M"),
        CONF_MERGE_CUTOVER: plan.cutover.isoformat(),
    })

    if disable:
        # Deaktivieren entlädt den Zähler; Ablesungen bleiben gespeichert
        await hass.config_entries.async_set_disabled_by(
            manager.entry.entry_id, ConfigEntryDisabler.USER)

    return {**plan.report(), "imported": True, "virtual_rewired": rewired,
            "energy_dashboard_changed": energy_changed, "disabled": disable}


def _rewire_virtual_meters(hass: HomeAssistant, plan: MergePlan) -> list[str]:
    """Virtuelle Zähler vom manuellen Zähler auf den Smart Meter umstellen.

    Die Variable zeigt danach auf den Smart Meter. Weil dessen Stand eine
    andere Skala (und evtl. Einheit) hat, wird die Variable in der Formel durch
    ``(var / factor + offset)`` ersetzt – so bleibt der Wert des virtuellen
    Zählers unverändert. Liefert die Namen der umgestellten Zähler.
    """
    term_template = "{var}" if plan.factor == 1 else "{var} / " + format_number(plan.factor)
    offset = round(plan.offset, 6)
    rewired = []
    for entry_id, title, var in plan.virtual_entries:
        entry = hass.config_entries.async_get_entry(entry_id)
        cfg = {**entry.data, **entry.options}
        variables = parse_variables(cfg.get(CONF_VARIABLES, ""))
        variables[var] = plan.smart_entity_id

        term = term_template.format(var=var)
        if offset:
            term = f"({term} {'+' if offset > 0 else '-'} {format_number(abs(offset))})"
        elif plan.factor != 1:
            term = f"({term})"
        # \b = Wortgrenze: "gas" trifft nicht "gas_umgerechnet"
        formula = re.sub(rf"\b{re.escape(var)}\b", term, cfg.get(CONF_FORMULA, ""))

        hass.config_entries.async_update_entry(entry, options={
            **entry.options,
            CONF_VARIABLES: "\n".join(f"{k}={v}" for k, v in variables.items()),
            CONF_FORMULA: formula,
        })
        rewired.append(title)
    return rewired


async def _update_energy_dashboard(hass: HomeAssistant, manager: MeterManager,
                                   plan: MergePlan) -> int:
    """Im Energie-Dashboard die Statistik des manuellen Zählers durch den Smart Meter ersetzen.

    Liefert die Anzahl ersetzter Verweise.
    """
    energy, prefs = await _energy_prefs(hass)
    if energy is None:
        return 0
    update, changed = {}, 0
    for key in _ENERGY_KEYS:
        if key in prefs:
            new, count = _energy_replace(prefs[key], manager.statistic_id, plan.smart_entity_id)
            if count:
                update[key] = new
                changed += count
    if update:
        await energy.async_update(update)
    return changed
