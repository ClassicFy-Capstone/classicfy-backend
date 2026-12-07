# Cold Start 구현 및 검증 보고서 — Backend 5단계

> **과거 시점의 기록(5단계).** 문항, 테스트 수, 미검증 범위는 작성 당시 기준이다. 현재 문항은 [`cold-start-api.md`](cold-start-api.md) 6절, 최신 테스트 결과는 [`test-results.md`](test-results.md), 운영 반영은 [`deployment-record.md`](deployment-record.md)를 본다.

시대별 A/B Cold Start API의 구현 구조와 검증 결과를 기록한다. API 사용법은 [`cold-start-api.md`](cold-start-api.md)를 본다. 이 문서는 개발 환경 검증 기록이며 운영 환경 검증이 아니다. 저장소 밖의 검증 도구와 기록(기준 상태 파일, 실행 기록, 복구 SQL, Backend 로그)은 계정 식별 정보를 포함하므로 저장소에 넣지 않았고, 아래에는 집계 결과만 적는다.

## 1. 구현 목표

- 시대별 A/B 비교로 최초 취향 벡터를 만드는 API 2개(상태 조회, 선택 제출)를 기존 Backend에 추가한다.
- 기존 ERD와 Migration, 기존 Likes·AI 연동 API의 계약은 바꾸지 않는다. 새 테이블, 컬럼, Migration은 없다.
- 팀과 합의한 정책: 좋아요나 사용자 임베딩 행이 있는 시대는 시작 불가, 미완료 시대의 마지막 좋아요 삭제 후 재허용, 최초 완료 시 선택 연주 벡터를 `abInitialEmbedding`과 `embedding`에 저장, 완료 시대의 재제출은 어떤 승인 연주든 변경 없는 200, `eraKeyword` 불변, AI 서버 미설정·장애여도 최초 완료는 201.
- 문항은 Backend 코드 상수(시대별 작품 1개, 연주 2개)이며 제출 시 DB 데이터로 다시 검증한다.

## 2. 기존 Backend와의 연동 구조

| 구성 | 파일 | 역할 |
|---|---|---|
| 문항 상수 | `cold_start_questions.py` | 시대별 승인 작품·연주 ID. 읽기 전용 매핑, 변경 불가 |
| 스키마 | `schemas/cold_start.py` | 요청(`performanceID`만, 추가 필드 거부), 응답(추가 필드 거부) |
| Repository | `repositories/cold_start.py` | 상태 조회, 선택 Transaction |
| Router | `routers/cold_start.py` | GET, POST, 오류 매핑, COMMIT 이후 알림 |
| 알림 헬퍼 | `routers/scheduling.py` | 좋아요 Router와 공용. 실제 변경이 있을 때만 Scheduler에 알림 |
| 수정 | `routers/likes.py`, `main.py` | 공용 헬퍼 사용, Router 등록 |

기존 Likes Router의 `schedule_embedding`은 공용 헬퍼를 호출하는 얇은 함수로 남겼고 응답 모델과 동작은 그대로다. 재사용한 기존 요소: `lock_profile`, `increase_version`, `validated_era`, `ERA_COLD_START_INDEX`, `parse_vector`/`validate_embedding`, `write_connection`/`read_connection`, `CurrentUser`, 기존 `ErrorResponse`와 전역 오류 처리. AI Client, Embedding Service, Scheduler는 수정하지 않았다.

## 3. DB Transaction과 동시성 보호

최초 완료는 하나의 `write_connection` Transaction에서 다음 순서로 처리한다.

