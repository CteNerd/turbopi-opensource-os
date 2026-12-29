"""Local administration on the device: ``python -m security <command> --dir STATE_DIR`` (console = presence)."""
import argparse
import os
import sys

from security import identity, pairing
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
    rtn = sub.add_parser('rotate', help='replace an active token with a new one (same name, role, audience); shown once')
    rtn.add_argument('client_id')
    rtn.add_argument('--days', type=int, default=30)
    rtn.add_argument('--grace-hours', type=int, default=0, help='let the old token work this long (max 24); default: revoke now')
    exp = sub.add_parser('expiring', help='list active tokens that expire soon')
    exp.add_argument('--days', type=int, default=7)
    pur = sub.add_parser('purge', help='delete records that expired more than --days ago')
    pur.add_argument('--days', type=int, default=7)
    sub.add_parser('list')
    sub.add_parser('pair-open', help='open a 120 s physical-presence pairing window and print the one-time code')
    ini = sub.add_parser('identity-init', help='generate the device keys and TLS certificate on this device (first time only)')
    ini.add_argument('--name', action='append', required=True, help='DNS name or IPv4 address for the certificate (repeatable, 1 to 8)')
    ini.add_argument('--days', type=int, default=identity.DEFAULT_DAYS)
    rot = sub.add_parser('identity-rotate', help='generate a new identity, keep the old one as previous')
    rot.add_argument('--name', action='append', help='replace the certificate names (default: keep)')
    rot.add_argument('--days', type=int, default=identity.DEFAULT_DAYS)
    sub.add_parser('identity-rollback', help='restore the previous identity')
    sub.add_parser('identity-status', help='state, days left and fingerprints (never key material)')
    a = p.parse_args(argv)
    if not a.dir:
        p.error('--dir (or JARVIS_AUTH_DIR) is required')
    if a.cmd.startswith('identity-'):                 # identity recovery must not depend on the token store's health
        try:
            if a.cmd == 'identity-init':
                out = identity.provision(a.dir, a.name, a.days)
            elif a.cmd == 'identity-rotate':
                out = identity.rotate(a.dir, a.name, a.days)
            elif a.cmd == 'identity-rollback':
                out = identity.rollback(a.dir)
            else:
                out = identity.status(a.dir)
        except identity.IdentityError as e:
            print(f'error: {e}', file=sys.stderr)
            return 1
        except OSError:
            print('error: filesystem error', file=sys.stderr)
            return 1
        for k in ('state', 'reason', 'days_left', 'cert_sha256', 'identity_pub_sha256', 'has_previous', 'expires'):
            if k in out:
                print(f'{k}: {out[k]}')
        return 1 if out.get('state') in ('INVALID', 'EXPIRED', 'MISSING') else 0
    store = ClientStore(os.path.join(a.dir, 'clients.json'))
    if a.cmd == 'issue':
        client_id, token = store.issue(a.name, a.role, a.days * 86400)
        print(f'client_id: {client_id}\ntoken (shown once): {token}')
    elif a.cmd == 'revoke':
        print('revoked' if store.revoke(a.client_id) else 'unknown client')
    elif a.cmd == 'rotate':
        try:
            client_id, token = store.rotate(a.client_id, a.days * 86400, a.grace_hours * 3600)
        except ValueError as e:
            print(f'error: {e}', file=sys.stderr)
            return 1
        print(f'client_id: {client_id}\ntoken (shown once): {token}')
    elif a.cmd == 'expiring':
        for c in store.expiring(a.days * 86400):
            print(c)
    elif a.cmd == 'purge':
        try:
            print(f'purged {store.purge(a.days * 86400)} record(s)')
        except ValueError as e:
            print(f'error: {e}', file=sys.stderr)
            return 1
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
