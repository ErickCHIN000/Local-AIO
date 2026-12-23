"""Local AIO dashboard endpoints."""
from pathlib import Path
import os
import runpy
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from hermes_constants import get_hermes_home

router = APIRouter()
root = Path(__file__).resolve().parents[1]
setup_platform = runpy.run_path(str(root / "runtime" / "platforms.py"))["setup_platform"]
llama = runpy.run_path(str(root / "runtime" / "llama_cpp.py"))
StableRuntime = runpy.run_path(str(root / "runtime" / "stable_runtime.py"))["StableRuntime"]
stable = {key: StableRuntime(key, llama, root / key) for key in ("basalt", "strata")}
Lifecycle = runpy.run_path(str(root / "runtime" / "lifecycle.py"))["Lifecycle"]
Settings = runpy.run_path(str(root / "runtime" / "settings.py"))["Settings"]
bound_home = Path(get_hermes_home()).resolve()
settings = Settings(bound_home)
lifecycle = Lifecycle(root, llama, stable, data=settings.data)


hf = runpy.run_path(str(root / "runtime" / "model_hub.py"))
hub = hf["ModelHub"](settings)
ModelLibrary = runpy.run_path(str(root / "runtime" / "model_library.py"))["ModelLibrary"]
library = ModelLibrary(settings, hf)

# The relay lives in the Hermes request process; dashboard control is local HTTP.
host = runpy.run_path(str(root / "runtime" / "engine_host.py")) if os.name=="nt" else None
registry = host["reg"] if host else None
def register_providers():
    return registry["sync"](ensure_relay=host["ensure_server"])


if registry:
    lifecycle.on_change = register_providers

def sync_models(result):
    if registry:
        try:
            return {**result, "provider_sync": register_providers()}
        except Exception:
            return {**result, "provider_sync": {"error": "Saved successfully, but provider refresh failed. Retry refresh."}}
    return result

class IdleRequest(BaseModel):
    idle_unload_minutes: int

@router.post("/providers/sync")
def sync_providers():
    if not registry:raise HTTPException(400,"Setup is not supported on this platform.")
    return model_call(register_providers)

def runtime_settings(provider):
    if not registry:raise HTTPException(400,"Setup is not supported on this platform.")
    return {**registry["prefs"]()[provider],"installed":len(lifecycle.rows(provider))==1,
            "runtime":host["admin"](provider)}



class ModelDownloadRequest(BaseModel):
    provider: str
    repo: str
    revision: str
    variant: str
    sidecars: list[str] = []


def profile_guard():
    if Path(get_hermes_home()).resolve() != bound_home:
        raise HTTPException(409,"Local AIO belongs to a different Hermes profile.")

