"""E4.4: static checks of the OS exclusivity templates (system/board). They are templates: nothing is installed."""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
B = os.path.join(ROOT, 'system', 'board')


def read(n):
    with open(os.path.join(B, n), encoding='utf-8') as fh:
        return fh.read()


def test_only_the_board_user_owns_the_device_and_nobody_else_gets_hardware_groups():
    rules, users = read('99-jarvis-board.rules.in'), read('jarvis-board.sysusers')
    assert 'OWNER="jarvis-board"' in rules and 'MODE="0600"' in rules and 'GROUP="jarvis-board"' in rules
    for hw in ('dialout', 'gpio', 'i2c', 'spi', 'plugdev'):
        assert hw not in users
    assert re.search(r'^m jarvis-api jarvis-board-ipc$', users, re.M) and re.search(r'^m jarvis-board jarvis-board-ipc$', users, re.M)
    members = re.findall(r'^m (\S+) jarvis-board-ipc$', users, re.M)
    assert set(members) == {'jarvis-board', 'jarvis-api'}                  # the socket group admits only these two


def test_board_unit_is_confined_to_one_device_and_no_network():
    unit = read('jarvis-board.service.in')
    for line in ('User=jarvis-board', 'DevicePolicy=closed', 'PrivateNetwork=yes', 'NoNewPrivileges=yes', 'ProtectSystem=strict',
                 'RuntimeDirectoryMode=0750', 'UMask=0077', 'CapabilityBoundingSet='):
        assert line in unit, line
    assert len(re.findall(r'^DeviceAllow=', unit, re.M)) == 1 and 'DeviceAllow=@BOARD_DEVICE_NODE@ rw' in unit
    assert 'SupplementaryGroups=\n' in unit                                 # no inherited device groups
    assert '--allow-user jarvis-api' in unit


def test_api_unit_can_open_no_device():
    dropin = read('jarvis-api.service.d-board.conf')
    assert 'DevicePolicy=closed' in dropin and 'DeviceAllow' not in dropin
    assert 'User=jarvis-api' in dropin and 'SupplementaryGroups=jarvis-board-ipc' in dropin


def test_templates_carry_placeholders_not_real_hardware_identifiers():
    for name in os.listdir(B):
        text = read(name)
        assert not re.search(r'ID_(VENDOR|MODEL|SERIAL)\w*==|idVendor|idProduct|/dev/tty(USB|AMA|S)\d', text), name
        assert not re.search(r'\b([0-9a-f]{2}:){5}[0-9a-f]{2}\b|(\d{1,3}\.){3}\d{1,3}', text), name
    assert '@BOARD_UDEV_MATCH@' in read('99-jarvis-board.rules.in')


def test_templates_are_not_shipped():
    for rel in ('.github/workflows/release.yml', 'system/install-services.sh', 'src/updater/install.py'):
        with open(os.path.join(ROOT, rel), encoding='utf-8') as fh:
            assert 'system/board' not in fh.read(), rel


def _kv(text):
    out = {}
    for line in text.splitlines():
        if '=' in line and not line.lstrip().startswith('#'):
            k, v = line.split('=', 1)
            out.setdefault(k.strip(), []).append(v.strip())
    return out


def test_ipc_templates_are_mutually_consistent():
    users, board, api = read('jarvis-board.sysusers'), _kv(read('jarvis-board.service.in')), _kv(read('jarvis-api.service.d-board.conf'))
    unit = read('jarvis-board.service.in')
    ipc = 'jarvis-board-ipc'
    # the socket group is the group the API belongs to, and is the board service's primary group
    assert board['Group'] == [ipc] and board['User'] == ['jarvis-board']
    assert re.search(rf'^m jarvis-api {ipc}$', users, re.M) and ipc in api['SupplementaryGroups']
    # the API can traverse the runtime dir (group r-x) and connect (socket 0660); others get nothing
    assert board['RuntimeDirectoryMode'] == ['0750'] and '--socket-mode 0660' in unit
    # the daemon admits exactly the API user, by kernel credentials
    assert '--allow-user %s' % api['User'][0] in unit
    # same socket path on both sides, under the runtime directory
    sock = re.search(r'--socket (\S+)', unit).group(1)
    assert sock == '/run/jarvis-board/control.sock' and f'BOARD_SOCKET={sock}' in api['Environment']
    assert sock.startswith('/run/' + board['RuntimeDirectory'][0] + '/')
    # grant key: each side reads its own owner-only copy, inside its own 0700 state directory
    bkey = re.search(r'--grant-key-file (\S+)', unit).group(1)
    akey = [v.split('=', 1)[1] for v in api['Environment'] if v.startswith('BOARD_GRANT_KEY_FILE=')][0]
    assert bkey.startswith('/var/lib/jarvis-board/') and board['StateDirectoryMode'] == ['0700']
    assert akey.startswith('/var/lib/jarvis-api/') and api['StateDirectory'] == ['jarvis-api'] and api['StateDirectoryMode'] == ['0700']
    assert bkey != akey
    # start order, and the device stays owner-only (the shared group never grants device access)
    assert 'After=jarvis-board.service' in read('jarvis-api.service.d-board.conf')
    assert 'GROUP="jarvis-board"' in read('99-jarvis-board.rules.in') and 'MODE="0600"' in read('99-jarvis-board.rules.in')


def test_l2_unit_is_attended_single_shot_and_confined():
    text = read('jarvis-board-l2.service.in')
    unit = _kv(text)
    for key, value in (('Restart', 'no'), ('KillMode', 'mixed'), ('User', 'jarvis-board'), ('DevicePolicy', 'closed'),
                       ('DeviceAllow', '@BOARD_DEVICE_NODE@ rw'), ('PrivateNetwork', 'yes'), ('RestrictAddressFamilies', 'AF_UNIX'),
                       ('NoNewPrivileges', 'yes'), ('RuntimeDirectoryMode', '0700'), ('StateDirectoryMode', '0700'),
                       ('Conflicts', 'jarvis-board.service')):
        assert unit[key] == [value], key
    assert '[Install]' not in [line.strip() for line in text.splitlines()]      # nothing can enable it at boot
    start = unit['ExecStart'][0]
    assert '--l2-authorization' in start and '--l2-adapter' in start and '--allow-user' not in start and '0660' not in start
