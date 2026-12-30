import csv
import io
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from middlepulse.health import utc_now, tls_context
from middlepulse.store import Store
from middlepulse.scheduler import MonitorManager


def result(status="up", available=True):
    return {"checked_at":utc_now(),"status":status,"available":available,"http_status":200 if available else 503,
            "latency_ms":12.3,"tls_expires_at":None,"tls_days_remaining":None,"reason":"Synthetic result","error_kind":None}


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix="pulse-test-",dir=Path.cwd())
        self.store=Store(self.tmp.name)

    def tearDown(self):self.tmp.cleanup()

    def add(self,name="Demo"):
        return self.store.add({"name":name,"url":"http://localhost/health"})

    def test_persistence_and_sample_availability(self):
        m=self.add()
        for status,available in [("up",True),("degraded",True),("down",False)]:
            self.assertTrue(self.store.record(m,result(status,available)))
        reopened=Store(self.tmp.name)
        snapshot=reopened.snapshot()
        self.assertEqual(snapshot["summary"]["total"],1)
        self.assertEqual(snapshot["summary"]["samples_24h"],3)
        self.assertAlmostEqual(snapshot["summary"]["availability_pct"],66.67)
        self.assertEqual(snapshot["summary"]["down"],1)
        self.assertEqual(len(reopened.history(m["id"])["checks"]),3)

    def test_config_revisions_and_stale_checks(self):
        m=self.add()
        self.store.record(m,result())
        changed=self.store.update(m["id"],{"name":"New","url":"http://localhost/other"})
        self.assertEqual(changed["revision"],2)
        self.assertEqual(self.store.snapshot()["summary"]["pending"],1)
        self.assertFalse(self.store.record(m,result()))
        self.assertEqual(self.store.history(m["id"])["checks"],[])
        self.assertTrue(self.store.record(changed,result("down",False)))
        self.assertEqual(self.store.snapshot()["summary"]["samples_24h"],1)

    def test_name_interval_edit_does_not_reset(self):
        m=self.add();self.store.record(m,result())
        edited=self.store.update(m["id"],{"name":"Renamed","url":m["url"],"interval_seconds":120})
        self.assertEqual(edited["revision"],1)
        self.assertEqual(self.store.snapshot()["summary"]["up"],1)

    def test_pause_and_delete(self):
        m=self.add();self.store.record(m,result());self.store.set_enabled(m["id"],False)
        self.assertEqual(self.store.snapshot()["summary"]["paused"],1)
        self.assertEqual(self.store.due_monitors(),[])
        self.assertTrue(self.store.delete(m["id"]))
        self.assertEqual(self.store.snapshot()["summary"]["total"],0)
        self.assertFalse(self.store.record(m,result()))
        self.assertIsNone(self.store.history(m["id"]))

    def test_retention(self):
        m=self.add()
        with patch("middlepulse.store.MAX_HISTORY",3):
            for _ in range(5): self.store.record(m,result())
        self.assertEqual(len(self.store.history(m["id"])["checks"]),3)

    def test_csv_formula_guard_and_current_revision(self):
        m=self.add("=HYPERLINK(demo)")
        self.store.record(m,result())
        rows=list(csv.DictReader(io.StringIO(self.store.export_csv())))
        self.assertTrue(rows[0]["name"].startswith("'="))
        edited=self.store.update(m["id"],{"name":"Demo","url":"http://localhost/changed"})
        self.assertEqual(list(csv.DictReader(io.StringIO(self.store.export_csv()))),[])
        self.store.record(edited,result())
        self.assertEqual(len(list(csv.DictReader(io.StringIO(self.store.export_csv(m["id"]))))),1)

    def test_monitor_limit(self):
        with patch("middlepulse.store.MAX_MONITORS",1):
            self.add()
            with self.assertRaisesRegex(ValueError,"Limit"): self.add()


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix="pulse-test-",dir=Path.cwd())
        self.store=Store(self.tmp.name)
        self.start=threading.Event();self.release=threading.Event()
        self.calls=[]
        def fake(m,context=None):
            self.calls.append(m["id"]);self.start.set();self.release.wait(3);return result()
        self.manager=MonitorManager(self.store,tls_context(),check_fn=fake)

    def tearDown(self):
        self.release.set();self.manager.close();self.tmp.cleanup()

    def add(self):return self.store.add({"name":"Demo","url":"http://localhost/health"})

    def wait_complete(self,mid):
        limit=time.monotonic()+3
        while time.monotonic()<limit:
            if self.store.history(mid)["checks"] and not self.manager.snapshot()["running_checks"]:return
            time.sleep(.025)
        self.fail("Check did not complete.")

    def test_deduplication_and_cooldown(self):
        m=self.add()
        self.assertEqual(self.manager.check_now(m["id"]),"started")
        self.assertTrue(self.start.wait(2))
        self.assertEqual(self.manager.check_now(m["id"]),"already-running")
        self.release.set();self.wait_complete(m["id"])
        self.assertEqual(self.manager.check_now(m["id"]),"cooldown")
        self.manager.tick()
        self.assertEqual(len(self.calls),1)

    def test_paused_not_scheduled_manual_allowed(self):
        m=self.add();self.store.set_enabled(m["id"],False)
        self.manager.tick();self.assertEqual(self.calls,[])
        self.assertEqual(self.manager.check_now(m["id"]),"started")
        self.release.set();self.wait_complete(m["id"])

    def test_concurrency_cap(self):
        monitors=[self.add() for _ in range(5)]
        for m in monitors[:4]:self.assertEqual(self.manager.check_now(m["id"]),"started")
        self.assertEqual(self.manager.check_now(monitors[4]["id"]),"busy")

    def test_tick_due_new_endpoint(self):
        m=self.add();self.manager.tick()
        self.assertTrue(self.start.wait(2));self.release.set();self.wait_complete(m["id"])
        self.assertEqual(self.calls,[m["id"]])
