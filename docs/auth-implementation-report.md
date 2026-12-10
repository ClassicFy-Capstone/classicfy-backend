# 2단계 인증·사용자 프로필 구현 및 검증 보고

> **과거 시점의 기록(2단계).** 아래 내용은 작성 당시 코드와 환경 기준이다. 최신 상태는 [README](../README.md)를 본다.

검증일: 2026-11-29. 실제 Supabase 접속 없이 Mock Auth 및 폐기 가능한 로컬 PostgreSQL로 수행했습니다. 최종 검토에서 발견된 Medium 4건의 승인된 수정과 추가 회귀 테스트를 반영한 결과입니다.

## 1. 작업 시작 기준

- 브랜치: `work` (Codex 내부 작업 브랜치, main에 직접 작업하지 않음).
- HEAD: `1bd720c46fb5b45dffad339d963f2f5c84f9143f`.
- `git fetch origin main` 후 `origin/main`도 동일한 커밋임을 확인했습니다.
- 시작 시 working tree는 깨끗했습니다. 원격 작업 브랜치 예정 이름 `feat/auth-user-profile`로의 전환·push는 수행하지 않았습니다.
- AGENTS.md, pyproject.toml, ERD XLSX, 기존 API·DB 문서, 초기 마이그레이션, 기존 src 및 테스트/격리 PostgreSQL 방식을 검토했습니다.

## 2. 추가·수정 파일

수정 11개:

| 파일 | 변경 |
| --- | --- |
| `.env.example` | 비밀 값 없는 Auth 변수 안내 |
| `README.md` | 인증·프로필·테스트 실행 안내 갱신 |
| `docs/catalog-api.md` | 인증 요구 및 오류 코드 안내 |
| `pyproject.toml` | 기존 테스트 의존성 HTTPX를 런타임 의존성으로 이동 |
| `src/classicfy_backend/config.py` | 프로젝트 URL 및 SecretStr Publishable Key 설정 |
| `src/classicfy_backend/db.py` | 기존 읽기 연결 유지, 별도 쓰기 연결 추가 |
| `src/classicfy_backend/main.py` | 프로필 라우터, 입력값을 재출력하지 않는 422 오류 처리 |
| `src/classicfy_backend/routers/catalog.py` | 공통 인증 의존성 및 OpenAPI 오류 정의 |
| `tests/test_catalog.py` | 인증된 기존 계약 테스트, OpenAPI 검증 갱신 |
| `tests/test_catalog_sql.py` | Mock Auth를 통과하는 기존 실제 SQL 테스트 |
| `tests/test_health.py` | 공개 health와 인증 후 DB 오류·내부 오류 검증 |

추가 10개:

| 파일 | 내용 |
| --- | --- |
| `src/classicfy_backend/auth.py` | 원격 Auth 검증 및 인증 사용자 UUID 의존성 |
| `src/classicfy_backend/repositories/users.py` | 인증 UUID로 한정한 프로필 SQL, commit 전 쓰기 응답 모델 검증 |
| `src/classicfy_backend/routers/users.py` | 프로필 API 3개 |
| `src/classicfy_backend/schemas/users.py` | NULL 원소를 허용하는 응답 타입, 닉네임 NUL 거부 및 기존 검증 |
| `tests/conftest.py` | 실제 클라이언트를 유지하고 HTTPTransport 전송만 모의하는 Auth fixture |
| `tests/test_auth.py` | 인증/장애/기밀 정보/OpenAPI 검증 |
| `tests/test_users.py` | 프로필 API 계약 및 사용자 선택 공격 검증 |
| `tests/test_users_sql.py` | 전체 초기 마이그레이션·실제 SQL·동시성·RLS 검증 |
| `docs/auth-api.md` | API 명세·설정·실행 방법·후속 실제 환경 검증 절차 |
| `docs/auth-implementation-report.md` | 본 보고서 |

## 3. 인증 방식

HTTP Bearer 헤더를 검증하고 `GET /auth/v1/user`에 Publishable Key와 사용자 토큰을 전달합니다. 200 응답의 UUID와 boolean 익명 여부를 확인합니다. 검증되지 않은 JWT payload, 요청의 userID, 공유 SDK 세션은 사용하지 않습니다. 누락/비정상 헤더·알려진 토큰 거부는 401 및 `WWW-Authenticate: Bearer`, 익명 사용자는 403, Auth 설정·timeout·장애·신뢰할 수 없는 응답은 503입니다.

