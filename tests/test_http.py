"""Exercise the same HTTP surface used by the mobile and administrator pages."""
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from http.cookiejar import CookieJar
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from threading import Barrier
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPCookieProcessor, ProxyHandler, Request
import unittest

ROOT = Path(__file__).resolve().parents[1]


def browser(jar=None):
    return build_opener(ProxyHandler({}), HTTPCookieProcessor(jar if jar is not None else CookieJar()))


class HTTPFlow(unittest.TestCase):
    def test_two_users_complete_release_and_handoff(self):
        self.run_scenario(self.exercise_handoff)

    def test_only_one_login_per_user_and_logout_allows_transfer(self):
        self.run_scenario(self.exercise_login)

    def run_scenario(self, scenario):
        cfg = json.loads((ROOT/'settings.json').read_text())
        with socket.socket() as listener:
            listener.bind(('127.0.0.1',0))
            port = listener.getsockname()[1]
        cfg.update(host='127.0.0.1',web_port=port,idle_s=3,warn_s=3,arrival_s=15)
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)
            (path/'config.json').write_text(json.dumps(cfg))
            process = subprocess.Popen([sys.executable,str(ROOT/'app.py'),'--config',str(path/'config.json'),
                                        '--db',str(path/'demo.db')],stdout=subprocess.DEVNULL)
            try:
                self.exercise(port, scenario)
            finally:
                process.terminate()
                process.wait(timeout=4)

    def exercise(self, port, scenario):
        base=f'http://127.0.0.1:{port}'
        def req(browser,path,data=None, expected=200):
            payload = None if data is None else json.dumps(data).encode()
            request=Request(base+path,payload,{'Content-Type':'application/json'})
            try:
                answer=browser.open(request, timeout=2)
            except HTTPError as error:
                answer=error
            with answer:
                if expected is None:
                    return answer.status, json.load(answer)
                self.assertEqual(answer.status, expected)
                return json.load(answer)
        def until(callback, limit=9):
            end=time.monotonic()+limit
            while time.monotonic()<end:
                try:
                    result=callback()
                    if result:
                        return result
                except (URLError, TimeoutError):
                    pass
                time.sleep(.13)
            self.fail("Requested condition did not occur.")
        client = browser()
        until(lambda:req(client,'/api/state',expected=401))
        scenario(req, until)

    def exercise_handoff(self, req, until):
        a, b, admin = [browser() for _ in range(3)]
        for client,user,password in ((a,'A','seat-a'),(b,'B','seat-b'),(admin,'admin','seat-admin')):
            req(client,'/api/login',dict(user=user,password=password))
        def act(browser, name, expected=200, **kwargs):
            return req(browser,'/api/action',dict(action=name,**kwargs),expected)
        def phase(browser, expected):
            def match():
                result = req(browser, '/api/state')
                return result if result['phase'] == expected else None
            return until(match)
        act(a,'lamp',409,on=True)
        act(a,'join')
        act(a,'arrive')
        code=req(admin,'/api/state')['demoCode']
        self.assertNotIn('demoCode',req(a,'/api/state'))
        session=act(a,'checkin',code=code)['session']
        act(b,'join')
        act(b,'lamp',409,on=True,session=session)
        act(a,'lamp',on=True,session=session)
        phase(a,'working')
        act(a,'lamp',on=False,session=session)
        warning=phase(a,'warning')
        self.assertIn('第一次',warning['alert']['text'])
        self.assertEqual(phase(b,'invited')['queue'],['B'])
        act(a,'lamp',409,on=True,session=session)
        act(b,'arrive')
        new_code=req(admin,'/api/state')['demoCode']
        phase(b,'code')
        result=act(b,'checkin',code=new_code)
        self.assertEqual(result['owner'],'B')
        self.assertTrue(req(admin,'/api/events'))

    def exercise_login(self, req, _until):
        jars = [CookieJar(), CookieJar()]
        clients = [browser(jar) for jar in jars]
        barrier = Barrier(2)
        credentials = {'user': 'A', 'password': 'seat-a'}

        def attempt_login(client):
            barrier.wait(timeout=2)
            return req(client, '/api/login', credentials, expected=None)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt_login, clients))
        self.assertCountEqual([status for status, _ in results], [200, 409])
        winner_index = next(index for index, (status, _) in enumerate(results) if status == 200)
        winner, denied = clients[winner_index], clients[1 - winner_index]
        self.assertIn('其他设备', results[1 - winner_index][1]['error'])
        req(denied, '/api/state', expected=401)
        req(denied, '/api/login', {**credentials, 'password': 'wrong'}, expected=403)

        # A repeated login with the same cookie leaves the current session usable.
        req(winner, '/api/login', credentials)
        b, admin = browser(), browser()
        req(b, '/api/login', {'user': 'B', 'password': 'seat-b'})
        req(denied, '/api/login', {'user': 'B', 'password': 'seat-b'}, expected=409)
        req(admin, '/api/login', {'user': 'admin', 'password': 'seat-admin'})
        req(winner, '/api/action', {'action': 'join'})
        req(winner, '/api/action', {'action': 'arrive'})
        code = req(admin, '/api/state')['demoCode']
        usage_session = req(winner, '/api/action', {'action': 'checkin', 'code': code})['session']
        lamp_action = {'action': 'lamp', 'on': True, 'session': usage_session}
        self.assertTrue(req(winner, '/api/action', lamp_action)['lamp'])
        req(b, '/api/action', {'action': 'join'})

        old_jar = CookieJar()
        for cookie in jars[winner_index]:
            old_jar.set_cookie(copy(cookie))
        old_browser = browser(old_jar)
        req(winner, '/api/logout', {})
        req(denied, '/api/login', credentials)
        req(old_browser, '/api/state', expected=401)
        req(old_browser, '/api/action', {**lamp_action, 'on': False}, expected=401)
        req(old_browser, '/api/logout', {}, expected=401)
        state = req(denied, '/api/state')
        self.assertEqual(state['owner'], 'A')
        self.assertEqual(state['session'], usage_session)
        self.assertTrue(state['lamp'])
        self.assertEqual(state['queue'], ['B'])


if __name__ == '__main__':
    unittest.main()
