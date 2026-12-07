# AI 사용자 Embedding 연동 (Backend 4단계)

좋아요의 **실제 변경**을 AI 서버의 시대별 사용자 Embedding 계산으로 연결하고 결과를 DB에 안전하게 저장한다. 기존 Likes API 계약, `requestVersion` 정책, Embedding 삭제·보존 정책, 승인된 ERD는 변경하지 않았다. 새 테이블·컬럼·Migration은 없다.

## 1. AI API 계약

`POST {CLASSICFY_AI_SERVER_URL}/user-embeddings/calculate` (`application/json`). AI 서버는 Backend가 보낸 데이터만 사용하며 DB를 조회·변경하지 않는다.

**요청**: `userID`(UUID), `requestVersion`(0 이상 정수), `abProfiles`, `likes`.

- `abProfiles`: `isEraColdStart`가 1인 시대의 **고정된 `abInitialEmbedding`**(현재 `embedding` 아님). 완료 시대의 초기 벡터가 없거나 잘못되면 제외하지 않고 데이터 오류로 처리한다.
- `likes`: A/B 완료 여부와 무관한 현재 유효 좋아요 **전체**(같은 작품의 여러 연주 모두 포함). 항목: `performanceID`, `compositionID`, `eraGroup`, `performanceEmbedding`, `createdAt`(시간대 포함 ISO-8601, 재등록 시 최신 값).
- 닉네임·이메일·Access Token은 보내지 않는다. 같은 `performanceID`·같은 시대의 `abProfiles` 중복은 허용하지 않는다.

**응답**: `userID`, `requestVersion`, `computedAt`(UTC ISO-8601), `eraEmbeddings[]` = `eraGroup`, `embedding`, `likeCount`(시대 내 좋아요 연주 수), `workCount`(고유 `compositionID` 수), `abWeight`.

**Embedding 검증(입력·출력 공통)**: 정확히 64개, 실제 숫자만(Boolean·숫자 문자열·NULL 불가), NaN/Infinity/영벡터 불가, |L2 norm − 1| ≤ 0.001. Pydantic 자동 변환에 의존하지 않고 직접 검사한다(`schemas/ai.py`).

**HTTP**: 200 성공 / 422 입력 위반·정규화 불가 / 500 AI 내부 오류.

### 수정된 시대 계산 규칙

AI 명세의 "A/B 완료 시대만 계산"은 적용하지 않는다. **계산 대상 = `abProfiles` 시대 ∪ `likes` 시대.** 응답은 대상 시대를 각각 정확히 한 번 포함해야 하며(순서 무관, `eraGroup`으로 구분) 누락·중복·요청하지 않은 시대가 있으면 응답 전체를 거부한다. 대상이 하나도 없으면 AI를 호출하지 않는다. 일부 시대만 입력이 없으면 그 시대만 제외한다.

| 상태 | `abWeight` |
|---|---|
| A/B 미완료 + 좋아요 없음 | 계산 안 함 |
| A/B 미완료 + 좋아요 있음 | 0.0 |
| A/B 완료 + 좋아요 작품 0개 | 1.0 |
| A/B 완료 + 좋아요 작품 1개 | 0.3 |
| A/B 완료 + 좋아요 작품 2개 이상 | 0.0 |

### 임베딩 계산 규칙

Backend는 아래를 구현하지 않으며 AI 서버가 수행한다. 규칙별 근거를 구분한다.

- **[담당자 확인]** 2026-12-01 AI 서버 담당자에게 질문한 **네 가지 세부 규칙**(3, 4, 5의 순위 가중치, 6의 1작품 혼합식)이 의도한 방식과 일치함을 확인받았다("넵 맞습니다"). 확인 경위와 한계는 `ai-embedding-real-server-verification.md` 4·11절.
- **[기존 명세·검증]** 나머지는 기존에 합의된 계산 요약(작품별 평균 + L2 정규화, 순위 감쇠 가중평균, A/B 혼합, 최종 L2 정규화)과 `abWeight` 표, 실제 서버 검증(독립 기준 계산과 일치, 17/17)에 근거한다. 담당자에게 별도로 재확인한 항목은 아니다.