GoTrue의 초기 오류 형식(`error_code`)과 2024-01-01 형식(문자열 `code`) 모두 검증했습니다. 공식 공개 소스와 대조했으며 실제 프로젝트에 요청하지 않았습니다. HTTPX의 단계별 timeout은 5초이고 redirect/환경 proxy 사용은 비활성화했습니다. 토큰·키·외부 오류 원문을 응답/애플리케이션 로그에 출력하지 않습니다.

## 4. 신규 API

| API | 동작 | 정상 응답 |
| --- | --- | --- |
| `POST /api/v1/users/me/initialize` | body 없이 최초 생성 또는 기존 프로필 반환 | 항상 200 |
| `GET /api/v1/users/me` | 자기 프로필 조회, 미존재 시 404, 자동 생성 안 함 | 200 |
| `PATCH /api/v1/users/me` | `{"nickname":"Classic Lover"}`, 자기 닉네임만 수정, 미존재 시 404 | 200 |

공통 응답은 `userID`, `nickname`, `isEraColdStart`, `eraKeyword`뿐입니다. `eraKeyword`는 `list[list[str | None]] | None`이며 기존 SQL NULL 원소를 보존합니다. 닉네임은 앞뒤 공백 제거 후 1~30자이며 null·누락·빈 값·추가 필드·U+0000(NUL)은 422입니다. 한글·Unicode를 허용합니다. Swagger Bearer 인증 입력도 선언했습니다. 상세 예시와 오류 명세는 [인증·프로필 API 문서](auth-api.md)를 참고하세요.

## 5. DB 접근 및 트랜잭션

- 모든 사용자 SQL에 인증 UUID를 parameter로 전달합니다. PATCH는 nickname만 SET합니다.
- 기존 `read_connection`: `REPEATABLE READ, READ ONLY`, 연결/statement timeout 5초 유지.
- 신규 `write_connection`: `READ COMMITTED, READ WRITE`, 연결/statement/lock timeout 5초. 성공 commit, DB/애플리케이션 예외 rollback, 연결 종료.
- 초기화: UUID만 INSERT, `ON CONFLICT DO NOTHING` 후 별도 SELECT. READ COMMITTED에서 동시 승자의 commit을 새 statement snapshot으로 읽습니다. PK로 단일 행을 보장하고 기존 nickname/Cold Start/키워드/requestVersion을 보존합니다.
- 초기화·PATCH의 SQL 결과는 쓰기 트랜잭션 안에서 `UserProfile.model_validate(...).model_dump()`로 검증합니다. 이 사전 검증의 실패는 commit 전에 예외를 발생시켜 rollback됩니다. commit 후 FastAPI의 응답 직렬화나 네트워크 전송 실패까지 rollback을 보장하지는 않습니다.
- migration, 스키마, RLS, 제약, 실제 역할·GRANT는 변경하지 않았습니다.

## 6. 자동화 테스트 명령과 결과

구현 전 기준: `.venv/bin/python -m pytest -q` → **14 passed, 4 skipped**. 격리 DB 미설정에 따른 기존 카탈로그 SQL 4개 skip입니다.

최종 검토 전 전체 테스트는 113개였으며 재검토 시에도 113개가 통과했습니다. 이번 수정에서 기존 테스트를 삭제하지 않고 9개 사례를 추가하고 Auth 전송 fixture를 개선했습니다. 최종 전체 실행:

```bash
CLASSICFY_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:55432/classicfy_test \
  .venv/bin/python -m pytest -q
```

결과: **122 passed, 0 skipped, 1 warning (2.94초)**.

| 테스트 파일 | 통과 |
| --- | ---: |
| `test_auth.py` | 57 |
| `test_users.py` | 22 |
| `test_users_sql.py` | 25 (실제 PostgreSQL 21 + DB 설정 오류 4) |
| `test_catalog.py` | 9 |
| `test_catalog_sql.py` | 4 |
| `test_health.py` | 5 |
| 합계 | 122 |

