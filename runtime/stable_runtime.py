"""Stable Windows release installers for Basalt and Strata."""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import tomllib
import urllib.parse
from pathlib import Path

REPOS = {"basalt": "jesdga95/basalt", "strata": "Niko1221/Strata"}
BASALT = re.compile(r"basalt-(v[\d.]+)-windows-(x64|arm64)\.zip\Z")
CONTROL = re.compile(r"strata-(?:control|terminal)-([\d.]+)-windows-x86_64\.zip\Z")
ENGINE = re.compile(r"strata-([a-z0-9][a-z0-9-]*)-([\d.]+)-windows-x86_64-([a-z0-9][a-z0-9-]*)\.tar\.gz\Z")
BUSY = {"queued", "downloading", "extracting", "preparing"}
# Basalt's helper tools are explicitly pinned at reviewed upstream immutable
# releases. Never execute a PATH uv, download an unpinned interpreter, or
# let uv alter global Python. Pins from official GitHub release metadata.
BOOTSTRAP_PINS = {
    "x86_64": {
        "uv": ("astral-sh/uv", "0.14.0", "uv-x86_64-pc-windows-msvc.zip", 15_809_813,
               "4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f"),
        "python": ("astral-sh/python-build-standalone", "20261215",
                   "cpython-3.12.16+20261215-x86_64-pc-windows-msvc-install_only.tar.gz", 47_572_318,
                   "b5bd28026facbca690b9bd546d98e638a1fa9351298de0896f0d31073c4e7a81"),
    },
    "aarch64": {
        "uv": ("astral-sh/uv", "0.14.0", "uv-aarch64-pc-windows-msvc.zip", 16_033_577,
               "8499027486706f43a068b484e8ff22cc2eafe84d9207da46de848832544ff404"),
        "python": ("astral-sh/python-build-standalone", "20261215",
                   "cpython-3.12.16+20261215-aarch64-pc-windows-msvc-install_only.tar.gz", 44_880_407,
                   "a842b95eceea309be6ab2bafc75c53babf777b8a587ea77d972bca227305e64c"),
    }
}


