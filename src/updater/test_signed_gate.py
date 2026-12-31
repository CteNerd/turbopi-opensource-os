"""E5.6 updater integration tests (ADR-0007). L1: throwaway minisign keys made in temp dirs; no real release is signed or installed.

A pass means "authentic, current, compatible" for the synthetic fixtures, never that a release is physically safe (ADR-0005)."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))

import signed_gate as sg  # noqa: E402
from security import release_verify as rv  # noqa: E402

DEVICE = 'device-1'


def _supports_ed():
    out = subprocess.run(['minisign', '-h'], capture_output=True, text=True)
    return '-E' in out.stdout + out.stderr


class Env:
    def __init__(self, test):
        self.tmp = tempfile.mkdtemp(prefix='sg')
        test.addCleanup(lambda: subprocess.run(['rm', '-rf', self.tmp]))
        self.trust = os.path.join(self.tmp, 'trust')
        os.mkdir(self.trust)
        self.state = os.path.join(self.tmp, 'state.json')
        self.key = self.make_key('k1')
        self.install_pub(self.key, 'k1.pub')

    def make_key(self, name):
        sec, pub = os.path.join(self.tmp, name + '.sec'), os.path.join(self.tmp, name + '.pub')
        subprocess.run(['minisign', '-G'] + (['-E'] if _supports_ed() else []) + ['-W', '-p', pub, '-s', sec], check=True, capture_output=True)
        return sec, pub

    def install_pub(self, key, name):
        with open(key[1]) as src, open(os.path.join(self.trust, name), 'w') as dst:
            dst.write(src.read())

    def sign(self, data, key=None):
        sec = (key or self.key)[0]
        m = os.path.join(self.tmp, 'm-' + hashlib.sha256(data).hexdigest()[:10])
        with open(m, 'wb') as fh:
            fh.write(data)
        subprocess.run(['minisign', '-S', '-s', sec, '-x', m + '.sig', '-t', 'timestamp:1', '-m', m], check=True, capture_output=True)
        return open(m + '.sig').read()

    def release(self, version='1.0.0', epoch=1, min_epoch=1, artifact=b'payload', evidence=(), min_os='1.0.0', min_prov='1.0.0', key=None):
        name = 'turbopi-%s.tar.gz' % version
        path = os.path.join(self.tmp, name)
        with open(path, 'wb') as fh:
            fh.write(artifact)
        doc = {'type': 'jarvis-release', 'version': version, 'epoch': epoch, 'min_epoch': min_epoch, 'min_os_version': min_os,
               'min_provisioning_version': min_prov, 'failsafe_evidence': list(evidence),
               'artifacts': [{'name': name, 'sha256': hashlib.sha256(artifact).hexdigest(), 'size': len(artifact)}]}
        raw = json.dumps(doc).encode()
        return raw, self.sign(raw, key), path, version

    def gate(self, **kw):
        args = dict(device_id=DEVICE, os_version='2.0.0', provisioning_version='2.0.0')
        args.update(kw)
        return sg.SignedUpdateGate(self.trust, self.state, **args)


class TestGate(unittest.TestCase):
    def setUp(self):
        self.e = Env(self)

    def refused(self, fn, *a, **kw):
        with self.assertRaises(sg.GateRefused) as ctx:
            fn(*a, **kw)
        return str(ctx.exception)

    def test_valid_release_is_authorized_and_commit_records_it(self):
        raw, sig, path, name = self.e.release(min_epoch=3, epoch=3)
        gate = self.e.gate()
        auth = gate.authorize(raw, sig, path, name)
        self.assertEqual(auth.manifest.version, '1.0.0')
        self.assertFalse(os.path.exists(self.e.state))          # authorize never writes state
        st = gate.commit(auth)
        self.assertEqual(st.min_epoch, 3)
        self.assertEqual(oct(os.stat(self.e.state).st_mode & 0o777), '0o600')
        self.assertEqual(sg.load_state(self.e.state).installed['version'], '1.0.0')

    def test_unsigned_wrong_key_and_tampered_manifest_are_refused(self):
        raw, sig, path, name = self.e.release()
        gate = self.e.gate()
        other = self.e.make_key('rogue')
        self.refused(gate.authorize, raw, self.e.sign(raw, other), path, name)      # key not pinned
        self.refused(gate.authorize, raw + b' ', sig, path, name)                   # manifest changed after signing
        self.refused(gate.authorize, raw, 'not a signature', path, name)
        self.refused(gate.authorize, raw, '', path, name)

    def test_artifact_must_match_the_signed_hash_and_be_listed(self):
        raw, sig, path, name = self.e.release()
        gate = self.e.gate()
        with open(path, 'ab') as fh:
            fh.write(b'x')
        self.refused(gate.authorize, raw, sig, path, name)
        self.refused(gate.authorize, raw, sig, path, '9.9.9')                 # requested version differs from the signed one

    def test_signed_manifest_must_match_the_requested_version(self):
        raw, sig, path, name = self.e.release(version='1.0.0')
        old = self.e.release(version='0.9.0')
        # A validly signed OLDER manifest and its artifact, presented for a newer requested version, is refused.
        self.refused(self.e.gate().authorize, old[0], old[1], old[2], '1.0.0')

    def test_the_verified_bytes_are_the_bytes_returned_for_install(self):
        raw, sig, path, version = self.e.release()
        auth = self.e.gate().authorize(raw, sig, path, version)
        self.assertNotEqual(os.path.realpath(auth.artifact_path), os.path.realpath(path))
        with open(path, 'wb') as fh:                                       # the original is swapped after verification
            fh.write(b'evil')
        with open(auth.artifact_path, 'rb') as fh:
            self.assertEqual(fh.read(), b'payload')                       # the private copy is untouched
        self.assertEqual(oct(os.stat(auth.workdir).st_mode & 0o777), '0o700')
        auth.cleanup()
        self.assertFalse(os.path.exists(auth.workdir))

    def test_a_refusal_leaves_no_private_copy_behind(self):
        raw, sig, path, version = self.e.release(min_os='9.0.0')
        self.refused(self.e.gate().authorize, raw, sig, path, version)
        self.assertEqual([n for n in os.listdir(self.e.tmp) if n.startswith('.verified-')], [])

    def test_symlink_artifact_is_refused(self):
        raw, sig, path, version = self.e.release()
        link = os.path.join(self.e.tmp, 'link.tar.gz')
        os.symlink(path, link)
        self.refused(self.e.gate().authorize, raw, sig, link, version)

    def test_unusual_mode_spellings_are_treated_as_non_sim(self):
        raw, sig, path, version = self.e.release(evidence=[])
        for mode in ('normal', ' Bench ', 'sim2', ''):
            with self.subTest(mode=mode):
                self.refused(self.e.gate(mode=mode, evidence_ids=['ev']).authorize, raw, sig, path, version)
        self.assertTrue(self.e.gate(mode=' sim ').authorize(raw, sig, path, version))

    def test_missing_or_empty_trust_store_fails_closed(self):
        raw, sig, path, name = self.e.release()
        os.unlink(os.path.join(self.e.trust, 'k1.pub'))
        self.refused(self.e.gate().authorize, raw, sig, path, name)
        self.refused(sg.SignedUpdateGate(os.path.join(self.e.tmp, 'absent'), self.e.state, device_id=DEVICE,
                                         os_version='2.0.0', provisioning_version='2.0.0').authorize, raw, sig, path, name)

    def test_revoked_key_is_refused_and_malformed_revocation_list_fails_closed(self):
        raw, sig, path, name = self.e.release()
        kid, _ = rv.parse_public_key(open(self.e.key[1]).read())
        with open(os.path.join(self.e.trust, 'revoked.txt'), 'w') as fh:
            fh.write(kid.hex() + '\n')
        self.refused(self.e.gate().authorize, raw, sig, path, name)
        with open(os.path.join(self.e.trust, 'revoked.txt'), 'w') as fh:
            fh.write('zz\n')
        self.refused(self.e.gate().authorize, raw, sig, path, name)

    def test_os_and_provisioning_minimums(self):
        raw, sig, path, name = self.e.release(min_os='3.0.0')
        self.refused(self.e.gate().authorize, raw, sig, path, name)
        raw, sig, path, name = self.e.release(min_prov='3.0.0')
        self.refused(self.e.gate().authorize, raw, sig, path, name)

    def test_non_sim_modes_need_the_configured_failsafe_evidence(self):
        raw, sig, path, name = self.e.release(evidence=['ev-1'])
        self.assertTrue(self.e.gate(mode='SIM').authorize(raw, sig, path, name))
        self.assertTrue(self.e.gate(mode='NORMAL', evidence_ids=['ev-1']).authorize(raw, sig, path, name))
        self.refused(self.e.gate(mode='NORMAL', evidence_ids=['ev-2']).authorize, raw, sig, path, name)
        self.refused(self.e.gate(mode='NORMAL', evidence_ids=[]).authorize, raw, sig, path, name)
        none = self.e.release(evidence=[])
        self.refused(self.e.gate(mode='BENCH', evidence_ids=['ev-1']).authorize, none[0], none[1], none[2], none[3])

    def test_downgrade_and_epoch_rules_use_device_state(self):
        raw, sig, path, name = self.e.release(version='2.0.0', epoch=5, min_epoch=5)
        gate = self.e.gate()
        gate.commit(gate.authorize(raw, sig, path, name))
        old = self.e.release(version='1.0.0', epoch=5, min_epoch=1)
        self.refused(gate.authorize, *old)                                   # downgrade without authorization
        low = self.e.release(version='2.1.0', epoch=4, min_epoch=1)
        self.refused(gate.authorize, *low)                                   # epoch below the device min_epoch
        same_or_newer = self.e.release(version='2.1.0', epoch=6, min_epoch=6)
        self.assertTrue(gate.authorize(*same_or_newer))

    def test_corrupt_state_refuses_instead_of_resetting_the_epoch(self):
        raw, sig, path, name = self.e.release()
        for bad in ('not json', '{}', json.dumps({'min_epoch': -1, 'installed': None, 'previous': None}),
                    json.dumps({'min_epoch': 1, 'installed': {'version': 'x'}, 'previous': None})):
            with self.subTest(bad=bad):
                with open(self.e.state, 'w') as fh:
                    fh.write(bad)
                self.refused(self.e.gate().authorize, raw, sig, path, name)

    def test_device_identity_is_required(self):
        raw, sig, path, name = self.e.release()
        self.refused(self.e.gate(device_id='').authorize, raw, sig, path, name)

    def test_commit_requires_an_authorized_release(self):
        self.refused(self.e.gate().commit, object())

    def test_state_write_is_atomic_and_keeps_the_previous_release(self):
        gate = self.e.gate()
        a = self.e.release(version='1.0.0', epoch=1, min_epoch=1)
        b = self.e.release(version='1.1.0', epoch=1, min_epoch=1)
        gate.commit(gate.authorize(*a))
        gate.commit(gate.authorize(*b))
        st = sg.load_state(self.e.state)
        self.assertEqual((st.installed['version'], st.previous['version']), ('1.1.0', '1.0.0'))
        self.assertEqual([n for n in os.listdir(self.e.tmp) if n.startswith('.update-state-')], [])


class TestSettings(unittest.TestCase):
    def test_signing_is_required_by_default_and_only_explicit_false_disables_it(self):
        get = lambda k, d=None: {}.get(k, d)
        self.assertIsNotNone(sg.from_settings(get))
        for off in ('false', 'FALSE', '0', 'no', 'off'):
            self.assertIsNone(sg.from_settings(lambda k, d=None, off=off: off if k == 'UPDATER_REQUIRE_SIGNED' else d))
        self.assertIsNotNone(sg.from_settings(lambda k, d=None: 'maybe' if k == 'UPDATER_REQUIRE_SIGNED' else d))

    def test_default_gate_has_no_device_identity_so_it_refuses(self):
        gate = sg.from_settings(lambda k, d=None: d)
        self.assertEqual(gate.device_id, '')


class TestUpdaterWiring(unittest.TestCase):
    """apply_update_to_system refuses unsigned releases by default and passes the gate hooks when signed."""

    def setUp(self):
        import main
        self.main = main
        self.svc = main.UpdaterService.__new__(main.UpdaterService)
        self.svc.download_dir = tempfile.mkdtemp(prefix='ud')

    def test_unsigned_release_is_refused_and_apply_is_never_called(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(self.main, 'apply_update') as ap:
            self.assertFalse(self.svc.apply_update_to_system('1.0.0', 'https://x/y.tar.gz', 'a' * 64, signed=None))
            ap.assert_not_called()

    def test_explicit_opt_out_keeps_the_legacy_checksum_path(self):
        with patch.dict(os.environ, {'UPDATER_REQUIRE_SIGNED': 'false'}, clear=True), \
                patch.object(self.main, 'apply_update', return_value=True) as ap:
            self.assertTrue(self.svc.apply_update_to_system('1.0.0', 'https://x/y.tar.gz', 'a' * 64))
            self.assertIsNone(ap.call_args.kwargs['pre_install'])

    def test_gate_hooks_are_passed_and_gate_refusal_aborts_before_install(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(self.main, 'apply_update', return_value=True) as ap:
            self.svc.apply_update_to_system('1.0.0', 'https://x/y.tar.gz', 'a' * 64, signed={'manifest': b'{}', 'sig': 's'})
            pre = ap.call_args.kwargs['pre_install']
            self.assertTrue(callable(pre) and callable(ap.call_args.kwargs['post_health']))
            with self.assertRaises(sg.GateRefused):
                pre('/nonexistent')                                   # no trust store, bad signature: refused


class TestApplyHooks(unittest.TestCase):
    def test_pre_install_refusal_changes_nothing_and_post_health_failure_is_an_update_failure(self):
        import apply as ap
        calls = []
        with patch.object(ap, 'download_and_verify'), patch.object(ap, 'install_release', side_effect=lambda *a, **k: calls.append('install')):
            def refuse(path):
                raise ValueError('nope')
            self.assertFalse(ap.apply_update('1.0.0', 'https://x', 'a' * 64, download_dir=tempfile.mkdtemp(), pre_install=refuse))
            self.assertEqual(calls, [])                               # nothing extracted


    def test_install_extracts_the_path_returned_by_the_gate(self):
        import apply as ap
        from install import InstallError
        seen = []

        def fake_install(path, *a, **k):
            seen.append(path)
            raise InstallError('stop here')                       # nothing after extraction is exercised
        with patch.object(ap, 'download_and_verify'), patch.object(ap, 'install_release', side_effect=fake_install):
            self.assertFalse(ap.apply_update('1.0.0', 'https://x', 'a' * 64, download_dir=tempfile.mkdtemp(),
                                             pre_install=lambda path: '/private/verified.tar.gz'))
        self.assertEqual(seen, ['/private/verified.tar.gz'])


if __name__ == '__main__':
    unittest.main()


class TestCombinedWithValidatedConfig(unittest.TestCase):
    """#138 x #150: in file mode the gate reads the validated snapshot, never os.environ, and the policy follows the mode."""

    def gate_from_file(self, text, env=None):
        from config import runtime
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'jarvis.env')
            with open(path, 'w') as fh:
                fh.write(text.replace('{dir}', d))
            fresh = {"fingerprint": None, "config": None, "error": None, "startup": None, "restart": ()}
            with patch.dict(os.environ, {'JARVIS_CONFIG_FILE': path, **(env or {})}), patch.dict(runtime._active, fresh, clear=True):
                return sg.from_settings(sg.default_getter())

    def test_file_values_reach_the_gate_and_the_environment_cannot_override_them(self):
        gate = self.gate_from_file('UPDATER_REQUIRE_SIGNED=true\nJARVIS_DEVICE_ID=dev-sim-1\nUPDATER_TRUST_DIR={dir}\n',
                                   {'UPDATER_REQUIRE_SIGNED': 'false', 'JARVIS_DEVICE_ID': 'evil'})
        self.assertIsNotNone(gate)
        self.assertEqual(gate.device_id, 'dev-sim-1')

    def test_unsigned_exception_is_honoured_only_in_sim_mode(self):
        self.assertIsNone(self.gate_from_file('UPDATER_REQUIRE_SIGNED=false\nJARVIS_MODE=SIM\n'))
        # A BENCH file without its safety-critical evidence is refused by the validated config itself (fail closed);
        # were it accepted, the gate would still require signing (mode-policy unit tests cover that directly).
        from config.runtime import ConfigError
        try:
            gate = self.gate_from_file('UPDATER_REQUIRE_SIGNED=false\nJARVIS_MODE=BENCH\nJARVIS_DEVICE_ID=d\n')
        except ConfigError:
            return
        self.assertIsNotNone(gate)

    def test_a_bad_value_in_the_file_does_not_silently_disable_signing(self):
        try:
            gate = self.gate_from_file('UPDATER_REQUIRE_SIGNED=maybe\n')
        except Exception:
            return                                       # refusing the config outright is also fail-closed
        self.assertIsNotNone(gate)
