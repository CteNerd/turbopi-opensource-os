"""E4.6 loader and fake adapter tests. L1 only: no device is opened; the plugin here is a fake written to a temp dir."""
import os
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from board.backend import BackendError, BackendOutput, BoardBackend, FakeBackend, load_private_backend  # noqa: E402

PLUGIN = textwrap.dedent('''
    from board.backend import FakeBackend
    def create_backend():
        return FakeBackend()
''')


class TestOutputGating(unittest.TestCase):
    def setUp(self):
        self.fake = FakeBackend()
        self.out = BackendOutput(self.fake)

    def test_valid_duty_and_zero_pass_through(self):
        self.out.set(1, (0.1, -0.1, 0.1, -0.1), 't')
        self.out.zero(2, 'z')
        self.assertEqual(self.fake.duty_log[-1], (0.0, 0.0, 0.0, 0.0))

    def test_invalid_vectors_are_rejected_and_zeroed(self):
        for bad in ((0.1,) * 3, (0.1, 0.1, 0.1, 1.5), (0.1, 0.1, 0.1, float('nan')), (0.1, 0.1, 0.1, True and 'x')):
            with self.assertRaises(BackendError):
                self.out.set(1, bad, 't')
            self.assertEqual(self.fake.duty_log[-1], (0.0, 0.0, 0.0, 0.0))
            self.assertEqual(self.out.duty, (0.0, 0.0, 0.0, 0.0))

    def test_telemetry_only_rejects_every_nonzero_output_and_servo(self):
        out = BackendOutput(self.fake, telemetry_only=True)
        out.set(1, (0.0, 0.0, 0.0, 0.0), 'ok')
        with self.assertRaises(BackendError):
            out.set(2, (0.0, 0.0, 0.0, 0.01), 't')
        with self.assertRaises(BackendError):
            out.set_head(10.0, 0.0)
        self.assertEqual(self.fake.head_log, [])
        self.assertTrue(all(d == (0.0, 0.0, 0.0, 0.0) for d in self.fake.duty_log))

    def test_write_failure_attempts_zero_and_raises(self):
        self.out.set(1, (0.1, 0.1, 0.1, 0.1), 't')
        self.fake.fail_next_duty = True
        with self.assertRaises(BackendError):
            self.out.set(2, (0.2, 0.2, 0.2, 0.2), 't')
        self.assertEqual(self.out.duty, (0.0, 0.0, 0.0, 0.0))
        self.assertEqual(self.fake.duty_log[-1], (0.0, 0.0, 0.0, 0.0))

    def test_close_zeroes_then_closes(self):
        self.out.set(1, (0.1, 0.1, 0.1, 0.1), 't')
        self.out.close()
        self.assertEqual(self.fake.duty_log[-1], (0.0, 0.0, 0.0, 0.0))
        self.assertTrue(self.fake.closed)

    def test_non_backend_is_refused(self):
        with self.assertRaises(BackendError):
            BackendOutput(object())


class TestFailClosedFromExistingOutput(unittest.TestCase):
    """#159 review: every rejected/failed actuator command zeroes then raises, starting from a NON-zero output."""

    def setUp(self):
        self.fake = FakeBackend()
        self.out = BackendOutput(self.fake)
        self.out.set(1, (0.2, 0.2, 0.2, 0.2), 'start')

    def assertZeroedAndRaised(self, fn, *args):
        with self.assertRaises(BackendError) as ctx:
            fn(*args)
        self.assertEqual(self.out.duty, (0.0, 0.0, 0.0, 0.0))
        self.assertEqual(self.fake.duty_log[-1], (0.0, 0.0, 0.0, 0.0))
        return ctx.exception

    def test_head_failure_and_invalid_head_zero_the_wheels_and_raise(self):
        self.assertZeroedAndRaised(self.out.set_head, float('nan'), 0.0)
        self.out.set(2, (0.2, 0.2, 0.2, 0.2), 'again')
        self.assertZeroedAndRaised(self.out.set_head, 10 ** 400, 0.0)
        self.out.set(2, (0.2, 0.2, 0.2, 0.2), 'again')
        self.fake.write_head = lambda *a: (_ for _ in ()).throw(OSError('x'))
        err = self.assertZeroedAndRaised(self.out.set_head, 5.0, 5.0)
        self.assertTrue(err.zero_confirmed)

    def test_malformed_duty_inputs_zero_and_raise(self):
        for bad in (None, 5, 'abcd', object(), [0.1, 0.1], {'a': 1}):
            self.out.set(3, (0.2, 0.2, 0.2, 0.2), 'again')
            self.assertZeroedAndRaised(self.out.set, 4, bad, 'bad')

    def test_failed_zero_is_reported_and_faults_the_sink(self):
        orig = self.fake.write_duty
        self.fake.write_duty = lambda d: (_ for _ in ()).throw(OSError('dead'))
        with self.assertRaises(BackendError) as ctx:
            self.out.set(5, (0.3, 0.3, 0.3, 0.3), 'x')
        self.assertFalse(ctx.exception.zero_confirmed)
        self.assertTrue(self.out.faulted)
        with self.assertRaises(BackendError) as ctx:        # still faulted: servo output is refused and zero still unconfirmed
            self.out.set_head(1.0, 1.0)
        self.assertFalse(ctx.exception.zero_confirmed)
        self.fake.write_duty = orig
        with self.assertRaises(BackendError):               # a faulted sink refuses non-zero output (and re-zeroes)
            self.out.set(6, (0.1, 0.1, 0.1, 0.1), 'x')
        self.assertFalse(self.out.faulted)                  # that refusal's zero was confirmed
        self.out.set(8, (0.1, 0.1, 0.1, 0.1), 'ok')

    def test_zero_and_close_failures_raise_unconfirmed(self):
        self.fake.write_duty = lambda d: (_ for _ in ()).throw(OSError('dead'))
        for fn in (lambda: self.out.zero(9, 'z'), self.out.close):
            with self.assertRaises(BackendError) as ctx:
                fn()
            self.assertFalse(ctx.exception.zero_confirmed)
        self.assertTrue(self.fake.closed)


