import socket
import ssl
import unittest
from unittest.mock import Mock, patch

from cryptography.x509.oid import ExtensionOID

from src.listen_thread import ListenThread


class DummySource:
    def __init__(self):
        self.timeout = None
        self.closed = False

    def settimeout(self, t):
        self.timeout = t

    def close(self):
        self.closed = True


class DummySocket:
    """Listening socket that accepts one connection, then asks the listen
    thread to shut down and times out so run() returns."""

    def __init__(self, listen_thread):
        self.listen_thread = listen_thread
        self.accept_calls = 0
        self.timeout = None
        self.bound = None
        self.opts = []

    def setsockopt(self, a, b, c):
        self.opts.append((a, b, c))

    def settimeout(self, t):
        self.timeout = t

    def bind(self, addr):
        self.bound = addr

    def listen(self):
        pass

    def accept(self):
        self.accept_calls += 1
        if self.accept_calls == 1:
            return DummySource(), ('9.9.9.9', 9999)
        self.listen_thread.shutdown_requested = True
        raise TimeoutError

    def close(self):
        pass


class DummyExecutor:
    """Records submissions instead of running them."""

    def __init__(self, max_workers=None):
        self.submitted = []

    def submit(self, fn, *args, **kwargs):
        self.submitted.append((fn, args, kwargs))
        f = Mock()
        f.running.return_value = False
        f.done.return_value = False
        return f

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


def run_one_connection(listen_thread):
    """Run the accept loop for one connection with a fake socket and a fake
    executor; return the executor so tests can run what was submitted."""
    executors = []

    def make_executor(max_workers=None):
        executors.append(DummyExecutor(max_workers))
        return executors[-1]

    with patch('src.listen_thread.socket.socket', lambda *a, **k: DummySocket(listen_thread)), \
         patch('src.listen_thread.ThreadPoolExecutor', make_executor):
        listen_thread.run()
    return executors[0]


