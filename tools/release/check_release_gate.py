#!/usr/bin/env python3
"""Release stage gate (CR-08): exit 0 only for a deployable stage.

Usage: check_release_gate.py [RELEASE_STAGE]
"""

import sys

STAGES = {'development-simulation', 'deployable'}
DEPLOYABLE = 'deployable'


def read_stage(path: str) -> str:
    stage = None
    with open(path, encoding='utf-8') as fh:
        for raw in fh:
            line = raw.split('#', 1)[0].strip()
            if not line:
                continue
            key, sep, value = line.partition('=')
            if not sep or key.strip() != 'stage' or stage is not None:
                raise ValueError(f'malformed RELEASE_STAGE line: {raw.rstrip()!r}')
            stage = value.strip()
    if stage not in STAGES:
        raise ValueError(f'unknown or missing release stage: {stage!r}')
    return stage


def main(argv) -> int:
    path = argv[1] if len(argv) > 1 else 'RELEASE_STAGE'
    try:
        stage = read_stage(path)
    except (OSError, ValueError) as exc:
        print(f'release gate: refused ({exc})', file=sys.stderr)
        return 1
    if stage != DEPLOYABLE:
        print(f'release gate: refused, stage is {stage!r}: development/simulation-only artifacts '
              'are not deployable robot releases', file=sys.stderr)
        return 1
    print('release gate: stage is deployable')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
