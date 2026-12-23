"""Translate an AIO preset into a receipt-owned Basalt server plan.

The AIO supervisor owns process lifetime and the idle timer.  Basalt's internal
unload and parking features are deliberately disabled to keep one owner.
"""
import json
import math
import os
import re
import uuid
from pathlib import Path


def _int(value, key, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Basalt {key} must be an integer in {low}..{high}.")
    return value


def _choice(value, key, choices):
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"Basalt {key} must be one of {', '.join(choices)}.")
    return value


def _decimal(value, key, low, high):
    if type(value) not in (float, int) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"Basalt {key} must be a number in {low}..{high}.")
    return value


def _boolean(value, key):
    if type(value) is not bool:
        raise ValueError(f"Basalt {key} must be true or false.")
    return value


def _owned(path, base):
    path = Path(path).resolve(strict=True)
    if not path.is_relative_to(base):
        raise ValueError("Basalt runtime paths must stay inside the AIO install.")
    return path


def _inst(root, install):
    provider_root = (Path(root) / "basalt").resolve(strict=True)
    directory = _owned(install["path"], provider_root)
    marker = _owned(directory / "aio-install.json", directory)
    receipt = json.loads(marker.read_text(encoding="utf-8"))
    if receipt.get("provider") != "basalt" or receipt.get("tag") != install.get("tag"):
        raise ValueError("Basalt installation receipt does not match the selected runtime.")
    server = _owned(directory / receipt["server"], directory)
    if server != _owned(install["server"], directory) or server.name.lower() != "basalt.exe":
        raise ValueError("Basalt server is not the executable in the runtime receipt.")
    cwd = server.parent.parent
    py = _owned(cwd / ".venv" / "Scripts" / "python.exe", directory)
    if not server.is_file() or not py.is_file() or not (cwd / "serve" / "server.py").is_file():
        raise ValueError("The managed Basalt runtime lacks its private Python or serving files.")
    return server, cwd, py


def _options(raw):
    if not isinstance(raw, dict) or any(not isinstance(k, str) for k in raw):
        raise ValueError("Basalt runtime_options must be an object.")
    opts = {}
    for k, v in raw.items():
        key = k.replace("-", "_")
        if key in opts:
            raise ValueError(f"Duplicate Basalt option: {key}.")
        opts[key] = v
    return opts


def _translate(raw):
    o = _options(raw)
    # An empty preset is usable and explicitly asks for just 8K context.
    entry = {
        "max-context": _int(o.pop("max_context", 8192), "max_context", 256, 2_097_152),
        "gpu": "0",
        "max-running": 1,
        "vision": "off",
    }
    gpu = o.pop("gpu", 0)
    if type(gpu) is int:
        gpu = str(_int(gpu, "gpu", 0, 63))
    if not isinstance(gpu, str) or len(gpu)>191 or not re.fullmatch(r"(?:[0-9]{1,2})(?:,[0-9]{1,2})*", gpu):
        raise ValueError("Basalt gpu must be a GPU index or comma-separated GPU indices.")
    ids = [int(g) for g in gpu.split(",")]
    if len(ids) > 64 or len(ids) != len(set(ids)) or any(g > 63 for g in ids):
        raise ValueError("Basalt GPU indices must be distinct and in 0..63.")
    entry["gpu"] = ",".join(map(str, ids))
    if len(ids) > 1:
        entry["gpu-mode"] = _choice(o.pop("gpu_mode", None), "gpu_mode", ("peer", "split", "tensor", "pool"))
    elif "gpu_mode" in o:
        raise ValueError("Basalt GPU mode requires more than one GPU.")

    for key, choices in {
        "kv": ("fp16", "int8", "nvfp4", "k8v4", "k8v5", "fp8"),
        "ple_io": ("direct", "ram"),
        "drafter": ("dmtp", "dflash2", "mtp"),
        "rope_scaling": ("none", "linear", "yarn"),
        "pool_affinity": ("all", "auto", "p-cores"),
        "reasoning_effort": ("none", "low", "medium", "high", "xhigh", "max"),
    }.items():
        if key in o:
            entry[key.replace("_", "-")] = _choice(o.pop(key), key, choices)
    vision = o.pop("vision", "off")
    if type(vision) is bool:
        vision = "dynamic" if vision else "off"
    if type(vision) is int:
        vision = str(_int(vision, "vision GPU", 0, 63))
    if vision not in ("off", "dynamic", "cpu") and not (isinstance(vision, str) and vision.isdigit() and int(vision) <= 63):
        raise ValueError("Basalt vision must be off, dynamic, cpu or a GPU index.")
    entry["vision"] = vision

    for key, bounds in {
        "spec": (0, 128), "max_running": (1, 1),
        "vram_reserve_mib": (0, 1_048_576), "ram_reserve_mib": (0, 16_777_216),
        "kv_resident": (0, 2_097_152), "mtp_window": (0, 2_097_152),
        "draft_experts": (-1, 128), "prompt_cache": (0, 65536),
        "checkpoint_pool_mib": (0, 1_048_576), "pool_workers": (1, 1024),
        "adapt_every": (0, 1_048_576), "adapt_swaps": (0, 1_048_576),
        "reasoning_budget_tokens": (0, 2_097_152),
        "suffix_draft": (0, 4096),
    }.items():
        if key in o:
            entry[key.replace("_", "-")] = _int(o.pop(key), key, *bounds)
    # These are allocation reserves, not externally proven free-memory floors.
    entry.setdefault("vram-reserve-mib", 6144)
    entry.setdefault("ram-reserve-mib", 8192)

    if "expert_cache" in o:
        val = o.pop("expert_cache")
        entry["expert-cache"] = val if val == "auto" else _int(val, "expert_cache", 0, 1_048_576)
    for key, bounds in {
        "resident_budget_gib": (0, 16384), "rope_scale": (0.001, 1024),
        "prefill_cpu_share": (0, 1), "temperature": (0, 100),
        "top_p": (0.000001, 1), "min_p": (0, 1),
    }.items():
        if key in o:
            entry[key.replace("_", "-")] = _decimal(o.pop(key), key, *bounds)
    if "top_k" in o:
        entry["top-k"] = _int(o.pop("top_k"), "top_k", 0, 1_048_576)

    for key in ("resident_experts", "mmap_experts", "no_capture", "grammar"):
        if key in o:
            entry[key.replace("_", "-")] = _boolean(o.pop(key), key)

    # Optional external supervisor limits; never forward these as engine flags.
    job = o.pop("windows_job_commit_limit_bytes", None)
    if job is not None:
        job = _int(job, "windows_job_commit_limit_bytes", 1_073_741_824, 17_592_186_044_416)
    guard = o.pop("memory_guard", {})
    if not isinstance(guard, dict) or set(guard) - {"min_free_vram_mib"}:
        raise ValueError("Basalt memory_guard supports min_free_vram_mib only; set ram_reserve_mib for host reserves.")
    min_free = guard.get("min_free_vram_mib")
    if min_free is not None:
        min_free = _int(min_free, "min_free_vram_mib", 0, 1_048_576)
    if o:
        raise ValueError("Unsupported Basalt runtime option(s): " + ", ".join(sorted(o)))
    return entry, job, min_free