1. 제출 연주가 해당 시대의 승인 A/B인지 상수로 확인한다(아니면 422, DB 접속 없음).
2. 사용자 프로필 행을 `FOR UPDATE`로 잠근다. Likes와 AI 결과 저장이 쓰는 것과 같은 잠금, 같은 순서다.
3. 선택 연주의 존재, 작품(문항 작품과 일치), 연주와 작품의 시대 일치, Embedding 유효성(64차원, 유한, 영벡터 아님, norm 허용 오차)을 확인한다. 승인 연주가 DB에 없거나 이상하면 서버 데이터 문제로 500이다.
4. 이미 완료한 시대면 저장된 두 벡터가 모두 유효한지만 확인하고 **변경 없이** 200 `changed:false`로 끝낸다. 선택한 ID와 기존 벡터는 비교하지 않는다(선택 ID를 저장하지 않는다). 저장 상태가 비정상(행 없음, 벡터 NULL이나 무효)이면 성공으로 보지 않고 500이다.
5. 미완료 시대면 좋아요(연주·작품 시대 검증 포함)와 임베딩 행을 확인하고 하나라도 있으면 409다. 비정상 좋아요(시대 NULL·불일치)가 있으면 조용히 무시하지 않고 500이다.
6. 일반 `INSERT`로 `embedding`, `abInitialEmbedding`(검증한 같은 텍스트), `updatedAt = clock_timestamp()`를 저장한다. `ON CONFLICT`를 쓰지 않으므로 예상 밖 충돌은 무시되지 않고 전체 롤백된다. 기존 행은 덮어쓰지 않는다.
7. 해당 시대 플래그만 `0 → 1`로 조건부 `UPDATE`하고 영향 행이 정확히 1개인지 확인한다.
8. `increase_version`으로 `requestVersion`을 올린다.

COMMIT 이후에만 Router가 Scheduler에 알린다(알림 실패는 응답을 바꾸지 않는다). 모든 판단은 프로필 잠금 **이후** 다시 하므로 GET 결과는 안내용이다. 이 구조로 같은 시대의 동시 제출은 정확히 한 번만 완료되고, 다른 시대의 동시 제출은 모두 완료되며, 좋아요와의 경쟁은 먼저 잠금을 얻은 쪽이 이긴다.

## 4. requestVersion 관리

- 최초 완료는 정확히 +1이다. 재제출, 거부(409, 422), GET, 롤백은 올리지 않는다.
- AI 결과 저장은 Version을 올리지 않는다. 저장은 프로필을 잠근 뒤 요청 당시 Version과 현재 Version이 같을 때만 수행하므로, A/B 완료나 좋아요로 Version이 올라간 뒤 도착한 오래된 응답은 폐기되고 최신 Snapshot으로 다시 계산된다.
- Version은 **되돌리지 않는다.** 테스트 데이터를 복구할 때도 감소가 아니라 +1이었다. 이유는 진행 중이던 AI 응답이 복구된 상태를 되살리는 것을 막기 위해서다. 격리 DB의 대조 시험에서 Version을 올리지 않고 복구하면 복구 전 Version의 오래된 응답이 저장되어 플래그가 0인 시대에 임베딩 행이 되살아나 Cold Start가 막히는 것을 재현했다.

## 5. 초기 임베딩과 현재 임베딩의 구분

| 컬럼 | 의미 | 변경 시점 |
|---|---|---|
| `abInitialEmbedding` | 최초 선택 시점의 고정 초기 취향 | 최초 완료 시 저장, 이후 어떤 경로로도 변경되지 않음(AI 저장은 이 컬럼을 쓰지 않음) |
| `embedding` | 현재 취향 | 최초 완료 시 선택 벡터, 이후 AI 계산 결과로 교체 |

AI 요청의 `abProfiles`에는 완료한 시대의 `abInitialEmbedding`이, `likes`에는 현재 일반 좋아요 전체가 들어간다(기존 4단계 구조). 완료 직후 `embedding`은 AI가 계산한 값이 아니라 선택 벡터의 복사본이므로 `hasEmbedding`은 "현재 임베딩이 있다"는 뜻일 뿐 최신성을 보장하지 않는다. `updatedAt`은 마지막 쓰기 시각(Cold Start 저장 또는 AI 저장)이다.

## 6. AI Scheduler 연동 방식

