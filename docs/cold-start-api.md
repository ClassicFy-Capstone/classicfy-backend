# Cold Start API — Backend 5단계 (Android 연동 가이드)

시대별 A/B 비교로 사용자의 **최초 취향 벡터**를 만드는 API 2개를 설명한다. 이 문서의 필드, 상태 코드, ID는 실제 구현([`routers/cold_start.py`](../src/classicfy_backend/routers/cold_start.py), [`schemas/cold_start.py`](../src/classicfy_backend/schemas/cold_start.py), [`repositories/cold_start.py`](../src/classicfy_backend/repositories/cold_start.py), [`cold_start_questions.py`](../src/classicfy_backend/cold_start_questions.py))와 테스트로 확인한 내용만 담는다. 구현·검증 과정은 [`cold-start-verification.md`](cold-start-verification.md)를 본다.

## 1. 목적과 전체 흐름

사용자가 어떤 시대의 연주 취향을 모를 때, 같은 작품의 연주 2개(A/B)를 듣고 하나를 고르게 한다. Backend는 고른 연주의 64차원 Embedding을 그 시대의 **초기 취향**으로 저장한다. 이후 일반 좋아요가 쌓이면 기존 AI 계산(4단계, [`ai-embedding-integration.md`](ai-embedding-integration.md))이 초기 취향과 좋아요를 섞어 현재 취향을 갱신한다.

```
로그인(Supabase) → POST /users/me/initialize(프로필 생성, 기존 API)
   → GET /users/me/cold-start            시대별 상태와 A/B 문항
   → (Catalog API로 연주 재생 정보 조회) → 사용자가 두 연주를 듣고 하나 선택
   → POST /users/me/cold-start/{eraGroup}/selection   {"performanceID": ...}
   → 201 changed:true  → 완료 안내 → 작품 탐색, 좋아요(기존 Likes API)
```

- 시대는 `baroque`, `classical_transition`, `romantic_impressionist` 세 가지이고 시대마다 한 번만 완료한다. 기존 `isEraColdStart` 배열의 위치와 같다([`auth-api.md`](auth-api.md)).
- 문항은 **시대마다 고정된 1개**(작품 1개, 연주 2개)이며 Backend 코드 상수다. 동적 문항 생성은 없다.

## 2. 시대별 상태

| 상태 | isCompleted | canStart | hasEmbedding | reason | 의미 |
|---|---|---|---|---|---|
| 신규 | false | **true** | false | null | A/B를 시작할 수 있다 |
| 완료 | true | false | true | `already_completed` | A/B가 끝났다. 초기 취향이 저장되어 있다 |
| 좋아요 기반 취향 있음 | false | false | true | `personalization_exists` | 일반 좋아요로 이미 취향이 만들어졌다 |
| 좋아요는 있고 계산 전 | false | false | false | `personalization_exists` | 좋아요가 있어 아직 계산 중이거나 대기 중이다 |

- 미완료 시대에서 **좋아요가 하나라도 있거나 사용자 임베딩 행이 있으면** A/B를 시작할 수 없다(`canStart:false`).
- 미완료 시대의 **마지막 좋아요를 삭제하면** 그 시대의 임베딩 행도 함께 삭제되어(기존 Likes 정책) 다시 `canStart:true`가 된다.
- A/B를 완료한 시대는 이후 좋아요를 등록·삭제해도 완료 상태와 초기 취향이 유지된다.

## 3. GET `/api/v1/users/me/cold-start`

세 시대의 상태와 문항을 항상 `baroque`, `classical_transition`, `romantic_impressionist` 순서로 돌려준다. 요청 본문과 파라미터는 없다(쿼리 문자열을 붙여도 무시되며, 사용자 ID를 쿼리로 지정할 수 없다). DB를 변경하지 않으며 AI 계산을 일으키지 않는다. 이 값은 **안내용**이며 실제 제출 시 서버가 같은 조건을 다시 검사한다.

```http
GET /api/v1/users/me/cold-start
Authorization: Bearer <ACCESS_TOKEN>
```

```json
{
  "eras": [
    {
      "eraGroup": "baroque",
      "isCompleted": false,
      "canStart": true,
      "hasEmbedding": false,
      "reason": null,
      "question": {
        "compositionID": "composition_555",
        "options": [
          {"label": "A", "performanceID": "performance_2686"},
          {"label": "B", "performanceID": "performance_2689"}
        ]
      },
      "selectedPerformanceID": null
    },
    { "eraGroup": "classical_transition", "...": "(같은 구조)" },
    { "eraGroup": "romantic_impressionist", "...": "(같은 구조)" }
  ]
}
```

