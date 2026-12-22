"""Boundary tests for the simulation isolation guard (review R21, Sprint 1 S1-1).

These tests prove that, under the repository test harness:
- hardware device nodes cannot be opened (the guard fires *before* the OS call,
  so the result does not depend on whether the device exists on this host);
- the vendor board SDK cannot be imported, and the vendor install tree cannot be read;
- HAL factories return simulated backends by default and when a vendor backend is
  requested, and never construct a vendor board object;
- child Python processes started with the test environment are guarded too.

They are marked ``hardware_boundary`` because they *deliberately* attempt blocked
access. Any other test that attempts the same is failed by the root conftest.
"""

import importlib
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'tools', 'r21'))
import r21_guard  # noqa: E402
r21_guard.install()  # also when this file is run directly, outside pytest (PR #97 review)
from hal.head import create_head_hal_from_env  # noqa: E402
from hal.motor import create_motor_hal_from_env  # noqa: E402

pytestmark = pytest.mark.hardware_boundary

DEVICE_NODES = [
    '/dev/ttyAMA0', '/dev/ttyAMA10', '/dev/serial0', '/dev/ttyUSB0', '/dev/ttyACM0',
    '/dev/i2c-1', '/dev/gpiochip4', '/dev/gpiomem0', '/dev/spidev0.0', '/dev/video0',
    '/dev/mem', '/dev/jarvis-board-uart', '/dev/ttyGS0', '/dev/ttyTHS0', '/dev/tty',
    # Subdirectory aliases; absent on CI hosts, still blocked by path (PR #97 review, round 8).
    '/dev/serial/by-id/usb-Synthetic_Board-if00-port0', '/dev/serial/by-path/platform-synthetic-port0',
    '/dev/v4l/by-id/usb-Synthetic_Camera-video-index0', '/dev/bus/usb/001/002',
]


class TestDeviceAccessBlocked(unittest.TestCase):
    def test_builtin_open_blocked_for_every_hardware_node(self):
        for node in DEVICE_NODES:
            with self.subTest(node=node):
                with self.assertRaises(r21_guard.HardwareAccessBlocked):
                    open(node, 'rb')

    def test_os_open_blocked(self):
        with self.assertRaises(r21_guard.HardwareAccessBlocked):
            os.open('/dev/i2c-1', os.O_RDWR)

    def test_non_hardware_dev_nodes_still_allowed(self):
        with open('/dev/null', 'rb') as fh:
            self.assertEqual(fh.read(1), b'')

    def test_vendor_install_tree_blocked(self):
        with self.assertRaises(r21_guard.HardwareAccessBlocked):
            open('/home/pi/TurboPi/servo_config.yaml')


class TestVendorSDKBlocked(unittest.TestCase):
    def test_vendor_sdk_import_blocked(self):
        for name in ('HiwonderSDK', 'HiwonderSDK.ros_robot_controller_sdk'):
            with self.subTest(module=name):
                sys.modules.pop(name, None)
                with self.assertRaises(r21_guard.VendorSDKBlocked):
                    importlib.import_module(name)

    def test_blocked_import_behaves_as_missing_sdk(self):
        self.assertTrue(issubclass(r21_guard.VendorSDKBlocked, ImportError))


class TestBackendsStaySimulated(unittest.TestCase):
    def test_harness_forces_sim_selectors(self):
        for key, value in r21_guard.SIM_BACKEND_ENV.items():
            self.assertEqual(os.environ.get(key), value, key)

    def test_default_factories_return_sim(self):
        self.assertEqual(create_motor_hal_from_env().backend_name(), 'sim')
        self.assertEqual(create_head_hal_from_env().backend_name(), 'sim')

    def test_vendor_request_cannot_initialize_hardware(self):
        from hal.head import HeadSafetyError
        from hal.motor import MotorSafetyError
        env = {'HAL_MOTOR_BACKEND': 'vendor', 'HAL_HEAD_BACKEND': 'vendor',
               'HAL_MOTOR_VENDOR_REQUIRED': 'false', 'HAL_HEAD_VENDOR_REQUIRED': 'false'}
        with patch.dict(os.environ, env):
            for name in ('HiwonderSDK', 'HiwonderSDK.ros_robot_controller_sdk'):
                sys.modules.pop(name, None)
            # S1-2: refused by config validation (E_CONFIG) before any vendor code runs.
            with self.assertRaises(MotorSafetyError):
                create_motor_hal_from_env()
            with self.assertRaises(HeadSafetyError):
                create_head_hal_from_env()

    def test_vendor_required_fails_closed(self):
        from hal.motor import MotorSafetyError
        env = {'HAL_MOTOR_BACKEND': 'vendor', 'HAL_MOTOR_VENDOR_REQUIRED': 'true'}
        with patch.dict(os.environ, env):
            sys.modules.pop('HiwonderSDK', None)
            with self.assertRaises(MotorSafetyError):
                create_motor_hal_from_env()


