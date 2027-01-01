"""L1 rehearsal of the L2 startup contract. No physical selector exists.

The real private adapter must eventually be reviewed and authorized separately.
This fixture cannot accept a plugin path, hardware device, physical evidence or
an authorization token, and can only construct the in-process FakeBackend.
"""
import os
import stat
from dataclasses import dataclass

from board.backend import BackendError, FakeBackend, check_private_ancestors
from board.exclusivity import InstanceLock


def require_private_dir(directory: str) -> None:
    if not isinstance(directory, str) or not os.path.isabs(directory):
        raise ValueError('E_CONFIG: synthetic L2 directory must be absolute')
    st = os.lstat(directory)
    if (os.path.realpath(directory) != directory or not stat.S_ISDIR(st.st_mode)
            or st.st_uid != os.geteuid() or st.st_mode & 0o077):
        raise ValueError('E_CONFIG: synthetic L2 directory must be private')
    # A private leaf is not sufficient: a writable ancestor can let another
    # user replace it, so different daemons would lock different inodes.
    try:
        check_private_ancestors(directory)
    except (BackendError, OSError) as exc:
        raise ValueError('E_CONFIG: synthetic L2 directory has an unsafe ancestor') from exc


@dataclass(frozen=True)
class FakeL2Startup:
    """Explicit boot-only policy with a shared synthetic device claim directory."""

    mode: str
    telemetry_only: bool
    synthetic_only: bool
    device_lock_dir: str

    def __post_init__(self):
        if self.mode != 'BENCH' or self.telemetry_only is not True or self.synthetic_only is not True:
            raise ValueError('E_MODE: L1 fixture requires BENCH, telemetry-only, synthetic-only')
        if not isinstance(self.device_lock_dir, str) or not os.path.isabs(self.device_lock_dir):
            raise ValueError('E_CONFIG: synthetic device lock directory must be absolute')

    def check_claimable(self) -> None:
        require_private_dir(self.device_lock_dir)

    def device_claim(self) -> InstanceLock:
        # Never open a hardware node: a shared owner-only fixture directory
        # stands in for the physical resource, independently of socket/state.
        require_private_dir(self.device_lock_dir)
        return InstanceLock(os.path.join(self.device_lock_dir, '.synthetic-device.lock'))

    def create_backend(self) -> FakeBackend:
        return FakeBackend()
