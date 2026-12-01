# ClassicFy Backend 3단계 구현 보고서

작성일: 2026-11-30 (Asia/Seoul).

실제 Supabase 통합 검증 결과 반영일: 2026-12-01 (Asia/Seoul). 검증 수행일 자체는 별도로 전달되지 않았으므로 이 날짜는 문서 갱신일입니다.

초기 구현, 독립 Review 수정 전·직후, 격리 PostgreSQL 자동화 테스트, 실제 Supabase 통합 검증을 구분하여 기록합니다. **사용자 실행 기준 자동화 테스트는 234 passed, 0 failed, 0 skipped, 1 warning이며, 실제 Supabase 통합 검증은 계획된 15개 시나리오 모두 통과했습니다.** 자동화 테스트는 2026-11-30 Windows PowerShell/Docker 격리 PostgreSQL에서 수행했습니다. 실제 Supabase 검증도 사용자가 PowerShell 및 Supabase SQL Editor로 직접 수행했으며 테스트 데이터 정리를 완료했습니다. 자세한 결과는 **사용자 최종 검증 결과** 및 **실제 Supabase 통합 검증 — 사용자 수행 결과** 절을 참고하세요. 과거 Codex 실행의 SQL skip 기록은 중간 검증 이력입니다. 이번 문서 작업에서 Codex가 테스트를 재실행하거나 실제 Supabase에 접속한 것은 아닙니다.

## 시작 환경과 범위

저장소는 `C:\Users\krghu\Projects\classicfy-backend`, 작업 브랜치는 `feat/likes-request-version`, HEAD는 `4c630051649beb69b8e1e8eaacbaa4bfb6c3336f`였습니다. 시작 working tree는 clean이며 로컬 `origin/main`과 ahead/behind 모두 0이었습니다. `.venv`는 Python 3.12.10입니다. Git fetch·브랜치 전환은 하지 않았습니다.

AGENTS.md, 기존 migration, 인증·DB·카탈로그·프로필 코드, 테스트, README, API 및 설계 문서를 확인했습니다. `docs/auth-api.md`의 시대 순서는 요청의 Python 인덱스와 일치합니다. 구현을 막는 명세 충돌은 발견하지 못했습니다. 과거 계획/개발 상태 문구는 수정하지 않았습니다. 실제 Supabase 스키마나 적재 건수는 재조회하지 않았습니다.

구현은 Likes API와 requestVersion 정합성에 한정합니다. 운영 Supabase/실제 Auth 계정 연결, 운영 migration, 패키지 설치, Git commit·push·PR·merge, Android·AI 저장소 수정은 수행하지 않았습니다.

## 구현 기능 및 파일

| 구분 | 파일 | 역할 |
| --- | --- | --- |
| 신규 | `src/classicfy_backend/eras.py` | 재사용 가능한 불변 시대→Cold Start Python 인덱스 매핑 |
| 신규 | `src/classicfy_backend/schemas/likes.py` | Mutation·목록 모델, aware UTC 시각·등록/취소 시각·total 검증 |
| 신규 | `src/classicfy_backend/repositories/likes.py` | 프로필 잠금, SQL CRUD, 버전 증가, 시대 정합성 및 Embedding 삭제 |
| 신규 | `src/classicfy_backend/routers/likes.py` | 인증 UUID 기반 세 API, NUL 경로 검증, 404·201/200 처리 |
| 신규 | `tests/test_likes.py` | Mock Auth 전송과 Repository override를 사용하는 HTTP/모델 계약 테스트 |
| 신규 | `tests/test_likes_sql.py` | 실제 Repository·트랜잭션·동시성·오류 주입용 격리 PostgreSQL 테스트 |
| 신규 | `docs/likes-api.md` | 요청·응답·정렬·오류·Android 확인 사항과 제외 범위 |
| 신규 | `docs/likes-implementation-report.md` | 본 보고서 |
| 수정 | `src/classicfy_backend/main.py` | import 및 include_router 각 1줄 |
| 수정 | `README.md` | Likes 기능·문서·테스트 실행/권한 안내 |

기존 `auth.py`, `db.py`, catalog/users 모듈, `tests/conftest.py`, 기존 테스트와 migration은 변경하지 않았습니다. 새 의존성·테이블·컬럼·인덱스·Trigger·RLS 정책은 없습니다.

## 트랜잭션과 동시성 설계

PUT 순서는 기존 write_connection 시작 → 인증 사용자 프로필 SELECT FOR UPDATE → 프로필/Cold Start 배열 검증 → Performance/Composition 시대 검증 → INSERT ON CONFLICT DO NOTHING RETURNING → 실제 INSERT에만 SQL requestVersion + 1 → 중복이면 기존 시각 SELECT → 트랜잭션 내부 응답 모델 검증 → commit → 응답입니다. 시각은 clock_timestamp()를 사용합니다.

DELETE는 같은 프로필 잠금·검증 후 DELETE RETURNING으로 실제 삭제를 확인합니다. 실제 삭제에만 버전 증가 및 필요한 Embedding 삭제를 수행하고, 응답 검증·commit 후 반환합니다. 이미 취소된 경우 버전·Embedding을 변경하지 않습니다.

READ COMMITTED, 연결·statement·lock timeout은 기존 정책을 유지합니다. 기존 db.py가 psycopg OperationalError를 DatabaseUnavailable로 변환하므로 lock timeout도 503 분류를 유지합니다. 기존 오류 문구를 수정하지 않았습니다.

