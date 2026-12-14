"""Demo adapter and request/reply USB serial adapter."""
import queue
import threading
import time


class DemoDevice:
    ready = True

    def __init__(self):
        self.on = False

    def lamp(self, state):
        self.on = state
        return state

    def screen(self, kind, text):
        return True


class SerialDevice:
    def __init__(self, port, require_feedback):
        import serial
        self.serial = serial
        self.port = port
        self.require_feedback = require_feedback
        self.feedback = False
        self.connection = None
        self.ready = False
        self.answers = queue.Queue(maxsize=32)
        self.lux = queue.Queue(maxsize=8)
        self.stop = threading.Event()
        self.number = 0
        self.environment = None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while not self.stop.is_set():
            try:
                with self.serial.Serial(self.port, 9600, timeout=.2, write_timeout=.5) as link:
                    self.connection = link
                    buf = bytearray()
                    next_ping = time.monotonic() + 2
                    last_reply = time.monotonic()
                    while not self.stop.is_set():
                        now = time.monotonic()
                        if now >= next_ping:
                            link.write(b"PING\n")
                            next_ping = now + 1
                        if now - last_reply > 5:
                            self.ready = False
                        chunk = link.read_until(b'\n', size=96)
                        buf.extend(chunk)
                        if len(buf) > 96:
                            buf.clear()
                        if not buf.endswith(b'\n'):
                            continue
                        line = bytes(buf).decode("ascii", "replace").strip()
                        buf.clear()
                        if line == "PONG":
                            self.ready = True
                            last_reply = time.monotonic()
                        elif line.startswith("ACK "):
                            try:
                                self.answers.put_nowait(line.split())
                            except queue.Full:
                                pass
                        elif line.startswith("ENV "):
                            try:
                                _, temperature, humidity = line.split()
                                self.environment = [float(temperature), float(humidity)]
                            except ValueError:
                                pass
                        elif line.startswith("LUX "):
                            try:
                                self.lux.put_nowait(float(line.split()[1]))
                            except (ValueError, IndexError, queue.Full):
                                pass
            except (OSError, self.serial.SerialException):
                pass
            finally:
                self.ready, self.connection = False, None
            self.stop.wait(1)

    def command(self, command):
        link = self.connection
        if not self.ready or link is None:
            return None
        self.number += 1
        count = str(self.number)
        try:
            link.write(f"{count} {command}\n".encode("ascii"))
            end = time.monotonic() + 1.5
            while time.monotonic() < end:
                reply = self.answers.get(timeout=max(0, end - time.monotonic()))
                if len(reply) == 3 and reply[1] == count:
                    return reply[2]
        except (OSError, self.serial.SerialException, queue.Empty):
            pass
        return None

    def lamp(self, state):
        result = self.command(f"LAMP {int(state)}")
        self.feedback = result in ("F0", "F1")
        if self.feedback:
            return result == "F1"
        if not self.require_feedback and result in ("0", "1"):
            return result == "1"
        return None

    def screen(self, kind, text):
        if self.command(f"DISPLAY {kind} {text}") == "OK":
            return True
        return False
