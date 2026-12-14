"""Exercise the same HTTP surface used by the mobile and administrator pages."""
from http.cookiejar import CookieJar
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, HTTPCookieProcessor, ProxyHandler, Request
import unittest

ROOT = Path(__file__).resolve().parents[1]


class HTTPFlow(unittest.TestCase):
    def test_two_users_complete_release_and_handoff(self):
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
                self.exercise(port)
            finally:
                process.terminate()
                process.wait(timeout=4)

    def exercise(self, port):
        base=f'http://127.0.0.1:{port}'
        a,b,admin=[build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar())) for _ in range(3)]
        def req(browser,path,data=None, expected=200):
            payload = None if data is None else json.dumps(data).encode()
            request=Request(base+path,payload,{'Content-Type':'application/json'})
            try:
                answer=browser.open(request, timeout=2)
            except HTTPError as error:
                answer=error
            with answer:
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
        until(lambda:req(a,'/api/state',expected=401))
        for browser,user,password in ((a,'A','seat-a'),(b,'B','seat-b'),(admin,'admin','seat-admin')):
            req(browser,'/api/login',dict(user=user,password=password))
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


if __name__ == '__main__':
    unittest.main()