같은 사용자의 변경은 프로필 행 잠금으로 직렬화하며 테이블 전체 잠금은 사용하지 않습니다. 다른 사용자는 다른 프로필을 잠급니다. 버전은 Python 계산값으로 덮어쓰지 않습니다. 실제 INSERT/DELETE와 버전/Embedding/응답 검증은 동일 연결·동일 트랜잭션에 있습니다. 모델 검증 및 commit 실패 시 성공 응답을 반환하지 않습니다. Commit 이후 응답 유실은 rollback 대상이 아니며 PUT/DELETE 재시도의 멱등성으로 처리합니다.

GET은 기존 read_connection의 REPEATABLE READ, READ ONLY 안에서 프로필과 전체 JOIN 목록을 읽습니다. 프로필 확인 1회, 목록 JOIN 1회이며 N+1이나 별도 COUNT는 없습니다. 정렬은 createdAt DESC, performanceID ASC이고 total은 실제 items 길이입니다. Pagination·검색·필터는 구현하지 않았습니다.

## 마지막 좋아요 취소 및 오류 방어

Cold Start 미완료이고 해당 시대 좋아요가 더 없을 때만 userID와 eraGroup을 모두 조건으로 user_era_embedding 행을 삭제합니다. 완료 시대는 마지막 좋아요 취소에도 embedding·abInitialEmbedding·updatedAt을 유지합니다. 다른 시대·사용자 행도 유지합니다. 신규 등록은 어떤 Embedding도 생성/갱신하지 않습니다.

세 시대 인덱스는 baroque=0, classical_transition=1, romantic_impressionist=2입니다. 기존 EraGroup 타입을 재사용합니다. Cold Start 배열의 길이·차원(중첩 list 거부)·NULL·0/1 이외 값을 검사하고, 비정상이면 변경 전에 실패합니다. Performance/Composition 시대의 NULL·미지원·불일치도 변경 전에 실패합니다. GET에서도 시대와 timestamp 모델 검증을 수행합니다.

NULL createdAt은 중복 PUT/GET에서 500이며 값을 보정하지 않습니다. 실제 DELETE는 기존 시각을 사용하지 않아 허용하며 재등록은 새 시각을 생성합니다. 모든 날짜 모델은 timezone-aware 값을 요구하고 UTC로 정규화합니다. 목록·mutation에는 requestVersion과 모든 Embedding 및 재생 정보를 노출하지 않습니다. 모든 사용자 데이터 조건에는 인증 UUID만 parameter로 사용합니다.

## 초기 구현 당시 테스트 실행 및 결과

실행한 주요 명령은 다음과 같습니다. 환경 변수 값·비밀 정보는 출력하지 않았습니다.

```powershell
git status --short --branch
git rev-parse HEAD
git rev-list --left-right --count origin/main...HEAD
.\.venv\Scripts\python.exe --version
.\.venv\Scripts\python.exe -m pytest tests/test_likes.py -q
.\.venv\Scripts\python.exe -m pytest tests/test_likes.py tests/test_likes_sql.py -q -rs
.\.venv\Scripts\python.exe -m pytest -q -rs
git diff --check
```

최초 실행에서 Windows 샌드박스의 asyncio 내부 socketpair가 accept()에서 대기하여 pytest를 중단했습니다. faulthandler로 TestClient 내부 loopback 초기화 대기를 확인했습니다. 패키지·코드·테스트 기준을 바꾸지 않고 로컬 테스트 실행 권한으로 재실행했습니다. Auth HTTP 전송은 기존 mock_auth가 모의합니다.

중간 실행 결과:

- API 테스트 최초 작성 시: **40 passed, 0 failed, 0 skipped, 1 warning**.
- 공통 매핑 검증 추가 후 신규 API+SQL: **41 passed, 0 failed, 57 skipped, 1 warning**. 이후 Composition NULL 시대 3개와 실제 SQL 임의 입력/NUL 방어 1개를 추가했습니다.
- 초기 구현 당시 Codex 종료 결과: **138 passed, 0 failed, 86 skipped, 1 warning (133.58초, exit 0)**.

| 검증 범위 | passed | failed | skipped |
| --- | ---: | ---: | ---: |
| 기존 회귀 테스트 | 97 | 0 | 25 |
| 신규 API·모델 계약 | 41 | 0 | 0 |
| 신규 실제 SQL | 0 | 0 | 61 |
| 전체 | 138 | 0 | 86 |

기존 테스트는 삭제·수정하지 않았습니다. 실행 가능한 기존 97개의 검증을 유지했고, 실제 PostgreSQL이 필요한 기존 25개는 미실행 상태입니다. 신규 필수 SQL 테스트를 포함한 전체 성공 기준의 100% 검증 완료를 의미하지 않습니다.

경고는 기존 StarletteDeprecationWarning으로, starlette.testclient가 httpx 호환 경로를 사용하는 데 따른 안내입니다. 이 작업에서 의존성을 변경하지 않았습니다. 신규 Python 6개 파일의 AST 구문·후행 공백 검사와 tracked diff의 git diff --check를 수행했습니다.

## 초기 구현 당시 격리 PostgreSQL 테스트와 미검증 항목

**CLASSICFY_TEST_DATABASE_URL이 설정되어 있지 않아 실제 PostgreSQL 테스트를 실행하지 못했습니다.** 운영 연결 문자열을 대신 사용하거나 PostgreSQL·pgvector를 설치하지 않았습니다. SQL 테스트는 skip이며 실제 DB에서 성공했다고 간주하지 않습니다.

