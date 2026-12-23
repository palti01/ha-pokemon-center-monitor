# Xenia Bridge

Verbindet die Mahlkönig Xenia über ihre lokale Web-API mit Home Assistant. Kein Cloud-Zugang, keine YAML-Konfiguration.

Nach dem Start legt die App per MQTT-Discovery das Gerät **Xenia** an:

| Entität | Inhalt |
|---|---|
| `switch.xenia` | Maschine ein/aus |
| `switch.xenia_dampfboiler` | Dampfboiler ein/aus |
| `sensor.xenia_betriebszustand` | Aus / An / Eco / Bezug |
| `sensor.xenia_brew_boiler` | Brühboiler-Temperatur |
| `sensor.xenia_brew_group` | Brühgruppen-Temperatur |
| `sensor.xenia_steam_pressure` | Dampfboiler-Druck |
| `sensor.xenia_last_shot` | Endzeit des letzten abgeschlossenen Bezugs, ein Eintrag je Bezug |
| `sensor.xenia_last_shot_at` | Zeitpunkt des letzten Bezugs |
| `sensor.xenia_last_shot_volume` | Wassermenge laut Durchflussmesser (nicht das Gewicht in der Tasse) |
| `sensor.xenia_extractions` | Bezugszähler der Maschine |
| `sensor.xenia_set_*` | Sollwerte Brühboiler, Brühgruppe, Dampfdruck (nur gelesen) |

Voraussetzung: Mosquitto-App und MQTT-Integration laufen. Die Zugangsdaten holt sich die App selbst.

Optionen: `host` (IP der Xenia, Standard 192.168.178.84), `poll_interval_s` (Abfrageintervall, Standard 5 s). Während eines Bezugs fragt die App jede Sekunde ab. Läufe unter 10 s gelten als Spülung und werden nicht gespeichert.
