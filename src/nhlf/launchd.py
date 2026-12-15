"""Install or remove the two background jobs (macOS LaunchAgents, run while you're logged in):

- tick: runs `run.py tick` once a minute (the logger, stats and predictions).
- web:  keeps `run.py serve --lan` running, so the app is always open on the home network.

Both point at this project folder, so if the folder moves, install them again from the
new place."""
import os
import plistlib
import subprocess
import sys
from pathlib import Path

from . import config

JOBS = {"tick": "local.nhl-forecaster.tick", "web": "local.nhl-forecaster.web"}
LABEL = JOBS["tick"]
WEB_PORT = 8765


def plist_path(job: str = "tick") -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{JOBS[job]}.plist"


def _domain() -> str:
    return f"gui/{os.getuid()}"


def spec(job: str = "tick", port: int = WEB_PORT) -> dict:
    run = [sys.executable, "-I", str(config.ROOT / "run.py")]
    common = {
        "Label": JOBS[job],
        "WorkingDirectory": str(config.ROOT),
        "RunAtLoad": True,
        # Normal priority: "Background" lets macOS hold back timers and network,
        # which would delay polls during live games.
        "ProcessType": "Standard",
        "StandardOutPath": str(config.LOG_DIR / f"launchd.{'' if job == 'tick' else job + '.'}out.log"),
        "StandardErrorPath": str(config.LOG_DIR / f"launchd.{'' if job == 'tick' else job + '.'}err.log"),
    }
    if job == "tick":
        return {**common, "ProgramArguments": [*run, "tick"], "StartInterval": 60,
                # Each tick starts `caffeinate` and exits. Without this, launchd kills the
                # tick's leftover processes, and the Mac could sleep mid-game.
                "AbandonProcessGroup": True}
    return {**common, "ProgramArguments": [*run, "serve", "--lan", "--port", str(port)],
            "KeepAlive": True,         # restart it if it ever stops
            "ThrottleInterval": 30}    # ...but not in a tight loop if the port is taken


def install(job: str = "tick") -> str:
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = plist_path(job)
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["launchctl", "bootout", f"{_domain()}/{JOBS[job]}"], capture_output=True)
    path.write_bytes(plistlib.dumps(spec(job)))
    r = subprocess.run(["launchctl", "bootstrap", _domain(), str(path)], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"launchctl bootstrap failed: {r.stderr.strip() or r.returncode}")
    return f"installed {path}"


def uninstall(job: str = "tick") -> str:
    subprocess.run(["launchctl", "bootout", f"{_domain()}/{JOBS[job]}"], capture_output=True)
    path = plist_path(job)
    if path.exists():
        path.unlink()
        return f"removed {path}"
    return "was not installed"


def is_installed(job: str = "tick") -> bool:
    r = subprocess.run(["launchctl", "print", f"{_domain()}/{JOBS[job]}"], capture_output=True)
    return r.returncode == 0