DB 미설정 실행:

```bash
.venv/bin/python -m pytest -q
```

결과: **97 passed, 25 skipped, 1 warning (1.50초)**. 카탈로그 SQL 4개와 프로필 PostgreSQL 테스트 21개가 의도대로 skip되었습니다. DB 설정 오류 4개는 DB 없이 실행됩니다.

경고 1개는 Starlette 1.10.0이 httpx2 미설치 시 HTTPX 호환 경로를 사용하는 데 따른 deprecation 안내입니다. 현재 기능 장애는 아니며 이번 수정에서 의존성을 변경하지 않았습니다. `.venv/bin/python -m pip check`는 `No broken requirements found.`였고 `git diff --check`도 통과했습니다. 향후 테스트 의존성/지원 버전 관리는 별도로 검토할 수 있습니다.

## 7. 격리 PostgreSQL 통합 검증

Docker `pgvector/pgvector:0.8.2-pg17`, PostgreSQL 17.10, pgvector 0.8.2를 사용했습니다. 루프백 `127.0.0.1:55432`의 전용 `classicfy_test` DB만 연결했습니다. 자격 증명 없는 trust 설정은 이 폐기 가능한 루프백 테스트 인스턴스에 한정합니다.

프로필 테스트는 로컬 `auth.users`, `auth.uid()` 및 Supabase 역할을 모의한 뒤 **초기 마이그레이션 전체를 변경 없이 적용**했습니다. 실제 SQL로 기본값, 반복 초기화, 기존 데이터 보존, requestVersion 보존, 한글 수정, SQL 문자열 안전 처리, FK 실패 은폐 및 rollback을 검증했습니다. DB 오류와 애플리케이션 오류 모두 쓰기 rollback 및 연결 종료를 확인했고 성공 commit도 확인했습니다.

추가 검증에서 psycopg가 `[[null], ["baroque"], ["romantic"]]`을 `[[None], ["baroque"], ["romantic"]]`으로 반환함을 확인했습니다. 초기화·GET·PATCH 모두 200이며 NULL 원소와 다른 프로필 값을 보존합니다. NUL 닉네임은 422 후 전체 DB 행이 동일합니다. 초기화 및 PATCH 각각에서 SQL 성공 후 테스트용 모델 subclass가 실제 Pydantic 오류를 발생시키도록 하자 HTTP 500과 함께 INSERT/UPDATE가 rollback되었습니다. 새 독립 DB 연결로 행 부재 또는 기존 행 전체 보존을 확인했습니다.

8개 HTTP 동시 초기화 요청 모두 동일한 200 프로필을 반환하고 행은 하나였습니다. 별도 테스트는 미commit INSERT와 실제 lock 대기를 `pg_stat_activity`로 확인한 후 승자 commit을 진행하여, 후속 SELECT가 기존 nickname을 올바르게 반환하는 것도 확인했습니다.

## 8. 카탈로그 회귀 검증

기존 테스트를 삭제하지 않았고, 인증 의존성을 전역 override하지 않은 채 Mock Auth를 통과시켰습니다. 카탈로그 계약 9개, 카탈로그 실제 SQL 4개, health/오류 처리 5개 모두 통과했습니다. 실제 SQL에서 검색·필터·LIKE escape·정렬·pagination·빈 결과·상세·404·숫자 직렬화·Embedding 비노출을 유지했습니다. 유효한 인증 후 기존 422 처리도 유지합니다.

기존 읽기 연결에서 쓰기 시도가 실패하고 rollback·연결 종료되는 것을 재확인했습니다. `/health`는 모든 Auth/DB 환경 변수가 없어도 200입니다. 네 카탈로그 API와 세 프로필 API의 인증 누락은 각각 401이며 OpenAPI security도 검증했습니다. 카탈로그 Repository/Schema, 초기 마이그레이션, 적재 스크립트, 음악 데이터 파일 변경은 없습니다.

## 9. 사용자 격리와 RLS

