"""Tests for strict configuration validation (S1-2, E2.8; R10, R13).

All values are synthetic. Passing these tests verifies validation logic only; it is
not evidence that any physical limit is safe (ADR-0005).
"""

import io
import os
import sys
import tempfile
import unittest

import pytest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import ConfigError, get_config, load_environ, load_file, load_text, parse_env_text, validate  # noqa: E402
from config import check  # noqa: E402
from config.schema import COMPILED_CEILINGS, LEASE_MAX_MS, SAFETY_KEYS, SCHEMA  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(HERE, 'fixtures')
EXAMPLE = os.path.join(HERE, '..', '..', 'system', 'config.env.example')


def _codes(exc):
    return {(v.code, v.key) for v in exc.violations}


def _hardware_base(mode='BENCH'):
    """A hardware config with every safety key set (synthetic values)."""
    raw = {k: str(s.sim_default) for k, s in SCHEMA.items() if s.safety}
    raw.update({
        'JARVIS_MODE': mode,
        'JARVIS_CALIBRATION_PROVENANCE': 'bench-evidence:SYNTHETIC-0001',
        'HAL_MOTOR_BACKEND': 'vendor',
        'HAL_HEAD_BACKEND': 'vendor',
    })
    return raw


class TestEnvFileParser(unittest.TestCase):
    def test_comments_blanks_and_quotes(self):
        values, violations = parse_env_text("# c\n\nROBOT_NAME='Unit A'\nWAKE_WORD=\"Hey\"\nLOG_LEVEL=INFO\n")
        self.assertEqual(violations, [])
        self.assertEqual(values, {'ROBOT_NAME': 'Unit A', 'WAKE_WORD': 'Hey', 'LOG_LEVEL': 'INFO'})

    def test_duplicate_rejected_even_when_values_agree(self):
        _, violations = parse_env_text("LOG_LEVEL=INFO\nLOG_LEVEL=INFO\n")
        self.assertEqual([(v.code, v.key, v.line) for v in violations], [('E_DUPLICATE', 'LOG_LEVEL', 2)])

    def test_malformed_lines_rejected(self):
        for line in ('LOG_LEVEL = INFO', 'export LOG_LEVEL=INFO', 'log_level=INFO', 'LOG_LEVEL',
                     "ROBOT_NAME='open", 'ROBOT_NAME=a # comment', 'ROBOT_NAME=abc\\', ' LOG_LEVEL=INFO'):
            with self.subTest(line=line):
                _, violations = parse_env_text(line + '\n')
                self.assertEqual([v.code for v in violations], ['E_MALFORMED'])


class TestSchemaValidation(unittest.TestCase):
    def test_unknown_key_rejected_in_file(self):
        with self.assertRaises(ConfigError) as ctx:
            load_text('LOG_LEVEL=INFO\nNOT_A_KEY=1\n')
        self.assertIn(('E_UNKNOWN_KEY', 'NOT_A_KEY'), _codes(ctx.exception))

    def test_environ_ignores_foreign_keys_but_rejects_managed_typos(self):
        cfg = load_environ({'PATH': '/bin', 'HOME': '/root'})
        self.assertEqual(cfg.mode, 'SIM')
        with self.assertRaises(ConfigError) as ctx:
            load_environ({'HAL_MOTOR_MAX_DUTTY': '20'})
        self.assertIn(('E_UNKNOWN_KEY', 'HAL_MOTOR_MAX_DUTTY'), _codes(ctx.exception))

    def test_type_and_range_errors(self):
        cases = {
            'API_PORT': 'eighty', 'WAKE_WORD_ENABLED': 'maybe', 'LOG_LEVEL': 'LOUD',
            'HAL_MOTOR_MAX_DUTY': '0', 'MAX_LINEAR_SPEED': '-0.1', 'HAL_MOTOR_CHANNEL_SCALE_1': '2.5',
            'HAL_MOTOR_DISABLED_CHANNELS': '5', 'AUTO_UPDATE_SCHEDULE_UTC': '25:00', 'MAX_ANGULAR_SPEED': 'nan',
        }
        for key, value in cases.items():
            with self.subTest(key=key):
                with self.assertRaises(ConfigError) as ctx:
                    validate({key: value})
                self.assertTrue(any(v.key == key and v.code in ('E_TYPE', 'E_RANGE') for v in ctx.exception.violations))

    def test_every_violation_reported_at_once(self):
        with self.assertRaises(ConfigError) as ctx:
            load_text('LOG_LEVEL=INFO\nLOG_LEVEL=INFO\nBOGUS=1\nAPI_PORT=x\n')
        codes = {v.code for v in ctx.exception.violations}
        self.assertEqual(codes, {'E_DUPLICATE', 'E_UNKNOWN_KEY', 'E_TYPE'})

    def test_removed_bypass_key_rejected_for_any_value(self):
        for value in ('true', 'false'):
            with self.subTest(value=value):
                with self.assertRaises(ConfigError) as ctx:
                    validate({'HAL_MOTOR_BLOCK_ON_DISABLED_CHANNELS': value})
                (violation,) = [v for v in ctx.exception.violations if v.code == 'E_REMOVED_KEY']
                self.assertIn('cannot be bypassed', violation.message)


