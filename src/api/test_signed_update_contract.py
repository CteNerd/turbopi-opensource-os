"""E5.6 API-to-updater contract: the manual update flow carries the release's signed metadata, or is refused clearly.

L1 only: fixtures, no network, no release, no deployment."""
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(__file__))
sys.path.append(os.path.join(os.path.dirname(__file__), '..', 'updater'))

import importlib.util  # noqa: E402

import main as api  # noqa: E402
import signed_gate  # noqa: E402


class _Shim:
    pass


def _load_updater():
    """Load src/updater/main.py under another name: both services have a module called ``main``."""
    spec = importlib.util.spec_from_file_location('updater_service_main', os.path.join(os.path.dirname(__file__), '..', 'updater', 'main.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


updater_main_shim = _Shim()
updater_main_shim.updater = _load_updater()
updater_main_shim.signed_gate = signed_gate
sys.modules['updater_main_shim'] = updater_main_shim

TARBALL = 'https://example.invalid/r/turbopi-1.2.3.tar.gz'
MANIFEST = 'https://example.invalid/r/manifest.json'
SIG = 'https://example.invalid/r/manifest.json.minisig'


def release_json(signed=True):
    assets = [{'name': 'turbopi-1.2.3.tar.gz', 'browser_download_url': TARBALL}]
    if signed:
        assets += [{'name': 'manifest.json', 'browser_download_url': MANIFEST},
                   {'name': 'manifest.json.minisig', 'browser_download_url': SIG}]
    return {'tag_name': 'v1.2.3', 'assets': assets, 'body': 'sha256: ' + 'a' * 64}


class TestContract(unittest.TestCase):
    def fetch(self, signed):
        with patch('urllib.request.urlopen') as urlopen:
            resp = MagicMock()
            resp.read.return_value = json.dumps(release_json(signed)).encode()
            urlopen.return_value.__enter__.return_value = resp
            return api.fetch_latest_stable_release()

    def test_release_fetch_carries_manifest_and_signature_urls(self):
        r = self.fetch(True)
        self.assertEqual((r['manifest_url'], r['sig_url']), (MANIFEST, SIG))

    def test_unsigned_release_has_no_signed_metadata(self):
        r = self.fetch(False)
        self.assertIsNone(r['manifest_url'])
        self.assertIsNone(r['sig_url'])

    def test_trigger_file_carries_signed_metadata_to_the_updater(self):
        import updater_main_shim as shim
        with tempfile.TemporaryDirectory() as d, patch.object(api, '_cfg', side_effect=lambda k: d if k == 'TRIGGER_DIR' else None):
            api.trigger_system_update('1.2.3', TARBALL, 'a' * 64, MANIFEST, SIG)
            with open(os.path.join(d, 'update-trigger.json')) as fh:
                trigger = json.load(fh)
        self.assertEqual((trigger['manifest_url'], trigger['sig_url']), (MANIFEST, SIG))
        seen = []
        with patch.object(shim.updater, '_fetch_small_https', side_effect=lambda u: seen.append(u) or b'x'):
            shim.updater.fetch_signed_bundle(trigger)
        self.assertEqual(seen, [MANIFEST, SIG])                    # exactly what the API wrote is what the updater fetches

    def test_trigger_without_signed_metadata_yields_no_bundle(self):
        import updater_main_shim as shim
        self.assertIsNone(shim.updater.fetch_signed_bundle({'version': '1.2.3', 'url': TARBALL, 'checksum': 'a' * 64}))


class TestPolicyBoundary(unittest.TestCase):
    def required(self, flag, mode):
        values = {'UPDATER_REQUIRE_SIGNED': flag, 'JARVIS_MODE': mode}
        with patch.object(api, '_cfg', side_effect=values.__getitem__):
            return api._signing_required()

    def test_unsigned_is_a_sim_only_development_exception(self):
        self.assertTrue(self.required(True, 'SIM'))
        self.assertFalse(self.required(False, 'SIM'))
        for mode in ('BENCH', 'NORMAL', 'AUTONOMY', 'weird', ''):
            self.assertTrue(self.required(False, mode), mode)         # the exception is ignored outside SIM

    def test_updater_applies_the_same_policy(self):
        import updater_main_shim as shim
        sg = shim.signed_gate
        get = lambda **kw: (lambda k, d=None: kw.get(k, d))           # noqa: E731
        self.assertIsNone(sg.from_settings(get(UPDATER_REQUIRE_SIGNED='false', JARVIS_MODE='SIM')))
        self.assertIsNotNone(sg.from_settings(get(UPDATER_REQUIRE_SIGNED='false', JARVIS_MODE='BENCH', JARVIS_DEVICE_ID='d')))
        self.assertIsNotNone(sg.from_settings(get(UPDATER_REQUIRE_SIGNED='false', JARVIS_MODE='nonsense', JARVIS_DEVICE_ID='d')))


if __name__ == '__main__':
    unittest.main()
