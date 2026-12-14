"""Integration test for real MQTT packets and simulated Arduino serial frames (macOS/Linux)."""
import json
import os
import pty
import select
import socket
import threading
import time
import unittest

from paho.mqtt import client as mqtt
from broker import Broker
from devices import SerialDevice


def wait(predicate, seconds=8):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(.04)
    raise AssertionError("timed out")


class Links(unittest.TestCase):
    def test_mqtt_both_versions(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port = sock.getsockname()[1]
        readings = []
        Broker("127.0.0.1", port, "android/sensor", "seat", "secret", readings.append)
        for version in (mqtt.MQTTv311, mqtt.MQTTv5):
            with self.subTest(version=version):
                client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=version)
                client.username_pw_set('seat','secret')
                client.connect("127.0.0.1",port)
                client.loop_start()
                client.publish('android/sensor/light',json.dumps(dict(type='android.sensor.light',values=[241])),qos=1).wait_for_publish(3)
                wait(lambda: len(readings) >= (2 if version == mqtt.MQTTv5 else 1))
                client.disconnect()
                client.loop_stop()
        self.assertEqual(readings,[241,241])

    def test_serial_display_lamp_and_lux(self):
        master, slave = pty.openpty()
        finish = threading.Event()
        device = SerialDevice(os.ttyname(slave), True)
        seen = []
        def firmware():
            data = b''
            while not finish.is_set():
                ready,_,_ = select.select([master],[],[],.1)
                if not ready:
                    continue
                data += os.read(master,128)
                while b'\n' in data:
                    line,data = data.split(b'\n',1)
                    parts = line.strip().split()
                    if parts == [b'PING']:
                        os.write(master,b'PONG\nLUX 180.5\nENV 22.1 56\n')
                    elif len(parts)>2 and parts[1] == b'DISPLAY':
                        seen.append(parts[2:])
                        os.write(master,b'ACK '+parts[0]+b' OK\n')
                    elif len(parts)>2 and parts[1] == b'LAMP':
                        os.write(master,b'ACK '+parts[0]+b' F'+parts[2]+b'\n')
        thread = threading.Thread(target=firmware,daemon=True)
        thread.start()
        try:
            wait(lambda: device.ready)
            self.assertTrue(device.screen("CODE","123456"))
            self.assertTrue(device.lamp(True))
            self.assertFalse(device.lamp(False))
            self.assertTrue(device.feedback)
            self.assertEqual(seen,[[b"CODE",b"123456"]])
            self.assertEqual(device.lux.get(timeout=2),180.5)
            wait(lambda:device.environment is not None)
            self.assertEqual(device.environment,[22.1,56])
        finally:
            device.stop.set()
            device.thread.join(2)
            finish.set()
            thread.join(2)
            os.close(master)
            os.close(slave)


if __name__ == '__main__':
    unittest.main()
