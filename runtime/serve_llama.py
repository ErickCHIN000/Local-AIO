"""Build a local, AIO-owned llama.cpp server launch from a model config."""
from pathlib import Path
import os
import re
import json


SPLIT = re.compile(r"^(.*)-(\d{5})-of-(\d{5})\.gguf$", re.I)
KV_TYPES = {"f32", "f16", "bf16", "f8_e4m3", "q8_0", "q4_0", "q4_1", "iq4_nl", "q5_0", "q5_1"}


def _local_file(raw, label, magic=False):
    if not isinstance(raw, str) or not raw or raw.startswith(("\\\\", "//")):
        raise ValueError(f"{label} must be an existing local absolute path.")
    path = Path(raw)
    if not path.is_absolute() or ".." in path.parts or not path.is_file():
        raise ValueError(f"{label} must be an existing local absolute path: {raw}")
    # Do not follow linked files or linked ancestors to another installation/network path.
    for node in (path, *path.parents):
        if node.is_symlink() or getattr(node.lstat(), "st_file_attributes", 0) & 0x400:
            raise ValueError(f"{label} contains a linked path.")
    if magic:
        if path.suffix.lower() != ".gguf" or path.stat().st_size < 16:
            raise ValueError(f"{label} is not a GGUF file.")
        with path.open("rb") as stream:
            if stream.read(4) not in (b"GGUF", b"FUGG"):
                raise ValueError(f"{label} is not a GGUF file.")
    return path.resolve()


def _model_files(raw, listed=None):
    first = _local_file(raw, "Model", True)
    match = SPLIT.fullmatch(first.name)
    files = [first]
    if match:
        stem, index, count = match.groups()
        count = int(count)
        if int(index) != 1 or not 1 <= count <= 1000:
            raise ValueError("A split model must reference the first shard.")
        files = [_local_file(str(first.parent / f"{stem}-{i:05d}-of-{count:05d}.gguf"), "Model shard", True)
                 for i in range(1, count + 1)]
    if listed is not None:
        if not isinstance(listed, list) or [_local_file(p, "Model shard", True) for p in listed] != files:
            raise ValueError("Saved model shard list does not match the complete GGUF group.")
    return first


def _server(root, install):
    base = (Path(root) / "llama-cpp").resolve()
    if not isinstance(install, dict) or not install.get("path"):
        raise ValueError("Install the llama.cpp runtime via AIO first.")
    folder = Path(install["path"])
    receipt = _local_file(str(folder / "aio-install.json"), "AIO install receipt")
    if not receipt.parent.is_relative_to(base) or len(receipt.parent.relative_to(base).parts) != 2:
        raise ValueError("Selected llama.cpp runtime is not an AIO-owned installation.")
    data = json.loads(receipt.read_text(encoding="utf-8"))
    rel = Path(data["server"])
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError("Invalid AIO server location.")
    exe = _local_file(str(receipt.parent / rel), "llama.cpp server")
    if exe.name.lower() != "llama-server.exe" or not exe.is_relative_to(receipt.parent):
        raise ValueError("Selected runtime does not contain an AIO-owned llama-server.exe.")
    if install.get("server") and Path(install["server"]).resolve() != exe:
        raise ValueError("Selected server does not match its AIO receipt.")
    return exe, str(data.get("variant", install.get("variant", ""))).lower()


