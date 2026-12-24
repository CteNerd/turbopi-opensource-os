"""Quarantine gate for legacy vendor-SDK actuation scripts (issue #100). REFERENCE ONLY: these scripts never run.

They drive the motors through the vendor SDK directly, bypassing the safety arbiter, the compiled ceilings (#91), the
battery gate (#92) and the board lease/grant protocol (ADR-0004, ADR-0005). ADR-0012 and #105 forbid direct SDK actuation.
They refuse UNCONDITIONALLY, before any vendor import, device access or config write: no environment variable, file or
acknowledgement enables them. Authorization is the owner's decision, not a local artifact, and nothing in this repository
can grant it. They stay in the tree only as reference for the arbiter-mediated BENCH calibration flow (E6, needs #105);
when that exists they should be deleted. To run one anyway the owner must edit the code on purpose in a reviewed change.
"""
import sys

EX_NOPERM = 77


def refuse(script):
    sys.stderr.write(
        f'REFUSED: {script} is a quarantined legacy script (issue #100) and cannot be run.\n'
        'It sends motor commands through the vendor SDK, bypassing the safety arbiter, compiled ceilings, battery gate and\n'
        'board grants. ADR-0012 forbids this at every level reachable today. No setting or file enables it.\n'
        'The replacement is an arbiter-mediated BENCH calibration flow (E6, #105), not this script.\n')
    sys.exit(EX_NOPERM)