1. 시대별로 독립 계산한다. [기존 명세·검증]
2. 작품 벡터 = 같은 작품에 속한 좋아요 연주 임베딩의 평균을 L2 정규화한 값. [기존 명세·검증]
3. 작품의 최근 좋아요 시각 = 해당 작품 내 좋아요 시각의 **최댓값**. [담당자 확인]
4. 작품을 최근 시각 내림차순으로 정렬하고, 시각이 같으면 `compositionID` **문자열 오름차순**(예: `composition_10`이 `composition_9`보다 앞). [담당자 확인]
5. 순위별 가중치 = `0.95^r` (**r은 0부터 시작**, 가장 최근 작품이 r=0). [담당자 확인] 작품 벡터의 가중합을 L2 정규화해 좋아요 기반 임베딩을 얻는다. [기존 명세·검증] 순위 시작점은 최종 정규화로 상쇄되어 수학적 테스트로는 식별되지 않았고 담당자 확인으로 확정되었다.
6. A/B 혼합(기존 `abWeight` 정책, 위 표): 좋아요 작품 0개 → A/B 초기 임베딩, 좋아요 작품 2개 이상 또는 A/B 없음 → 좋아요 기반 임베딩만 사용(`abWeight` 0.0) [기존 명세·검증]. **A/B 존재 + 좋아요 작품 1개 → `normalize(0.3 × AB + 0.7 × 좋아요 기반 임베딩)`** [담당자 확인].
7. 최종 결과는 L2 정규화되며, 정규화할 수 없는 영벡터는 HTTP 422로 응답한다. [기존 명세·검증]

Backend는 `likeCount`·`workCount`·`abWeight`를 요청 Snapshot과 **대조만** 한다. 작품별 평균·감쇠 가중평균·A/B 혼합은 AI 서버 책임이며 Backend에서 구현하지 않는다.

## 2. 전체 흐름

```
PUT/DELETE 좋아요 ──COMMIT──▶ result.changed? ──▶ scheduler.notify(user, version)   (thread-safe)
                                                     │ 사용자별 trailing-edge debounce (기본 2초)
                                                     ▼
   to_thread: Snapshot 조회(read_connection, REPEATABLE READ, 연결 종료)
                                                     ▼
   httpx.AsyncClient ──▶ AI 서버 (DB 연결·잠금 없음)
                                                     ▼
   응답 전체 검증(UUID/Version/시대/차원/벡터/메타데이터)
                                                     ▼
   to_thread: write_connection → 프로필 FOR UPDATE → Version 대조 → 전체 시대 UPSERT → COMMIT
```

- 트리거는 **COMMIT 이후**, `changed=True`일 때만이다. 중복 PUT/DELETE, GET, 실패·인증 실패에서는 예약하지 않으며 debounce도 초기화하지 않는다. 예약 중 예외가 나도 이미 COMMIT된 좋아요 응답은 바뀌지 않는다.
- Version은 변경 Transaction에서 확정된 값을 `LikeMutationResponse`의 비직렬화 내부 속성(`_request_version`)으로 전달한다. 공개 응답 필드는 그대로다.
- 구성: `repositories/embeddings.py`(Snapshot·저장), `schemas/ai.py`(계약·검증), `services/ai_client.py`(HTTP·오류 분류), `services/embedding_service.py`(1회 계산 흐름), `services/embedding_scheduler.py`(debounce·동시성·재시도), `main.py` lifespan(Scheduler·HTTP Client 수명).
- `CLASSICFY_AI_SERVER_URL`이 없으면 Scheduler는 비활성(None)이며 Likes API는 기존과 동일하게 동작한다.

## 3. Debounce·재시도·동시성

| 설정(환경 변수 `CLASSICFY_` 접두) | 기본값 |
|---|---|
| `AI_SERVER_URL` | 없음(비활성) |
| `AI_DEBOUNCE_SECONDS` | 2 |
| `AI_CONNECT_TIMEOUT_SECONDS` / `AI_READ_TIMEOUT_SECONDS` | 3 / 15 |
| `AI_MAX_RETRIES` | 2 (최초 이후) |
| `AI_RETRY_DELAYS_SECONDS` (JSON) | `[2,5]` |
| `AI_MAX_CONCURRENCY` | 2 (전체 동시 AI 요청) |

