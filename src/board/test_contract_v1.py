"""S1-5 contract tests: schemas, vectors and the P33 policy-profile rule (logic verification only)."""
import itertools
import json
import os
import unittest

from board import contract
from board.contract import ProtocolError, ReferenceChecker, decode_frame, check_request
from board.schema_check import SchemaStore, UnsupportedKeyword, validate

VECTORS = os.path.join(contract.SCHEMA_ROOT, 'vectors')


def load(name):
    with open(os.path.join(VECTORS, name), encoding='utf-8') as fh:
        return json.load(fh)


class TestSchemaFiles(unittest.TestCase):
    def test_every_schema_is_draft_2020_12_and_closed(self):
        store = contract.store()
        self.assertGreaterEqual(len(store.docs), 30)
        for uri, doc in store.docs.items():
            self.assertEqual(doc['$schema'], 'https://json-schema.org/draft/2020-12/schema', uri)
            self.assertTrue(uri.startswith(contract.SCHEMA_BASE), uri)
            if uri.endswith('common.json'):
                continue
            self.assertIs(doc.get('additionalProperties'), False, f'{uri}: unknown fields must be rejected')

    def test_every_op_and_event_has_a_schema(self):
        ids = set(contract.store().docs)
        for op in contract.REQUEST_OPS:
            self.assertIn(contract.schema_id('requests', op), ids)
        for name in contract.EVENTS:
            self.assertIn(contract.schema_id('events', name), ids)
        for name in ('hello', 'get_state', 'arm', 'ack', 'error'):
            self.assertIn(contract.schema_id('responses', name), ids)

    def test_requests_carry_envelope_and_epoch_where_required(self):
        for op in contract.REQUEST_OPS:
            doc = contract.store().get(contract.schema_id('requests', op))
            required = set(doc['required'])
            self.assertLessEqual({'v', 'seq', 'op'}, required, op)
            self.assertEqual('sid' in required, op != 'hello', op)
            self.assertEqual('arm_epoch' in required, op in ('drive', 'hold', 'head', 'stop'), op)
            self.assertEqual('grant' in required, op in contract.GRANT_OPS, op)

    def test_all_schema_refs_resolve_and_keywords_are_supported(self):
        # Walk every schema against a trivially wrong instance: forces every $ref and
        # keyword to be touched or raises UnsupportedKeyword / KeyError.
        store = contract.store()
        for uri in store.docs:
            validate(store, uri, {})

    def test_unsupported_keyword_is_never_ignored(self):
        store = SchemaStore(contract.SCHEMA_ROOT)
        store.docs['x'] = {'$id': 'x', 'patternProperties': {}}
        with self.assertRaises(UnsupportedKeyword):
            validate(store, 'x', {})

    def test_error_codes_match_interface_section_3_3(self):
        expected = {'E_STATE', 'E_MODE', 'E_LIMIT', 'E_LEASE', 'E_ESTOP', 'E_FAULT', 'E_LINK', 'E_BATT_LOW',
                    'E_BATT_STALE', 'E_BATT_FAULT', 'E_CONFIG', 'E_CALIB', 'E_PROTO', 'E_REPLAY', 'E_SESSION',
                    'E_AUTH'}
        common = contract.store().get(contract.SCHEMA_BASE + 'common.json')
        self.assertEqual(set(common['$defs']['error_code']['enum']), expected)