| 필드 | 타입 | 설명 |
|---|---|---|
| `eras[]` | 3개 | 시대 순서 고정 |
| `eraGroup` | string | 세 시대 코드 중 하나 |
| `isCompleted` | boolean | A/B 완료 여부(`isEraColdStart`와 같음) |
| `canStart` | boolean | **지금 새로 A/B를 시작할 수 있는가.** 완료한 시대도 false |
| `hasEmbedding` | boolean | 이 시대의 **현재 임베딩이 존재하는가.** AI 계산이 최신이라는 뜻이 아니다 |
| `reason` | string 또는 null | `null`, `already_completed`, `personalization_exists` 중 하나 |
| `question.compositionID` | string | 문항 작품 |
| `question.options[]` | 2개 | `label` `A`, `B`와 `performanceID` |
| `selectedPerformanceID` | string 또는 null | 완료한 시대에서 고른 승인 연주. 아래 참고 |

`selectedPerformanceID`는 저장된 `abInitialEmbedding`과 그 시대의 복원 후보(현재 문항 A/B와 이전 문항 A/B, 6절)의 `performanceEmbedding`을 비교해 **정확히 하나만 일치할 때** 그 후보의 ID다. 따라서 이전 문항으로 완료한 사용자는 `question`의 A/B와 다른 이전 후보 ID를 받을 수 있다. 미완료 시대, 여러 후보가 일치하거나 모두 불일치하는 경우(데이터 이상, 서버 로그 기록)에는 `null`이며 가장 가까운 벡터 등으로 임의 ID를 돌려주지 않는다. 좋아요 작품이 2개 이상이어서 A/B 가중치가 0이어도 완료한 시대의 선택은 그대로 반환한다. 선택 연주의 `features`·`keywords`는 기존 연주 상세 API(`GET /api/v1/performances/{performanceID}`)로 얻는다. 저장 구조는 바뀌지 않았다.

## 4. POST `/api/v1/users/me/cold-start/{eraGroup}/selection`

`{eraGroup}`은 세 시대 코드 중 하나다. 본문에는 `performanceID` **하나만** 보낸다.

```http
POST /api/v1/users/me/cold-start/baroque/selection
Authorization: Bearer <ACCESS_TOKEN>
Content-Type: application/json

{"performanceID": "performance_2686"}
```

```json
{"eraGroup": "baroque", "isCompleted": true, "changed": true}
```

응답 필드는 `eraGroup`, `isCompleted`(항상 `true`), `changed` 세 개뿐이다. **응답에는 선택한 연주 ID, Embedding, requestVersion, 사용자 ID가 없다.**

### 최초 완료와 재제출

| 상황 | HTTP | 응답 | 서버 상태 |
|---|---|---|---|
| 미완료 시대에서 처음 선택 | **201** | `changed:true` | 완료 처리, 초기 임베딩 저장, requestVersion +1, AI 재계산 예약 |
| 이미 완료된 시대에 다시 제출 | **200** | `changed:false` | **아무것도 바뀌지 않음** |

- `201 changed:true`만 최초 완료다. 이때만 서버가 상태를 바꾼다.
- `200 changed:false`는 "이미 완료되어 있고 서버는 아무것도 바꾸지 않았다"는 뜻이다. **같은 연주를 다시 보내든, 승인된 다른 연주(예: A를 고른 뒤 B)를 보내든 응답은 같고 선택은 바뀌지 않는다.** 선택 변경 기능은 없고, 재제출은 기존 초기 임베딩을 바꾸지 않는다. 서버는 선택한 `performanceID` 자체를 저장하지 않고 그 연주의 벡터만 저장한다. 선택 ID는 GET의 `selectedPerformanceID`로 벡터에서 복원해 돌려준다(8절 "선택한 연주 ID의 관리").
- 재제출은 requestVersion을 올리지 않고 AI 계산도 예약하지 않는다.

## 5. 상태 코드와 오류

