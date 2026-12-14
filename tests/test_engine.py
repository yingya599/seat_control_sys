import json
from pathlib import Path
import tempfile
import unittest

from devices import DemoDevice
from engine import RuleError, Seat


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.t = 1
        cfg = json.loads((Path(__file__).resolve().parents[1] / 'settings.json').read_text())
        self.device = DemoDevice()
        self.location = tempfile.TemporaryDirectory()
        self.addCleanup(self.location.cleanup)
        self.seat = Seat(cfg, self.device, Path(self.location.name) / 'events.db', lambda: self.t)
        self.addCleanup(self.seat.db.close)
        self.reading(65)
        self.seat.tick()

    def reading(self, lux, seconds=3):
        for _ in range(seconds):
            self.t += 1
            self.seat.sample(lux)
            self.seat.tick()

    def checkin(self, user='A'):
        self.seat.act(user,'join',{})
        self.seat.act(user,'arrive',{})
        self.assertIsNone(self.seat.view(user).get('demoCode'))
        code = self.seat.view('admin')['demoCode']
        with self.assertRaises(RuleError):
            self.seat.act(user,'checkin',{'code':'incorrect'})
        self.seat.act(user,'checkin',{'code':code})
        self.assertIsNone(self.seat.view(user)['alert'])
        return self.seat.view(user)['session']

    def test_permission_rescue_release_and_handoff(self):
        with self.assertRaises(RuleError):
            self.seat.act('A','lamp',{'on': True})
        session = self.checkin()
        self.seat.act('B','join',{})
        with self.assertRaises(RuleError):
            self.seat.act('B','lamp',{'on':True,'session':session})
        self.seat.act('A','lamp',{'on':True,'session':session})
        self.reading(400)
        self.assertEqual(self.seat.phase, 'working')
        self.seat.act('A','lamp',{'on':False,'session':session})
        self.reading(55, 16)
        self.assertEqual(self.seat.phase, 'warning')
        self.seat.act('A','lamp',{'on':True,'session':session})
        self.reading(400)
        self.assertEqual(self.seat.phase, 'working')
        self.assertIsNone(self.seat.view('A')['alert'])
        self.seat.act('A','lamp',{'on':False,'session':session})
        self.reading(55, 31)
        self.assertEqual(self.seat.phase, 'invited')
        self.assertFalse(self.device.on)
        self.assertEqual(self.seat.displayed[0], 'OFF')
        with self.assertRaises(RuleError):
            self.seat.act('A','lamp',{'on':True,'session':session})
        self.seat.act('B','arrive',{})
        self.seat.act('B','checkin',{'code':self.seat.view('admin')['demoCode']})
        self.assertEqual(self.seat.owner,'B')

    def test_offline_and_extend(self):
        session = self.checkin()
        self.reading(65,16)
        self.assertEqual(self.seat.phase,'warning')
        self.t += 11
        self.seat.tick()
        self.t += 60
        self.seat.tick()
        self.assertTrue(self.seat.view('A')['hold'])
        self.assertEqual(self.seat.owner,'A')
        self.reading(65)
        self.seat.act('A','extend',{'session':session})
        with self.assertRaises(RuleError):
            self.seat.act('A','extend',{'session':session})
        self.reading(65, 25)
        self.assertIsNone(self.seat.owner)

    def test_off_failure_holds_next_arrival(self):
        session = self.checkin()
        self.seat.act('B','join',{})
        self.device.lamp = lambda wanted: None
        self.seat.act('A','end',{'session':session})
        self.assertEqual(self.seat.phase,'fault')
        self.assertIsNone(self.seat.owner)
        with self.assertRaises(RuleError):
            self.seat.act('B','arrive',{})
        self.device.lamp = lambda wanted: wanted
        self.t += 3
        self.seat.tick()
        self.assertEqual(self.seat.phase,'invited')


if __name__ == '__main__':
    unittest.main()