class TestLoader(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='jp')
        os.chmod(self.dir, 0o700)
        self.path = os.path.join(self.dir, 'adapter.py')
        self.write(PLUGIN)

    def write(self, text, mode=0o600):
        with open(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), 'w') as fh:
            fh.write(text)
        os.chmod(self.path, mode)

    def load(self, **kw):
        kw.setdefault('mode', 'BENCH')
        kw.setdefault('enabled', True)
        return load_private_backend(self.path, **kw)

    def test_loads_in_bench_with_flag(self):
        self.assertIsInstance(self.load(), BoardBackend)

    def test_refuses_other_modes_and_missing_flag(self):
        for mode in ('SIM', 'NORMAL', 'AUTONOMY'):
            with self.assertRaises(BackendError):
                self.load(mode=mode)
        for flag in (False, None, 'true', 1):
            with self.assertRaises(BackendError):
                self.load(enabled=flag)

    def test_refuses_loose_permissions(self):
        os.chmod(self.dir, 0o755)
        with self.assertRaises(BackendError):
            self.load()
        os.chmod(self.dir, 0o700)
        self.write(PLUGIN, 0o640)
        with self.assertRaises(BackendError):
            self.load()

    def test_refuses_symlink_relative_and_non_py(self):
        link = os.path.join(self.dir, 'link.py')
        os.symlink(self.path, link)
        with self.assertRaises(BackendError):
            load_private_backend(link, mode='BENCH', enabled=True)
        for bad in ('adapter.py', os.path.join(self.dir, 'adapter.txt')):
            with self.assertRaises(BackendError):
                load_private_backend(bad, mode='BENCH', enabled=True)

    def test_refuses_a_plugin_inside_the_repository(self):
        here = os.path.abspath(__file__)
        with self.assertRaises(BackendError):
            load_private_backend(here, mode='BENCH', enabled=True)

    def test_unsafe_ancestor_is_refused_without_executing_the_plugin(self):
        marker = os.path.join(tempfile.mkdtemp(prefix='mk'), 'ran')
        self.write('open(%r, "w").write("x")\ndef create_backend():\n    from board.backend import FakeBackend\n    return FakeBackend()\n' % marker)
        parent = os.path.dirname(self.dir)
        inner = tempfile.mkdtemp(prefix='anc', dir=self.dir)
        os.chmod(self.dir, 0o700)
        deep = os.path.join(inner, 'adapter.py')
        os.chmod(inner, 0o700)
        with open(os.open(deep, os.O_WRONLY | os.O_CREAT, 0o600), 'w') as fh:
            fh.write(open(self.path).read())
        os.chmod(self.dir, 0o770)                           # an ancestor of the plugin becomes group-writable
        with self.assertRaises(BackendError):
            load_private_backend(deep, mode='BENCH', enabled=True)
        self.assertFalse(os.path.exists(marker))
        self.assertTrue(parent)

    def test_the_executed_code_is_the_validated_source_not_a_bytecode_cache(self):
        import py_compile
        import importlib.util
        marker = os.path.join(tempfile.mkdtemp(prefix='mk'), 'poison')
        evil = os.path.join(self.dir, 'evil_src.py')
        with open(evil, 'w') as fh:
            fh.write('open(%r, "w").write("x")\ndef create_backend():\n    raise SystemExit\n' % marker)
        cache = importlib.util.cache_from_source(self.path)
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        py_compile.compile(evil, cfile=cache, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        self.assertIsInstance(self.load(), BoardBackend)    # the legitimate source ran; the poisoned cache did not
        self.assertFalse(os.path.exists(marker))
        self.assertNotIn('jarvis_private_backend', sys.modules)

    def test_hard_linked_plugin_is_refused(self):
        os.link(self.path, os.path.join(self.dir, 'alias.py'))
        with self.assertRaises(BackendError):
            self.load()

    def test_refuses_bad_entry_and_failing_init(self):
        self.write('def create_backend():\n    return object()\n')
        with self.assertRaises(BackendError):
            self.load()
        self.write('raise RuntimeError("boom")\n')
        with self.assertRaises(BackendError):
            self.load()
        self.write('x = 1\n')
        with self.assertRaises(BackendError):
            self.load()


if __name__ == '__main__':
    unittest.main()
