"""Local administration on the device: ``python -m security <command> --dir STATE_DIR`` (console = presence)."""
import argparse
import os
import sys

from security import pairing
from security.auth import ClientStore


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dir', default=os.environ.get('JARVIS_AUTH_DIR', ''), help='auth state directory (owner-only)')
    sub = p.add_subparsers(dest='cmd', required=True)
    iss = sub.add_parser('issue', help='issue a client token (shown once)')
    iss.add_argument('--name', required=True)
    iss.add_argument('--role', choices=('viewer', 'operator', 'admin'), required=True)
    iss.add_argument('--days', type=int, default=30)
    rev = sub.add_parser('revoke')
    rev.add_argument('client_id')
    sub.add_parser('revoke-all')
    sub.add_parser('list')
    sub.add_parser('pair-open', help='open a 120 s physical-presence pairing window and print the one-time code')
    a = p.parse_args(argv)
    if not a.dir:
        p.error('--dir (or JARVIS_AUTH_DIR) is required')
    store = ClientStore(os.path.join(a.dir, 'clients.json'))
    if a.cmd == 'issue':
        client_id, token = store.issue(a.name, a.role, a.days * 86400)
        print(f'client_id: {client_id}\ntoken (shown once): {token}')
    elif a.cmd == 'revoke':
        print('revoked' if store.revoke(a.client_id) else 'unknown client')
    elif a.cmd == 'revoke-all':
        print(f'revoked {store.revoke_all()} client(s)')
    elif a.cmd == 'list':
        for c in store.list():
            print(c)
    elif a.cmd == 'pair-open':
        print(f'pairing code (valid {pairing.WINDOW_S} s, single use): {pairing.open_window(a.dir)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
