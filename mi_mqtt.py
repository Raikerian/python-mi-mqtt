"""Publish Xiaomi air quality readings to MQTT and track each purifier's health."""
import argparse
import json
import logging
import math
import os
from pathlib import Path
import signal
import tempfile
import threading
import time

import yaml
from paho.mqtt import client as mqtt

logger = logging.getLogger("mi_mqtt")
HEALTH_FILE = Path("/tmp/mi-mqtt-health.json")
ACK_TIMEOUT = 10
METRICS = ("temperature", "humidity", "aqi")
MODELS = {"airpurifier": "AirPurifier", "airpurifiermiot": "AirPurifierMiot"}


def text(value, field):
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"{field} must be a non-empty string")
    return value


def load_config(path=Path("config.yaml")):
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        raise ValueError("Cannot read configuration or parse YAML") from None
    if not isinstance(config, dict) or not isinstance(config.get("mqtt"), dict):
        raise ValueError("An mqtt section is required")
    broker = config["mqtt"]
    for key in ("broker", "client_name"):
        text(broker.get(key), "mqtt." + key)
    port = broker.setdefault("port", 1883)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("mqtt.port must be an integer between 1 and 65535")
    interval = config.setdefault("poll_interval", 60)
    if type(interval) is not int or not 1 <= interval <= 86400:
        raise ValueError("poll_interval must be an integer between 1 and 86400")
    if any(k in broker for k in ("username", "password", "password_file")):
        text(broker.get("username"), "mqtt.username")
        if ("password" in broker) == ("password_file" in broker):
            raise ValueError("Choose exactly one of mqtt.password and mqtt.password_file")
        if "password_file" in broker:
            filename = Path(text(broker["password_file"], "mqtt.password_file"))
            try:
                broker["password"] = filename.read_text(encoding="utf-8").rstrip("\r\n")
            except (OSError, UnicodeError):
                raise ValueError("Cannot read mqtt.password_file") from None
        text(broker["password"], "mqtt.password")

    devices = config.get("devices")
    if not isinstance(devices, list) or not devices:
        raise ValueError("Provide at least one device")
    topics = set()
    for device in devices:
        if not isinstance(device, dict):
            raise ValueError("Each device must be a mapping")
        for key in ("ip", "token", "room", "type"):
            text(device.get(key), "device." + key)
        if device["type"] not in MODELS:
            raise ValueError("Unsupported device type")
        if any(c in device["room"] for c in "/+#"):
            raise ValueError("Room must be a single MQTT topic level")
        topic = (device["room"], device["type"])
        if topic in topics:
            raise ValueError("Duplicate room and device type would overwrite sensor data")
        topics.add(topic)
    return config


def connect_to_mqtt(broker, connected):
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=broker["client_name"])
    if "username" in broker:
        client.username_pw_set(broker["username"], broker["password"])

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            connected.set()
            logger.info("MQTT connected")
        else:
            connected.clear()
            logger.warning("MQTT connection rejected")

    def on_disconnect(client, userdata, flags, reason_code, properties):
        connected.clear()
        logger.warning("MQTT disconnected")

    def on_connect_fail(client, userdata):
        connected.clear()
        logger.warning("MQTT unavailable, retrying")

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_connect_fail = on_connect_fail
    client.max_queued_messages_set(32)
    client.reconnect_delay_set(min_delay=1, max_delay=60)
    # Paho's threaded loop retries the first TCP connection as well as reconnects.
    client.connect_async(broker["broker"], broker["port"], keepalive=30)
    if client.loop_start() != mqtt.MQTT_ERR_SUCCESS:
        raise RuntimeError("MQTT network loop failed to start")
    return client


def publish(client, topic, value):
    receipt = client.publish(topic, str(value), qos=1, retain=False)
    if receipt.rc != mqtt.MQTT_ERR_SUCCESS:
        raise RuntimeError("MQTT publish rejected")
    receipt.wait_for_publish(timeout=ACK_TIMEOUT)
    if not receipt.is_published():
        raise TimeoutError("MQTT acknowledgement timed out")


