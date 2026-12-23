"""Single-install runtime lifecycle. Only AIO receipt-owned folders are changed."""
from pathlib import Path
from contextvars import copy_context
import json
import os
import stat
import tempfile
import runpy
import re
import shutil
import threading
import uuid

BASALT_GENERATED = {".venv", "aio-tools", ".uv-cache", ".uv-python"}

ACTIVE = {"queued", "downloading", "extracting", "preparing", "checking", "uninstalling", "replacing"}


class Lifecycle:
    def __init__(self, root, llama, stable, data=None):
        self.root = Path(root)
        self.data = Path(data) if data is not None else self.root.parent.parent/"plugin-data"/"local-aio"
        self.llama = llama
        self.stable = stable
        self.runtime_root = self.data / "runtimes"
        for key, runtime in self.stable.items():
            runtime.root = self.runtime_root / key
        self.Error = llama["InstallerError"]
        self.lock = threading.RLock()
        self.on_change = None

    def status(self, key):
        if key == "llama-cpp":
            result = self.llama["status"](self.runtime_root / key)
        else:
            result = self.stable[key].status()
        # Legacy is a fallback only; a verified durable install wins.
        storage = "persistent"
        if not result["installed"]:
            result["installed"] = self.legacy_rows(key)
            storage = "legacy" if result["installed"] else None
        result["storage"] = storage
        result["installed"] = [{**r, "storage": storage} for r in result["installed"]]
        return result

    def legacy_rows(self, key):
        root = self.root / key
        return self.llama["installed"](root) if key == "llama-cpp" else self.stable[key].installed(root)

    def durable_rows(self, key):
        root = self.runtime_root / key
        return self.llama["installed"](root) if key == "llama-cpp" else self.stable[key].installed(root)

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
        folder = Path(row["path"]).absolute()
        roots = (self.runtime_root / key, self.root / key)
        root = next((r.absolute() for r in roots if folder.is_relative_to(r.absolute())), None)
        if root is None:
            raise self.Error("Runtime path is outside AIO-owned storage.")
        self.llama["safe_directory"](folder, root)
        if len(folder.relative_to(root.absolute()).parts) != 2 or not (folder / "aio-install.json").is_file():
            raise self.Error("Not a receipt-owned AIO runtime directory.")
        self.llama["safe_directory"](folder / "aio-install.json", root)
        return folder

    def adapter_root(self, key, row):
        return self.path(key, row).parents[2]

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
        # Never traverse a generated uv junction. Windows shutil.rmtree
        # removes junctions themselves (not their targets). Accept only
        # in-tree junctions beneath known Basalt bootstrap directories;
        # unknown, external, dangling or symlink paths fail closed.
        def walk_error(exc):
            raise exc
        for directory, dirs, files in os.walk(folder, topdown=True, followlinks=False, onerror=walk_error):
            for name in [*dirs, *files]:
                child = Path(directory) / name
                info = child.lstat()
                if child.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
                    known = key == "basalt" and any(p.casefold() in BASALT_GENERATED for p in child.relative_to(folder).parts)
                    try:
                        allowed = (known and child.is_junction() and not child.is_symlink() and
                                   child.resolve(strict=True).is_relative_to(folder.resolve(strict=True)))
                    except OSError:
                        allowed = False
                    if not allowed:
                        raise self.Error("Runtime contains a linked path; refusing to remove it.")
                    if name in dirs:
                        dirs.remove(name)
        root = folder.parent.parent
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

    def migrate_legacy(self, key):
        """Upgrade helper: migrate a stopped legacy install before replacing source code.

        Copy first; publish a complete receipt last. A failed migration leaves
        the original location and receipt untouched. No model/config is migrated.
        """
        self.llama["require_windows"]()
        if key not in {"strata", "basalt", "llama-cpp"}:
            raise self.Error("Unknown runtime.")
        acquire = runpy.run_path(str(Path(__file__).with_name("operation_lock.py")))["acquire"]
        with self.lock, acquire(self.data, key):
            return self._migrate_locked(key)

    def _migrate_locked(self, key):
        # Caller holds this engine's cross-process operation lease.
        legacy = self.legacy_rows(key)
        current = self.durable_rows(key)
        if not legacy:
            return current[0] if len(current) == 1 else None
        if len(legacy) != 1 or current:
            raise self.Error("Multiple or conflicting runtime installs; no migration performed.")
        row = legacy[0]
        old = self.path(key, row)
        self.check_stopped(old)
        marker = old / "aio-install.json"
        receipt = json.loads(marker.read_text(encoding="utf-8"))
        hashes = receipt.get("sha256")
        if (not isinstance(hashes, dict) or receipt["asset"] not in hashes or
                any(not isinstance(k, str) or not re.fullmatch(r"[A-Za-z0-9._+-]+", k)
                    or not isinstance(v, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", v)
                    for k, v in hashes.items()) or
                receipt["tag"] != old.parent.name or
                not self.llama["TAG"].fullmatch(receipt["tag"])):
            raise self.Error("Legacy install lacks a matching AIO receipt; no migration performed.")
        # Basalt's generated environments are discarded and rebuilt at the
        # destination. Legacy uv-managed Python can contain junctions to
        # external interpreters; never traverse or copy these directories.
        generated = BASALT_GENERATED if key == "basalt" else set()
        def walk_error(exc):
            raise exc
        for directory, dirs, files in os.walk(old, topdown=True, followlinks=False, onerror=walk_error):
            dirs[:] = [name for name in dirs if name.casefold() not in generated]
            for name in [*dirs, *files]:
                child = Path(directory) / name
                info = child.lstat()
                if child.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400 or not (
                        stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                    raise self.Error("Legacy runtime contains a linked or unsupported path.")
        root = self.runtime_root / key
        destination = root / old.parent.name / old.name
        self.llama["safe_directory"](destination, self.data)
        if destination.exists():
            raise self.Error("Durable destination already exists; original runtime is unchanged.")
        root.mkdir(parents=True, exist_ok=True)
        self.llama["safe_directory"](root, self.data)
        published = False
        try:
            with tempfile.TemporaryDirectory(prefix=".migrate-", dir=root) as tmp:
                payload = Path(tmp) / "payload"
                def ignore(directory, names):
                    ignored = {"aio-install.json"} if Path(directory) == old else set()
                    # Ignore generated directory names, including uv-managed
                    # Python junctions. Other linked paths were rejected above.
                    ignored.update(name for name in names if name.casefold() in generated)
                    return ignored.intersection(names)
                def copy_file(source, target):
                    src = Path(source)
                    self.llama["safe_directory"](src, old)
                    return shutil.copy2(src, target, follow_symlinks=False)
                shutil.copytree(old, payload, ignore=ignore, copy_function=copy_file)
                destination.parent.mkdir(parents=True, exist_ok=True)
                self.llama["safe_directory"](destination, root)
                payload.rename(destination)
                published = True
                if key == "basalt":
                    self.change(key, state="preparing", message="Rebuilding private Python at durable path.")
                    sources = []
                    server, required = self.stable[key].prepare_basalt(destination, hashes, sources)
                    receipt["server"] = server.relative_to(destination).as_posix()
                    receipt["required"] = [p.relative_to(destination).as_posix() for p in required]
                    receipt["sources"] = receipt.get("sources", []) + [
                        {"url": a["url"], "sha256": self.llama["pinned_asset"](a)[7:]} for a in sources]
                # Publish the marker only after preparation; never clobber
                # a marker/file supplied by a runtime archive.
                with (destination / "aio-install.json").open("x", encoding="utf-8") as f:
                    json.dump(receipt, f, indent=2)
                result = self.durable_rows(key)
                if len(result) != 1 or Path(result[0]["path"]) != destination:
                    raise self.Error("Copied runtime failed receipt validation.")
                # Preserve the old runtime until the destination has a
                # verified receipt. Rename to a hidden backup, not delete.
                self.check_stopped(old)
                backup = old.parent.parent / (".migrated-" + uuid.uuid4().hex)
                self.llama["safe_directory"](backup, old.parent.parent)
                old.rename(backup)
                # The valid destination is now authoritative. Never roll
                # it back after the original receipt has been retired.
                published = False
                self.change(key, state="complete", path=str(destination),
                            message="Runtime migrated to persistent Hermes data storage.")
                return result[0]
        except Exception as exc:
            if published and destination.exists():
                self.llama["safe_directory"](destination, root)
                shutil.rmtree(destination)
            self.change(key, state="failed", message=str(exc))
            raise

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
            return self.llama["install"](tag, build, cudart, root=self.runtime_root / key)
        return self.stable[key].install(tag, build)

    def run(self, key, action, tag=None, asset=None, cudart=False, include_pre=False):
        try:
            if action == "migrate":
                self.change(key, state="preparing", message="Moving runtime to persistent storage.")
                self._migrate_locked(key)
                return
            if action == "uninstall":
                rows = self.durable_rows(key) + self.legacy_rows(key)
                for row in rows:
                    self.path(key, row)
                    self.check_stopped(Path(row["path"]))
                self.change(key, state="uninstalling")
                for row in rows:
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
            if action == "migrate" and (len(self.legacy_rows(key)) != 1 or self.durable_rows(key)):
                raise self.Error("Expected one legacy runtime and no persistent runtime.")
            if action not in {"install", "uninstall", "update", "migrate"}:
                raise self.Error("Unknown runtime action.")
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
