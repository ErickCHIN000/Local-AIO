"""Windows llama.cpp installer. Only official release assets are accepted."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import stat
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "llama-cpp"
API = "https://api.github.com/repos/ggml-org/llama.cpp/releases"
DOWNLOAD = "https://github.com/ggml-org/llama.cpp/releases/download"
LIMIT = 3 * 1024**3
EXTRACT_LIMIT = 10 * 1024**3
RATE_LIMIT = 55 * 1024**2
TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
BUILD = re.compile(r"llama-([A-Za-z0-9._-]+)-bin-win-([a-z0-9][a-z0-9._-]*-(?:x64|arm64))\.zip\Z")
SHA = re.compile(r"sha256:[a-fA-F0-9]{64}\Z")
# Only official upstream release repositories. Runtime updates never replace
# the reviewed Python/JS plugin itself.
UPSTREAM_REPOS = frozenset({
    "ggml-org/llama.cpp", "jesdga95/basalt", "Niko1221/Strata",
    "astral-sh/uv", "astral-sh/python-build-standalone",
})
API_BASES = frozenset("https://api.github.com/repos/" + repo + "/releases" for repo in UPSTREAM_REPOS)
DOWNLOAD_BASES = frozenset("https://github.com/" + repo + "/releases/download" for repo in UPSTREAM_REPOS)
CDN_HOSTS = frozenset({"release-assets.githubusercontent.com", "objects.githubusercontent.com",
                       "github-releases.githubusercontent.com"})
LOCK = threading.RLock()
JOB = {"state": "idle"}
CATALOG = {}


class InstallerError(Exception):
    pass


def parsed_https(url):
    try:
        parsed = urllib.parse.urlsplit(url)
        if (parsed.scheme != "https" or not parsed.hostname or
                parsed.netloc != parsed.hostname or parsed.fragment):
            raise ValueError("Unsafe HTTPS URL")
        return parsed
    except (ValueError, TypeError) as exc:
        raise InstallerError("Only official HTTPS release URLs are accepted.") from exc


def api_url(url):
    parsed = parsed_https(url)
    base = next((b for b in API_BASES
                 if url.startswith(b) and url[len(b):len(b)+1] in {"", "/", "?"}), None)
    if base is None or parsed.hostname != "api.github.com":
        raise InstallerError("Release metadata is not from an official upstream repository.")
    suffix = url[len(base):]
    if suffix in {"", "/latest"} or re.fullmatch(r"\?per_page=30&page=([1-9]|[1-9][0-9]|100)", suffix):
        return
    if suffix.startswith("/tags/") and TAG.fullmatch(suffix[6:]):
        return
    raise InstallerError("Invalid official release metadata endpoint.")


def download_url(url, name=None):
    parsed = parsed_https(url)
    base = next((b for b in DOWNLOAD_BASES if url.startswith(b + "/")), None)
    if base is None or parsed.hostname != "github.com" or parsed.query:
        raise InstallerError("Release asset is not from an official upstream repository.")
    tail = url[len(base)+1:].split("/")
    if len(tail) != 2 or not TAG.fullmatch(tail[0]):
        raise InstallerError("Invalid official release asset URL.")
    asset_name = urllib.parse.unquote(tail[1])
    if (not re.fullmatch(r"[A-Za-z0-9._+-]+", asset_name) or asset_name in {".", ".."} or
            tail[1] not in {asset_name, urllib.parse.quote(asset_name, safe="")} or
            (name is not None and name != asset_name)):
        raise InstallerError("Invalid official release asset name.")


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old = parsed_https(req.full_url)
        new = parsed_https(newurl)
        if old.hostname == "api.github.com":
            # A renamed/moved repository is not automatically an approved upstream.
            if newurl != req.full_url:
                raise InstallerError("Release metadata redirected; refusing a different source.")
        elif old.hostname == "github.com":
            download_url(req.full_url)
            if new.hostname not in CDN_HOSTS and newurl != req.full_url:
                raise InstallerError("Download redirected outside official GitHub release storage.")
        elif old.hostname in CDN_HOSTS:
            if new.hostname not in CDN_HOSTS:
                raise InstallerError("Download redirected outside official GitHub release storage.")
        else:
            raise InstallerError("Unexpected release download redirect source.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


OPENER = urllib.request.build_opener(SafeRedirect())


def require_windows():
    if platform.system() != "Windows":
        raise InstallerError("Setup is not supported on this platform.")


def request(url, accept):
    if parsed_https(url).hostname == "api.github.com":
        api_url(url)
    else:
        download_url(url)
    return OPENER.open(urllib.request.Request(url, headers={
        "User-Agent": "Hermes-Local-AIO/0.2",
        "Accept": accept
    }), timeout=45)


def api_json(suffix, api=API):
    try:
        with request(api + suffix, "application/vnd.github+json") as response:
            data = response.read(32 * 1024**2 + 1)
            if len(data) > 32 * 1024**2:
                raise InstallerError("Release response exceeds the allowed size.")
            return json.loads(data)
    except urllib.error.HTTPError as exc:
        raise InstallerError(f"GitHub release lookup failed (HTTP {exc.code}). Try again later.") from exc
    except (OSError, ValueError) as exc:
        raise InstallerError("Could not read the GitHub release catalog.") from exc


def asset_info(asset, tag, download_base=DOWNLOAD, extensions=r"\.zip"):
    if (not isinstance(asset, dict) or download_base not in DOWNLOAD_BASES or
            not isinstance(tag, str) or not TAG.fullmatch(tag)):
        return None
    name = asset.get("name", "")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9._+-]+" + extensions, name):
        return None
    url = f"{download_base}/{tag}/{urllib.parse.quote(name, safe='')}"
    size, digest = asset.get("size"), asset.get("digest")
    # Fail closed. Missing legacy digests never become executable downloads.
    if (asset.get("browser_download_url") != url or type(size) is not int or not 0 < size <= LIMIT or
            not isinstance(digest, str) or not SHA.fullmatch(digest) or
            asset.get("state", "uploaded") != "uploaded"):
        return None
    return {"name": name, "size": size, "digest": digest.lower(), "url": url}


def release_info(raw):
    tag = raw.get("tag_name", "")
    if raw.get("draft") or not isinstance(tag, str) or not TAG.fullmatch(tag):
        return None
    all_assets = {}
    for item in raw.get("assets", []):
        a = asset_info(item, tag)
        if a:
            all_assets[a["name"]] = a
    builds = []
    for name, item in all_assets.items():
        match = BUILD.fullmatch(name)
        if not match or match.group(1) != tag:
            continue
        variant = match.group(2)
        sidecar = None
        if variant.startswith("cuda-"):
            sidecar = all_assets.get(f"cudart-llama-bin-win-{variant}.zip") or all_assets.get(
                f"cudart-llama-{tag}-bin-win-{variant}.zip")
        builds.append({**item, "type": variant, "cudart": sidecar})
    return {"tag": tag, "name": raw.get("name") or tag, "prerelease": bool(raw.get("prerelease")),
            "published_at": raw.get("published_at"), "builds": sorted(builds, key=lambda a: a["type"])}


def resolved_release(raw):
    """Resolve stable version tags to their official nightly binary assets."""
    result = release_info(raw)
    if not result or result["builds"] or result["prerelease"]:
        return result
    tag = result["tag"]
    pointer = next((asset_info(a, tag, extensions=r"\.txt") for a in raw.get("assets", [])
                    if a.get("name") == "nightly-tag.txt"), None)
    if not pointer or pointer["size"] > 128:
        return result
    with request(pointer["url"], "application/octet-stream") as response:
        data = response.read(129)
    if len(data) != pointer["size"] or \
            "sha256:" + hashlib.sha256(data).hexdigest() != pointer["digest"]:
        raise InstallerError("Stable release build pointer failed verification.")
    build_tag = data.decode("ascii").strip()
    if not re.fullmatch(r"b[0-9]+", build_tag):
        raise InstallerError("Unexpected stable release build pointer.")
    nightly = release_info(api_json("/tags/" + build_tag))
    if not nightly or nightly["tag"] != build_tag:
        raise InstallerError("Stable release binary build was not found.")
    result["builds"] = nightly["builds"]
    result["build_tag"] = build_tag
    result["name"] = tag + " (" + build_tag + ")"
    return result


def releases(page=1, refresh=False):
    require_windows()
    if not 1 <= page <= 100:
        raise InstallerError("Invalid release page.")
    with LOCK:
        cached = CATALOG.get(page)
        if cached and not refresh and time.monotonic() - cached[0] < 180:
            return cached[1]
    raw = api_json(f"?per_page=30&page={page}")
    if not isinstance(raw, list):
        raise InstallerError("Unexpected GitHub release response.")
    rows = [r for x in raw if (r := resolved_release(x)) and r["builds"]]
    if page == 1:
        try:
            stable_raw = api_json("/latest")
            for _ in range(3):
                latest = resolved_release(stable_raw)
                if latest and not latest["prerelease"] and not any(r["tag"] == latest["tag"] for r in rows):
                    rows.append(latest)
                previous = re.search(r"Changelog since \[(v[0-9]+\.[0-9]+\.[0-9]+)\]\(https://github\.com/ggml-org/llama\.cpp/releases/tag/\1\)", stable_raw.get("body") or "")
                if not previous or (latest and previous[1] == latest["tag"]):
                    break
                if _ < 2:
                    stable_raw = api_json("/tags/" + previous[1])
        except (InstallerError, OSError, UnicodeError):
            if not any(not r["prerelease"] for r in rows):
                raise
    result = {"releases": rows, "has_more": len(raw) == 30, "page": page}
    with LOCK:
        CATALOG[page] = (time.monotonic(), result)
    return result


def select_build(tag, asset, cudart, include_prereleases):
    if not isinstance(tag, str) or not TAG.fullmatch(tag):
        raise InstallerError("Invalid release tag.")
    result = resolved_release(api_json("/tags/" + urllib.parse.quote(tag, safe="")))
    if not result or result["tag"] != tag:
        raise InstallerError("Release not found.")
    if result["prerelease"] and not include_prereleases:
        raise InstallerError("Enable prereleases to install this release.")
    build = next((x for x in result["builds"] if x["name"] == asset), None)
    if not build:
        raise InstallerError("Select a Windows build with an official SHA-256 digest from this release.")
    if cudart and not build["cudart"]:
        raise InstallerError("This build has no matching CUDA runtime archive.")
    return build


def safe_directory(path, base):
    path = path.absolute()
    base = base.absolute()
    if not path.is_relative_to(base) or not path.resolve().is_relative_to(base.resolve()):
        raise InstallerError("Installation path leaves the AIO directory.")
    for item in (path, *path.parents):
        if item.exists() and (
            item.is_symlink() or getattr(item.lstat(), "st_file_attributes", 0) & 0x400
        ):
            raise InstallerError("Installation directory contains a linked path.")


def receipt_hashes(data):
    """Only known installer receipts with archive SHA-256 metadata are owned."""
    hashes = data.get("sha256")
    return (isinstance(hashes, dict) and data.get("asset") in hashes and
            all(isinstance(k, str) and re.fullmatch(r"[A-Za-z0-9._+-]+", k) and
                isinstance(v, str) and re.fullmatch(r"[a-fA-F0-9]{64}", v)
                for k, v in hashes.items()))


def installed(root=ROOT):
    if not root.is_dir():
        return []
    rows = []
    for marker in root.glob("*/*/aio-install.json"):
        try:
            safe_directory(marker.parent, root)
            if marker.is_symlink() or getattr(marker.lstat(), "st_file_attributes", 0) & 0x400:
                continue
            data = json.loads(marker.read_text(encoding="utf-8"))
            build = BUILD.fullmatch(data["asset"])
            cudart = data["cudart"]
            if (not build or type(cudart) is not bool or data["tag"] != marker.parent.parent.name or
                    not TAG.fullmatch(data["tag"]) or marker.parent.name != build[2] + ("-with-cudart" if cudart else "") or
                    (cudart and not build[2].startswith("cuda-")) or
                    not receipt_hashes(data)):
                continue
            rel = Path(data["server"])
            if rel.is_absolute() or ".." in rel.parts:
                continue
            exe = marker.parent / rel
            safe_directory(exe, marker.parent)
            if exe.is_file() and exe.name.lower() == "llama-server.exe":
                rows.append({"tag": data["tag"], "asset": data["asset"], "cudart": data["cudart"],
                             "path": str(marker.parent), "server": str(exe), "variant": marker.parent.name})
        except (OSError, ValueError, KeyError, TypeError, InstallerError):
            continue
    return sorted(rows, key=lambda row: (row["tag"], row["asset"], row["cudart"]), reverse=True)


def update_job(**changes):
    with LOCK:
        JOB.update(changes)


def status(root=ROOT):
    with LOCK:
        state = dict(JOB)
    return {"installed": installed(root), "job": state}


def pinned_asset(asset):
    if not isinstance(asset, dict):
        raise InstallerError("Invalid release asset.")
    name, size, expected = asset.get("name"), asset.get("size"), asset.get("digest")
    if (not isinstance(name, str) or type(size) is not int or not 0 < size <= LIMIT or
            not isinstance(expected, str) or not SHA.fullmatch(expected)):
        raise InstallerError("Release asset lacks a valid pinned SHA-256 digest.")
    download_url(asset.get("url"), name)
    return expected.lower()


def download(asset, dest, base_bytes, total_bytes, progress=update_job):
    expected = pinned_asset(asset)
    digest = hashlib.sha256()
    received = 0
    created = False
    start = time.monotonic()
    try:
        with request(asset["url"], "application/octet-stream") as response, dest.open("xb") as out:
            created = True
            while chunk := response.read(1024 * 1024):
                received += len(chunk)
                if received > asset["size"]:
                    raise InstallerError("Download exceeded GitHub's declared size.")
                out.write(chunk)
                digest.update(chunk)
                progress(downloaded=base_bytes + received, total_bytes=total_bytes, current_asset=asset["name"])
                wait = received / RATE_LIMIT - (time.monotonic() - start)
                if wait > 0:
                    time.sleep(wait)
        if received != asset["size"]:
            raise InstallerError("Incomplete release archive.")
        if "sha256:" + digest.hexdigest() != expected:
            raise InstallerError("SHA-256 verification failed.")
        return digest.hexdigest()
    except Exception:
        if created:
            dest.unlink(missing_ok=True)
        raise


def extract(archive, destination):
    # Never allow Windows device names, NTFS streams, absolute/traversing paths or symlinks.
    reserved = re.compile(r"^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.I)
    seen = set()
    expanded = 0
    with zipfile.ZipFile(archive) as z:
        if len(z.infolist()) > 200_000:
            raise InstallerError("Release archive contains too many members.")
        for member in z.infolist():
            raw = member.filename.replace("\\", "/")
            bits = raw.rstrip("/").split("/")
            if (not bits or any(not b or b in {".", ".."} or b.endswith((" ", ".")) or
                                re.search(r'[:*?"<>|\x00-\x1f]', b) or reserved.match(b) for b in bits)
                or stat.S_IFMT(member.external_attr >> 16) not in {0, stat.S_IFREG, stat.S_IFDIR}
                or member.external_attr & 0x400):
                raise InstallerError("Unsafe path in release archive.")
            target = destination.joinpath(*bits)
            if not target.resolve().is_relative_to(destination.resolve()):
                raise InstallerError("Archive path escapes installation.")
            key = "/".join(bits).casefold()
            if key in seen:
                raise InstallerError("Duplicate path in release archive.")
            seen.add(key)
            expanded += member.file_size
            if expanded > EXTRACT_LIMIT:
                raise InstallerError("Release archive expands beyond the size limit.")
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    # A sidecar must never silently overwrite an executable or other build file.
                    raise InstallerError(f"Release archives contain overlapping file: {target.name}")
                with z.open(member) as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)


def install(tag, build, cudart, root=ROOT):
    require_windows()
    safe_directory(root, root.parent)
    if not isinstance(tag, str) or not TAG.fullmatch(tag) or not BUILD.fullmatch(build["name"]):
        raise InstallerError("Invalid runtime release selection.")
    parsed_build = BUILD.fullmatch(build["name"])
    build_tag, build_type = parsed_build.groups()
    if build["type"] != build_type:
        raise InstallerError("Invalid runtime build variant.")
    assets = [build, build["cudart"]] if cudart else [build]
    if cudart and (not isinstance(build["cudart"], dict) or not build_type.startswith("cuda-") or
                   build["cudart"].get("name") not in {f"cudart-llama-bin-win-{build_type}.zip",
                                                       f"cudart-llama-{build_tag}-bin-win-{build_type}.zip"}):
        raise InstallerError("Invalid paired CUDA runtime asset.")
    for asset in assets:
        pinned_asset(asset)
        if asset["url"] != f"{DOWNLOAD}/{build_tag}/{asset['name']}":
            raise InstallerError("Runtime asset does not match its official llama.cpp build.")
    variant = build_type + ("-with-cudart" if cudart else "")
    destination = root / tag / variant
    safe_directory(destination, root)
    if destination.exists():
        if any(Path(row["path"]) == destination for row in installed(root)):
            return str(destination)
        raise InstallerError("Destination already exists but is not a verified AIO installation.")
    root.mkdir(parents=True, exist_ok=True)
    total = sum(x["size"] for x in assets)
    if shutil.disk_usage(root).free < total * 3 + 128 * 1024**2:
        raise InstallerError("Not enough free disk space to stage this runtime.")
    with tempfile.TemporaryDirectory(prefix=".install-", dir=root) as tmp:
        work = Path(tmp)
        payload = work / "payload"
        payload.mkdir()
        downloaded = 0
        hashes = {}
        for idx, asset in enumerate(assets):
            archive = work / f"asset-{idx}.zip"
            update_job(state="downloading")
            hashes[asset["name"]] = download(asset, archive, downloaded, total)
            downloaded += asset["size"]
            update_job(state="extracting", current_asset=asset["name"])
            if idx == 0:
                extract(archive, payload)
                servers = list(payload.rglob("llama-server.exe"))
                if len(servers) != 1:
                    raise InstallerError("ZIP did not contain exactly one llama-server.exe.")
                server = servers[0]
            else:
                extract(archive, server.parent)
                if not any(p.is_file() for p in server.parent.rglob("cudart*.dll")):
                    raise InstallerError("CUDA runtime archive did not contain cudart DLLs.")
            archive.unlink()
        manifest = {"tag": tag, "asset": build["name"], "cudart": cudart,
                    "server": server.relative_to(payload).as_posix(), "sha256": hashes, "variant": variant,
                    "sources": [{"url": a["url"], "sha256": pinned_asset(a)[7:]} for a in assets]}
        marker = payload / "aio-install.json"
        marker.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        destination.parent.mkdir(parents=True, exist_ok=True)
        safe_directory(destination, root)
        # Publish only a complete installation; never overwrite an existing install.
        payload.rename(destination)
    return str(destination)


def run_install(tag, asset, cudart, include_prereleases):
    try:
        build = select_build(tag, asset, cudart, include_prereleases)
        location = install(tag, build, cudart)
        update_job(state="complete", path=location, message="Runtime installed via AIO.")
    except Exception as exc:
        update_job(state="failed", message=str(exc) or "Installation failed.")


def start_install(tag, asset, cudart=False, include_prereleases=False):
    require_windows()
    with LOCK:
        if JOB.get("state") in {"queued", "downloading", "extracting"}:
            raise InstallerError("An AIO runtime installation is already running.")
        JOB.clear()
        JOB.update(state="queued", downloaded=0, total=0, tag=tag, asset=asset)
        thread = threading.Thread(target=run_install, args=(tag, asset, cudart, include_prereleases),
                                  daemon=True, name="aio-llama-install")
        thread.start()
        return dict(JOB)
