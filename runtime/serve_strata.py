"""AIO-owned Strata control / shape engine adapter.

The common AIO process supervisor owns the Windows Job and all unloading.
No Strata CLI runtime state, global components, or other Hermes plugins are used.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import uuid


def _linked(path: Path) -> bool:
    return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)


def _owned(path: Path, parent: Path) -> Path:
    path = Path(path).absolute()
    parent = Path(parent).resolve()
    if not path.resolve().is_relative_to(parent):
        raise ValueError("Strata runtime path is outside the AIO installation.")
    node = path
    while node != parent:
        if node.exists() and _linked(node):
            raise ValueError("Linked Strata runtime or work path is not supported.")
        if node.parent == node:
            raise ValueError("Strata runtime path is not under the AIO installation.")
        node = node.parent
    return path


def _json(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("Invalid Strata JSON: " + str(path.name))
    return data


def _number(opts: dict, key: str, default=None, *, integer=False, low=0, high=None):
    value = opts.get(key, default)
    if (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
            or integer and not isinstance(value, int) or value < low or high is not None and value > high):
        raise ValueError("Invalid Strata " + key + ".")
    return value


def _file(raw, *, suffix=None, label="file") -> Path:
    if not isinstance(raw, str):
        raise ValueError("Missing Strata " + label + ".")
    p = Path(raw)
    if not p.is_absolute() or not p.is_file() or _linked(p) or (suffix and p.suffix.lower() != suffix):
        raise ValueError("Choose an existing absolute Strata " + label + " path.")
    return p.resolve()


def _manifest_engine(folder, shape, opts):
    """Only use genuine shape packages within the active AIO receipt."""
    marker = folder / "engine-component.json"
    if not marker.is_file() or _linked(marker):
        return None
    m = _json(marker)
    if m.get("id") != "strata-" + shape:
        return None
    backend = opts.get("backend", "cuda")
    if m.get("platform") != "windows-x86_64" or m.get("backend") != backend:
        return None
    variant = opts.get("engine_variant")
    if variant and variant not in str(m.get("build_id", "")):
        return None
    tested = opts.get("tested_engine_build")
    # A tested build is reproducibility metadata: do not silently substitute it.
    if tested and m.get("build_id") != tested:
        return None
    entry = _owned(folder / str(m["entrypoint"]), folder)
    if entry.name.lower() != "strata-" + shape + ".exe" or not entry.is_file():
        raise ValueError("Invalid Strata engine entrypoint.")
    # Check all native libraries too; an interrupted install must not start.
    files = m.get("files", [])
    if not files or not any(f.get("path") == m["entrypoint"] for f in files):
        raise ValueError("Strata engine manifest is incomplete.")
    for row in files:
        p = _owned(folder / str(row["path"]), folder)
        if not p.is_file() or p.stat().st_size != row["bytes"]:
            raise ValueError("Strata engine file is missing or incomplete: " + p.name)
        with p.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != row["sha256"]:
                raise ValueError("Strata engine integrity check failed: " + p.name)
    if shape == "nemochonk" and tested == "5e99cab09dee+cuda13.0-win-x86_64":
        with marker.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != "9447c5bb651e5ed7ede30c250f9b16354b9d54befa4e1d15541dbbe77feda9af":
                raise ValueError("The tested Nano engine manifest checksum does not match.")
    return entry, m


def build(root: Path, install: dict, config: dict, port: int, work: Path) -> dict:
    root = Path(root).resolve()
    runtime = _owned(Path(install["path"]), root / "strata")
    receipt = _json(_owned(runtime / "aio-install.json", runtime))
    if receipt.get("provider") != "strata":
        raise ValueError("This is not an AIO Strata release.")
    control = _owned(runtime / "control", runtime)
    python = _owned(control / "python" / "python.exe", control)
    if not python.is_file() or not (control / "serve" / "server.py").is_file():
        raise ValueError("Strata bundled control or Python is missing; reinstall the runtime.")
    model = _file(config.get("model_path"), suffix=".strata", label="model")
    with model.open("rb") as stream:
        if not stream.read(7).startswith(b"STRATA\0"):
            raise ValueError("The selected pack is not a Strata model.")
    opts = config.get("runtime_options", {})
    if not isinstance(opts, dict):
        raise ValueError("Strata runtime_options must be an object.")
    # Native engine flags are shape-specific. Only enable the verified Nano
    # path; other shapes need their own validated option mapping.
    shape = opts.get("architecture") or ("nemochonk" if "nemochonk" in model.name.lower() else "")
    if shape != "nemochonk" or "nemochonk" not in model.name.lower():
        raise ValueError("Strata AIO currently supports Nano (nemochonk) profiles; this model needs a shape-specific adapter.")
    allowed = {"architecture", "backend", "engine_variant", "tested_engine_version", "tested_engine_build",
               "max_context", "vram_gib", "ram_gib", "kv", "draft", "tokenizer", "vision",
               "windows_job_commit_limit_bytes", "memory_guard", "gpu"}
    if set(opts) - allowed:
        raise ValueError("Unsupported Strata options: " + ", ".join(sorted(set(opts) - allowed)))
    if opts.get("vision", False) is not False:
        raise ValueError("Vision is not supported by the verified Nano serve adapter yet.")
    folders = [runtime / "engine"]
    shapes = runtime / "shapes"
    if shapes.is_dir() and not _linked(shapes):
        folders += sorted(p for p in shapes.iterdir() if p.is_dir() and not _linked(p))
    result = None
    for folder in folders:
        result = _manifest_engine(_owned(folder, runtime), shape, opts)
        if result:
            break
    if not result:
        raise ValueError("The installed Strata runtime lacks a compatible Nano shape engine. Install the Nano CUDA13 build through Local AIO, or restore the tested build.")
    exe, manifest = result
    ctx = _number(opts, "max_context", 65536, integer=True, low=1024, high=1048576)
    vg = _number(opts, "vram_gib", 17.25, low=1)
    rg = _number(opts, "ram_gib", 50, low=1)
    kv = opts.get("kv", "q8_0")
    if kv not in {"bf16", "q8_0", "q4_0"}:
        raise ValueError("Unsupported Nano KV option.")
    guard = opts.get("memory_guard", {})
    if not isinstance(guard, dict):
        raise ValueError("Strata memory_guard must be an object.")
    min_vram = _number(guard, "min_free_vram_mib", 8192, integer=True)
    min_ram = _number(guard, "min_free_system_ram_mib", 10240, integer=True)
    min_commit = _number(guard, "min_free_system_commit_mib", 10240, integer=True)
    cap = _number(opts, "windows_job_commit_limit_bytes", 70_000_000_000, integer=True, low=1)
    # The original 256K profile used 23,000 MiB free VRAM, 65 GiB
    # available physical RAM and 64 GiB free commit for admission.
    # Retain this floor; never misinterpret the ongoing reserve as load need.
    start_vram = max(23000, int(math.ceil(vg * 1024)) + min_vram)
    # Benchmark's admission threshold was 23000; the budget is for arenas,
    # not total device allocation. Preserve that exact tested behavior.
    if (vg, ctx, min_vram) == (17.25, 262144, 8192):
        start_vram = 23000
    start_ram = max(66560, int(math.ceil(rg * 1024)) + min_ram)
    start_commit = max(65536, int(math.ceil(rg * 1024)) + min_commit)
    draft = opts.get("draft")
    flags = ["--serve", "--model", str(model), "--ctx", str(ctx), "--vram-gib", str(vg),
             "--ram-gib", str(rg), "--kv", kv]
    draft_file = None
    if draft is not None:
        if not isinstance(draft, dict) or draft.get("type") != "dmtp5":
            raise ValueError("Expected the Nano DMTP5 draft option.")
        draft_file = _file(draft.get("path"), suffix=".strata", label="DMTP5")
        with draft_file.open("rb") as stream:
            if not stream.read(7).startswith(b"STRATA\0"):
                raise ValueError("DMTP5 companion is not a Strata pack.")
        if "dmtp5" not in draft_file.name.lower() or draft_file == model:
            raise ValueError("Choose the Nano DMTP5 sidecar, not the primary model.")
        flags += ["--dmtp5", str(draft_file)]
    source = Path(opts.get("tokenizer") or str(model.parent / "tokenizer"))
    if not source.is_absolute() or not source.is_dir() or _linked(source):
        raise ValueError("Nano tokenizer directory is missing.")
    source = source.resolve()
    needed = ("tokenizer.json", "chat_template.jinja")
    if not all((source / n).is_file() and not _linked(source / n) for n in needed):
        raise ValueError("Nano tokenizer.json or chat_template.jinja is missing.")
    # AIO launch work is already selected by the common supervisor. Generated
    # tokenizer / cache / control state stay here, not in the model directory.
    work = Path(work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    converted = _owned(work / "tokenizer-serve", work)
    if source != model.parent / "tokenizer":
        for name in needed:
            shutil.copyfile(source / name, _owned(work / name, work))
    backend_model = "nemochonk-compact" if "compact" in model.name.lower() else "nemochonk-ultra"
    run = {"arch": "nemochonk", "backend": "cuda", "model_name": backend_model,
           "exe": str(exe), "cwd": str(exe.parent), "args": flags, "max_context": ctx,
           "tokenizer": str(converted), "lazy_load": False, "idle_unload_s": 0,
           "gpu": str(_number(opts, "gpu", 0, integer=True)), "min_free_vram_mib": start_vram,
           "host": "127.0.0.1", "api_monitor": False, "open_browser": False,
           "strict_model": True}
    # The Strata control treats generated args as suggestions and recomputes
    # memory budgets unless the flags are explicitly recorded as user_args.
    # The AIO profile is the user's source of truth, not the auto-fit planner.
    run["user_args"] = ["--vram-gib", str(vg), "--ram-gib", str(rg)]
    if draft_file:
        run["nemochonk_dmtp5"] = str(draft_file)
        run["user_args"] += ["--dmtp5", str(draft_file)]
    else:
        run["mtp"] = False
    run["args_written"] = list(flags)
    run["log"] = str(_owned(work / "native-engine.log", work))
    Path(run["log"]).write_text("", encoding="utf-8")
    config_file = _owned(work / "strata-run.json", work)
    tmp = _owned(work / ("strata-run-" + uuid.uuid4().hex + ".tmp"), work)
    try:
        with tmp.open("x",encoding="utf-8") as out:
            out.write(json.dumps(run,indent=2,ensure_ascii=False)+"\n")
        os.replace(tmp,config_file)
    finally:
        if tmp.is_file():tmp.unlink()
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith("STRATA_") and k.upper() not in {"PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"}}
    # Strata's cleanup of orphan engines is deliberately disabled: sibling
    # providers and the user's standalone engine are not AIO-owned processes.
    private = _owned(work / "strata-state", work)
    private.mkdir(exist_ok=True)
    env.update(PYTHONUTF8="1", PYTHONNOUSERSITE="1",
               STRATA_KEEP_LEFTOVERS="1", STRATA_RUNTIME_DIR=str(private / "runtime"),
               STRATA_COMPONENTS_DIR=str(runtime / "shapes"), STRATA_PROFILE_DIR=str(private / "profiles"),
               STRATA_DATA_DIR=str(private), LOCALAPPDATA=str(private), APPDATA=str(private))
    command = [str(python), "-m", "serve.server", "--engine", "strata", "--config", str(config_file),
               "--host", "127.0.0.1", "--port", str(port), "--offline", "--parallel", "1",
               "--idle-unload", "0", "--strict-model", "--min-free-vram-mib", str(start_vram)]
    return {"command": command, "cwd": str(control), "env": env,
            "backend_model": backend_model, "health_path": "/health", "timeout": 600,
            "job_limit_bytes": cap, "min_free_vram_mib": min_vram,
            "min_free_system_ram_mib": min_ram, "min_free_system_commit_mib": min_commit,
            "min_start_free_vram_mib": start_vram, "min_start_free_system_ram_mib": start_ram,
            "min_start_free_system_commit_mib": start_commit, "engine_build": manifest["build_id"]}


