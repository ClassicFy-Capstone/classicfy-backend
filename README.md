# ClassicFy Backend & Database

Supabase PostgreSQL의 음악 카탈로그와 FastAPI 조회 서버를 관리합니다. 초기 스키마 생성과 카탈로그 적재·검증이 완료되었습니다. 현재 DB 카탈로그는 작곡가 16개, 연주자 49개, 작품 479개, 자동 매칭된 연주 4,120개입니다. 원본 연주 5,082개 중 `matched_auto`만 적재했습니다.

`src/classicfy_backend/`에는 설정, 읽기 전용 DB 연결, SQL Repository, 응답 모델, 라우터가 있습니다. `scripts/load/`는 기존 적재 코드이며 API 실행에 사용하지 않습니다. `tests/`에는 DB 없는 API 계약 테스트와 격리된 PostgreSQL용 SQL 테스트가 있습니다.

## 로컬 실행

Python 3.12가 필요합니다. 개발 환경에서 다음을 실행합니다.

```bash
python -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
```

서버 측 환경 변수 `CLASSICFY_DATABASE_URL`에 **PostgreSQL 접속 문자열**을 설정합니다. `.env.example`에는 변수 이름만 있습니다. 실제 `.env`는 Git에서 제외됩니다. Supabase `service_role` JWT 키는 PostgreSQL 접속 문자열이 아닙니다. 운영 DB 연결은 별도 승인된 작업에서만 수행합니다.

```bash
export CLASSICFY_DATABASE_URL='postgresql://...'
.venv/bin/uvicorn classicfy_backend.main:app --host 127.0.0.1 --port 8000
```

Swagger UI: <http://127.0.0.1:8000/docs> · OpenAPI JSON: <http://127.0.0.1:8000/openapi.json>

DB 설정이 없어도 `GET /health`는 동작합니다. 카탈로그 API는 DB 설정 또는 연결이 없으면 503을 반환합니다. API 인증과 Supabase Auth는 아직 구현하지 않았으므로 로컬 또는 통제된 개발 환경에서만 사용하고 인터넷에 공개 배포하지 마세요. DB 역할에는 카탈로그 조회 권한이 필요합니다.

## 테스트

```bash
.venv/bin/python -m pytest -q
```

기본 실행은 운영 자격 증명 없이 계약 테스트를 실행하고 SQL 테스트는 건너뜁니다. SQL 테스트는 **pgvector를 사용할 수 있는 폐기 가능한 로컬 PostgreSQL DB**를 준비한 뒤 `CLASSICFY_TEST_DATABASE_URL`에 루프백 주소의 접속 문자열을 지정하여 실행합니다. 테스트는 초기 마이그레이션에서 네 카탈로그 테이블 정의를 읽어 해당 DB에 생성·삭제하고, `extensions` 스키마와 `vector` 확장을 준비하므로 전용 빈 DB에서만 실행합니다. 테스트는 운영 CSV를 적재하지 않습니다.

API 요청·응답, 오류, 검색 규칙과 Android 연동 지침은 [카탈로그 API 문서](docs/catalog-api.md)를 참고하세요. 기존 DB 적재 절차는 [적재 문서](scripts/load/README.md)에 있습니다.