def model_call(action, *args):
    profile_guard()
    if not setup_platform()["supported"]:
        raise HTTPException(400, "Setup is not supported on this platform.")
    try:
        return action(*args)
    except (hf["HubError"], ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/models/search")
def model_search(provider: str, q: str = "", page: int = 1):
    return model_call(hf["search"], provider, q, page)


@router.get("/models/details")
def model_details(provider: str, repo: str):
    return model_call(hf["details"], provider, repo)


@router.get("/models/download-status")
def model_download_status():
    profile_guard()
    return hub.status()


@router.post("/models/download")
def model_download(body: ModelDownloadRequest):
    return model_call(hub.start, body.provider, body.repo, body.revision, body.variant, body.sidecars)


@router.post("/models/pause")
def model_pause():
    return model_call(hub.stop)


@router.post("/models/resume")
def model_resume():
    return model_call(hub.resume)


class SourceRequest(BaseModel):
    provider: str
    folder: str


class ConfigRequest(BaseModel):
    provider: str
    model_id: str
    name: str


class ConfigFileRequest(BaseModel):
    provider: str
    model_id: str
    file: str


class DisplayNameRequest(ConfigFileRequest):
    display_name: str


class ConfigFolderRequest(BaseModel):
    provider: str | None = None
    model_id: str | None = None


@router.get("/models/library")
def local_models(provider: str):
    return model_call(library.scan, provider)


@router.post("/models/link-folder")
def link_model_folder(body: SourceRequest):
    return model_call(lambda:sync_models(library.add_source(body.provider,body.folder)))


@router.post("/models/unlink-folder")
def unlink_model_folder(body: SourceRequest):
    return model_call(lambda:sync_models(library.remove_source(body.provider,body.folder)))


@router.post("/models/config-create")
def create_model_config(body: ConfigRequest):
    return model_call(lambda:sync_models(library.create_config(body.provider,body.model_id,body.name)))


@router.post("/models/config-display-name")
def config_display_name(body: DisplayNameRequest):
    return model_call(lambda:sync_models(library.set_display_name(body.provider,body.model_id,body.file,body.display_name)))


@router.post("/models/config-open")
def open_model_config(body: ConfigFileRequest):
    return model_call(library.open_config, body.provider, body.model_id, body.file)


@router.post("/models/config-folder")
def open_config_folder(body: ConfigFolderRequest):
    return model_call(library.open_folder, body.provider, body.model_id)


class SettingsRequest(BaseModel):
    model_path: str
    split_paths: bool = False
    engine_paths: dict[str, str]


def settings_with_auth(result):
    try: auth = "configured" if hf["token"]() else "anonymous"
    except hf["HubError"]: auth = "invalid"
    return {**result,"hf_auth_status":auth}

@router.get("/settings")
def get_settings():
    profile_guard()
    try:
        return settings_with_auth(settings.get())
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/settings")
def save_settings(body: SettingsRequest):
    profile_guard()
    if not setup_platform()["supported"]:
        raise HTTPException(400, "Setup is not supported on this platform.")
    try:
        return settings_with_auth(sync_models(settings.save(body.model_dump())))
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc



@router.get("/runtime/platform")
def runtime_platform():
    return setup_platform()


def call(action, *args):
    profile_guard()
    try:
        return action(*args)
    except llama["InstallerError"] as exc:
        raise HTTPException(409, str(exc)) from exc


class InstallRequest(BaseModel):
    tag: str
    asset: str
    cudart: bool = False
    include_prereleases: bool = False


def add_provider(provider):
    # Literal per-provider paths also work with Hermes's plugin-route bridge.
    @router.get(f"/{provider}/status")
    def status():
        return call(lifecycle.status, provider)

    @router.get(f"/{provider}/runtime-settings")
    def get_runtime_settings():
        return model_call(runtime_settings,provider)

    @router.post(f"/{provider}/runtime-settings")
    def save_runtime_settings(body: IdleRequest):
        if not registry:raise HTTPException(400,"Setup is not supported on this platform.")
        model_call(registry["set_minutes"],provider,body.idle_unload_minutes)
        return model_call(runtime_settings,provider)

    @router.post(f"/{provider}/unload")
    def unload_runtime():
        if not host:raise HTTPException(400,"Setup is not supported on this platform.")
        return model_call(host["admin"],provider,"unload")

    @router.get(f"/{provider}/releases")
    def releases(page: int = 1, refresh: bool = False):
        return call(lifecycle.catalog, provider, page, refresh)

    @router.post(f"/{provider}/install")
    def install(body: InstallRequest):
        if provider != "llama-cpp" and (body.cudart or body.include_prereleases):
            raise HTTPException(400, "This provider has no prerelease or cudart selection.")
        return call(lifecycle.start, provider, "install", body.tag, body.asset, body.cudart, body.include_prereleases)

    @router.get(f"/{provider}/update-status")
    def update_status():
        return call(lifecycle.update_status, provider)

    @router.post(f"/{provider}/update")
    def update():
        return call(lambda: lifecycle.start(provider,"update",pre_action=lambda:host["admin"](provider,"unload"))) if host else call(lifecycle.start,provider,"update")

    @router.post(f"/{provider}/migrate")
    def migrate():
        return call(lambda: lifecycle.start(provider,"migrate",pre_action=lambda:host["admin"](provider,"unload"))) if host else call(lifecycle.start,provider,"migrate")

    @router.post(f"/{provider}/uninstall")
    def uninstall():
        return call(lambda: lifecycle.start(provider,"uninstall",pre_action=lambda:host["admin"](provider,"unload"))) if host else call(lifecycle.start,provider,"uninstall")


for key in ("llama-cpp", "basalt", "strata"):
    add_provider(key)
