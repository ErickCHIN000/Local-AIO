"""Runtime persistence/migration regressions, no real runtime or Hermes data."""
import hashlib
import io
import json
import zipfile
import os
from pathlib import Path
import runpy
import tempfile
import time
import unittest

ROOT=Path(__file__).resolve().parents[1]/"runtime"


@unittest.skipUnless(os.name=="nt","Windows runtime lifecycle")
class RuntimeStorageTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(prefix="aio-storage-")
        self.addCleanup(temp.cleanup)
        self.base=Path(temp.name)
        self.root=self.base/"plugins"/"local-aio"
        self.data=self.base/"plugin-data"/"local-aio"
        self.root.mkdir(parents=True)
        self.data.mkdir(parents=True)
        (self.data/"settings.json").write_text("keep settings")
        (self.data/"models").mkdir()
        (self.data/"models"/"keep.gguf").write_text("keep model")
        self.llama=runpy.run_path(str(ROOT/"llama_cpp.py"))
        stable=runpy.run_path(str(ROOT/"stable_runtime.py"))["StableRuntime"]
        lifecycle=runpy.run_path(str(ROOT/"lifecycle.py"))["Lifecycle"]
        self.lc=lifecycle(self.root,self.llama,{k:stable(k,self.llama,self.root/k) for k in ("strata","basalt")},self.data)

    def fixture(self,key):
        if key=="llama-cpp":
            tag,variant,asset,files="b123","cpu-x64","llama-b123-bin-win-cpu-x64.zip",["llama-server.exe"]
            receipt={"cudart":False,"variant":variant}
        elif key=="strata":
            tag,variant,asset,files="v1.2.3","test-1.2.3-cuda","strata-test-1.2.3-windows-x86_64-cuda.tar.gz",["engine/strata-test.exe","control/python/python.exe","control/strata.py"]
            receipt={"provider":key,"required":files}
        else:
            tag,variant,asset,files="v1.2.3","x64","basalt-v1.2.3-windows-x64.zip",["project/bin/basalt.exe","project/.venv/Scripts/python.exe"]
            receipt={"provider":key,"required":files}
        old=self.root/key/tag/variant
        for name in files:
            path=old/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text("legacy-file")
        if key=="basalt":
            (old/"project/.venv/pyvenv.cfg").write_text("old absolute venv")
        receipt.update(tag=tag,asset=asset,server=files[0],sha256={asset:"a"*64})
        (old/"aio-install.json").write_text(json.dumps(receipt))
        return old

    def wait_job(self,key):
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            state=self.lc.status(key)["job"]
            if state["state"] in {"complete","failed"}:
                return state
            time.sleep(.05)
        self.fail("Lifecycle worker timed out")

    def assert_preserved(self):
        self.assertEqual((self.data/"settings.json").read_text(),"keep settings")
        self.assertEqual((self.data/"models"/"keep.gguf").read_text(),"keep model")

    def test_fresh_install_and_update_in_persistent_root(self):
        def build(tag):
            blob=io.BytesIO()
            with zipfile.ZipFile(blob,"w") as z:
                z.writestr("llama-server.exe",tag.encode())
            data=blob.getvalue()
            name=f"llama-{tag}-bin-win-cpu-x64.zip"
            return {"name":name,"type":"cpu-x64","size":len(data),
                    "digest":"sha256:"+hashlib.sha256(data).hexdigest(),
                    "url":self.llama["DOWNLOAD"]+"/"+tag+"/"+name,"cudart":None},data
        first,a=build("b123")
        second,b=build("b124")
        artifacts={first["url"]:a,second["url"]:b}
        self.llama["select_build"]=lambda *args:first
        self.llama["install"].__globals__["request"]=lambda url,accept:io.BytesIO(artifacts[url])
        self.lc.start("llama-cpp","install",tag="b123",asset=first["name"])
        state=self.wait_job("llama-cpp")
        self.assertEqual(state["state"],"complete",state)
        row=self.lc.one("llama-cpp")
        self.assertEqual(row["storage"],"persistent")
        self.assertTrue(Path(row["path"]).is_relative_to(self.data/"runtimes"))
        self.assertEqual(Path(row["server"]).read_bytes(),b"b123")
        self.lc.select_update=lambda *args:("b124",second,False)
        self.lc.start("llama-cpp","update")
        state=self.wait_job("llama-cpp")
        self.assertEqual(state["state"],"complete",state)
        self.assertFalse(Path(row["path"]).exists())
        self.assertEqual(Path(self.lc.one("llama-cpp")["server"]).read_bytes(),b"b124")
        self.assert_preserved()

    def test_durable_llama_and_strata_upgrade(self):
        for key in ("llama-cpp","strata"):
            old=self.fixture(key)
            self.assertEqual(self.lc.status(key)["storage"],"legacy")
            self.assertEqual(self.lc.adapter_root(key,self.lc.one(key)),self.root)
            called=[]
            self.lc.start(key,"migrate",pre_action=lambda:called.append("unload"))
            result=self.wait_job(key)
            self.assertEqual(result["state"],"complete",result)
            self.assertEqual(called,["unload"])
            row=self.lc.one(key)
            self.assertEqual(row["storage"],"persistent")
            self.assertEqual(self.lc.adapter_root(key,row),self.data/"runtimes")
            self.assertFalse(old.exists())
            backups=list((self.root/key).glob(".migrated-*"))
            self.assertEqual(len(backups),1)
            self.assertTrue((backups[0]/"aio-install.json").is_file())
            self.assertTrue(Path(row["server"]).is_file())
            # Simulate code-package replacement, keeping plugin-data.
            self.root.rename(self.base/"plugins"/"old-local-aio")
            self.root.mkdir()
            self.assertEqual(self.lc.status(key)["storage"],"persistent")
            self.assertEqual(self.lc.one(key)["path"],row["path"])
            # Remove durable runtime through runtime action, not models/settings.
            self.lc.start(key,"uninstall")
            self.assertEqual(self.wait_job(key)["state"],"complete")
            self.assertFalse(Path(row["path"]).exists())
            self.assert_preserved()
            # Restore original code location for next fixture.
            self.root.rmdir()
            (self.base/"plugins"/"old-local-aio").rename(self.root)

    def test_basalt_rebuild_failure_rollback_and_success(self):
        old=self.fixture("basalt")
        old_marker=(old/"aio-install.json").read_bytes()
        calls=[]
        def prepare(destination,hashes,sources):
            calls.append(destination)
            self.assertTrue(destination.is_relative_to(self.data/"runtimes"))
            self.assertTrue(old.is_dir())
            self.assertFalse((destination/"project/.venv").exists())
            self.assertFalse((destination/"aio-install.json").exists())
            if len(calls)==1:raise RuntimeError("fixture bootstrap failure")
            py=destination/"project/.venv/Scripts/python.exe"
            py.parent.mkdir(parents=True)
            py.write_text("new path")
            exe=destination/"project/bin/basalt.exe"
            return exe,[exe,py]
        self.lc.stable["basalt"].prepare_basalt=prepare
        self.lc.start("basalt","migrate")
        self.assertEqual(self.wait_job("basalt")["state"],"failed")
        self.assertEqual((old/"aio-install.json").read_bytes(),old_marker)
        self.assertFalse(calls[0].exists())
        self.assertEqual(self.lc.status("basalt")["storage"],"legacy")
        self.lc.start("basalt","migrate")
        self.assertEqual(self.wait_job("basalt")["state"],"complete")
        self.assertEqual(self.lc.status("basalt")["storage"],"persistent")
        self.assertFalse(old.exists())
        self.assertEqual((calls[-1]/"project/.venv/Scripts/python.exe").read_text(),"new path")
        self.assert_preserved()

    def junction(self,target,link):
        import _winapi
        link.parent.mkdir(parents=True,exist_ok=True)
        try:_winapi.CreateJunction(str(target),str(link))
        except OSError as exc:self.skipTest(f"Cannot make fixture junction: {exc}")
        self.assertTrue(link.is_junction())

    def test_basalt_generated_junction_ignored_for_migration(self):
        old=self.fixture("basalt")
        outside=self.base/"external-python"
        outside.mkdir()
        (outside/"sentinel").write_text("outside")
        self.junction(outside,old/".uv-python/cpython-fixture")
        unknown=old/"unexpected-link"
        self.junction(outside,unknown)
        self.lc.start("basalt","migrate")
        self.assertEqual(self.wait_job("basalt")["state"],"failed")
        self.assertTrue(old.exists())
        unknown.rmdir()
        def prepare(dest,hashes,sources):
            self.assertFalse((dest/".uv-python").exists())
            self.assertFalse((dest/"project/.venv").exists())
            py=dest/"project/.venv/Scripts/python.exe"
            py.parent.mkdir(parents=True)
            py.write_text("rebuilt")
            exe=dest/"project/bin/basalt.exe"
            return exe,[exe,py]
        self.lc.stable["basalt"].prepare_basalt=prepare
        self.lc.start("basalt","migrate")
        state=self.wait_job("basalt")
        self.assertEqual(state["state"],"complete",state)
        self.assertEqual((outside/"sentinel").read_text(),"outside")

    def test_retirement_junction_scope(self):
        old=self.fixture("basalt")
        outside=self.base/"outside"
        outside.mkdir()
        (outside/"sentinel").write_text("outside")
        link=old/".uv-python/external"
        self.junction(outside,link)
        self.lc.start("basalt","uninstall")
        self.assertEqual(self.wait_job("basalt")["state"],"failed")
        self.assertTrue(old.exists())
        link.rmdir()
        inside=old/"python-owned"
        inside.mkdir()
        (inside/"sentinel").write_text("inside")
        self.junction(inside,old/".uv-python/internal")
        self.lc.start("basalt","uninstall")
        state=self.wait_job("basalt")
        self.assertEqual(state["state"],"complete",state)
        self.assertFalse(old.exists())
        self.assertEqual((outside/"sentinel").read_text(),"outside")

    def test_collision_keeps_legacy_intact(self):
        old=self.fixture("llama-cpp")
        dest=self.data/"runtimes"/old.relative_to(self.root)
        dest.mkdir(parents=True)
        (dest/"keep.txt").write_text("do not overwrite")
        self.lc.start("llama-cpp","migrate")
        self.assertEqual(self.wait_job("llama-cpp")["state"],"failed")
        self.assertTrue(old.exists())
        self.assertEqual((dest/"keep.txt").read_text(),"do not overwrite")
        self.assert_preserved()
