# 인증 및 사용자 프로필 API

## 인증 구조

Android는 Supabase Auth SDK로 회원가입·이메일 인증·로그인·토큰 갱신을 처리하고 FastAPI에 `Authorization: Bearer <ACCESS_TOKEN>`을 전달합니다. FastAPI는 매 요청마다 설정된 프로젝트의 `GET /auth/v1/user`를 HTTPX로 호출합니다. `apikey`에는 Publishable Key, `Authorization`에는 요청자의 Access Token을 전달합니다. 성공 응답의 UUID와 명시적인 boolean `is_anonymous`를 확인하며 익명 사용자는 차단합니다. UUID가 없거나 잘못되었거나 nil UUID이면 503입니다. 익명 여부가 누락되거나 boolean이 아니어도 503입니다.

JWT payload를 디코딩하여 식별하지 않고 JWKS 로컬 검증도 하지 않습니다. ES256/과거 HS256 서명 검증은 Auth 서버에 맡깁니다. 자체 회원가입·로그인·비밀번호 저장·Refresh Token 발급은 없습니다. 관리자 Secret Key, service_role API Key, JWT 서명 비밀키가 필요하지 않습니다.

각 Auth 호출은 별도 클라이언트를 사용하며 토큰·쿠키·사용자 세션을 요청 간 공유하지 않습니다. 연결·읽기·쓰기·pool timeout은 각각 5초이고 redirect와 환경 proxy 사용은 비활성화합니다. 이 제한은 HTTP 단계별 timeout이며 전체 요청의 절대 5초 기한은 아닙니다. 재시도·인증 결과 캐시는 없습니다.

## 환경 변수와 Swagger

| 변수 | 용도 |
| --- | --- |
| `CLASSICFY_DATABASE_URL` | 서버 전용 PostgreSQL 접속 문자열, `SecretStr` |
| `CLASSICFY_SUPABASE_URL` | 프로젝트 HTTPS 원점 URL. 경로·query·fragment·사용자 정보 불허 |
| `CLASSICFY_SUPABASE_PUBLISHABLE_KEY` | Publishable Key, `SecretStr` |

실행 환경에서 변수를 주입합니다. `.env.example`은 이름만 안내하며 Settings는 `.env`를 자동 로드하지 않습니다. 실제 자격 증명이나 토큰을 저장소·로그에 기록하지 않습니다. `/health`에는 설정이 필요하지 않습니다. 인증이 필요한 요청에 헤더가 없으면 설정 여부와 관계없이 401입니다.

`/docs` → **Authorize** → Supabase Auth로 발급받은 Access Token만 입력합니다(`Bearer ` 접두사는 UI가 붙임). 이후 카탈로그 및 사용자 API를 실행할 수 있습니다. OpenAPI에 HTTP Bearer security scheme이 선언되어 있고 `/health`는 제외됩니다.

## API 명세

세 API 모두 인증된 UUID만 사용합니다. Path·Query·Body의 userID는 사용자 선택 근거가 될 수 없습니다. 초기화 API는 요청 body를 정의하지 않으며 전달된 body/query는 사용자 선택에 사용되지 않습니다. PATCH의 추가 body 필드는 422입니다.

| 메서드·경로 | 요청 | 성공 | 프로필 없음 |
| --- | --- | --- | --- |
| `POST /api/v1/users/me/initialize` | body 불필요 | 최초·반복 모두 200, 현재 프로필 | DB 기본값으로 생성 |
| `GET /api/v1/users/me` | body 없음 | 200, 현재 프로필 | 404, 생성하지 않음 |
| `PATCH /api/v1/users/me` | `{"nickname":"Classic Lover"}` | 200, 수정된 프로필 | 404 |

공통 응답 예시(예시 UUID는 자격 증명이 아님):

```json
{
  "userID": "550e8400-e29b-41d4-a716-446655440000",
  "nickname": null,
  "isEraColdStart": [0, 0, 0],
  "eraKeyword": null
}
```