- 인증 사용자 A/B의 프로필을 독립 생성하고 서로 다른 nickname을 지정해 A/B 각각의 GET이 자기 userID와 nickname을 반환함을 실제 API·SQL에서 검증했습니다. A만 존재할 때 인증된 B의 GET은 404이며 A의 행만 유지됩니다. A의 닉네임 수정이 B를 변경하지 않는 기존 검사도 유지했습니다.
- PATCH body의 다른 UUID는 추가 필드로 422이며 Query/초기화 body UUID는 인증 사용자 선택에 영향을 주지 않습니다. 다른 사용자를 지정하는 프로필 경로는 없습니다.
- 일반 authenticated 역할의 user_profile INSERT/UPDATE와 user_like INSERT/UPDATE/DELETE가 PostgreSQL 권한 오류로 차단되었습니다.
- user_profile/user_like/user_era_embedding/user_explored_work SELECT는 auth.uid()에 해당하는 자기 행만 반환했습니다. 사용자 UUID가 없으면 프로필 행은 보이지 않고 anon의 직접 SELECT는 차단되었습니다.
- 기존 user_explored_work 정책에서 자기 INSERT/DELETE 허용, 다른 사용자 INSERT 거부 및 다른 사용자 행 DELETE 불가도 확인했습니다.

이는 **로컬 PostgreSQL의 실제 RLS/GRANT 검증**입니다. auth.uid()·Auth 테이블·역할을 로컬 모의했으므로 실제 Supabase Auth, Data API, 프로젝트 설정에 대한 종단 검증은 아닙니다.

## 10. 보안상 주의 사항

Backend DB 역할이 RLS를 우회할 가능성을 전제로 UUID 조건을 강제합니다. 현재 연결은 개발 검증용이고 **운영 전 최소 권한 DB 역할을 확정**해야 합니다. 실제 역할·GRANT는 변경하지 않았습니다. 토큰·Publishable Key는 사용자 세션과 공유하지 않으며 관리자 API Key나 JWT 서명 비밀키를 요구하지 않습니다. 외부 오류와 입력값 재출력을 감추는 테스트가 포함됩니다. 배포 시 웹 서버/프록시 로그도 Authorization을 기록하지 않도록 별도 점검해야 합니다.

## 11. 기존 문서 불일치와 구현 결정

- README/카탈로그 문서의 “인증 미구현”은 이번 구현으로 갱신했습니다.
- `docs/db-setup-plan.md`의 “ERD·자료 미확보”와 AGENTS.md의 카탈로그 개발 상태 문구는 과거 단계 상태입니다. 현재 저장소의 ERD·초기 마이그레이션·기존 코드 및 요청 명세를 기준으로 구현했으며 과거 계획·개발 규칙을 수정하지 않았습니다.
- ERD의 시대 약칭 대신 승인된 세 코드와 순서를 그대로 사용했습니다.
- 마이그레이션 주석의 service_role Backend 쓰기와 현재 PostgreSQL 직접 접속 방식은 구분해야 합니다. 이번 Auth 호출에는 Publishable Key만 사용하고 실제 DB 역할은 건드리지 않았습니다.
- 기존에 있던 HTTPX를 런타임으로 이동해 공식 SDK 추가 없이 최소 변경으로 HTTP 검증을 구현했습니다.
- HTTPS 원점만 허용하고, 익명 여부가 불명확하거나 nil UUID인 성공 응답도 검증 불가로 503 처리했습니다. 원인 불명 upstream 거부도 설정 오류와 구분할 수 없어 503입니다.
- 닉네임 길이는 Unicode 코드 포인트 기준입니다. 초기화에 body를 정의하지 않아 전달된 임의 body는 사용하지 않으며, Query도 사용자 선택에 쓰지 않습니다.
- 입력 검증 422에서 `input`/`ctx`를 제거하는 공통 핸들러를 추가했습니다. 기존 상태 코드와 오류 위치/종류/메시지는 유지합니다.
- 기존 DB 연결 오류 문구 `Catalog database unavailable`는 공통 handler의 호환성을 위해 유지했습니다.

## 12. 미검증 항목과 남은 작업

실제 Supabase 접속, 테스트 계정 생성, 실제 JWT 서명·만료·타 프로젝트 검증, 실제 Supabase 역할/RLS/Data API 검증, Android SDK 연동, 운영 DB 접속 역할 점검은 수행하지 않았습니다. 실제 Dashboard의 회원가입 허용·익명 로그인·이메일 인증 값은 여전히 미확인입니다. 전달받은 기존 Auth 설정을 재조회하거나 변경하지 않았습니다.

