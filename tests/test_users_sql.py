"""Execute the unchanged full migration in a disposable local PostgreSQL DB.

auth.users, auth.uid(), and Supabase roles below are local stand-ins, not a
real Supabase Auth/RLS deployment. Never use production credentials here.
"""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from threading import Barrier, Event
from urllib.parse import urlparse
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
import pytest
from fastapi.testclient import TestClient
from pydantic import model_validator

from classicfy_backend.config import Settings
from classicfy_backend.db import DatabaseQueryError, DatabaseUnavailable, write_connection
from classicfy_backend.main import app
from classicfy_backend.repositories.users import UserRepository
from classicfy_backend.repositories import users as users_repository
from classicfy_backend.schemas.users import UserProfile
from conftest import AUTH_HEADERS, USER_A, USER_B, later_migrations


@pytest.fixture(scope="module")
def profile_database():
    url = os.environ.get("CLASSICFY_TEST_DATABASE_URL")
    if not url:
        pytest.skip("isolated CLASSICFY_TEST_DATABASE_URL not configured")
    parsed = urlparse(url)
    if parsed.hostname not in ("localhost", "127.0.0.1") or not parsed.path.endswith("_test"):
        pytest.fail("SQL tests require a loopback-only disposable *_test database")
    migration = (Path(__file__).resolve().parents[1] / "supabase/migrations/20261126000000_initial_schema.sql").read_text()
    tables = ("user_like", "user_era_embedding", "user_explored_work", "user_profile", "performance", "composition", "artist", "composer")
    with psycopg.connect(url) as connection:
        assert connection.execute("SELECT to_regclass('public.user_profile')").fetchone()[0] is None
        connection.execute("CREATE SCHEMA auth")
        connection.execute("CREATE TABLE auth.users (id uuid PRIMARY KEY)")
        connection.execute("""CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS
            $$ SELECT nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$""")
        for role in ("anon", "authenticated", "service_role"):
            connection.execute(f"CREATE ROLE {role} NOLOGIN" + (" BYPASSRLS" if role == "service_role" else ""))
        connection.execute("GRANT USAGE ON SCHEMA auth TO anon, authenticated, service_role")
        connection.execute("CREATE SCHEMA IF NOT EXISTS extensions")
        connection.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions")
        connection.execute(migration)
        for later in later_migrations():
            connection.execute(later)
        connection.execute("INSERT INTO auth.users VALUES (%s), (%s)", (USER_A, USER_B))
        connection.execute("INSERT INTO public.composer VALUES ('co1', 'Bach')")
        connection.execute("INSERT INTO public.artist VALUES ('a1', 'Artist')")
        connection.execute('INSERT INTO public.composition ("compositionID", "composerID") VALUES (\'c1\', \'co1\')')
        connection.execute('INSERT INTO public.performance ("performanceID", "compositionID", "artistID") VALUES (\'r1\', \'c1\', \'a1\')')
    try:
        yield url
    finally:
        with psycopg.connect(url) as connection:
            for table in tables:
                connection.execute(f"DROP TABLE public.{table}")
            connection.execute("DROP SCHEMA auth CASCADE")
            for role in ("anon", "authenticated", "service_role"):
                connection.execute(f"DROP OWNED BY {role}")
                connection.execute(f"DROP ROLE {role}")


@pytest.fixture
def user_sql(profile_database, monkeypatch, mock_auth):
    monkeypatch.setenv("CLASSICFY_DATABASE_URL", profile_database)
    with psycopg.connect(profile_database) as connection:
        connection.execute("TRUNCATE public.user_profile CASCADE")
    return TestClient(app, headers=AUTH_HEADERS), profile_database


def test_sql_defaults_repeated_initialization_and_read_does_not_create(user_sql):
    client, url = user_sql
    assert client.get("/api/v1/users/me").status_code == 404
    assert client.patch("/api/v1/users/me", json={"nickname": "Name"}).status_code == 404
    with psycopg.connect(url) as connection:
        assert connection.execute("SELECT count(*) FROM public.user_profile").fetchone()[0] == 0
    expected = {"userID": str(USER_A), "nickname": None, "isEraColdStart": [0, 0, 0], "eraKeyword": None}
    assert client.post("/api/v1/users/me/initialize").json() == expected
    assert client.post("/api/v1/users/me/initialize").json() == expected
    assert client.get("/api/v1/users/me").json() == expected
    with psycopg.connect(url) as connection:
        assert connection.execute('SELECT "requestVersion" FROM public.user_profile').fetchall() == [(0,)]