class TestVectors(unittest.TestCase):
    def test_request_vectors(self):
        vectors = load('requests.json')['vectors']
        for vec in vectors:
            with self.subTest(vec['name']):
                if vec['op'] is None:
                    with self.assertRaises(ProtocolError):
                        check_request(vec['message'])
                    continue
                errors = validate(contract.store(), contract.schema_id('requests', vec['op']), vec['message'])
                self.assertEqual(not errors, vec['valid'], errors)

    def test_request_vector_coverage_per_op(self):
        vectors = load('requests.json')['vectors']
        for op in contract.REQUEST_OPS:
            mine = [v for v in vectors if v['op'] == op]
            self.assertTrue(any(v['valid'] for v in mine), f'{op}: no valid vector')
            self.assertTrue(any(not v['valid'] for v in mine), f'{op}: no invalid vector')
            self.assertTrue(any('unknown field' in v['name'] for v in mine), f'{op}: no unknown-field vector')

    def test_valid_request_vectors_are_the_only_ones_checkers_accept(self):
        for vec in load('requests.json')['vectors']:
            with self.subTest(vec['name']):
                if vec['valid']:
                    check_request(vec['message'])
                else:
                    with self.assertRaises(ProtocolError) as ctx:
                        check_request(vec['message'])
                    self.assertEqual(ctx.exception.code, 'E_PROTO')

    def test_response_and_event_vectors(self):
        for fname, kind in (('responses.json', 'responses'), ('events.json', 'events')):
            vectors = load(fname)['vectors']
            for vec in vectors:
                with self.subTest(vec['name']):
                    sid = contract.schema_id(kind, vec['schema']) if vec['schema'] != 'response' \
                        else contract.SCHEMA_BASE + 'response.json'
                    errors = validate(contract.store(), sid, vec['message'])
                    self.assertEqual(not errors, vec['valid'], errors)

    def test_every_event_and_error_code_has_vectors(self):
        events = load('events.json')['vectors']
        for name in contract.EVENTS:
            mine = [v for v in events if v['schema'] == name]
            self.assertTrue(any(v['valid'] for v in mine) and any(not v['valid'] for v in mine), name)
        responses = load('responses.json')['vectors']
        for code in contract.store().get(contract.SCHEMA_BASE + 'common.json')['$defs']['error_code']['enum']:
            self.assertTrue(any(v['name'] == f'error: {code}' and v['valid'] for v in responses), code)

    def test_framing_vectors(self):
        data = load('framing.json')
        for vec in data['vectors']:
            with self.subTest(vec['name']):
                if 'pad_to_bytes' in vec:
                    fill = vec['pad_to_bytes'] - len((data['pad_prefix'] + data['pad_suffix'] + '\n').encode())
                    raw = (data['pad_prefix'] + 'a' * fill + data['pad_suffix'] + '\n').encode()
                    self.assertEqual(len(raw), vec['pad_to_bytes'])
                elif 'raw_hex' in vec:
                    raw = bytes.fromhex(vec['raw_hex'])
                else:
                    raw = vec['raw'].encode()
                if vec['expect'] == 'ok':
                    check_request(decode_frame(raw))
                elif vec['expect'] == 'E_PROTO_SCHEMA_ONLY':
                    obj = decode_frame(raw)  # framing accepts exactly 4 KiB
                    with self.assertRaises(ProtocolError):
                        check_request(obj)  # but the pad field is unknown
                else:
                    with self.assertRaises(ProtocolError) as ctx:
                        check_request(decode_frame(raw))
                    self.assertEqual(ctx.exception.code, vec['expect'])

    def test_oversize_is_rejected_before_parsing(self):
        with self.assertRaises(ProtocolError) as ctx:
            decode_frame(b'{' + b'a' * 5000)
        self.assertIn('4 KiB', ctx.exception.message)