신규 SQL 61개 사례는 기존 test_users_sql.py의 profile_database fixture를 직접 재사용합니다. 허용된 localhost/127.0.0.1 및 *_test 이름 검사, 변경 없는 전체 초기 migration, 로컬 Auth stand-in과 Role 생성/정리를 그대로 사용합니다. 새 독립 schema/role lifecycle을 만들지 않아 기존 fixture와 충돌하지 않습니다. 공통 Role이 이미 존재하면 생성 단계가 실패하며 기존 Role을 임의로 정리하지 않습니다. 같은 DB에 xdist/병렬 pytest 프로세스를 사용하면 안 됩니다.

작성했지만 실행하지 못한 검증은 다음과 같습니다.

- Lifecycle 버전 0→1→1→2→3→3→4→5, 같은 작품의 여러 연주, 재등록 새 시각, 조회 무변경, 정렬·nullable 메타데이터·사용자 격리.
- 세 시대 × 완료 여부 × 잔여 좋아요 여부 12개 정책, 혼합 Cold Start 배열, 다른 사용자/시대와 A/B 초기값 보존, 없는 Embedding 및 중복 취소.
- NULL 시각, Performance/Composition 시대 오류, 비정상 Cold Start 배열, 미초기화 프로필·없는 연주, 임의 Body/Query와 NUL.
- 동시성 9개: 같은/다른 연주 8개 동시 PUT·DELETE 4개, 초기 좋아요 유무별 동시 PUT/DELETE 2개, 사용자 A/B 동시 요청, 마지막 취소/다른 연주 등록, 실제 잠금 대기와 다른 사용자 진행.
- Rollback 8개: 잠금 timeout, INSERT/DELETE 후 버전 실패 2개, 버전 후 Embedding 삭제 실패, PUT/DELETE 응답 모델 실패 2개, 기존 CHECK 위반, integer overflow. 각 실패 후 새로운 연결로 세 테이블 전체 상태를 비교합니다.
- 기존 PostgreSQL 25개(카탈로그 4, 프로필 SQL 21)의 회귀 검증. 일반 authenticated Role의 자기 좋아요 조회·다른 사용자 격리·직접 INSERT/UPDATE/DELETE 거부는 기존 테스트가 이미 담당하므로 중복 작성하지 않았습니다.

오류 주입 중 CHECK 임시 해제/복원과 데이터 변조는 guarded 격리 DB fixture 안에서만 수행하도록 작성했습니다. 운영 스키마 변경은 없습니다. ThreadPoolExecutor, Barrier timeout, future timeout, 기존 DB timeout 및 잠금 해제 finally를 사용합니다. 동시 PUT/DELETE는 처리 순서를 가정하지 않고 실제 changed 합계와 가능한 직렬 최종 상태를 비교합니다.

초기 Codex 실행 당시에는 미검증 상태였으므로 중복 0건·버전 불일치 0건·부분 commit 0건·잘못된 Embedding 삭제 0건·권한 없는 직접 쓰기 0건이라는 실제 SQL 성공 기준을 확정하지 않았습니다. 이후 사용자 검증 결과는 아래 Review 절에 별도로 기록합니다. 실제 Supabase 종단 검증은 수행하지 않았습니다.

## Migration 및 향후 AI 연동

기존 user_like 복합 PK/FK·사용자 조회 인덱스, user_profile.requestVersion 및 CHECK, user_era_embedding 사용자/시대 복합 PK가 이미 필요한 저장 구조를 제공합니다. 이번 정책은 백엔드 트랜잭션으로 구현하므로 추가 migration이 필요하지 않습니다.

4단계의 Cold Start 완료 및 AI 결과 저장도 같은 프로필 잠금을 먼저 획득해야 합니다. AI 계산 대상은 A/B 완료 시대와 좋아요 존재 시대의 합집합입니다. 같은 작품의 여러 연주는 모두 보존하며 평균·시간 감쇠 계산은 AI 서버가 담당합니다. 외부 AI 요청을 DB 트랜잭션에 넣지 않아야 하며, 응답 저장 시 requestVersion 검사·재시도 등은 후속 단계에서 설계합니다. 이번 작업에 임시 API·background task·AI HTTP 호출은 없습니다.

## 초기 구현 종료 시 Git 상태

최종 브랜치는 `feat/likes-request-version`, HEAD는 `4c630051649beb69b8e1e8eaacbaa4bfb6c3336f`를 유지합니다. 로컬 origin/main과 ahead/behind는 0/0입니다. 수정 2개, 신규 8개이며 staged 변경은 없습니다. 새 문서/코드/테스트만 working tree에 남기고 commit·push·PR·merge는 하지 않았습니다. 초기 migration과 운영 데이터·설정·비밀 파일은 변경하지 않았습니다. `git diff --check`와 신규 파일 공백 검사를 통과했습니다.

## 독립 Review 반영

### 수정 전 기준점 — 사용자 실행 결과

사용자가 Windows PowerShell/Docker 격리 환경에서 PostgreSQL **16.16**, pgvector **0.8.7**로 직접 검증한 결과를 전달했습니다. 이는 이번 Review 수정 **이전** 코드의 결과이며 Codex가 재실행한 결과가 아닙니다.

| 수정 전 검증 | passed | failed | skipped | warning |
| --- | ---: | ---: | ---: | ---: |
| API | 41 | 0 | 0 | 미별도 보고 |
| Likes SQL | 61 | 0 | 0 | 미별도 보고 |
| 전체 Regression | 224 | 0 | 0 | 1 |

