"""Quarantine gate for legacy vendor-SDK actuation scripts (issue #100).

These scripts drive the motors through the vendor SDK directly. They bypass the safety arbiter, the compiled
ceilings (#91), the battery gate (#92) and the board lease/grant protocol (ADR-0004, ADR-0005). They are NOT part of
any release, service or test, and are scheduled for replacement by an arbiter-mediated BENCH calibration flow before
any L3 bench work (E6).

At L0/L1 they refuse to run. Running one requires BOTH:
  1. JARVIS_LEGACY_ACTUATION_ACK set to the exact phrase below, and
  2. JARVIS_L3_AUTHORIZATION_FILE naming a regular file (mode 0600, owned by the caller) the OWNER created after
     approving an ADR-0012 L3 procedure, whose first line is the exact authorization phrase below.
This is a deliberate speed bump, not a security boundary: authorization is the owner's decision, not a file's.
Call require_authorization() BEFORE importing the vendor SDK or opening any device.
"""
import os
import stat
import sys

ACK = 'I-UNDERSTAND-THIS-BYPASSES-THE-ARBITER'
AUTH_LINE = 'ADR-0012 L3 APPROVED BY OWNER'
EX_NOPERM = 77


def authorization_problem(environ=None):
    """Return why the script must not run, or None when both conditions hold."""
    env = os.environ if environ is None else environ
    if env.get('JARVIS_LEGACY_ACTUATION_ACK') != ACK:
        return 'set JARVIS_LEGACY_ACTUATION_ACK to the acknowledgement phrase (see tools/legacy/_quarantine.py)'
    path = env.get('JARVIS_L3_AUTHORIZATION_FILE', '')
    if not path:
        return 'no JARVIS_L3_AUTHORIZATION_FILE: there is no owner L3 authorization'
    try:
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_mode & (stat.S_IRWXG | stat.S_IRWXO) or st.st_uid != os.getuid():
            return 'authorization file must be a regular file, mode 0600, owned by you'
        with open(path, 'r', encoding='utf-8') as fh:
            first = fh.readline().strip()
    except OSError:
        return 'authorization file unreadable'
    return None if first == AUTH_LINE else 'authorization file does not carry the owner L3 approval line'


def require_authorization(script):
    problem = authorization_problem()
    if problem:
        sys.stderr.write(
            f'REFUSED: {script} is a quarantined legacy script (issue #100). It sends motor commands through the vendor SDK,\n'
            'bypassing the safety arbiter, compiled ceilings, battery gate and board grants. Hardware level L0/L1 forbids it.\n'
            f'Reason: {problem}.\n'
            'The replacement is an arbiter-mediated BENCH calibration flow (E6), not this script.\n')
        sys.exit(EX_NOPERM)
