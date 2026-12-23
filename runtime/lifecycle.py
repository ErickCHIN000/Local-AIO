"""Single-install runtime lifecycle. Only AIO receipt-owned folders are changed."""
from pathlib import Path
from contextvars import copy_context
import runpy
import re
import shutil
import threading
import uuid

ACTIVE = {"queued", "downloading", "extracting", "preparing", "checking", "uninstalling", "replacing"}


class Lifecycle:
    def __init__(self, root, llama, stable, data=None):
        self.root = Path(root)
        self.data = Path(data) if data is not None else self.root.parent.parent/"plugin-data"/"local-aio"
        self.llama = llama
        self.stable = stable
        self.Error = llama["InstallerError"]
        self.lock = threading.RLock()
        self.on_change = None

    def status(self, key):
        if key == "llama-cpp":
            return self.llama["status"]()
        return self.stable[key].status()

    def change(self, key, **values):
        if key == "llama-cpp":
            self.llama["update_job"](**values)
        else:
            self.stable[key].update(**values)

    def catalog(self, key, page=1, refresh=False):
        if key == "llama-cpp":
            result = self.llama["releases"](page, refresh)
        else:
            result = self.stable[key].releases(page, refresh)
        # Send only fields the desktop needs; keep download paths and asset
        # chains server side so catalogs remain small through the desktop bridge.
        return {"page": result["page"], "has_more": result["has_more"],
                "releases": [{**{k: v for k, v in r.items() if k != "builds"},
                              "builds": [{k: b[k] for k in ("name", "type", "size", "cudart") if k in b}
                                         for b in r["builds"]]} for r in result["releases"]]}

    def rows(self, key):
        return self.status(key)["installed"]

    def one(self, key):
        rows = self.rows(key)
        if len(rows) != 1:
            raise self.Error("Expected one AIO install. Uninstall existing runtimes before installing again.")
        return rows[0]

    def path(self, key, row):
        root = self.root / key
        folder = Path(row["path"]).absolute()
        self.llama["safe_directory"](folder, root)
        if len(folder.relative_to(root.absolute()).parts) != 2 or not (folder / "aio-install.json").is_file():
            raise self.Error("Not a receipt-owned AIO runtime directory.")
        self.llama["safe_directory"](folder / "aio-install.json", root)
        return folder

    def check_stopped(self, folder):
        # A loaded DLL alone may block deletion even if the executable is not
        # listed; the subsequent atomic rename is another lock check.
        try:
            import psutil
        except ImportError:
            return
        for process in psutil.process_iter(["exe"]):
            try:
                exe = process.info["exe"]
                if exe and Path(exe).resolve().is_relative_to(folder.resolve()):
                    raise self.Error("Stop the runtime before updating or uninstalling it.")
            except (psutil.Error, OSError, ValueError):
                continue

    def retire(self, key, row):
        folder = self.path(key, row)
        self.check_stopped(folder)
        # Reject nested junctions and symlinks as well as linked ancestors.
        for child in folder.rglob("*"):
            if child.is_symlink() or getattr(child.lstat(), "st_file_attributes", 0) & 0x400:
                raise self.Error("Runtime contains a linked path; refusing to remove it.")
        root = self.root / key
        trash = root / (".retired-" + uuid.uuid4().hex)
        self.llama["safe_directory"](trash, root)
        folder.rename(trash)  # If Windows has it locked, leave the original untouched.
        try:
            self.llama["safe_directory"](trash, root)
            shutil.rmtree(trash)
        except OSError as exc:
            raise self.Error("Runtime was retired, but Windows blocked cleanup of " + str(trash)) from exc
        try:
            folder.parent.rmdir()
        except OSError:
            pass

    def select_update(self, key, row, refresh=True):
        original = row["tag"]
        def version(tag):
            return tuple(map(int, re.findall(r"\d+", tag)))
        if key == "llama-cpp":
            match = self.llama["BUILD"].fullmatch(row["asset"])
            if not match:
                raise self.Error("Cannot identify the installed llama.cpp build type.")
            variant = match[2]
            # Preserve the release channel (stable version tags vs nightly builds).
            pre = bool(re.fullmatch(r"b[0-9]+", original))
            result = self.llama["releases"](1, refresh)
            for release in sorted(result["releases"], key=lambda r: version(r["tag"]), reverse=True):
                if release["prerelease"] != pre or version(release["tag"]) <= version(original):
                    continue
                build = next((b for b in release["builds"] if b["type"] == variant and
                              (not row.get("cudart") or b.get("cudart"))), None)
                if build:
                    return release["tag"], build, bool(row.get("cudart"))
        else:
            from re import fullmatch
            if key == "basalt":
                old = re.fullmatch(r"basalt-v[\d.]+-windows-(x64|arm64)\.zip", row["asset"])
                if not old:
                    raise self.Error("Cannot identify the installed Basalt architecture.")
                compatible = lambda b: b["variant"] == old[1]
            else:
                pattern = r"strata-([a-z0-9][a-z0-9-]*)-([\d.]+)-windows-x86_64-([a-z0-9][a-z0-9-]*)\.tar\.gz"
                old = fullmatch(pattern, row["asset"])
                if not old:
                    raise self.Error("Cannot identify the installed Strata engine type.")
                def compatible(b):
                    new = fullmatch(pattern, b["name"])
                    return new and (new[1], new[3]) == (old[1], old[3])
            result = self.stable[key].releases(1, refresh)
            for release in sorted(result["releases"], key=lambda r: version(r["tag"]), reverse=True):
                if version(release["tag"]) < version(original):
                    continue
                builds = [b for b in release["builds"] if compatible(b)]
                if key == "strata":
                    builds.sort(key=lambda b: version(fullmatch(pattern,b["name"])[2]), reverse=True)
                    if release["tag"] == original:
                        builds = [b for b in builds if version(fullmatch(pattern,b["name"])[2]) > version(old[2])]
                elif release["tag"] == original:
                    continue
                if builds:
                    return release["tag"], builds[0], False
        return None

    def update_status(self, key):
        state = self.status(key)
        rows = state["installed"]
        if len(rows) != 1 or state["job"]["state"] in ACTIVE:
            return {"available": False, "checked": False}
        row = rows[0]
        selected = self.select_update(key, row, refresh=False)
        return {"available": bool(selected), "checked": True,
                "installed_tag": row["tag"], "installed_asset": row["asset"],
                "tag": selected[0] if selected else None,
                "asset": selected[1]["name"] if selected else None}

    def perform_install(self, key, tag, build, cudart):
        if key == "llama-cpp":
            return self.llama["install"](tag, build, cudart)
        return self.stable[key].install(tag, build)

    def run(self, key, action, tag=None, asset=None, cudart=False, include_pre=False):
        try:
            if action == "uninstall":
                for row in self.rows(key):
                    self.path(key, row)
                    self.check_stopped(Path(row["path"]))
                self.change(key, state="uninstalling")
                for row in self.rows(key):
                    self.retire(key, row)
                self.change(key, state="complete", message="Runtime uninstalled.")
                return
            if action == "update":
                old = self.one(key)
                self.check_stopped(self.path(key, old))
                self.change(key, state="checking")
                selected = self.select_update(key, old)
                if not selected:
                    self.change(key, state="complete", message="No newer compatible release with verified SHA-256 digests.")
                    return
                tag, build, cudart = selected
                self.change(key, tag=tag, asset=build["name"])
                # Existing runtime is intact until its replacement is completely installed.
                location = self.perform_install(key, tag, build, cudart)
                replacement = next(r for r in self.rows(key) if Path(r["path"]) == Path(location))
                self.change(key, state="replacing")
                try:
                    self.retire(key, old)
                except Exception:
                    if Path(old["path"]).is_dir():
                        # If the old runtime is locked, roll back the new one.
                        self.retire(key, replacement)
                    raise
                self.change(key, state="complete", path=location, message="Runtime updated to " + tag + ".")
                return
            if self.rows(key):
                raise self.Error("A runtime is already installed. Use Update or Uninstall first.")
            if key == "llama-cpp":
                build = self.llama["select_build"](tag, asset, cudart, include_pre)
            else:
                build = self.stable[key].select(tag, asset)
            location = self.perform_install(key, tag, build, cudart)
            self.change(key, state="complete", path=location, message="Runtime installed via AIO.")
        except Exception as exc:
            self.change(key, state="failed", message=str(exc) or "Runtime operation failed.")
        finally:
            if self.on_change:
                try:self.on_change()
                except Exception as exc:self.change(key, message=str(self.status(key)["job"].get("message") or "")+" Provider sync failed: "+str(exc))

    def start(self, key, action, tag=None, asset=None, cudart=False, include_pre=False, pre_action=None):
        self.llama["require_windows"]()
        with self.lock:
            if any(self.status(k)["job"]["state"] in ACTIVE for k in ("llama-cpp", "strata", "basalt")):
                raise self.Error("Another AIO runtime operation is running.")
            if action == "install" and self.rows(key):
                raise self.Error("A runtime is already installed. Use Update or Uninstall first.")
            if action in {"update", "uninstall"} and not self.rows(key):
                raise self.Error("No runtime installed via AIO.")
            if action == "update":
                self.one(key)
            # Cross-process lease prevents a chat request from starting a model
            # between unload and runtime replacement, or while extracting/installing.
            acquire = runpy.run_path(str(Path(__file__).with_name("operation_lock.py")))["acquire"]
            try:
                lease = acquire(self.data, key)
            except (OSError, ValueError, RuntimeError) as exc:
                raise self.Error("Runtime is busy or unavailable: " + str(exc)) from None
            try:
                if pre_action is not None:
                    pre_action()
                self.change(key, state="queued", action=action, total=0, downloaded=0,
                            tag=tag, asset=asset, current_asset=None, message=None, path=None)
                def worker():
                    try:
                        self.run(key, action, tag, asset, cudart, include_pre)
                    finally:
                        lease.close()
                threading.Thread(target=copy_context().run, args=(worker,),
                                 daemon=True, name="aio-" + key + "-" + action).start()
            except Exception as exc:
                lease.close()
                raise self.Error("Runtime operation could not start: " + str(exc)) from None
            return self.status(key)["job"]
