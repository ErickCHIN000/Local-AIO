"""Cross-process operation lock and credential filesystem regressions."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]/"runtime"
auth=runpy.run_path(str(ROOT/"relay_auth.py"))
locks=runpy.run_path(str(ROOT/"operation_lock.py"))


class OperationLockTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(prefix="aio-lock-test-")
        self.addCleanup(temp.cleanup)
        self.data=Path(temp.name)

    def test_lease_and_purpose_separation(self):
        lease=locks["acquire"](self.data,"strata")
        try:
            with self.assertRaises(RuntimeError):
                locks["acquire"](self.data,"strata")
            with locks["acquire"](self.data,"basalt"):pass
        finally:
            lease.close()
            lease.close()
        with locks["acquire"](self.data,"strata"):pass
        secret=auth["token"](self.data)
        self.assertEqual(secret,auth["token"](self.data))
        self.assertNotEqual(secret,auth["inference_key"](self.data,"strata"))
        self.assertNotEqual(auth["inference_key"](self.data,"strata"),auth["inference_key"](self.data,"basalt"))
        with self.assertRaises(ValueError):auth["token"](Path("relative"))
        with self.assertRaises(ValueError):locks["acquire"](self.data,"../unknown")

    def test_release_on_process_death(self):
        code="import runpy,sys,time; m=runpy.run_path(sys.argv[1]); lease=m['acquire'](sys.argv[2],'strata'); print('ready',flush=True); time.sleep(60)"
        p=subprocess.Popen([sys.executable,"-c",code,str(ROOT/"operation_lock.py"),str(self.data)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            self.assertEqual(p.stdout.readline().strip(),"ready")
            with self.assertRaises(RuntimeError):
                locks["acquire"](self.data,"strata")
        finally:
            p.terminate()
            p.communicate(timeout=10)
        with locks["acquire"](self.data,"strata"):pass

    def test_hardlinks_rejected(self):
        auth["token"](self.data)
        with locks["acquire"](self.data,"strata"):pass
        for path,call in ((self.data/"runtime-control-v2.key",lambda:auth["token"](self.data)),
                          (self.data/"operation-locks"/"strata.lock",lambda:locks["acquire"](self.data,"strata"))):
            alias=self.data/"linked"
            try:os.link(path,alias)
            except OSError as exc:self.skipTest(f"Cannot create fixture hardlink: {exc}")
            try:
                with self.assertRaises(ValueError):call()
            finally:alias.unlink()

    def test_linked_ancestors_rejected(self):
        target=self.data/"target"
        target.mkdir()
        link=self.data/"linked"
        try:link.symlink_to(target,target_is_directory=True)
        except OSError as exc:self.skipTest(f"Cannot create fixture symlink: {exc}")
        try:
            with self.assertRaises(ValueError):auth["token"](link)
            with self.assertRaises(ValueError):locks["acquire"](link,"strata")
        finally:link.unlink()
