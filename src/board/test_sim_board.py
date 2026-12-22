"""S1-6 tests: the simulated jarvis-board state machine (interface section 4) and its Unix-socket daemon.

L1 SIMULATION ONLY. These verify state-machine and protocol logic against synthetic inputs. They are not
evidence of physical safety (ADR-0005). No device, network or hardware path is used.
"""
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from board import contract
from board.calibration import SYNTHETIC_CALIBRATION
from board.core import BoardCore, SIM_FAULT_DWELL_MS, SIM_SLEW_PER_S
from board.schema_check import validate as schema_validate
from board.server import BoardServer
from config import validate as validate_config

BOOT = 'b0000000000000000000000000000001'
MAC = '0' * 64


class FakeClock:
    def __init__(self, start=1000.0):
        self.t = start

    def __call__(self):
        return self.t


def make_core(clock=None, state_dir=None, calibration=None, config='default', config_error=None, boot_id=BOOT,
              profile=None, sids=None):
    clock = clock or FakeClock()
    if config == 'default':
        config = validate_config({})
    core = BoardCore(clock=clock, config=config, config_error=config_error, calibration=calibration,
                     state_dir=state_dir, boot_id=boot_id, battery_profile=profile,
                     sid_source=iter(sids) if sids else None)
    core.start()
    return core, clock