class TestContradictions(unittest.TestCase):
    def assertRejected(self, raw, code, key):
        with self.assertRaises(ConfigError) as ctx:
            validate(raw)
        self.assertIn((code, key), _codes(ctx.exception), str(ctx.exception))

    def test_disabled_channel_while_blocking_off(self):
        self.assertRejected({'HAL_MOTOR_DISABLED_CHANNELS': '2', 'HAL_MOTOR_BLOCK_ON_DISABLED_CHANNELS': 'false'},
                            'E_CONTRADICTION', 'HAL_MOTOR_DISABLED_CHANNELS')

    def test_cap_above_sim_ceiling(self):
        over = COMPILED_CEILINGS['SIM']['MAX_LINEAR_SPEED'] + 0.5
        self.assertRejected({'MAX_LINEAR_SPEED': str(over)}, 'E_CEILING', 'MAX_LINEAR_SPEED')

    def test_hardware_modes_have_no_approved_ceiling(self):
        for mode in ('BENCH', 'NORMAL', 'AUTONOMY'):
            with self.subTest(mode=mode):
                raw = _hardware_base(mode)
                raw['JARVIS_EVIDENCE_IDS'] = 'EV-SYNTHETIC-1'
                self.assertRejected(raw, 'E_CEILING', 'HAL_MOTOR_MAX_DUTY')

    def test_hardware_with_synthetic_or_missing_calibration(self):
        raw = _hardware_base()
        raw['JARVIS_CALIBRATION_PROVENANCE'] = 'synthetic'
        self.assertRejected(raw, 'E_CALIB', 'JARVIS_CALIBRATION_PROVENANCE')
        del raw['JARVIS_CALIBRATION_PROVENANCE']
        self.assertRejected(raw, 'E_CALIB', 'JARVIS_CALIBRATION_PROVENANCE')

    def test_sim_mode_with_hardware_backend(self):
        self.assertRejected({'HAL_MOTOR_BACKEND': 'vendor'}, 'E_CONTRADICTION', 'JARVIS_MODE')

    def test_normal_and_autonomy_need_evidence(self):
        for mode in ('NORMAL', 'AUTONOMY'):
            with self.subTest(mode=mode):
                self.assertRejected(_hardware_base(mode), 'E_CONTRADICTION', 'JARVIS_EVIDENCE_IDS')

    def test_lease_above_maximum(self):
        self.assertRejected({'CONTROL_LEASE_MS': str(LEASE_MAX_MS + 1)}, 'E_CONTRADICTION', 'CONTROL_LEASE_MS')
        self.assertRejected({'CONTROL_LEASE_MS': '0'}, 'E_CONTRADICTION', 'CONTROL_LEASE_MS')

    def test_deadman_zero_or_above_maximum(self):
        for value in ('0', '501'):
            with self.subTest(value=value):
                self.assertRejected({'DEADMAN_TIMEOUT_MS': value}, 'E_CONTRADICTION', 'DEADMAN_TIMEOUT_MS')

    def test_servo_bounds_ordering(self):
        self.assertRejected({'HAL_HEAD_PAN_MIN_DEG': '10', 'HAL_HEAD_PAN_MAX_DEG': '-10'}, 'E_CONTRADICTION', 'HAL_HEAD_PAN_MIN_DEG')
        self.assertRejected({'HAL_HEAD_TILT_PULSE_CENTER': '2400'}, 'E_CONTRADICTION', 'HAL_HEAD_TILT_PULSE_CENTER')


