"""Update/uninstall admission lease tests without a real runtime."""
from pathlib import Path
import runpy
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
Lifecycle = runpy.run_path(str(ROOT/"runtime/lifecycle.py"))["Lifecycle"]
acquire = runpy.run_path(str(ROOT/"runtime/operation_lock.py"))["acquire"]

class InstallerError(Exception):
    pass

class Idle:
    def installed(self, root=None):return []
    def status(self):
        return {"installed": [], "job": {"state":"idle"}}

class LifecycleLeaseTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix="aio-lifecycle-test-")
        self.addCleanup(self.temp.cleanup)
        self.data=Path(self.temp.name).resolve()
        self.job={"state":"idle"}
        self.status=lambda root=None:{"installed":[{"path":"fixture"}],"job":dict(self.job)}
        self.lifecycle=Lifecycle(ROOT,{"InstallerError":InstallerError,
            "require_windows":lambda:None,"status":self.status,
            "update_job":lambda **v:self.job.update(v)},{"strata":Idle(),"basalt":Idle()},data=self.data)

    def test_busy_request_blocks_before_unload(self):
        invoked=[]
        with acquire(self.data,"llama-cpp"):
            with self.assertRaises(InstallerError):
                self.lifecycle.start("llama-cpp","update",pre_action=lambda:invoked.append(True))
        self.assertEqual(invoked,[])

    def test_pre_action_failure_releases(self):
        def fail():
            raise ValueError("fixture")
        with self.assertRaises(InstallerError):
            self.lifecycle.start("llama-cpp","update",pre_action=fail)
        with acquire(self.data,"llama-cpp"):
            pass

    def test_lease_covers_pre_action_and_worker(self):
        started=threading.Event()
        release=threading.Event()
        def pre():
            with self.assertRaises(RuntimeError):
                acquire(self.data,"llama-cpp")
        def run(*args):
            started.set()
            release.wait(3)
        self.lifecycle.run=run
        try:
            result=self.lifecycle.start("llama-cpp","update",pre_action=pre)
            self.assertEqual(result["state"],"queued")
            self.assertTrue(started.wait(1))
            with self.assertRaises(RuntimeError):
                acquire(self.data,"llama-cpp")
        finally:
            release.set()
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            try:
                with acquire(self.data,"llama-cpp"):
                    return
            except RuntimeError:
                time.sleep(.05)
        self.fail("worker did not release update lease")

if __name__=="__main__":
    unittest.main()