전체 실행 시간은 260.45초이고 경고는 기존 Starlette/httpx deprecation입니다. 사용자 실행의 git diff --check도 오류가 없었습니다. 이 결과를 수정 후 검증으로 재사용하지 않습니다. 격리 pgvector 버전은 운영 확장 버전 확인이나 변경을 의미하지 않습니다.

### FINDING-01~06 반영 사항

| Finding | 실제 수정 |
| --- | --- |
| 01 | likes-api.md에 동일 연주 요청 순차 처리, 버튼 비활성화/마지막 의도 큐, 지연 응답 무시, GET 재동기화, 멱등성의 순서 보장 한계, 응답 유실 전 commit 가능성을 추가했습니다. 응답 필드는 변경하지 않았습니다. |
| 02 | 실제 DELETE + 미완료 시대 경로의 남은 좋아요 SELECT에 Composition JOIN과 invalid/remaining 동시 집계를 추가했습니다. 비정상 데이터는 DatabaseQueryError로 전체 rollback합니다. |
| 03 | 목록 SQL에 createdAt DESC NULLS LAST를 명시했습니다. NULL 시각 거부 모델과 기존 테스트는 유지합니다. |
| 04 | fixture마다 소유한 가상 composer co1=Bach, artist a1=Artist 이름을 초기화합니다. 기존 목록 테스트에 정상 제목·작곡가명·연주자명 검증을 추가하고 NULL 메타데이터 검증도 유지했습니다. |
| 05 | Lifecycle에서 최초 시각의 aware UTC 및 DB 일치를 검사하고, 기존 시각을 2000-01-01 UTC로 고정한 뒤 중복 보존·재등록 시 다른 시각 생성·응답/DB 일치를 확인합니다. 엄격한 시각 단조 증가와 sleep에 의존하지 않습니다. |
| 06 | 테스트 embedding은 [0.125]×64, abInitialEmbedding은 [0.125]×32 + [-0.125]×32로 변경했습니다. 서로 다르며 차원 64, L2 norm 1입니다. 서비스 벡터 계산은 추가하지 않았습니다. |

### FINDING-02 SQL 및 rollback

지원 시대는 기존 ERA_COLD_START_INDEX의 키 목록에서 얻어 SQL parameter로 바인딩합니다. 사용자 UUID 조건 아래 남은 user_like → performance → composition을 JOIN하고 단일 SELECT에서 다음 두 bool_or 집계를 반환합니다. 입력 행이 없으면 COALESCE로 둘 다 false입니다.

- invalid: Performance/Composition 시대의 IS NULL, 지원 목록 ANY 불일치, 두 시대의 IS DISTINCT FROM 중 하나라도 true.
- remaining: Performance와 Composition 시대가 모두 취소 대상 시대와 같은 행이 존재함.

invalid를 먼저 확인하여 true이면 DatabaseQueryError를 발생시킵니다. false일 때만 remaining으로 해당 사용자·시대 Embedding 삭제 여부를 판단합니다. 다른 시대의 비정상 좋아요도 현재 사용자 소유라면 오류이며, 다른 사용자의 행은 WHERE 조건에서 제외합니다. Embedding 벡터는 이 SELECT에서 조회하지 않습니다.

이 SELECT는 실제 삭제가 발생하고 대상 시대 Cold Start가 미완료일 때만 실행합니다. 중복 취소나 완료 시대에는 추가 검사를 하지 않습니다. 기존 대상 Performance 자체 검증은 유지합니다. 프로필 잠금, DELETE, 버전 증가, 이 검사, 필요한 Embedding 삭제와 응답 검증은 기존 write_connection 하나에 유지됩니다. 새 예외는 commit 전에 전파되므로 좋아요·버전·Embedding이 rollback 범위에 포함됩니다. 이후 사용자 최종 실행에서 신규 Regression 10개와 Likes SQL 71개가 모두 통과하여 격리 PostgreSQL에서의 데이터 보존을 확인했습니다.

두 집계는 같은 READ COMMITTED statement snapshot을 사용합니다. 사용자 프로필 잠금이 별도 카탈로그 관리 작업의 변경까지 직렬화한다는 보장은 하지 않습니다.

### 신규 Regression 및 기존 범위 보존

SQL 테스트는 **61개에서 71개로 증가**했습니다. 기존 61개를 삭제하지 않았고 기존 테스트 함수 2개(Lifecycle, 목록)의 검증을 보강/교체했습니다. 신규 테스트 함수 2개에 parameterization으로 **10개 사례**를 추가했습니다.

- 남은 Performance NULL, 남은 Composition NULL, 미지원 Performance 코드, 시대 불일치의 4가지 × 소유자 A/B 2가지 = 8개. 정상 취소 대상은 c2, 남은 좋아요는 별도 c-remaining을 사용하므로 Composition 오염이 대상 검증에 먼저 걸리지 않습니다.
- A 소유 오류 4개는 대상 자체 검증 통과, 트랜잭션 내부 실제 DELETE와 버전 증가를 관찰한 뒤, 신규 DatabaseQueryError 생성 경로 도달 및 안전한 HTTP 500을 확인하도록 작성했습니다. 새 독립 연결의 snapshot으로 모든 사용자에 대한 세 테이블 전체 값이 원상태인지 비교합니다.
- B 소유 오류 4개는 A의 정상 취소가 차단되지 않고 A의 실제 변경만 발생하며 B 데이터는 그대로인지 전체 snapshot으로 비교합니다.
- 완료 시대 및 중복 취소 2개는 남은 비정상 좋아요가 있어도 추가 검사로 실패하지 않으며 완료 시대 Embedding/중복 취소 전체 상태가 보존되는지 확인합니다.

