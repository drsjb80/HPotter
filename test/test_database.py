import os
import threading
import unittest
from unittest.mock import patch

from src.database import Database
from src.tables import Base


class TestDatabase(unittest.TestCase):
    def test_get_database_string_default(self):
        db = Database({})
        s = db._get_database_string()
        self.assertTrue(s.startswith('sqlite:///'))

    def test_get_database_string_full(self):
        cfg = {
            'database': {
                'type': 'postgres',
                'user': 'u',
                'password': 'p',
                'host': 'h',
                'port': '5432',
                'name': 'n'
            }
        }
        db = Database(cfg)
        s = db._get_database_string()
        self.assertEqual(s, 'postgres://u:p@h:5432/n')

    def test_get_database_string_env_postgresql(self):
        cfg = {}
        with patch.dict(os.environ, {
            'DB_TYPE': 'postgresql',
            'DB_HOST': 'pghost',
            'DB_NAME': 'pgdb',
            'DB_USER': 'pguser',
            'DB_PASSWORD': 'pgpass',
            'DB_PORT': '5432'
        }):
            db = Database(cfg)
            s = db._get_database_string()
            self.assertEqual(s, 'postgresql://pguser:pgpass@pghost:5432/pgdb')

    def test_get_database_string_env_overrides_config(self):
        cfg = {
            'database': {
                'type': 'sqlite',
                'name': 'config.db'
            }
        }
        with patch.dict(os.environ, {
            'DB_TYPE': 'postgresql',
            'DB_NAME': 'envdb'
        }):
            db = Database(cfg)
            s = db._get_database_string()
            self.assertTrue(s.startswith('postgresql://'))
            self.assertIn('envdb', s)

    def test_get_database_string_env_sqlite(self):
        cfg = {}
        with patch.dict(os.environ, {
            'DB_TYPE': 'sqlite',
            'DB_NAME': 'test.db'
        }):
            db = Database(cfg)
            s = db._get_database_string()
            self.assertEqual(s, 'sqlite:///test.db')

    def test_get_database_string_env_partial_postgres(self):
        cfg = {}
        with patch.dict(os.environ, {
            'DB_TYPE': 'postgresql',
            'DB_HOST': 'pghost'
        }, clear=False):
            db = Database(cfg)
            s = db._get_database_string()
            self.assertTrue(s.startswith('postgresql://'))
            self.assertIn('@pghost', s)

    def test_open_creates_engine_and_database(self):
        created = []

        class DummyEngine:
            def __init__(self, url):
                self.url = url

        with patch('src.database.create_engine', lambda x: DummyEngine(x)), \
             patch('src.database.database_exists', lambda url: False), \
             patch('src.database.create_database', lambda url: created.append(url)), \
             patch.object(Base.metadata, 'create_all') as mock_create:
            cfg = {'database': {'type': 'sqlite', 'name': 'foo.db'}}
            db = Database(cfg)
            db.open()
            self.assertIsNotNone(db.engine)
            # engine.url should have been passed to create_database
            self.assertEqual(created[0], db.engine.url)
            mock_create.assert_called_with(db.engine)


class OverlapCountingSession:
    """Fake session that records how many commits run at the same time.

    The first commit waits briefly for a second one to start. Without a lock
    the second commit overlaps it; with a lock it can't start until the first
    has finished, so the wait just times out.
    """

    def __init__(self, tracker):
        self.tracker = tracker

    def add(self, table):
        pass

    def commit(self):
        tracker = self.tracker
        with tracker['lock']:
            tracker['active'] += 1
            tracker['max_active'] = max(tracker['max_active'], tracker['active'])
            tracker['commits'] += 1
            is_first = 1 == tracker['commits']
            if not is_first:
                tracker['second_started'].set()
        if is_first:
            tracker['second_started'].wait(timeout=0.5)
        with tracker['lock']:
            tracker['active'] -= 1

    def close(self):
        pass


class TestDatabaseWriteLock(unittest.TestCase):
    def test_writes_from_two_threads_do_not_overlap(self):
        tracker = {
            'lock': threading.Lock(),
            'active': 0,
            'max_active': 0,
            'commits': 0,
            'second_started': threading.Event(),
        }
        db = Database({})
        db.SessionLocal = lambda: OverlapCountingSession(tracker)

        writers = [threading.Thread(target=db.write, args=(object(),)) for _ in range(2)]
        for writer in writers:
            writer.start()
        for writer in writers:
            writer.join()

        self.assertEqual(2, tracker['commits'])
        self.assertEqual(1, tracker['max_active'])

    def test_failed_write_releases_the_lock(self):
        class FailingSession(OverlapCountingSession):
            def commit(self):
                raise RuntimeError('commit failed')

        db = Database({})
        db.SessionLocal = lambda: FailingSession(None)
        with self.assertRaises(RuntimeError):
            db.write(object())

        # A second write must not deadlock on a lock the failure left held.
        finished = threading.Event()

        def second_write():
            with self.assertRaises(RuntimeError):
                db.write(object())
            finished.set()

        threading.Thread(target=second_write, daemon=True).start()
        self.assertTrue(finished.wait(timeout=2))


class TestWriteLockByDatabaseType(unittest.TestCase):
    def _open(self, config):
        class DummyEngine:
            def __init__(self, url):
                self.url = url

        with patch('src.database.create_engine', DummyEngine), \
             patch('src.database.database_exists', lambda url: True), \
             patch.object(Base.metadata, 'create_all'), \
             patch.dict(os.environ, {}, clear=True):
            db = Database(config)
            db.open()
        return db

    def _max_overlapping_commits(self, db):
        tracker = {
            'lock': threading.Lock(),
            'active': 0,
            'max_active': 0,
            'commits': 0,
            'second_started': threading.Event(),
        }
        db.SessionLocal = lambda: OverlapCountingSession(tracker)
        writers = [threading.Thread(target=db.write, args=(object(),)) for _ in range(2)]
        for writer in writers:
            writer.start()
        for writer in writers:
            writer.join()
        self.assertEqual(2, tracker['commits'])
        return tracker['max_active']

    def test_sqlite_serializes_writes(self):
        db = self._open({'database': {'type': 'sqlite', 'name': 'foo.db'}})
        self.assertEqual(1, self._max_overlapping_commits(db))

    def test_postgresql_allows_concurrent_writes(self):
        # PostgreSQL handles concurrent writers itself; a lock would only
        # make every handler thread wait its turn.
        db = self._open({'database': {
            'type': 'postgresql', 'user': 'u', 'password': 'p',
            'host': 'h', 'port': '5432', 'name': 'n'}})
        self.assertEqual(2, self._max_overlapping_commits(db))
