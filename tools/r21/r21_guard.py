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
import shlex
import subprocess
import sys
import threading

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
    # Subdirectory aliases (/dev/serial/by-id/..., /dev/v4l/by-path/..., /dev/bus/usb/...)
    # are matched by path, so access fails even on a host where the device is absent.
    r"^/dev/(tty.*|serial(\d*|/.+)|v4l/.+|bus/usb/.+|i2c-\d+|gpiochip\d+|gpiomem\d*|spidev[\d.]+|video\d+"
    r"|media\d+|mem|jarvis-board.*)$"
)
_VENDOR_TREE_RE = re.compile(r"^/home/[^/]+/(TurboPi|hiwonder-toolbox)(/|$)")
_VENDOR_MODULES = ("HiwonderSDK", "ros_robot_controller_sdk", "hiwonder")


class HardwareAccessBlocked(PermissionError):
    """Raised when a test tries to reach hardware (R21)."""


class SystemCommandBlocked(PermissionError):
    """Raised when a test tries to run a power, privilege or service-changing command (R21)."""


class VendorSDKBlocked(ImportError):
    """Raised when a test tries to import the vendor SDK (R21).

    Subclasses ImportError so code under test behaves exactly as if the SDK
    were absent (as in CI), while the attempt is still recorded.
    """


_violations: list[str] = []
#: Guards _violations and the ledger offset: a record from another thread can never
#: fall between pending()'s snapshot and its clear (PR #97 review, round 7).
_state_lock = threading.RLock()

GUARD_DIR = os.path.dirname(os.path.abspath(__file__))


def _to_str(path):
    try:
        p = os.fspath(path)
    except TypeError:
        return None
    if isinstance(p, bytes):
        try:
            p = os.fsdecode(p)
        except Exception:
            return None
    return p if isinstance(p, str) else None


def _base_dir(dir_fd) -> str:
    """Directory a relative path is resolved against (``dir_fd`` or the cwd)."""
    if dir_fd is not None:
        try:
            return os.readlink(f"/proc/self/fd/{dir_fd}")
        except OSError:
            pass
    try:
        return os.getcwd()
    except OSError:
        return "/"


def _candidates(p: str, dir_fd=None) -> list:
    """The literal, absolute and symlink-resolved forms of ``p``.

    Relative paths (after ``chdir('/dev')`` or with ``dir_fd``) and symlinks
    that point at device nodes must not escape the check (review on PR #97).
    """
    absolute = p if os.path.isabs(p) else os.path.join(_base_dir(dir_fd), p)
    # Resolve symlinks on the *unnormalized* path: normalizing first would turn
    # "/tmp/alias/../dev/x" (alias -> /dev) into "/tmp/dev/x" and hide the device.
    try:
        real = os.path.realpath(absolute)
    except (OSError, ValueError):
        real = absolute
    return [p, absolute, os.path.normpath(absolute), real]


def _record(entry: str) -> None:
    with _state_lock:
        _violations.append(entry)
        _ledger_append(entry)


def _check_path(path, dir_fd=None) -> None:
    p = _to_str(path)
    if p is None:
        return
    forms = _candidates(p, dir_fd)
    if any(_DEVICE_RE.match(f) for f in forms):
        _record(f"device open: {p}")
        raise HardwareAccessBlocked(f"[R21] hardware device access blocked in tests: {p}")
    if any(_VENDOR_TREE_RE.match(f) for f in forms):
        _record(f"vendor tree read: {p}")
        raise HardwareAccessBlocked(f"[R21] vendor install tree access blocked in tests: {p}")


_real_open = builtins.open
_real_io_open = io.open
_real_os_open = os.open


def _guarded_open(file, *args, **kwargs):
    if not isinstance(file, int):
        _check_path(file)
    return _real_open(file, *args, **kwargs)


def _guarded_os_open(path, *args, **kwargs):
    _check_path(path, kwargs.get("dir_fd"))
    return _real_os_open(path, *args, **kwargs)


#: Native hardware libraries. They open devices from C, below the Python
#: ``open`` hooks, so importing them is blocked outright under test.
_HARDWARE_LIBS = ("serial", "smbus", "smbus2", "spidev", "RPi", "lgpio", "gpiod", "gpiozero", "pigpio")


class _BlockedCapture:
    """Replacement for ``cv2.VideoCapture``: camera hardware is never opened."""

    def __init__(self, *args, **kwargs):
        _record(f"camera capture init: cv2.VideoCapture{args!r}")
        raise HardwareAccessBlocked("[R21] camera hardware initialization blocked in tests")


