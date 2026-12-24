"""Xenia Bridge: bindet die Mahlkönig Xenia lokal per MQTT-Discovery in Home Assistant ein.

Die Xenia hat eine lokale Web-API (dieselbe, die ihre Weboberfläche benutzt):
  GET  /api/v2/diagram/get        -> Live-Daten als JSON (MA_STATUS 1 = an, 0 = aus)
  GET  /api/v2/overview           -> Zähler (MA_EXTRACTIONS) und Wassermenge
  POST /api/v2/machine/control    -> Body {"action":"1"} an, {"action":"0"} aus
Der Body ist JSON-Text, gesendet als application/x-www-form-urlencoded (wie im Browser).
"""

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

import paho.mqtt.client as mqtt

log = logging.getLogger("xenia")

BASE = "xenia"
DISCOVERY = "homeassistant"
AVAIL_TOPIC = f"{BASE}/availability"
STATE_TOPIC = f"{BASE}/state"
CMD_TOPIC = f"{BASE}/power/set"
STEAM_CMD_TOPIC = f"{BASE}/steam/set"
SETTINGS_TOPIC = f"{BASE}/settings"
SETTINGS_INTERVAL_S = 300
SHOT_TOPIC = f"{BASE}/shot"
BREWING = 3  # MA_STATUS während eines Bezugs
BREW_POLL_S = 1
MIN_SHOT_S = 10  # kürzere Läufe sind Spülungen und zählen nicht als Bezug

DEVICE = {
    "identifiers": ["mahlkoenig_xenia"],
    "name": "Xenia",
    "manufacturer": "Mahlkönig",
    "model": "Xenia",
}


def load_options(path="/data/options.json"):
    opts = {"host": "192.168.178.84", "poll_interval_s": 5}
    try:
        with open(path, encoding="utf-8") as f:
            opts.update({k: v for k, v in json.load(f).items() if v not in (None, "")})
    except FileNotFoundError:
        pass
    return opts


