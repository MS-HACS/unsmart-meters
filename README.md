# Unsmart Meters

**Manuell abgelesene Zähler für Home Assistant** – Wasseruhren, Gas-, Wärme-, Öl- und alte Ferraris-Stromzähler, also alles, was keine Schnittstelle hat. Unsmart Meters stellt sie gleichberechtigt neben die „smarten“ Zähler: mit Zählerstand-Sensoren, Verbrauchskennzahlen, Unterzählern, formelbasierten virtuellen Zählern und rückwirkendem Verlauf im Energie-Dashboard.

Funktional orientiert sich die Integration an der Android-App ECAS; eine vorhandene ECAS-Datenbank lässt sich vollständig übernehmen.

> Status: 0.6.4, getestet mit Home Assistant 2026.12 (Docker). Benötigt mindestens Home Assistant 2024.11.

---

## Inhalt

- [Funktionen](#funktionen)
- [Installation](#installation)
- [Zähler anlegen](#zähler-anlegen)
- [Ablesungen erfassen](#ablesungen-erfassen)
- [Zählerwechsel](#zählerwechsel)
- [Wechsel auf einen Smart Meter](#wechsel-auf-einen-smart-meter)
- [Virtuelle Zähler und Unterzähler](#virtuelle-zähler-und-unterzähler)
- [Energie-Dashboard](#energie-dashboard)
- [Umstieg von ECAS](#umstieg-von-ecas)
- [Aktionen (Dienste)](#aktionen-dienste)
- [Entitäten](#entitäten)
- [Datenhaltung und Backup](#datenhaltung-und-backup)
- [Entwicklung](#entwicklung)
- [Lizenz](#lizenz)

---

## Funktionen

| Bereich | Umfang |
|---|---|
| Zählerarten | Wasser, Gas, Strom, Wärme, Heizöl, Sonstiges – Einheit frei wählbar (Standard je Medium) |
| Stammdaten | Name, Zählernummer, Standort/Bereich, Nachkommastellen, übergeordneter Zähler |
| Erfassung | Eingabefeld im Dashboard, Aktion (auch rückdatiert, mit Notiz), CSV-Import |
| Plausibilität | Sinkende Stände werden abgewiesen (pro Zähler abschaltbar), auch beim Nachtragen zwischen zwei Ablesungen |
| Zählerwechsel | im Dialog oder per Aktion, auch rückwirkend; der fortlaufende Gesamtstand und die Statistik laufen ohne Sprung weiter |
| Virtuelle Zähler | Formel über beliebige numerische Entitäten, z. B. `haupt - garten`, `10.8515 * gas` – auch smarte Zähler sind als Quelle erlaubt |
| Hierarchie | Unterzähler hängen in der Geräteansicht unter ihrem Hauptzähler |
| Auswertung | Verbrauch seit vorheriger Ablesung, Tagesdurchschnitt gesamt / 30 / 365 Tage |
| Verlauf | Rückwirkende Langzeitstatistik pro Zähler, direkt im Energie-Dashboard nutzbar |
| Migration | Import einer ECAS-Datenbank inkl. Zählerwechseln und virtuellen Zählern, mit Probelauf |
| Smart-Meter-Wechsel | manuellen Verlauf in einen später integrierten Smart Meter übernehmen, virtuelle Zähler und Energie-Dashboard umstellen, manuellen Zähler stilllegen |

## Installation

### Über HACS

1. HACS → Integrationen → Menü (⋮) → **Benutzerdefinierte Repositories**
2. URL `https://github.com/MS-HACS/unsmart-meters` eintragen, Typ **Integration**
3. „Unsmart Meters“ installieren und Home Assistant neu starten

### Manuell (z. B. Docker)

Den Ordner `custom_components/unsmart_meters` in das Verzeichnis `custom_components/` der Home-Assistant-Konfiguration kopieren und Home Assistant neu starten:

```bash
cp -r custom_components/unsmart_meters /pfad/zur/ha-config/custom_components/
docker restart homeassistant
```

## Zähler anlegen

**Einstellungen → Geräte & Dienste → Integration hinzufügen → Unsmart Meters**. Pro Zähler wird ein eigener Eintrag (ein Gerät) angelegt. Zur Auswahl stehen:

- **Physischer Zähler** – wird manuell abgelesen
- **Virtueller Zähler** – wird per Formel aus anderen Zählern berechnet
- **Aus ECAS-Datenbank importieren** – siehe [Umstieg von ECAS](#umstieg-von-ecas)

Ein optionaler Anfangsstand wird beim Anlegen als erste Ablesung gespeichert.

### Zähler bearbeiten: Hierarchie und Formeln

Jeder Zähler ist ein eigener Eintrag der Integration. Bearbeitet wird er hier:

**Einstellungen → Geräte & Dienste → Unsmart Meters → Zahnrad (bzw. ⋮ → „Konfigurieren“) am gewünschten Zähler**

- **Physischer Zähler:** Name, Medium, Einheit, Zählernummer, Standort und **übergeordneter Zähler** (Hierarchie)
- **Virtueller Zähler:** zusätzlich **Variablen** und **Formel**. Der Dialog listet alle vorhandenen Zähler als kopierfertige Zeilen der Form `wasser_haupt=sensor.wasser_haupt` auf

Nur die Zählerart (physisch/virtuell) lässt sich nachträglich nicht ändern. Die Hierarchie ist sichtbar
- auf der Geräteseite des Unterzählers als „verbunden über <Hauptzähler>“,
- in den Attributen `parent` und `sub_meters` des Sensors *Zählerstand*.

## Ablesungen erfassen

**Im Dashboard:** Jeder physische Zähler hat ein Eingabefeld *Neue Ablesung*. Es zeigt den zuletzt abgelesenen Wert; ein neuer Wert wird mit dem aktuellen Zeitpunkt gespeichert.

**Per Aktion** – etwa aus einem Skript oder einer Automation, auch rückdatiert:

```yaml
action: unsmart_meters.record_reading
data:
  entity_id: sensor.wasser_haupt
  value: 1234.567
  timestamp: "2026-12-01 08:00:00"   # optional, ohne Angabe: jetzt
  note: Jahresablesung Versorger      # optional
```

Zeitangaben ohne Zeitzone gelten in der Zeitzone von Home Assistant.

Kleinere Werte als die vorherige Ablesung werden abgewiesen – auch im Eingabefeld. Ein Zählerwechsel wird deshalb nie „aus Versehen“ erkannt, sondern immer ausdrücklich erfasst (siehe nächster Abschnitt).

## Zählerwechsel

### Im Dialog

**Einstellungen → Geräte & Dienste → Unsmart Meters → Zahnrad am Zähler → „Zählerwechsel erfassen“**

| Feld | Inhalt |
|---|---|
| Zeitpunkt des Wechsels | vorbelegt mit „jetzt“; darf in der Vergangenheit liegen, nicht in der Zukunft |
| Endstand alter Zähler | vorbelegt mit der letzten Ablesung |
| Anfangsstand neuer Zähler | meist 0 |
| Zählernummer neuer Zähler | ersetzt die Zählernummer in den Stammdaten |
| Notiz | z. B. „Turnuswechsel Stadtwerke“ |

Der Dialog zeigt die letzte Ablesung zur Orientierung an.

### Was dabei passiert

- Es werden zwei Ablesungen gespeichert: Endstand alt zum Wechselzeitpunkt und Anfangsstand neu eine Sekunde später.
- Der Sensor *Zählerstand* läuft ohne Sprung weiter, ebenso die Statistik im Energie-Dashboard und alle virtuellen Zähler, die diesen Zähler verwenden.
- Danach trägst du einfach ab, was auf dem neuen Zähler steht. Das Eingabefeld *Neue Ablesung* zeigt den Rohwert des neuen Zählers.

### Rückwirkend nachtragen

Liegt der Wechselzeitpunkt vor bereits erfassten Ablesungen, werden **alle Ablesungen nach dem Wechselzeitpunkt dem neuen Zähler zugeordnet**. Home Assistant meldet in einer Benachrichtigung, wie viele Ablesungen das betraf.

Passt das Ergebnis nicht zusammen – etwa weil der Endstand alt kleiner ist als eine frühere Ablesung oder eine spätere Ablesung noch eindeutig zum alten Zähler gehört –, wird nichts geändert und der Dialog nennt die widersprüchlichen Werte.

Beispiel: Wechsel am 01.11. vergessen, Ablesung am 26.11. mit dem Wert des neuen Zählers. Wechsel zum 01.11. mit Endstand alt und Anfangsstand neu erfassen – die Ablesung vom 26.11. wird automatisch als Wert des neuen Zählers gewertet.

### Wechsel rückgängig machen

Mit der Aktion `unsmart_meters.delete_reading` und dem Zeitpunkt einer der beiden Wechsel-Ablesungen wird der ganze Wechsel entfernt; spätere Ablesungen gehören dann wieder zum alten Zähler. Das ist nur möglich, wenn die Reihe danach stimmig bleibt.

### Per Aktion

```yaml
action: unsmart_meters.replace_meter
data:
  entity_id: sensor.gas
  old_final_reading: 10234.5
  new_initial_reading: 0.0
  timestamp: "2026-11-01 10:00:00"   # optional, ohne Angabe: jetzt
  new_meter_number: "5155652"        # optional
  note: Turnuswechsel                 # optional
```

## Wechsel auf einen Smart Meter

Wird ein bisher manuell abgelesener Zähler später smart – etwa durch einen optischen Lesekopf oder einen neuen Zähler mit Schnittstelle –, lassen sich beide zusammenführen. Danach hat die Smart-Meter-Entität den **kompletten Verlauf**, und der manuelle Zähler wird stillgelegt.

### Ablauf

**Einstellungen → Geräte & Dienste → Unsmart Meters → Zahnrad am manuellen Zähler → „Mit Smart Meter zusammenführen“**

1. Den Zählerstand-Sensor des Smart Meters wählen und festlegen, was zusätzlich passieren soll:
   - **Virtuelle Zähler umstellen:** Sie rechnen künftig mit dem Smart Meter. Die Formel wird so angepasst, dass die Werte ohne Sprung weiterlaufen, z. B. `haupt` → `(haupt / 1000 + 1854.2975)`
   - **Energie-Dashboard umstellen:** Die Statistik des manuellen Zählers wird überall durch die des Smart Meters ersetzt
   - **Manuellen Zähler danach deaktivieren:** Die Ablesungen bleiben gespeichert, der Zähler lässt sich jederzeit wieder aktivieren
2. Die Vorschau zeigt Übergabezeitpunkt, Anzahl der nachgetragenen Werte, Einheitenumrechnung, betroffene virtuelle Zähler und Dashboard-Verweise.
3. Mit **Absenden** ausführen.

**Vorher ein Backup von Home Assistant erstellen.** Nachgetragene Statistikwerte lassen sich nicht einzeln zurücknehmen.

### Was genau passiert

- **Übergabezeitpunkt** ist die erste Stunde, die der Smart Meter selbst aufgezeichnet hat.
- Alle manuellen Ablesungen **davor** werden als Langzeitstatistik der Smart-Meter-Entität nachgetragen, ein Wert pro Tag. Die Summe wird so berechnet, dass sie am Übergabezeitpunkt nahtlos in die Werte des Smart Meters übergeht; der Stand enthält die echten historischen Zählerstände.
- **Vorhandene Smart-Meter-Werte werden nie verändert.** Manuelle Ablesungen nach dem Übergabezeitpunkt werden ignoriert.
- Einheiten werden umgerechnet: m³ ↔ L sowie Wh ↔ kWh ↔ MWh.
- Die Zusammenführung wird am manuellen Zähler vermerkt (Attribut `merged_into`). Ein zweiter Durchlauf wird abgelehnt, weil er den nachgetragenen Verlauf für echte Smart-Meter-Daten halten würde.

### Voraussetzungen und Grenzen

- Der Smart-Meter-Sensor braucht eine `state_class` (`total` oder `total_increasing`) und muss mindestens eine volle Stunde aufgezeichnet haben.
- Verbrauch zwischen der letzten manuellen Ablesung und dem Start des Smart Meters ist unbekannt und fehlt im Verlauf; die Vorschau warnt, wenn das mehr als einen Tag ist. Am besten kurz vor dem Einbau des Smart Meters noch einmal manuell ablesen.
- Der rückwirkende Verlauf **umgestellter virtueller Zähler** bleibt bis zum Umstellungszeitpunkt erhalten, wird danach aber nicht mehr fortgeschrieben, weil der Smart Meter keine Unsmart-Meters-Ablesungen liefert. Ab dann zeichnet Home Assistant die Statistik des virtuellen Sensors selbst auf.

### Per Aktion

```yaml
action: unsmart_meters.merge_into_smart
data:
  entity_id: sensor.wasser_haupt          # manueller Zähler
  smart_entity_id: sensor.wasserzaehler   # Smart Meter
  dry_run: true                           # nur Vorschau; false = ausführen
  rewire_virtual: true
  update_energy: true
  disable: true
```

## Virtuelle Zähler und Unterzähler

Ein virtueller Zähler besteht aus **Variablen** (je Zeile `name=entity_id`) und einer **Formel**:

```
haupt=sensor.wasser_haupt
garten=sensor.wasser_garten
```
Formel: `haupt - garten`

Erlaubt sind Zahlen, `+ - * / ** %`, Klammern sowie `min`, `max`, `abs`, `round`. Die Formel wird sicher ausgewertet, es wird kein Python-Code ausgeführt. Ist eine Quelle nicht verfügbar, wird auch der virtuelle Zähler als nicht verfügbar gemeldet; der Grund steht im Attribut `error`.

Für **Unterzähler** beim Anlegen den *übergeordneten Zähler* auswählen. Typische Struktur:

```
Wasser Haupt (physisch)
├── Wasser Garten (physisch, Unterzähler)
└── Wasser Haus = haupt - garten (virtuell)
```

## Energie-Dashboard

Jeder Zähler erzeugt zusätzlich eine Langzeitstatistik **„<Name> (Ablesungen)“** (ID `unsmart_meters:<entry_id>`). Sie enthält den gesamten Verlauf, auch nachgetragene und importierte Ablesungen. Der Verbrauch zwischen zwei Ablesungen wird linear auf die Tage verteilt; pro Tag wird ein Wert geschrieben.

Im Energie-Dashboard (*Einstellungen → Dashboards → Energie*) bei Wasser, Gas oder Strom genau diese Statistik auswählen – nicht den Sensor *Zählerstand*, denn dessen Statistik beginnt erst mit der Installation.

Virtuelle Zähler bekommen ebenfalls einen rückwirkenden Verlauf, sofern alle ihre Variablen auf Unsmart-Meters-Zähler zeigen.

## Umstieg von ECAS

1. In ECAS die Datenbank exportieren (`*.db`).
2. **Integration hinzufügen → Unsmart Meters → Aus ECAS-Datenbank importieren**.
3. Datei direkt im Dialog hochladen. Alternativ die Datei in das Konfigurationsverzeichnis kopieren und dort den Dateinamen angeben. Hochgeladene Dateien löscht Home Assistant nach dem Einlesen automatisch.
4. Der Probelauf zeigt alle Zähler mit Ablesungen, Zählerwechseln, Formeln und Auffälligkeiten. Mit **Absenden** wird importiert.

Alternativ als Aktion (sobald mindestens ein Zähler existiert):

```yaml
action: unsmart_meters.import_ecas
data:
  path: ecas-export.db
  dry_run: true   # nur Bericht; false = importieren
```

So wird übersetzt:

| ECAS | Unsmart Meters |
|---|---|
| Zähler ohne `vmsetup` | physischer Zähler; Zählernummer aus dem Kommentar (`"2 - 347125"` → `347125`) |
| Ablesung mit `first = 1` | Zählerwechsel, Gesamtstand läuft weiter |
| sinkender Stand ohne Kennzeichnung | Kommentar nennt Zählerwechsel/Einbau/Ausbau → Zählerwechsel; Folgewert wieder auf altem Niveau → Ausreißer, wird übersprungen; sonst → Zählerwechsel, im Bericht **zur Prüfung markiert** |
| virtueller Zähler (`vmsetup` = `id\|faktor\|…`) | Formel mit denselben Faktoren. ECAS rechnet mit dem Verbrauch seit der ersten Ablesung; die Formel enthält deshalb eine Konstante, damit die Werte identisch bleiben |
| Kosten, Tarife, Farben | werden nicht übernommen |

Zähler, deren Name bereits existiert, werden übersprungen. Schlägt der Import fehl, werden alle bereits angelegten Zähler wieder entfernt – es bleibt kein halber Import zurück.

## Aktionen (Dienste)

| Aktion | Zweck |
|---|---|
| `unsmart_meters.record_reading` | Ablesung erfassen (optional rückdatiert, mit Notiz) |
| `unsmart_meters.delete_reading` | Ablesung mit exaktem Zeitpunkt löschen; bei einer Wechsel-Ablesung wird der ganze Wechsel entfernt |
| `unsmart_meters.replace_meter` | Zählerwechsel erfassen (auch rückwirkend), optional neue Zählernummer |
| `unsmart_meters.import_readings` | Ablesungen aus CSV-Text importieren; Spalten Datum/Stand/Notiz werden erkannt, ebenso deutsche Zahlen wie `1.234,5` |
| `unsmart_meters.import_ecas` | ECAS-Datenbank importieren (mit Probelauf) (nur Administratoren) |
| `unsmart_meters.merge_into_smart` | manuellen Zähler mit einem Smart Meter zusammenführen (mit Probelauf) (nur Administratoren) |

Alle Aktionen außer `import_ecas` erwarten als Ziel den Sensor *Zählerstand* eines physischen Zählers.

`import_ecas` und `merge_into_smart` dürfen nur Administratoren aufrufen, weil sie Dateien lesen, Einträge anlegen bzw. fremde Statistiken und das Energie-Dashboard verändern.

## Entitäten

Pro physischem Zähler:

| Entität | Beschreibung |
|---|---|
| `sensor.<name>` | Zählerstand (fortlaufend, `total_increasing`); Attribute u. a. Zählernummer, Rohwert, letzte Notiz, letzte 10 Ablesungen |
| `sensor.<name>_last_reading` | Zeitpunkt der letzten Ablesung |
| `sensor.<name>_consumption_since_previous_reading` | Verbrauch zwischen den letzten beiden Ablesungen |
| `sensor.<name>_daily_average_*` | Tagesdurchschnitt gesamt / 30 / 365 Tage (Diagnose) |
| `number.<name>_new_reading` | Eingabefeld für eine neue Ablesung |

Pro virtuellem Zähler: `sensor.<name>` mit den Attributen `formula`, `variables`, `parent` und `error`.

Das Icon der Integration liegt in `custom_components/unsmart_meters/brand/` und wird ab Home Assistant 2026.3 automatisch angezeigt. Das HACS-Panel zeigt Icons eigener Integrationen derzeit unter Umständen noch nicht an; das liegt an HACS, nicht an der Integration.

## Datenhaltung und Backup

Ablesungen liegen in `.storage/unsmart_meters.<entry_id>` im Konfigurationsverzeichnis und sind damit in jedem Home-Assistant-Backup enthalten. Beim Löschen eines Zählers werden seine Ablesungen und seine Langzeitstatistik mit entfernt.

## Entwicklung

```
custom_components/unsmart_meters/
├── readings.py      Ablesungen, Zählerwechsel, Interpolation (ohne HA testbar)
├── formula.py       sicherer Formel-Auswerter (ohne HA testbar)
├── csv_import.py    CSV-Parser (ohne HA testbar)
├── ecas_import.py   ECAS-Datenbank lesen (reine Logik, ohne HA)
├── ecas_setup.py    ECAS-Import in Home Assistant anlegen
├── manager.py       Speicher und Logik je Zähler
├── statistics.py    Langzeitstatistik für das Energie-Dashboard
├── merge.py         Zusammenführen mit einem Smart Meter
├── sensor.py / number.py / entity.py
├── config_flow.py   Einrichtungs- und Optionsdialog
└── translations/    de, en
tests/               pytest, nur synthetische Testdaten
```

Tests ausführen:

```bash
pip install pytest
pytest tests
```

Formatierung und Stilprüfung mit [ruff](https://docs.astral.sh/ruff/) (Einstellungen in `pyproject.toml`, angelehnt an Home Assistant Core: 88 Zeichen je Zeile, Docstrings, begrenzte Komplexität):

```bash
pip install ruff
ruff format .
ruff check .
```

Auf GitHub prüft der Workflow `.github/workflows/validate.yml` bei jedem Push zusätzlich mit *hassfest* und der HACS-Validierung.

Persönliche Daten, etwa echte ECAS-Exporte, gehören nicht ins Repository; `*.db` ist in `.gitignore` ausgeschlossen.

## Lizenz

MIT – siehe [LICENSE](LICENSE).