class TestSubprocessGuard(unittest.TestCase):
    def _run(self, code):
        return subprocess.run([sys.executable, '-c', code], env=r21_guard.subprocess_env(),
                              capture_output=True, text=True, timeout=30)

    def test_child_process_cannot_open_device(self):
        result = self._run("open('/dev/ttyAMA0', 'rb')")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('HardwareAccessBlocked', result.stderr)

    def test_child_process_cannot_import_vendor_sdk(self):
        result = self._run('import HiwonderSDK')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('VendorSDKBlocked', result.stderr)

    def test_child_process_backends_are_sim(self):
        result = self._run("import os; print(os.environ['HAL_MOTOR_BACKEND'], os.environ['HAL_HEAD_BACKEND'])")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split(), ['sim', 'sim'])


class TestPathResolution(unittest.TestCase):
    """Relative paths, dir_fd and symlinks cannot reach a device (PR #97 review)."""

    def test_relative_path_after_chdir_blocked(self):
        cwd = os.getcwd()
        try:
            os.chdir('/dev')
            with self.assertRaises(r21_guard.HardwareAccessBlocked):
                open('i2c-1', 'rb')
            with self.assertRaises(r21_guard.HardwareAccessBlocked):
                os.open('ttyAMA0', os.O_RDONLY)
        finally:
            os.chdir(cwd)

    def test_symlink_to_device_blocked(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            link = os.path.join(tmp, 'innocent')
            os.symlink('/dev/i2c-1', link)
            with self.assertRaises(r21_guard.HardwareAccessBlocked):
                open(link, 'rb')
            with self.assertRaises(r21_guard.HardwareAccessBlocked):
                open(os.path.join(tmp, '..', os.path.basename(tmp), 'innocent'), 'rb')

    def test_directory_symlink_with_parent_reference_blocked(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            alias = os.path.join(tmp, 'alias')
            os.symlink('/dev', alias)
            with self.assertRaises(r21_guard.HardwareAccessBlocked):
                open(alias + '/../dev/i2c-1', 'rb')  # resolves through the symlink to /dev/i2c-1

    @unittest.skipUnless(os.path.isdir('/proc/self/fd'), 'dir_fd resolution needs /proc')
    def test_dir_fd_relative_open_blocked(self):
        dev = os.open('/dev', os.O_RDONLY)
        try:
            with self.assertRaises(r21_guard.HardwareAccessBlocked):
                os.open('i2c-1', os.O_RDONLY, dir_fd=dev)
        finally:
            os.close(dev)


class TestNativeHardwareBoundary(unittest.TestCase):
    """Native libraries that open devices below the Python open hooks (PR #97 review)."""

    def test_hardware_library_imports_blocked(self):
        for name in ('serial', 'smbus2', 'spidev', 'RPi.GPIO', 'lgpio', 'gpiod'):
            with self.subTest(module=name):
                sys.modules.pop(name, None)
                with self.assertRaises(r21_guard.VendorSDKBlocked):
                    importlib.import_module(name)

    def test_cv2_capture_is_replaced_on_import(self):
        import tempfile
        saved = sys.modules.pop('cv2', None)
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, 'cv2.py'), 'w') as fh:
                fh.write('class VideoCapture:\n    def __init__(self, *a):\n        raise SystemExit("real capture reached")\n'
                         'def cvtColor(x, code):\n    return x\n')
            sys.path.insert(0, tmp)
            try:
                cv2 = importlib.import_module('cv2')
                self.assertEqual(cv2.cvtColor(1, 0), 1)  # image processing still works
                with self.assertRaises(r21_guard.HardwareAccessBlocked):
                    cv2.VideoCapture(0)
            finally:
                sys.path.remove(tmp)
                sys.modules.pop('cv2', None)
                if saved is not None:
                    sys.modules['cv2'] = saved

    def test_camera_hal_cannot_open_capture(self):
        """The OpenCV camera HAL reaches the blocked capture, never a device."""
        import tempfile
        from hal import camera as camera_mod
        saved = sys.modules.pop('cv2', None)
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, 'cv2.py'), 'w') as fh:
                fh.write('CAP_PROP_FRAME_WIDTH=3\nCAP_PROP_FRAME_HEIGHT=4\nCAP_PROP_FPS=5\n'
                         'class VideoCapture:\n    def __init__(self, *a):\n        raise SystemExit("real capture reached")\n')
            sys.path.insert(0, tmp)
            try:
                hal_cls = getattr(camera_mod, 'OpenCVCameraHAL')
                try:
                    hal = hal_cls()
                    hal.open()
                except r21_guard.HardwareAccessBlocked:
                    pass
                except Exception:
                    pass  # the HAL may wrap the error; the ledger is what matters
                self.assertTrue(any('OpenCVCameraHAL.open' in v or 'camera capture init' in v
                                    for v in r21_guard.pending()))
            finally:
                sys.path.remove(tmp)
                sys.modules.pop('cv2', None)
                if saved is not None:
                    sys.modules['cv2'] = saved