class TestFailClosed(unittest.TestCase):
    def test_sim_uses_labelled_synthetic_defaults(self):
        cfg = validate({'HAL_MOTOR_MAX_DUTY': 'null'})
        self.assertEqual(cfg.provenance['HAL_MOTOR_MAX_DUTY'], 'synthetic-sim-default')
        self.assertEqual(cfg.synthetic_keys, SAFETY_KEYS)
        self.assertTrue(cfg.uses_synthetic_values)

    def test_hardware_refused_when_any_safety_key_missing_or_null(self):
        for key in sorted(SAFETY_KEYS - {'JARVIS_CALIBRATION_PROVENANCE'}):
            for how in ('missing', 'null'):
                with self.subTest(key=key, how=how):
                    raw = _hardware_base()
                    if how == 'missing':
                        del raw[key]
                    else:
                        raw[key] = 'null'
                    with self.assertRaises(ConfigError) as ctx:
                        validate(raw)
                    self.assertIn(('E_CONFIG', key), _codes(ctx.exception))

    def test_hal_factories_refuse_hardware_and_allow_sim(self):
        from hal.motor import MotorSafetyError, create_motor_hal_from_env
        with patch.dict(os.environ, {'HAL_MOTOR_MAX_DUTY': 'null'}):
            self.assertEqual(create_motor_hal_from_env().backend_name(), 'sim')
        with patch.dict(os.environ, {'HAL_MOTOR_BACKEND': 'vendor', 'JARVIS_MODE': 'BENCH', 'HAL_MOTOR_MAX_DUTY': 'null'}):
            with self.assertRaises(MotorSafetyError) as ctx:
                create_motor_hal_from_env()
        self.assertIn('E_CONFIG', str(ctx.exception))


class TestDeployedPatternRegression(unittest.TestCase):
    """Synthetic replays of unsafe patterns found in a deployed config (R13)."""

    def _rejected(self, name):
        with self.assertRaises(ConfigError) as ctx:
            load_file(os.path.join(FIXTURES, name))
        return _codes(ctx.exception)

    def test_duty_cap_raised_to_maximum(self):
        self.assertIn(('E_CEILING', 'HAL_MOTOR_MAX_DUTY'), self._rejected('deployed_duty_cap_raised.env'))

    def test_wheel_gate_disabled(self):
        codes = self._rejected('deployed_wheel_gate_disabled.env')
        self.assertIn(('E_REMOVED_KEY', 'HAL_MOTOR_BLOCK_ON_DISABLED_CHANNELS'), codes)
        self.assertIn(('E_CONTRADICTION', 'HAL_MOTOR_DISABLED_CHANNELS'), codes)

    def test_duplicated_safety_key(self):
        self.assertIn(('E_DUPLICATE', 'HAL_MOTOR_DISABLED_CHANNELS'), self._rejected('deployed_duplicate_safety_key.env'))

    def test_control_fixture_and_public_example_are_valid_sim(self):
        for path in (os.path.join(FIXTURES, 'valid_sim.env'), EXAMPLE):
            with self.subTest(path=os.path.basename(path)):
                cfg = load_file(path)
                self.assertEqual(cfg.mode, 'SIM')

    def test_public_example_holds_no_operational_safety_values(self):
        values, _ = parse_env_text(open(EXAMPLE, encoding='utf-8').read())
        for key in SAFETY_KEYS - {'JARVIS_CALIBRATION_PROVENANCE'}:
            with self.subTest(key=key):
                self.assertIn(values.get(key, 'null'), ('null',))


class TestCheckCli(unittest.TestCase):
    def _run(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = check.main(list(args))
        return code, out.getvalue() + err.getvalue()

    def _tmp(self, text):
        fd, path = tempfile.mkstemp(suffix='.env')
        with os.fdopen(fd, 'w') as fh:
            fh.write(text)
        self.addCleanup(os.remove, path)
        return path

    def test_exit_codes(self):
        self.assertEqual(self._run(os.path.join(FIXTURES, 'valid_sim.env'))[0], 0)
        self.assertEqual(self._run(os.path.join(FIXTURES, 'deployed_wheel_gate_disabled.env'))[0], 1)
        self.assertEqual(self._run()[0], 2)
        self.assertEqual(self._run('/nonexistent/config.env')[0], 2)

    def test_secret_values_never_printed(self):
        secret = 'sk-SYNTHETIC-DO-NOT-PRINT-0123456789'
        path = self._tmp(f'OPENAI_API_KEY={secret}\nOPENAI_API_KEY={secret}\nBOGUS=1\n')
        code, output = self._run(path)
        self.assertEqual(code, 1)
        self.assertIn('OPENAI_API_KEY', output)
        self.assertNotIn(secret, output)
        self.assertNotIn('DO-NOT-PRINT', output)

    def test_config_hash_ignores_secret_value(self):
        a = load_text('OPENAI_API_KEY=sk-SYNTHETIC-A\n').config_hash
        b = load_text('OPENAI_API_KEY=sk-SYNTHETIC-B\n').config_hash
        c = load_text('ROBOT_NAME=Beta\n').config_hash
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)


