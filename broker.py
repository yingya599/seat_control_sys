"""Lab MQTT ingress, adapted from the Chapter 9 TCP broker's packet format."""
import asyncio
import hmac
import json
import struct
import threading


def variable(data, index):
    value = 0
    for shift in (0, 7, 14, 21):
        byte = data[index]
        index += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, index
    raise ValueError("invalid variable integer")


def field(data, index):
    size = struct.unpack_from("!H", data, index)[0]
    index += 2
    if index + size > len(data):
        raise ValueError("short field")
    return data[index:index + size], index + size


async def packet(reader):
    first = (await reader.readexactly(1))[0]
    length = 0
    for shift in (0, 7, 14, 21):
        byte = (await reader.readexactly(1))[0]
        length |= (byte & 127) << shift
        if byte < 128:
            if length > 8192:
                raise ValueError("packet too large")
            return first, await reader.readexactly(length)
    raise ValueError("invalid length")


def illuminance(payload):
    data = json.loads(payload)
    if not isinstance(data, dict):
        return None
    if data.get("type") in ("android.sensor.light", "light"):
        values = data.get("values")
        if isinstance(values, list) and values:
            return values[0]
    return None


class Broker:
    """MQTT 3.1.1/5 TCP ingest for Sensor Spot; only the configured light topic is consumed."""
    def __init__(self, host, port, topic, username, password, sample):
        self.host, self.port, self.topic = host, port, topic
        self.username, self.password, self.sample = username.encode(), password.encode(), sample
        self.active, self.started, self.error = 0, threading.Event(), None
        threading.Thread(target=self.run, daemon=True).start()
        if not self.started.wait(5):
            raise RuntimeError("MQTT 服务启动超时")
        if self.error:
            raise RuntimeError(f"MQTT 端口 {port} 无法使用：{self.error}")

    def run(self):
        async def serve():
            try:
                listener = await asyncio.start_server(self.handle, self.host, self.port)
            except OSError as error:
                self.error = error
                self.started.set()
                return
            self.started.set()
            async with listener:
                await listener.serve_forever()
        asyncio.run(serve())

    async def handle(self, reader, writer):
        admitted = False
        try:
            header, data = await asyncio.wait_for(packet(reader), 8)
            name, index = field(data, 0)
            level, flags = data[index:index + 2]
            index += 4
            if header != 16 or name != b"MQTT" or level not in (4, 5) or flags & 5:
                return
            if level == 5:
                size, index = variable(data, index)
                index += size
            _, index = field(data, index)
            username, password = b"", b""
            if flags & 128:
                username, index = field(data, index)
            if flags & 64:
                password, index = field(data, index)
            if self.username and not (hmac.compare_digest(username, self.username) and hmac.compare_digest(password, self.password)):
                writer.write(b"\x20\x03\x00\x86\x00" if level == 5 else b"\x20\x02\x00\x04")
                await writer.drain()
                return
            if self.active >= 8:
                return
            self.active += 1
            admitted = True
            writer.write(b"\x20\x03\x00\x00\x00" if level == 5 else b"\x20\x02\x00\x00")
            await writer.drain()
            while True:
                header, data = await asyncio.wait_for(packet(reader), 150)
                kind = header >> 4
                if kind == 3:
                    topic, index = field(data, 0)
                    qos = (header >> 1) & 3
                    if qos > 1:
                        return
                    mid = data[index:index + 2] if qos else b""
                    index += len(mid)
                    if level == 5:
                        size, index = variable(data, index)
                        index += size
                    if not header & 1 and (topic == self.topic.encode() or topic.startswith(self.topic.encode() + b"/")):
                        try:
                            value = illuminance(data[index:])
                            if value is not None:
                                self.sample(value)
                        except (ValueError, UnicodeError):
                            pass
                    if qos:
                        writer.write(b"\x40\x02" + mid)
                elif kind == 12:
                    writer.write(b"\xd0\x00")
                elif kind == 14:
                    return
                else:
                    return
                await writer.drain()
        except (asyncio.IncompleteReadError, TimeoutError, OSError, ValueError, IndexError, struct.error):
            pass
        finally:
            if admitted:
                self.active -= 1
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