| HTTP | 상황 | 본문 |
|---|---|---|
| 201 | 최초 완료 | 위 응답 |
| 200 | 완료 시대의 재제출 | `changed:false` |
| 401 | 토큰 없음·무효 | `{"detail":"Invalid or missing access token"}` |
| 403 | 익명 사용자 | `{"detail":"Anonymous users are not allowed"}` |
| 404 | 사용자 프로필 없음(`initialize` 전) | `{"detail":"User profile not found"}` |
| **409** | 미완료 시대에 좋아요 또는 임베딩 행이 이미 있음 | **`{"detail":"personalization exists"}`** |
| 422 | 잘못된 `eraGroup`, 잘못된 본문, 승인되지 않은 연주 | 표준 검증 오류(아래) |
| 500 | 서버 저장 데이터 이상 | `{"detail":"Internal server error"}` |
| 503 | DB 또는 인증 서비스 사용 불가 | `{"detail":"Catalog database unavailable"}` 또는 `{"detail":"Authentication service unavailable"}` |

- 409의 `detail`은 정확히 `personalization exists`다(GET의 `reason`은 `personalization_exists`, 밑줄). 두 값을 혼동하지 않는다.
- 422는 기존 API와 같은 형태 `{"detail":[{"type","loc","msg"}]}`다. 승인되지 않은 연주는 `loc`가 `["body","performanceID"]`, `msg`가 `Performance is not an approved option for this era`다. 제출한 값은 응답에 되돌려 주지 않는다. 다만 본문에 허용되지 않는 추가 필드를 보내면 그 **필드 이름**이 `loc`에 나타날 수 있다(값은 나타나지 않음).
- 500은 서버 데이터의 문제이므로 재시도로 해결되지 않을 수 있다. 503은 일시적일 수 있다.

## 6. 승인 문항과 연주 ID

문항은 Backend 코드 상수([`cold_start_questions.py`](../src/classicfy_backend/cold_start_questions.py))이며 제출한 연주가 해당 시대 **현재 문항**의 A 또는 B여야 한다. 그 외 연주(다른 시대 연주, 이전 문항 연주 포함)는 422다.

**현재 문항** (`COLD_START_QUESTIONS`, GET의 `question`과 POST 검증에 사용)

| eraGroup | compositionID | A | B |
|---|---|---|---|
| `baroque` | `composition_555` | `performance_2686` | `performance_2689` |
| `classical_transition` | `composition_1190` | `performance_6523` | `performance_6539` |
| `romantic_impressionist` | `composition_274` | `performance_1391` | `performance_1392` |

**이전 문항** (`PREVIOUS_QUESTIONS`, 기존 기록 복원 전용, 신규 제출 불가)

| eraGroup | compositionID | A | B |
|---|---|---|---|
| `baroque` | `composition_397` | `performance_2075` | `performance_2077` |
| `classical_transition` | `composition_1155` | `performance_5753` | `performance_5755` |
| `romantic_impressionist` | `composition_76` | `performance_206` | `performance_220` |

- 기존 `abInitialEmbedding`의 선택 연주 복원(`selectedPerformanceID`, 시대별 `eraKeyword` 계산)은 현재 + 이전 후보(`restore_candidate_ids`, 같은 ID는 한 번)에서 **정확히 하나만 일치**할 때만 한다. 기존 기록, 임베딩, 완료 상태는 바꾸지 않는다.
- 이전 후보의 키워드가 3개보다 적어도(예: `performance_5755`, `performance_206`은 0개) 기존 규칙대로 그대로 계산한다(강제로 채우지 않음).
- 두 후보 집합 12개 연주는 모두 카탈로그 적재 대상(`matched_auto`)이어야 하며 `scripts/load/catalog.py`의 `COLD_START_IDS`와 `scripts/validate/catalog_post_load.sql`로 확인한다.
- 이전 문항에는 실제 운영에 제공된 적이 있는 문항만 둔다. 운영에 배포되지 않은 문항을 다시 바꿀 때는 현재 문항만 고친다.
- **배포 상태**: 현재 문항은 2026-12-06에 `584bfe8`과 함께 운영 Backend에 배포되었다([`deployment-record.md`](deployment-record.md)). 따라서 위 이전 문항은 운영에 제공된 적이 있는 복원 전용 문항이다.

문항 ID는 GET 응답으로도 제공하므로 클라이언트에 하드코딩하지 않는 편을 권한다. 재생 정보(영상, 구간, 연주자)는 기존 Catalog API(`GET /api/v1/performances/{performanceID}`, [`catalog-api.md`](catalog-api.md))를 쓴다. Android의 과거 기록에 있던 `atepp_` 접두 ID는 Backend ID가 아니며 Backend는 위 `performance_`·`composition_` ID만 받는다.

