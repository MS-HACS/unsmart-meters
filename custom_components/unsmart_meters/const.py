"""Konstanten für Unsmart Meters.

Alle Schlüssel, die in Konfiguration, Diensten und Dialogen vorkommen, stehen
hier zentral. So ist an einer Stelle ersichtlich, welche Daten ein Zähler
speichert, und Tippfehler in Zeichenketten fallen beim Import auf.
"""

DOMAIN = "unsmart_meters"
STORAGE_VERSION = 1

# --- Zählerarten -------------------------------------------------------------
CONF_KIND = "kind"
KIND_PHYSICAL = "physical"  # echter Zähler, wird manuell abgelesen
KIND_VIRTUAL = "virtual"  # wird per Formel aus anderen Zählern berechnet

# --- Konfiguration eines Zählers (Config Entry data/options) -----------------
CONF_NAME = "name"
CONF_MEDIUM = "medium"
CONF_UNIT = "unit"  # leer = Standard-Einheit des Mediums
CONF_METER_NUMBER = "meter_number"
CONF_LOCATION = "location"
CONF_PARENT = "parent"  # entry_id des übergeordneten Zählers, "" = keiner
CONF_INITIAL = "initial_reading"  # nur beim Anlegen
CONF_DECIMALS = "decimals"
CONF_ALLOW_DECREASE = "allow_decrease"
CONF_FORMULA = "formula"  # nur virtuell
CONF_VARIABLES = "variables"  # nur virtuell, je Zeile "name=entity_id"

# Interne Vermerke nach dem Zusammenführen mit einem Smart Meter. Sie werden
# nicht im Dialog angezeigt, müssen beim Bearbeiten aber erhalten bleiben.
CONF_MERGED_INTO = "merged_into"  # entity_id des Smart Meters
CONF_MERGED_AT = "merged_at"  # Zeitpunkt der Zusammenführung (Text)
CONF_MERGE_CUTOVER = "merge_cutover"  # Übergabezeitpunkt (ISO)
INTERNAL_OPTIONS = (CONF_MERGED_INTO, CONF_MERGED_AT, CONF_MERGE_CUTOVER)

DEFAULT_DECIMALS = 3

# Medium -> (Standard-Einheit, passende HA-device_class)
MEDIUMS: dict[str, tuple[str, str | None]] = {
    "water": ("m³", "water"),
    "gas": ("m³", "gas"),
    "electricity": ("kWh", "energy"),
    "heat": ("kWh", "energy"),
    "oil": ("L", "volume_storage"),
    "other": ("", None),
}

# --- Dienste (Aktionen) ------------------------------------------------------
SERVICE_RECORD = "record_reading"
SERVICE_DELETE = "delete_reading"
SERVICE_IMPORT = "import_readings"
SERVICE_REPLACE = "replace_meter"
SERVICE_IMPORT_ECAS = "import_ecas"
SERVICE_MERGE = "merge_into_smart"

# Felder der Dienste
ATTR_VALUE = "value"
ATTR_TIMESTAMP = "timestamp"
ATTR_NOTE = "note"
ATTR_CSV = "csv"
ATTR_DELIMITER = "delimiter"
ATTR_DATE_FORMAT = "date_format"
ATTR_OLD_FINAL = "old_final_reading"
ATTR_NEW_INITIAL = "new_initial_reading"
ATTR_NEW_NUMBER = "new_meter_number"
ATTR_PATH = "path"
ATTR_DRY_RUN = "dry_run"
ATTR_SMART_ENTITY = "smart_entity_id"
ATTR_REWIRE_VIRTUAL = "rewire_virtual"
ATTR_UPDATE_ENERGY = "update_energy"
ATTR_DISABLE = "disable"

# --- Dialog-Schritte und -Felder ---------------------------------------------
STEP_ECAS = "ecas"
STEP_EDIT_PHYSICAL = KIND_PHYSICAL
STEP_EDIT_VIRTUAL = KIND_VIRTUAL
STEP_REPLACE = "replace"
STEP_MERGE = "merge"
FIELD_UPLOAD = "file"  # Datei-Upload im ECAS-Dialog

# --- Sonstiges ---------------------------------------------------------------
# Dispatcher-Signal je Zähler: SIGNAL_UPDATED.format(entry_id). Wird gesendet,
# wenn sich Ablesungen oder die Hierarchie geändert haben.
SIGNAL_UPDATED = f"{DOMAIN}_updated_{{}}"

# Unique-ID-Suffixe der Hauptsensoren (unique_id = f"{entry_id}_{suffix}")
UID_READING = "reading"
UID_VIRTUAL = "virtual"