def test_sql_preserves_profile_and_scopes_all_operations(user_sql):
    client, url = user_sql
    client.post("/api/v1/users/me/initialize")
    b_headers = {"Authorization": "Bearer test-user-b"}
    assert client.post("/api/v1/users/me/initialize", headers=b_headers).status_code == 200
    with psycopg.connect(url, row_factory=dict_row) as connection:
        connection.execute('''UPDATE public.user_profile SET "nickname" = %s,
            "requestVersion" = 17, "isEraColdStart" = ARRAY[1,0,1]::smallint[],
            "eraKeyword" = %s WHERE "userID" = %s''', ("기존", [["a"], ["b"], ["c"]], USER_A))
        before = connection.execute('SELECT * FROM public.user_profile ORDER BY "userID"').fetchall()
    initialized = client.post("/api/v1/users/me/initialize").json()
    assert initialized["nickname"] == "기존" and initialized["isEraColdStart"] == [1, 0, 1]
    assert initialized["eraKeyword"] == [["a"], ["b"], ["c"]]
    assert "requestVersion" not in initialized
    assert client.patch("/api/v1/users/me", json={"nickname": "X", "userID": str(USER_B)}).status_code == 422
    response = client.patch("/api/v1/users/me", params={"userID": str(USER_B)}, json={"nickname": "  한글 🎹  "})
    assert response.status_code == 200 and response.json()["nickname"] == "한글 🎹"
    assert client.get("/api/v1/users/me", params={"userID": str(USER_B)}).json()["userID"] == str(USER_A)
    with psycopg.connect(url, row_factory=dict_row) as connection:
        after = connection.execute('SELECT * FROM public.user_profile ORDER BY "userID"').fetchall()
    assert after[1] == before[1]
    assert after[0] == {**before[0], "nickname": "한글 🎹"}


def test_sql_nullable_keyword_elements_round_trip(user_sql):
    client, url = user_sql
    assert client.post("/api/v1/users/me/initialize").status_code == 200
    keywords = [[None], ["baroque"], ["romantic"]]
    with psycopg.connect(url, row_factory=dict_row) as connection:
        connection.execute('''UPDATE public.user_profile SET "nickname" = %s,
            "eraKeyword" = %s, "requestVersion" = 17,
            "isEraColdStart" = ARRAY[1,0,1]::smallint[] WHERE "userID" = %s''',
            ("Before", keywords, USER_A))
        before = connection.execute(
            'SELECT * FROM public.user_profile WHERE "userID" = %s', (USER_A,),
        ).fetchone()
    # Confirm psycopg's actual multidimensional-array representation, including SQL NULL.
    assert before["eraKeyword"] == keywords
    assert before["eraKeyword"][0][0] is None
    expected = {"userID": str(USER_A), "nickname": "Before",
                "isEraColdStart": [1, 0, 1], "eraKeyword": keywords}
    for method, path in (("POST", "/api/v1/users/me/initialize"), ("GET", "/api/v1/users/me")):
        response = client.request(method, path)
        assert response.status_code == 200
        assert response.json() == expected
    response = client.patch("/api/v1/users/me", json={"nickname": "After"})
    assert response.status_code == 200
    assert response.json() == {**expected, "nickname": "After"}
    with psycopg.connect(url, row_factory=dict_row) as connection:
        after = connection.execute(
            'SELECT * FROM public.user_profile WHERE "userID" = %s', (USER_A,),
        ).fetchone()
    assert after == {**before, "nickname": "After"}


