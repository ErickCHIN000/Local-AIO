"""Read-only preset admission and isolated adapter-plan tests."""
import hashlib
import json
from pathlib import Path
import runpy
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
RUNTIME=ROOT/"runtime"
LIB=runpy.run_path(str(RUNTIME/"model_library.py"))
HF=runpy.run_path(str(RUNTIME/"model_hub.py"))
SETTINGS=runpy.run_path(str(RUNTIME/"settings.py"))["Settings"]
ADAPTERS={key:runpy.run_path(str(RUNTIME/file)) for key,file in
          {"strata":"serve_strata.py","basalt":"serve_basalt.py","llama-cpp":"serve_llama.py"}.items()}


class PresetTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(prefix="aio-preset-tests-")
        self.addCleanup(tmp.cleanup)
        self.folder=Path(tmp.name)
        self.settings=SETTINGS(self.folder/"hermes")
        self.models=self.folder/"models"
        self.models.mkdir()
        self.settings.save({"model_path":str(self.models),"split_paths":False})
        self.library=LIB["ModelLibrary"](self.settings,HF)
        self.runtime=self.folder/"runtimes"
        self.work=self.folder/"work"
        self.gguf=self.pack("model.gguf",b"GGUF")
        self.basalt=self.pack("model.basalt",b"BASALTMF")
        self.nano=self.pack("NemoChonk-Nano-Ultra.strata",b"STRATA\0")
        self.draft=self.pack("NemoChonk-Nano-DMTP5.strata",b"STRATA\0")
        self.tokenizer=self.models/"tokenizer"
        self.tokenizer.mkdir()
        for name in ("tokenizer.json","chat_template.jinja"):
            (self.tokenizer/name).write_text("{}",encoding="utf-8")

    def pack(self,name,magic):
        path=self.models/name
        path.write_bytes(magic+b"\0"*32)
        return path

    def config(self,key,opts):
        model=self.library.scan(key)["models"][0]
        self.library.create_config(key,model["id"],"Example")
        item=self.library.scan(key)["models"][0]["configs"][0]
        path=Path(item["path"])
        data=LIB["read_json"](path)
        data["runtime_options"]=opts
        LIB["atomic_json"](path,data)
        return model,path,data

    def update(self,path,data,opts):
        data["runtime_options"]=opts
        LIB["atomic_json"](path,data)
        return self.library.scan(data["provider"])["models"][0]["configs"][0]

    def assert_invalid(self,path,data,options,contains):
        item=self.update(path,data,options)
        self.assertFalse(item["valid"],options)
        self.assertIn(contains, item["error"])
        with self.assertRaises((ValueError,TypeError,OverflowError)):
            ADAPTERS[data["provider"]]["validate_config"](data)

    def test_creation_starter_defaults_and_existing_unchanged(self):
        expected = {
            "llama-cpp":{"ctx_size":32768,"gpu_layers":"auto","fit":True,
                         "vram_reserve_mib":6144,"vision":False,"draft":False},
            "basalt":{"max_context":32768,"gpu":0,"max_running":1,
                      "vram_reserve_mib":6144,"ram_reserve_mib":8192,
                      "vision":"off","spec":0},
            "strata":{"max_context":32768,"vram_gib":17.25,"ram_gib":50,
                      "vision":False,"draft":False,
                      "windows_job_commit_limit_bytes":70000000000,
                      "memory_guard":{"min_free_vram_mib":8192,
                                      "min_free_system_ram_mib":10240,
                                      "min_free_system_commit_mib":10240}}
        }
        for key,options in expected.items():
            with self.subTest(provider=key):
                model,old_path,old_data=self.config(key,{"max_context":16384})
                old_contents=old_path.read_bytes()
                result=self.library.create_config(key,model["id"],"Starter")
                row=next(m for m in result["models"] if m["id"]==model["id"])
                new=next(c for c in row["configs"] if c["name"]=="Starter")
                self.assertTrue(new["valid"],new)
                self.assertEqual(new["context_length"],32768)
                data=LIB["read_json"](Path(new["path"]))
                self.assertEqual(data["runtime_options"],options)
                self.assertEqual(ADAPTERS[key]["validate_config"](data),32768)
                self.assertEqual(old_path.read_bytes(),old_contents)
        self.assertFalse(self.work.exists())

    def test_basalt_options_and_context_alias(self):
        _,path,data=self.config("basalt",{"max-context":65536,"gpu":0,"kv":"nvfp4","expert-cache":"auto"})
        item=self.update(path,data,data["runtime_options"])
        self.assertTrue(item["valid"])
        self.assertEqual(item["context_length"],65536)
        for opts,err in [({"max_context":True},"must be an integer"),
                         ({"max-running":2},"must be an integer"),
                         ({"host":"0.0.0.0"},"Unsupported"),
                         ({"max-context":8192,"max_context":16384},"Duplicate"),
                         ({"gpu":"0,0"},"distinct"),
                         ({"memory_guard":{"unknown":0}},"memory_guard")]:
            self.assert_invalid(path,data,opts,err)

    def test_llama_options_and_sidecars(self):
        _,path,data=self.config("llama-cpp",{"ctx_size":65536,"gpu_layers":"auto","kv":"q8_0"})
        self.assertEqual(self.update(path,data,data["runtime_options"])["context_length"],65536)
        for opts,err in [({"ctx_size":True},"Context"),
                         ({"gpu_layers":3,"n_gpu_layers":4},"Conflicting GPU"),
                         ({"ubatch_size":1000,"batch_size":100},"Microbatch"),
                         ({"vision":True},"Vision requires"),
                         ({"vision":True,"mmproj":str(self.gguf)},"separate GGUF"),
                         ({"draft":{"type":"simple","path":str(self.basalt)}},"GGUF"),
                         ({"draft":0},"Draft options")]:
            self.assert_invalid(path,data,opts,err)

    def nano_options(self):
        return {"architecture":"nemochonk","backend":"cuda","engine_variant":"cuda13",
                "tested_engine_version":"0.1.88","tested_engine_build":"5e99cab09dee+cuda13.0-win-x86_64",
                "max_context":262144,"vram_gib":17.25,"ram_gib":50.0,"kv":"q8_0",
                "draft":{"type":"dmtp5","path":str(self.draft)},"tokenizer":str(self.tokenizer),
                "vision":False,"windows_job_commit_limit_bytes":70000000000,
                "memory_guard":{"min_free_vram_mib":8192,"min_free_system_ram_mib":10240,
                                "min_free_system_commit_mib":10240}}

    def test_exact_nano_profile_and_invalid_options(self):
        opts=self.nano_options()
        _,path,data=self.config("strata",opts)
        item=self.update(path,data,opts)
        self.assertTrue(item["valid"],item)
        self.assertEqual(item["context_length"],262144)
        parsed=ADAPTERS["strata"]["_validated"](data)
        self.assertEqual((parsed["start_vram"],parsed["start_ram"],parsed["start_commit"],parsed["cap"]),
                         (23000,66560,65536,70000000000))
        self.assertFalse(self.work.exists())
        for patch,err in [({"backend":"cpu"},"CUDA"),
                          ({"gpu":64},"gpu"),
                          ({"kv":[]},"KV"),
                          ({"vision":True},"Vision"),
                          ({"memory_guard":{"fake":1}},"memory_guard"),
                          ({"draft":{"type":"dmtp5","path":str(self.nano)}},"sidecar"),
                          ({"draft":{"type":"dmtp5","path":str(self.draft),"flags":"--help"}},"DMTP5"),
                          ({"tokenizer":str(self.models/"missing")},"tokenizer"),
                          ({"vram_gib":100000},"vram_gib")]:
            self.assert_invalid(path,data,{**opts,**patch},err)
        self.tokenizer.joinpath("chat_template.jinja").unlink()
        self.assert_invalid(path,data,opts,"chat_template.jinja")

    def test_invalid_envelope_not_offered(self):
        _,path,data=self.config("basalt",{})
        data["schema_version"]=True
        LIB["atomic_json"](path,data)
        self.assertIn("schema_version",self.library.scan("basalt")["models"][0]["configs"][0]["error"])
        data["schema_version"]=1
        data["config_id"]="abcdef012345"
        LIB["atomic_json"](path,data)
        self.assertIn("filename",self.library.scan("basalt")["models"][0]["configs"][0]["error"])
        path.write_text('{"schema_version": 1, "schema_version": 2}',encoding="utf-8")
        self.assertIn("Duplicate JSON key",self.library.scan("basalt")["models"][0]["configs"][0]["error"])

    def test_basalt_actual_plan(self):
        _,path,data=self.config("basalt",{"max_context":65536})
        install=self.runtime/"basalt"/"0.1"/"win"
        server=install/"bin"/"basalt.exe"
        for f in (server,install/".venv"/"Scripts"/"python.exe",install/"serve"/"server.py"):
            f.parent.mkdir(parents=True,exist_ok=True);f.touch()
        receipt={"provider":"basalt","tag":"0.1","server":"bin/basalt.exe"}
        (install/"aio-install.json").write_text(json.dumps(receipt),encoding="utf-8")
        info={"path":str(install),"tag":"0.1","server":str(server)}
        adapter=ADAPTERS["basalt"]
        self.assertEqual(adapter["validate_config"](data,self.runtime,info),65536)
        self.assertFalse(self.work.exists())
        result=adapter["build"](self.runtime,info,data,18000,self.work)
        native=json.loads(Path(result["command"][3]).read_text())
        self.assertEqual(native["models"][0]["max-context"],65536)
        self.assertEqual(native["models"][0]["max-running"],1)

    def test_llama_actual_plan(self):
        _,path,data=self.config("llama-cpp",{"ctx_size":65536,"threads":8})
        install=self.runtime/"llama-cpp"/"release"/"cuda"
        install.mkdir(parents=True)
        server=install/"llama-server.exe";server.touch()
        (install/"aio-install.json").write_text(json.dumps({"server":server.name,"variant":"cuda"}))
        info={"path":str(install),"server":str(server)}
        adapter=ADAPTERS["llama-cpp"]
        self.assertEqual(adapter["validate_config"](data,self.runtime,info),65536)
        plan=adapter["build"](self.runtime,info,data,18001,self.work)
        self.assertEqual(plan["command"][plan["command"].index("--ctx-size")+1],"65536")
        self.assertEqual(plan["min_free_vram_mib"],6144)

    def test_strata_runtime_missing_and_actual_plan(self):
        opts=self.nano_options()
        opts["tested_engine_build"]="fixture+cuda13.0-win-x86_64"
        _,path,data=self.config("strata",opts)
        install=self.runtime/"strata"/"0.1"/"win"
        install.mkdir(parents=True)
        (install/"aio-install.json").write_text('{"provider":"strata"}')
        for f in (install/"control"/"python"/"python.exe",install/"control"/"serve"/"server.py"):
            f.parent.mkdir(parents=True,exist_ok=True);f.touch()
        info={"path":str(install)}
        adapter=ADAPTERS["strata"]
        with self.assertRaisesRegex(ValueError,"compatible Nano"):
            adapter["validate_config"](data,self.runtime,info)
        engine=install/"engine"; engine.mkdir()
        exe=engine/"strata-nemochonk.exe";exe.write_bytes(b"native fixture")
        manifest={"id":"strata-nemochonk","platform":"windows-x86_64","backend":"cuda","build_id":opts["tested_engine_build"],
                  "entrypoint":exe.name,"files":[{"path":exe.name,"bytes":exe.stat().st_size,
                                                "sha256":hashlib.sha256(exe.read_bytes()).hexdigest()}]}
        (engine/"engine-component.json").write_text(json.dumps(manifest))
        self.assertEqual(adapter["validate_config"](data,self.runtime,info),262144)
        self.assertFalse(self.work.exists())
        plan=adapter["build"](self.runtime,info,data,18002,self.work)
        self.assertEqual(plan["job_limit_bytes"],70000000000)
        self.assertEqual(plan["min_start_free_vram_mib"],23000)
        native=json.loads((self.work/"strata-run.json").read_text())
        self.assertEqual(native["max_context"],262144)
        self.assertIn(str(self.draft.resolve()),native["args"])
        exe.write_bytes(b"native changed")
        with self.assertRaisesRegex(ValueError,"integrity"):
            adapter["build"](self.runtime,info,data,18002,self.work)


if __name__=="__main__":
    unittest.main()
