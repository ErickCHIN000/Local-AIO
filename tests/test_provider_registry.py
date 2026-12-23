"""Provider-registration tests: entirely isolated, no live Hermes/config reads."""
import copy
import pathlib
import runpy
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]


class Conflict(RuntimeError):
    pass


class Store:
    def __init__(self):
        self.config = {"providers": {"favorite": {"name": "Personal"}}, "other": "original"}
        self.version = 0
        self.conflict = None
        self.calls = 0

    def cas_version(self):
        return self.version

    def read_unbuffered(self):
        return copy.deepcopy(self.config)

    def patch_keys(self, *, set_keys, unset_keys, expected_version):
        self.calls += 1
        if self.conflict:
            action, self.conflict = self.conflict, None
            action(self.config)
            self.version += 1
        if self.version != expected_version:
            raise Conflict()
        for path, value in set_keys.items():
            assert path.startswith("providers.local-aio-")
            self.config["providers"][path.split(".", 1)[1]] = copy.deepcopy(value)
        for path in unset_keys:
            assert path.startswith("providers.local-aio-")
            self.config["providers"].pop(path.split(".", 1)[1], None)
        self.version += 1


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="aio-registry-test-")
        self.addCleanup(self.tmp.cleanup)
        self.store = Store()
        constants = types.ModuleType("hermes_constants")
        constants.get_hermes_home = lambda: self.tmp.name
        backend = types.ModuleType("hermes_cli.config_backend")
        backend.ConfigVersionConflictError = Conflict
        storemod = types.ModuleType("hermes_cli.config_store")
        storemod.ConfigStore = types.SimpleNamespace(active=lambda: self.store)
        mocks = patch.dict(sys.modules, {"hermes_constants": constants,
            "hermes_cli": types.ModuleType("hermes_cli"),
            "hermes_cli.config_backend": backend, "hermes_cli.config_store": storemod})
        mocks.start()
        self.addCleanup(mocks.stop)
        self.m = runpy.run_path(str(ROOT / "runtime/provider_registry.py"))
        self.g = self.m["sync"].__globals__
        self.g["inference_key"] = lambda data, key: "fixture-key-" + key
        self.records = {}

    def engine(self, key="strata", installed=True, models=None, warnings=()):
        return self.m["sync_engine"](self.store, key, installed, models or {}, warnings)

    def old(self, key="strata", models=None):
        self.engine(key, models=models)

    def test_merge_preserves_external_write(self):
        self.store.conflict = lambda c: c.update(other="concurrent")
        self.engine(models={"demo": {"context_length": 123}})
        self.assertEqual(self.store.config["other"], "concurrent")
        self.assertEqual(self.store.config["providers"]["favorite"], {"name": "Personal"})
        self.assertEqual(self.store.calls, 2)

    def test_conflicting_owner_change_not_overwritten(self):
        pid = "local-aio-strata"
        self.store.conflict = lambda c: c["providers"].update({pid: {"name": "My own"}})
        with self.assertRaisesRegex(ValueError, "user-managed"):
            self.engine()
        self.assertEqual(self.store.config["providers"][pid], {"name": "My own"})

    def test_uninstall_only_own(self):
        self.old()
        self.engine(installed=False)
        self.assertEqual(self.store.config["providers"], {"favorite": {"name": "Personal"}})
        self.store.config["providers"]["local-aio-strata"] = {
            "name": "My local relay", "base_url": "http://127.0.0.1:18281/v1"}
        with self.assertRaisesRegex(ValueError, "user-managed"):
            self.engine(installed=False)

    def test_partial_scan_preserves_entries(self):
        self.old(models={"previous": {"context_length": 16}})
        self.engine(models={"next": {"context_length": 32}}, warnings=["disk unavailable"])
        models = self.store.config["providers"]["local-aio-strata"]["models"]
        self.assertEqual(set(models), {"previous", "next"})
        self.engine(models={"next": {"context_length": 32}})
        self.assertEqual(set(self.store.config["providers"]["local-aio-strata"]["models"]), {"next"})

    def test_scan_error_isolated_and_duplicate_install_not_removed(self):
        self.old()
        def installations(key):
            return [1, 2] if key == "strata" else [1]
        def scan(key):
            if key == "basalt":
                raise OSError("missing disk")
            return {"models": [], "warnings": []}
        self.g["lifecycle"] = types.SimpleNamespace(rows=installations)
        self.g["library"] = types.SimpleNamespace(scan=scan)
        result = self.m["sync"](ensure_relay=lambda key: None)
        self.assertIn("Multiple", result["strata"]["error"])
        self.assertIn("missing disk", result["basalt"]["error"])
        self.assertEqual(result["llama-cpp"]["configs"], 0)
        self.assertIn("local-aio-strata", self.store.config["providers"])
        self.assertIn("local-aio-llama-cpp", self.store.config["providers"])

    def test_scan_once_per_installed_engine(self):
        calls = []
        self.g["lifecycle"] = types.SimpleNamespace(rows=lambda key: [1])
        def scan(key):
            calls.append(key)
            return {"models": [], "warnings": []}
        self.g["library"] = types.SimpleNamespace(scan=scan)
        self.m["sync"](ensure_relay=lambda key: None)
        self.assertCountEqual(calls, ["strata", "basalt", "llama-cpp"])


    def test_relay_failure_removes_only_aio_entry(self):
        self.old()
        self.g["lifecycle"] = types.SimpleNamespace(rows=lambda key: [1])
        self.g["library"] = types.SimpleNamespace(scan=lambda key: {"models": [], "warnings": []})
        def bind(key):
            if key == "strata":
                raise OSError("foreign port")
        result = self.m["sync"](ensure_relay=bind)
        self.assertIn("port conflict", result["strata"]["error"])
        self.assertNotIn("local-aio-strata", self.store.config["providers"])
        self.assertEqual(self.store.config["providers"]["local-aio-basalt"]["api_key"], "fixture-key-basalt")
        self.assertNotIn("api_key", result["basalt"])

    def test_legacy_entry_migrates_to_local_key(self):
        self.old()
        entry = self.store.config["providers"]["local-aio-strata"]
        entry.pop("api_key")
        self.engine()
        self.assertEqual(self.store.config["providers"]["local-aio-strata"]["api_key"], "fixture-key-strata")
        self.store.config["providers"]["local-aio-strata"]["api_key"] = "user-key"
        with self.assertRaisesRegex(ValueError, "user-managed"):
            self.engine(installed=False)

    def test_known_provider_and_exact_endpoint(self):
        find = self.m["find_key"]
        url = self.m["base_url"]("strata")
        self.assertEqual(find("custom:local-aio-strata", url), "strata")
        self.assertEqual(find("local-aio-strata", url), "strata")
        self.assertIsNone(find("my-provider", url))
        self.assertIsNone(find("local-aio-strata", url + "/extra"))

    def test_unsupported_strata_not_registered(self):
        self.g["lifecycle"] = types.SimpleNamespace(rows=lambda key: [1] if key=="strata" else [])
        self.g["library"] = types.SimpleNamespace(scan=lambda key: {"models": [
            {"path": "other.strata", "configs": [{"valid": True}]}], "warnings": []})
        result = self.m["sync"](ensure_relay=lambda key: None)
        self.assertEqual(result["strata"]["configs"], 0)
        self.assertTrue(result["strata"]["warnings"])

if __name__ == "__main__":
    unittest.main()