def _patch_cv2(module) -> None:
    if getattr(module, "VideoCapture", None) is not _BlockedCapture:
        module.VideoCapture = _BlockedCapture


#: Marker substring for adapter tests that inject a fake board (exemptable).
FAKE_BOARD_TAG = "(injected test board)"

#: Non-sim HAL backends, by module file, guarded at construction (PR #97 review).
_HAL_BACKENDS = {
    "motor": ("HiwonderTurboPiMotorHAL",),
    "head": ("HiwonderTurboPiHeadHAL",),
    "camera": ("OpenCVCameraHAL",),
}


def _guard_hal_class(cls) -> None:
    if getattr(cls, "_r21_guarded", False):
        return
    name = cls.__name__
    if name == "OpenCVCameraHAL":
        orig_open = cls.open

        def open(self, *a, **kw):  # noqa: A001 - mirrors the HAL method name
            _record(f"non-sim backend init: {name}.open")
            raise HardwareAccessBlocked(f"[R21] {name}.open blocked in tests")

        cls.open = open
        cls._r21_orig_open = orig_open
    else:
        orig_init = cls.__init__

        def __init__(self, *a, **kw):
            board = kw["board"] if "board" in kw else (a[1] if len(a) > 1 else None)
            # Falsey boards count as missing: the HALs use 'board or _build_vendor_board()',
            # so board=False would otherwise reach real construction (PR #97 review).
            if not board:
                _record(f"non-sim backend init: {name} (no injected board)")

                def _blocked_board(*_a, **_kw):
                    raise HardwareAccessBlocked(f"[R21] {name} vendor board construction blocked in tests")

                # Instance attribute shadows the method: the HAL's own validation still
                # runs first, but a real board can never be built (thread-safe, no class mutation).
                self._build_vendor_board = _blocked_board
            else:
                _record(f"non-sim backend init: {name} {FAKE_BOARD_TAG}")
            orig_init(self, *a, **kw)

        cls.__init__ = __init__
    cls._r21_guarded = True


def _guard_hal_module(module) -> None:
    f = getattr(module, "__file__", "") or ""
    base = os.path.splitext(os.path.basename(f))[0]
    if os.path.basename(os.path.dirname(f)) != "hal" or base not in _HAL_BACKENDS:
        return
    for cls_name in _HAL_BACKENDS[base]:
        cls = getattr(module, cls_name, None)
        if isinstance(cls, type):
            _guard_hal_class(cls)


class _PostExecLoader(importlib.abc.Loader):
    def __init__(self, inner, hook):
        self._inner, self._hook = inner, hook

    def create_module(self, spec):
        return self._inner.create_module(spec)

    def exec_module(self, module):
        self._inner.exec_module(module)
        self._hook(module)


class _VendorSDKFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        top = fullname.split(".")[0]
        if top in _VENDOR_MODULES or fullname.endswith("ros_robot_controller_sdk"):
            _record(f"vendor SDK import: {fullname}")
            raise VendorSDKBlocked(f"[R21] vendor SDK import blocked in tests: {fullname}")
        if top in _HARDWARE_LIBS:
            _record(f"hardware library import: {fullname}")
            raise VendorSDKBlocked(f"[R21] hardware library import blocked in tests: {fullname}")
        leaf = fullname.rsplit(".", 1)[-1]
        if not (fullname == "cv2" or leaf in _HAL_BACKENDS):
            # Source imports bypass the open() hooks: check where the module would
            # load from, and refuse anything inside the vendor install tree.
            for finder in sys.meta_path:
                if finder is self or not hasattr(finder, "find_spec"):
                    continue
                try:
                    spec = finder.find_spec(fullname, path, target)
                except (ImportError, AttributeError, ValueError):
                    continue
                if spec is not None:
                    if _origin_in_vendor_tree(spec):
                        _record(f"vendor tree import: {fullname} from {spec.origin}")
                        raise VendorSDKBlocked(f"[R21] import from the vendor install tree blocked in tests: {fullname}")
                    break
            return None
        if fullname == "cv2" or leaf in _HAL_BACKENDS:
            # Origin check first: these names are not exempt from the vendor-tree policy.
            # cv2: image processing stays available; only the capture boundary is replaced.
            # hal.motor/head/camera: non-sim backend classes are guarded after import.
            hook = _patch_cv2 if fullname == "cv2" else _guard_hal_module
            for finder in sys.meta_path:
                if finder is self or not hasattr(finder, "find_spec"):
                    continue
                spec = finder.find_spec(fullname, path, target)
                if spec is not None:
                    if _origin_in_vendor_tree(spec):
                        _record(f"vendor tree import: {fullname} from {spec.origin}")
                        raise VendorSDKBlocked(f"[R21] import from the vendor install tree blocked in tests: {fullname}")
                    if spec.loader is not None and hasattr(spec.loader, "exec_module"):
                        spec.loader = _PostExecLoader(spec.loader, hook)
                    return spec
        return None