class TestRuntimeWiring(unittest.TestCase):
    def test_config_file_source(self):
        fd, path = tempfile.mkstemp(suffix='.env')
        with os.fdopen(fd, 'w') as fh:
            fh.write('LOG_LEVEL=INFO\nLOG_LEVEL=INFO\n')
        self.addCleanup(os.remove, path)
        with patch.dict(os.environ, {'JARVIS_CONFIG_FILE': path}):
            with self.assertRaises(ConfigError):
                get_config()

    def test_arbiter_limits_come_from_config(self):
        from control.arbiter import ControlArbiter
        cfg = validate({'MAX_LINEAR_SPEED': '0.25', 'MAX_ANGULAR_SPEED': '0.75',
                        'DEADMAN_TIMEOUT_MS': '200', 'MANUAL_OVERRIDE_TIMEOUT_MS': '300'})
        arbiter = ControlArbiter(config=cfg)
        self.assertEqual((arbiter.max_linear_speed, arbiter.max_angular_speed), (0.25, 0.75))
        self.assertEqual((arbiter.deadman_timeout_s, arbiter.manual_override_timeout_s), (0.2, 0.3))
        self.assertEqual(arbiter.motor_hal.calibration.max_linear_speed, 0.25)

    def test_arbiter_refuses_invalid_config(self):
        from control.arbiter import ControlArbiter
        with patch.dict(os.environ, {'DEADMAN_TIMEOUT_MS': '0'}):
            with self.assertRaises(ConfigError):
                ControlArbiter()


    def test_active_config_keeps_last_known_good_on_failed_reload(self):
        from config import active_config, reload_error
        fd, path = tempfile.mkstemp(suffix='.env')
        with os.fdopen(fd, 'w') as fh:
            fh.write('LOG_LEVEL=INFO\n')
        self.addCleanup(os.remove, path)
        import config.runtime as runtime
        with patch.dict(runtime._active, _fresh_runtime(), clear=True), \
                patch.dict(os.environ, {'JARVIS_CONFIG_FILE': path}):
            good = active_config()
            self.assertIsNone(reload_error())
            with open(path, 'w') as fh:
                fh.write('ROBOT_NAME=A\nROBOT_NAME=B\n')
            self.assertIs(active_config(), good)  # never raises once a snapshot exists
            self.assertIn('E_DUPLICATE', reload_error())
            with open(path, 'w') as fh:
                fh.write('ROBOT_NAME=Beta\n')
            self.assertEqual(active_config()['ROBOT_NAME'], 'Beta')
            self.assertIsNone(reload_error())

    def test_updater_release_mirror_key_is_known(self):
        cfg = validate({'GITHUB_RELEASES_URL': 'https://example.invalid/releases/latest'})
        self.assertEqual(cfg['GITHUB_RELEASES_URL'], 'https://example.invalid/releases/latest')


    def test_non_utf8_edit_is_a_config_error_and_keeps_snapshot(self):
        from config import active_config, reload_error
        fd, path = tempfile.mkstemp(suffix='.env')
        with os.fdopen(fd, 'w') as fh:
            fh.write('LOG_LEVEL=INFO\n')
        self.addCleanup(os.remove, path)
        with patch.dict(os.environ, {'JARVIS_CONFIG_FILE': path}):
            good = active_config()
            with open(path, 'wb') as fh:
                fh.write(b'LOG_LEVEL=\xff\xfe\n')
            with self.assertRaises(ConfigError) as ctx:
                load_file(path)
            self.assertIn(('E_MALFORMED', ''), _codes(ctx.exception))
            self.assertIs(active_config(), good)
            self.assertIn('UTF-8', reload_error())

    def test_restart_required_keys_come_from_startup_snapshot(self):
        import config.runtime as runtime
        from config import active_config, pending_restart, startup_config
        fd, path = tempfile.mkstemp(suffix='.env')
        with os.fdopen(fd, 'w') as fh:
            fh.write('UI_PORT=9123\n')
        self.addCleanup(os.remove, path)
        with patch.dict(runtime._active, _fresh_runtime(), clear=True), \
                patch.dict(os.environ, {'JARVIS_CONFIG_FILE': path}):
            first = startup_config()
            self.assertEqual(first['UI_PORT'], 9123)
            _rewrite(path, 'UI_PORT=9124\n')
            self.assertEqual(active_config()['UI_PORT'], 9123)  # CR-03: not hot-applied
            self.assertEqual(pending_restart(), ('UI_PORT',))
            self.assertIs(startup_config(), first)