def mqtt_credentials(opts):
    """MQTT-Zugang vom Supervisor holen (Mosquitto-App), sonst aus den Optionen."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if token and not opts.get("mqtt_host"):
        req = urllib.request.Request(
            "http://supervisor/services/mqtt", headers={"Authorization": f"Bearer {token}"}
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            d = json.load(r)["data"]
        return d["host"], int(d["port"]), d.get("username"), d.get("password")
    return (
        opts.get("mqtt_host", "localhost"),
        int(opts.get("mqtt_port", 1883)),
        opts.get("mqtt_user"),
        opts.get("mqtt_password"),
    )


def _json_object(resp):
    """Die Xenia antwortet gelegentlich mit "null" statt mit Daten: wie einen Lesefehler behandeln."""
    data = json.load(resp)
    if not isinstance(data, dict):
        raise ValueError(f"unerwartete Antwort: {data!r}")
    return data


class Xenia:
    def __init__(self, host, timeout=6):
        self.base = f"http://{host}"
        self.timeout = timeout
        self.lock = threading.Lock()

    def status(self):
        req = urllib.request.Request(
            f"{self.base}/api/v2/diagram/get",
            headers={"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"},
        )
        with self.lock, urllib.request.urlopen(req, timeout=self.timeout) as r:
            return _json_object(r)

    def settings(self):
        """Sollwerte der Maschine (nur lesen)."""
        req = urllib.request.Request(
            f"{self.base}/api/v2/general",
            headers={"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"},
        )
        with self.lock, urllib.request.urlopen(req, timeout=self.timeout) as r:
            return _json_object(r)

    def overview(self):
        """Bezugszähler und Wassermenge (nur lesen)."""
        req = urllib.request.Request(
            f"{self.base}/api/v2/overview",
            headers={"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"},
        )
        with self.lock, urllib.request.urlopen(req, timeout=self.timeout) as r:
            return _json_object(r)

    def set_steam(self, on):
        return self._post("/api/v2/toggle/sb", {"TOGGLE": 1 if on else 0})

    def _post(self, path, payload):
        body = json.dumps(payload, separators=(",", ":")).encode()
        req = urllib.request.Request(
            f"{self.base}{path}",
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        with self.lock, urllib.request.urlopen(req, timeout=self.timeout) as r:
            return r.read().decode(errors="replace")

    def set_power(self, on):
        body = json.dumps({"action": "1" if on else "0"}, separators=(",", ":")).encode()
        req = urllib.request.Request(
            f"{self.base}/api/v2/machine/control",
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        with self.lock, urllib.request.urlopen(req, timeout=self.timeout) as r:
            return r.read().decode(errors="replace")


def discovery_messages():
    avail = {"availability_topic": AVAIL_TOPIC, "device": DEVICE}
    msgs = {
        f"{DISCOVERY}/switch/xenia/power/config": {
            **avail,
            "name": None,  # Entität heißt wie das Gerät -> switch.xenia
            "unique_id": "xenia_power",
            "default_entity_id": "switch.xenia",
            "icon": "mdi:coffee-maker",
            "command_topic": CMD_TOPIC,
            "state_topic": STATE_TOPIC,
            "value_template": "{{ 'ON' if (value_json.MA_STATUS | int(0)) in [1, 2, 3, 4] else 'OFF' }}",
        },
        f"{DISCOVERY}/switch/xenia/steam/config": {
            **avail,
            "name": "Dampfboiler",
            "unique_id": "xenia_steam",
            "default_entity_id": "switch.xenia_dampfboiler",
            "icon": "mdi:kettle-steam",
            "command_topic": STEAM_CMD_TOPIC,
            "state_topic": STATE_TOPIC,
            "value_template": "{{ 'ON' if (value_json.SB_STATUS | int(0)) == 2 else 'OFF' }}",
        },
        f"{DISCOVERY}/sensor/xenia/mode/config": {
            **avail,
            "name": "Betriebszustand",
            "unique_id": "xenia_mode",
            "default_entity_id": "sensor.xenia_betriebszustand",
            "icon": "mdi:coffee-maker-outline",
            "state_topic": STATE_TOPIC,
            "device_class": "enum",
            "options": ["Aus", "An", "Eco", "Bezug", "An (4)", "Unbekannt"],
            "value_template": "{{ {0: 'Aus', 1: 'An', 2: 'Eco', 3: 'Bezug', 4: 'An (4)'}.get(value_json.MA_STATUS | int(-1), 'Unbekannt') }}",
        },
    }
    setpoints = [
        ("set_brew_boiler", "Brühboiler Soll", "BB_SET_TEMP", "°C", "temperature"),
        ("set_brew_group", "Brühgruppe Soll", "BG_SET_TEMP", "°C", "temperature"),
        ("set_steam_pressure", "Dampfdruck Soll", "SB_SET_PRESS", "bar", "pressure"),
    ]
    for key, name, field, unit, dc in setpoints:
        msgs[f"{DISCOVERY}/sensor/xenia/{key}/config"] = {
            **avail,
            "name": name,
            "unique_id": f"xenia_{key}",
            "default_entity_id": f"sensor.xenia_{key}",
            "entity_category": "diagnostic",
            "state_topic": SETTINGS_TOPIC,
            "value_template": f"{{{{ value_json.{field} }}}}",
            "unit_of_measurement": unit,
            "device_class": dc,
            "suggested_display_precision": 1,
        }
    sensors = [
        ("brew_boiler", "Brühboiler", "BB_SENS_TEMP_A", "°C", "temperature"),
        ("brew_group", "Brühgruppe", "BG_SENS_TEMP_A", "°C", "temperature"),
        ("steam_pressure", "Dampfboiler-Druck", "SB_SENS_PRESS", "bar", "pressure"),
    ]
    for key, name, field, unit, dc in sensors:
        msgs[f"{DISCOVERY}/sensor/xenia/{key}/config"] = {
            **avail,
            "name": name,
            "unique_id": f"xenia_{key}",
            "default_entity_id": f"sensor.xenia_{key}",
            "state_topic": STATE_TOPIC,
            "value_template": f"{{{{ value_json.{field} }}}}",
            "unit_of_measurement": unit,
            "device_class": dc,
            "state_class": "measurement",
            "suggested_display_precision": 1,
        }
    # Abgeschlossene Bezüge: ein Eintrag je Bezug. force_update, damit auch zwei
    # gleich lange Bezüge hintereinander beide im Verlauf stehen.
    shots = {
        "last_shot": {
            "name": "Letzte Bezugszeit",
            "value_template": "{{ value_json.duration_s }}",
            "unit_of_measurement": "s",
            "device_class": "duration",
            "state_class": "measurement",
            "suggested_display_precision": 1,
            "json_attributes_topic": SHOT_TOPIC,
            "force_update": True,
        },
        "last_shot_at": {
            "name": "Letzter Bezug",
            "value_template": "{{ value_json.ended_at }}",
            "device_class": "timestamp",
        },
        "last_shot_volume": {
            "name": "Letzte Wassermenge",
            "value_template": "{{ value_json.volume_ml }}",
            "unit_of_measurement": "mL",
            "device_class": "volume",
            "suggested_display_precision": 1,
            "force_update": True,
        },
        "extractions": {
            "name": "Bezüge gesamt",
            "value_template": "{{ value_json.extractions }}",
            "icon": "mdi:counter",
            "state_class": "total_increasing",
        },
    }
    for key, cfg in shots.items():
        msgs[f"{DISCOVERY}/sensor/xenia/{key}/config"] = {
            "device": DEVICE,  # ohne Verfügbarkeit: der letzte Bezug gilt auch bei ausgeschalteter Maschine
            "unique_id": f"xenia_{key}",
            "default_entity_id": f"sensor.xenia_{key}",
            "state_topic": SHOT_TOPIC,
            **cfg,
        }
    return msgs


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class ShotTracker:
    """Erkennt aus den Live-Daten, wann ein Bezug zu Ende ist, und liefert seine Dauer.

    Die Maschine zählt EXTRACTION_TIME_MS während des Bezugs hoch, lässt den Endwert
    danach kurz stehen und setzt ihn dann auf 0.
    """

    def __init__(self):
        self.active = False
        self.best = 0.0
        self.last_seen = None

    def recently_brewing(self, now):
        return self.active and (now - self.last_seen).total_seconds() < 60

    def update(self, data, now):
        """Gibt (Dauer in s, Endzeit) zurück, sobald ein Bezug beendet ist, sonst None."""
        seconds = (_num(data.get("EXTRACTION_TIME_MS")) or 0) / 1000
        brewing = _num(data.get("MA_STATUS")) == BREWING
        done = None
        if self.active:
            if brewing and seconds < self.best:  # neuer Bezug direkt im Anschluss
                done = (self.best, self.last_seen)
                self.best = 0.0
            self.best = max(self.best, seconds)
            if not brewing:
                # War die Maschine länger nicht lesbar, zählt der letzte gesehene Moment.
                gap = (now - self.last_seen).total_seconds()
                done = (self.best, now if gap <= 30 else self.last_seen)
                self.active = False
        elif brewing:
            self.active = True
            self.best = seconds
        if brewing:
            self.last_seen = now
        return done


class Bridge:
    def __init__(self, opts):
        self.opts = opts
        self.xenia = Xenia(opts["host"])
        self.poll_now = threading.Event()
        self.online = None
        self.next_settings = 0.0
        self.shots = ShotTracker()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="xenia_bridge")
        self.client.will_set(AVAIL_TOPIC, "offline", retain=True)
        self.client.on_connect = self.on_connect
        self.client.on_message = self.on_message

    def on_connect(self, client, userdata, flags, reason_code, properties):
        log.info("MQTT verbunden (%s)", reason_code)
        client.subscribe(CMD_TOPIC)
        client.subscribe(STEAM_CMD_TOPIC)
        client.subscribe(f"{DISCOVERY}/status")
        self.publish_discovery()
        self.online = None  # Verfügbarkeit nach (Wieder-)Verbindung neu melden
        self.poll_now.set()

    def publish_discovery(self):
        for topic, payload in discovery_messages().items():
            self.client.publish(topic, json.dumps(payload, ensure_ascii=False), retain=True)

    def on_message(self, client, userdata, msg):
        payload = msg.payload.decode(errors="replace").strip()
        if msg.topic == f"{DISCOVERY}/status":
            if payload == "online":  # HA neu gestartet -> Discovery erneut senden
                self.publish_discovery()
                self.online = None
                self.poll_now.set()
            return
        if msg.topic == CMD_TOPIC and payload in ("ON", "OFF"):
            try:
                resp = self.xenia.set_power(payload == "ON")
                log.info("Befehl %s gesendet, Antwort: %s", payload, resp)
            except (urllib.error.URLError, OSError) as e:
                log.warning("Befehl %s fehlgeschlagen: %s", payload, e)
            self.poll_now.set()
        if msg.topic == STEAM_CMD_TOPIC and payload in ("ON", "OFF"):
            try:
                self.xenia.set_steam(payload == "ON")
                log.info("Dampfboiler %s gesendet", payload)
            except (urllib.error.URLError, OSError) as e:
                log.warning("Dampfboiler-Befehl %s fehlgeschlagen: %s", payload, e)
            self.poll_now.set()

    def set_online(self, online):
        if online != self.online:
            self.client.publish(AVAIL_TOPIC, "online" if online else "offline", retain=True)
            log.info("Xenia %s", "erreichbar" if online else "nicht erreichbar")
            self.online = online

    def publish_shot(self, duration, ended_at):
        if duration < MIN_SHOT_S:
            log.info("Kurzer Lauf (%.1f s), zählt nicht als Bezug", duration)
            return
        shot = {
            "duration_s": round(duration, 1),
            "ended_at": ended_at.isoformat(timespec="seconds"),
            "volume_ml": None,
            "extractions": None,
        }
        try:
            data = self.xenia.overview()
            volume, count = _num(data.get("PU_SENS_FLOW_METER_VOLUME")), _num(data.get("MA_EXTRACTIONS"))
            shot["volume_ml"] = None if volume is None else round(volume, 1)
            shot["extractions"] = None if count is None else int(count)
        except (urllib.error.URLError, OSError, ValueError) as e:
            log.warning("Zähler und Wassermenge nicht lesbar: %s", e)
        self.client.publish(SHOT_TOPIC, json.dumps(shot), qos=1, retain=True)
        log.info("Bezug beendet: %s", shot)

    def poll(self):
        try:
            data = self.xenia.status()
        except (urllib.error.URLError, OSError, ValueError) as e:
            log.debug("Abruf fehlgeschlagen: %s", e)
            if self.shots.recently_brewing(datetime.now(timezone.utc)):
                return True  # kurzer Aussetzer mitten im Bezug: gleich noch einmal lesen
            self.set_online(False)
            return False
        self.client.publish(STATE_TOPIC, json.dumps(data), retain=True)
        self.set_online(True)
        done = self.shots.update(data, datetime.now(timezone.utc))
        if done:
            self.publish_shot(*done)
        if self.shots.active:
            return True  # Sollwerte erst nach dem Bezug lesen
        if time.monotonic() >= self.next_settings:
            try:
                self.client.publish(SETTINGS_TOPIC, json.dumps(self.xenia.settings()), retain=True)
                self.next_settings = time.monotonic() + SETTINGS_INTERVAL_S
            except (urllib.error.URLError, OSError, ValueError) as e:
                log.debug("Sollwerte nicht lesbar: %s", e)
        return False

    def run(self):
        host, port, user, pw = mqtt_credentials(self.opts)
        if user:
            self.client.username_pw_set(user, pw)
        self.client.connect_async(host, port, keepalive=60)
        self.client.loop_start()
        interval = int(self.opts.get("poll_interval_s", 5))
        fast_until = 0.0
        brewing = False
        while True:
            if brewing:
                timeout = BREW_POLL_S
            else:
                timeout = 2 if time.monotonic() < fast_until else interval
            triggered = self.poll_now.wait(timeout=timeout)
            self.poll_now.clear()
            if triggered:
                time.sleep(1)  # Maschine kurz schalten lassen
                fast_until = time.monotonic() + 20  # nach Befehl 20 s lang alle 2 s abfragen
            if self.client.is_connected():
                try:
                    brewing = self.poll()
                except Exception:  # ein unerwarteter Wert darf die App nie beenden
                    log.exception("Unerwarteter Fehler beim Abruf, es geht weiter")
                    brewing = False


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    opts = load_options()
    log.info("Xenia Bridge startet, Maschine: %s", opts["host"])
    Bridge(opts).run()


if __name__ == "__main__":
    main()
