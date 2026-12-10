# ClassicFy Backend & Database

ClassicFy는 같은 클래식 작품의 여러 연주를 짧은 구간으로 비교해 듣고, 사용자의 연주 취향에 가까운 연주를 찾아 주는 캡스톤디자인 서비스입니다. 이 저장소는 그 가운데 **FastAPI Backend와 Supabase PostgreSQL**(스키마, 음악 데이터 적재·검증)을 관리합니다.


## 저장소와 연동 구조

| 저장소 | 역할 |
| --- | --- |
| [classicfy-android](https://github.com/ClassicFy-Capstone/classicfy-android) | 앱 화면, 로그인, YouTube 구간 재생 |
| [classicfy-backend](https://github.com/ClassicFy-Capstone/classicfy-backend) | API, DB, 취향 상태 관리, 추천 순위 (이 저장소) |
| [classicfy-ai](https://github.com/ClassicFy-Capstone/classicfy-ai) | 연주 임베딩·특징 데이터, 시대별 사용자 임베딩 계산 |

```
Android ──로그인──▶ Supabase Auth
   │  Bearer Access Token
   ▼
FastAPI Backend ──SQL──▶ Supabase PostgreSQL (pgvector)
   │  취향이 바뀌면 비동기 요청
   ▼
AI 서버: 시대별 64차원 사용자 임베딩 계산 → Backend가 검증 후 저장
```

Android는 DB에 직접 접속하지 않습니다. AI 서버는 Backend가 보낸 데이터만 사용하며 DB를 읽거나 쓰지 않습니다.


## 서버 아키텍처

<img width="2000" height="1100" alt="classicfy_server_architecture" src="https://github.com/user-attachments/assets/5b11e594-4f8c-4189-92eb-38ea3b984a03" />


## 구현 기능

| 기능 | 내용 | 문서 |
| --- | --- | --- |
| 인증·프로필 | Supabase Auth 검증(익명 차단), 프로필 초기화·조회·닉네임 수정 | [auth-api.md](docs/auth-api.md) |
| 카탈로그·검색 | 작품 검색·상세, 작품별 연주, 연주 상세. 시대 필터, 관련도 정렬, `K 331`·`Op27`·`BWV846` 같은 작품번호 표기 차이 허용 | [catalog-api.md](docs/catalog-api.md) |
| 좋아요 | 등록·취소·전체 목록. 실제 변경일 때만 `requestVersion` 증가 | [likes-api.md](docs/likes-api.md) |
| Cold Start | 시대별 A/B 비교 1문항으로 초기 취향 저장, 선택 연주 복원 | [cold-start-api.md](docs/cold-start-api.md) |
| 사용자 임베딩 | 취향 변경 후 AI 서버 계산을 예약(debounce·재시도·버전 확인)하여 시대별 64차원 벡터 저장 | [ai-embedding-integration.md](docs/ai-embedding-integration.md) |
| 개인화 추천 | `GET /api/v1/compositions/{compositionID}/recommendations`. 작품의 연주 전체를 코사인 유사도 순으로 정렬 | [recommendations-api.md](docs/recommendations-api.md) |
| 연주 특징값 5개 | `tempo`, `dynamics`, `rubato`, `articulation`, `pedaling`(-1~1)과 연주 키워드를 응답에 포함 | [performance-features.md](docs/performance-features.md) |
| 시대별 취향 키워드 | 특징값 부호로 계산한 `eraKeyword`를 프로필에 저장. 추천 순위에는 사용하지 않음 | [era-keyword.md](docs/era-keyword.md) |

`GET /health`만 인증 없이 접근합니다. 전체 요청·응답 형식은 실행 후 Swagger UI에서 볼 수 있습니다.

**현재 Cold Start 문항** (2026-12-06 운영 배포)

| 시대 | 작품 | A / B |
| --- | --- | --- |
| `baroque` | `composition_555` | `performance_2686` / `performance_2689` |
| `classical_transition` | `composition_1190` | `performance_6523` / `performance_6539` |
| `romantic_impressionist` | `composition_274` | `performance_1391` / `performance_1392` |

이전 문항은 기존 사용자의 선택 복원에만 사용합니다.


## 구현하지 않은 것

- 추천 결과 이력, 만족·불만족 피드백, Re-ranking, 앱 내부 Evaluation
- 추천 Top-N·페이지네이션, 좋아요한 연주 제외, 시대 간 추천
- 탐색 기록 API (`user_explored_work` 테이블만 존재)
- A/B 선택 변경·초기화, 계정 삭제 API
- 검색의 한국어 별칭, 오타 교정, 자동완성
- DB connection pool, 애플리케이션 수준 요청 제한, 다중 Worker·다중 인스턴스 지원


## 데이터

작곡가 16명, 연주자 49명, 작품 479개, 연주 4,120개입니다(검색에는 연주가 있는 작품 471개만 나옵니다). 원본 연주 5,082개 중 YouTube 자동 매칭을 통과한 `matched_auto`만 적재합니다. 출처와 라이선스는 [data-and-licenses.md](docs/data-and-licenses.md)를 확인하세요. 프로젝트 자체의 LICENSE는 아직 정하지 않았습니다.


## 디렉터리 구조

```
src/classicfy_backend/
  main.py            앱, Router 등록, 예외 처리, Scheduler 수명
  auth.py config.py db.py
  routers/           HTTP 엔드포인트
  schemas/           요청·응답·AI 계약 모델
  repositories/      SQL
  services/          AI 호출, 임베딩 Scheduler, 순위 계산
  cold_start_questions.py  eras.py  performance_features.py  era_taste.py
tests/               Mock 기반 계약 테스트, 격리 PostgreSQL 테스트
supabase/migrations/ SQL Migration
scripts/load/        카탈로그·특징값 적재
scripts/validate/    적재 검증
scripts/backfill/    기존 사용자 eraKeyword 계산
data/import/         적재용 CSV
docs/                API 문서, 검증·배포 기록, 참고 자료(reference/)
```


## 설치와 실행

Python 3.12가 필요합니다.

Windows PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
.\.venv\Scripts\python.exe -m uvicorn classicfy_backend.main:app --host 127.0.0.1 --port 8000
```

Linux·macOS:

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python -m uvicorn classicfy_backend.main:app --host 127.0.0.1 --port 8000
```

Swagger UI: <http://127.0.0.1:8000/docs> · OpenAPI JSON: <http://127.0.0.1:8000/openapi.json>


### 환경 변수

이름은 [`.env.example`](.env.example)에 있습니다. Settings는 `.env`를 자동으로 읽지 않으므로 실행 환경에 직접 설정합니다. 실제 값은 저장소·로그·문서에 남기지 않습니다.

| 변수 | 용도 |
| --- | --- |
| `CLASSICFY_DATABASE_URL` | PostgreSQL 접속 문자열 |
| `CLASSICFY_SUPABASE_URL` | Supabase 프로젝트 HTTPS 원점 URL |
| `CLASSICFY_SUPABASE_PUBLISHABLE_KEY` | Publishable Key (`service_role`·관리자 키 사용 금지) |
| `CLASSICFY_AI_SERVER_URL` | 선택. 설정하지 않으면 AI 계산 비활성 |
| `CLASSICFY_AI_*` | 선택. debounce·timeout·재시도·동시성 조정 |

설정이 없어도 `/health`는 동작합니다. AI 서버를 연결할 때는 **Uvicorn Worker 1개**를 전제로 합니다.


## 테스트

설정 없이 실행하면 Mock Auth·Mock AI 테스트만 실행하고 SQL 테스트는 건너뜁니다. SQL 테스트에는 **폐기 가능한 전용 로컬 PostgreSQL(pgvector)** 이 필요합니다. 테스트가 테이블과 역할을 만들고 지우므로 운영 DB나 데이터가 있는 DB를 지정하지 마세요. 접속 대상은 루프백 주소의 `*_test` DB만 허용됩니다. 같은 DB에 병렬 pytest를 실행하지 않습니다.

Windows PowerShell:

```powershell
docker run --detach --rm --name classicfy-test-db -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=classicfy_test -p 127.0.0.1:55433:5432 pgvector/pgvector:0.8.7-pg16-trixie
```

```powershell
$env:CLASSICFY_TEST_DATABASE_URL = "postgresql://postgres@127.0.0.1:55433/classicfy_test"
```

```powershell
.\.venv\Scripts\python.exe -m pytest -q -rs
```

```powershell
docker stop classicfy-test-db
```

Linux·macOS (컨테이너 명령은 같습니다):

```bash
CLASSICFY_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:55433/classicfy_test .venv/bin/python -m pytest -q -rs
```

DB가 준비된 뒤(`docker exec classicfy-test-db pg_isready`) 실행하고, SQL 테스트가 skip되지 않았는지 확인합니다.

**최신 결과**는 [test-results.md](docs/test-results.md)에 있습니다.


## 데이터 적재·Migration·backfill

실제 DB에 접속하는 명령은 **별도로 승인된 작업에서만** 실행합니다.

1. Migration: `supabase/migrations/`의 SQL을 파일명 순서로 적용합니다. 초기 Migration은 Supabase 환경(`auth` 스키마, `extensions.vector`)을 전제로 합니다. 적용한 파일은 고치지 않고 후속 Migration으로 변경합니다.
2. 카탈로그 적재: [scripts/load/README.md](scripts/load/README.md) (기본은 DB에 접속하지 않는 dry-run)
3. 특징값 적재: [performance-features.md](docs/performance-features.md)
4. 적재 검증: [scripts/validate/README.md](scripts/validate/README.md)
5. 기존 사용자 키워드 backfill: [era-keyword.md](docs/era-keyword.md) 5절 (기본은 dry-run)


## 검증 상태

세 가지는 서로 다른 검증입니다.

| 구분 | 상태 |
| --- | --- |
| 자동화 테스트 (Mock Auth·AI, 격리 PostgreSQL) | [test-results.md](docs/test-results.md) |
| 실제 서비스 연동 (Android 실기기 + 운영 Backend) | 2026-12-06에 Cold Start, 좋아요, 추천, 임베딩 저장, 키워드를 서버 기록으로 확인. 범위와 한계는 [deployment-record.md](docs/deployment-record.md) 6절 |
| 사용자 대상 추천 품질 Evaluation | **실시하지 않음** |

Android의 최종 정리 [PR #14](https://github.com/ClassicFy-Capstone/classicfy-android/pull/14)는 2026-12-08 기준 병합 전입니다.


## 운영 배포

2026-12-06에 `584bfe8`을 AWS EC2에 배포하고 Migration, 특징값 4,120행 적재, 키워드 backfill을 수행했습니다. 이력은 [deployment-record.md](docs/deployment-record.md)에 있으며, 문서의 내용은 기록 시점 기준입니다.


## 알려진 한계와 향후 개선

- 운영 DB를 `postgres` 역할(`BYPASSRLS`)로 접속합니다. 최소 권한 전용 DB 역할로 바꿔야 합니다.
- AI 계산 대기열이 메모리에만 있고 계산 완료 버전을 DB에 저장하지 않습니다.
- 첫 입력 직후 키워드가 잠시 비어 있을 수 있고, 연주에 따라 키워드가 모두 null일 수 있습니다.
- DB 백업의 실제 복원 시험, 부하 시험, 운영 중 AI 장애 시험을 하지 않았습니다.
- 추천 품질 Evaluation과 connection pool 등 성능 개선은 후속 과제입니다.


## 과거 검증 기록

각 문서의 수치는 작성 당시의 코드와 환경 기준이며 현재 상태를 뜻하지 않습니다.

[인증](docs/auth-implementation-report.md) · [좋아요](docs/likes-implementation-report.md) · [AI 연동(Supabase + Mock AI)](docs/ai-embedding-supabase-verification.md) · [AI 연동(실제 AI 서버)](docs/ai-embedding-real-server-verification.md) · [Cold Start](docs/cold-start-verification.md) · [추천](docs/recommendations-verification.md) · [초기 DB 계획](docs/db-setup-plan.md)