기존 Scheduler를 그대로 쓴다(사용자별 trailing-edge 디바운스, 재시도, 동시 요청 제한). 새 Scheduler나 큐는 없다. 최초 완료가 COMMIT되면 Router가 `notify(userID, 새 Version)`을 호출하고 AI 서버가 없으면 Scheduler가 비활성이라 호출은 생략된다. AI 계산을 기다리지 않고 201을 반환한다. 4단계의 한계(단일 Worker, 메모리 큐, 재시작 시 유실, `ensure_current` 미연결)는 이번에 해결하지 않았다.

## 7. 자동화 테스트 결과

환경: Docker의 격리 PostgreSQL 16 + pgvector 0.8(루프백, `*_test` 전용 DB). AI는 `httpx.MockTransport`이며 실제 Supabase, 실제 AI 서버는 사용하지 않았다.

| 구분 | 개수 |
|---|---|
| 기존 Backend 테스트 | 385 |
| `tests/test_cold_start_schemas.py` (문항 상수와 스키마 단위) | 105 |
| `tests/test_cold_start_sql.py` (Repository, 격리 DB) | 64 |
| `tests/test_cold_start_api.py` (HTTP 계약, 알림 규칙, OpenAPI) | 40 |
| `tests/test_cold_start_integration.py` (Router + Repository + Scheduler + Mock AI) | 9 |
| `tests/test_cold_start_concurrency.py` (동시 HTTP 요청) | 6 |
| 신규 Cold Start 합계 | 224 |
| **전체** | **609 passed, 0 failed, 0 skipped** |

경고 1개는 기존 Starlette/httpx deprecation이다. 최종 전체 실행은 약 9분이 걸렸다. 통합 및 동시성 테스트 15개는 5회 반복해 모두 통과했다(한 환경에서의 안정성 확인이며 모든 경쟁 조건의 부재를 증명하지 않는다).

주요 확인 사항: 세 시대 각 연주의 최초 완료와 저장값, 재제출의 완전한 불변, 좋아요·임베딩 행·좋아요+행 존재 시 409와 다른 시대의 독립성, 마지막 좋아요 삭제 후 재허용, 완료 후 좋아요가 초기 벡터를 바꾸지 않음, 승인 연주 데이터 이상(누락, 다른 작품, 시대 불일치, NULL·영벡터·비정규화 임베딩)의 500, INSERT 충돌·UPDATE 0행·Version 단계 실패·응답 생성 실패 시 전체 롤백, 같은 시대 8개 동시 제출(정확히 1회 완료)과 다른 시대 동시 제출(모두 완료, Version +n), 좋아요와의 경쟁, 오래된 AI 응답 폐기, COMMIT 이후에만 알림(독립 DB 연결로 확인), 알림 실패·AI 미설정·AI 장애에서도 201.

**오프라인 도구 시험은 위 609개와 별개이며 합산하지 않는다.** 검증용 도구(저장소 밖)의 자체 시험: 복구 SQL 격리 PostgreSQL 시험 76, 실제 Supabase 사전 점검 도구 21, Mock AI 검증 도구 76, STEP 5-B 복구 실행기 26, 실제 AI 검증 도구 80, STEP 5-C 복구 준비 도구 22, STEP 5-C 복구 실행기 18.

## 8. 코드 리뷰와 보완 결과

독립 코드 리뷰(ChatGPT가 소스를 정적으로 검토)에서 Transaction 원자성, 프로필 잠금, Version, 초기 임베딩 불변성, 중복 제출, 인증, Scheduler 연동, Likes 호환성에 중대한 결함은 없었고 보완 사항 4건(주로 테스트)이 제안되었다.

| 항목 | 처리 |
|---|---|
| R-01 초기 임베딩 확인의 시간 경쟁 | **존재 확인.** AI를 막지 않으면 DB를 읽기 전에 AI 결과가 저장될 수 있음을 변이로 재현(테스트 3개 실패). 디바운스를 비동기로 보류하는 방식으로 두 테스트를 고쳤고(sleep을 늘리지 않음) 이후 15개를 5회 반복해 통과 |
| R-02 COMMIT 이후 알림 | 독립 DB 연결이 알림 순간의 완료 플래그, 두 벡터, Version을 읽어 확인하고 실제 Scheduler 전달도 확인하는 테스트 2개 추가. 거부·변경 없는 요청은 알림이 없음을 확인 |
| R-03 `updatedAt` | AI 저장 후 `updatedAt` 증가, 현재 임베딩 교체, 초기 임베딩 불변, AI 저장이 Version을 올리지 않음을 보강 |
| R-04 전역 검증 오류 처리 | 변경하지 않음. 처리기는 입력값을 제거하지만 `loc`에 사용자가 보낸 추가 필드 **이름**이 나타날 수 있음을 인지(값 노출 아님). 문서에서 "입력 정보가 전혀 노출되지 않는다"고 일반화하지 않는다 |

