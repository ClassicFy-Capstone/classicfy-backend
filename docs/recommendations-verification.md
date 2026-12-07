# 개인화 추천 구현 및 검증 보고서 — Backend 6단계

> **과거 시점의 기록(6단계).** 아래 수치와 "Android 미연동", "운영 종단 검증 미실행"은 작성 당시 상태다. 이후의 Android 연동·운영 배포는 [`deployment-record.md`](deployment-record.md), 최신 테스트 결과는 [`test-results.md`](test-results.md)를 본다. 사용자 대상 추천 품질 Evaluation은 이후에도 실시하지 않았다.

추천 API([`recommendations-api.md`](recommendations-api.md))의 구현 구조와 검증 결과를 기록한다. 이전 단계의 검증 기록([`likes-implementation-report.md`](likes-implementation-report.md), [`cold-start-verification.md`](cold-start-verification.md), [`ai-embedding-*-verification.md`](ai-embedding-integration.md))은 그대로 유지하며, 이 문서의 수치는 6단계에서 새로 얻은 것이다. 저장소 밖의 검증 도구와 결과 파일은 저장소에 넣지 않았고 아래에는 집계 결과만 적는다.

## 1. 구현 구조

| 구성 | 파일 | 역할 |
|---|---|---|
| Repository | `repositories/recommendations.py` | 프로필 상태, 사용자 임베딩, 후보 전체를 REPEATABLE READ, READ ONLY 트랜잭션 하나에서 읽는다(쓰기 없음) |
| 순위·상태 | `services/ranking.py` | 순수 함수: 벡터 검증, 코사인 유사도, 정렬, 최신성 판정, 응답 조립 |
| 스키마 | `schemas/recommendations.py` | 응답 모델과 불변식 검사 |
| Router | `routers/recommendations.py` | GET 1개. Scheduler 상태를 DB 조회 전에 읽고, DB 종료 후 `ensure_current` 요청 |
| 수정 | `services/embedding_scheduler.py`, `routers/scheduling.py`, `main.py` | `UserStateSnapshot`/`state_snapshot()`(읽기 전용 불변 복사본), 공용 헬퍼, Router 등록 |

DB Migration, ERD, 기존 API 계약은 변경하지 않았다. 기존 테스트에서는 `test_openapi_has_five_get_routes`가 새 경로를 세지 않도록 해당 경로 하나만 제외했다.

## 2. 검증 종류

| 구분 | 내용 | 상태 |
|---|---|---|
| A | 순수 Python·Mock 기반 테스트 | 실행 완료 |
| B | 격리 PostgreSQL 테스트 | 실행 완료 |
| C | Router → Scheduler → Mock AI → PostgreSQL 종단 통합 테스트 | 실행 완료 |
| D | 대표 동시성·Snapshot 테스트 | 실행 완료 (결정적 주입 방식) |
| E | 실제 Supabase 카탈로그 읽기 전용 검증 | 실행 완료 (4절) |
| F | 실제 사용자 Evaluation | **미실행** |

### 2.1 자동화 테스트 (A~D, 격리 환경)

Mock AI(`httpx.MockTransport`)와 격리 PostgreSQL(Docker, pgvector 0.8.7 / PostgreSQL 16, 루프백 `*_test` DB)만 사용했다. 실제 Supabase와 실제 AI 서버는 사용하지 않았다.

전체 결과: **744 passed, 0 failed, 0 skipped, 1 warning**, 전체 실행 시간 9분 51초. 경고는 기존 Starlette/httpx deprecation이다. 기존 Backend 5단계까지의 609개는 모두 유지되었고 삭제·완화한 테스트는 없다. 6단계 신규 테스트는 135개다.

