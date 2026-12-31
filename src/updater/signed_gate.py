"""Signed-update gate (E5.6 integration, ADR-0007). L1: tested with throwaway keys; no real release is signed or installed.

The updater calls ``SignedUpdateGate.authorize`` between "downloaded" and "applied". It fails CLOSED on every error: a missing trust
store, unpinned or revoked key, bad signature, wrong artifact, OS/provisioning mismatch, missing evidence, epoch or downgrade refusal,
or unreadable device state all mean "do not install". Verification itself is ``security.release_verify`` (the vetted ``minisign``
binary); this module only supplies the trust store, the device state and the install-time checks that library leaves to the updater:
minimum OS/provisioning versions and failsafe-evidence binding for non-SIM modes.

Device state (``min_epoch`` and the installed/previous verified releases) is a root-owned JSON file written atomically with mode 0600.
Nothing here signs, generates keys, touches the network, restarts services, or decides that a release is *safe*: a passing check means
"authentic, current and compatible", never physical safety (ADR-0005).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from security import release_verify as rv  # noqa: E402
from security.release_verify import PreviousRelease, VerifyError, VerifiedManifest  # noqa: E402

_KEYID_RE = re.compile(r'^[0-9a-fA-F]{16}$')


class GateRefused(Exception):
    """Do not install. Messages carry no paths, keys or signatures."""


def _private_copy(path: str):
    """Copy the downloaded artifact once into a private 0700 directory (no symlink following) and return (dir, file).

    Verification and extraction then use this copy, so a swap of the original after the check changes nothing."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    except OSError:
        raise GateRefused('the downloaded artifact is not readable') from None
    workdir = tempfile.mkdtemp(prefix='.verified-', dir=os.path.dirname(os.path.abspath(path)))
    dest = os.path.join(workdir, 'artifact.tar.gz')
    try:
        with os.fdopen(fd, 'rb') as src:
            if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
                raise GateRefused('the downloaded artifact is not a regular file')
            out = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(out, 'wb') as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
                dst.flush()
                os.fsync(dst.fileno())
    except BaseException:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
    return workdir, dest


def load_trust_store(trust_dir: str):
    """Pinned keys from ``*.pub`` (minisign public-key files) and revoked key ids from ``revoked.txt``. Fails closed when empty."""
    try:
        names = sorted(n for n in os.listdir(trust_dir) if n.endswith('.pub'))
    except OSError:
        raise GateRefused('trust store is not readable') from None
    pinned: Dict[bytes, bytes] = {}
    for name in names:
        try:
            with open(os.path.join(trust_dir, name), encoding='utf-8') as fh:
                key_id, pub = rv.parse_public_key(fh.read())
        except (OSError, VerifyError, UnicodeDecodeError):
            raise GateRefused('trust store contains an unreadable public key') from None
        if key_id in pinned and pinned[key_id] != pub:
            raise GateRefused('trust store has conflicting keys for one key id')
        pinned[key_id] = pub
    if not pinned:
        raise GateRefused('trust store has no pinned key')
    revoked: List[bytes] = []
    path = os.path.join(trust_dir, 'revoked.txt')
    if os.path.exists(path):
        try:
            with open(path, encoding='utf-8') as fh:
                lines = [ln.strip() for ln in fh if ln.strip() and not ln.lstrip().startswith('#')]
        except (OSError, UnicodeDecodeError):
            raise GateRefused('revocation list is unreadable') from None
        for ln in lines:
            if not _KEYID_RE.match(ln):
                raise GateRefused('revocation list has a malformed entry')
            revoked.append(bytes.fromhex(ln))
    return pinned, revoked


@dataclass
class DeviceState:
    min_epoch: int = 0
    installed: Optional[Dict[str, Any]] = None      # {'version', 'epoch', 'sha256'}
    previous: Optional[Dict[str, Any]] = None


