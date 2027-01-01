# Unsmart Meters

**Manually read meters for Home Assistant** – water meters, gas, heat and oil meters, old Ferraris electricity meters: everything without an interface. Unsmart Meters puts them on equal footing with your "smart" meters: meter reading sensors, consumption figures, sub-meters, formula-based virtual meters and a retroactive history in the Energy dashboard.

The feature set follows the Android app ECAS; an existing ECAS database can be imported completely.

> Requires Home Assistant 2024.11 or newer. Tested with Home Assistant 2026.12 (Docker).

## Release notes

### 0.6.5
- ECAS import: a meter whose readings fail to load is now removed again. Previously it stayed behind although the error said nothing was imported, and a second attempt skipped it as "existing". Thanks to [@frenck](https://github.com/frenck) for spotting this.
- README translated to English, release notes added.

### 0.6.4
- Code quality: formatted with ruff, long functions split up, missing docstrings added. No functional changes.

### 0.6.3
- The actions `import_ecas` and `merge_into_smart` are now admin-only (`async_register_admin_service`). Recording, deleting and importing readings stays available to all users. Thanks to [@frenck](https://github.com/frenck) for the review.

### 0.6.2
- Manifest keys sorted as required by hassfest.

### 0.6.1
- First public release: physical and virtual meters, hierarchy, meter replacement (also retroactive), ECAS import with dry run and file upload, merging a manual meter into a smart meter, long-term statistics for the Energy dashboard.

---

## Contents

- [Features](#features)
- [Installation](#installation)
- [Creating meters](#creating-meters)
- [Recording readings](#recording-readings)
- [Meter replacement](#meter-replacement)
- [Switching to a smart meter](#switching-to-a-smart-meter)
- [Virtual meters and sub-meters](#virtual-meters-and-sub-meters)
- [Energy dashboard](#energy-dashboard)
- [Migrating from ECAS](#migrating-from-ecas)
- [Actions](#actions)
- [Entities](#entities)
- [Data storage and backup](#data-storage-and-backup)
- [Development](#development)
- [Acknowledgements](#acknowledgements)
- [License](#license)

---

## Features

| Area | Scope |
|---|---|
| Meter types | Water, gas, electricity, heat, heating oil, other – free choice of unit (default per medium) |
| Master data | Name, meter number, location/area, decimals, parent meter |
| Recording | Input field on the dashboard, action (also backdated, with note), CSV import |
| Plausibility | Decreasing readings are rejected (can be disabled per meter), also when inserting between two existing readings |
| Meter replacement | In the dialog or by action, also retroactive; the running total and the statistics continue without a jump |
| Virtual meters | Formula over any numeric entities, e.g. `main - garden`, `10.8515 * gas` – smart meters are allowed as sources too |
| Hierarchy | Sub-meters are shown below their main meter in the device view |
| Evaluation | Consumption since the previous reading, daily average overall / 30 / 365 days |
| History | Retroactive long-term statistics per meter, directly usable in the Energy dashboard |
| Migration | Import of an ECAS database including meter replacements and virtual meters, with dry run |
| Switch to smart meter | Transfer the manual history to a smart meter added later, rewire virtual meters and the Energy dashboard, disable the manual meter |

## Installation

### Via HACS

Search for **Unsmart Meters** in HACS, install it and restart Home Assistant.

### Manually (e.g. Docker)

Copy the folder `custom_components/unsmart_meters` into the `custom_components/` directory of your Home Assistant configuration and restart Home Assistant:

```bash
cp -r custom_components/unsmart_meters /path/to/ha-config/custom_components/
docker restart homeassistant
```

## Creating meters

**Settings → Devices & services → Add integration → Unsmart Meters**. Each meter gets its own entry (one device). You can choose:

- **Physical meter (manual readings)** – read manually
- **Virtual meter (formula)** – calculated from other meters
- **Import from ECAS database** – see [Migrating from ECAS](#migrating-from-ecas)

An optional initial reading is stored as the first reading.

### Editing a meter: hierarchy and formulas

**Settings → Devices & services → Unsmart Meters → cog (or ⋮ → "Configure") on the meter**

- **Physical meter:** name, medium, unit, meter number, location and **parent meter** (hierarchy)
- **Virtual meter:** additionally **variables** and **formula**. The dialog lists all existing meters as ready-to-copy lines such as `water_main=sensor.water_main`

Only the meter type (physical/virtual) cannot be changed later. The hierarchy is visible
- on the device page of the sub-meter as "connected via <main meter>",
- in the attributes `parent` and `sub_meters` of the meter reading sensor.

## Recording readings

**On the dashboard:** every physical meter has an input field *New reading*. It shows the last reading; a new value is stored with the current time.

**By action** – e.g. from a script or automation, also backdated:

```yaml
action: unsmart_meters.record_reading
data:
  entity_id: sensor.water_main
  value: 1234.567
  timestamp: "2026-12-01 08:00:00"   # optional, default: now
  note: Annual reading utility        # optional
```

Times without a time zone are interpreted in Home Assistant's time zone.

Values lower than the previous reading are rejected – in the input field as well. A meter replacement is therefore never detected "by accident" but always recorded explicitly (see next section).

## Meter replacement

### In the dialog

**Settings → Devices & services → Unsmart Meters → cog on the meter → "Record meter replacement"**

| Field | Content |
|---|---|
| Time of replacement | Pre-filled with "now"; may lie in the past, not in the future |
| Final reading old meter | Pre-filled with the last reading |
| Initial reading new meter | Usually 0 |
| Meter number new meter | Replaces the meter number in the master data |
| Note | e.g. "Scheduled replacement by utility" |

The dialog shows the last reading for orientation.

### What happens

- Two readings are stored: the final reading of the old meter at the time of replacement and the initial reading of the new meter one second later.
- The meter reading sensor continues without a jump, as do the statistics in the Energy dashboard and all virtual meters using this meter.
- Afterwards simply enter what the new meter shows. The *New reading* field shows the raw value of the new meter.

### Recording retroactively

If the time of replacement lies before readings that were already recorded, **all readings after that time are assigned to the new meter**. Home Assistant reports in a notification how many readings were affected.

If the result is inconsistent – e.g. the old final reading is lower than an earlier reading, or a later reading clearly still belongs to the old meter – nothing is changed and the dialog names the conflicting values.

Example: replacement on 1 November forgotten, reading on 26 November with the value of the new meter. Record the replacement on 1 November with the old final and new initial reading – the reading of 26 November is automatically treated as a value of the new meter.

### Undoing a replacement

Calling `unsmart_meters.delete_reading` with the time of one of the two replacement readings removes the whole replacement; later readings belong to the old meter again. This is only possible if the series stays consistent afterwards.

### By action

```yaml
action: unsmart_meters.replace_meter
data:
  entity_id: sensor.gas
  old_final_reading: 10234.5
  new_initial_reading: 0.0
  timestamp: "2026-11-01 10:00:00"   # optional, default: now
  new_meter_number: "5155652"        # optional
  note: Scheduled replacement        # optional
```

## Switching to a smart meter

If a manually read meter becomes smart later – e.g. through an optical reading head or a new meter with an interface – both can be merged. Afterwards the smart meter entity has the **complete history** and the manual meter is retired.

### Procedure

**Settings → Devices & services → Unsmart Meters → cog on the manual meter → "Merge into smart meter"**

1. Select the smart meter's reading sensor and choose what else should happen:
   - **Rewire virtual meters:** they calculate with the smart meter from now on. The formula is adjusted so that the values continue without a jump, e.g. `main` → `(main / 1000 + 1854.2975)`
   - **Update Energy dashboard:** the statistics of the manual meter are replaced by those of the smart meter everywhere
   - **Disable manual meter afterwards:** the readings stay stored, the meter can be re-enabled at any time
2. The preview shows the cut-over time, the number of values to be added, unit conversion, affected virtual meters and dashboard references.
3. Run it with **Submit**.

**Create a Home Assistant backup first.** Added statistics values cannot be removed individually.

### What exactly happens

- The **cut-over time** is the first hour recorded by the smart meter itself.
- All manual readings **before** it are added as long-term statistics of the smart meter entity, one value per day. The sum is calculated so that it joins the smart meter's values seamlessly at the cut-over time; the state contains the real historic meter readings.
- **Existing smart meter values are never changed.** Manual readings after the cut-over time are ignored.
- Units are converted: m³ ↔ L and Wh ↔ kWh ↔ MWh.
- The merge is noted on the manual meter (attribute `merged_into`). A second run is refused because it would treat the added history as real smart meter data.

### Requirements and limits

- The smart meter sensor needs a `state_class` (`total` or `total_increasing`) and must have recorded at least one full hour.
- Consumption between the last manual reading and the start of the smart meter is unknown and missing in the history; the preview warns if this gap is longer than one day. Ideally take one more manual reading shortly before installing the smart meter.
- The retroactive history of **rewired virtual meters** is kept up to the time of rewiring but not continued afterwards, because the smart meter delivers no Unsmart Meters readings. From then on Home Assistant records the statistics of the virtual sensor itself.

### By action (admins only)

```yaml
action: unsmart_meters.merge_into_smart
data:
  entity_id: sensor.water_main          # manual meter
  smart_entity_id: sensor.water_meter   # smart meter
  dry_run: true                         # preview only; false = execute
  rewire_virtual: true
  update_energy: true
  disable: true
```

## Virtual meters and sub-meters

A virtual meter consists of **variables** (one `name=entity_id` per line) and a **formula**:

```
main=sensor.water_main
garden=sensor.water_garden
```
Formula: `main - garden`

Allowed are numbers, `+ - * / ** %`, parentheses and `min`, `max`, `abs`, `round`. The formula is evaluated safely, no Python code is executed. If a source is unavailable, the virtual meter is reported as unavailable too; the reason is in the attribute `error`.

For **sub-meters**, select the *parent meter* when creating them. Typical structure:

```
Water main (physical)
├── Water garden (physical, sub-meter)
└── Water house = main - garden (virtual)
```

## Energy dashboard

Every meter additionally creates a long-term statistic **"<name> (readings)"** (ID `unsmart_meters:<entry_id>`). It contains the entire history, including backdated and imported readings. Consumption between two readings is distributed linearly over the days; one value per day is written.

In the Energy dashboard (*Settings → Dashboards → Energy*) select exactly this statistic for water, gas or electricity – not the meter reading sensor, whose statistics only start with the installation.

Virtual meters get a retroactive history as well, provided all their variables point to Unsmart Meters meters.

## Migrating from ECAS

1. Export the database in ECAS (`*.db`).
2. **Add integration → Unsmart Meters → Import from ECAS database**.
3. Upload the file directly in the dialog. Alternatively copy it into the configuration directory and enter the file name there. Home Assistant deletes uploaded files automatically after reading.
4. The dry run shows all meters with readings, replacements, formulas and anomalies. **Submit** imports them.

Alternatively as an action (admins only, once at least one meter exists):

```yaml
action: unsmart_meters.import_ecas
data:
  path: ecas-export.db
  dry_run: true   # report only; false = import
```

How ECAS data is translated:

| ECAS | Unsmart Meters |
|---|---|
| Meter without `vmsetup` | Physical meter; meter number taken from the comment (`"2 - 347125"` → `347125`) |
| Reading with `first = 1` | Meter replacement, running total continues |
| Decreasing reading without marker | Comment mentions replacement/installation/removal → meter replacement; next value back at the old level → outlier, skipped; otherwise → meter replacement, **flagged for review** in the report |
| Virtual meter (`vmsetup` = `id\|factor\|…`) | Formula with the same factors. ECAS calculates with the consumption since the first reading; the formula therefore contains a constant so the values stay identical |
| Costs, tariffs, colours | Not imported |

Meters whose name already exists are skipped. If the import fails, all meters created so far are removed again – no partial import is left behind.

## Actions

| Action | Purpose |
|---|---|
| `unsmart_meters.record_reading` | Record a reading (optionally backdated, with note) |
| `unsmart_meters.delete_reading` | Delete the reading at an exact time; for a replacement reading the whole replacement is removed |
| `unsmart_meters.replace_meter` | Record a meter replacement (also retroactive), optionally with a new meter number |
| `unsmart_meters.import_readings` | Import readings from CSV text; date/reading/note columns are detected, as are German numbers like `1.234,5` |
| `unsmart_meters.import_ecas` | Import an ECAS database (with dry run) – **admins only** |
| `unsmart_meters.merge_into_smart` | Merge a manual meter into a smart meter (with dry run) – **admins only** |

All actions except `import_ecas` target the meter reading sensor of a physical meter.

`import_ecas` and `merge_into_smart` are restricted to administrators because they read files, create config entries, or change another integration's statistics and the Energy dashboard.

## Entities

Per physical meter:

| Entity | Description |
|---|---|
| `sensor.<name>` | Meter reading (running total, `total_increasing`); attributes include meter number, raw value, last note, last 10 readings |
| `sensor.<name>_last_reading` | Time of the last reading |
| `sensor.<name>_consumption_since_previous_reading` | Consumption between the last two readings |
| `sensor.<name>_daily_average_*` | Daily average overall / 30 / 365 days (diagnostic) |
| `number.<name>_new_reading` | Input field for a new reading |

Per virtual meter: `sensor.<name>` with the attributes `formula`, `variables`, `parent` and `error`.

Entity IDs are derived from the names in your Home Assistant language, so they may differ from the examples above.

The integration icon lives in `custom_components/unsmart_meters/brand/` and is shown automatically from Home Assistant 2026.3 on. The HACS panel may not yet show icons of custom integrations; this is a HACS limitation, not one of the integration.

## Data storage and backup

Readings are stored in `.storage/unsmart_meters.<entry_id>` in the configuration directory and are therefore part of every Home Assistant backup. Deleting a meter also removes its readings and its long-term statistics.

## Development

```
custom_components/unsmart_meters/
├── readings.py      readings, meter replacement, interpolation (testable without HA)
├── formula.py       safe formula evaluator (testable without HA)
├── csv_import.py    CSV parser (testable without HA)
├── ecas_import.py   reading the ECAS database (pure logic, without HA)
├── ecas_setup.py    creating the imported meters in Home Assistant
├── manager.py       storage and logic per meter
├── statistics.py    long-term statistics for the Energy dashboard
├── merge.py         merging into a smart meter
├── sensor.py / number.py / entity.py
├── config_flow.py   setup and options dialogs
└── translations/    de, en
tests/               pytest, synthetic test data only
```

Source code comments are in German.

Run the tests:

```bash
pip install pytest
pytest tests
```

Formatting and linting with [ruff](https://docs.astral.sh/ruff/) (settings in `pyproject.toml`, following Home Assistant Core: 88 characters per line, docstrings, limited complexity):

```bash
pip install ruff
ruff format .
ruff check .
```

On GitHub the workflow `.github/workflows/validate.yml` additionally runs *hassfest* and the HACS validation on every push.

Personal data such as real ECAS exports does not belong in the repository; `*.db` is excluded in `.gitignore`.

## Acknowledgements

Many thanks to [@frenck](https://github.com/frenck) for the careful review during the HACS submission, in particular the hints to restrict the powerful actions to administrators and to clean up reliably after a failed ECAS import.

## License

MIT – see [LICENSE](LICENSE).