테스트 검증력은 변이로도 확인했다(프로필 잠금 제거 시 동시 제출 테스트 실패, 알림 호출 제거 시 3개 실패, `ON CONFLICT DO NOTHING` 추가나 영향 행 확인 제거 시 롤백 테스트 실패 등, 확인 후 모두 원복). `changed` 조건을 `True`로 바꾸는 변이는 알림 헬퍼가 `version=None`도 건너뛰므로 동작이 같은 변이라 감지되지 않는 것이 정상이다.

## 9. 복구 SQL 격리 검증 결과

실제 Cold Start 상태는 API로 되돌릴 수 없어서, 실제 DB의 **전용 테스트 계정** 상태를 원복하는 일회성 복구 SQL을 만들었다. 이는 서비스 기능이 아니며 저장소에 포함하지 않았고 팀원에게 일반 관리 기능으로 제공하지 않는다.

- 단일 `DO` 문이라 어떤 클라이언트에서도 전부 반영되거나 아무것도 바뀌지 않는다. 프로필 `FOR UPDATE` 후 모든 조건을 재확인하고, 대상 시대의 임베딩 행 1개 삭제와 해당 시대 플래그 0 복구만 한다. Version은 +1이다.
- 안전 조건: 대상 계정이 금지 계정이 아니고 Auth 신원(비익명, 이메일 해시)이 사전 점검과 일치, 기대 Version은 `시작 Version + 실제 커밋된 변경 수`로 계산(복구 직전에 읽은 값을 쓰지 않음), 닉네임·`eraKeyword`·탐색 기록 해시 일치, 좋아요 0, 임베딩 행 정확히 1개(baroque), 초기 벡터가 선택 연주와 일치, 승인 연주의 시대 확인.
- 격리 PostgreSQL 시험 **76개 통과**: 정상 경로(복구 후 상태가 기준과 같고 Version +1, 재실행 거부, Cold Start 재완료 가능), 제3 계정이 같은 상태여도 신원 불일치로 거부, 입력 누락·형식 오류, 상태 불일치 다수(플래그, Version, 좋아요, 임베딩 행, 벡터, 닉네임, `eraKeyword`, 탐색 기록, Catalog 데이터), 외부 트리거로 DELETE 후 UPDATE를 일부러 실패시키는 등의 전체 롤백, 잠금 대기 후 성공·대기 중 변경으로 중단·잠금 시간 초과, 복구와 오래된 AI 결과 저장의 경쟁, 변이 7종 감지. pgvector 연산자는 스키마를 명시해야 한다는 점(`OPERATOR(extensions.<>)`)도 이 시험에서 발견했다.
- 이메일 해시 대조는 복사 실수를 막는 장치일 뿐 완전한 권한 통제가 아니다. 최종 판단은 실행자가 마스킹된 계정 ID를 Supabase 대시보드와 직접 대조하는 것이다.

## 10. 실제 Supabase + Mock AI 통합 검증 (STEP 5-B)

전용 테스트 계정 A(상태 변경)와 B(읽기 전용), 로컬 Backend 단일 Worker, 로컬 Mock AI(디바운스 3초, 재시도 1초·2초), 실제 Supabase PostgreSQL 17.12와 pgvector 0.8.2. 변경은 Cold Start와 Likes API로만 했고 DB 접속은 읽기 전용이었다.

