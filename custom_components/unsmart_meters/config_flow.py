"""Dialoge: Zähler anlegen (Config Flow) und bearbeiten (Options Flow).

Einrichtungsdialog (Integration hinzufügen):
    Menü -> physischer Zähler | virtueller Zähler | ECAS-Import

Optionsdialog (Zahnrad am Zähler):
    physisch: Menü -> bearbeiten | Zählerwechsel | mit Smart Meter zusammenführen
    virtuell: direkt das Bearbeitungsformular

Texte und Feldbeschriftungen stehen in ``translations/*.json``; die Schritt-
und Feldnamen hier müssen mit den Schlüsseln dort übereinstimmen.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector as sel
from homeassistant.util import dt as dt_util
import voluptuous as vol

from .const import (
    ATTR_DISABLE,
    ATTR_NEW_INITIAL,
    ATTR_NEW_NUMBER,
    ATTR_NOTE,
    ATTR_OLD_FINAL,
    ATTR_PATH,
    ATTR_REWIRE_VIRTUAL,
    ATTR_SMART_ENTITY,
    ATTR_TIMESTAMP,
    ATTR_UPDATE_ENERGY,
    CONF_ALLOW_DECREASE,
    CONF_DECIMALS,
    CONF_FORMULA,
    CONF_INITIAL,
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
    FIELD_UPLOAD,
    INTERNAL_OPTIONS,
    KIND_PHYSICAL,
    KIND_VIRTUAL,
    MEDIUMS,
    STEP_ECAS,
    STEP_EDIT_PHYSICAL,
    STEP_EDIT_VIRTUAL,
    STEP_MERGE,
    STEP_REPLACE,
    UID_READING,
    UID_VIRTUAL,
)
from .ecas_import import EcasMeter, report_text
from .ecas_setup import async_import_ecas, async_load_plan
from .formula import FormulaError, parse_variables, variable_name, variables_in
from .merge import MergePlan, async_apply_merge, async_plan_merge
from .readings import ReadingError

# --- Wiederverwendete Eingabefelder ------------------------------------------
_MEDIUM = sel.SelectSelector(
    sel.SelectSelectorConfig(
        options=list(MEDIUMS),
        translation_key="medium",
        mode=sel.SelectSelectorMode.DROPDOWN,
    )
)
_TEXT = sel.TextSelector()
_MULTILINE = sel.TextSelector(sel.TextSelectorConfig(multiline=True))
_DECIMALS = sel.NumberSelector(
    sel.NumberSelectorConfig(min=0, max=6, mode=sel.NumberSelectorMode.BOX)
)
_NUMBER = sel.NumberSelector(
    sel.NumberSelectorConfig(mode=sel.NumberSelectorMode.BOX, step="any")
)
_BOOL = sel.BooleanSelector()


# --- Formulare ---------------------------------------------------------------
def _parent_selector(hass: HomeAssistant, exclude: str | None) -> sel.SelectSelector:
    """Auswahl „übergeordneter Zähler“: alle physischen Zähler außer dem eigenen."""
    options = [sel.SelectOptionDict(value="", label="—")]
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.entry_id != exclude and entry.data.get(CONF_KIND) == KIND_PHYSICAL:
            options.append(
                sel.SelectOptionDict(value=entry.entry_id, label=entry.title)
            )
    return sel.SelectSelector(sel.SelectSelectorConfig(options=options))


def _physical_schema(
    hass: HomeAssistant,
    values: dict,
    exclude: str | None = None,
    with_initial: bool = True,
) -> vol.Schema:
    """Formular eines physischen Zählers, vorbelegt mit ``values``."""
    fields = {
        vol.Required(CONF_NAME, default=values.get(CONF_NAME, "")): _TEXT,
        vol.Required(CONF_MEDIUM, default=values.get(CONF_MEDIUM, "water")): _MEDIUM,
        vol.Optional(CONF_UNIT, default=values.get(CONF_UNIT, "")): _TEXT,
        vol.Optional(
            CONF_METER_NUMBER, default=values.get(CONF_METER_NUMBER, "")
        ): _TEXT,
        vol.Optional(CONF_LOCATION, default=values.get(CONF_LOCATION, "")): _TEXT,
        vol.Optional(
            CONF_PARENT, default=values.get(CONF_PARENT, "")
        ): _parent_selector(hass, exclude),
        vol.Required(
            CONF_DECIMALS, default=values.get(CONF_DECIMALS, DEFAULT_DECIMALS)
        ): _DECIMALS,
        vol.Required(
            CONF_ALLOW_DECREASE, default=values.get(CONF_ALLOW_DECREASE, False)
        ): _BOOL,
    }
    if with_initial:  # Anfangsstand nur beim Anlegen, danach über Ablesungen
        fields[vol.Optional(CONF_INITIAL)] = _NUMBER
    return vol.Schema(fields)


def _virtual_schema(
    hass: HomeAssistant, values: dict, exclude: str | None = None
) -> vol.Schema:
    """Formular eines virtuellen Zählers, vorbelegt mit ``values``."""
    return vol.Schema(
        {
            vol.Required(CONF_NAME, default=values.get(CONF_NAME, "")): _TEXT,
            vol.Required(
                CONF_MEDIUM, default=values.get(CONF_MEDIUM, "water")
            ): _MEDIUM,
            vol.Optional(CONF_UNIT, default=values.get(CONF_UNIT, "")): _TEXT,
            vol.Optional(
                CONF_PARENT, default=values.get(CONF_PARENT, "")
            ): _parent_selector(hass, exclude),
            vol.Required(
                CONF_VARIABLES, default=values.get(CONF_VARIABLES, "")
            ): _MULTILINE,
            vol.Required(CONF_FORMULA, default=values.get(CONF_FORMULA, "")): _TEXT,
            vol.Required(
                CONF_DECIMALS, default=values.get(CONF_DECIMALS, DEFAULT_DECIMALS)
            ): _DECIMALS,
        }
    )


def _meter_catalog(hass: HomeAssistant, exclude: str | None = None) -> str:
    """Alle Zähler als kopierfertige Variablenzeilen.

    Beispiel: ``wasser_haupt=sensor.wasser_haupt``.

    Wird im Formular virtueller Zähler als Hilfe angezeigt.
    """
    registry = er.async_get(hass)
    lines = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.entry_id == exclude:
            continue
        # Hauptsensor: Zählerstand (physisch) bzw. Formelergebnis (virtuell)
        entity_id = next(
            (
                eid
                for suffix in (UID_READING, UID_VIRTUAL)
                if (
                    eid := registry.async_get_entity_id(
                        "sensor", DOMAIN, f"{entry.entry_id}_{suffix}"
                    )
                )
            ),
            None,
        )
        if entity_id:
            lines.append(
                f"- `{variable_name(entry.title)}={entity_id}` ({entry.title})"
            )
    return "\n".join(lines) or "–"


def _validate_virtual(data: dict) -> dict[str, str]:
    """Formel und Variablen prüfen; liefert Fehler im Format von Home Assistant."""
    try:
        variables = parse_variables(data[CONF_VARIABLES])
        undefined = variables_in(data[CONF_FORMULA]) - set(variables)
    except FormulaError:
        return {"base": "invalid_formula"}
    return {"base": "unknown_variable"} if undefined else {}


def _normalize(data: dict) -> dict:
    """Formularwerte vereinheitlichen (Zahlenfelder: float rein, int gespeichert)."""
    data[CONF_DECIMALS] = int(data.get(CONF_DECIMALS, DEFAULT_DECIMALS))
    return data


# --- Einrichtungsdialog ------------------------------------------------------
class UnsmartConfigFlow(ConfigFlow, domain=DOMAIN):
    """Neuen Zähler anlegen oder ECAS-Datenbank importieren."""

    VERSION = 1

    def __init__(self) -> None:
        super().__init__()
        self._ecas_meters: list[EcasMeter] = []  # Importplan zwischen den Schritten
        self._ecas_report = ""

    async def async_step_user(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Startmenü."""
        return self.async_show_menu(
            step_id="user", menu_options=[KIND_PHYSICAL, KIND_VIRTUAL, STEP_ECAS]
        )

    async def async_step_physical(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Physischen Zähler anlegen."""
        if user_input is not None:
            data = _normalize({**user_input, CONF_KIND: KIND_PHYSICAL})
            return self.async_create_entry(title=data[CONF_NAME], data=data)
        return self.async_show_form(
            step_id=KIND_PHYSICAL, data_schema=_physical_schema(self.hass, {})
        )

    async def async_step_virtual(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Virtuellen Zähler anlegen."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate_virtual(user_input)
            if not errors:
                data = _normalize({**user_input, CONF_KIND: KIND_VIRTUAL})
                return self.async_create_entry(title=data[CONF_NAME], data=data)
        return self.async_show_form(
            step_id=KIND_VIRTUAL,
            errors=errors,
            data_schema=_virtual_schema(self.hass, user_input or {}),
            description_placeholders={"meters": _meter_catalog(self.hass)},
        )

    async def async_step_ecas(self, user_input: dict | None = None) -> ConfigFlowResult:
        """ECAS-Import, Schritt 1: Datei hochladen (oder Pfad angeben) und einlesen."""
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None:
            upload = user_input.get(FIELD_UPLOAD)
            path = (user_input.get(ATTR_PATH) or "").strip()
            if not upload and not path:
                errors["base"] = "ecas_no_file"
            else:
                try:
                    self._ecas_meters = await async_load_plan(
                        self.hass, upload_id=upload, path=None if upload else path
                    )
                except ServiceValidationError as err:
                    errors["base"] = "ecas_failed"
                    placeholders["error"] = str(err)
                else:
                    report = await async_import_ecas(
                        self.hass, meters=self._ecas_meters
                    )
                    self._ecas_report = report_text(report)
                    return await self.async_step_ecas_confirm()
        return self.async_show_form(
            step_id=STEP_ECAS,
            errors=errors,
            description_placeholders=placeholders,
            data_schema=vol.Schema(
                {
                    vol.Optional(FIELD_UPLOAD): sel.FileSelector(
                        sel.FileSelectorConfig(accept=".db,.sqlite,.sqlite3")
                    ),
                    vol.Optional(ATTR_PATH): _TEXT,
                }
            ),
        )

    async def async_step_ecas_confirm(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """ECAS-Import, Schritt 2: Probelauf anzeigen, nach Bestätigung importieren."""
        if user_input is not None:
            report = await async_import_ecas(
                self.hass, dry_run=False, meters=self._ecas_meters
            )
            created = len(report["meters"]) - len(report["skipped_existing"])
            # Der Import legt eigene Einträge an; dieser Dialog endet ohne Eintrag
            return self.async_abort(
                reason="ecas_imported",
                description_placeholders={
                    "created": str(created),
                    "skipped": ", ".join(report["skipped_existing"]) or "–",
                },
            )
        return self.async_show_form(
            step_id="ecas_confirm",
            data_schema=vol.Schema({}),
            description_placeholders={"report": self._ecas_report},
        )

    async def async_step_import(self, data: dict) -> ConfigFlowResult:
        """Programmgesteuerte Anlage, genutzt vom ECAS-Import (ecas_setup.py)."""
        return self.async_create_entry(
            title=data[CONF_NAME], data=_normalize(dict(data))
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Optionsdialog („Konfigurieren“) für einen bestehenden Zähler."""
        return UnsmartOptionsFlow()


# --- Optionsdialog -----------------------------------------------------------
class UnsmartOptionsFlow(OptionsFlow):
    """Zähler bearbeiten, Zählerwechsel erfassen, mit Smart Meter zusammenführen.

    Erreichbar über Einstellungen → Geräte & Dienste → Unsmart Meters →
    Zahnrad am jeweiligen Zähler. Die Zählerart lässt sich nicht ändern.
    """

    def __init__(self) -> None:
        super().__init__()
        self._merge_plan: MergePlan | None = None  # Ergebnis des Probelaufs
        self._merge_choices: dict[str, Any] = {}  # Häkchen aus dem Formular

    @property
    def _current(self) -> dict:
        """Aktuelle Konfiguration (data + options)."""
        return {**self.config_entry.data, **self.config_entry.options}

    def _save(self, user_input: dict) -> ConfigFlowResult:
        """Formular speichern. Löst über den Update-Listener ein Neuladen aus."""
        self.hass.config_entries.async_update_entry(
            self.config_entry, title=user_input[CONF_NAME]
        )
        # Interne Vermerke (z. B. Zusammenführung) stehen nicht im Formular und
        # würden sonst beim Speichern verloren gehen
        internal = {
            k: v for k, v in self.config_entry.options.items() if k in INTERNAL_OPTIONS
        }
        return self.async_create_entry(data={**internal, **_normalize(user_input)})

    async def async_step_init(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Einstieg: Menü bei physischen, Formular bei virtuellen Zählern."""
        if self._current.get(CONF_KIND) == KIND_PHYSICAL:
            return self.async_show_menu(
                step_id="init",
                menu_options=[STEP_EDIT_PHYSICAL, STEP_REPLACE, STEP_MERGE],
            )
        return await self.async_step_virtual()

    # ----- Bearbeiten -----
    async def async_step_physical(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Physischen Zähler bearbeiten (Stammdaten, Hierarchie)."""
        if user_input is not None:
            return self._save(user_input)
        return self.async_show_form(
            step_id=STEP_EDIT_PHYSICAL,
            data_schema=_physical_schema(
                self.hass, self._current, self.config_entry.entry_id, with_initial=False
            ),
        )

    async def async_step_virtual(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Virtuellen Zähler bearbeiten (Formel, Variablen, Hierarchie)."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate_virtual(user_input)
            if not errors:
                return self._save(user_input)
        return self.async_show_form(
            step_id=STEP_EDIT_VIRTUAL,
            errors=errors,
            data_schema=_virtual_schema(
                self.hass, user_input or self._current, self.config_entry.entry_id
            ),
            description_placeholders={
                "meters": _meter_catalog(self.hass, self.config_entry.entry_id)
            },
        )

    # ----- Zählerwechsel -----
    async def async_step_replace(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Zählerwechsel erfassen, auch rückwirkend (siehe ReadingLog.replace_meter)."""
        manager = self.config_entry.runtime_data
        errors: dict[str, str] = {}
        placeholders = {"last": self._last_reading_text(), "error": ""}
        if user_input is not None:
            ts = dt_util.parse_datetime(user_input[ATTR_TIMESTAMP])
            if ts is not None and ts.tzinfo is None:
                ts = ts.replace(tzinfo=dt_util.get_default_time_zone())
            if ts is None:
                errors[ATTR_TIMESTAMP] = "invalid_datetime"
            elif ts > dt_util.now():
                errors[ATTR_TIMESTAMP] = "future_datetime"
            else:
                try:
                    moved = await manager.async_replace(
                        ts,
                        float(user_input[ATTR_OLD_FINAL]),
                        float(user_input[ATTR_NEW_INITIAL]),
                        user_input.get(ATTR_NOTE, ""),
                    )
                except ReadingError as err:
                    errors["base"] = "replace_failed"
                    placeholders["error"] = str(err)
                else:
                    if moved:
                        self._notify_reassigned(ts, moved)
                    options = dict(self.config_entry.options)
                    if number := (user_input.get(ATTR_NEW_NUMBER) or "").strip():
                        options[CONF_METER_NUMBER] = number
                    return self.async_create_entry(data=options)
        return self.async_show_form(
            step_id=STEP_REPLACE,
            data_schema=self._replace_schema(user_input),
            errors=errors,
            description_placeholders=placeholders,
        )

    def _replace_schema(self, user_input: dict | None) -> vol.Schema:
        """Formular Zählerwechsel; nach einem Fehler bleiben die Eingaben erhalten."""
        last = self.config_entry.runtime_data.log.last
        previous = user_input or {}
        defaults = {
            ATTR_TIMESTAMP: dt_util.now().strftime("%Y-%m-%d %H:%M:%S"),
            ATTR_OLD_FINAL: last.raw if last else 0,  # Endstand alt ≈ letzte Ablesung
            ATTR_NEW_INITIAL: 0,
            ATTR_NEW_NUMBER: self._current.get(CONF_METER_NUMBER, ""),
            ATTR_NOTE: "Zählerwechsel",
        }

        def value(key: str):
            """Zuletzt eingegebener Wert, sonst der Standardwert."""
            return previous.get(key, defaults[key])

        return vol.Schema(
            {
                vol.Required(
                    ATTR_TIMESTAMP, default=value(ATTR_TIMESTAMP)
                ): sel.DateTimeSelector(),
                vol.Required(ATTR_OLD_FINAL, default=value(ATTR_OLD_FINAL)): _NUMBER,
                vol.Required(
                    ATTR_NEW_INITIAL, default=value(ATTR_NEW_INITIAL)
                ): _NUMBER,
                vol.Optional(ATTR_NEW_NUMBER, default=value(ATTR_NEW_NUMBER)): _TEXT,
                vol.Optional(ATTR_NOTE, default=value(ATTR_NOTE)): _TEXT,
            }
        )

    def _last_reading_text(self) -> str:
        """„1032 m³ am 04.10.2025 10:31“ – Orientierung im Wechsel-Dialog."""
        manager = self.config_entry.runtime_data
        last = manager.log.last
        if last is None:
            return "–"
        return (
            f"{last.raw:g} {manager.unit} am {dt_util.as_local(last.ts):%d.%m.%Y %H:%M}"
        )

    def _notify_reassigned(self, ts: datetime, moved: int) -> None:
        """Hinweis, wenn ein rückwirkender Wechsel spätere Ablesungen umgedeutet hat."""
        persistent_notification.async_create(
            self.hass,
            f"Zählerwechsel bei **{self.config_entry.title}** zum "
            f"{dt_util.as_local(ts):%d.%m.%Y %H:%M} erfasst. {moved} spätere "
            "Ablesung(en) wurden dem neuen Zähler zugeordnet.",
            title="Unsmart Meters",
        )

    # ----- Zusammenführen mit Smart Meter -----
    async def async_step_merge(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Zusammenführen, Schritt 1: Smart Meter wählen, Probelauf berechnen."""
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None:
            try:
                self._merge_plan = await async_plan_merge(
                    self.hass,
                    self.config_entry.runtime_data,
                    user_input[ATTR_SMART_ENTITY],
                )
            except ServiceValidationError as err:
                errors["base"] = "merge_failed"
                placeholders["error"] = str(err)
            else:
                self._merge_choices = user_input
                return await self.async_step_merge_confirm()
        schema = vol.Schema(
            {
                vol.Required(ATTR_SMART_ENTITY): sel.EntitySelector(
                    sel.EntitySelectorConfig(domain="sensor")
                ),
                vol.Required(ATTR_REWIRE_VIRTUAL, default=True): _BOOL,
                vol.Required(ATTR_UPDATE_ENERGY, default=True): _BOOL,
                vol.Required(ATTR_DISABLE, default=True): _BOOL,
            }
        )
        if user_input:  # nach einem Fehler die Auswahl beibehalten
            schema = self.add_suggested_values_to_schema(schema, user_input)
        return self.async_show_form(
            step_id=STEP_MERGE,
            data_schema=schema,
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_merge_confirm(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Zusammenführen, Schritt 2: Vorschau anzeigen, nach Bestätigung ausführen."""
        plan, choices = self._merge_plan, self._merge_choices
        if user_input is not None:
            await async_apply_merge(
                self.hass,
                self.config_entry.runtime_data,
                plan,
                rewire_virtual=choices[ATTR_REWIRE_VIRTUAL],
                update_energy=choices[ATTR_UPDATE_ENERGY],
                disable=choices[ATTR_DISABLE],
            )
            return self.async_abort(
                reason="merged",
                description_placeholders={"smart": plan.smart_entity_id},
            )
        return self.async_show_form(
            step_id="merge_confirm",
            data_schema=vol.Schema({}),
            description_placeholders={"report": _merge_preview(plan, choices)},
        )


def _merge_preview(plan: MergePlan, choices: dict[str, Any]) -> str:
    """Vorschau der Zusammenführung als Markdown-Liste."""
    report = plan.report()
    smart, since = report["smart_entity_id"], report["cutover"]
    rows, start, unit = report["rows"], report["history_from"], report["unit"]
    lines = [
        f"- Smart Meter: **{smart}**, misst seit {since}",
        f"- Nachgetragen werden {rows} Tageswerte ab {start} ({unit})",
    ]
    if report["gap_days"] >= 1:
        lines.append(
            f"- ⚠ Zwischen letzter manueller Ablesung und Smart-Meter-Start liegen "
            f"{report['gap_days']} Tage; dieser Verbrauch fehlt im Verlauf"
        )
    if report["virtual_meters"]:
        action = (
            "werden umgestellt"
            if choices[ATTR_REWIRE_VIRTUAL]
            else "bleiben unverändert"
        )
        lines.append(
            f"- Virtuelle Zähler: {', '.join(report['virtual_meters'])} → {action}"
        )
    if report["energy_dashboard_references"]:
        action = (
            "werden umgestellt"
            if choices[ATTR_UPDATE_ENERGY]
            else "bleiben unverändert"
        )
        lines.append(
            f"- Energie-Dashboard: {report['energy_dashboard_references']} "
            f"Verweis(e) {action}"
        )
    lines.append(
        "- Manueller Zähler wird danach "
        + ("deaktiviert" if choices[ATTR_DISABLE] else "nicht deaktiviert")
    )
    return "\n".join(lines)
