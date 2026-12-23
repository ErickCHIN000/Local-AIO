"""Offline Model Hub security regressions; never access real HF or Hermes data."""

import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("aio_model_hub_fixture", ROOT / "runtime" / "model_hub.py")
hub = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hub)
REVISION = "0" * 40
PAYLOAD = b"ABCD"
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
BLOB = hashlib.sha1(b"blob 4\0" + PAYLOAD).hexdigest()


class Response(io.BytesIO):
    def __init__(self, content=PAYLOAD, status=200, headers=None):
        super().__init__(content)
        self.status = status
        self.headers = headers or {}


class ModelHubSecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.partial = self.root / "test.gguf.aio-part"
        self.settings = SimpleNamespace(data=self.root / "data")
        self.host = hub.ModelHub(self.settings)
        self.metadata = {"rfilename": "test.gguf", "size": len(PAYLOAD),
                         "lfs": {"sha256": DIGEST}}
        # Unexpected network usage is a test failure, never a live request.
        patcher = patch.object(hub, "request", side_effect=AssertionError("Unexpected network request"))
        self.network = patcher.start()
        self.addCleanup(patcher.stop)

    def transfer(self, have):
        self.host.transfer("fixture/model", REVISION, self.metadata, self.partial, have, 0)

    def mock_response(self, response):
        self.network.side_effect = None
        self.network.return_value = response

    def test_reserved_paths(self):
        for name in ("../foo.gguf", "folder/../foo.gguf", "file:ads.gguf", "/file.gguf",
                     r"a\b.gguf", "COM\u00b9.gguf", "LPT\u00b2.gguf", "NUL.gguf",
                     "CON .gguf", "CONIN$.gguf", "CONOUT$.gguf", "dir/file.gguf "):
            with self.subTest(name=name):
                self.assertFalse(hub.safe_name(name))
                with self.assertRaises(hub.HubError):
                    hub.guarded(self.root, name)
        self.assertEqual(hub.guarded(self.root, "dir/file.gguf"), self.root / "dir" / "file.gguf")
        if os.name == "nt":
            with self.assertRaises(hub.HubError):
                hub.local_path(r"\\server\share\models")
            with self.assertRaises(hub.HubError):
                hub.local_path(r"\\?\C:\models")

    def test_linked_ancestor_rejected(self):
        folder = self.root / "models"
        folder.mkdir()
        original = Path.lstat
        marker = SimpleNamespace(st_mode=folder.lstat().st_mode, st_file_attributes=0x400)
        with patch.object(Path, "lstat", lambda path: marker if path == folder else original(path)):
            with self.assertRaises(hub.HubError):
                hub.guarded(folder, "test.gguf")

    def test_fresh_download_and_hashes(self):
        self.mock_response(Response())
        self.transfer(0)
        self.assertEqual(self.partial.read_bytes(), PAYLOAD)
        self.assertTrue(hub.verify(self.partial, self.metadata))
        self.assertTrue(hub.verify(self.partial, {"size": len(PAYLOAD), "blobId": BLOB}))
        self.assertFalse(hub.verify(self.partial, {"size": len(PAYLOAD), "lfs": {"sha256": "0" * 64}}))
        with self.assertRaises(hub.HubError):
            hub.verify(self.partial, {"size": len(PAYLOAD)})

    def test_resume_range(self):
        self.partial.write_bytes(b"AB")
        self.mock_response(Response(b"CD", status=206, headers={"Content-Range": "bytes 2-3/4"}))
        self.transfer(2)
        self.assertEqual(self.partial.read_bytes(), PAYLOAD)
        self.assertEqual(self.network.call_args.args[1], {"Range": "bytes=2-"})

    def test_resume_restarts_if_server_ignores_range(self):
        self.partial.write_bytes(b"ZZ")
        self.mock_response(Response())
        self.transfer(2)
        self.assertEqual(self.partial.read_bytes(), PAYLOAD)

    def test_changed_staging_size_rejected_without_truncation(self):
        self.partial.write_bytes(b"ZZ")
        self.mock_response(Response())
        with self.assertRaises(hub.HubError):
            self.transfer(0)
        self.assertEqual(self.partial.read_bytes(), b"ZZ")

    def test_hardlink_rejected_native(self):
        outside = self.root / "outside.txt"
        outside.write_bytes(b"KEEP")
        try:
            os.link(outside, self.partial)
        except (OSError, NotImplementedError) as exc:
            self.skipTest("Native hardlink unavailable: " + type(exc).__name__)
        self.mock_response(Response())
        with self.assertRaises(hub.HubError):
            self.transfer(0)
        self.assertEqual(outside.read_bytes(), b"KEEP")

    def test_path_hardlink_count_rejected(self):
        self.partial.write_bytes(b"KEEP")
        st = self.partial.lstat()
        original = Path.lstat
        marker = SimpleNamespace(st_mode=st.st_mode, st_nlink=2,
                                 st_file_attributes=getattr(st, "st_file_attributes", 0))
        with patch.object(Path, "lstat", lambda path: marker if path == self.partial else original(path)):
            with self.assertRaises(hub.HubError):
                self.transfer(len(PAYLOAD))
        self.assertEqual(self.partial.read_bytes(), b"KEEP")

    def test_handle_hardlink_count_rejected_without_truncation(self):
        self.partial.write_bytes(b"KEEP")
        st = self.partial.lstat()
        marker = SimpleNamespace(st_mode=st.st_mode, st_nlink=2)
        self.mock_response(Response())
        with patch.object(hub.os, "fstat", return_value=marker):
            with self.assertRaises(hub.HubError):
                self.transfer(0)
        self.assertEqual(self.partial.read_bytes(), b"KEEP")

    def test_changed_handle_identity_rejected(self):
        self.partial.write_bytes(b"KEEP")
        st = self.partial.lstat()
        marker = SimpleNamespace(st_mode=st.st_mode, st_nlink=1,
                                 st_size=st.st_size, st_ino=st.st_ino + 1, st_dev=st.st_dev)
        self.mock_response(Response())
        with patch.object(hub.os, "fstat", return_value=marker):
            with self.assertRaises(hub.HubError):
                self.transfer(0)
        self.assertEqual(self.partial.read_bytes(), b"KEEP")

    def test_receipt_records_verified_sha256_and_existing_file_reuse(self):
        metadata = {"rfilename": "test.gguf", "size": len(PAYLOAD), "blobId": BLOB}
        selection = hub.group_variants([metadata], "llama-cpp")[0][0]["id"]
        args = ("llama-cpp", "fixture/model", REVISION, selection, [], str(self.root / "models"))
        self.mock_response(Response())
        with patch.object(hub, "info", return_value={"siblings": [metadata]}):
            self.host.run(*args)
            self.assertEqual(self.host.job["state"], "complete", self.host.job)
            receipts = list((self.settings.data / "downloads").glob("*.json"))
            self.assertEqual(len(receipts), 1)
            receipt = json.loads(receipts[0].read_text(encoding="utf-8"))
            self.assertEqual(receipt["files"][0]["sha256"], DIGEST)
            self.network.reset_mock()
            self.network.side_effect = AssertionError("Existing verified file must not be downloaded again")
            self.host.run(*args)
            self.assertEqual(self.host.job["state"], "complete", self.host.job)
            self.network.assert_not_called()
            # Same-sized corrupted bytes cannot be reused.
            model = self.root / "models" / "fixture" / "model" / "test.gguf"
            model.write_bytes(b"ZZZZ")
            self.host.run(*args)
            self.assertEqual(self.host.job["state"], "failed", self.host.job)
            self.assertEqual(model.read_bytes(), b"ZZZZ")
            self.network.assert_not_called()
            metadata.pop("blobId")
            self.host.run(*args)
            self.assertEqual(self.host.job["state"], "failed", self.host.job)
            self.assertIn("content hash", self.host.job["message"])
            self.network.assert_not_called()


if __name__ == "__main__":
    unittest.main()