def _integer(value, label, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{label} must be an integer from {minimum} to {maximum}.")
    return value


def _boolean(value, label):
    if type(value) is not bool:
        raise ValueError(f"{label} must be true or false.")
    return value


def _layers(value, label):
    if isinstance(value, str) and value in {"auto", "all"}:
        return value
    return str(_integer(value, label, 0, 10000))


def _plan(config, port, exe, variant):
    """Parse the preset and construct its plan without writes or runtime discovery."""
    port = _integer(port, "Backend port", 1024, 65535)
    first = _model_files(config.get("model_path"), config.get("model_files"))
    if config.get("provider") != "llama-cpp":
        raise ValueError("This is not a llama.cpp config.")
    opts = config.get("runtime_options", {})
    if not isinstance(opts, dict) or any(not isinstance(key,str) for key in opts):
        raise ValueError("Runtime options must be a JSON object.")
    allowed = {
        "max_context", "ctx_size", "gpu_layers", "n_gpu_layers", "threads", "threads_batch",
        "batch_size", "ubatch_size", "flash_attn", "kv", "cache_type_k", "cache_type_v",
        "cpu_moe", "n_cpu_moe", "vram_reserve_mib", "fit", "vision", "mmproj", "draft",
        "windows_job_commit_limit_bytes", "memory_guard",
    }
    if unknown := set(opts) - allowed:
        raise ValueError("Unsupported llama.cpp runtime options: " + ", ".join(sorted(unknown)))
    if "max_context" in opts and "ctx_size" in opts and opts["max_context"] != opts["ctx_size"]:
        raise ValueError("Conflicting context size settings.")
    if "gpu_layers" in opts and "n_gpu_layers" in opts and opts["gpu_layers"] != opts["n_gpu_layers"]:
        raise ValueError("Conflicting GPU layer settings.")
    ctx = _integer(opts.get("max_context", opts.get("ctx_size", 32768)), "Context", 512, 16777216)
    gpu = _layers(opts.get("gpu_layers", opts.get("n_gpu_layers", "auto")), "GPU layers")
    reserve = _integer(opts.get("vram_reserve_mib", 6144), "VRAM reserve (MiB)", 0, 1048576)
    fit = _boolean(opts.get("fit", True), "Fit")
    # AIO proxy uses this one local alias, independently of the display name/config ID.
    alias = "aio-llama-model"
    cmd = [str(exe), "--model", str(first), "--alias", alias, "--host", "127.0.0.1",
           "--port", str(port), "--ctx-size", str(ctx), "--parallel", "1", "--gpu-layers", gpu,
           "--fit", "on" if fit else "off", "--fit-target", str(reserve),
           "--offline", "--no-webui", "--no-agent", "--no-ui-mcp-proxy",
           "--sleep-idle-seconds", "-1"]
    for key, flag, minimum, maximum in (
        ("threads", "--threads", 1, 1024), ("threads_batch", "--threads-batch", 1, 1024),
        ("batch_size", "--batch-size", 1, 65536), ("ubatch_size", "--ubatch-size", 1, 65536),
        ("n_cpu_moe", "--n-cpu-moe", 0, 10000),
    ):
        if key in opts:
            cmd += [flag, str(_integer(opts[key], key, minimum, maximum))]
    if opts.get("ubatch_size", 0) > opts.get("batch_size", 2048):
        raise ValueError("Microbatch size cannot exceed batch size.")
    if _boolean(opts.get("cpu_moe", False), "CPU MoE"):
        cmd += ["--cpu-moe"]
    if "flash_attn" in opts:
        value = opts["flash_attn"]
        if value not in ("auto", "on", "off"):
            raise ValueError("Flash attention must be auto, on, or off.")
        cmd += ["--flash-attn", value]
    for key, flag in (("cache_type_k", "--cache-type-k"), ("cache_type_v", "--cache-type-v")):
        if key in opts or "kv" in opts:
            value = opts.get(key, opts.get("kv"))
            if not isinstance(value, str) or value not in KV_TYPES:
                raise ValueError(f"Unsupported {key}: {value}")
            cmd += [flag, value]
    if "mmproj" in opts and isinstance(opts.get("vision"), dict):
        raise ValueError("Select the vision projector in either vision.path or mmproj, not both.")
    vision = opts.get("vision", False)
    if isinstance(vision, dict):
        if set(vision) - {"enabled", "path"}:
            raise ValueError("Vision options are enabled and path.")
        enabled = _boolean(vision.get("enabled", False), "Vision enabled")
        mmproj = vision.get("path")
    else:
        enabled = _boolean(vision, "Vision")
        mmproj = opts.get("mmproj")
    if enabled:
        if not mmproj:
            raise ValueError("Vision requires an explicitly selected GGUF mmproj file.")
        projector = _local_file(mmproj, "Vision projector", True)
        if projector == first:
            raise ValueError("Vision projector must be a separate GGUF file.")
        cmd += ["--mmproj", str(projector)]
    else:
        cmd += ["--no-mmproj-auto"]
    draft = opts.get("draft")
    if draft is not None and draft is not False:
        if not isinstance(draft, dict) or set(draft) - {"type", "path", "tokens", "gpu_layers"}:
            raise ValueError("Draft options are type, path, tokens and gpu_layers.")
        if not isinstance(draft.get("type", "simple"), str):
            raise ValueError("Draft type must be text.")
        mode = {"simple": "draft-simple", "mtp": "draft-mtp", "eagle3": "draft-eagle3",
                "draft-simple": "draft-simple", "draft-mtp": "draft-mtp", "draft-eagle3": "draft-eagle3"}.get(draft.get("type", "simple"))
        if not mode:
            raise ValueError("Unsupported draft type.")
        if draft.get("path") is not None:
            drafter = _model_files(draft["path"])
            if drafter == first:
                raise ValueError("Draft GGUF must be a separate file.")
            cmd += ["--spec-draft-model", str(drafter)]
        elif mode != "draft-mtp":
            raise ValueError("Draft type requires a GGUF draft file.")
        cmd += ["--spec-type", mode]
        if "tokens" in draft:
            cmd += ["--spec-draft-n-max", str(_integer(draft["tokens"], "Draft tokens", 1, 128))]
        if "gpu_layers" in draft:
            cmd += ["--spec-draft-ngl", _layers(draft["gpu_layers"], "Draft GPU layers")]
    guard = opts.get("memory_guard", {})
    if not isinstance(guard, dict) or set(guard) - {
        "min_free_vram_mib", "min_free_system_ram_mib", "min_free_system_commit_mib",
    }:
        raise ValueError("Invalid memory_guard settings.")
    # CPU-only builds do not need the NVIDIA VRAM watchdog.
    default_guard = reserve if "cuda" in variant and gpu != "0" else None
    min_vram = guard.get("min_free_vram_mib", default_guard)
    if min_vram is not None:
        min_vram = _integer(min_vram, "Minimum free VRAM (MiB)", 0, 1048576)
        min_vram = min_vram or None
    job_limit = opts.get("windows_job_commit_limit_bytes")
    if job_limit is not None:
        job_limit = _integer(job_limit, "Windows Job commit limit (bytes)", 256 * 1024**2, 2**63 - 1)
    # Environment arguments can override defaults or enable tools/network access.
    # Strip them; the config and AIO are the sole source of arguments.
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith("LLAMA_ARG_") and k.upper() != "LLAMA_API_KEY"}
    plan = {"context_length": ctx, "command": cmd, "cwd": str(exe.parent), "env": env, "backend_model": alias,
            "health_path": "/health", "timeout": 360.0, "job_limit_bytes": job_limit,
            "min_free_vram_mib": min_vram}
    for key in ("min_free_system_ram_mib", "min_free_system_commit_mib"):
        if key in guard:
            plan[key] = _integer(guard[key], key, 0, 1048576)
    return plan


def validate_config(config, root=None, install=None):
    """Validate the same options and sidecars as build, without runtime discovery."""
    exe, variant = _server(root, install) if install is not None else (Path("llama-server.exe"), "")
    return _plan(config, 1024, exe, variant)["context_length"]


def build(root, install, config, port, work):
    """Return a validated process plan; never launch or load a model here."""
    exe, variant = _server(root, install)
    return _plan(config, port, exe, variant)