def _valid_release_record(r: Any) -> bool:
    return (isinstance(r, dict) and set(r) == {'version', 'epoch', 'sha256'} and isinstance(r['version'], str)
            and type(r['epoch']) is int and isinstance(r['sha256'], str) and re.fullmatch(r'[0-9a-f]{64}', r['sha256']) is not None)


def load_state(path: str) -> DeviceState:
    """A missing file is a first install (epoch 0). Anything unreadable or malformed refuses: never reset to a lower epoch."""
    if not os.path.exists(path):
        return DeviceState()
    try:
        with open(path, encoding='utf-8') as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        raise GateRefused('device update state is unreadable') from None
    if (not isinstance(raw, dict) or set(raw) != {'min_epoch', 'installed', 'previous'} or type(raw['min_epoch']) is not int
            or raw['min_epoch'] < 0):
        raise GateRefused('device update state is malformed')
    for k in ('installed', 'previous'):
        if raw[k] is not None and not _valid_release_record(raw[k]):
            raise GateRefused('device update state is malformed')
    return DeviceState(raw['min_epoch'], raw['installed'], raw['previous'])


def save_state(path: str, state: DeviceState) -> None:
    body = json.dumps({'min_epoch': state.min_epoch, 'installed': state.installed, 'previous': state.previous}, sort_keys=True)
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix='.update-state-', dir=d)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            os.fchmod(fh.fileno(), 0o600)
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@dataclass(frozen=True)
class Authorized:
    manifest: VerifiedManifest
    new_min_epoch: int
    incident: Optional[str]
    artifact_path: str = ''                  # the PRIVATE copy that was hashed: install from this path, never the original
    workdir: str = ''

    def cleanup(self) -> None:
        if self.workdir:
            shutil.rmtree(self.workdir, ignore_errors=True)


class SignedUpdateGate:
    def __init__(self, trust_dir: str, state_path: str, *, device_id: str, os_version: str, provisioning_version: str,
                 mode: str = 'SIM', evidence_ids=()):
        self.trust_dir, self.state_path = trust_dir, state_path
        self.device_id, self.os_version, self.provisioning_version = device_id, os_version, provisioning_version
        # Anything that is not exactly SIM is treated as non-SIM (fail closed for odd spellings).
        self.mode, self.evidence_ids = str(mode).strip().upper(), frozenset(evidence_ids)

    def authorize(self, manifest: bytes, sig_text: str, artifact_path: str, version: str, *,
                  authorization: Optional[bytes] = None, authorization_sig: Optional[str] = None,
                  now: Optional[float] = None) -> Authorized:
        """Return an Authorized release or raise GateRefused. Never installs and never writes state."""
        try:
            return self._authorize(manifest, sig_text, artifact_path, version, authorization, authorization_sig, now)
        except GateRefused:
            raise
        except VerifyError as exc:
            raise GateRefused(str(exc)) from None
        except Exception:                                     # a bug or hostile input is a refusal, never an install
            raise GateRefused('release verification failed') from None

    def _authorize(self, manifest, sig_text, artifact_path, version, authorization, authorization_sig, now) -> Authorized:
        pinned, revoked = load_trust_store(self.trust_dir)
        state = load_state(self.state_path)
        vm = rv.verify_manifest(manifest, sig_text, pinned, revoked)
        # The signed manifest, not the (unsigned) release or trigger metadata, decides what is being installed.
        if vm.version != version:
            raise GateRefused('the signed manifest is for a different version than requested')
        artifact_name = 'turbopi-%s.tar.gz' % vm.version
        entry = next((a for a in vm.doc['artifacts'] if a['name'] == artifact_name), None)
        if entry is None:
            raise GateRefused('the artifact is not listed in the signed manifest')
        workdir, private = _private_copy(artifact_path)
        try:
            rv.verify_artifact_file(private, entry)           # hash the private copy: these are the bytes that will be extracted
            return self._finish(vm, state, authorization, authorization_sig, pinned, revoked, now, private, workdir)
        except BaseException:
            shutil.rmtree(workdir, ignore_errors=True)
            raise

    def _finish(self, vm, state, authorization, authorization_sig, pinned, revoked, now, private, workdir) -> Authorized:
        if rv.version_tuple(self.os_version) < rv.version_tuple(vm.doc['min_os_version']):
            raise GateRefused('the device OS is older than the release requires')
        if rv.version_tuple(self.provisioning_version) < rv.version_tuple(vm.doc['min_provisioning_version']):
            raise GateRefused('the device provisioning is older than the release requires')
        if self.mode != 'SIM':                                # evidence binding (ADR-0005): non-SIM needs the evidence the device runs on
            listed = set(vm.doc['failsafe_evidence'])
            if not listed or not self.evidence_ids or not self.evidence_ids <= listed:
                raise GateRefused('the release does not carry the failsafe evidence this device is configured with')
        auth = None
        if authorization is not None:
            if authorization_sig is None:
                raise GateRefused('authorization signature is missing')
            auth = rv.verify_rollback_authorization(authorization, authorization_sig, pinned, revoked)
        installed = state.installed['version'] if state.installed else None
        decision = rv.check_install(vm, device_id=self.device_id, device_min_epoch=state.min_epoch, installed_version=installed,
                                    authorization=auth, now=now)
        return Authorized(vm, decision.new_min_epoch, decision.incident, private, workdir)

    def commit(self, authorized: Authorized) -> DeviceState:
        """Record a SUCCESSFUL, health-checked install. The caller invokes this only after the new release is running."""
        if not isinstance(authorized, Authorized):
            raise GateRefused('an authorized release is required')
        state = load_state(self.state_path)
        record = {'version': authorized.manifest.version, 'epoch': authorized.manifest.epoch, 'sha256': authorized.manifest.sha256}
        new = DeviceState(max(state.min_epoch, authorized.new_min_epoch), record,
                          state.installed if state.installed and state.installed != record else state.previous)
        save_state(self.state_path, new)
        return new