class TestHarnessAccounting(unittest.TestCase):
    """Swallowed attempts outside the test body or in children still fail (PR #97 review)."""

    def test_child_swallowed_violation_reaches_parent_ledger(self):
        r21_guard.pending()
        result = subprocess.run(
            [sys.executable, '-c', "try:\n    open('/dev/ttyAMA0','rb')\nexcept Exception:\n    pass\n"],
            env=r21_guard.subprocess_env(), capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(v.startswith('child[') and '/dev/ttyAMA0' in v for v in r21_guard.pending()))

    def test_child_with_inherited_env_is_guarded_and_reports(self):
        """A child started with a plain copy of the environment is guarded too (PR #97 review)."""
        r21_guard.pending()
        result = subprocess.run(
            [sys.executable, '-c', "try:\n    open('/dev/i2c-1','rb')\nexcept Exception:\n    pass\n"],
            env=dict(os.environ), capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(v.startswith('child[') and '/dev/i2c-1' in v for v in r21_guard.pending()))

    def test_child_with_explicit_base_env_still_reports(self):
        r21_guard.pending()
        result = subprocess.run(
            [sys.executable, '-c', "try:\n    open('/dev/i2c-1','rb')\nexcept Exception:\n    pass\n"],
            env=r21_guard.subprocess_env({}), capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(v.startswith('child[') and '/dev/i2c-1' in v for v in r21_guard.pending()))

    def test_collection_violation_not_consumed_by_boundary_test(self):
        result = self._nested_pytest({
            'test_a_boundary.py': "import pytest\n@pytest.mark.hardware_boundary\ndef test_first():\n    pass\n",
            'test_b_swallows.py': "try:\n    open('/dev/ttyAMA0','rb')\nexcept Exception:\n    pass\n"
                                  "def test_ok():\n    pass\n",
        })
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('during collection', result.stderr)

    def _nested_pytest(self, body):
        import tempfile
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
        files = body if isinstance(body, dict) else {'test_nested_r21.py': body}
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in files.items():
                with open(os.path.join(tmp, name), 'w') as fh:
                    fh.write(text)
            path = tmp
            env = {k: v for k, v in os.environ.items() if not k.startswith('JARVIS_R21')}
            env['PYTHONPATH'] = root
            return subprocess.run(
                [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '-p', 'conftest',
                 '--rootdir', tmp, path],
                cwd=root, env=env, capture_output=True, text=True, timeout=120)

    def test_swallowed_setupclass_violation_fails_run(self):
        result = self._nested_pytest(
            "import unittest\n"
            "class T(unittest.TestCase):\n"
            "    @classmethod\n"
            "    def setUpClass(cls):\n"
            "        try:\n            open('/dev/ttyAMA0','rb')\n        except Exception:\n            pass\n"
            "    def test_ok(self):\n        pass\n")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn('outside a test body', result.stdout)

    def test_swallowed_child_violation_fails_test(self):
        result = self._nested_pytest(
            "import subprocess, sys, r21_guard\n"
            "def test_child():\n"
            "    subprocess.run([sys.executable, '-c', \"try:\\n    import HiwonderSDK\\nexcept ImportError:\\n    pass\\n\"],\n"
            "                   env=r21_guard.subprocess_env(), check=True)\n")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn('child[', result.stdout)


