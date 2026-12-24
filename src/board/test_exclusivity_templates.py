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
