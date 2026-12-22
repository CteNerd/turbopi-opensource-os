"""``python -m config.check <file>``: validate an env file before deployment (S1-2).

Exit status: 0 valid; 1 rejected; 2 usage or unreadable file. Output names keys
and rule codes. Values of secret-class keys are never printed.
"""

from __future__ import annotations

import sys

from config.runtime import load_file
from config.validate import ConfigError


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or args[0] in ("-h", "--help"):
        print("usage: python -m config.check <env-file>", file=sys.stderr)
        return 2
    try:
        cfg = load_file(args[0])
    except OSError as exc:
        print(f"E_IO: cannot read {args[0]}: {exc.strerror}", file=sys.stderr)
        return 2
    except ConfigError as exc:
        print(f"REJECTED {args[0]}: {len(exc.violations)} violation(s)")
        for violation in exc.violations:
            print(f"  {violation}")
        return 1
    print(f"OK {args[0]} mode={cfg.mode} {cfg.config_hash}")
    if cfg.synthetic_keys:
        print(f"  note: {len(cfg.synthetic_keys)} safety key(s) use synthetic SIM defaults (SIM only)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
