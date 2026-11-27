from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg.rows import dict_row

from classicfy_backend.config import Settings


class DatabaseUnavailable(Exception):
    """The catalog database is not configured or reachable."""


class DatabaseQueryError(Exception):
    """A catalog query failed."""


@contextmanager
def read_connection(settings: Settings) -> Iterator[psycopg.Connection]:
    if settings.database_url is None or not settings.database_url.get_secret_value().strip():
        raise DatabaseUnavailable
    try:
        connection = psycopg.connect(
            settings.database_url.get_secret_value(),
            connect_timeout=5,
            row_factory=dict_row,
        )
    except psycopg.Error:
        raise DatabaseUnavailable from None
    try:
        with connection:
            with connection.transaction():
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                connection.execute("SET LOCAL statement_timeout = '5000ms'")
                yield connection
    except psycopg.OperationalError:
        raise DatabaseUnavailable from None
    except psycopg.Error:
        raise DatabaseQueryError from None
