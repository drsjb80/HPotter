import os
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import yaml

from src.app import HP, GracefulKiller, fix_string


class TestMain(unittest.TestCase):
    def test_gracefulkiller_sets_event(self):
        shutdown_event = threading.Event()
        g = GracefulKiller(shutdown_event)
        self.assertFalse(shutdown_event.is_set())
        g.exit_gracefully(None, None)
        self.assertTrue(shutdown_event.is_set())

    def test_fix_string_quotes(self):
        dumper = Mock()
        dumper.represent_scalar.return_value = 'result'
        out = fix_string(dumper, 'hello')
        dumper.represent_scalar.assert_called_with('tag:yaml.org,2002:str', 'hello', style="'")
        self.assertEqual(out, 'result')

    def test_read_container_yaml_increments_serial_and_starts(self):
        hp = HP()
        hp.database = Mock()

        containers = [
            {'container': 'c1', 'serial': 5},
            {'container': 'c2'}
        ]
        # write to temp file
        with tempfile.NamedTemporaryFile('w+', delete=False) as tf:
            yaml.dump_all(containers, tf)
            fname = tf.name

        try:
            # Mock ListenThread so the test exercises only the serial-increment
            # logic and doesn't bind real sockets / start real threads.
            with patch('src.app.ListenThread') as mock_listen_thread:
                hp._read_container_yaml(fname)
            # first serial should have been incremented
            with open(fname) as tf2:
                reloaded = list(yaml.safe_load_all(tf2))
            self.assertEqual(reloaded[0]['serial'], 6)
            # two listen threads should have been created and started
            self.assertEqual(len(hp.listen_threads), 2)
            self.assertEqual(mock_listen_thread.call_count, 2)
            self.assertEqual(mock_listen_thread.return_value.start.call_count, 2)
        finally:
            os.remove(fname)


class TestShutdown(unittest.TestCase):
    def _make_hp(self, order):
        # One parent mock records every call, so the test can check the order
        # of shutdown, join and close across all the objects.
        hp = HP()
        hp.database = order.database
        for name in ('listen1', 'listen2'):
            listen_thread = getattr(order, name)
            listen_thread.is_alive.return_value = True
            hp.listen_threads.append(listen_thread)
        return hp

    def test_database_closes_after_listen_threads_join(self):
        # Connection handlers write to the database until their listen
        # thread's executor has finished, which join() waits for.
        order = Mock()
        hp = self._make_hp(order)

        hp.shutdown()

        names = [call[0] for call in order.mock_calls]
        close_at = names.index('database.close')
        self.assertLess(names.index('listen1.join'), close_at)
        self.assertLess(names.index('listen2.join'), close_at)
        self.assertEqual(close_at, len(names) - 1)

    def test_database_closes_even_if_shutdown_fails(self):
        order = Mock()
        hp = self._make_hp(order)
        order.listen1.shutdown.side_effect = RuntimeError('boom')

        with self.assertRaises(RuntimeError):
            hp.shutdown()

        order.database.close.assert_called_once()
