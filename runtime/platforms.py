"""Runtime setup platform dispatch (runs on the Hermes host, not the UI client)."""
import platform


def windows_setup():
    return {"platform": "Windows", "supported": True,
            "message": "Windows host detected."}


def linux_setup():
    # Future Linux implementation belongs here.
    return {"platform": "Linux", "supported": False,
            "message": "Setup is not supported on Linux."}


def macos_setup():
    # Future macOS implementation belongs here.
    return {"platform": "macOS", "supported": False,
            "message": "Setup is not supported on macOS."}


def setup_platform():
    system = platform.system()
    handlers = {"Windows": windows_setup, "Linux": linux_setup, "Darwin": macos_setup}
    if system in handlers:
        return handlers[system]()
    return {"platform": system or "Unknown", "supported": False,
            "message": "Setup is not supported on this platform."}
