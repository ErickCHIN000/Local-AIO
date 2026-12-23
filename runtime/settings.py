"""Persistent, provider-independent model storage settings."""
import json
import os
from pathlib import Path
import threading
import uuid

PROVIDERS = ("strata", "basalt", "llama-cpp")


class Settings:
    def __init__(self, hermes_home):
        self.data = Path(hermes_home) / "plugin-data" / "local-aio"
        self.file = self.data / "settings.json"
        self.lock = threading.RLock()

    def defaults(self):
        return {"model_path": str(self.data / "models"), "split_paths": False,
                "engine_paths": {key: "" for key in PROVIDERS}}

    def path(self, value, label):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(label + " must be an absolute folder path.")
        candidate = Path(value.strip())
        if not candidate.is_absolute() or ".." in candidate.parts:
            raise ValueError(label + " must be an absolute folder path without parent traversal.")
        if candidate.exists() and not candidate.is_dir():
            raise ValueError(label + " is not a folder.")
        return str(candidate)

    def normalized(self, raw):
        base = self.defaults()
        if not isinstance(raw, dict):
            raise ValueError("Invalid Local AIO settings.")
        shared = self.path(raw.get("model_path", base["model_path"]), "Default model folder")
        split = raw.get("split_paths", False)
        if not isinstance(split, bool):
            raise ValueError("Split paths must be a boolean.")
        paths = raw.get("engine_paths", {})
        if not isinstance(paths, dict) or any(k not in PROVIDERS for k in paths):
            raise ValueError("Invalid per-engine paths.")
        result = {}
        for key in PROVIDERS:
            value = paths.get(key, "")
            if not isinstance(value, str):
                raise ValueError("Invalid " + key + " folder.")
            result[key] = self.path(value, key + " model folder") if value.strip() else ""
        return {"model_path": shared, "split_paths": split, "engine_paths": result}

    def describe(self, settings):
        return {**settings, "default_model_path": self.defaults()["model_path"],
                "data_path": str(self.data), "config_path": str(self.data / "configs"),
                "effective_paths": {key: (settings["engine_paths"][key] or str(Path(settings["model_path"]) / key))
                                    if settings["split_paths"] else settings["model_path"] for key in PROVIDERS}}

    def get(self):
        with self.lock:
            if not self.file.exists():
                return self.save(self.defaults())
            try:
                raw = json.loads(self.file.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise ValueError("Cannot read Local AIO settings.json: " + str(exc)) from exc
            return self.describe(self.normalized(raw))

    def save(self, raw):
        with self.lock:
            settings = self.normalized(raw)
            self.data.mkdir(parents=True, exist_ok=True)
            (self.data / "configs").mkdir(exist_ok=True)
            # Only write AIO settings; changing a path never moves, deletes, or downloads models.
            tmp = self.data / ("settings-" + uuid.uuid4().hex + ".tmp")
            try:
                with tmp.open("x",encoding="utf-8") as out:
                    out.write(json.dumps(settings,indent=2)+"\n")
                os.replace(tmp, self.file)
            finally:
                if tmp.exists():
                    tmp.unlink()
            return self.describe(settings)