| 단계 | 내용 | 결과 |
|---|---|---|
| B1 | GET 초기 상태 | 세 시대 모두 `canStart:true`, `hasEmbedding:false`, 승인 문항 일치 |
| B2 | 좋아요 → Cold Start → 삭제 | 409 `personalization exists`(Version·AI 호출 불변), 삭제 후 행 제거와 `canStart:true`(재허용) |
| B3 | Mock AI HTTP 500 중 최초 완료 | 201, 요청 1회와 재시도 2회(총 3회), 재시도 소진 후에도 완료 플래그와 초기·현재 임베딩 유지 |
| B4 | 같은 연주, 다른 연주 재제출 | 둘 다 200 `changed:false`, Version·`updatedAt`·임베딩 불변, AI 호출 없음 |
| B5~B6 | AI 정상화 후 좋아요 등록·삭제 | 현재 임베딩 갱신, 초기 임베딩 불변, `updatedAt` 증가, AI 저장은 Version을 올리지 않음 |
| B7 | 격리 | 계정 B(Version 2 포함), 다른 시대, 닉네임·`eraKeyword`·탐색 기록, Catalog 불변 |

Version 34 → 실제 변경 5회 → 39 → 복구 후 40. 단계별 확인 46개가 모두 통과했다. **Mock AI의 벡터는 연동 확인용 시험값이며 실제 계산 알고리즘의 정확성을 검증한 것이 아니다.**

## 11. 실제 Supabase + 실제 AI 통합 검증 (STEP 5-C)

환경: 로컬 Backend 단일 Worker(운영 기본값: 디바운스 2초, 기본 재시도), 실제 Supabase, SSH 터널을 통한 실제 AI 서버, 로컬 통과형 프록시(요청을 변경 없이 전달하고 응답을 그대로 반환하며 호출만 기록). AI 서버 설정 변경과 장애 주입은 하지 않았다. 대상: baroque, 최초 선택 `performance_2075`(`composition_397`), 좋아요 X1 `performance_2473`(`composition_506`)과 Y1 `performance_1785`(`composition_342`). 시작 Version 40.

| 단계 | 동작 | HTTP | Version | likeCount | workCount | abWeight |
|---|---|---|---:|---:|---:|---:|
| D1 | 최초 A/B | 201 | 41 | 0 | 0 | 1.0 |
| D2 | X1 좋아요 | 201 | 42 | 1 | 1 | 0.3 |
| D3 | Y1 좋아요 | 201 | 43 | 2 | 2 | 0.0 |
| D4a | X1 삭제 | 200 | 44 | 1 | 1 | 0.3 |
| D4b | Y1 삭제 | 200 | 45 | 0 | 0 | 1.0 |

- 실제 변경 5회, 실제 AI 계산 요청 5회(프록시 기록, 거절 0회, 상한 12회), AI 실패 0회. 모든 AI 요청이 승인된 테스트 계정 A와 baroque에 대한 것이었다.
- 모든 단계에서 `abInitialEmbedding`이 유지되었고 AI 저장은 Version을 올리지 않았으며 `updatedAt`이 갱신되었다. 계정 B와 다른 시대는 불변이다. 단계별 확인 76개가 모두 통과했다(참고 확인 1개 포함).
- D1에서는 프록시가 실제 AI 응답을 Backend에 돌려주기 전에 DB를 읽었다. 읽기 직후 응답 전달 횟수가 0이고 보류 시간 초과가 없음(`delivered=0`, `hold_timed_out=False`)을 확인해, 그 시점의 초기·현재 임베딩이 선택 연주 벡터로 저장된 상태였음을 증명했다(AI 결과와 구분됨).
- D3의 최신순 기준: 올바른 순서와 역순의 독립 기준값 차이가 5.82e-3이라 허용 오차(1e-5)보다 훨씬 커서 이 시험이 순서 오류를 구분할 수 있다.
- 기대 계산은 AI 응답이 아니라 DB의 연주 벡터, 실제 `createdAt`, 초기 임베딩으로 독립 계산했다(작품별 평균 정규화, 최근 순서 `0.95^r`, `abWeight`에 따른 혼합, 최종 L2 정규화. 규칙은 AI 담당자가 확인한 4단계 규칙).