## 7. 서버 동작과 임베딩 상태

**최초 완료(201)**: 한 Transaction 안에서 다음이 함께 처리된다. 하나라도 실패하면 모두 되돌린다.

1. 선택한 연주의 Embedding(검증: 64차원, 유한한 수, 영벡터 아님, L2 norm 오차 0.001 이하)을 사용자 임베딩 행의 `abInitialEmbedding`(고정되는 초기 취향)과 `embedding`(현재 취향)에 **같은 값으로** 저장한다. 재정규화나 보정은 하지 않는다.
2. 해당 시대 완료 플래그를 1로 바꾸고 `requestVersion`을 정확히 1 올린다.
3. COMMIT 이후에만 기존 AI Scheduler에 알린다(AI 서버가 설정되어 있을 때).

**AI 계산 전후**

| 시점 | `embedding`(현재 취향) | `abInitialEmbedding` |
|---|---|---|
| 완료 직후, AI 계산 전 | 선택한 연주의 벡터 | 선택한 연주의 벡터 |
| AI 계산 후 | AI 결과로 교체(좋아요 없음이면 초기 벡터와 거의 같음) | 변하지 않음 |
| 이후 좋아요 등록·삭제 | 변경될 때마다 AI가 다시 계산(디바운스 후) | 변하지 않음 |

- AI 서버가 없거나 일시 장애여도 **최초 완료는 201**이며 완료 상태와 두 벡터는 유지된다. AI 결과가 아직 없어도 `hasEmbedding`은 true다.
- 따라서 Android는 **AI 재계산이 끝날 때까지 기다릴 필요가 없다.** 완료 응답을 받으면 바로 다음 화면으로 진행한다. AI 계산 완료를 알리는 API나 필드는 없다.
- 일반 좋아요가 있는 완료 시대의 AI 입력 규칙(`abWeight`: 좋아요 작품 0개 1.0, 1개 0.3, 2개 이상 0.0)과 알고리즘은 AI 서버 책임이다.

**좋아요와의 관계**
- **A/B 선택은 일반 좋아요로 등록되지 않는다.** 사용자가 나중에 그 연주에 좋아요를 누르면 일반 좋아요로 처리된다(Likes API).
- 미완료 시대에서도 일반 좋아요는 언제든 등록할 수 있다. 다만 좋아요가 하나라도 있는 시대는 A/B를 시작할 수 없다(409).
- 좋아요가 먼저 있으면 그 좋아요를 모두 삭제하고 임베딩 행이 사라진 뒤에 A/B를 다시 시작할 수 있다.
- `eraKeyword`는 이 API가 변경하지 않는다. 완료 뒤 비동기로 실행되는 임베딩 계산에서 함께 저장되므로 그 전까지 해당 시대 키워드는 비어 있을 수 있다([`era-keyword.md`](era-keyword.md)).

## 8. Android 화면 상태와 분기

시대별로 GET 결과를 다음처럼 처리한다.

| GET 상태 | 권장 화면 처리 |
|---|---|
| `canStart:true` | A/B 비교 화면 진입 가능 |
| `isCompleted:true` | 완료 표시. 재진입 시 선택을 바꿀 수 없음을 안내 |
| `canStart:false`이고 `reason:"personalization_exists"` | 좋아요 기반 취향이 있으므로 A/B를 건너뜀(진입 버튼 숨김 또는 비활성) |

제출 응답별 처리:

| 응답 | 처리 |
|---|---|
| 201 `changed:true` | 완료 안내 화면으로 진행. 이 응답으로 완료가 확정됨 |
| 200 `changed:false` | 이미 완료된 상태로 처리하고 완료 화면 또는 목록으로 진행(오류가 아님, 선택은 바뀌지 않음) |
| 409 `personalization exists` | A/B 불가 안내. 목록을 GET으로 다시 갱신 |
| 422 | 클라이언트 버그(승인되지 않은 연주, 잘못된 시대). 사용자 오류로 노출하지 않고 문항 데이터를 점검 |
| 404 | 프로필이 없음. `POST /api/v1/users/me/initialize` 후 재시도 |
| 401/403 | 로그인 상태 점검 |
| 500/503 | 일시 오류 안내. 제출이 반영되었는지 불확실하면 GET으로 확인 후 판단 |

네트워크 오류로 응답을 받지 못했을 때는 **같은 요청을 다시 보내도 안전하다.** 이미 완료되었다면 200 `changed:false`를 받는다. GET으로 `isCompleted`를 확인해도 된다.

