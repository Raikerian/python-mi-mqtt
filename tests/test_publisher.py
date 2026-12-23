"""Offline tests. No Xiaomi devices, live broker or deployment files are used."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import mi_mqtt as app


DEVICE = {"type": "airpurifier", "room": "room", "ip": "192.0.2.1", "token": "fake"}
BROKER = {"broker": "example.invalid", "port": 1883, "client_name": "test-client"}
READINGS = {"temperature": 22.4, "humidity": 41, "aqi": 8}


class PublisherTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "health.json"
        self.connected = threading.Event()
        self.connected.set()
        self.client = Mock()
        self.receipt = self.client.publish.return_value
        self.receipt.rc = app.mqtt.MQTT_ERR_SUCCESS
        self.receipt.is_published.return_value = True
        self.health = app.Health(1, 60, self.path)

    def load(self, **changes):
        path = self.path.with_suffix(".yaml")
        config = {"mqtt": BROKER, "devices": [DEVICE], **changes}
        path.write_text(app.yaml.safe_dump(config), encoding="utf-8")
        return app.load_config(path)

    def test_legacy_yaml_and_optional_credentials(self):
        self.assertEqual(self.load()["poll_interval"], 60)
        self.assertNotIn("password", self.load()["mqtt"])
        password = self.path.with_suffix(".secret")
        password.write_bytes(b"example-secret\r\n")
        for source in ({"password": "example-secret"}, {"password_file": str(password)}):
            broker = self.load(mqtt={**BROKER, "username": "reader", **source})["mqtt"]
            self.assertEqual(broker["password"], "example-secret")

    def test_bad_configuration(self):
        for changes in [
            {"devices": []}, {"devices": [DEVICE, DEVICE]},
            {"devices": [{**DEVICE, "type": "unknown"}]},
            {"devices": [{**DEVICE, "room": "bad/+"}]},
            {"devices": [{**DEVICE, "token": 100}]},
            {"poll_interval": 0}, {"poll_interval": True},
            {"mqtt": {**BROKER, "port": 65536}},
            {"mqtt": {**BROKER, "username": "test"}},
            {"mqtt": {**BROKER, "password": "no-user"}},
            {"mqtt": {**BROKER, "username": "test", "password_file": "x", "password": "y"}},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.load(**changes)

    def test_connect_gate_and_reconnect(self):
        client = self.client
        client.loop_start.return_value = app.mqtt.MQTT_ERR_SUCCESS
        self.connected.clear()
        broker = {**BROKER, "username": "sender", "password": "example-secret"}
        with patch.object(app.mqtt, "Client", return_value=client) as constructor:
            app.connect_to_mqtt(broker, self.connected)
        constructor.assert_called_once_with(app.mqtt.CallbackAPIVersion.VERSION2,
                                            client_id="test-client")
        client.username_pw_set.assert_called_once_with("sender", "example-secret")
        client.connect_async.assert_called_once_with("example.invalid", 1883, keepalive=30)
        client.reconnect_delay_set.assert_called_once_with(min_delay=1, max_delay=60)
        client.loop_start.assert_called_once_with()
        with self.assertLogs(app.logger, "INFO") as logs:
            client.on_connect_fail(client, None)
            self.assertFalse(self.connected.is_set())
            client.on_connect(client, None, {}, 5, None)
            self.assertFalse(self.connected.is_set())
            client.on_connect(client, None, {}, 0, None)
            self.assertTrue(self.connected.is_set())
            client.on_disconnect(client, None, {}, 1, None)
            self.assertFalse(self.connected.is_set())
            client.on_connect(client, None, {}, 0, None)
            self.assertTrue(self.connected.is_set())
        self.assertNotIn("example-secret", str(logs.output))

    def poll(self, device=DEVICE):
        return app.poll_once(0, device, self.client, self.connected, self.health)

    def test_both_models_and_original_topics(self):
        with patch.dict("sys.modules", {"miio": Mock()}) as modules:
            for kind, classname in app.MODELS.items():
                device = {**DEVICE, "type": kind}
                model = getattr(modules["miio"], classname)
                model.return_value.status.return_value = Mock(**READINGS)
                self.assertTrue(self.poll(device))
                model.assert_called_once_with(device["ip"], device["token"])
                for key, value in READINGS.items():
                    self.client.publish.assert_any_call(
                        f"/room/{kind}/{key}", str(value), qos=1, retain=False)
        self.assertEqual(self.client.publish.call_count, 6)
        self.assertEqual(self.receipt.wait_for_publish.call_count, 6)
        self.receipt.wait_for_publish.assert_called_with(timeout=app.ACK_TIMEOUT)
        state = self.path.read_text()
        for key in ("room", "token", "192.0.2", "temperature", "example-secret"):
            self.assertNotIn(key, state)
        self.assertIsNotNone(json.loads(state)["devices"][0]["published"])

    @patch("mi_mqtt.read_device")
    def test_offline_and_failed_sensor_do_not_publish(self, read):
        self.connected.clear()
        self.assertFalse(self.poll())
        read.assert_not_called()
        self.connected.set()
        read.side_effect = OSError("example-secret")
        with self.assertNoLogs(app.logger):
            self.assertFalse(self.poll())
        self.client.publish.assert_not_called()

    @patch("mi_mqtt.read_device")
    def test_only_valid_values_publish(self, read):
        for value in (None, True, "99", float("nan"), float("inf"), -1, 101):
            self.client.reset_mock()
            read.return_value = {**READINGS, "humidity": value}
            self.assertFalse(self.poll())
            self.assertEqual(self.client.publish.call_count, 2)
            self.assertTrue(all("humidity" not in c.args[0]
                                for c in self.client.publish.call_args_list))
        self.assertIsNone(self.health.state["devices"][0]["published"])

    @patch("mi_mqtt.read_device", return_value=READINGS)
    def test_rejected_and_timed_out_publishes_are_not_marked_fresh(self, read):
        self.receipt.rc = app.mqtt.MQTT_ERR_NO_CONN
        self.assertFalse(self.poll())
        self.receipt.wait_for_publish.assert_not_called()
        self.receipt.rc = app.mqtt.MQTT_ERR_SUCCESS
        self.receipt.is_published.return_value = False
        self.assertFalse(self.poll())
        device = json.loads(self.path.read_text())["devices"][0]
        self.assertIsNotNone(device["read"])
        self.assertIsNone(device["published"])

    @patch("mi_mqtt.time.monotonic")
    def test_startup_grace_device_expiry_and_recovery(self, clock):
        clock.return_value = 1000
        h = app.Health(2, 60, self.path)
        self.assertTrue(app.healthy(self.path))
        clock.return_value = 1180
        self.assertFalse(app.healthy(self.path))
        for i in range(2):
            h.record(i, "read")
            h.record(i, "published")
        self.assertTrue(app.healthy(self.path))
        clock.return_value = 1360
        h.record(0, "read")
        h.record(0, "published")
        h.record(1, "read")
        self.assertFalse(app.healthy(self.path))
        h.record(1, "published")
        self.assertTrue(app.healthy(self.path))

    def test_missing_and_invalid_health_file(self):
        self.path.unlink()
        self.assertFalse(app.healthy(self.path))
        for state in ("{", "null", "{}", '{"devices":[]}'):
            self.path.write_text(state)
            self.assertFalse(app.healthy(self.path))


if __name__ == "__main__":
    unittest.main()
