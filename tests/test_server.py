import http.client
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from middlepulse.health import tls_context
from middlepulse.scheduler import MonitorManager
from middlepulse.server import PulseServer
from middlepulse.store import Store


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix="pulse-test-",dir=Path.cwd())
        self.store=Store(self.tmp.name)
        self.manager=MonitorManager(self.store,tls_context())
        self.server=PulseServer(("127.0.0.1",0),self.manager,self.store)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.manager.start()
        self.port=self.server.server_port

    def tearDown(self):
        self.manager.close();self.server.shutdown();self.server.server_close();self.thread.join();self.tmp.cleanup()

    def request(self,method,path,payload=None,headers=None):
        connection=http.client.HTTPConnection("127.0.0.1",self.port,timeout=6)
        try:
            h={} if headers is None else headers.copy()
            body=None
            if payload is not None:
                body=json.dumps(payload)
                h.setdefault("Content-Type","application/json")
                h.setdefault("X-Middleware-Pulse","1")
            connection.request(method,path,body=body,headers=h)
            response=connection.getresponse()
            return response.status,dict(response.getheaders()),response.read()
        finally:connection.close()

    def post(self,path,body):
        status,_,raw=self.request("POST",path,body);return status,json.loads(raw)

    def test_static_security_headers(self):
        status,headers,body=self.request("GET","/")
        self.assertEqual(status,200)
        self.assertIn(b"Middleware Pulse",body)
        self.assertIn("frame-ancestors 'none'",headers["Content-Security-Policy"])
        self.assertEqual(headers["Cache-Control"],"no-store")

    def test_host_and_origin_guards(self):
        status,_,_=self.request("GET","/api/state",headers={"Host":"example.invalid"})
        self.assertEqual(status,403)
        status,_,_=self.request("POST","/api/demo",{},{"Origin":"https://example.invalid"})
        self.assertEqual(status,403)

    def test_required_request_header(self):
        status,_,_=self.request("POST","/api/demo",{},{"X-Middleware-Pulse":"incorrect"})
        self.assertEqual(status,415)

    def test_create_edit_pause_delete(self):
        status,m=self.post("/api/monitors",{"name":"Local demo","url":f"http://127.0.0.1:{self.port}/demo/healthy"})
        self.assertEqual(status,201)
        mid=m["id"]
        self.assertEqual(self.post("/api/monitor/enabled",{"id":mid,"enabled":False})[0],200)
        status,edited=self.post("/api/monitor/update",{"id":mid,"config":{"name":"Changed","url":f"http://127.0.0.1:{self.port}/demo/slow"}})
        self.assertEqual(status,200)
        self.assertEqual(edited["revision"],2)
        self.assertEqual(self.post("/api/monitor/delete",{"id":mid})[0],400)
        self.assertEqual(self.post("/api/monitor/delete",{"id":mid,"confirm_delete":True})[0],200)
        self.assertIsNone(self.store.get(mid))

    def test_demo_live_checks_and_csv(self):
        self.assertEqual(self.post("/api/demo",{})[1]["created"],3)
        self.assertEqual(self.post("/api/demo",{})[1]["created"],0)
        until=time.monotonic()+6
        while time.monotonic()<until:
            snapshot=self.manager.snapshot()
            if snapshot["summary"]["samples_24h"]==3:break
            time.sleep(.05)
        self.assertEqual(snapshot["summary"]["up"],1)
        self.assertEqual(snapshot["summary"]["degraded"],1)
        self.assertEqual(snapshot["summary"]["down"],1)
        status,headers,raw=self.request("GET","/api/export")
        self.assertEqual(status,200)
        self.assertIn("attachment",headers["Content-Disposition"])
        self.assertIn(b"unexpected-status",raw)

    def test_invalid_url(self):
        status,_=self.post("/api/monitors",{"name":"Bad","url":"file:///etc/passwd"})
        self.assertEqual(status,400)

    def test_cli_check(self):
        for path, code, health in [("healthy", 0, "up"), ("unavailable", 1, "down")]:
            result = subprocess.run([sys.executable, "-m", "middlepulse", "check",
                f"http://127.0.0.1:{self.port}/demo/{path}", "--format", "json"],
                capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertEqual(json.loads(result.stdout)["status"], health)
