"""Shared preset admission: same adapter validation as launch, but read-only."""
from pathlib import Path
import re
import runpy

ROOT = Path(__file__).resolve().parents[1]
ADAPTERS = {key: runpy.run_path(str(ROOT/"runtime"/filename))["validate_config"]
            for key, filename in {"strata":"serve_strata.py","basalt":"serve_basalt.py",
                                  "llama-cpp":"serve_llama.py"}.items()}


def validate(row, data, path=None, install=None, adapter_root=None):
    if not isinstance(data, dict):
        raise ValueError("AIO configuration must be a JSON object.")
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("Unsupported preset schema_version; expected 1.")
    ident = data.get("config_id")
    if not isinstance(ident,str) or not re.fullmatch(r"[a-f0-9]{12}", ident):
        raise ValueError("Invalid config_id.")
    if path is not None and not Path(path).name.endswith("-"+ident+".json"):
        raise ValueError("config_id does not match the saved configuration filename.")
    provider = row["provider"]
    if data.get("provider") != provider or data.get("model_id") != row["id"]:
        raise ValueError("Model reference does not match the detected model.")
    if data.get("model_path") != row["path"] or data.get("model_files") != row["files"]:
        raise ValueError("Model path or shard list has changed; select the correct detected model.")
    name = data.get("name")
    if not isinstance(name,str) or not name.strip() or len(name)>80 or any(ord(c)<32 for c in name):
        raise ValueError("Config name must be 1-80 printable characters.")
    if not isinstance(data.get("runtime_options"),dict):
        raise ValueError("runtime_options must be a JSON object.")
    if provider not in ADAPTERS:
        raise ValueError("Unknown runtime provider.")
    try:
        return ADAPTERS[provider](data, adapter_root or ROOT, install)
    except (OSError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        # Present a short actionable error, never a traceback or raw config dump.
        raise ValueError(f"{provider} preset could not be validated: {type(exc).__name__}. Check model files, sidecars and option types.") from exc
