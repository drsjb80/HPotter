"""Start and stop a connection to a database, creating one if necessary."""

import contextlib
import os
import threading

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy_utils import create_database, database_exists

from src.logger import logger
from src.tables import Base


class Database:
    """Read from the config.yml file (if it exists) and set up the database connection."""

    def __init__(self, config):
        self.config = config
        self.engine = None
        self.SessionLocal = None
        # Many handler threads write at once, and SQLite allows only one
        # writer at a time; serializing here avoids "database is locked".
        # open() drops the lock for databases that handle concurrent
        # writers themselves, such as PostgreSQL.
        self._write_lock = threading.Lock()

    def _get_database_string(self):
        """Construct database connection string from environment variables or config.

        Environment variables take precedence over config.yml:
        - DB_TYPE: database type (default: 'sqlite')
        - DB_NAME: database name (default: 'hpotter.db')
        - DB_USER: database user (for postgres)
        - DB_PASSWORD: database password (for postgres)
        - DB_HOST: database host (for postgres)
        - DB_PORT: database port (for postgres, default: 5432)
        """
        database = self.config.get('database', {})

        # Read from environment variables, fall back to config.yml
        database_type = os.environ.get('DB_TYPE', database.get('type', 'sqlite'))
        database_name = os.environ.get('DB_NAME', database.get('name', 'hpotter.db'))

        if database_type == 'sqlite':
            return f'sqlite:///{database_name}'

        database_user = os.environ.get('DB_USER', database.get('user', ''))
        database_password = os.environ.get('DB_PASSWORD', database.get('password', ''))
        database_host = os.environ.get('DB_HOST', database.get('host', ''))
        database_port = os.environ.get('DB_PORT', database.get('port', ''))

        # Some parameters are optional but must be prefixed if present
        password_part = f':{database_password}' if database_password else ''
        port_part = f':{database_port}' if database_port else ''
        name_part = f'/{database_name}' if database_name else ''

        return f'{database_type}://{database_user}{password_part}@{database_host}{port_part}{name_part}'

    def write(self, table):
        """Write into the database; one thread at a time for SQLite."""
        with self._write_lock:
            session = self.SessionLocal()
            try:
                logger.debug(f'Writing {table.__class__.__name__} to database')
                session.add(table)
                session.commit()
                logger.info(f'Database write committed: {table.__class__.__name__}')
            except Exception as e:
                logger.error(f'Database write failed for {table.__class__.__name__}: {e}', exc_info=True)
                raise
            finally:
                session.close()

    def open(self):
        """Open the database connection and create database if it doesn't exist."""
        try:
            db_string = self._get_database_string()
            # Log connection details (mask password with simple replacement)
            if '@' in db_string:
                prefix, rest = db_string.split('@', 1)
                if ':' in prefix:
                    scheme_user, _ = prefix.rsplit(':', 1)
                    masked_string = f'{scheme_user}:***@{rest}'
                else:
                    masked_string = db_string
            else:
                masked_string = db_string
            logger.info(f'Opening database connection: {masked_string}')

            # Set before any listen thread starts, so no write can race it.
            if not db_string.startswith('sqlite'):
                self._write_lock = contextlib.nullcontext()

            self.engine = create_engine(db_string)
            self.SessionLocal = sessionmaker(bind=self.engine)

            if not database_exists(self.engine.url):
                logger.info('Database does not exist, creating...')
                create_database(self.engine.url)

            Base.metadata.create_all(self.engine)
            logger.info('Database connection opened successfully')
        except Exception as e:
            logger.error(f'Failed to open database connection: {e}', exc_info=True)
            raise

    def close(self):
        """Close the database connection."""
        logger.debug('Closing db')
        if self.engine:
            self.engine.dispose()