| 파일 | 개수 | 구분 | 내용 |
|---|---|---|---|
| `tests/test_recommendation_ranking.py` | 72 | A | 벡터 검증, 코사인(실제 노름), 정렬·동점, 반올림·`-0.0`, 순위 불가 후보, 사유 우선순위, 최신성 판정, 응답 불변식 |
| `tests/test_recommendation_api.py` | 34 | A | Mock Repository·Scheduler 기반 HTTP 계약, 인증·오류 코드, 응답 필드 집합(임베딩 미노출), `ensure_current` 호출 조건, 로그 내용 |
| `tests/test_recommendation_scheduler.py` | 8 | A | `state_snapshot` 일관성·None 조건, `ensure_current` 무시 규칙 |
| `tests/test_recommendation_sql.py` | 14 | B | 실제 PostgreSQL: 작품·시대별 후보 조회, 다른 시대·다른 사용자 데이터 격리, 남은 임베딩 행 무시, 좋아요한 연주도 후보 유지, 읽기가 데이터를 바꾸지 않음, `abInitialEmbedding` 미사용, 순위 불가 후보, 종단 순위 계산 |
| `tests/test_recommendation_integration.py` | 7 | C, D | GET → 실제 Scheduler → Mock AI → PostgreSQL 갱신과 재순위, 입력 없는 사용자 무예약, 갱신 중 좋아요 변경(오래된 결과 미저장), 트랜잭션 Snapshot 일관성, 상태 읽기 후 Version 증가 경쟁, 로그 |
| `tests/test_catalog.py` | (수정) | A | 라우트 개수 테스트에서 추천 경로만 제외 |

한계: D는 다른 트랜잭션의 커밋을 중간에 주입해 결과를 결정적으로 확인하는 방식이다. 실제 스레드 수준의 경쟁 조건과 부하는 검증하지 않았다.

## 3. 격리 환경 검증이 확인한 것과 못한 것

확인: 순위 규칙(동점 포함), 상태·사유·최신성 판정, 응답 불변식, 한 시대 한 임베딩만 사용, GET의 DB 비변경(Scheduler 경유 쓰기는 별개), 같은 Version 반복 호출의 중복 계산 없음, 갱신 중 오래된 결과 미저장, Snapshot 일관성.
확인하지 못함: 실제 AI 서버의 계산·응답, 실제 사용자 임베딩, 실제 추천 HTTP API, 운영 네트워크·인증·부하.

## 4. 실제 Supabase 카탈로그 읽기 전용 검증 (E)

사용자가 Windows PowerShell에서 읽기 전용 검증 스크립트(이후 `scripts/validate/`에 보존, 7절)를 직접 실행했고(2026-12-02) 그 출력 파일을 검토했다. 스크립트는 `SELECT/WITH/SHOW`만 허용하며 `READ ONLY`, `REPEATABLE READ` 트랜잭션에서 실행한다. 사용자 테이블, 추천 API, AI 서버는 사용하지 않았다.

**종료 코드 0, `PROBLEMS: none`.**

| 항목 | 결과 |
|---|---|
| DB | PostgreSQL 17.12, pgvector 0.8.2 (`extensions` 스키마) |
| 안전 확인 | 시작·종료 모두 `transaction_read_only = on`, `isolation = repeatable read`, 문장 제한 60초 |
| 카탈로그 | 작품 479, 연주 4,120, 연주가 있는 작품 471, 없는 작품 8 |
| 시대별 | baroque 작품 103 / 연주 446, classical_transition 132 / 1,982, romantic_impressionist 244 / 1,692 |
| 작품당 연주 수 | 0개 8, 1개 9, 2개 40, 3개 68, 4개 이상 354 작품. 중앙값 6, 평균 8.60, 최대 55 |
| 연주 임베딩 | 유효 4,120 / 4,120. NULL, 영벡터, 차원 오류, 비유한 값, 정규화 기준 위반 모두 0건 |
| L2 노름 | 최소 0.999999867, 최대 1.000000113 (pgvector `vector_norm` 교차 확인도 같은 범위, 기준 밖 0건) |
| 순위 가능 후보(유효 벡터 + 같은 시대)가 있는 작품 | 연주 있는 471작품 전부 1개 이상. 정확히 1개인 작품 9개 |
| 시대 일치 | 연주와 작품의 시대 불일치 0, NULL 0 |
| 재생 메타데이터 | `youtubeVideoID`, 클립 시작·끝, 전체 길이 누락 0, 끝 ≤ 시작 0, 끝 > 전체 길이 0, 연주자명 NULL 0 (앨범명 NULL 0) |
| `usable_vector` 판정 | 검증 스크립트의 독립 판정과 4,120/4,120 일치 |

### Python 대 pgvector 교차 검증

시대별 후보 수가 하위·중간·상위인 대표 작품 9개(후보 2~55개)에서 합성 벡터 4종(원핫 2, 난수 2)과 카탈로그 벡터 2종으로 비교했다.