def read_device(device):
    import miio  # Keep the separate health check process lightweight.

    model = getattr(miio, MODELS[device["type"]])
    status = model(device["ip"], device["token"]).status()
    return {k: getattr(status, k, None) for k in METRICS}


def valid_reading(metric, value):
    if type(value) not in (int, float) or not math.isfinite(value):
        return False
    if metric == "humidity":
        return 0 <= value <= 100
    if metric == "aqi":
        return value >= 0
    return True


class Health:
    """Only device indexes and monotonic timestamps leave this process."""

    def __init__(self, count, interval, path=HEALTH_FILE):
        self.path = path
        self.lock = threading.Lock()
        self.state = {
            "started": time.monotonic(),
            "interval": interval,
            "devices": [{"read": None, "published": None} for _ in range(count)],
        }
        self.save()

    def record(self, index, stage):
        with self.lock:
            self.state["devices"][index][stage] = time.monotonic()
            self.save()

    def save(self):
        with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as tmp:
            try:
                json.dump(self.state, tmp, allow_nan=False)
                tmp.close()
                os.replace(tmp.name, self.path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)


def healthy(path=HEALTH_FILE):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        now = time.monotonic()
        started = data["started"]
        interval = data["interval"]
        devices = data["devices"]
        if type(interval) is not int or interval < 1 or not 0 <= started <= now:
            return False
        if not isinstance(devices, list) or not devices:
            return False
        for device in devices:
            for field in ("read", "published"):
                stamp = device[field]
                if stamp is None:
                    if now - started >= max(90, 3 * interval):
                        return False
                elif not started <= stamp <= now or now - stamp >= 3 * interval:
                    return False
        return True
    except (OSError, ValueError, TypeError, KeyError):
        return False


def poll_once(index, device, client, connected, health):
    if not connected.is_set():
        return False
    try:
        readings = read_device(device)
        valid = {k: v for k, v in readings.items() if valid_reading(k, v)}
        complete = len(valid) == len(METRICS)
        if complete:
            health.record(index, "read")
        for metric, value in valid.items():
            if not connected.is_set():
                return False
            publish(client, f"/{device['room']}/{device['type']}/{metric}", value)
        if complete:
            health.record(index, "published")
        return complete
    except Exception:
        # Device and broker errors can contain private configuration or payloads.
        return False


def poll_device(index, device, client, connected, health, stop):
    interval = health.state["interval"]
    failures = 0
    while not stop.is_set():
        if not connected.wait(timeout=1):
            continue
        start = time.monotonic()
        if poll_once(index, device, client, connected, health):
            if failures:
                logger.info("Device %d recovered", index + 1)
            failures = 0
        else:
            failures += 1
            if failures == 1:
                logger.warning("Device %d read or publish incomplete", index + 1)
            elif failures == 3:
                logger.error("Device %d missed three consecutive updates", index + 1)
        stop.wait(max(0, interval - (time.monotonic() - start)))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--healthcheck", action="store_true")
    if parser.parse_args().healthcheck:
        return 0 if healthy() else 1

    # Libraries can include device identifiers in their own diagnostic messages.
    logging.basicConfig(level=logging.CRITICAL, format="%(levelname)s %(message)s")
    logger.setLevel(logging.INFO)
    stop = threading.Event()
    connected = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        config = load_config()
        devices = config["devices"]
        health = Health(len(devices), config["poll_interval"])
        client = connect_to_mqtt(config["mqtt"], connected)
    except ValueError:
        # Never log arbitrary parsing or client-library errors from private YAML.
        logger.error("Invalid configuration. Check YAML, credentials and device fields.")
        return 1
    except Exception:
        logger.error("Publisher startup failed")
        return 1
    try:
        for index, device in enumerate(devices):
            args = (index, device, client, connected, health, stop)
            threading.Thread(target=poll_device, args=args, daemon=True).start()
        stop.wait()
    finally:
        client.disconnect()
        client.loop_stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