- 사용자별 asyncio Task 1개가 debounce → 계산 → 재시도를 순서대로 수행하므로 **사용자별 AI 요청은 최대 1개**이고, 종료 처리가 새 작업의 상태를 지우는 경쟁이 없다. 전체 동시 요청은 Semaphore로 제한한다.
- 전체 동시 요청 슬롯을 기다리는 동안(최초 시도·재시도 모두) 더 새로운 실제 변경이 등록되면 슬롯 획득 직후 이를 확인하고, 슬롯을 점유한 채 기다리지 않고 반환한 뒤 마지막 변경 기준으로 debounce를 다시 수행한다.
- 처리 중 예기치 않은 예외가 나면 그 Version만 `failed_version`으로 기록하고(재시도·재등록 없음) 이미 등록된 더 높은 Version은 추가 이벤트 없이 계속 처리한다.
- 실행 중 새 변경이 오면 진행 중 요청을 취소하지 않고 `latest_version`만 갱신한다. 종료 후 최신 Snapshot으로 다시 계산한다.
- 이벤트 Version이 이미 등록된 값(`latest_version`)이거나 이미 처리한 값(`done_version`) 이하이면 무시한다. 역순 도착·중복 이벤트가 debounce를 초기화하거나 불필요한 계산을 만들지 않는다.
- **재시도 대상**: 연결 오류, Timeout, 429, 5xx, 일시적 DB 읽기·저장 오류. **재시도 안 함**: 422·기타 4xx, 비JSON, 응답 계약 위반(UUID·Version·시대·벡터·메타데이터), 저장 데이터 오류. 재시도마다 Snapshot을 새로 읽는다. 재시도 대기 중 더 새로운 실제 변경이 오면 이전 재시도를 버리고 새 작업(재시도 횟수 초기화)으로 대체한다.
- 재시도 소진·영구 오류가 나면 해당 Version을 `failed_version`으로 기록하고 같은 Version은 다시 등록하지 않는다. 더 높은 Version의 실제 변경이 오면 재개한다. 기존 정상 Embedding과 COMMIT된 좋아요는 그대로 유지된다.
- 로그에는 사용자 ID·Version·오류 종류만 남기며 토큰, 요청 Body, Embedding 배열, DB 연결 정보는 남기지 않는다.

## 4. Snapshot과 저장 Transaction

**Snapshot**: `read_connection()` 하나(REPEATABLE READ, READ ONLY)에서 `requestVersion`, `isEraColdStart`, A/B 초기 Embedding, 전체 좋아요(작품 ID·시대·`performanceEmbedding`·`createdAt`)를 함께 읽고, 연주·작품 시대 불일치와 잘못된 벡터·NULL `createdAt`은 제외·보정 없이 `SnapshotDataError`(영구 오류)로 처리한다. pgvector는 `::text`로 읽어 파싱하므로 별도 adapter가 필요 없고, 요청 JSON에는 숫자 배열로 보낸다. Snapshot 확보 후 연결을 닫고 AI를 호출한다.

**저장**: `write_connection()`에서 ① 프로필 `SELECT … FOR UPDATE`(다른 취향 변경과 동일한 잠금) ② 현재 `requestVersion` 확인 ③ Snapshot Version과 같을 때만 ④ 모든 대상 시대 `INSERT … ON CONFLICT ("userID","eraGroup") DO UPDATE`(`embedding`, `updatedAt = clock_timestamp()`만 갱신) ⑤ COMMIT. 하나라도 실패하면 전체 Rollback한다. 같은 트랜잭션에서 같은 Snapshot으로 계산한 `eraKeyword`도 저장한다([`era-keyword.md`](era-keyword.md)). 다음은 변경하지 않는다: `abInitialEmbedding`(A/B 미완료 시대의 신규 행은 NULL 유지), `isEraColdStart`, `requestVersion`, 대상이 아닌 시대의 임베딩 행, 다른 사용자. AI 요청 형식은 그대로이며 키워드용 특징값은 요청에 포함하지 않는다.

Version이 다르면 아무것도 저장하지 않고 `stale`로 보고하며 Scheduler가 최신 Snapshot으로 다시 계산한다. 이 경로는 A/B 미완료 시대의 마지막 좋아요 삭제로 지워진 행을 늦게 도착한 응답이 되살리는 것도 막는다. 응답 Version이 요청과 다른 경우(계약 오류, 영구)와 DB Version이 이미 바뀐 경우(`stale`, 재계산)는 구분한다.

## 5. 운영 전제와 재시작 한계