def _fresh_runtime():
    return {"fingerprint": None, "config": None, "error": None, "startup": None, "restart": ()}


def _rewrite(path, text):
    """Rewrite a config file so the fingerprint always changes (size or mtime)."""
    before = os.stat(path).st_mtime_ns
    with open(path, 'w') as fh:
        fh.write(text)
    os.utime(path, ns=(before + 10_000_000, before + 10_000_000))


class TestConfigLifecycle(unittest.TestCase):
    """CR-03: restart-required keys never silently diverge from the running arbiter/HALs."""

    def setUp(self):
        import config.runtime as runtime
        fd, self.path = tempfile.mkstemp(suffix='.env')
        with os.fdopen(fd, 'w') as fh:
            fh.write('MAX_LINEAR_SPEED=0.4\nLOG_LEVEL=INFO\n')
        self.addCleanup(os.remove, self.path)
        for p in (patch.dict(runtime._active, _fresh_runtime(), clear=True),
                  patch.dict(os.environ, {'JARVIS_CONFIG_FILE': self.path})):
            p.start()
            self.addCleanup(p.stop)

    def test_safety_edit_is_not_hot_applied_and_refuses_arm(self):
        from config import active_config, arm_block_reason, pending_restart
        from control.arbiter import ControlArbiter
        arbiter = ControlArbiter(config=active_config(), config_guard=arm_block_reason)
        self.assertIsNone(arm_block_reason())
        _rewrite(self.path, 'MAX_LINEAR_SPEED=0.3\nLOG_LEVEL=INFO\n')
        self.assertEqual(active_config()['MAX_LINEAR_SPEED'], 0.4)
        self.assertEqual(arbiter.max_linear_speed, active_config()['MAX_LINEAR_SPEED'])  # no divergence
        self.assertEqual(pending_restart(), ('MAX_LINEAR_SPEED',))
        self.assertIn('restart required', arm_block_reason())
        result = arbiter.arm()
        self.assertEqual((result['status'], result['code']), ('blocked', 'E_CONFIG'))
        # STOP, E-STOP and disarm never depend on configuration.
        self.assertEqual(arbiter.stop()['status'], 'stopped')
        self.assertEqual(arbiter.engage_estop()['status'], 'estop_engaged')
        self.assertEqual(arbiter.disarm()['status'], 'disarmed')
        # Reverting the edit clears the pending restart.
        _rewrite(self.path, 'MAX_LINEAR_SPEED=0.4\nLOG_LEVEL=INFO\n')
        self.assertEqual(pending_restart(), ())
        self.assertIsNone(arm_block_reason())

    def test_hot_key_edit_applies(self):
        from config import active_config, arm_block_reason, pending_restart
        active_config()
        _rewrite(self.path, 'MAX_LINEAR_SPEED=0.4\nROBOT_NAME=Beta\n')
        self.assertEqual(active_config()['ROBOT_NAME'], 'Beta')
        self.assertEqual(pending_restart(), ())
        self.assertIsNone(arm_block_reason())

    def test_mixed_edit_applies_nothing(self):
        from config import active_config, pending_restart
        active_config()
        _rewrite(self.path, 'MAX_LINEAR_SPEED=0.3\nROBOT_NAME=Beta\n')
        cfg = active_config()
        self.assertEqual((cfg['MAX_LINEAR_SPEED'], cfg['ROBOT_NAME']), (0.4, 'TurboPi'))
        self.assertEqual(pending_restart(), ('MAX_LINEAR_SPEED',))

    def test_invalid_edit_refuses_arm_but_not_stop(self):
        from config import active_config, arm_block_reason
        from control.arbiter import ControlArbiter
        arbiter = ControlArbiter(config=active_config(), config_guard=arm_block_reason)
        _rewrite(self.path, 'MAX_LINEAR_SPEED=0.4\nMAX_LINEAR_SPEED=0.4\n')
        self.assertIn('reload failed', arm_block_reason())
        self.assertEqual(arbiter.arm()['code'], 'E_CONFIG')
        self.assertEqual(arbiter.engage_estop()['status'], 'estop_engaged')

    def test_restart_required_classification(self):
        from config.schema import SCHEMA, restart_required
        for name, spec in SCHEMA.items():
            if spec.safety or name.startswith('HAL_'):
                self.assertTrue(restart_required(name), name)
        for name in ('LOG_LEVEL', 'BATTERY_SIM_PROFILE', 'JARVIS_MODE', 'API_PORT', 'API_WS_PORT', 'UI_PORT', 'UI_HOST', 'API_HOST'):
            self.assertTrue(restart_required(name), name)
        for name in ('AUTO_UPDATE', 'ROBOT_NAME', 'AUTO_UPDATE_SCHEDULE_UTC'):
            self.assertFalse(restart_required(name), name)