def _validated(config):
    """Validate paths and option translation without any runtime side effects."""
    if config.get("provider") != "basalt":
        raise ValueError("The preset does not belong to Basalt.")
    raw = config.get("model_path")
    if not isinstance(raw, str) or raw.startswith(("\\", "//")):
        raise ValueError("Basalt requires a local absolute model path.")
    model = Path(raw)
    if not model.is_absolute() or not model.is_file() or model.suffix.lower() != ".basalt":
        raise ValueError("Basalt preset must reference an existing absolute .basalt model.")
    if ".." in model.parts or any(p.is_symlink() or getattr(p.lstat(), "st_file_attributes", 0)&0x400 for p in (model, *model.parents)):
        raise ValueError("Basalt model paths cannot contain links.")
    files = config.get("model_files", [raw])
    if files != [raw]:
        raise ValueError("Basalt AIO currently supports single-file model packs.")
    if model.stat().st_size < 16:
        raise ValueError("Incomplete Basalt model container.")
    with model.open("rb") as f:
        if f.read(8) != b"BASALTMF":
            raise ValueError("Not a recognized Basalt model container.")
    cfg_id = config.get("config_id")
    if not isinstance(cfg_id, str) or not re.fullmatch(r"[a-f0-9]{12}", cfg_id):
        raise ValueError("Invalid AIO config ID.")
    options, job, min_free = _translate(config.get("runtime_options", {}))
    return model, cfg_id, options, job, min_free


def validate_config(config, root=None, install=None):
    parsed = _validated(config)
    if install is not None:
        _inst(root, install)
    return parsed[2]["max-context"]


def build(root: Path, install: dict, config: dict, port: int, work: Path) -> dict:
    """Build a single-model start plan; never launch or load the model here."""
    port = _int(port, "port", 1024, 65535)
    model, cfg_id, options, job, min_free = _validated(config)
    alias = "aio-" + cfg_id
    server, cwd, py = _inst(root, install)
    native = {
        "server": {
            "host": "127.0.0.1",
            "port": port,
            "max-loaded-models": 1,
            "lazy": False,
            "open": False,
            "health-loading": "503",
        },
        "engine": {
            "idle-unload": 0,
        },
        "models": [{"model": str(model.resolve()), "alias": alias, **options}],
    }
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    native_file = work / f"basalt-{cfg_id}.json"
    tmp = native_file.with_name(native_file.name+"."+uuid.uuid4().hex+".tmp")
    try:
        with tmp.open("x",encoding="utf-8") as out:
            out.write(json.dumps(native,indent=2)+"\n")
        os.replace(tmp,native_file)
    finally:
        if tmp.is_file():tmp.unlink()
    env = dict(os.environ)
    for key in list(env):
        if key.upper() in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"):
            del env[key]
    env.update(PYTHONUTF8="1", PYTHONNOUSERSITE="1")
    return {
        "command": [str(server), "serve", "--config", str(native_file.resolve()), "--python", str(py)],
        "cwd": str(cwd),
        "env": env,
        "backend_model": alias,
        "health_path": "/health",
        "timeout": 300.0,
        "job_limit_bytes": job,
        "min_free_vram_mib": min_free,
    }