기존 버전 Lifecycle, 정상 잔여 좋아요, 세 시대 혼합 배열, Embedding 삭제/보존, NULL 시각, 동시성, 오류 주입 rollback, RLS 및 API 검증 범위는 유지합니다. 테스트 시대 기대 순서는 구현 매핑에서 자동 파생하지 않고 요청 명세의 세 코드를 직접 정의했습니다.

### CHECK-01 — Review 당시 대기 및 이후 팀 합의 완료

Review 당시에는 매핑 baroque=0, classical_transition=1, romantic_impressionist=2의 외부 팀 전체 합의가 확인 대기였으며 테스트 성공만으로 계약 일치를 확정하지 않았습니다. 이후 사용자가 2026-11-30 해당 순서와 값 0=미완료, 1=완료의 팀 합의 완료를 확인하여 **CHECK-01을 해결**했습니다. PR #7 본문에도 완료 상태를 반영한 뒤 병합했습니다. 구현 매핑은 변경하지 않았습니다.

### 수정 직후 Codex 중간 실행 결과

Review 수정 직후 Codex 프로세스의 CLASSICFY_TEST_DATABASE_URL은 **미설정**이었습니다. 존재 여부만 확인했고 값을 출력하거나 요청하지 않았습니다. 기존 fixture의 loopback 및 *_test 검사와 리소스 소유권은 유지했습니다. Docker 조회/inspect·컨테이너 생성/삭제/재시작/설정 변경은 하지 않았습니다. 같은 DB에 여러 pytest 프로세스를 동시에 실행하지 않았습니다.

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_likes_sql.py --collect-only -q
.\.venv\Scripts\python.exe -m pytest -q -rs
git diff --check
```

수집 결과: **71 tests collected, 0 collection errors, 1 warning (2.15초)**. 수정한 Python 2개 파일의 AST 구문 검사도 통과했습니다.

수정 후 전체 실행: **138 passed, 0 failed, 96 skipped, 1 warning (146.51초, exit 0)**.

| 수정 후 Codex 검증 | passed | failed | skipped |
| --- | ---: | ---: | ---: |
| 기존 회귀 | 97 | 0 | 25 |
| Likes API·모델 | 41 | 0 | 0 |
| Likes 실제 SQL | 0 | 0 | 71 |
| 전체 | 138 | 0 | 96 |

전체 234개를 수집했으며 기존 224개에 신규 SQL 사례 10개가 추가되었습니다. 경고 1개는 기존 Starlette/httpx deprecation입니다. SQL skip은 모두 CLASSICFY_TEST_DATABASE_URL 미설정 때문입니다. 이 실행은 API 테스트 41개를 포함합니다. 수정 파일의 AST·후행 공백 검사와 git diff --check는 통과했습니다. seed_embeddings의 실제 벡터 상수를 AST에서 읽어 계산한 차원은 각각 64, L2 norm은 각각 1.0이며 두 벡터가 서로 다름도 확인했습니다.

이 중간 실행 당시 Codex에서는 실제 PostgreSQL SQL 실행, 신규 오류 경로의 실제 rollback, 동시성/RLS 재검증을 수행하지 못했습니다. 이후 사용자가 별도 PowerShell 격리 환경에서 Likes SQL 71개와 전체 Regression 234개를 모두 실행했습니다. 해당 최종 결과는 아래에 기록하며, 수정 전 224 passed 및 Codex 중간 결과와 구분합니다.

### Review 작업 변경 범위와 Git

이번 Review에서 변경한 파일은 repositories/likes.py, tests/test_likes_sql.py, docs/likes-api.md, docs/likes-implementation-report.md 네 개입니다. 작업 시작/종료 파일 해시 비교에서 이 네 파일만 변경되었고 삭제 파일이 없음을 확인했습니다. 기존 미커밋 나머지 파일은 보존했습니다. 브랜치 feat/likes-request-version과 HEAD 4c63005를 유지하고 commit·push·PR·merge는 하지 않았습니다. Git working tree는 기존과 동일하게 tracked 수정 2개·untracked 신규 8개이고 staged 변경은 없습니다. 기존 API Endpoint/Request/Response, auth.py, db.py, Router/Schema/시대 매핑 및 Migration은 변경하지 않았습니다. 최종 Git/공백 검사도 통과했습니다.

## 사용자 최종 검증 결과 — 격리 PostgreSQL 자동화 테스트

### 검증 환경 및 결과 출처

독립 Review의 FINDING-01~06 수정 이후 사용자가 직접 실행하고 전달한 최종 결과입니다. 이번 문서 갱신에서 Codex가 테스트를 재실행한 결과가 아닙니다.

| 항목 | 검증 환경 |
| --- | --- |
| 검증 일자 | 2026-11-30 |
| 실행 환경 | Windows PowerShell 및 Docker 기반 격리 PostgreSQL |
| Repository / Branch | ClassicFy-Capstone/classicfy-backend / feat/likes-request-version |
| 기준 HEAD / Python | 4c63005 / 3.12.10 |
| PostgreSQL / pgvector | 16.16 / 0.8.7 |
| Docker Container / 검증 DB | classicfy-postgres-test / classicfy_test |

실제 Supabase 또는 운영 DB 검증 결과가 아닙니다. 비밀번호·환경 변수 값·접속 문자열은 기록하지 않습니다.

### 수정 이후 실제 실행 명령과 결과

신규 Regression 10개 선택 실행:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_likes_sql.py -k "remaining_like_integrity_rollback_and_user_scope or remaining_integrity_check_only_on_actual_incomplete_delete" -v --tb=short -rs
```