## 12. 실제 테스트 데이터 복구 결과

| 검증 | 시작 | 변경 후(복구 직전) | 복구 후 |
|---|---:|---:|---:|
| STEP 5-B (Mock AI) | 34 | 39 | 40 |
| STEP 5-C (실제 AI) | 40 | 45 | 46 |

두 번 모두 복구 SQL은 게이트(파일 해시, 입력값, Auth 신원, 상태 확인)를 통과한 뒤 별도 승인으로 실행했고 `recovery ok`와 사후 검증이 통과했다. 최종 상태:

- 계정 A: Version 46, 완료 플래그 `[0,0,0]`, 좋아요 0, 사용자 임베딩 0행, 탐색 기록 0, 닉네임·`eraKeyword`·신원 기준 상태와 동일
- 계정 B: Version 2와 전체 기준 상태 유지
- Catalog: Composition 479개, Performance 4,120개(변화 없음)
- 복구 직후와 60초 뒤 재검사에서 임베딩 행이 다시 생기지 않았고, 계정 A·B의 실제 GET Cold Start가 세 시대 모두 초기 상태를 반환했다.

자료 출처: STEP 5-B와 5-C의 단계별 실행 기록(변경 요청, 버전 전후, 확인 결과, 수치)은 저장소 밖 로컬 파일에서 직접 확인했다. 복구 SQL 실행과 복구 직후 검증의 화면 출력은 로컬 로그 파일로 저장되지 않아 사용자가 실행한 출력 보고에 근거한다(복구 후 Backend 로그와 실행용 파일은 로컬에 존재).

## 13. 정량적 수치 비교

기준값은 AI 응답이 아니라 독립 계산 결과다. 허용 오차는 STEP 5-A에서 정한 값이다.

| 단계 | HTTP 응답 대 독립 기준 최대 절대 오차 | DB 저장값 대 HTTP 응답 최대 절대 오차 |
|---|---:|---:|
| D1 | 0 | 1.20e-8 |
| D2 | 3.75e-9 | 1.21e-8 |
| D3 | 5.55e-17 | 1.30e-8 |
| D4a | 5.55e-9 | 1.70e-8 |
| D4b | 0 | 1.20e-8 |
| 전체 최대 | **5.55e-9** (기준 1e-5) | **1.70e-8** (기준 1e-6) |

- D1과 D4b의 현재 임베딩 대 초기 임베딩: 최대 절대 오차 3.00e-8(기준 1e-6), 코사인 유사도 0.9999999999999998(기준 1−1e-9 이상).
- L2 norm 오차 최대 1.11e-16(기준 0.001). 모든 단계에서 HTTP 응답 대 독립 기준의 코사인 유사도는 기준(0.999999)을 크게 넘었고, 로그의 반올림된 `1.0`은 수학적 동일성을 뜻하지 않는다.
- DB 저장값과 HTTP 응답의 1e-8 수준 차이는 pgvector의 단정밀도(float4) 저장 때문이다(4단계 실측 1.1~1.7e-8과 같은 수준). 초기 임베딩도 float4로 저장된 값이므로 현재 대 초기의 3.0e-8 차이는 같은 원인과 재정규화의 영향이다.

## 14. 검증 범위와 제한 사항