class StableRuntime:
    def __init__(self, provider, shared, root):
        self.provider = provider
        self.shared = shared
        self.Error = shared["InstallerError"]
        self.root = Path(root)
        self.repo = REPOS[provider]
        self.lock = threading.RLock()
        self.job = {"state": "idle"}
        self.catalog = {}

    def api(self, suffix, repo=None):
        return self.shared["api_json"](suffix, "https://api.github.com/repos/" + (repo or self.repo) + "/releases")

    def asset(self, raw, tag, repo=None):
        return self.shared["asset_info"](raw, tag, "https://github.com/" + (repo or self.repo) + "/releases/download",
                                         r"(?:\.zip|\.tar\.gz)")

    def release(self, raw):
        tag = raw.get("tag_name", "")
        if raw.get("draft") or raw.get("prerelease") or not isinstance(tag, str) or not self.shared["TAG"].fullmatch(tag):
            return None
        assets = [a for x in raw.get("assets", []) if (a := self.asset(x, tag))]
        builds = []
        if self.provider == "basalt":
            for a in assets:
                m = BASALT.fullmatch(a["name"])
                if m and m[1] == tag:
                    builds.append({**a, "type": "Windows " + m[2], "variant": m[2], "files": [a]})
        else:
            # Strata desktop MSI/EXE would install outside Hermes. Pair its official
            # portable control package with a model-shape-specific engine archive.
            controls = [(a, CONTROL.fullmatch(a["name"])) for a in assets]
            controls = [(a, m) for a, m in controls if m]
            if not controls:
                return None
            control, _ = max(controls, key=lambda pair: tuple(map(int, pair[1][1].split("."))))
            for a in assets:
                m = ENGINE.fullmatch(a["name"])
                if not m:
                    continue
                variant = f"{m[1]}-{m[2]}-{m[3]}"
                builds.append({**a, "size": a["size"] + control["size"],
                               "type": f"{m[1]} / {m[3]} (engine {m[2]})",
                               "variant": variant, "files": [control, a]})
        if not builds:
            return None
        if self.provider == "basalt":
            host = "arm64" if platform.machine().lower() in {"arm64", "aarch64"} else "x64"
            builds.sort(key=lambda a: (a["variant"] != host, a["type"]))
        else:
            builds.sort(key=lambda a: a["type"])
        return {"tag": tag, "name": raw.get("name") or tag, "prerelease": False,
                "published_at": raw.get("published_at"), "builds": builds}

    def releases(self, page=1, refresh=False):
        self.shared["require_windows"]()
        if not 1 <= page <= 100:
            raise self.Error("Invalid release page.")
        with self.lock:
            cached = self.catalog.get(page)
            if cached and not refresh and time.monotonic() - cached[0] < 180:
                return cached[1]
        rows = self.api(f"?per_page=30&page={page}")
        if not isinstance(rows, list):
            raise self.Error("Unexpected release catalog response.")
        result = {"releases": [r for x in rows if (r := self.release(x))], "has_more": len(rows) == 30, "page": page}
        with self.lock:
            self.catalog[page] = (time.monotonic(), result)
        return result

    def select(self, tag, asset):
        if not isinstance(tag, str) or not self.shared["TAG"].fullmatch(tag):
            raise self.Error("Invalid release tag.")
        row = self.release(self.api("/tags/" + urllib.parse.quote(tag, safe="")))
        if not row or row["tag"] != tag:
            raise self.Error("Select an official stable release.")
        build = next((b for b in row["builds"] if b["name"] == asset), None)
        if not build:
            raise self.Error("Select a supported Windows build with official SHA-256 digests from this release.")
        return build

    def installed(self, root=None):
        root = Path(root) if root is not None else self.root
        if not root.is_dir():
            return []
        rows = []
        for marker in root.glob("*/*/aio-install.json"):
            try:
                self.shared["safe_directory"](marker.parent, root)
                if marker.is_symlink() or getattr(marker.lstat(), "st_file_attributes", 0) & 0x400:
                    continue
                data = json.loads(marker.read_text(encoding="utf-8"))
                asset = BASALT.fullmatch(data["asset"]) if self.provider == "basalt" else ENGINE.fullmatch(data["asset"])
                if (data["provider"] != self.provider or not data["required"] or not asset or
                        data["tag"] != marker.parent.parent.name or not self.shared["TAG"].fullmatch(data["tag"]) or
                        not self.shared["receipt_hashes"](data)):
                    continue
                variant = asset[2] if self.provider == "basalt" else f"{asset[1]}-{asset[2]}-{asset[3]}"
                if marker.parent.name != variant or (self.provider == "basalt" and asset[1] != data["tag"]):
                    continue
                names = data["required"]
                if not isinstance(names, list) or data["server"] not in names:
                    continue
                required = [Path(name) for name in names]
                if any(name.is_absolute() or ".." in name.parts for name in required):
                    continue
                for name in required:
                    self.shared["safe_directory"](marker.parent / name, marker.parent)
                if not all((marker.parent / name).is_file() for name in required):
                    continue
                server_name = Path(data["server"]).name.lower()
                if self.provider == "basalt" and server_name != "basalt.exe":
                    continue
                if self.provider == "strata" and not re.fullmatch(r"strata(?:-[a-z0-9-]+)?\.exe", server_name):
                    continue
                rows.append({"tag": data["tag"], "asset": data["asset"], "path": str(marker.parent),
                             "server": str(marker.parent / data["server"]), "variant": marker.parent.name})
            except (OSError, ValueError, KeyError, TypeError, self.Error):
                continue
        return sorted(rows, key=lambda r: (r["tag"], r["asset"]), reverse=True)

    def status(self):
        with self.lock:
            job = dict(self.job)
        return {"installed": self.installed(), "job": job}

    def update(self, **changes):
        with self.lock:
            self.job.update(changes)

    def fetch(self, a, dest, downloaded, total):
        return self.shared["download"](a, dest, downloaded, total, self.update)

    def extract_tar(self, archive, root):
        reserved = re.compile(r"^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.I)
        seen = set()
        expanded = 0
        with tarfile.open(archive, "r|gz") as tf:
            for i, member in enumerate(tf):
                if i >= 200_000:
                    raise self.Error("Engine archive contains too many members.")
                raw = member.name.replace("\\", "/")
                bits = raw.rstrip("/").split("/")
                if (any(not b or b in {".", ".."} or b.endswith((" ", ".")) or
                        re.search(r'[:*?"<>|\x00-\x1f]', b) or reserved.match(b) for b in bits)
                        or not (member.isdir() or member.isfile())):
                    raise self.Error("Unsafe path or link in Strata engine archive.")
                key = "/".join(bits).casefold()
                target = root.joinpath(*bits)
                if key in seen or not target.resolve().is_relative_to(root.resolve()):
                    raise self.Error("Duplicate or escaping engine archive path.")
                seen.add(key)
                expanded += member.size
                if expanded > self.shared["EXTRACT_LIMIT"]:
                    raise self.Error("Engine archive expands beyond the size limit.")
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with tf.extractfile(member) as source, target.open("xb") as dest:
                        shutil.copyfileobj(source, dest, 1024 * 1024)

    def unique(self, root, name):
        matches = list(root.rglob(name))
        if len(matches) != 1 or not matches[0].is_file():
            raise self.Error(f"Archive must contain exactly one {name}.")
        return matches[0]

    def bootstrap_asset(self, tool):
        arch = "aarch64" if platform.machine().lower() in {"arm64", "aarch64"} else "x86_64"
        repo, tag, name, size, sha = BOOTSTRAP_PINS[arch][tool]
        return {"name": name, "size": size, "digest": "sha256:" + sha,
                "url": f"https://github.com/{repo}/releases/download/{tag}/{urllib.parse.quote(name, safe='')}"}

    def bootstrap(self, runtime, hashes, sources):
        tools = runtime / "aio-tools"
        tools.mkdir()
        uv = self.bootstrap_asset("uv")
        archive = tools / "uv.zip"
        python = self.bootstrap_asset("python")
        base = sum(a["size"] for a in sources)
        total = base + uv["size"] + python["size"]
        hashes[uv["name"]] = self.fetch(uv, archive, base, total)
        sources.append(uv)
        self.shared["extract"](archive, tools)
        archive.unlink()
        archive = tools / "cpython.tar.gz"
        target = tools / "cpython"
        target.mkdir()
        hashes[python["name"]] = self.fetch(python, archive, base + uv["size"], total)
        sources.append(python)
        self.extract_tar(archive, target)
        archive.unlink()
        exe = target / "python" / "python.exe"
        if not exe.is_file():
            raise self.Error("Pinned standalone Python archive lacks python/python.exe.")
        return self.unique(tools, "uv.exe"), exe

    def validate_basalt_lock(self, path):
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            packages = data.get("package", [])
            if not isinstance(packages, list) or not packages:
                raise ValueError("Empty uv lock")
            for pkg in packages:
                source = pkg.get("source")
                if source == {"virtual": "."}:
                    continue
                if source != {"registry": "https://pypi.org/simple"}:
                    raise ValueError("Unapproved dependency index or source")
                artifacts = list(pkg.get("wheels", []))
                if pkg.get("sdist"):
                    artifacts.append(pkg["sdist"])
                if not artifacts or not isinstance(pkg.get("version"), str):
                    raise ValueError("Unpinned dependency")
                for artifact in artifacts:
                    url = urllib.parse.urlsplit(artifact.get("url", ""))
                    if (url.scheme != "https" or url.netloc != "files.pythonhosted.org" or url.query or
                            url.fragment or not url.path.startswith("/packages/") or
                            not self.shared["SHA"].fullmatch(artifact.get("hash", ""))):
                        raise ValueError("Unpinned or non-PyPI artifact")
        except (AttributeError, OSError, TypeError, ValueError) as exc:
            raise self.Error("Basalt dependency lock must pin official PyPI artifacts by SHA-256.") from exc

    def prepare_basalt(self, runtime, hashes, sources):
        exe = self.unique(runtime, "basalt.exe")
        project = exe.parent.parent
        if not (project / "uv.lock").is_file() or not (project / "pyproject.toml").is_file():
            raise self.Error("Basalt archive lacks its Python project or lockfile.")
        self.validate_basalt_lock(project / "uv.lock")
        uv, python = self.bootstrap(runtime, hashes, sources)
        # The package installer receives only basic OS paths; no inherited HF
        # tokens, package credentials, alternate indexes, Python or uv overrides.
        allowed = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "TEMP", "TMP", "COMSPEC", "PATHEXT",
                   "USERPROFILE", "LOCALAPPDATA", "APPDATA", "PROGRAMDATA", "PROGRAMFILES",
                   "PROGRAMFILES(X86)", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "NUMBER_OF_PROCESSORS",
                   "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER"}
        env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
        system = Path(env.get("SystemRoot", env.get("SYSTEMROOT", r"C:\Windows")))
        env["PATH"] = os.pathsep.join([str(system / "System32"), str(system)])
        env.update(UV_CACHE_DIR=str(runtime / ".uv-cache"), UV_PROJECT_ENVIRONMENT=str(project / ".venv"),
                   UV_NO_PROGRESS="1", PYTHONNOUSERSITE="1", UV_PYTHON_DOWNLOADS="never")
        command = [str(uv), "sync", "--locked", "--no-dev", "--no-install-project", "--no-build",
                   "--no-config", "--no-python-downloads", "--default-index", "https://pypi.org/simple",
                   "--keyring-provider", "disabled", "--python", str(python)]
        run = subprocess.run(command, cwd=project, env=env, capture_output=True, text=True, errors="replace",
                             timeout=900, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if run.returncode:
            raise self.Error("Basalt Python setup failed: " + (run.stderr or run.stdout)[-1400:])
        py = project / ".venv" / "Scripts" / "python.exe"
        if not py.is_file():
            raise self.Error("Basalt Python setup did not create its private environment.")
        # Windows venv launchers must resolve to this install, never an old
        # staging/legacy directory. Validate by executing the private Python.
        smoke = subprocess.run([str(py), "-I", "-c",
            "import json,sys; print(json.dumps([sys.prefix,sys.base_prefix]))"],
            cwd=project, env=env, capture_output=True, text=True, errors="replace",
            timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            prefix, base_prefix = map(Path, json.loads(smoke.stdout))
            if smoke.returncode or prefix.resolve() != (project / ".venv").resolve() or not base_prefix.resolve().is_relative_to(runtime.resolve()):
                raise ValueError("wrong Python path")
        except (ValueError, TypeError, OSError) as exc:
            raise self.Error("Private Python did not resolve to its durable AIO install.") from exc
        cache = runtime / ".uv-cache"
        if cache.is_dir():
            self.shared["safe_directory"](cache, runtime)
            shutil.rmtree(cache)
        return exe, [exe, py, python, uv]

    def install(self, tag, build):
        self.shared["require_windows"]()
        self.shared["safe_directory"](self.root, self.root.parent)
        if not isinstance(tag, str) or not self.shared["TAG"].fullmatch(tag):
            raise self.Error("Invalid runtime release selection.")
        expected = BASALT.fullmatch(build["name"]) if self.provider == "basalt" else ENGINE.fullmatch(build["name"])
        if not expected:
            raise self.Error("Invalid runtime release asset.")
        variant = expected[2] if self.provider == "basalt" else f"{expected[1]}-{expected[2]}-{expected[3]}"
        if build["variant"] != variant:
            raise self.Error("Invalid runtime build variant.")
        sources = list(build["files"])
        if self.provider == "basalt":
            if expected[1] != tag or len(sources) != 1 or sources[0]["name"] != build["name"]:
                raise self.Error("Basalt runtime asset does not match its release.")
        elif len(sources) != 2 or not CONTROL.fullmatch(sources[0]["name"]) or sources[1]["name"] != build["name"]:
            raise self.Error("Strata runtime assets must pair the official control and engine.")
        for item in sources:
            self.shared["pinned_asset"](item)
            official = f"https://github.com/{self.repo}/releases/download/{tag}/{item['name']}"
            if item["url"] != official:
                raise self.Error("Runtime asset does not match its official upstream release.")
        destination = self.root / tag / variant
        self.shared["safe_directory"](destination, self.root)
        if destination.exists():
            if any(Path(r["path"]) == destination for r in self.installed()):
                return str(destination)
            raise self.Error("Destination exists but is not a verified AIO installation.")
        if self.provider == "basalt":
            arch = "arm64" if platform.machine().lower() in {"arm64", "aarch64"} else "x64"
            if build["variant"] != arch:
                raise self.Error("Select a Basalt build matching this Windows host architecture.")
        self.root.mkdir(parents=True, exist_ok=True)
        total = sum(a["size"] for a in sources)
        if self.provider == "basalt":
            total += sum(self.bootstrap_asset(tool)["size"] for tool in ("uv", "python"))
        if shutil.disk_usage(self.root).free < total * 3 + 512 * 1024**2:
            raise self.Error("Not enough free disk space to install this runtime.")
        published = False
        try:
            with tempfile.TemporaryDirectory(prefix=".install-", dir=self.root) as tmp:
                work = Path(tmp)
                payload = work / "payload"
                payload.mkdir()
                downloaded = 0
                hashes = {}
                for i, a in enumerate(build["files"]):
                    archive = work / ("asset-" + str(i))
                    self.update(state="downloading")
                    hashes[a["name"]] = self.fetch(a, archive, downloaded, total)
                    downloaded += a["size"]
                    self.update(state="extracting", current_asset=a["name"])
                    if self.provider == "strata":
                        target = payload / ("control" if i == 0 else "engine")
                        target.mkdir()
                        if i == 0:
                            self.shared["extract"](archive, target)
                        else:
                            self.extract_tar(archive, target)
                    else:
                        self.shared["extract"](archive, payload)
                    archive.unlink()
                if self.provider == "strata":
                    control = self.unique(payload / "control", "strata.py")
                    python = control.parent / "python" / "python.exe"
                    # Engine binaries include strata.exe and shape-specific names.
                    engines = [p for p in (payload / "engine").rglob("strata*.exe")
                               if re.fullmatch(r"strata(?:-(?:engine|q4-lite|nemochonk|glimmer|[a-z0-9-]+))?\.exe", p.name)
                               and p.name not in {"strata-vision.exe", "strata-bench.exe"}]
                    if not python.is_file() or len(engines) != 1:
                        raise self.Error("Strata archive lacks its bundled Python or a unique native engine.")
                    server, required = engines[0], [engines[0], python, control]
                    record = {"server": server.relative_to(payload).as_posix(),
                              "required": [p.relative_to(payload).as_posix() for p in required]}
                else:
                    self.unique(payload, "basalt.exe")
                    record = {}
                destination.parent.mkdir(parents=True, exist_ok=True)
                self.shared["safe_directory"](destination, self.root)
                payload.rename(destination)
                published = True
                if self.provider == "basalt":
                    self.update(state="preparing", current_asset="Private Python environment")
                    server, required = self.prepare_basalt(destination, hashes, sources)
                    record = {"server": server.relative_to(destination).as_posix(),
                              "required": [p.relative_to(destination).as_posix() for p in required]}
                (destination / "aio-install.json").write_text(json.dumps({
                    "provider": self.provider, "tag": tag, "asset": build["name"], "sha256": hashes,
                    "sources": [{"url": a["url"], "sha256": self.shared["pinned_asset"](a)[7:]} for a in sources],
                    **record
                }, indent=2), encoding="utf-8")
            return str(destination)
        except Exception:
            if published and destination.exists():
                self.shared["safe_directory"](destination, self.root)
                shutil.rmtree(destination)
            raise

    def run(self, tag, asset):
        try:
            location = self.install(tag, self.select(tag, asset))
            self.update(state="complete", path=location, message="Runtime installed via AIO.")
        except Exception as exc:
            self.update(state="failed", message=str(exc) or "Installation failed.")

    def start(self, tag, asset):
        self.shared["require_windows"]()
        with self.lock:
            if self.job.get("state") in BUSY:
                raise self.Error("A runtime installation is already running.")
            self.job = {"state": "queued", "downloaded": 0, "total": 0, "tag": tag, "asset": asset}
            threading.Thread(target=self.run, args=(tag, asset), daemon=True,
                             name="aio-" + self.provider + "-install").start()
            return dict(self.job)