별도 승인 후 [실제 환경 검증 절차](auth-api.md#실제-환경의-후속-검증과-운영-전-작업)를 진행해야 합니다. 좋아요/Cold Start 계산/AI/Embedding/추천/AWS 배포는 구현하지 않았습니다. Commit·Push·PR 생성·main 병합도 수행하지 않았으며 검토 후 별도 승인이 필요합니다.

## 13. Git 상태 및 변경 요약

작업 완료 시 `work` 브랜치와 기준 HEAD를 유지합니다. 수정 파일 11개(`M`), 신규 파일 10개(`??`), staged 변경 없음입니다. 비밀 값·운영 데이터·마이그레이션 변경 없이 인증·프로필 API·관련 테스트·문서만 작업 트리에 남깁니다. `git diff --check`가 통과했습니다.

변경 내용은 본 보고서 2항의 21개 파일입니다. 실제 Supabase와 무관한 로컬 가상환경은 `.gitignore`로 제외됩니다. 격리 테스트 DB의 테이블·역할은 fixture가 정리하며 사용한 Docker 컨테이너도 검증 후 종료합니다.

## 14. 최종 검토 Medium 4건 수정 및 재검증

이번 승인 범위에서 수정한 파일은 기존 21개 중 다음 8개입니다. 새 파일을 더 추가하거나 의존성을 변경하지 않았습니다.

| 파일·주요 위치 | 수정 |
| --- | --- |
| `src/classicfy_backend/schemas/users.py:11` | eraKeyword NULL 원소 허용 |
| `src/classicfy_backend/schemas/users.py:21` | nickname U+0000 거부 |
| `src/classicfy_backend/repositories/users.py:29`, `:46` | 초기화·PATCH의 commit 전 응답 모델 검증 |
| `tests/conftest.py:31` | 실제 Auth factory를 유지하고 전송 계층만 모의 |
| `tests/test_auth.py:36`, `:48` | 실제 클라이언트 설정 및 다른 호스트의 Location 검증 |
| `tests/test_users.py:72` | 기존 입력 거부 테스트에 NUL 사례 추가 |
| `tests/test_users_sql.py:114`, `:145`, `:167`, `:187`, `:202` | NULL 왕복·NUL 보존·A/B GET·미생성 B·모델 검증 rollback 테스트 |
| `docs/auth-api.md`, `docs/auth-implementation-report.md` | 응답 타입·입력 정책·트랜잭션 한계·실제 결과 갱신 |

위 표는 8개 파일이며 schemas/users.py의 두 변경은 같은 파일입니다.

### 문제별 수정 전후

| Medium 문제 | 수정 전 재현 | 수정 후 검증 |
| --- | --- | --- |
| eraKeyword NULL 원소 | DB가 허용하는 NULL 원소에서 초기화·GET·PATCH가 500. PATCH nickname은 이미 commit됨 | `list[list[str \| None]] \| None`으로 수정하여 세 API 모두 200, SQL NULL 보존. 쓰기 응답 모델 검증 실패는 commit 전 rollback |
| nickname NUL | `A\u0000B`가 입력 검증 후 DB에서 500 | 입력 단계 422. nickname/requestVersion/Cold Start/키워드 포함 전체 행 보존 |
| GET 격리 테스트 공백 | UUID 조건 없는 GET을 별도 프로세스에 주입해도 기존 SQL 테스트 19개 통과 | A/B 각각의 userID·nickname 및 A만 존재할 때 B의 404 검증. 동일 오류 주입 시 신규 테스트 2개 모두 실패하여 감지 |
| Auth factory 테스트 공백 | factory를 통째로 fixture가 교체해 실제 생성 로직 오류를 놓침 | 실제 factory 실행. 보안 설정·Header·302 Location 검증. 잘못된 생성 설정을 주입하면 신규 테스트 실패 |

### 추가·개선 테스트

- `test_sql_nullable_keyword_elements_round_trip`: 실제 psycopg의 NULL 원소 표현과 초기화/GET/PATCH 응답 및 DB 행 보존.
- `test_sql_nul_nickname_rejected_without_changing_profile`: 422 이후 전체 DB 행 보존.
- `test_invalid_profile_updates`의 NUL 사례: 기존 nickname 검증과 추가 필드 거부 정책 유지.
- `test_sql_get_profiles_are_isolated`: 각 사용자 토큰으로 독립된 userID·nickname 반환.
- `test_sql_get_missing_user_does_not_return_existing_profile`: A만 생성된 상태의 B GET은 404, 자동 생성 없음.
- `test_sql_response_model_validation_failure_rolls_back[initialize/patch]`: 실제 쓰기 SQL 성공 후 Pydantic 검증 오류를 주입하고 독립 연결에서 rollback 확인.
- `test_production_auth_client_security_settings`: 실제 생성된 클라이언트의 redirect/proxy 차단 및 connect/read/write/pool 각 5초.
- `test_redirect_does_not_forward_authentication`: 302 및 다른 호스트의 Location에도 첫 호스트 요청 한 번만 발생하며 안전한 503 반환.
- 기존 Auth 오류·Header·쿠키·기밀 정보 테스트도 새 전송 fixture로 실제 factory를 거치도록 개선했습니다.

### 테스트가 오류를 감지하는지 확인한 별도 프로세스 검증

아래는 정상 코드의 실패가 아니라 **의도적으로 잘못된 동작을 주입했을 때의 예상된 테스트 실패**입니다. 임시 변경은 Python 프로세스 메모리에만 존재했고 저장소 파일은 수정하지 않았습니다. 모든 HTTP 전송은 계속 모의했습니다.

| 임시 오류 | 실행한 검사 | 감지 결과 |
| --- | --- | --- |
| GET에서 인증 UUID 조건 제거, 첫 프로필 반환 | 신규 GET 격리·B 미생성 검사 | 2 failed, pytest exit 1 |
| factory에서 follow_redirects=True | 보안 설정·302 Location 검사 | 2 failed, pytest exit 1 |
| factory에서 trust_env=True | 보안 설정 검사 | 1 failed, pytest exit 1 |
| factory에서 timeout=None | 보안 설정·실제 요청 timeout 검사 | 2 failed, pytest exit 1 |

각 하위 프로세스가 예상대로 exit 1인지 확인한 검증 실행은 성공했습니다. 실제 작업 트리의 정상 코드로 실행한 전체 테스트는 6항의 **122 passed**입니다. 추가 경계 조건은 기존 113개에 포함되지 않았으므로 이전 통과 결과만으로 네 문제가 해소되었다고 판단하지 않았습니다.

### 유지한 범위·남은 사항·PR 판단

이번 수정에서 DB 스키마/마이그레이션/RLS/GRANT/카탈로그 데이터, 인증 방식/엔드포인트/서명 방식, 닉네임 길이, Query 및 initialize body의 userID 무시 정책, Swagger 공개 정책, SMTP/Android/좋아요/Embedding/운영 DB 역할은 변경하지 않았습니다. `auth.py`의 인증 구현과 `db.py`의 트랜잭션 구조도 그대로 유지했습니다. Starlette deprecation 경고 대응을 위한 의존성 변경도 없습니다.

승인된 Medium 4건은 수정하고 실제 실패 조건을 검증했습니다. 이번 재검증에서 추가로 확인된 미해결 기능 문제는 없습니다. 실제 Supabase 인증·JWT 암호학적 검증·실제 프로젝트 RLS·Dashboard 설정·운영 최소 권한 역할은 여전히 미검증이며 별도 승인 후 점검해야 합니다. 이번 수정은 모든 HTTP 실패에서 DB rollback을 보장하지 않으며 사전 응답 모델 검증 실패에 한정해 rollback을 확인했습니다.

코드 및 격리 테스트 기준으로는 검토 후 PR 생성 가능한 상태입니다. 실제 Supabase 종단 검증은 PR의 미검증 항목으로 명시해야 하며 운영 배포 준비 완료를 의미하지 않습니다. 현재 work 브랜치 및 기준 커밋을 유지하며 Commit/Push/PR 생성/main 병합은 아직 수행하지 않았습니다.