- **범위:** 실제 통합 검증은 baroque의 지정 연주와 전용 테스트 계정 2개에 대해서만 했다. 세 시대 전체의 동작, 동시성, 오류 경로는 격리 PostgreSQL 자동화 테스트 결과이며 실제 환경 결과와 구분한다.
- **실제 AI:** 5회 요청이 모두 성공한 것은 이번 관측 결과이며 운영 가용성이나 성공률을 보장하지 않는다. 실제 AI 서버의 장애·재시도는 실제 서버를 중단하지 않았기 때문에 시험하지 않았고, AI 장애 시나리오는 Mock AI 환경에서만 확인했다. 실제 AI 서버의 배포 버전은 따로 확인하지 않았으나 관측된 결과는 합의된 계산 규칙과 일치했다.
- **오래된 응답:** 60초 뒤 재검사는 복구 후 지연된 변화가 없음을 관측한 것이다. 오래된 AI 응답을 의도적으로 주입한 시험은 격리 DB에서만 했다.
- **권한:** 실제 DB 검증에 쓴 `postgres` 역할은 RLS를 우회한다. 운영용 최소 권한 DB 역할 검증은 하지 않았다.
- **운영 조건:** 운영 환경의 TLS와 AI 인증, 부하·대량 호출, 다중 Worker와 다중 인스턴스 검증은 범위 밖이다. AI 호출은 SSH 터널을 통한 개발 환경 경로이며 운영 구성의 검증이 아니다.
- **알려진 한계(4단계 유지):** 단일 Worker 전제, 메모리 작업 큐(재시작 시 대기 작업 유실), `ensure_current` 미연결, 재시도 소진 버전은 더 높은 Version의 변경이 있어야 재개된다. 따라서 완료 직후 서버가 재시작되면 현재 임베딩이 선택 벡터의 복사본으로 남을 수 있다.
- **검증 방법의 한계:** 사용자가 실제로 영상을 재생했는지는 Backend가 검증할 수 없다. 서버는 선택한 연주 ID를 저장하지 않는다.
- 추천 품질, 사용자 만족도, 개인화 성능은 이 검증의 대상이 아니다. 계산 일치성만 확인했으며 별도의 사용자 연구에서 평가한다.

## 15. 재현 절차와 주의 사항

**자동화 테스트(저장소 내)**

1. 격리 PostgreSQL(pgvector 설치, 루프백, 이름이 `_test`로 끝나는 전용 DB)을 준비하고 `CLASSICFY_TEST_DATABASE_URL`을 해당 테스트 프로세스에만 설정한다. 실제 Supabase와 `CLASSICFY_AI_SERVER_URL`은 설정하지 않는다.
2. `python -m pytest`로 전체를 실행한다. 기대 결과는 609 passed, 0 skipped(경고 1개). SQL 테스트는 변수가 없으면 건너뛰므로 skipped가 0인지 확인한다.

**실제 환경 검증(저장소 밖 도구로 수행, 이 저장소에는 포함하지 않음)**

1. 읽기 전용 사전 점검으로 전용 테스트 계정 A·B의 기준 상태(Version, 완료 플래그, 좋아요·임베딩 행, 해시)를 파일로 기록한다. 예상 밖 데이터가 있으면 중단하고 삭제하거나 초기화하지 않는다.
2. 변경은 명시적 승인(`--confirm`) 뒤에만, 허용 목록의 Cold Start·Likes 요청만 보낸다. 요청 전후를 기록하고 커밋 여부는 HTTP 상태가 아니라 읽기 전용 Version 확인으로 판단하며 불명확하면 중단한다.
3. 실제 AI 검증은 AI 담당자와 호출 시간대를 공유하고, SSH 터널과 로컬 통과형 프록시를 쓴다. 호출 상한(12회)을 두고 AI 주소는 Backend 자식 프로세스에만 설정한다.
4. 테스트 데이터 복구가 필요하면 위 9절의 방식으로 복구 SQL을 격리 DB에서 먼저 시험하고 게이트, 별도 승인, 사후 검증(60초 후 재확인 포함)을 거친다. Version은 되돌리지 않는다.

**주의:** 실제 계정 식별값, 해시 원문, 접속 정보, 토큰, SSH 정보는 문서와 저장소에 남기지 않는다. Cold Start는 API로 취소할 수 없으므로 전용 테스트 계정이 아닌 계정으로 실제 검증을 하지 않는다. 운영 DB 복구용 SQL을 일반 기능으로 배포하지 않는다.

관련 문서: [`ai-embedding-integration.md`](ai-embedding-integration.md), [`ai-embedding-supabase-verification.md`](ai-embedding-supabase-verification.md), [`ai-embedding-real-server-verification.md`](ai-embedding-real-server-verification.md), [`likes-api.md`](likes-api.md), [`auth-api.md`](auth-api.md), [`catalog-api.md`](catalog-api.md).