시대 순서는 `baroque`, `classical_transition`, `romantic_impressionist`입니다. `eraKeyword`의 응답 타입은 `list[list[str | None]] | None`입니다. PostgreSQL의 nullable 2차원 문자열 배열과 배열 내부 NULL 원소를 그대로 반환합니다. 예를 들어 `[[null], ["baroque"], ["romantic"]]`은 초기화·GET·PATCH 모두에서 같은 구조로 반환되며 빈 문자열 치환이나 원소 삭제를 하지 않습니다. `requestVersion`, 이메일, 비밀번호, 토큰, 인증 메타데이터, Embedding은 응답과 프로필 SELECT에서 제외합니다. 서비스가 저장하는 `eraKeyword` 값의 계산과 형식(3 × 3, 한국어 키워드·null)은 [`era-keyword.md`](era-keyword.md)를 참고하세요.

초기화는 UUID만 INSERT하여 DB 기본값을 사용합니다. 기존 행이 있으면 아무 컬럼도 덮어쓰지 않습니다. 닉네임은 앞뒤 Unicode 공백 제거 후 1~30 Unicode 코드 포인트여야 합니다. 한글·Unicode·이모지를 허용하며 grapheme cluster 개수 기준은 아닙니다. 누락·null·숫자·빈 문자열·공백만 입력·길이 초과는 422입니다. PostgreSQL text에 저장할 수 없는 U+0000(NUL)도 입력 단계에서 422로 거부합니다. 예를 들어 `{"nickname":"A\u0000B"}`는 기존 nickname이나 다른 프로필 컬럼을 변경하지 않습니다. PATCH는 nickname만 받으며 `userID`, `isEraColdStart`, `eraKeyword`, `requestVersion`, `embedding`, `abInitialEmbedding`을 포함한 모든 추가 필드를 거부합니다. 수정 SQL은 nickname만 SET합니다.

## 오류 처리

| 상태 | 의미 |
| --- | --- |
| 401 | 토큰 누락, 잘못된/중복 Authorization 헤더, Auth 서버의 알려진 토큰 거부. `WWW-Authenticate: Bearer` 포함 |
| 403 | 검증된 익명 Auth 사용자 |
| 404 | `User profile not found` |
| 422 | 닉네임 검증 실패·추가 필드·잘못된 JSON |
| 500 | 안전하게 감춘 SQL/내부 오류: `Internal server error` |
| 503 | Auth 설정 누락·오류·timeout·장애·해석 불가 응답: `Authentication service unavailable`; DB 연결 문제: `Catalog database unavailable`(기존 공통 오류 문구 유지) |

Auth 오류는 GoTrue 초기 응답(`code`: HTTP 숫자, `error_code`: 문자열)과 2024-01-01 응답(`code`: 문자열) 모두 처리합니다. HTTP 401/403과 알려진 코드(`bad_jwt`, `invalid_jwt`, `jwt_expired`, `no_authorization`, `user_not_found`, `session_not_found`, `session_expired`, `user_banned`)가 함께 오면 401입니다. Invalid API key 등 설정 오류와 원인을 판별할 수 없는 upstream 거부는 503으로 닫습니다. 외부 오류 원문은 클라이언트나 애플리케이션 로그에 기록하지 않습니다. API 입력 검증 오류도 입력값과 예외 context를 응답에 재출력하지 않습니다.

## DB 트랜잭션과 권한

카탈로그 및 프로필 GET은 기존 `read_connection`의 `REPEATABLE READ, READ ONLY`를 유지합니다. 프로필 쓰기는 별도 `write_connection`에서 `READ COMMITTED, READ WRITE`를 사용합니다. 연결 timeout 5초, statement timeout 5초, 쓰기 lock timeout 5초입니다. context manager가 성공 시 commit, 예외 시 rollback하고 연결을 닫습니다. 모든 사용자 조건과 닉네임은 parameterized SQL로 전달합니다.