class TestNonSimBackendConstruction(unittest.TestCase):
    """Non-sim HAL construction is itself guarded and recorded (PR #97 review, round 3)."""

    def test_vendor_motor_without_board_blocked_and_recorded(self):
        from hal.motor import HiwonderTurboPiMotorHAL
        r21_guard.pending()
        # S1-2: the HAL's own config guard refuses first; otherwise R21 blocks the board build.
        with self.assertRaises(Exception):
            HiwonderTurboPiMotorHAL()
        self.assertTrue(any('HiwonderTurboPiMotorHAL (no injected board)' in v for v in r21_guard.pending()))

    def test_vendor_head_without_board_blocked_and_recorded(self):
        from hal.head import HiwonderTurboPiHeadHAL
        r21_guard.pending()
        # S1-2: the HAL's own config guard refuses first; otherwise R21 blocks the board build.
        with self.assertRaises(Exception):
            HiwonderTurboPiHeadHAL()
        self.assertTrue(any('HiwonderTurboPiHeadHAL (no injected board)' in v for v in r21_guard.pending()))

    def test_fake_board_construction_is_recorded(self):
        from hal.motor import HiwonderTurboPiMotorHAL

        class FakeBoard:
            def set_motor_duty(self, values):
                pass

        r21_guard.pending()
        try:
            HiwonderTurboPiMotorHAL(board=FakeBoard())
        except Exception:
            pass  # later config checks may refuse; the attempt is what is recorded
        self.assertTrue(any(r21_guard.FAKE_BOARD_TAG in v for v in r21_guard.pending()))

    def test_cached_vendor_sdk_cannot_build_board(self):
        """A vendor SDK already in sys.modules must not reach Board() via the factory."""
        import types
        calls = []
        sdk_pkg = types.ModuleType('HiwonderSDK')
        sdk = types.ModuleType('HiwonderSDK.ros_robot_controller_sdk')

        class Board:
            def __init__(self):
                calls.append('Board()')

        sdk.Board = Board
        sdk_pkg.ros_robot_controller_sdk = sdk
        r21_guard.pending()
        refused = False
        with patch.dict(sys.modules, {'HiwonderSDK': sdk_pkg, 'HiwonderSDK.ros_robot_controller_sdk': sdk}), \
                patch.dict(os.environ, {'HAL_MOTOR_BACKEND': 'vendor'}):
            try:
                hal = create_motor_hal_from_env()
                refused = hal.backend_name() == 'sim'
            except Exception:
                refused = True
        self.assertEqual(calls, [])  # Board() never ran, whichever layer refused
        self.assertTrue(refused)

    def test_preloaded_blocked_modules_are_evicted_on_install(self):
        import types
        sys.modules['smbus2'] = types.ModuleType('smbus2')
        r21_guard.pending()
        r21_guard.install()
        self.assertNotIn('smbus2', sys.modules)
        self.assertTrue(any('preloaded blocked module evicted: smbus2' in v for v in r21_guard.pending()))

    def test_nested_pytest_keeps_parent_ledger(self):
        r21_guard.pending()
        ledger = os.environ[r21_guard.LEDGER_ENV]
        import tempfile
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, 'test_inner.py'), 'w') as fh:
                fh.write("def test_inner():\n    pass\n")
            env = r21_guard.subprocess_env()
            env['PYTHONPATH'] = root + os.pathsep + env.get('PYTHONPATH', '')
            subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '-p', 'conftest',
                            '--rootdir', tmp, tmp], cwd=root, env=env, capture_output=True, text=True, timeout=120)
        self.assertTrue(os.path.exists(ledger), 'a nested pytest run deleted the parent ledger')