def default_getter():
    """``config.setting`` (validated source) when available, else the process environment."""
    try:
        from config import setting
        return setting
    except ImportError:
        return lambda key, default=None: os.environ.get(key, default)


def signing_required(get) -> bool:
    """Signed updates are required unless UPDATER_REQUIRE_SIGNED is explicitly off AND the mode is exactly SIM.

    The unsigned path is a development-only exception: in BENCH/NORMAL/AUTONOMY (or any unrecognised mode) the
    setting is ignored and signing stays required."""
    off = str(get('UPDATER_REQUIRE_SIGNED', 'true')).strip().lower() in ('0', 'false', 'no', 'off')
    return not (off and str(get('JARVIS_MODE', 'SIM') or 'SIM').strip().upper() == 'SIM')


def from_settings(get) -> Optional[SignedUpdateGate]:
    """Build the gate from a ``get(key, default)`` accessor, or None when signing is not required.

    ``UPDATER_REQUIRE_SIGNED`` defaults to true: with no setting the updater refuses unsigned releases.
    """
    if not signing_required(get):
        return None
    from config.evidence import parse_evidence_ids
    evidence = parse_evidence_ids(get('JARVIS_EVIDENCE_IDS', '') or '')   # ValueError on a malformed list: fail closed
    return SignedUpdateGate(get('UPDATER_TRUST_DIR', '/etc/jarvis/trust'), get('UPDATER_STATE_FILE', '/var/lib/turbopi/update-state.json'),
                            device_id=get('JARVIS_DEVICE_ID', '') or '', os_version=get('UPDATER_OS_VERSION', '0.0.0') or '0.0.0',
                            provisioning_version=get('UPDATER_PROVISIONING_VERSION', '0.0.0') or '0.0.0',
                            mode=get('JARVIS_MODE', 'SIM') or 'SIM', evidence_ids=evidence)