프로필 초기화·닉네임 수정은 SQL 결과에 대해 `UserProfile.model_validate(...).model_dump()`를 **쓰기 트랜잭션 안에서, commit 전에** 수행합니다. 이 사전 모델 검증이 실패하면 예외가 트랜잭션 밖으로 전달되어 INSERT/UPDATE가 rollback되고 HTTP 500의 안전한 오류 응답을 반환합니다. FastAPI의 응답 모델 선언도 유지합니다. 사전 검증을 통과하여 commit된 뒤의 응답 직렬화 오류나 네트워크 전송 실패까지 DB rollback을 보장하는 구조는 아닙니다.

초기화는 `INSERT ... ON CONFLICT ("userID") DO NOTHING` 다음에 **별도 SELECT 문장**을 실행합니다. 동시 INSERT의 승자가 commit하면 충돌 처리 후 READ COMMITTED의 새 statement snapshot에서 해당 행을 읽을 수 있습니다. 한 문장의 INSERT/SELECT CTE는 기존 snapshot 때문에 행을 놓칠 수 있어 사용하지 않습니다. 기존 프로필 내용은 변경하지 않으며 PK가 사용자당 하나의 행을 보장합니다.

모든 사용자 SELECT/UPDATE와 초기화 INSERT에는 검증된 UUID를 명시합니다. Backend DB 역할은 RLS를 우회할 수 있으므로 RLS만으로 소유자 검사를 대체하지 않습니다. 마이그레이션의 authenticated 역할은 프로필/좋아요 SELECT만 허용하고 INSERT/UPDATE는 허용하지 않습니다. 기존 사용자 소유자 RLS와 GRANT는 변경하지 않았습니다.

2026-12-06 운영 배포본은 `postgres` 역할(`BYPASSRLS`)로 접속하며, 최소 권한 PostgreSQL 역할과 필요한 GRANT는 아직 확정하지 않았습니다. 이는 알려진 운영 한계이자 향후 개선 사항입니다([`deployment-record.md`](deployment-record.md) 8절). 마이그레이션 주석의 service_role과 API Key는 PostgreSQL 접속 자격 증명과 구분해야 하며, 이번 인증 구현은 관리자 API Key를 사용하지 않습니다. 실제 DB 역할·GRANT·스키마·마이그레이션 변경은 이번 범위에 없습니다.

## 자동화 테스트

```bash
python -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python -m pytest -q
```

DB 없는 실행에서는 SQL 테스트를 skip합니다. Auth는 실제 `create_auth_client()`를 실행하고 `httpx.HTTPTransport.handle_request`만 대체하여 **서버의 검증 결과를 모의**합니다. 클라이언트 생성 함수를 fixture에서 교체하거나 timeout·redirect·proxy 설정을 재지정하지 않습니다. 따라서 실제 생성된 클라이언트의 보안 설정과 요청 Header를 검증합니다. 모든 외부 HTTP 전송은 모의하며 실제 Supabase 서버나 외부 네트워크에 요청하지 않습니다. 실제 JWT 서명·만료·프로젝트 검증을 실행한 것이 아닙니다. 만료·변조·타 프로젝트 테스트는 Auth 서버가 반환할 거부를 모의합니다. 카탈로그 회귀 테스트도 실제 인증 의존성과 Mock Auth를 통과하며 인증을 전역 override하지 않습니다.

추가 회귀 테스트는 NULL 원소가 있는 eraKeyword의 세 API 왕복, NUL 닉네임 거부 후 전체 행 보존, A/B 각각의 GET 및 B 미생성 시 404, 쓰기 SQL 후 모델 검증 실패 시 INSERT/UPDATE rollback을 확인합니다. 모델 검증 실패 테스트는 테스트용 응답 모델 subclass에서 실제 Pydantic 검증 오류를 발생시킵니다. Auth는 `follow_redirects=False`, `trust_env=False`, connect/read/write/pool timeout 각 5초를 확인하며, 302와 다른 호스트의 Location이 반환되어도 외부 요청이 최초 호스트로 한 번만 발생함을 확인합니다.