두 단계의 시간 차: GET 후 제출 사이에 상태가 바뀔 수 있다(예: 다른 기기에서 좋아요 등록). 서버는 제출 시점에 다시 검사하므로 이때 409를 받을 수 있다.

기존 Android 흐름의 "잘 모르겠어요 → 준비된 세 시대 중 하나 배정"과 "이전 A/B 선호 기록"은 Android 측 동작이며 Backend는 알지 못한다. 서버 완료 여부는 이 API의 `isCompleted`가 기준이다.

### 선택한 연주 ID의 관리

- **완료 여부의 기준은 서버의 GET 응답(`isCompleted`)이다.** 클라이언트의 로컬 기록이 아니다.
- 서버는 선택한 `performanceID`를 저장하지 않는다. 서버가 저장하는 것은 그 연주의 벡터(`abInitialEmbedding`, `embedding`)뿐이다. POST 응답에는 선택 ID가 없고, GET은 저장된 벡터에서 정확히 복원할 수 있을 때만 `selectedPerformanceID`로 돌려준다.
- 이후 화면에서 "내가 고른 연주"를 다시 보여줄 필요가 있을 때만 클라이언트가 따로 보관한다. 이는 Cold Start 기능이나 추천을 위한 **필수 조건이 아니다.** 보관하지 않아도 서버의 개인화 동작은 같다.
- 다른 기기로 로그인하거나 앱을 재설치하면 GET의 `selectedPerformanceID`로 이전에 고른 연주를 알 수 있다. 다만 정확히 복원할 수 없는 경우에는 `null`이므로, 선택 연주를 모르는 완료 상태(`isCompleted:true`, `selectedPerformanceID:null`)도 허용하도록 화면을 설계한다.
- 로컬에 기록한다면 **201 `changed:true`를 받은 선택만** 기록한다. 완료 후 다른 승인 연주를 다시 제출해 200 `changed:false`를 받은 경우 서버의 초기 임베딩은 바뀌지 않았으므로 로컬 기록을 덮어쓰지 않는다.

## 9. 인증과 사용자 정보

- 모든 요청에 `Authorization: Bearer <ACCESS_TOKEN>`이 필요하다(Supabase Auth, 익명 사용자 차단). 사용자는 토큰에서만 정해지며 본문·쿼리·경로에 사용자 ID를 넣을 수 없다. `userID`, `embedding`, `requestVersion` 같은 필드를 본문에 보내면 422다.
- GET은 항상 본인 상태만 돌려준다.
- 응답에 사용자 ID, requestVersion, Embedding 값은 포함되지 않는다. 선택한 연주 ID는 GET의 `selectedPerformanceID`(복원 가능한 경우)로만 제공한다.

## 10. 현재 범위와 제한 사항

- 시대마다 고정 문항 1개만 지원한다. 문항 교체, 동적 생성, 선택 변경, 완료 취소 API는 없다. 완료는 되돌릴 수 없다(테스트 데이터 복구는 별도의 일회성 절차였고 서비스 기능이 아니다).
- 선택한 연주 ID는 저장하지 않는다. GET이 저장된 초기 벡터에서 정확히 복원할 수 있으면 다른 기기나 재설치 후에도 `selectedPerformanceID`로 알 수 있고, 복원할 수 없으면 `null`이다(3절). 사용자가 실제로 영상을 재생했는지는 Backend가 검증할 수 없다(클라이언트 책임).
- `hasEmbedding`은 임베딩의 **존재** 여부이며 AI 계산이 최신이라는 보장이 아니다. 최신성을 알려 주는 필드는 없다.
- AI 계산은 기존 4단계 구조를 따른다: 단일 Worker 전제, 작업 큐가 메모리에만 있어 서버 재시작 시 대기 중인 계산이 유실될 수 있다(그 경우 `embedding`이 선택 벡터 그대로 남고 다음 실제 변경 때 갱신됨), 재시도를 소진한 버전은 더 높은 버전의 변경이 있어야 재개된다. 자세한 내용은 [`ai-embedding-integration.md`](ai-embedding-integration.md) 5절.
- 추천 API는 이 문서의 범위가 아니다. 개인화 추천 품질은 별도 평가 대상이다.
- 검증 범위와 한계는 [`cold-start-verification.md`](cold-start-verification.md) 14절을 본다.