_FINDER = _VendorSDKFinder()


# Child-process ledger: a guarded child appends each violation to a file named by
# JARVIS_R21_LEDGER, so the parent test sees attempts that the child swallowed.
LEDGER_ENV = "JARVIS_R21_LEDGER"
_PARENT_PID_ENV = "JARVIS_R21_PARENT_PID"
_ledger_offset = 0


def _ledger_append(entry: str) -> None:
    path = os.environ.get(LEDGER_ENV)
    if not path or os.environ.get(_PARENT_PID_ENV) == str(os.getpid()):
        return
    try:
        with _real_open(path, "a", encoding="utf-8") as fh:
            fh.write(f"child[{os.getpid()}] {entry}\n")
    except OSError:
        pass


#: Commands a test must never execute, even by accident (e.g. a background worker
#: outliving its mock): power, privilege escalation and init control (PR #97 review).
_BLOCKED_COMMANDS = {"reboot", "shutdown", "poweroff", "halt", "init", "telinit", "sudo", "doas", "su", "pkexec"}
#: systemctl verbs that only read state; every other verb (restart, stop, ...) is blocked.
_SYSTEMCTL_READONLY = {"is-active", "is-enabled", "is-failed", "status", "show", "list-units", "list-unit-files", "cat"}


#: Characters that make an argv element possible shell text. Quotes and backslash
#: are included: the shell turns 're"boot"' or '\\reboot' into reboot (round 7).
_SHELL_META = set(" \t\n;&|`$()<>'\"\\")


_WORD_SPLIT = re.compile(r"[^A-Za-z0-9_./-]+")


