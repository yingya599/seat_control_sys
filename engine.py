"""Single-seat controller. Time and device adapters are injected for repeatable tests."""
import json
import math
import secrets
import sqlite3
import threading
import time
from collections import deque

LABELS = dict(free="可用", invited="等候到场", code="待签到", idle="已签到 · 暂时空闲",
              working="使用中", warning="待确认", releasing="关灯交接中", fault="设备异常")


class RuleError(Exception):
    pass


class Seat:
    def __init__(self, cfg, device, db, clock=time.time):
        self.cfg, self.device, self.clock = cfg, device, clock
        self.lock = threading.RLock()
        self.db = sqlite3.connect(db, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, ts REAL, detail TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS seat_record (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self.db.commit()
        row = self.db.execute("SELECT value FROM seat_record WHERE key='queue'").fetchone()
        self.phase, self.owner, self.queue = "releasing", None, json.loads(row[0]) if row else []
        prior = self.db.execute("SELECT value FROM seat_record WHERE key='owner'").fetchone()
        if prior and prior[0] != "null":
            self.log(f"{json.loads(prior[0])} · 服务重启，原使用权结束")
            self.save("owner", None)
        self.code, self.ends, self.went_offline = None, None, None
        self.session, self.attempts, self.extended = None, 0, False
        self.off_confirmed = False
        self.lamp, self.sample_at, self.lux = None, None, None
        self.bright, self.band, self.streak = None, None, 0
        self.ever_worked = False
        self.displayed, self.screen_ok = None, False
        self.last_retry, self.alerts = -math.inf, {}
        self.samples = deque(maxlen=60)

    def log(self, detail):
        self.db.execute("INSERT INTO events(ts,detail) VALUES (?,?)", (self.clock(), detail))
        self.db.commit()

    def save(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO seat_record VALUES (?,?)", (key, json.dumps(value)))
        self.db.commit()

    def alert(self, user, detail):
        self.alerts[user] = dict(at=self.clock(), text=detail, id=secrets.token_hex(6))
        self.log(f"{user} · {detail}")

    def display(self):
        if self.phase == "code":
            kind, text = "CODE", self.code
        elif self.phase in ("free", "invited", "releasing"):
            kind, text = "OFF", "-"
        elif self.phase == "fault":
            kind, text = "FAULT", "-"
        elif self.phase == "warning":
            kind, text = "WAIT", str(max(0, math.ceil(self.ends - (self.went_offline if self.went_offline is not None else self.clock()))))
        else:
            kind, text = self.phase.upper(), self.owner or "-"
        wanted = kind, text
        if wanted != self.displayed:
            self.screen_ok = self.device.screen(*wanted)
            self.displayed = wanted if self.screen_ok else None
        return self.screen_ok

    def sample(self, value):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 200000:
            return
        with self.lock:
            now = self.clock()
            if self.sample_at is None or now - self.sample_at >= self.cfg["offline_s"]:
                self.bright, self.band, self.streak = None, None, 0
            if self.sample_at is not None and now - self.sample_at < .15:
                return
            self.sample_at, self.lux = now, round(value, 1)
            self.samples.append(self.lux)
            band = "high" if value >= self.cfg["high_lx"] else "low" if value <= self.cfg["low_lx"] else None
            self.streak = self.streak + 1 if band == self.band else 1
            self.band = band
            if band and self.streak >= self.cfg["stable_samples"]:
                self.bright = band == "high"

    def sensor_ready(self):
        return (self.sample_at is not None and self.clock() - self.sample_at < self.cfg["offline_s"]
                and self.bright is not None)

    def invite(self):
        self.save("queue", self.queue)
        self.off_confirmed = False
        self.code = None
        self.phase = "invited" if self.queue else "free"
        self.ends = self.clock() + self.cfg["arrival_s"] if self.queue else None
        if self.queue:
            self.alert(self.queue[0], "轮到你了，请到工位查看现场码。")
        self.display()

    def start_release(self, reason):
        user = self.owner
        self.owner = self.code = self.ends = self.session = self.went_offline = None
        self.phase = "releasing"
        self.off_confirmed = False
        if user:
            self.save("owner", None)
            self.alert(user, reason + "，用灯权限已结束。")
        self.last_retry = -math.inf
        self.finish_release()

    def finish_release(self):
        self.last_retry = self.clock()
        self.phase = "releasing"
        if not self.off_confirmed:
            self.lamp = self.device.lamp(False)
            if self.lamp is not False:
                self.phase = "fault"
                self.display()
                return
            self.off_confirmed = True
        if not self.display():
            self.phase = "fault"
            self.display()
            return
        self.log("台灯关闭、终端清屏，工位可交接")
        self.invite()

    def tick(self):
        now = self.clock()
        if self.phase in ("releasing", "fault"):
            if now - self.last_retry >= 3:
                self.finish_release()
            return
        if not self.device.ready:
            self.displayed, self.screen_ok = None, False
            self.start_release("工位终端断开")
            return
        if self.phase in ("invited", "code") and now >= self.ends:
            self.alert(self.queue.pop(0), "到场资格已过期。")
            self.invite()
            return
        if self.owner:
            if self.lamp is True and self.sensor_ready() and self.bright:
                if self.phase == "warning":
                    self.alerts.pop(self.owner, None)
                if self.phase != "working":
                    self.log(f"{self.owner} · 确认工作照度")
                self.phase, self.ends, self.went_offline, self.ever_worked = "working", None, None, True
            elif not self.sensor_ready() or (self.lamp is True and not self.ever_worked):
                if self.went_offline is None:
                    self.went_offline = now
            else:
                if self.went_offline is not None and self.ends is not None:
                    self.ends += now - self.went_offline
                self.went_offline = None
                if self.phase == "working" or self.ends is None:
                    self.phase, self.ends = "idle", now + self.cfg["idle_s"]
                if now >= self.ends:
                    if self.phase == "warning":
                        self.start_release("第二次空闲超时，工位已释放")
                        return
                    self.phase, self.ends = "warning", now + self.cfg["warn_s"]
                    self.alert(self.owner, "第一次空闲超时。请恢复使用或确认延时。")
        self.display()

    def act(self, user, action, data):
        with self.lock:
            self.tick()
            if action in ("join", "cancel", "arrive", "checkin") and user not in ("A", "B"):
                raise RuleError("请使用 A 或 B 账号。")
            if action == "join":
                if user != self.owner and user not in self.queue:
                    self.queue.append(user)
                    self.save("queue", self.queue)
                    self.log(f"{user} · 加入候补")
                    if self.phase == "free":
                        self.invite()
            elif action == "cancel":
                if user not in self.queue:
                    raise RuleError("当前没有候补记录。")
                head = user == self.queue[0]
                self.queue.remove(user)
                self.alerts.pop(user, None)
                self.save("queue", self.queue)
                if head and self.phase in ("invited", "code"):
                    self.invite()
            elif action == "arrive":
                if self.phase != "invited" or not self.queue or user != self.queue[0]:
                    raise RuleError("目前还没有你的到场资格。")
                self.phase = "code"
                self.code = f"{secrets.randbelow(1000000):06d}"
                self.attempts = 0
                if not self.display():
                    self.code, self.phase = None, "invited"
                    raise RuleError("LCD 未确认显示，请检查串口后重试。")
                self.log(f"{user} · 现场码已显示")
            elif action == "checkin":
                if self.phase != "code" or user != self.queue[0] or not self.screen_ok:
                    raise RuleError("请先在现场请求签到。")
                if not secrets.compare_digest(str(data.get("code", "")).encode(), self.code.encode()):
                    self.attempts += 1
                    if self.attempts >= 5:
                        self.queue.pop(0)
                        self.invite()
                    raise RuleError("签到码不匹配，请核对实体屏。")
                self.queue.pop(0)
                self.alerts.pop(user, None)
                self.code, self.owner, self.phase = None, user, "idle"
                self.db.executemany("INSERT OR REPLACE INTO seat_record VALUES (?,?)",
                                    (("queue", json.dumps(self.queue)), ("owner", json.dumps(user))))
                self.db.commit()
                self.session = secrets.token_hex(10)
                self.lamp, self.ends, self.went_offline = False, None, None
                self.extended, self.ever_worked = False, False
                self.log(f"{user} · 现场签到成功")
            elif action in ("lamp", "extend", "end"):
                if user != self.owner or data.get("session") != self.session:
                    raise RuleError("工位未签到，或本次使用权已结束。")
                if action == "lamp":
                    value = data.get("on")
                    if type(value) is not bool:
                        raise RuleError("请提供明确的开关状态。")
                    if self.lamp is not value:
                        self.lamp = self.device.lamp(value)
                        if self.lamp is not value:
                            self.start_release("灯控执行异常")
                            raise RuleError("台灯没有确认执行，已锁定工位并尝试安全关灯。")
                        self.log(f"{user} · 台灯{'开启' if value else '关闭'}")
                    result = self.lamp
                    self.tick()
                    if self.lamp is not result:
                        raise RuleError("控制后工位状态已改变，请刷新。")
                elif action == "extend":
                    if self.phase != "warning" or self.extended or self.went_offline is not None:
                        raise RuleError("当前无可用延时。")
                    self.extended = True
                    self.ends += self.cfg["extend_s"]
                    self.alert(user, "已延时一次。")
                else:
                    self.start_release("主动签退")
            else:
                raise RuleError("操作无效。")
            self.tick()

    def view(self, user):
        with self.lock:
            self.tick()
            deadline = self.ends
            now = self.went_offline if self.went_offline is not None else self.clock()
            out = dict(phase=self.phase, label=LABELS[self.phase], owner=self.owner,
                       queue=list(self.queue), lamp=self.lamp, lux=self.lux, sensor=self.sensor_ready(),
                       remaining=max(0, math.ceil(deadline - now)) if deadline is not None else None,
                       hold=self.went_offline is not None, alert=self.alerts.get(user), device=self.device.ready,
                       canExtend=self.owner == user and self.phase == "warning" and not self.extended and self.went_offline is None,
                       mode=self.cfg["mode"], feedback=getattr(self.device, "feedback", False), mock=self.cfg["light_source"] == "demo", env=getattr(self.device, "environment", None), history=list(self.samples), screen=self.displayed[0] if self.displayed else None)
            if self.owner == user:
                out["session"] = self.session
            if user == "admin":
                out["events"] = self.db.execute("SELECT ts, detail FROM events ORDER BY id DESC LIMIT 35").fetchall()
                if self.cfg["mode"] == "demo":
                    out["demoCode"] = self.code
            return out