class TestListenThread(unittest.TestCase):
    def setUp(self):
        # the ListenThread constructor is decorated with lazy_init, so
        # attributes aren't set until first use; call run() or _gen_cert directly
        self.container = {'listen_port': 1234, 'TLS': True}
        self.lt = ListenThread(self.container, Mock())

    def test_gen_cert_contains_san_and_sha256(self):
        # generate a certificate and ensure it has the expected features
        self.lt._gen_cert()
        self.assertIsNotNone(self.lt.context)
        self.assertTrue(hasattr(self.lt, 'cert'), "generated cert should be stored")

        cert = self.lt.cert
        # certificate should be signed with a SHA-2 family digest
        sigalg = cert.signature_hash_algorithm.name
        self.assertIn('sha256', sigalg.lower())

        # subjectAltName extension must be present and include hostname
        san = cert.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME)
        host = socket.gethostname()
        self.assertIn(host, str(san.value))

    def test_context_hardened(self):
        # SSLContext created for TLS should have our hardened settings set
        self.lt._gen_cert()
        ctx = self.lt.context
        self.assertEqual(ctx.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertEqual(ctx.maximum_version, ssl.TLSVersion.TLSv1_3)
        # cipher list should contain HIGH and not aNULL or MD5
        ciphers = ctx.get_ciphers()
        cipher_names = {c['name'] for c in ciphers}
        self.assertTrue(any('AES' in name or 'CHACHA' in name for name in cipher_names))

    def test_save_connection_basic(self):
        # verify that a connection record is created and written to the database
        # when geoip is disabled and no destination data is requested
        from src import listen_thread

        # disable geoip reader and patch Connections to simple namespace
        saved = {}

        class DummyConn:
            def __init__(self, **kwargs):
                saved.update(kwargs)

        db = Mock()
        lt = ListenThread({'listen_port': 1111, 'container': 'foo'}, db)
        with patch.object(listen_thread, 'READER', False), \
             patch.object(listen_thread.tables, 'Connections', DummyConn):
            row = lt._save_connection(('2.2.2.2', 4242))
        db.write.assert_called_once_with(row)
        self.assertIsInstance(row, DummyConn)
        # ensure required fields are preserved
        self.assertEqual(saved['source_address'], '2.2.2.2')
        self.assertEqual(saved['source_port'], 4242)
        self.assertEqual(saved['container'], 'foo')

    def _saved_destination(self, extra_config):
        from src import listen_thread
        saved = {}

        class DummyConn:
            def __init__(self, **kwargs):
                saved.update(kwargs)

        config = {'listen_port': 1111, 'listen_address': '10.0.0.5', 'container': 'foo'}
        config.update(extra_config)
        lt = ListenThread(config, Mock())
        with patch.object(listen_thread, 'READER', False), \
             patch.object(listen_thread.tables, 'Connections', DummyConn):
            lt._save_connection(('2.2.2.2', 4242))
        return saved['destination_address'], saved['destination_port']

    def test_save_destination_true_records_destination(self):
        self.assertEqual(('10.0.0.5', 1111), self._saved_destination({'save_destination': True}))

    def test_save_destination_false_does_not_record_destination(self):
        self.assertEqual((None, None), self._saved_destination({'save_destination': False}))

    def test_save_destination_absent_does_not_record_destination(self):
        self.assertEqual((None, None), self._saved_destination({}))

    def test_create_listen_socket_sets_options(self):
        # patch socket.socket to inspect operations
        import src.listen_thread as lt_mod

        class FakeSock:
            def __init__(self):
                self.opts = []
                self.timeout = None
                self.bound = None

            def setsockopt(self, level, opt, val):
                self.opts.append((level, opt, val))

            def settimeout(self, t):
                self.timeout = t

            def bind(self, addr):
                self.bound = addr

            def listen(self):
                pass

            def close(self):
                pass
        orig_socket = lt_mod.socket.socket
        lt_mod.socket.socket = lambda *a, **k: FakeSock()
        lt = ListenThread({'listen_port': 3333, 'container': 'baz'}, Mock())
        sock = lt._create_listen_socket()
        self.assertEqual(sock.bound, ('', 3333))
        # ensure SO_REUSEADDR was set
        found = any(opt == socket.SO_REUSEADDR for (_, opt, _) in sock.opts)
        self.assertTrue(found)
        self.assertEqual(sock.timeout, 5)
        lt_mod.socket.socket = orig_socket

    def test_run_submits_handler_and_honours_shutdown(self):
        lt = ListenThread({'listen_port': 4444, 'container': 'qux'}, Mock())
        lt._save_connection = Mock()
        run_one_connection(lt)
        self.assertEqual(len(lt.container_list), 1)
        fut, _ = lt.container_list[0]
        self.assertFalse(fut.running())

    def test_accept_loop_does_not_look_up_or_save_the_connection(self):
        # The geolocation, Tor and VPN lookups (and the database write) can
        # be slow, so they must run on a pool thread, not the accept thread.
        lt = ListenThread({'listen_port': 4444, 'container': 'qux'}, Mock())
        lt._save_connection = Mock()

        executor = run_one_connection(lt)

        lt._save_connection.assert_not_called()
        self.assertEqual(len(executor.submitted), 1)

    def test_pool_thread_saves_connection_then_runs_handler(self):
        lt = ListenThread({'listen_port': 4444, 'container': 'qux'}, Mock())
        row = Mock()
        lt._save_connection = Mock(return_value=row)
        executor = run_one_connection(lt)

        fn, args, kwargs = executor.submitted[0]
        handler = args[0]
        handler.run = Mock()
        fn(*args, **kwargs)

        lt._save_connection.assert_called_once_with(('9.9.9.9', 9999))
        # Each handler gets its own row, so concurrent connections can't
        # see each other's.
        self.assertIs(handler.connection, row)
        handler.run.assert_called_once()

    def test_failed_save_closes_socket_and_skips_handler(self):
        lt = ListenThread({'listen_port': 4444, 'container': 'qux'}, Mock())
        lt._save_connection = Mock(side_effect=RuntimeError('db down'))
        executor = run_one_connection(lt)

        fn, args, kwargs = executor.submitted[0]
        handler = args[0]
        handler.run = Mock()
        with patch('src.listen_thread.active_connections') as active:
            fn(*args, **kwargs)

        handler.run.assert_not_called()
        self.assertTrue(handler.source.closed)
        active.dec.assert_called_once()

    def _tls_listen_thread(self):
        lt = ListenThread({'listen_port': 4444, 'container': 'qux', 'TLS': True}, Mock())
        # Skip generating a real 4096-bit key; the tests only need wrap_socket.
        lt._gen_cert = Mock()
        lt.context = Mock()
        lt._save_connection = Mock()
        return lt

    def test_accept_loop_does_not_do_the_tls_handshake(self):
        # A client that stalls mid-handshake must not hold up the port.
        lt = self._tls_listen_thread()

        executor = run_one_connection(lt)

        lt.context.wrap_socket.assert_not_called()
        self.assertEqual(len(executor.submitted), 1)

    def test_pool_thread_does_handshake_before_save_and_run(self):
        lt = self._tls_listen_thread()
        order = []
        wrapped = Mock()
        lt.context.wrap_socket.side_effect = lambda sock, server_side: order.append('handshake') or wrapped
        lt._save_connection.side_effect = lambda address: order.append('save')
        executor = run_one_connection(lt)

        fn, args, kwargs = executor.submitted[0]
        handler = args[0]
        raw_source = handler.source
        handler.run = Mock(side_effect=lambda: order.append('run'))
        fn(*args, **kwargs)

        lt.context.wrap_socket.assert_called_once_with(raw_source, server_side=True)
        self.assertIs(handler.source, wrapped)
        self.assertEqual(['handshake', 'save', 'run'], order)

    def test_failed_handshake_closes_socket_without_saving(self):
        lt = self._tls_listen_thread()
        lt.context.wrap_socket.side_effect = ssl.SSLError('bad handshake')
        executor = run_one_connection(lt)

        fn, args, kwargs = executor.submitted[0]
        handler = args[0]
        raw_source = handler.source
        handler.run = Mock()
        with patch('src.listen_thread.active_connections') as active, \
             patch('src.listen_thread.connections_started_total') as started:
            fn(*args, **kwargs)

        self.assertTrue(raw_source.closed)
        lt._save_connection.assert_not_called()
        handler.run.assert_not_called()
        # Failed handshakes were never counted as started connections.
        started.inc.assert_not_called()
        active.dec.assert_called_once()

    def test_shutdown_method_calls_container_shutdown(self):
        lt = ListenThread({'listen_port': 5555, 'container': 'z'}, Mock())
        dummy_future = Mock()
        dummy_future.running.return_value = True
        dummy_thread = Mock()
        lt.container_list = [(dummy_future, dummy_thread)]
        lt.shutdown()
        dummy_thread.shutdown.assert_called_once()
        self.assertTrue(lt.shutdown_requested)

    def test_container_shutdown_handles_missing_resources(self):
        from src.container import Container

        ct = Container(Mock(), Mock(), Mock(), Mock())
        ct.thread1 = Mock()
        ct.thread2 = Mock()
        ct.dest = Mock()
        ct.container = None

        ct.shutdown()

        ct.thread1.shutdown.assert_called_once()
        ct.thread2.shutdown.assert_called_once()
        ct.dest.close.assert_called_once()

    def test_prune_completed_containers(self):
        lt = ListenThread({'listen_port': 5555, 'container': 'z'}, Mock())
        active_future = Mock()
        active_future.done.return_value = False
        finished_future = Mock()
        finished_future.done.return_value = True
        lt.container_list = [
            (active_future, Mock()),
            (finished_future, Mock()),
        ]
        lt._prune_completed_containers()
        self.assertEqual(len(lt.container_list), 1)
        self.assertIs(lt.container_list[0][0], active_future)