- **단일 Backend 인스턴스, Uvicorn Worker 1개**를 전제로 한다. 다중 Worker·다중 인스턴스에서는 debounce·`done_version`이 프로세스마다 따로이므로 지원하지 않는다(중복 계산이 생길 수 있고, Version 대조 덕분에 오래된 결과 저장은 여전히 막힌다).
- 작업 큐와 처리 상태(`latest/done/failed_version`)는 **메모리에만** 있다. 재시작 시 대기·재시도 중이던 작업이 유실된다. ERD에 마지막 저장 Version 컬럼이 없어 DB만으로 저장된 Embedding의 최신 여부를 판별할 수 없다. 서버 시작 시 전체 사용자 일괄 계산은 하지 않는다.
- 후속 추천 API를 위해 `EmbeddingScheduler.ensure_current(user_id, version)`(thread-safe)와 `status(user_id)`를 제공한다. 재접속 시 현재 `requestVersion`으로 호출하면 재시작 후 상태를 모르는 사용자의 계산을 예약하고, 이미 처리·실패한 같은 Version은 다시 등록하지 않는다. **4단계 시점에는 어떤 Router도 호출하지 않았다. 6단계부터 추천 API가 조건부로 호출한다([`recommendations-api.md`](recommendations-api.md) 6절).**

## 6. 자동화 테스트 결과

Mock AI(`httpx.MockTransport`)와 격리 PostgreSQL(Docker, 루프백 `127.0.0.1` `*_test` DB)만 사용했다. 실제 Supabase·AI 서버에는 접속하지 않았다. 시간 의존은 짧은 실제 타이머(0.05초 등)와 Event로 제어한다. 완료 대기는 sleep 폴링 대신 Scheduler의 사용자 Task를 직접 await하며, DB 종단간 "5건 연속 변경 → AI 1회" 테스트는 debounce 대기를 테스트 Gate로 고정해 벽시계 시간에 의존하지 않는다(실제 타이머 기반 trailing-edge 검증은 Scheduler 단위 테스트가 담당).

| 파일 | 개수 | 내용 |
|---|---|---|
| `tests/test_ai_contract.py` | 63 | 요청 형태, 벡터·UUID·Version·시대·`computedAt`·메타데이터·`abWeight` 위반, 순서 무관, 같은 작품 복수 연주 |
| `tests/test_embedding_scheduler.py` | 26 | debounce, 역순·중복 이벤트, 스레드 안전, 사용자 독립, 실행 중 변경, 빈 Snapshot 중·후 변경, 슬롯 대기 중 변경(최초·재시도), 예기치 않은 예외 후 최신 Version, 사용자별 1개·전체 2개 제한, 재시도·소진·재개, 종료 |
| `tests/test_embedding_service.py` | 30 | HTTP 오류 분류, 서비스 흐름, 재시도 시 새 Snapshot, 소진 후 저장 없음, HTTP Client 정리 |
| `tests/test_embedding_trigger.py` | 7 | COMMIT 후 changed일 때만 예약, 실패·중복·GET·인증 실패 무예약, 예약 실패 무영향, lifespan |
| `tests/test_embedding_sql.py` | 25 | 실제 DB: Snapshot, UPSERT, `abInitialEmbedding` 보존, Version 불변, 오래된 응답 차단, 전체 Rollback, 잠금 대기 후 재확인, AI 통신 중 Transaction·잠금 미유지, 종단간 시나리오 |

결과(2026-12-01, Windows PowerShell, Docker PostgreSQL 16 + pgvector 0.8.7): 신규 151개, 전체 **385 passed, 0 failed, 0 skipped, 1 warning**(기존 Starlette/httpx deprecation). 기존 기준 234개는 모두 유지되었고 기존 테스트를 삭제·완화하지 않았다.

## 7. 실제 AI·Supabase 통합 검증 전 확인 사항