def test_sql_nul_nickname_rejected_without_changing_profile(user_sql):
    client, url = user_sql
    client.post("/api/v1/users/me/initialize")
    with psycopg.connect(url, row_factory=dict_row) as connection:
        connection.execute('''UPDATE public.user_profile SET "nickname" = %s,
            "eraKeyword" = %s, "requestVersion" = 17,
            "isEraColdStart" = ARRAY[1,0,1]::smallint[] WHERE "userID" = %s''',
            ("기존 닉네임", [[None], ["baroque"], ["romantic"]], USER_A))
        before = connection.execute(
            'SELECT * FROM public.user_profile WHERE "userID" = %s', (USER_A,),
        ).fetchone()
    response = client.patch("/api/v1/users/me", json={"nickname": "A\x00B"})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "nickname"]
    with psycopg.connect(url, row_factory=dict_row) as connection:
        after = connection.execute(
            'SELECT * FROM public.user_profile WHERE "userID" = %s', (USER_A,),
        ).fetchone()
    assert after == before
    assert client.get("/api/v1/users/me").json()["nickname"] == "기존 닉네임"


def test_sql_get_profiles_are_isolated(user_sql):
    client, url = user_sql
    b_headers = {"Authorization": "Bearer test-user-b"}
    for headers, nickname in ((AUTH_HEADERS, "User A"), (b_headers, "User B")):
        assert client.post("/api/v1/users/me/initialize", headers=headers).status_code == 200
        assert client.patch("/api/v1/users/me", headers=headers, json={"nickname": nickname}).status_code == 200
    a_response = client.get("/api/v1/users/me")
    b_response = client.get("/api/v1/users/me", headers=b_headers)
    assert a_response.status_code == b_response.status_code == 200
    assert a_response.json()["userID"] == str(USER_A)
    assert a_response.json()["nickname"] == "User A"
    assert b_response.json()["userID"] == str(USER_B)
    assert b_response.json()["nickname"] == "User B"
    assert a_response.json()["userID"] != b_response.json()["userID"]
    with psycopg.connect(url) as connection:
        assert connection.execute(
            'SELECT "userID", "nickname" FROM public.user_profile ORDER BY "userID"',
        ).fetchall() == [(USER_A, "User A"), (USER_B, "User B")]


def test_sql_get_missing_user_does_not_return_existing_profile(user_sql):
    client, url = user_sql
    client.post("/api/v1/users/me/initialize")
    client.patch("/api/v1/users/me", json={"nickname": "Only A"})
    response = client.get("/api/v1/users/me", headers={"Authorization": "Bearer test-user-b"})
    assert response.status_code == 404
    assert response.json() == {"detail": "User profile not found"}
    a_response = client.get("/api/v1/users/me")
    assert a_response.json()["userID"] == str(USER_A)
    assert a_response.json()["nickname"] == "Only A"
    with psycopg.connect(url) as connection:
        assert connection.execute('SELECT "userID" FROM public.user_profile').fetchall() == [(USER_A,)]


@pytest.mark.parametrize("operation", ["initialize", "patch"])
def test_sql_response_model_validation_failure_rolls_back(user_sql, monkeypatch, caplog, operation):
    client, url = user_sql
    if operation == "patch":
        client.post("/api/v1/users/me/initialize")
        client.patch("/api/v1/users/me", json={"nickname": "Before"})
    with psycopg.connect(url, row_factory=dict_row) as connection:
        before = connection.execute('SELECT * FROM public.user_profile').fetchall()
    validated_rows = []

    class RejectedProfile(UserProfile):
        @model_validator(mode="after")
        def reject_response(self):
            # Deliberately inject a real Pydantic validation error after successful SQL.
            validated_rows.append(self.model_dump())
            raise ValueError("private response validation failure")

    monkeypatch.setattr(users_repository, "UserProfile", RejectedProfile)
    response = (client.post("/api/v1/users/me/initialize") if operation == "initialize"
                else client.patch("/api/v1/users/me", json={"nickname": "After"}))
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert len(validated_rows) == 1
    assert validated_rows[0]["userID"] == USER_A
    assert validated_rows[0]["nickname"] == (None if operation == "initialize" else "After")
    assert "private response validation failure" not in response.text + caplog.text
    with psycopg.connect(url, row_factory=dict_row) as connection:
        after = connection.execute('SELECT * FROM public.user_profile').fetchall()
    # A fresh independent connection must see no INSERT or nickname UPDATE committed.
    assert after == before