| 항목 | 결과 |
|---|---|
| 비교 시나리오 | 계획 54, 완료 54, 건너뜀 0 |
| 비교한 유사도 점수 | 798개 |
| Top-1, Top-2, 하위 2개, 전체 순위 일치 | 모두 54/54 (동점 규칙 동일, 반올림 전 값) |
| 평균 절대 오차 | 1.395e-08 |
| 최대 절대 오차 | 1.294e-07 (잠정 허용치 1e-05 이내) |

오차는 pgvector가 float4로 저장·계산하는 데서 오는 수준이다. 이 결과는 Python 계산이 pgvector와 같은 순위를 만든다는 계산 일치성이며 추천 품질이 아니다.

### 성능 측정 (소표본, 참고용)

| 항목 | 결과 |
|---|---|
| DB 연결·트랜잭션 준비 | 280ms (1회 측정) |
| SQL 후보 조회 중앙값 | 8.08~14.76ms (대표 작품 9개, 후보 2~55개, 작품당 5회 측정) |
| Python 순위 계산 중앙값 | 0.075~2.624ms (작품당 50회 측정) |
| 실제 최대 후보 수 | 55 |

이 값은 검증 도구 안에서 잰 SQL 조회와 순위 계산 시간이다. **추천 HTTP API의 응답 시간이 아니다.** 인증, Android 통신, 대규모 동시 요청, 실제 AI 계산 시간은 측정하지 않았다. 현재 카탈로그 규모(작품당 최대 55개 후보)에서는 Python 순위 계산이 밀리초 단위이므로 방식을 유지하되, 대규모 운영 성능을 검증했다고 주장하지 않는다.

## 5. 이번 검증이 다루지 않은 것

- 실제 사용자 임베딩, 실제 추천 API 호출, 실제 AI 서버 호출(6단계에서는 직접 검증하지 않았다. 실제 AI 서버 검증은 4단계 기록).
- **추천 품질.** 사용자 만족도, Population Baseline 대비 개선, NDCG@K, 첫 추천 만족률 등은 후속 Evaluation(F)에서 측정할 대상이다.
- 실제 스레드 수준 경쟁, 부하, 다중 Worker, 운영 최소 권한 DB 역할.
- Android 실제 API 연동. Android 코드는 이 저장소에서 구현·테스트하지 않았다.

## 6. 알려진 한계와 후속 작업

- Android 실제 API 연동 미완료. Android와 Backend 메타데이터(시간·앨범명, 특징 태그와 `relativeValue`) 차이 확인 필요.
- 실제 사용자 Evaluation 미실행. 실제 추천 HTTP API의 운영 환경 종단 검증 미실행.
- 실제 스레드 수준 경쟁·부하 테스트 미실행.
- 계산 완료 Version이 DB에 저장되지 않아 재시작 후 `unknown`이며 재계산될 수 있다([`recommendations-api.md`](recommendations-api.md) 6절). 같은 Version의 실패는 자동 재시도하지 않는다. Scheduler의 드문 무동작 상태가 남아 있다.
- 추천 이유·시대별 취향 설명, Feedback, Re-ranking, 탐색 기록은 현재 계획에 없는 후속 검토 대상이다.
- 연주 없는 8개 작품의 검색 노출 UX 검토.

## 7. 재현

**자동화 테스트:** 격리 PostgreSQL(pgvector, 루프백, 이름이 `_test`로 끝나는 전용 DB)을 준비하고 `CLASSICFY_TEST_DATABASE_URL`을 해당 테스트 프로세스에만 설정한 뒤 `python -m pytest`를 실행한다. 기대 결과는 744 passed, 0 skipped(경고 1개). 변수가 없으면 SQL 테스트를 건너뛰므로 skipped가 0인지 확인한다. 같은 DB에 병렬 pytest를 실행하지 않는다.

**실제 카탈로그 검증:** [`scripts/validate/verify_catalog_readonly.py`](../scripts/validate/verify_catalog_readonly.py)와 [사용 설명서](../scripts/validate/README.md). 4절의 결과는 이 도구의 **이전 실행 버전**(기대 수량 479/4,120을 코드에 고정)으로 얻은 것이다. 저장소에 보존한 버전은 기대 수량을 `--expected-compositions`, `--expected-performances` 인자로 받도록만 바꿨으며(그 외 검증·안전 로직은 동일), 이 변경을 포함한 최종 버전 전체를 실제 Supabase에서 다시 실행하지는 않았다. 접속 문자열은 실행 프로세스에만 전달하고 결과 파일은 저장소에 넣지 않는다.
