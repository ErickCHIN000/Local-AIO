"""Local AIO Hermes registration and per-request local runtime relay."""
import logging
import runpy
import sys
from pathlib import Path

def register(ctx):
    host = None
    registry = None
    if sys.platform == "win32":
        host = runpy.run_path(str(Path(__file__).resolve().parent/"runtime/engine_host.py"))
        registry = host["reg"]

    def before(provider="",model="",base_url="",**kwargs):
        if registry is None:
            return
        key = registry["find_key"](provider,base_url)
        if key:
            try:
                host["ensure_server"](key)
            except Exception:
                logging.getLogger(__name__).warning("Local AIO relay unavailable; refresh the AIO provider menu.")

    # Keep the manifest capability truthful on every platform, including catalog CI.
    # Non-Windows hosts are deliberately inert.
    ctx.register_hook("pre_api_request",before)
    if registry is not None:
        try:
            registry["sync"](ensure_relay=host["ensure_server"])
        except Exception:
            logging.getLogger(__name__).warning("Local AIO provider sync failed",exc_info=True)
