# ClassicFy Backend & Database

Supabase PostgreSQL의 음악 카탈로그와 FastAPI 조회 서버를 관리합니다. 초기 스키마 생성과 카탈로그 적재·검증이 완료되었습니다. 현재 DB 카탈로그는 작곡가 16개, 연주자 49개, 작품 479개, 자동 매칭된 연주 4,120개입니다. 원본 연주 5,082개 중 `matched_auto`만 적재했습니다.

`src/classicfy_backend/`에는 Supabase Auth 인증, 설정, 읽기·쓰기 DB 연결, SQL Repository, 응답 모델, 라우터가 있습니다. 카탈로그 조회, 사용자 프로필 초기화·조회·닉네임 수정, 좋아요 등록·취소·전체 목록 API와 시대별 A/B Cold Start 상태 조회·선택 제출 API, 작품별 개인화 연주 추천 API(`GET /api/v1/compositions/{compositionID}/recommendations`)를 제공합니다. 좋아요의 실제 변경과 A/B 최초 완료에만 requestVersion을 증가시킵니다. `scripts/load/`는 기존 적재 코드이며 API 실행에 사용하지 않습니다. `tests/`에는 Mock Auth 기반 API 계약 테스트와 격리된 PostgreSQL용 SQL·RLS 테스트가 있습니다.

## 로컬 실행

Python 3.12가 필요합니다. 개발 환경에서 다음을 실행합니다.

```bash
python -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
```

서버 측 환경 변수 `CLASSICFY_DATABASE_URL`에 **PostgreSQL 접속 문자열**, `CLASSICFY_SUPABASE_URL`에 프로젝트 HTTPS 원점 URL, `CLASSICFY_SUPABASE_PUBLISHABLE_KEY`에 Publishable Key를 설정합니다. `.env.example`에는 비밀 값이 없습니다. 실제 `.env`는 Git에서 제외되며 Settings가 자동으로 읽지 않으므로 실행 환경에 변수를 주입합니다. Supabase `service_role` JWT 키는 PostgreSQL 접속 문자열이 아니며 인증 구현에 관리자 키가 필요하지 않습니다. 운영 DB 연결은 별도 승인된 작업에서만 수행합니다.

```bash
.venv/bin/uvicorn classicfy_backend.main:app --host 127.0.0.1 --port 8000
```

Swagger UI: <http://127.0.0.1:8000/docs> · OpenAPI JSON: <http://127.0.0.1:8000/openapi.json>

선택 환경 변수 `CLASSICFY_AI_SERVER_URL`을 설정하면 좋아요의 실제 변경이나 A/B 최초 완료 후 AI 서버의 시대별 사용자 Embedding 계산이 예약됩니다(미설정 시 비활성). 단일 Uvicorn Worker 전제이며 자세한 내용은 `docs/ai-embedding-integration.md`를 참고하세요.

설정이 없어도 `GET /health`는 동작합니다. 나머지 API는 `Authorization: Bearer <ACCESS_TOKEN>`을 요구하며 Supabase Auth 서버의 사용자 조회로 매 요청을 검증합니다. 인증 성공 후 DB 설정 또는 연결이 없으면 503을 반환합니다. DB 역할에는 카탈로그·프로필 조회 및 프로필 생성·닉네임 수정 권한이 필요합니다. 현재 DB 접속 방식은 개발 검증용이며 배포 전 최소 권한 DB 역할을 별도로 확정해야 합니다.

## 테스트

```bash
.venv/bin/python -m pytest -q
```

기본 실행은 운영 자격 증명 없이 Mock Auth 계약 테스트를 실행하고 SQL 테스트는 건너뜁니다. SQL 테스트는 **pgvector를 사용할 수 있는 폐기 가능한 로컬 PostgreSQL DB**를 준비한 뒤 `CLASSICFY_TEST_DATABASE_URL`에 루프백 주소의 `*_test` DB 접속 문자열을 지정하여 실행합니다. 카탈로그 테스트는 초기 마이그레이션에서 네 테이블 정의를 가져옵니다. 프로필 테스트는 로컬 Auth 테이블·함수·역할을 준비하고 초기 마이그레이션 전체를 그대로 실행하여 8개 테이블과 정책을 검증합니다. 테스트가 테이블·역할을 생성·삭제하므로 전용 빈 DB 및 전용 PostgreSQL 인스턴스에서만 실행하세요. 운영 CSV를 적재하거나 실제 Supabase Auth를 호출하지 않습니다.

좋아요 SQL 테스트는 기존 프로필 DB fixture의 안전 검사와 전체 마이그레이션·Auth 역할 생성·정리를 재사용합니다. 같은 테스트 DB에 병렬 pytest 프로세스/xdist를 실행하지 마세요. 동시성 테스트 내부에서는 각 요청이 별도 연결을 사용합니다. Backend DB 역할에는 좋아요 조회·추가·삭제, 프로필 버전 수정 및 시대 Embedding 삭제 권한도 필요합니다. 기존 Migration/RLS는 변경하지 않습니다.

Windows PowerShell에서는 기존 가상환경으로 `.\.venv\Scripts\python.exe -m pytest -q -rs`를 실행할 수 있습니다. 패키지 재설치는 필요하지 않습니다.

API 요청·응답, 오류, 검색 규칙과 Android 연동 지침은 [카탈로그 API 문서](docs/catalog-api.md), [인증·프로필 API 문서](docs/auth-api.md), [좋아요 API 문서](docs/likes-api.md), [Cold Start API 문서](docs/cold-start-api.md), [추천 API 문서](docs/recommendations-api.md)를 참고하세요. 3단계 검증 결과와 미검증 항목은 [구현 보고서](docs/likes-implementation-report.md)에, Cold Start의 구현과 검증 결과는 [Cold Start 검증 보고서](docs/cold-start-verification.md)에, 추천 API의 구현·자동화 테스트(744개)·실제 카탈로그 읽기 전용 검증 결과와 미검증 범위는 [추천 검증 보고서](docs/recommendations-verification.md)에 기록합니다. 추천 API는 저장된 임베딩으로 즉시 응답하며 조건에 따라 AI 임베딩 갱신을 비동기로 예약할 수 있습니다(실제 사용자 추천 품질 평가와 Android 연동은 미실행). 격리 DB 재현 명령도 인증 문서에 있습니다. 기존 DB 적재 절차는 [적재 문서](scripts/load/README.md)에 있습니다.