def test_sql_concurrent_http_initialization(user_sql):
    _client, url = user_sql
    barrier = Barrier(8)
    def initialize(_):
        barrier.wait(timeout=10)
        with TestClient(app, headers=AUTH_HEADERS) as client:
            response = client.post("/api/v1/users/me/initialize")
            assert response.status_code == 200
            return response.json()
    with ThreadPoolExecutor(max_workers=8) as executor:
        profiles = list(executor.map(initialize, range(8)))
    assert all(profile == profiles[0] for profile in profiles)
    with psycopg.connect(url) as connection:
        assert connection.execute("SELECT count(*) FROM public.user_profile").fetchone()[0] == 1


def test_sql_initialization_sees_concurrent_uncommitted_winner(user_sql):
    _client, url = user_sql
    settings = Settings(database_url=url)
    started = Event()
    def initialize():
        started.set()
        return UserRepository(settings).initialize(USER_A)
    with psycopg.connect(url) as winner:
        winner.execute('INSERT INTO public.user_profile ("userID", "nickname") VALUES (%s, %s)', (USER_A, "winner"))
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(initialize)
            assert started.wait(timeout=5)
            # Wait for the losing INSERT to actually block on the winner, not just start.
            with psycopg.connect(url, autocommit=True) as observer:
                import time
                deadline = time.monotonic() + 4
                blocked = False
                while time.monotonic() < deadline:
                    blocked = observer.execute("""SELECT EXISTS (SELECT 1 FROM pg_stat_activity
                        WHERE datname = current_database() AND wait_event_type = 'Lock'
                        AND query LIKE 'INSERT INTO public.user_profile%')""").fetchone()[0]
                    if blocked:
                        break
                    time.sleep(0.02)
            winner.commit()
            profile = future.result(timeout=10)
    assert blocked and profile["nickname"] == "winner"


@pytest.mark.parametrize("failure", ["database", "application"])
def test_sql_write_rollback_and_close(user_sql, failure):
    client, url = user_sql
    client.post("/api/v1/users/me/initialize")
    expected = DatabaseQueryError if failure == "database" else RuntimeError
    with pytest.raises(expected):
        with write_connection(Settings(database_url=url)) as connection:
            assert connection.execute("SHOW transaction_isolation").fetchone()["transaction_isolation"] == "read committed"
            assert connection.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] == "off"
            assert connection.execute("SHOW statement_timeout").fetchone()["statement_timeout"] == "5s"
            assert connection.execute("SHOW lock_timeout").fetchone()["lock_timeout"] == "5s"
            connection.execute('UPDATE public.user_profile SET "nickname" = %s WHERE "userID" = %s', ("rollback", USER_A))
            if failure == "database":
                connection.execute('UPDATE public.user_profile SET "requestVersion" = -1 WHERE "userID" = %s', (USER_A,))
            else:
                raise RuntimeError("application failed")
    assert connection.closed
    assert client.get("/api/v1/users/me").json()["nickname"] is None


def test_sql_commit_close_and_parameterized_nickname(user_sql):
    client, url = user_sql
    client.post("/api/v1/users/me/initialize")
    nickname = "'; DROP TABLE user_profile;--"
    assert client.patch("/api/v1/users/me", json={"nickname": nickname}).json()["nickname"] == nickname
    with write_connection(Settings(database_url=url)) as connection:
        connection.execute('UPDATE public.user_profile SET "nickname" = %s WHERE "userID" = %s', ("committed", USER_A))
    assert connection.closed
    assert client.get("/api/v1/users/me").json()["nickname"] == "committed"


def test_sql_foreign_key_failure_is_safe(user_sql, mock_auth, caplog):
    import httpx
    client, url = user_sql
    mock_auth["handler"] = lambda _: httpx.Response(200, json={"id": str(uuid4()), "is_anonymous": False})
    response = client.post("/api/v1/users/me/initialize")
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert "foreign key" not in response.text + caplog.text
    with psycopg.connect(url) as connection:
        assert connection.execute("SELECT count(*) FROM public.user_profile").fetchone()[0] == 0