전용 로컬 인스턴스 재현 예시(자격 증명 없음, 루프백에서만 trust 허용):

```bash
docker run --detach --rm --name classicfy-auth-postgres-test \
  -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=classicfy_test \
  -p 127.0.0.1:55432:5432 pgvector/pgvector:0.8.2-pg17
docker exec classicfy-auth-postgres-test pg_isready
CLASSICFY_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:55432/classicfy_test \
  .venv/bin/python -m pytest -q
docker stop classicfy-auth-postgres-test
```

`pg_isready`가 준비 완료를 반환한 뒤 실행합니다. 전용 **빈 DB·전용 인스턴스**가 필요합니다. 테스트 URL은 loopback host와 `*_test` DB 이름만 허용합니다. 프로필 테스트는 `auth.users`, `auth.uid()`, `anon`/`authenticated`/`service_role`을 로컬 모의 구성하고 초기 마이그레이션 전체를 그대로 적용합니다. 테이블과 역할 생성 권한이 필요하고 종료 시 테스트 객체를 삭제합니다. 일반 PostgreSQL RLS·GRANT·동시성은 실제 SQL로 검증하지만 실제 Supabase 배포 검증은 아닙니다. 테스트의 관리자 DB 연결은 운영 권한 모델을 의미하지 않습니다.

## 실제 환경의 후속 검증과 운영 전 작업

아래 목록은 **2단계(인증) 작성 당시**의 계획입니다. 이후 실제 Access Token을 사용한 사용자 격리·RLS·직접 쓰기 제한 확인([`likes-implementation-report.md`](likes-implementation-report.md))과 운영 HTTPS 배포([`deployment-record.md`](deployment-record.md))가 이루어졌습니다. 목록 전체를 항목별로 완료 확인한 기록은 없으며, 특히 만료·변조·타 프로젝트 토큰의 실제 응답, Dashboard 가입 설정, 요청 제한·모니터링은 **확인 필요**입니다.

1. Dashboard에서 회원가입 허용, 익명 로그인 허용, 이메일 인증 설정을 확인하고 Android 가입 UX를 확정합니다. 전달받은 Email Provider·ES256·이메일 보안·최소 비밀번호·기본 SMTP 상태는 사전 정보이며 이번에 재확인하지 않았습니다.
2. 테스트용 A/B 계정으로 SDK 로그인하고 정상·만료·변조·타 프로젝트 토큰과 익명 사용자에 대한 실제 Auth 응답을 확인합니다. 오류 코드 형식이 위 처리와 맞는지 확인합니다.
3. SDK/Data API를 일반 authenticated 역할로 사용하여 자기 프로필만 SELECT되는지, 프로필 INSERT/UPDATE 및 좋아요 변경이 거부되는지 확인합니다. Backend A/B 호출에서도 데이터 격리를 확인합니다.
4. 초기화 반복·동시 요청, PATCH 후 requestVersion 보존, 카탈로그 검색·정렬·pagination·404·422를 확인합니다. 실제 PostgreSQL 접속 역할과 RLS 우회 여부를 점검하고 최소 권한 역할을 확정합니다.
5. API HTTPS·네트워크 경계·요청 제한·모니터링·로그의 Authorization 제거를 배포 구성에서 검토합니다. Auth 원격 호출 지연과 장애 대응, DB pool 도입은 운영 규모에 따라 검토합니다.

공식 참고: [get_user](https://supabase.com/docs/reference/python/auth-getuser), [JWT](https://supabase.com/docs/guides/auth/jwts), [API Key](https://supabase.com/docs/guides/getting-started/api-keys), [Auth 오류 직렬화 소스](https://github.com/supabase/auth/blob/master/internal/api/errors.go).