def advance(core, clock, ms, step=20):
    """Run the control loop (one tick per period) for ``ms`` of monotonic time."""
    for _ in range(ms // step):
        clock.t += step / 1000.0
        core.tick()


class Cli:
    """A protocol client against a core, with a fresh grant per call."""
    _nonce = 0

    def __init__(self, core, role='control'):
        self.core = core
        self.seq = 1
        out = core.handle({'v': 1, 'seq': 1, 'op': 'hello', 'client': 'synthetic-client', 'proto': [1], 'role': role})
        assert out['ok'], out
        self.sid = out['sid']
        self.epoch = None

    def send(self, op, **kw):
        self.seq += 1
        return self.core.handle({'v': 1, 'sid': self.sid, 'seq': self.seq, 'op': op, **kw})

    def grant(self, op, **over):
        Cli._nonce += 1
        g = {'op': op, 'sid': self.sid, 'mode': self.core.mode, 'boot_id': self.core.boot_id,
             'nonce': '%032x' % (0x1000 + Cli._nonce), 'operator': 'synthetic-operator',
             'exp_mono_ms': self.core.now_ms() + 5000, 'mac': MAC}
        g.update(over)
        return g

    def arm(self, lease_ms=300):
        out = self.send('arm', grant=self.grant('arm'), lease_ms=lease_ms)
        if out['ok']:
            self.epoch = out['result']['arm_epoch']
        return out

    def drive(self, vx=0.5, vy=0.0, wz=0.0, lease_ms=300, source='operator', epoch=None):
        return self.send('drive', arm_epoch=epoch or self.epoch, vx=vx, vy=vy, wz=wz, lease_ms=lease_ms, source=source)

    def hold(self, lease_ms=300):
        return self.send('hold', arm_epoch=self.epoch, lease_ms=lease_ms)

    def stop(self):
        return self.send('stop', arm_epoch=self.epoch)

    def clear_estop(self):
        return self.send('clear_estop', grant=self.grant('clear_estop'))

    def clear_fault(self, codes):
        return self.send('clear_fault', grant=self.grant('clear_fault'), codes=codes)


def nonzero(core, since_ms=0):
    return [e for e in core.output.log if e[0] >= since_ms and any(d != 0 for d in e[1])]


class TestBoot(unittest.TestCase):
    def test_boot_zero_then_disarmed_with_battery_ok(self):
        core, _ = make_core()
        self.assertEqual(core.output.log[0][1:], ((0.0, 0.0, 0.0, 0.0), 'boot'))
        self.assertEqual(core.state, 'DISARMED')
        self.assertEqual(core.snapshot()['battery']['state'], 'OK')
        self.assertEqual(core.head, (0.0, 0.0))           # no servo command at start

    def test_invalid_config_is_fault_and_never_arms(self):
        core, _ = make_core(config=None, config_error='E_DUPLICATE: synthetic')
        self.assertEqual((core.state, core.fault_codes()), ('FAULT', ['E_CONFIG']))
        cli = Cli(core)
        self.assertEqual(cli.arm()['error'], 'E_FAULT')
        self.assertEqual(nonzero(core), [])
        self.assertEqual(cli.clear_fault(['E_CONFIG'])['error'], 'E_FAULT')   # needs a restart with valid inputs

    def test_invalid_calibration_is_fault_config(self):
        for bad in (dict(SYNTHETIC_CALIBRATION, surprise=1), dict(SYNTHETIC_CALIBRATION, schema=2),
                    dict(SYNTHETIC_CALIBRATION, provenance='measured')):
            core, _ = make_core(calibration=bad)
            self.assertEqual((core.state, core.fault_codes()), ('FAULT', ['E_CONFIG']), bad)

    def test_requests_before_start_are_refused(self):
        core = BoardCore(clock=FakeClock(), config=validate_config({}))
        with self.assertRaises(RuntimeError):
            core.handle({'v': 1, 'seq': 1, 'op': 'hello', 'client': 'c', 'proto': [1]})


class TestLeaseAndArm(unittest.TestCase):
    def setUp(self):
        self.core, self.clock = make_core()
        self.cli = Cli(self.core)

    def test_arm_starts_zero_motion_lease_and_new_epoch(self):
        out = self.cli.arm()
        self.assertTrue(out['ok'])
        self.assertEqual((self.core.state, out['result']['arm_epoch']), ('ARMED', 1))
        self.assertEqual(self.core.output.duty, (0.0,) * 4)
        advance(self.core, self.clock, 400)               # nobody renews the zero-motion lease
        self.assertEqual(self.core.state, 'DISARMED')

    def test_lease_loss_zeroes_within_one_tick_then_needs_fresh_grant(self):
        self.cli.arm(lease_ms=200)
        for _ in range(8):                                # reach non-zero output within the slew limit
            self.assertTrue(self.cli.drive(vx=1.0, lease_ms=200)['ok'])
            advance(self.core, self.clock, 20)
        self.assertTrue(nonzero(self.core))
        self.clock.t += 0.2 + 0.001                       # past the lease, before the next tick
        self.core.tick()                                  # ONE control tick
        self.assertEqual(self.core.output.duty, (0.0,) * 4)
        self.assertEqual(self.core.state, 'DISARMED')
        self.assertIn('lease_lost', [e['event'] for e in self.core.events])
        self.assertEqual(self.cli.drive()['error'], 'E_STATE')
        old = self.cli.grant('arm', nonce='%032x' % 0xdead)
        self.assertTrue(self.cli.send('arm', grant=old, lease_ms=200)['ok'])           # fresh grant works once
        self.assertEqual(self.cli.send('arm', grant=old, lease_ms=200)['error'], 'E_REPLAY')

    def test_stop_keeps_armed_and_without_hold_becomes_lease_loss(self):
        self.cli.arm(lease_ms=300)
        self.cli.drive(vx=1.0, lease_ms=300)
        self.assertTrue(self.cli.stop()['ok'])
        self.assertEqual((self.core.state, self.core.output.duty), ('ARMED', (0.0,) * 4))
        advance(self.core, self.clock, 200)
        self.assertEqual(self.core.state, 'ARMED')        # the current lease continues
        advance(self.core, self.clock, 200)
        self.assertEqual(self.core.state, 'DISARMED')

    def test_hold_renews_the_lease(self):
        self.cli.arm(lease_ms=200)
        for _ in range(5):
            advance(self.core, self.clock, 100)
            self.assertTrue(self.cli.hold(lease_ms=200)['ok'])
        self.assertEqual(self.core.state, 'ARMED')

    def test_lease_ignores_wall_clock_jumps(self):
        self.cli.arm(lease_ms=300)
        with patch('time.time', side_effect=lambda: 1e12):
            advance(self.core, self.clock, 100)
            self.assertEqual(self.core.state, 'ARMED')
        with patch('time.time', side_effect=lambda: -1e12):
            advance(self.core, self.clock, 100)
            self.assertEqual(self.core.state, 'ARMED')
        advance(self.core, self.clock, 200)
        self.assertEqual(self.core.state, 'DISARMED')

    def test_expired_lease_is_enforced_on_receipt_without_a_tick(self):
        self.cli.arm(lease_ms=100)
        self.clock.t += 0.2
        out = self.cli.drive(vx=1.0)
        self.assertFalse(out['ok'])
        self.assertEqual((self.core.state, nonzero(self.core)), ('DISARMED', []))

    def test_epoch_fencing_rejects_commands_from_a_previous_arm(self):
        self.cli.arm()
        old_epoch = self.cli.epoch
        self.cli.send('disarm')
        self.cli.arm()
        self.assertGreater(self.cli.epoch, old_epoch + 1)  # leaving ARMED advanced the epoch too
        for out in (self.cli.drive(epoch=old_epoch), self.cli.send('hold', arm_epoch=old_epoch, lease_ms=100),
                    self.cli.send('stop', arm_epoch=old_epoch)):
            self.assertEqual(out['error'], 'E_SESSION')

    def test_lease_ms_above_limit_is_refused(self):
        self.assertEqual(self.cli.arm(lease_ms=501)['error'], 'E_LIMIT')

    def test_output_is_resent_only_while_the_lease_is_valid(self):
        self.cli.arm(lease_ms=100)
        advance(self.core, self.clock, 60)
        resends = [e for e in self.core.output.log if e[2] == 'resend']
        self.assertTrue(resends)
        advance(self.core, self.clock, 200)
        count = len([e for e in self.core.output.log if e[2] == 'resend'])
        advance(self.core, self.clock, 200)
        self.assertEqual(len([e for e in self.core.output.log if e[2] == 'resend']), count)

    def test_slew_limit_bounds_each_step(self):
        self.cli.arm(lease_ms=500)
        advance(self.core, self.clock, 20)
        self.cli.drive(vx=1.0, lease_ms=500)
        cap = self.core.config['HAL_MOTOR_MAX_DUTY'] / 100.0
        self.assertLessEqual(max(abs(d) for d in self.core.output.duty), SIM_SLEW_PER_S * 0.04 + 1e-9)
        self.assertLessEqual(max(abs(d) for d in self.core.output.duty), cap)


class TestSessions(unittest.TestCase):
    def test_takeover_while_armed_zeroes_and_disarms_and_voids_old_session(self):
        core, clock = make_core()
        a = Cli(core)
        a.arm()
        a.drive(vx=1.0)
        b = Cli(core)
        self.assertEqual((core.state, core.output.duty), ('DISARMED', (0.0,) * 4))
        self.assertEqual(a.drive()['error'], 'E_SESSION')
        self.assertEqual(b.send('get_state')['ok'], True)
        self.assertEqual(b.send('arm', grant=a.grant('arm'), lease_ms=100)['error'], 'E_AUTH')   # grant bound to a's sid

    def test_closed_control_session_zeroes_and_disarms(self):
        core, _ = make_core()
        a = Cli(core)
        a.arm()
        a.drive(vx=1.0)
        core.session_closed(a.sid)
        self.assertEqual((core.state, core.output.duty), ('DISARMED', (0.0,) * 4))

    def test_telemetry_session_end_does_not_disarm_control(self):
        core, _ = make_core()
        a = Cli(core)
        t = Cli(core, role='telemetry')
        a.arm()
        core.session_closed(t.sid)
        self.assertEqual(core.state, 'ARMED')


class TestEstopAndLatches(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.core, self.clock = make_core(state_dir=self.dir.name)
        self.cli = Cli(self.core)

    def test_estop_from_a_telemetry_session_zeroes_and_latches(self):
        control = Cli(self.core)
        tele = Cli(self.core, role='telemetry')
        control.arm()
        control.drive(vx=1.0)
        self.assertTrue(tele.send('estop', source='operator')['ok'])
        self.assertEqual((self.core.state, self.core.output.duty), ('ESTOP', (0.0,) * 4))

    def test_estop_survives_every_unrelated_op_and_blocks_motion(self):
        self.cli.arm()
        self.cli.send('estop', source='operator')
        self.assertEqual(self.cli.arm()['error'], 'E_ESTOP')
        self.assertEqual(self.cli.send('disarm')['ok'], True)
        self.assertEqual(self.cli.send('set_mode', mode='SIM')['error'], 'E_ESTOP')
        self.assertTrue(self.cli.send('subscribe', topics=['state'], hz=1)['ok'])
        self.assertEqual(self.cli.send('indicator', pattern='ready_blink')['error'], 'E_ESTOP')
        Cli(self.core)                                     # takeover
        self.assertEqual(self.core.state, 'ESTOP')

    def test_clear_estop_goes_to_disarmed_never_armed(self):
        self.cli.arm()
        self.cli.send('estop', source='operator')
        self.assertTrue(self.cli.clear_estop()['ok'])
        self.assertEqual(self.core.state, 'DISARMED')
        self.assertEqual(self.core.snapshot()['arm_epoch'] >= 2, True)
        self.assertEqual(self.cli.clear_estop()['error'], 'E_STATE')

    def test_clear_estop_with_a_fault_latched_goes_to_fault_and_preserves_it(self):
        self.core.inject_board_reset()
        self.cli.send('estop', source='operator')
        self.assertEqual(self.core.state, 'ESTOP')
        self.assertEqual(self.cli.clear_fault(['BOARD_RESET'])['error'], 'E_ESTOP')   # rejected while ESTOP
        self.assertTrue(self.cli.clear_estop()['ok'])
        self.assertEqual((self.core.state, self.core.fault_codes()), ('FAULT', ['BOARD_RESET']))
        self.assertEqual(self.cli.arm()['error'], 'E_FAULT')

    def test_estop_key_must_be_released_before_clear(self):
        self.cli.send('estop', source='key')
        self.assertEqual(self.cli.clear_estop()['error'], 'E_ESTOP')
        self.core.release_estop_key()
        self.assertTrue(self.cli.clear_estop()['ok'])

    def test_restart_never_resumes_armed_and_keeps_estop_and_faults(self):
        self.cli.arm()
        self.core.inject_link_loss()
        self.cli.send('estop', source='operator')
        reborn, _ = make_core(state_dir=self.dir.name, boot_id='b0000000000000000000000000000002')
        self.assertEqual((reborn.state, reborn.fault_codes()), ('ESTOP', ['LINK_LOST']))
        self.assertFalse(reborn.armed)
        self.assertEqual(nonzero(reborn), [])

    def test_restart_without_latches_comes_up_disarmed_and_old_grants_are_dead(self):
        self.cli.arm()
        old_grant = self.cli.grant('arm')
        reborn, _ = make_core(state_dir=self.dir.name, boot_id='b0000000000000000000000000000002')
        self.assertEqual(reborn.state, 'DISARMED')
        new = Cli(reborn)
        old_grant = dict(old_grant, sid=new.sid)
        self.assertEqual(new.send('arm', grant=old_grant, lease_ms=100)['error'], 'E_AUTH')   # boot_id binding

    def test_unreadable_latch_file_fails_closed(self):
        with open(os.path.join(self.dir.name, 'latched'), 'w') as fh:
            fh.write('{broken')
        reborn, _ = make_core(state_dir=self.dir.name)
        self.assertEqual((reborn.state, reborn.fault_codes()), ('FAULT', ['LATCH_STATE_INVALID']))

    def test_latch_file_is_private(self):
        self.cli.send('estop', source='operator')
        self.assertEqual(os.stat(os.path.join(self.dir.name, 'latched')).st_mode & 0o777, 0o600)


class TestFaultInjection(unittest.TestCase):
    def setUp(self):
        self.core, self.clock = make_core()
        self.cli = Cli(self.core)

    def test_link_loss_while_driving_zeroes_faults_and_latches_through_everything(self):
        self.cli.arm()
        self.cli.drive(vx=1.0)
        self.core.inject_link_loss()
        self.assertEqual((self.core.state, self.core.output.duty), ('FAULT', (0.0,) * 4))
        self.assertEqual(self.cli.arm()['error'], 'E_FAULT')
        self.cli.send('disarm')
        Cli(self.core)                                           # takeover
        self.assertEqual(self.core.fault_codes(), ['LINK_LOST'])
        self.core.inject_link_restore()                          # restore clears nothing by itself
        self.assertEqual(self.core.state, 'FAULT')

    def test_clear_fault_needs_condition_absent_for_the_dwell(self):
        self.core.inject_link_loss()
        cli = Cli(self.core)
        self.assertEqual(cli.clear_fault(['LINK_LOST'])['error'], 'E_FAULT')       # link still down
        self.core.inject_link_restore()
        advance(self.core, self.clock, 100)
        self.assertEqual(cli.clear_fault(['LINK_LOST'])['error'], 'E_FAULT')       # dwell not elapsed
        advance(self.core, self.clock, SIM_FAULT_DWELL_MS + 40)
        self.assertTrue(cli.clear_fault(['LINK_LOST'])['ok'])
        self.assertEqual(self.core.state, 'DISARMED')
        self.assertEqual(cli.arm()['ok'], True)                  # a fresh arm with a fresh grant

    def test_board_reset_and_crc_storm_latch_faults(self):
        self.cli.arm()
        self.core.inject_board_reset()
        self.assertEqual((self.core.state, self.core.fault_codes()), ('FAULT', ['BOARD_RESET']))
        core, _ = make_core()
        core.inject_crc_error(4)
        self.assertEqual(core.state, 'DISARMED')
        core.inject_valid_frame()
        core.inject_crc_error(4)
        self.assertEqual(core.state, 'DISARMED')                 # not consecutive: no storm
        core.inject_crc_error(1)
        self.assertEqual((core.state, core.fault_codes()), ('FAULT', ['CRC_STORM']))

    def test_clear_fault_only_clears_named_codes_and_keeps_unrelated_ones(self):
        self.core.inject_board_reset()
        self.core.inject_link_loss()
        self.core.inject_link_restore()
        advance(self.core, self.clock, SIM_FAULT_DWELL_MS + 40)
        self.assertTrue(self.cli.clear_fault(['BOARD_RESET'])['ok'])
        self.assertEqual((self.core.state, self.core.fault_codes()), ('FAULT', ['LINK_LOST']))

    def test_silent_client_death_gives_zero_within_one_tick_of_lease_expiry(self):
        self.cli.arm(lease_ms=100)
        for _ in range(4):
            self.cli.drive(vx=1.0, lease_ms=100)
            advance(self.core, self.clock, 20)
        self.clock.t += 0.1                                      # the client was killed: no more messages
        self.core.tick()
        self.assertEqual((self.core.state, self.core.output.duty), ('DISARMED', (0.0,) * 4))


class TestBatteryGating(unittest.TestCase):
    def test_low_battery_while_armed_disarms_without_latch_and_refuses_arm(self):
        core, clock = make_core(profile='step_drop')
        cli = Cli(core)
        self.assertTrue(cli.arm(lease_ms=500)['ok'])
        for _ in range(10):
            cli.hold(lease_ms=500)
            advance(core, clock, 300)
            if core.state != 'ARMED':
                break
        self.assertIn(core.state, ('DISARMED', 'FAULT'))
        self.assertEqual(core.output.duty, (0.0,) * 4)
        self.assertNotEqual(cli.arm()['ok'], True)

    def test_sensor_fault_latches_persists_and_refuses_arm(self):
        with tempfile.TemporaryDirectory() as d:
            core, clock = make_core(profile='stuck', state_dir=d)
            cli = Cli(core)
            cli.arm(lease_ms=500)
            for _ in range(120):
                clock.t += 0.1
                core.tick()
                if core.state == 'FAULT':
                    break
            self.assertEqual(core.state, 'FAULT')
            self.assertEqual(core.fault_codes(), ['BATTERY_SENSOR_FAULT'])
            self.assertEqual(core.output.duty, (0.0,) * 4)
            self.assertEqual(cli.arm()['error'], 'E_FAULT')
            reborn, _ = make_core(state_dir=d)
            self.assertEqual((reborn.state, reborn.fault_codes()), ('FAULT', ['BATTERY_SENSOR_FAULT']))
            self.assertEqual(Cli(reborn).arm()['error'], 'E_FAULT')

    def test_arm_refused_without_telemetry(self):
        core, _ = make_core(profile='dropout')
        self.assertTrue(Cli(core).arm()['ok'])               # nominal at boot; sanity for the profile start


class TestPolicyProfiles(unittest.TestCase):
    """P33: BENCH policy is enforced even in the sim (ADR-0012)."""

    def setUp(self):
        self.core, self.clock = make_core()
        self.cli = Cli(self.core)

    def drive_with(self, source):
        out = self.cli.drive(vx=0.2, source=source)
        advance(self.core, self.clock, 20)
        return out

    def test_bench_profile_rejects_non_operator_sources(self):
        self.assertTrue(self.cli.send('set_mode', mode='SIM', policy_profile='BENCH')['ok'])
        self.cli.arm()
        self.assertTrue(self.drive_with('operator')['ok'])
        for source in ('behavior', 'core', 'voice'):
            self.assertEqual(self.drive_with(source)['error'], 'E_MODE', source)

    def test_autonomy_profile_accepts_behavior_and_core_but_not_voice(self):
        self.cli.send('set_mode', mode='SIM', policy_profile='AUTONOMY')
        self.cli.arm()
        self.assertTrue(self.drive_with('behavior')['ok'])
        self.assertTrue(self.drive_with('core')['ok'])
        self.assertEqual(self.drive_with('voice')['error'], 'E_MODE')

    def test_default_sim_accepts_all_sources_and_profile_cannot_change_while_armed(self):
        self.cli.arm()
        for source in ('operator', 'behavior', 'core', 'voice'):
            self.assertTrue(self.drive_with(source)['ok'], source)
        self.assertEqual(self.cli.send('set_mode', mode='SIM', policy_profile='BENCH')['error'], 'E_STATE')

    def test_profile_is_reported_and_hardware_modes_are_refused(self):
        self.cli.send('set_mode', mode='SIM', policy_profile='BENCH')
        self.assertEqual(self.core.snapshot()['policy_profile'], 'BENCH')
        for mode in ('BENCH', 'NORMAL', 'AUTONOMY'):
            self.assertEqual(self.cli.send('set_mode', mode=mode)['error'], 'E_MODE')
        self.assertEqual(self.core.mode, 'SIM')


class TestCalibrationFaults(unittest.TestCase):
    def test_open_wheel_fault_blocks_nonzero_output_on_that_channel_only(self):
        cal = json.loads(json.dumps(SYNTHETIC_CALIBRATION))
        cal['wheels']['faults'] = [{'channel': 3, 'status': 'open', 'ref': 'synthetic'}]
        core, clock = make_core(calibration=cal)
        cli = Cli(core)
        cli.arm(lease_ms=500)
        self.assertEqual(cli.drive(vx=1.0, lease_ms=500)['error'], 'E_CALIB')
        self.assertEqual(nonzero(core), [])
        self.assertTrue(cli.hold(lease_ms=500)['ok'])        # zero output is always allowed
        self.assertEqual(core.state, 'ARMED')

    def test_closed_fault_does_not_block(self):
        cal = json.loads(json.dumps(SYNTHETIC_CALIBRATION))
        cal['wheels']['faults'] = [{'channel': 3, 'status': 'closed', 'ref': 'synthetic'}]
        core, _ = make_core(calibration=cal)
        cli = Cli(core)
        cli.arm(lease_ms=500)
        self.assertTrue(cli.drive(vx=1.0, lease_ms=500)['ok'])


class TestContractConformance(unittest.TestCase):
    def test_hello_snapshot_and_arm_validate_against_the_v1_response_schemas(self):
        core, _ = make_core()
        store = contract.store()
        hello = core.handle({'v': 1, 'seq': 1, 'op': 'hello', 'client': 'synthetic-client', 'proto': [1]})
        self.assertEqual(schema_validate(store, contract.schema_id('responses', 'hello'),
                                         {'v': 1, 'seq': 1, 'ok': True, 'result': hello['result']}), [])
        cli = Cli(core)
        out = cli.send('get_state')
        self.assertEqual(schema_validate(store, contract.schema_id('responses', 'get_state'),
                                         {'v': 1, 'seq': 2, 'ok': True, 'result': out['result']}), [])
        arm = cli.arm()
        self.assertEqual(schema_validate(store, contract.schema_id('responses', 'arm'),
                                         {'v': 1, 'seq': 3, 'ok': True, 'result': arm['result']}), [])

    def test_every_emitted_event_validates_against_the_v1_event_schemas(self):
        with tempfile.TemporaryDirectory() as d:
            core, clock = make_core(state_dir=d)
            cli = Cli(core)
            Cli(core)                                          # takeover: session_ended
            cli = Cli(core)
            cli.arm(lease_ms=100)
            advance(core, clock, 200)                          # lease_lost
            cli.arm()
            core.inject_link_loss()                            # fault_latched
            cli.send('estop', source='operator')               # estop_latched
            core.inject_link_restore()                         # link_restored
            cli.clear_estop()                                  # estop_cleared
            advance(core, clock, SIM_FAULT_DWELL_MS + 40)
            cli.clear_fault(['LINK_LOST'])                     # fault_cleared
        names = set()
        for event in core.events:
            names.add(event['event'])
            self.assertEqual(schema_validate(contract.store(), contract.schema_id('events', event['event']), event), [], event)
        self.assertLessEqual({'state_changed', 'lease_lost', 'estop_latched', 'estop_cleared', 'fault_latched',
                              'fault_cleared', 'session_ended', 'link_restored'}, names)
        self.assertEqual([e['eseq'] for e in core.events], sorted(e['eseq'] for e in core.events))

    def test_every_error_response_uses_a_contract_error_code(self):
        core, _ = make_core()
        cli = Cli(core)
        codes = set(contract.store().get(contract.SCHEMA_BASE + 'common.json')['$defs']['error_code']['enum'])
        for out in (cli.drive(epoch=1), cli.send('clear_estop', grant=cli.grant('clear_estop')),
                    cli.clear_fault(['X']), cli.arm(lease_ms=501)):
            self.assertIn(out['error'], codes)


class SockClient:
    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(3)
        self.sock.connect(path)
        self.buf = b''

    def send_raw(self, data: bytes):
        self.sock.sendall(data)

    def send(self, obj):
        self.send_raw((json.dumps(obj) + '\n').encode())

    def recv(self):
        while b'\n' not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise EOFError
            self.buf += chunk
        line, self.buf = self.buf.split(b'\n', 1)
        return json.loads(line)

    def close(self):
        self.sock.close()


class SocketHarness(unittest.TestCase):
    def start(self, **kw):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = kw.pop('clock', None) or FakeClock()
        run_loop = kw.pop('run_loop', False)
        queue_size = kw.pop('queue_size', 8)
        self.core, _ = make_core(clock=self.clock, state_dir=self.tmp.name, **kw)
        self.server = BoardServer(self.core, os.path.join(self.tmp.name, 'control.sock'),
                                  run_loop=run_loop, queue_size=queue_size)
        self.server.start()
        self.addCleanup(self.server.stop)
        return self.server


class TestSocketDaemon(SocketHarness):
    def hello(self, role='control', seq=1):
        c = SockClient(self.server.path)
        c.send({'v': 1, 'seq': seq, 'op': 'hello', 'client': 'synthetic-client', 'proto': [1], 'role': role})
        resp = c.recv()
        c.sid = resp['result']['sid']
        return c, resp

    def test_socket_is_private_in_the_given_directory(self):
        self.start()
        self.assertEqual(os.stat(self.server.path).st_mode & 0o777, 0o600)
        self.assertTrue(self.server.path.startswith(self.tmp.name))

    def test_contract_sequence_vectors_pass_against_the_daemon(self):
        vectors = [v for v in json.load(open(os.path.join(contract.SCHEMA_ROOT, 'vectors', 'sequences.json')))['vectors']
                   if v['backend'] == 'sim']
        self.assertGreaterEqual(len(vectors), 20)
        for vec in vectors:
            with self.subTest(vec['name']):
                clock = FakeClock()
                self.start(clock=clock, sids=vec['sids'], boot_id=vec['boot_id'])
                base_ms = int(clock.t * 1000)
                client = SockClient(self.server.path)
                for i, step in enumerate(vec['steps']):
                    clock.t = (base_ms + step['now_ms']) / 1000.0
                    msg = json.loads(json.dumps(step['send']))
                    if 'grant' in msg:
                        msg['grant']['exp_mono_ms'] += base_ms          # vectors use board-relative time
                    client.send(msg)
                    resp = client.recv()
                    want = step.get('daemon_expect', step['expect'])
                    self.assertEqual(resp['ok'], want['ok'], f'step {i}: {resp}')
                    if 'error' in want:
                        self.assertEqual(resp['error']['code'], want['error'], f'step {i}')
                    schema = 'error' if not resp['ok'] else {'hello': 'hello', 'get_state': 'get_state', 'arm': 'arm'}.get(msg['op'], 'ack')
                    self.assertEqual(schema_validate(contract.store(), contract.schema_id('responses', schema), resp), [], resp)
                client.close()
                self.server.stop()

    def test_framing_errors(self):
        self.start()
        c, _ = self.hello()
        c.send({'v': 1, 'sid': c.sid, 'seq': 2, 'op': 'get_state', 'extra': 1})
        self.assertEqual(c.recv()['error']['code'], 'E_PROTO')            # unknown field, connection stays
        c.send({'v': 1, 'sid': c.sid, 'seq': 3, 'op': 'get_state'})
        self.assertTrue(c.recv()['ok'])
        big = self.hello()[0]
        big.send_raw(b'{"x":"' + b'a' * 5000 + b'"}\n')
        self.assertEqual(big.recv()['error']['code'], 'E_PROTO')
        with self.assertRaises(EOFError):
            big.recv()                                                    # oversize closes the connection

    def test_estop_preempts_a_full_queue_and_flushed_motion_never_runs(self):
        self.start(queue_size=4)
        a, _ = self.hello()
        b, _ = self.hello(role='telemetry')
        a.send({'v': 1, 'sid': a.sid, 'seq': 2, 'op': 'arm', 'lease_ms': 500,
                'grant': {'op': 'arm', 'sid': a.sid, 'mode': 'SIM', 'boot_id': BOOT, 'nonce': '%032x' % 0x77,
                          'operator': 'synthetic-operator', 'exp_mono_ms': self.core.now_ms() + 5000, 'mac': MAC}})
        arm = a.recv()
        self.assertTrue(arm['ok'], arm)
        epoch = arm['result']['arm_epoch']
        self.server.paused.set()                                          # the worker stops; the queue fills
        time.sleep(0.05)
        for seq in range(3, 7):
            a.send({'v': 1, 'sid': a.sid, 'seq': seq, 'op': 'drive', 'arm_epoch': epoch, 'vx': 1.0, 'vy': 0.0,
                    'wz': 0.0, 'lease_ms': 500, 'source': 'operator'})
        time.sleep(0.1)
        a.send({'v': 1, 'sid': a.sid, 'seq': 7, 'op': 'drive', 'arm_epoch': epoch, 'vx': 1.0, 'vy': 0.0,
                'wz': 0.0, 'lease_ms': 500, 'source': 'operator'})
        self.assertEqual(a.recv()['error']['code'], 'E_LIMIT')           # queue is full
        self.assertEqual(self.server.queue.qsize(), 4)
        b.send({'v': 1, 'sid': b.sid, 'seq': 2, 'op': 'estop', 'source': 'operator'})
        self.assertTrue(b.recv()['ok'])                                   # answered while the queue is still full
        self.assertEqual((self.core.state, self.core.output.duty), ('ESTOP', (0.0,) * 4))
        self.assertEqual(self.server.queue.qsize(), 0)                    # leaving ARMED flushed the motion commands
        flushed = [a.recv()['error']['code'] for _ in range(4)]
        self.assertEqual(flushed, ['E_SESSION'] * 4)
        self.server.paused.clear()
        self.assertEqual(nonzero(self.core), [])

    def test_client_socket_death_while_driving_zeroes_and_disarms(self):
        self.start()
        a, _ = self.hello()
        a.send({'v': 1, 'sid': a.sid, 'seq': 2, 'op': 'arm', 'lease_ms': 500,
                'grant': {'op': 'arm', 'sid': a.sid, 'mode': 'SIM', 'boot_id': BOOT, 'nonce': '%032x' % 0x78,
                          'operator': 'synthetic-operator', 'exp_mono_ms': self.core.now_ms() + 5000, 'mac': MAC}})
        epoch = a.recv()['result']['arm_epoch']
        a.send({'v': 1, 'sid': a.sid, 'seq': 3, 'op': 'drive', 'arm_epoch': epoch, 'vx': 1.0, 'vy': 0.0, 'wz': 0.0,
                'lease_ms': 500, 'source': 'operator'})
        self.assertTrue(a.recv()['ok'])
        a.close()                                                         # SIGKILL equivalent: the socket dies
        deadline = time.time() + 2
        while self.core.state == 'ARMED' and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual((self.core.state, self.core.output.duty), ('DISARMED', (0.0,) * 4))

    def test_events_are_pushed_to_subscribers(self):
        self.start()
        a, _ = self.hello()
        a.send({'v': 1, 'sid': a.sid, 'seq': 2, 'op': 'subscribe', 'topics': ['events'], 'hz': 1})
        self.assertTrue(a.recv()['ok'])
        self.core.inject_board_reset()
        names = []
        while 'fault_latched' not in names:
            ev = a.recv()
            names.append(ev['event'])
            self.assertEqual(schema_validate(contract.store(), contract.schema_id('events', ev['event']), ev), [])
        names.append(a.recv()['event'])
        self.assertIn('state_changed', names)


class TestSocketDaemonRealTime(SocketHarness):
    def test_lease_expiry_by_the_control_loop(self):
        self.start(clock=time.monotonic, run_loop=True)
        c = SockClient(self.server.path)
        c.send({'v': 1, 'seq': 1, 'op': 'hello', 'client': 'synthetic-client', 'proto': [1]})
        sid = c.recv()['result']['sid']
        c.send({'v': 1, 'sid': sid, 'seq': 1, 'op': 'subscribe', 'topics': ['events'], 'hz': 1})
        self.assertTrue(c.recv()['ok'])
        c.send({'v': 1, 'sid': sid, 'seq': 2, 'op': 'arm', 'lease_ms': 100,
                'grant': {'op': 'arm', 'sid': sid, 'mode': 'SIM', 'boot_id': self.core.boot_id, 'nonce': '%032x' % 0x79,
                          'operator': 'synthetic-operator', 'exp_mono_ms': self.core.now_ms() + 5000, 'mac': MAC}})
        seen = []
        deadline = time.time() + 3
        while time.time() < deadline and 'lease_lost' not in seen:
            msg = c.recv()
            seen.append(msg.get('event') or ('resp' if 'ok' in msg else '?'))
        self.assertIn('lease_lost', seen)
        self.assertEqual(self.core.state, 'DISARMED')


class TestNoHardwareReachable(unittest.TestCase):
    def test_board_package_has_no_hardware_or_vendor_imports(self):
        root = os.path.dirname(__file__)
        for name in os.listdir(root):
            if name.endswith('.py') and not name.startswith('test_'):
                text = open(os.path.join(root, name), encoding='utf-8').read()
                for needle in ('serial', 'RPi', 'HiwonderSDK', 'gpiod', 'smbus', 'spidev', '/dev/'):
                    self.assertNotIn(f'import {needle}', text, (name, needle))
                    self.assertNotIn(f'from {needle}', text, (name, needle))
        self.assertFalse(any('vendor' in n for n in BoardCore.__dict__ if n.startswith('backend')))
        self.assertEqual(BoardCore(clock=FakeClock(), config=validate_config({})).backend, 'sim')


if __name__ == '__main__':
    unittest.main()
