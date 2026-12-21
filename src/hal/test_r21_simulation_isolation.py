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
from hal.head import create_head_hal_from_env  # noqa: E402
from hal.motor import create_motor_hal_from_env  # noqa: E402

pytestmark = pytest.mark.hardware_boundary

DEVICE_NODES = [
    '/dev/ttyAMA0', '/dev/ttyAMA10', '/dev/serial0', '/dev/ttyUSB0', '/dev/ttyACM0',
    '/dev/i2c-1', '/dev/gpiochip4', '/dev/gpiomem0', '/dev/spidev0.0', '/dev/video0',
    '/dev/mem', '/dev/jarvis-board-uart',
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


if __name__ == '__main__':
    unittest.main()