class TestSimCamera(unittest.TestCase):
    """SIM (L1) has no hardware path, including the camera (PR #98 review)."""

    def test_physical_camera_backends_rejected_in_sim(self):
        for backend in ('auto', 'opencv'):
            with self.subTest(backend=backend):
                with self.assertRaises(ConfigError) as ctx:
                    validate({'HAL_CAMERA_BACKEND': backend})
                self.assertIn(('E_CONTRADICTION', 'HAL_CAMERA_BACKEND'), _codes(ctx.exception))

    def test_sim_default_and_fake_camera_allowed(self):
        self.assertEqual(validate({})['HAL_CAMERA_BACKEND'], 'sim')
        self.assertEqual(validate({'HAL_CAMERA_BACKEND': 'fake'})['HAL_CAMERA_BACKEND'], 'fake')


class TestVendorBoardConstructionGuard(unittest.TestCase):
    """Direct construction of vendor HALs cannot reach hardware from a SIM config (PR #98 review)."""

    @pytest.mark.hardware_boundary  # R21: deliberate vendor-HAL construction
    def test_motor_constructor_refuses_sim_config(self):
        from hal.motor import HiwonderTurboPiMotorHAL, MotorCalibration, MotorSafetyError
        cfg = validate({})
        with patch.object(HiwonderTurboPiMotorHAL, '_build_vendor_board') as build:
            with self.assertRaises(MotorSafetyError):
                HiwonderTurboPiMotorHAL(config=cfg)
            with self.assertRaises(MotorSafetyError):
                HiwonderTurboPiMotorHAL(calibration=MotorCalibration.from_config(cfg), config=cfg)
            build.assert_not_called()

    @pytest.mark.hardware_boundary  # R21: deliberate vendor-HAL construction
    def test_head_constructor_refuses_sim_config_even_with_calibration(self):
        from hal.head import HeadCalibration, HeadPulseCalibration, HeadSafetyError, HiwonderTurboPiHeadHAL
        cfg = validate({})
        with patch.object(HiwonderTurboPiHeadHAL, '_build_vendor_board') as build:
            with self.assertRaises(HeadSafetyError):
                HiwonderTurboPiHeadHAL(calibration=HeadCalibration.from_config(cfg),
                                       pulse=HeadPulseCalibration.from_config(cfg))
            with self.assertRaises(HeadSafetyError):
                HiwonderTurboPiHeadHAL(config=cfg)
            build.assert_not_called()

    @pytest.mark.fake_board_adapter  # R21: deliberate vendor-HAL construction
    def test_injected_test_board_still_allowed(self):
        from hal.motor import HiwonderTurboPiMotorHAL

        class FakeBoard:
            def set_motor_duty(self, values):
                pass

        hal = HiwonderTurboPiMotorHAL(board=FakeBoard(), config=validate({}))
        self.assertIsInstance(hal.board, FakeBoard)


if __name__ == '__main__':
    unittest.main()