> **검증 상태 요약** (개발 환경 기준, 운영 상태가 아님)
> - 격리 PostgreSQL + Mock AI 자동화 테스트(이 문서 6절).
> - 실제 Supabase + **Mock AI** 통합 검증(STEP 4-A): [`ai-embedding-supabase-verification.md`](ai-embedding-supabase-verification.md). 장애·재시도 검증은 이 Mock 결과만 있다.
> - **실제 AI 서버** 검증(STEP 4-B, SSH 터널 경유): API 계약, 독립 기준 계산과의 일치, Backend 연동, 실제 Supabase 종단간(43개 항목 통과). [`ai-embedding-real-server-verification.md`](ai-embedding-real-server-verification.md)
> - 아직 미검증: 운영 네트워크 경로·인증, 실제 AI 서버 장애·재시도, 부하, A/B Cold Start 결합 종단간, 추천 품질. 알고리즘 세부 규칙(동시각 정렬, 순위 시작점, A/B 혼합식 등)중 질문했던 네 가지는 AI 담당자 확인을 받았다(2절 직전 "임베딩 계산 규칙"에 근거 구분). 이 중 A/B Cold Start 결합 종단간은 5단계에서 검증했다([`cold-start-verification.md`](cold-start-verification.md)).
>
> 아래 목록은 실제 AI 서버 검증 이후에도 **운영 배포 전**에 확인할 사항이다.
>
> **2026-12-08 갱신:** 위 요약과 아래 목록은 배포 전 시점의 기록이다. Backend는 2026-12-06에 운영에 배포되었고, 운영 경로(SSH 터널)에서 좋아요·A/B 변경 후 사용자 임베딩이 저장되는 것을 확인했다. 운영 DB 역할은 `postgres`(BYPASSRLS)로 최소 권한 역할이 아니다. AI 서버 인증·TLS 요구 사항의 확정, 운영 중 장애·재시도, 부하, Timeout 적정성, 추천 품질은 확인하지 않았다. 범위는 [`deployment-record.md`](deployment-record.md)를 본다.

- 실제 AI 서버의 응답이 이 계약(특히 시대 합집합 규칙, `abWeight`, 64차원, L2 norm 허용오차 0.001, `computedAt` UTC)과 일치하는지. 응답에 추가 필드가 있어도 무시한다.
- `CLASSICFY_AI_SERVER_URL`의 인증·TLS 요구 여부(현재 인증 헤더 없음).
- Backend DB 역할의 `user_era_embedding` INSERT/UPDATE 및 `user_profile` `FOR UPDATE` 권한, 운영 Supabase에서의 RLS 영향, 연결 수(동시 AI 2 + 요청 처리).
- `performance.performanceEmbedding`이 서비스 대상 연주에 모두 채워져 있고 정규화되어 있는지(NULL·영벡터면 해당 사용자의 계산은 데이터 오류로 중단되어 로그에 남는다).
- 실제 지연 시간에 비추어 읽기 Timeout 15초와 debounce 2초가 적절한지.

## 8. 후속 단계(Cold Start·Ranking) 연결 방향 — 4단계 당시 계획(Cold Start는 5단계에서 구현)

> **5단계 반영:** Cold Start는 5단계에서 구현·검증되었다([`cold-start-api.md`](cold-start-api.md), [`cold-start-verification.md`](cold-start-verification.md)). 아래 Cold Start 항목은 4단계 시점의 연결 방향이며, 팀 협의 사항은 다음처럼 확정되었다. 좋아요 또는 사용자 임베딩 행이 있는 시대는 계산 전이어도 A/B를 시작할 수 없고(409), 미완료 시대의 모든 좋아요를 삭제해 행이 사라지면 다시 허용한다. Ranking/추천 API와 `ensure_current` 연결은 5단계 시점에는 구현되지 않았고 6단계에서 구현되었다.

- A/B 미완료 시대에도 일반 좋아요와 좋아요 기반 Embedding 계산을 허용한다. 좋아요 기반 Embedding이 먼저 생긴 시대에서는 이후 A/B 콜드스타트를 제한한다.
- A/B 초기 Embedding은 최초 확정 후 고정한다. 새 A/B 완료 시 `requestVersion`을 증가시키고 같은 Scheduler(`notify`)를 사용한다. A/B 제출의 허용 조건은 프로필 행 잠금 Transaction에서 재검증한다(`lock_profile` 선행 규칙 유지).
- 모든 좋아요 삭제 후 A/B 재허용, Embedding 생성 대기 중 A/B 허용 여부는 팀 협의 사항이다.
- 개인화 Embedding이 없는 시대에는 스타일 추천 없이 선택한 연주·전체 보기 중심으로 탐색을 허용한다. 갱신 중에는 기존 Embedding으로 추천하는 방안을 권장하나 확정된 API 계약은 아니다.
- Ranking/추천 API는 응답 시점에 `ensure_current(user_id, requestVersion)`를 호출해 재시작 후 미확인 상태를 보완한다. (6단계에서 구현됨. 호출 조건과 한계는 [`recommendations-api.md`](recommendations-api.md) 6절.)