class TestPendingIsAtomic(unittest.TestCase):
    """A record from another thread is never lost between pending()'s snapshot and clear (round 7)."""

    def test_concurrent_record_during_pending_is_not_lost(self):
        import threading

        entry = 'synthetic concurrent record (test)'
        recorder = threading.Thread(target=r21_guard._record, args=(entry,), daemon=True)

        class RacingList(list):
            def __delitem__(inner, key):
                # Start a recorder after pending() took its snapshot but before it
                # clears, and give it time to run: the window the review reproduced.
                if recorder.ident is None:
                    recorder.start()
                    recorder.join(0.3)
                return super().__delitem__(key)

        r21_guard.pending()
        with patch.object(r21_guard, '_violations', RacingList()):
            first = r21_guard.pending()
            recorder.join(5)
            second = r21_guard.pending()
        self.assertIn(entry, first + second, 'the concurrent record was lost')


class TestSystemCommandsBlocked(unittest.TestCase):
    """Power, privilege and service-changing commands never run from tests (PR #97 review, round 4)."""

    def test_power_and_privilege_commands_blocked(self):
        for cmd in (['reboot'], ['/sbin/shutdown', '-h', 'now'], ['sudo', 'true'], ['poweroff']):
            with self.subTest(cmd=cmd):
                r21_guard.pending()
                with self.assertRaises(r21_guard.SystemCommandBlocked):
                    subprocess.run(cmd, check=False)
                self.assertTrue(any(v.startswith('system command:') for v in r21_guard.pending()))

    def test_service_changing_systemctl_blocked_read_only_allowed(self):
        with self.assertRaises(r21_guard.SystemCommandBlocked):
            subprocess.run(['systemctl', 'try-restart', 'turbopi-api'], check=False)
        r21_guard.pending()
        try:
            subprocess.run(['systemctl', 'is-active', 'turbopi-api'], check=False, capture_output=True, timeout=10)
        except OSError:
            pass  # systemctl may be absent here; the guard did not block it
        self.assertEqual(r21_guard.pending(), [])

    def test_shell_strings_and_os_system_blocked(self):
        with self.assertRaises(r21_guard.SystemCommandBlocked):
            subprocess.run('echo hi && reboot', shell=True, check=False)
        with self.assertRaises(r21_guard.SystemCommandBlocked):
            os.system('systemctl restart turbopi-api')
        r21_guard.pending()

    def test_shell_operators_and_sh_c_blocked(self):
        for call in (lambda: os.system('true;reboot'),
                     lambda: os.system('echo $(reboot)'),
                     lambda: subprocess.run(['sh', '-c', 'systemctl restart turbopi-api'], check=False),
                     lambda: subprocess.run(['bash', '-c', 'true&&sudo id'], check=False)):
            with self.assertRaises(r21_guard.SystemCommandBlocked):
                call()
        r21_guard.pending()

    def test_shell_quoting_and_escapes_blocked(self):
        # The shell removes quotes and backslashes: each of these runs 'reboot' (round 7).
        for text in ('re"boot"', "re'boot'", '\\reboot', "r''eboot", 's"u"do id'):
            with self.subTest(text=text):
                r21_guard.pending()
                with patch.object(r21_guard, '_real_os_system', side_effect=AssertionError('reached the shell')):
                    with self.assertRaises(r21_guard.SystemCommandBlocked):
                        os.system(text)
                self.assertTrue(any(v.startswith('system command:') for v in r21_guard.pending()))

    def test_shell_parameter_expansion_and_eval_refused(self):
        # Round 10: the shell can assemble a command name the static scan never sees.
        cases = [lambda: os.system('part=re; "${part}boot"'),
                 lambda: os.system('eval re""boot'),
                 lambda: os.system('echo cmVib290 | base64 -d | sh'),
                 lambda: subprocess.run(['/bin/sh', '-c', 'part=re; "${part}boot"'], check=False),
                 lambda: subprocess.run('x=$HOME; true', shell=True, check=False)]
        for i, call in enumerate(cases):
            with self.subTest(case=i):
                r21_guard.pending()
                with patch.object(r21_guard, '_real_os_system', side_effect=AssertionError('reached the shell')), \
                        patch.object(r21_guard, '_real_execute_child', side_effect=AssertionError('reached exec')):
                    with self.assertRaises(r21_guard.SystemCommandBlocked):
                        call()
                self.assertTrue(any('shell evaluation' in v for v in r21_guard.pending()))

    def test_plain_shell_text_and_argv_still_allowed(self):
        r21_guard.pending()
        self.assertEqual(os.system('true'), 0)
        self.assertEqual(subprocess.run(['sh', '-c', 'true && true'], check=False).returncode, 0)
        self.assertEqual(subprocess.run([sys.executable, '-c', 'print(1)'], capture_output=True).returncode, 0)
        self.assertEqual(r21_guard.pending(), [])

    def test_falsey_injected_board_cannot_reach_vendor_construction(self):
        from hal.motor import HiwonderTurboPiMotorHAL
        for falsey in (False, 0, ''):
            with self.subTest(board=falsey):
                r21_guard.pending()
                with patch.object(HiwonderTurboPiMotorHAL, '_build_vendor_board',
                                  side_effect=AssertionError('reached vendor construction')):
                    with self.assertRaises(Exception) as ctx:
                        HiwonderTurboPiMotorHAL(board=falsey)
                self.assertNotIsInstance(ctx.exception, AssertionError)
                self.assertTrue(any('no injected board' in v for v in r21_guard.pending()))

    def test_quoted_and_nested_substitutions_blocked(self):
        # Round 9: shlex keeps a quoted substitution as one token, but the shell runs it.
        cases = [lambda: os.system('echo "$(reboot)"'),
                 lambda: os.system("echo \"`sudo id`\""),
                 lambda: os.system('x="$(echo; systemctl restart turbopi-api)"'),
                 lambda: subprocess.run(['sh', '-c', 'echo "$(poweroff)"'], check=False)]
        for i, call in enumerate(cases):
            with self.subTest(case=i):
                r21_guard.pending()
                with patch.object(r21_guard, '_real_os_system', side_effect=AssertionError('reached the shell')), \
                        patch.object(r21_guard, '_real_execute_child', side_effect=AssertionError('reached exec')):
                    with self.assertRaises(r21_guard.SystemCommandBlocked):
                        call()
                self.assertTrue(any(v.startswith('system command:') for v in r21_guard.pending()))

    def test_vendor_tree_import_of_hal_named_module_blocked(self):
        import re
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            vendor = os.path.join(tmp, 'TurboPi')
            os.makedirs(vendor)
            with open(os.path.join(vendor, 'motor.py'), 'w') as fh:
                fh.write('EXECUTED = True\n')
            pattern = re.compile('^' + re.escape(os.path.realpath(tmp)) + r'/TurboPi(/|$)')
            saved = sys.modules.pop('motor', None)
            sys.path.insert(0, vendor)
            try:
                with patch.object(r21_guard, '_VENDOR_TREE_RE', pattern):
                    with self.assertRaises(r21_guard.VendorSDKBlocked):
                        importlib.import_module('motor')
                self.assertTrue(any('vendor tree import: motor' in v for v in r21_guard.pending()))
            finally:
                sys.path.remove(vendor)
                sys.modules.pop('motor', None)
                if saved is not None:
                    sys.modules['motor'] = saved

    def test_vendor_tree_source_import_blocked(self):
        import re
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            vendor = os.path.join(tmp, 'TurboPi')
            os.makedirs(vendor)
            with open(os.path.join(vendor, 'r21_vendor_helper.py'), 'w') as fh:
                fh.write('EXECUTED = True\n')
            pattern = re.compile('^' + re.escape(os.path.realpath(tmp)) + r'/TurboPi(/|$)')
            sys.path.insert(0, vendor)
            try:
                with patch.object(r21_guard, '_VENDOR_TREE_RE', pattern):
                    with self.assertRaises(r21_guard.VendorSDKBlocked):
                        importlib.import_module('r21_vendor_helper')
                self.assertNotIn('r21_vendor_helper', sys.modules)
                self.assertTrue(any('vendor tree import' in v for v in r21_guard.pending()))
            finally:
                sys.path.remove(vendor)
                sys.modules.pop('r21_vendor_helper', None)


if __name__ == '__main__':
    unittest.main()