class TestSequenceVectors(unittest.TestCase):
    def test_sequences(self):
        for vec in load('sequences.json')['vectors']:
            with self.subTest(vec['name']):
                checker = ReferenceChecker(vec['boot_id'], iter(vec['sids']), backend=vec['backend'], mode=vec['mode'])
                for i, step in enumerate(vec['steps']):
                    got = checker.handle(step['send'], step['now_ms'])
                    for key, want in step['expect'].items():
                        self.assertEqual(got.get(key), want, f'step {i}: {step["send"]["op"]} -> {got}')

    def test_required_protocol_cases_are_covered(self):
        names = ' | '.join(v['name'] for v in load('sequences.json')['vectors'])
        for needle in ('replayed seq', 'stale sid', 'reused grant nonce', 'boot_id', 'expired grant', 'takeover',
                       'P33'):
            self.assertIn(needle, names)

    def test_replay_is_logged(self):
        checker = ReferenceChecker('b' * 32, iter(['0' * 31 + '1']))
        hello = {'v': 1, 'seq': 1, 'op': 'hello', 'client': 'synthetic-client', 'proto': [1]}
        sid = checker.handle(hello)['sid']
        req = {'v': 1, 'sid': sid, 'seq': 1, 'op': 'get_state'}
        checker.handle(req)
        self.assertEqual(checker.handle(req)['error'], 'E_REPLAY')
        self.assertEqual(checker.replays_logged, [(sid, 1)])

    def test_malformed_frames_never_create_or_advance_sessions(self):
        checker = ReferenceChecker('b' * 32, iter(['0' * 31 + '1']))
        self.assertEqual(checker.handle_raw(b'{"v":1}\n')['error'], 'E_PROTO')
        self.assertEqual(checker.sessions, {})


class TestPolicyProfileIsSimOnly(unittest.TestCase):
    """P33 (#107): a BENCH/AUTONOMY policy profile exists only on the sim backend, in SIM mode."""

    def test_profile_refused_for_every_non_sim_backend_and_mode(self):
        for backend, mode in itertools.product(('vendor-private', 'native'), ('SIM', 'BENCH', 'NORMAL', 'AUTONOMY')):
            for profile in ('BENCH', 'AUTONOMY'):
                with self.subTest(backend=backend, mode=mode, profile=profile):
                    checker = ReferenceChecker('b' * 32, iter(['0' * 31 + '1']), backend=backend, mode=mode)
                    sid = checker.handle({'v': 1, 'seq': 1, 'op': 'hello', 'client': 'synthetic-client',
                                          'proto': [1]})['sid']
                    got = checker.handle({'v': 1, 'sid': sid, 'seq': 1, 'op': 'set_mode', 'mode': 'SIM',
                                          'policy_profile': profile})
                    self.assertEqual(got, {'ok': False, 'error': 'E_MODE'})
                    self.assertEqual(checker.policy_profile, 'none')

    def test_state_never_reports_a_profile_on_hardware_backends(self):
        vectors = {v['name']: v for v in load('responses.json')['vectors']}
        for name in ('hello: policy profile on vendor backend', 'get_state: policy profile with non-sim backend',
                     'hello: policy profile outside SIM mode'):
            vec = vectors[name]
            errors = validate(contract.store(), contract.schema_id('responses', vec['schema']), vec['message'])
            self.assertTrue(errors, name)

    def test_profile_accepted_on_sim(self):
        checker = ReferenceChecker('b' * 32, iter(['0' * 31 + '1']))
        sid = checker.handle({'v': 1, 'seq': 1, 'op': 'hello', 'client': 'synthetic-client', 'proto': [1]})['sid']
        for seq, profile in enumerate(('BENCH', 'AUTONOMY', 'none'), start=1):
            got = checker.handle({'v': 1, 'sid': sid, 'seq': seq, 'op': 'set_mode', 'mode': 'SIM',
                                  'policy_profile': profile})
            self.assertTrue(got['ok'])
            self.assertEqual(checker.policy_profile, profile)


class TestContractIsPublicSafe(unittest.TestCase):
    def test_vectors_are_labelled_synthetic_and_contain_no_addresses(self):
        import re
        for name in os.listdir(VECTORS):
            with open(os.path.join(VECTORS, name), encoding='utf-8') as fh:
                text = fh.read()
            self.assertTrue(json.loads(text)['synthetic'], name)
            self.assertIsNone(re.search(r'\b\d{1,3}(\.\d{1,3}){3}\b', text), name)
            self.assertIsNone(re.search(r'([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}', text), name)


if __name__ == '__main__':
    unittest.main()