```text
10 passed, 61 deselected, 1 warning in 16.61s
```

신규 10개가 실제 PostgreSQL에서 모두 통과했습니다. **61 deselected는 선택 조건으로 제외한 기존 SQL 테스트이며 skip이 아닙니다.** Failed 0, skipped 0입니다.

Likes SQL 전체 실행:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_likes_sql.py -v --tb=short -rs
```

```text
71 passed, 1 warning in 103.71s (0:01:43)
```

기존 Likes SQL 61개와 독립 Review 추가 Regression 10개 모두 통과했습니다. Failed 0, skipped 0입니다.

최종 전체 Regression 실행:

```powershell
.\.venv\Scripts\python.exe -m pytest -v --tb=short -rs
```

```text
234 passed, 1 warning in 345.13s (0:05:45)
```

**최종 passed 234, failed 0, skipped 0, warning 1, 테스트 통과율 100%**입니다. Warning은 httpx를 사용하는 starlette.testclient의 기존 StarletteDeprecationWarning입니다. 경고 제거를 위한 의존성 변경은 수행하지 않았습니다.

### 최종 테스트 구성과 Review 검증 상태

| 구성 | 테스트 수 |
| --- | ---: |
| 기존 비SQL 테스트 | 97 |
| 기존 SQL 테스트 | 25 |
| 3단계 Likes API 테스트 | 41 |
| 최초 구현 Likes SQL 테스트 | 61 |
| 독립 Review 추가 Regression | 10 |
| 전체 | 234 |

Backend 2단계의 기존 122개를 유지하고 Backend 3단계에서 112개를 추가했습니다. 이 구성의 전체 테스트가 격리 PostgreSQL 환경에서 통과했습니다.

FINDING-01~06의 코드/문서 검토 및 관련 테스트 검증은 모두 완료되었습니다. Android 문서 보완, 남은 좋아요 시대 오류의 안전한 500 및 전체 트랜잭션 rollback, 사용자 격리, NULLS LAST와 NULL 시각 거부, 메타데이터 독립성, 재등록 시각 보존/갱신, L2 단위 테스트 벡터를 반영한 상태로 전체 검증을 통과했습니다. 기존 기능·동시성·데이터 정합성·로컬 Auth stand-in 기반 RLS/직접 쓰기 제한의 검증 범위를 유지했습니다. 기존 API 계약, Migration 및 DB Schema는 변경하지 않았습니다.

### 현재 확인 상태와 해석 범위

- **CHECK-01:** 사용자가 배열 순서와 값 의미의 팀 합의 완료를 확인했고, PR #7 병합 전에 해결 처리했습니다.
- **실제 Supabase:** 이후 사용자가 Likes API, 실제 Access Token 기반 사용자 격리·RLS, 직접 쓰기 제한과 Embedding 정책을 포함한 15개 시나리오를 모두 검증했습니다. 아래 실제 환경 절에 별도로 기록하며 Docker 격리 DB 자동화 결과와 혼동하지 않습니다.
- **AI 연동:** Backend 4단계의 AI 서버 호출, Debounce, Embedding 계산 및 응답 버전 비교 저장은 이번 구현에 포함되지 않습니다.
- **서비스 Evaluation:** 이번 결과는 소프트웨어 기능·동시성·데이터 정합성 검증입니다. 추천 알고리즘 정확도, 사용자 만족도 또는 User Study 결과를 뜻하지 않습니다.

### 자동화 테스트 결과 보고서 갱신 당시 범위

이번 갱신에서는 docs/likes-implementation-report.md 한 파일만 수정했습니다. 초기 구현 내용과 독립 Review 이력, 수정 전/직후 중간 결과를 보존하면서 사용자 최종 검증 결과와 현재 검증 상태를 갱신했습니다. README, API 문서, Python·테스트 코드, Migration, 의존성은 수정하지 않았습니다. 문서 변경이므로 pytest는 재실행하지 않았으며 문서 공백 및 파일 변경 범위를 확인했습니다.

기존 미커밋 변경사항을 보존하고 feat/likes-request-version 및 기준 HEAD 4c63005를 유지합니다. Working tree는 tracked 수정 2개·untracked 신규 8개이며 staged 변경은 없습니다. 실제 Supabase 접속, DB 데이터 변경, Docker 컨테이너 변경, Git commit·push·PR·merge는 수행하지 않았습니다.

## PR #7 병합 및 CHECK-01 완료

구현 Commit은 `fc4a6a84bc363f4fe95feb1549bd4e7cfbfd442f`입니다. 팀원 승인과 미해결 Review/충돌 여부를 확인하고, 사용자의 CHECK-01 팀 합의 완료 확인을 근거로 PR 본문을 갱신했습니다. [PR #7](https://github.com/ClassicFy-Capstone/classicfy-backend/pull/7)은 기존 PR #6과 동일한 merge commit 방식으로 병합했습니다.

병합 Commit은 `0f6510d4009a7f719bb74d523d47b54661de529b`이며 로컬 main을 origin/main으로 fast-forward 동기화했습니다. 병합된 파일 트리가 검증한 구현 Commit과 동일함을 확인했습니다. 당시 로컬·원격 작업 브랜치는 유지했고 코드·Migration·DB 추가 변경이나 테스트 재실행은 하지 않았습니다.

확정한 isEraColdStart 매핑은 다음과 같습니다. 각 원소의 **0은 A/B 미완료, 1은 완료**입니다.

| Python index | 시대 |
| --- | --- |
| 0 | baroque |
| 1 | classical_transition |
| 2 | romantic_impressionist |

## 실제 Supabase 통합 검증 — 사용자 수행 결과

### 결과 출처와 환경

아래 결과는 **사용자가 직접 PowerShell의 실제 API 응답과 Supabase SQL Editor 조회를 근거로 확인하여 전달한 결과**입니다. 이번 문서 갱신에서 Codex가 실제 Supabase 테스트를 재수행한 결과가 아닙니다. 기존 Docker 격리 PostgreSQL의 234개 자동화 테스트와 별개의 통합 검증입니다.

| 항목 | 환경 |
| --- | --- |
| OS / Shell | Windows / PowerShell 5.1 |
| Python | 3.12.10 |
| FastAPI / Uvicorn | 0.165.0 / 0.54.0 |
| psycopg / httpx | 3.3.9 / 0.29.0 |
| DB | 실제 ClassicFy Supabase PostgreSQL |
| 인증 | 실제 Supabase Auth Access Token, 기존 테스트 계정 A/B |
| Backend | 로컬 FastAPI Backend |

실제 계정 UUID·이메일, Token·비밀번호·환경 변수 값·DB 접속 문자열은 기록하지 않습니다. 아래 계정 표시는 A/B 별칭만 사용합니다.

### 계획된 15개 시나리오

| ID | 검증 항목 | 결과 |
| --- | --- | --- |
| T01 | 실제 Supabase 인증 | Pass |
| T02 | 최초 좋아요 등록 | Pass |
| T03 | 중복 좋아요 등록 | Pass |
| T04 | 좋아요 목록 조회 | Pass |
| T05 | 최초 좋아요 취소 | Pass |
| T06 | 중복 좋아요 취소 | Pass |
| T07 | 존재하지 않는 연주 요청 | Pass |
| T08 | 인증 없는 요청 | Pass |
| T09 | 사용자 데이터 격리 | Pass |
| T10 | 실제 RLS | Pass |
| T11 | 좋아요 직접 DB 쓰기 제한 | Pass |
| T12 | 미완료 시대 Embedding 삭제 | Pass |
| T13 | 완료 시대 Embedding 보존 | Pass |
| T14 | 다른 시대 및 사용자 Embedding 보존 | Pass |
| T15 | 테스트 데이터 정리 | Pass |

### Likes Lifecycle 및 requestVersion

| 작업 | HTTP | changed | requestVersion |
| --- | --- | --- | --- |
| 초기 상태 | - | - | 0 |
| 최초 PUT | 201 | true | 1 |
| 중복 PUT | 200 | false | 1 |
| GET | 200 | - | 1 |
| 최초 DELETE | 200 | true | 2 |
| 중복 DELETE | 200 | false | 2 |

중복 PUT은 최초 createdAt을 유지했고, DELETE 응답의 createdAt은 null이었습니다. 존재하지 않는 performanceID의 PUT·DELETE는 404, 인증 없는 GET·PUT·DELETE는 401을 반환했습니다. 비정상 요청 이후 DB 상태가 유지됨을 확인했습니다.

### 실제 RLS 및 사용자 권한

두 사용자의 Backend 좋아요 목록이 격리되었고, 동일 연주에도 사용자별 독립 등록·취소가 가능했습니다. user_like는 본인 데이터 조회 및 타인 데이터 조회 차단을 확인했습니다. user_profile과 user_era_embedding은 본인 조회 및 A→B/B→A 양방향 타인 조회 차단을 확인했습니다. RLS로 타인 데이터가 숨겨진 직접 조회는 HTTP 200과 빈 배열을 반환했습니다.

authenticated Role의 user_like 직접 INSERT·UPDATE·DELETE REST 요청은 모두 **HTTP 403**이었으며 요청 이후 실제 DB 상태 변경이 없었습니다.

실제 테이블 권한 조회 결과:

| Table | SELECT | INSERT | UPDATE | DELETE |
| --- | --- | --- | --- | --- |
| user_era_embedding | true | false | false | false |
| user_explored_work | true | true | false | true |
| user_like | true | false | false | false |
| user_profile | true | false | false | false |

**user_profile 및 user_era_embedding의 쓰기 제한은 테이블 권한 조회로 확인했습니다.** 이 두 테이블의 직접 쓰기 REST 요청까지 수행한 것은 아닙니다. user_explored_work도 위 표는 권한 조회 결과이며 이번 실제 환경에서 모든 쓰기 동작을 실행했다는 의미가 아닙니다.

### Embedding 삭제·보존

사용자가 관리자 SQL로 두 테스트 계정에 테스트용 Embedding 행 4개를 생성했습니다. 일반 Embedding과 A/B 초기 Embedding은 모두 64차원 L2 단위 벡터를 사용했고, A의 Cold Start를 `[0,1,0]`으로 임시 설정했습니다. 실제 AI 계산 결과가 아닌 인위적으로 구성한 테스트 Fixture입니다.

| 상황 | 실제 확인 결과 |
| --- | --- |
| 같은 시대에 다른 좋아요가 남아 있음 | Embedding 유지 |
| A/B 미완료 시대의 마지막 좋아요 취소 | 해당 Embedding 삭제 |
| A/B 완료 시대의 마지막 좋아요 취소 | Embedding 및 A/B 초기 벡터 보존 |
| 다른 시대의 Embedding | 변경 없음 |
| 다른 사용자의 Embedding | 변경 없음 |

사용자·시대별 행, 일반 벡터 Hash, A/B 초기 벡터 Hash, updatedAt을 비교했습니다. 주요 단계의 전체 테스트 Embedding 행 수는 **4 → 4 → 3 → 3**이었습니다. 다만 일반 테스트 벡터가 동일했으므로 **Hash 비교만으로 서로 다른 벡터 간 교환을 탐지할 수 없다는 제한**이 있습니다. 행·시대·시각 비교 결과와 함께 해석하며, 격리 SQL 테스트의 서로 다른 벡터 Fixture와 구분합니다.

### 실제 검증 중 문제와 해결

초기 Backend 프로필 조회에서 HTTP 503 `Authentication service unavailable`이 발생했습니다. Supabase Auth 직접 호출과 Python httpx 직접 호출은 정상이었습니다. 두 PowerShell 프로세스의 Supabase URL 설정 차이를 발견하여 설정을 통일하고 Backend를 재실행한 뒤 정상화되었습니다. 다만 최초 오류의 정확한 세부 원인까지 확정한 것은 아닙니다.

테스트 중 A/B Access Token이 만료되어 인증이 거부되었습니다. Refresh Token으로 두 계정의 인증을 갱신하고 요청 Header를 재설정했습니다. 실패 요청 이후 DB 변경이 없음을 확인한 뒤 검증을 재개했습니다. Android에서는 인증 세션 자동 갱신과 만료 대응이 필요합니다. 실제 Token 값은 기록하지 않습니다.

PowerShell 검증 함수가 HTTP 실패 뒤에도 JSON 변환을 시도하는 오류를 수정했습니다. 또한 Windows PowerShell의 JSON 배열 처리로 자동 개수 비교가 실패했으나 실제 HTTP 응답은 정상이었고 비교 코드를 수정한 뒤 모두 통과했습니다. 이는 사용자의 외부 검증 스크립트 수정이며 저장소 Backend·테스트 코드, 의존성, Migration 수정은 필요하지 않았습니다.

### 테스트 데이터 정리 완료

테스트 좋아요는 Backend API로 모두 취소했고, 미완료 시대 Embedding은 정상 API 처리에서 삭제되었습니다. 남은 A의 고전·과도기 테스트 Embedding은 정확한 사용자·시대·벡터·Hash·updatedAt을 확인한 뒤 제한된 관리자 SQL Transaction으로 삭제했습니다. A의 Cold Start를 `[0,0,0]`으로 복구했습니다. 이 정리는 사용자가 수행한 완료 결과이며 이번 문서 작업에서 추가 DB 조작은 하지 않았습니다.

| 최종 항목 | A | B |
| --- | --- | --- |
| requestVersion | 10 | 2 |
| isEraColdStart | [0,0,0] | [0,0,0] |
| eraKeyword | NULL | NULL |
| 좋아요 | 0 | 0 |
| Embedding | 0 | 0 |
| 탐색 기록 | 0 | 0 |

최종 Backend 프로필 및 좋아요 목록 API는 두 계정 모두 HTTP 200이었습니다. requestVersion은 실제 좋아요 변경 이력을 보존하기 위해 초기화하지 않았습니다. 위 상태는 두 테스트 계정에 대한 실제 검증 결과와 제한된 쿼리 범위에 근거하며 **전체 DB 변경 이력의 완전한 Audit을 수행한 것은 아닙니다.**

### 최종 검증 범위 및 남은 작업

- 격리 Docker PostgreSQL 자동화 테스트: **234 passed, 0 failed, 0 skipped, 1 warning**.
- 실제 Supabase 통합 검증: **계획된 15개 시나리오 모두 Pass**, 테스트 데이터 정리 완료.
- CHECK-01 팀 합의 및 PR #7 병합: 완료.
- Rollback·동시성 검증의 근거는 격리 PostgreSQL 자동화 테스트입니다. 실제 Supabase에서는 장애 주입·대규모 동시성 테스트를 수행하지 않았습니다.
- 실제 AI Embedding 계산, Debounce, 오래된 AI 응답 저장 방지는 Backend 4단계 범위입니다.
- Android 연동과 추천 품질·사용자 만족도·User Study Evaluation은 별도 범위입니다.
- 이번 문서 갱신에서는 pytest 재실행, 실제 Supabase 접속·DB 변경, Docker 실행을 하지 않았습니다.

### 이번 문서 작업 범위

최신 main의 병합 Commit `0f6510d4009a7f719bb74d523d47b54661de529b`에서 문서 전용 브랜치 `docs/likes-supabase-verification`을 생성했습니다. 기존 구현·Review·자동화 테스트 이력을 보존하고 보고서 한 파일에 사용자 제공 통합 검증 결과를 반영합니다. 소스·테스트 코드·Migration·의존성·README·API 문서는 변경하지 않습니다. 문서 구조·공백·민감 정보와 변경 파일 범위를 확인한 뒤 이 파일만 Staging·Commit·Push하고 main 대상 일반 문서 PR을 생성합니다. PR Merge·자동 Merge는 수행하지 않습니다.