def _shell_tokens(s: str) -> list:
    """Operator-aware split: 'true;reboot', '$(reboot)' and backticks separate commands."""
    lexer = shlex.shlex(s.replace("`", " "), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:
        return s.split()


def _command_tokens(args) -> list:
    if isinstance(args, (str, bytes)):
        raw = [os.fsdecode(args)]
    else:
        try:
            raw = [os.fsdecode(a) if isinstance(a, (str, bytes, os.PathLike)) else str(a) for a in args]
        except TypeError:
            raw = [str(args)]
    tokens = []
    for item in raw:
        # Any argv element that could be shell text (e.g. the argument of 'sh -c')
        # is also split, so commands hidden inside it are checked (PR #97 review).
        tokens.append(item)
        if any(ch in _SHELL_META for ch in item):
            split = _shell_tokens(item)
            tokens.extend(split)
            # Conservative: every bare word of shell text is also checked, so a
            # command inside a quoted or nested substitution ('echo "$(reboot)"',
            # 'sh -c "x=\\`reboot\\`"') is still seen. False positives only
            # block a test command; they never let one through (PR #97 review, round 9).
            for text in [item] + split:
                tokens.extend(w for w in _WORD_SPLIT.split(text) if w)
    return tokens


#: Shell evaluation the static scan cannot model: expansion and substitution ($, `),
#: eval/source, and piping into a shell or interpreter. Shell text using any of them
#: is refused in tests outright (PR #97 review, round 10). The container (CR-01:
#: no network, no capabilities, non-root) remains the primary control.
_SHELL_EVAL_RE = re.compile(r"[$`]|(^|[\s;&|(])(eval|source|\.)\s|\|\s*(\S*/)?(sh|bash|dash|zsh|ksh|python3?)\b")
_SHELLS = {"sh", "bash", "dash", "zsh", "ksh"}


def _shell_texts(args) -> list:
    """The parts of a command that a shell will evaluate."""
    if isinstance(args, (str, bytes)):
        return [os.fsdecode(args)]
    try:
        items = [os.fsdecode(a) if isinstance(a, (str, bytes, os.PathLike)) else str(a) for a in args]
    except TypeError:
        return []
    if items and os.path.basename(items[0]) in _SHELLS and "-c" in items[1:]:
        return items[items.index("-c", 1) + 1:][:1]
    return []


def _check_command(args, executable=None, shell=False) -> None:
    texts = _shell_texts(args) if (shell or not isinstance(args, (str, bytes))) else []
    for text in texts:
        if _SHELL_EVAL_RE.search(text):
            _record(f"system command: unsupported shell evaluation: {text[:200]}")
            raise SystemCommandBlocked("[R21] shell expansion/eval is not allowed in tests")
    tokens = _command_tokens(args)
    if executable:
        tokens = [os.fsdecode(executable)] + tokens
    # Shell strings may chain commands; check every token (conservative).
    names = [os.path.basename(tok) for tok in tokens]
    for i, name in enumerate(names):
        if name in _BLOCKED_COMMANDS:
            _record(f"system command: {' '.join(tokens)[:200]}")
            raise SystemCommandBlocked(f"[R21] system command blocked in tests: {name}")
        if name == "systemctl":
            verb = next((n for n in names[i + 1:] if not n.startswith("-")), "")
            if verb not in _SYSTEMCTL_READONLY:
                _record(f"system command: {' '.join(tokens)[:200]}")
                raise SystemCommandBlocked(f"[R21] systemctl {verb or '(no verb)'} blocked in tests")


_real_execute_child = subprocess.Popen._execute_child
_real_os_system = os.system


def _guarded_execute_child(self, args, executable, *rest, **kwargs):
    # With shell=True, Popen passes the raw command string here: treat any string
    # args as shell text (conservative; a plain program name has no $ or eval).
    _check_command(args, executable, shell=isinstance(args, (str, bytes)))
    return _real_execute_child(self, args, executable, *rest, **kwargs)


def _guarded_os_system(command):
    _check_command(command, shell=True)
    return _real_os_system(command)


def _origin_in_vendor_tree(spec) -> bool:
    locations = [spec.origin] if spec.origin else []
    locations += list(spec.submodule_search_locations or [])
    for loc in locations:
        if not isinstance(loc, str) or loc in ("built-in", "frozen"):
            continue
        if any(_VENDOR_TREE_RE.match(f) for f in _candidates(loc)):
            return True
    return False


def _install_guard() -> None:
    os.environ.update(SIM_BACKEND_ENV)
    builtins.open = _guarded_open
    io.open = _guarded_open
    os.open = _guarded_os_open
    subprocess.Popen._execute_child = _guarded_execute_child
    os.system = _guarded_os_system
    if _FINDER not in sys.meta_path:
        sys.meta_path.insert(0, _FINDER)
    if "cv2" in sys.modules:
        _patch_cv2(sys.modules["cv2"])
    for name, module in list(sys.modules.items()):
        top = name.split(".")[0]
        if top in _VENDOR_MODULES or top in _HARDWARE_LIBS or name.endswith("ros_robot_controller_sdk"):
            # Preloaded before the guard: evict it so the next import hits the finder.
            del sys.modules[name]
            _record(f"preloaded blocked module evicted: {name}")
        elif module is not None:
            _guard_hal_module(module)


def install() -> None:
    """Install the guard in the current process (idempotent).

    In the top-level (pytest) process this also creates the child ledger.
    """
    _install_guard()
    if not os.environ.get(LEDGER_ENV):
        import tempfile

        fd, path = tempfile.mkstemp(prefix="r21-ledger-", suffix=".log")
        os.close(fd)
        os.environ[LEDGER_ENV] = path
        os.environ[_PARENT_PID_ENV] = str(os.getpid())
        # Every child that inherits this environment (not only subprocess_env()
        # users) installs the guard via sitecustomize and reports to the ledger.
        os.environ["JARVIS_R21_GUARD"] = "1"
        pp = os.environ.get("PYTHONPATH", "")
        if GUARD_DIR not in pp.split(os.pathsep):
            os.environ["PYTHONPATH"] = GUARD_DIR + (os.pathsep + pp if pp else "")


def violations() -> list:
    """Mutable list of recorded blocked-access attempts in this process."""
    return _violations


def pending() -> list:
    """Return and consume every unconsumed attempt: this process's and its children's."""
    global _ledger_offset
    with _state_lock:
        out = list(_violations)
        del _violations[:]
        path = os.environ.get(LEDGER_ENV)
        if path and os.environ.get(_PARENT_PID_ENV) == str(os.getpid()):
            try:
                with _real_open(path, "r", encoding="utf-8") as fh:
                    fh.seek(_ledger_offset)
                    data = fh.read()
                    _ledger_offset = fh.tell()
                out.extend(line for line in data.splitlines() if line)
            except OSError:
                pass
        return out




def subprocess_env(base: dict | None = None) -> dict:
    """Environment for a child Python process that installs the guard at startup."""
    env = dict(os.environ if base is None else base)
    env.update(SIM_BACKEND_ENV)
    # Always report to this process's ledger, even with an explicit base environment.
    for key in (LEDGER_ENV, _PARENT_PID_ENV):
        if os.environ.get(key):
            env[key] = os.environ[key]
    env["JARVIS_R21_GUARD"] = "1"
    env["PYTHONPATH"] = GUARD_DIR + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env
