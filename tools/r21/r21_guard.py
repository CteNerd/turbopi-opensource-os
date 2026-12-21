"""Simulation isolation guard (review R21, ADR-0012 level L1).

Importable by the root conftest and installed automatically in test
subprocesses through ``sitecustomize.py`` in this directory (put this
directory on ``PYTHONPATH``). Once installed, the process cannot open
hardware device nodes, read the vendor install tree, or import the vendor
board SDK, and every HAL backend selector is forced to ``sim``.
"""

from __future__ import annotations

import builtins
import importlib.abc
import io
import os
import re
import sys

# --------------------------------------------------------------------------
# 2. Simulation isolation guard
# --------------------------------------------------------------------------

#: Environment selectors that choose hardware backends. Forced to ``sim``.
SIM_BACKEND_ENV = {
    "HAL_MOTOR_BACKEND": "sim",
    "HAL_HEAD_BACKEND": "sim",
    "HAL_CAMERA_BACKEND": "sim",
    "HAL_SENSOR_BACKEND": "sim",
    "HAL_MOTOR_VENDOR_REQUIRED": "false",
    "HAL_HEAD_VENDOR_REQUIRED": "false",
}

_DEVICE_RE = re.compile(
    r"^/dev/(tty(AMA|S|USB|ACM)?\d*|serial\d*|i2c-\d+|gpiochip\d+|gpiomem\d*|spidev[\d.]+|video\d+|media\d+|mem|jarvis-board.*)$"
)
_VENDOR_TREE_RE = re.compile(r"^/home/[^/]+/(TurboPi|hiwonder-toolbox)(/|$)")
_VENDOR_MODULES = ("HiwonderSDK", "ros_robot_controller_sdk", "hiwonder")


class HardwareAccessBlocked(PermissionError):
    """Raised when a test tries to reach hardware (R21)."""


class VendorSDKBlocked(ImportError):
    """Raised when a test tries to import the vendor SDK (R21).

    Subclasses ImportError so code under test behaves exactly as if the SDK
    were absent (as in CI), while the attempt is still recorded.
    """


_violations: list[str] = []


def _check_path(path) -> None:
    try:
        p = os.fspath(path)
    except TypeError:
        return
    if not isinstance(p, str):
        try:
            p = p.decode()
        except Exception:
            return
    real = os.path.realpath(p) if p.startswith("/dev/") else p
    if _DEVICE_RE.match(p) or _DEVICE_RE.match(real):
        _violations.append(f"device open: {p}")
        raise HardwareAccessBlocked(f"[R21] hardware device access blocked in tests: {p}")
    if _VENDOR_TREE_RE.match(p):
        _violations.append(f"vendor tree read: {p}")
        raise HardwareAccessBlocked(f"[R21] vendor install tree access blocked in tests: {p}")


_real_open = builtins.open
_real_io_open = io.open
_real_os_open = os.open


def _guarded_open(file, *args, **kwargs):
    if not isinstance(file, int):
        _check_path(file)
    return _real_open(file, *args, **kwargs)


def _guarded_os_open(path, *args, **kwargs):
    _check_path(path)
    return _real_os_open(path, *args, **kwargs)


class _VendorSDKFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        top = fullname.split(".")[0]
        if top in _VENDOR_MODULES or fullname.endswith("ros_robot_controller_sdk"):
            _violations.append(f"vendor SDK import: {fullname}")
            raise VendorSDKBlocked(f"[R21] vendor SDK import blocked in tests: {fullname}")
        return None


_FINDER = _VendorSDKFinder()


def _install_guard() -> None:
    os.environ.update(SIM_BACKEND_ENV)
    builtins.open = _guarded_open
    io.open = _guarded_open
    os.open = _guarded_os_open
    if _FINDER not in sys.meta_path:
        sys.meta_path.insert(0, _FINDER)





def install() -> None:
    """Install the guard in the current process (idempotent)."""
    _install_guard()


def violations() -> list:
    """Mutable list of recorded blocked-access attempts in this process."""
    return _violations


GUARD_DIR = os.path.dirname(os.path.abspath(__file__))


def subprocess_env(base: dict | None = None) -> dict:
    """Environment for a child Python process that installs the guard at startup."""
    env = dict(os.environ if base is None else base)
    env.update(SIM_BACKEND_ENV)
    env["JARVIS_R21_GUARD"] = "1"
    env["PYTHONPATH"] = GUARD_DIR + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env