@pytest.mark.parametrize("statement", [
    'INSERT INTO public.user_profile ("userID") VALUES (%s)',
    'UPDATE public.user_profile SET "nickname" = \'forbidden\' WHERE "userID" = %s',
    'INSERT INTO public.user_like ("userID", "performanceID") VALUES (%s, \'r1\')',
    'UPDATE public.user_like SET "performanceID" = \'r2\' WHERE "userID" = %s',
    'DELETE FROM public.user_like WHERE "userID" = %s',
])
def test_sql_authenticated_direct_writes_denied(user_sql, statement):
    _client, url = user_sql
    with psycopg.connect(url) as connection:
        connection.execute("SET LOCAL ROLE authenticated")
        connection.execute("SELECT set_config('request.jwt.claim.sub', %s, true)", (str(USER_A),))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute(statement, (USER_A,))
        connection.rollback()


def test_sql_existing_owner_rls_and_anon_denial(user_sql):
    _client, url = user_sql
    repository = UserRepository(Settings(database_url=url))
    repository.initialize(USER_A)
    repository.initialize(USER_B)
    with psycopg.connect(url) as connection:
        for user_id in (USER_A, USER_B):
            connection.execute('INSERT INTO public.user_like ("userID", "performanceID") VALUES (%s, \'r1\')', (user_id,))
            connection.execute('INSERT INTO public.user_era_embedding ("userID", "eraGroup") VALUES (%s, \'baroque\')', (user_id,))
            connection.execute('INSERT INTO public.user_explored_work VALUES (%s, \'c1\')', (user_id,))
        connection.commit()
        for user_id in (USER_A, USER_B):
            connection.execute("SET LOCAL ROLE authenticated")
            connection.execute("SELECT set_config('request.jwt.claim.sub', %s, true)", (str(user_id),))
            for table in ("user_profile", "user_like", "user_era_embedding", "user_explored_work"):
                assert connection.execute(f'SELECT "userID" FROM public.{table}').fetchall() == [(user_id,)]
            assert connection.execute("SELECT count(*) FROM public.composer").fetchone()[0] == 1
            connection.rollback()
        connection.execute("SET LOCAL ROLE authenticated")
        connection.execute("SELECT set_config('request.jwt.claim.sub', '', true)")
        assert connection.execute("SELECT * FROM public.user_profile").fetchall() == []
        connection.rollback()
        connection.execute("SET LOCAL ROLE anon")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute("SELECT * FROM public.user_profile")
        connection.rollback()


def test_sql_existing_explored_work_write_policies(user_sql):
    _client, url = user_sql
    repository = UserRepository(Settings(database_url=url))
    repository.initialize(USER_A)
    repository.initialize(USER_B)
    with psycopg.connect(url) as connection:
        connection.execute("SET LOCAL ROLE authenticated")
        connection.execute("SELECT set_config('request.jwt.claim.sub', %s, true)", (str(USER_A),))
        connection.execute('INSERT INTO public.user_explored_work VALUES (%s, \'c1\')', (USER_A,))
        connection.commit()
        connection.execute("SET LOCAL ROLE authenticated")
        connection.execute("SELECT set_config('request.jwt.claim.sub', %s, true)", (str(USER_A),))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute('INSERT INTO public.user_explored_work VALUES (%s, \'c1\')', (USER_B,))
        connection.rollback()
        connection.execute("SET LOCAL ROLE authenticated")
        connection.execute("SELECT set_config('request.jwt.claim.sub', %s, true)", (str(USER_B),))
        assert connection.execute('DELETE FROM public.user_explored_work WHERE "userID" = %s', (USER_A,)).rowcount == 0
        connection.rollback()
        connection.execute("SET LOCAL ROLE authenticated")
        connection.execute("SELECT set_config('request.jwt.claim.sub', %s, true)", (str(USER_A),))
        assert connection.execute('DELETE FROM public.user_explored_work WHERE "userID" = %s', (USER_A,)).rowcount == 1
        connection.rollback()


@pytest.mark.parametrize("url", [None, "", "not a database URL", "postgresql://test@127.0.0.1:1/none_test"])
def test_write_connection_configuration_errors(url):
    with pytest.raises(DatabaseUnavailable):
        with write_connection(Settings(database_url=url)):
            pytest.fail("must not yield an unavailable connection")
