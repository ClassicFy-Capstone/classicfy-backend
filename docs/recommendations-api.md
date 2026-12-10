# 개인화 연주 추천 API — Backend 6단계

한 작품의 연주 **전체**를 사용자의 시대별 현재 취향 벡터와의 코사인 유사도 순으로 정렬해 돌려주는 API 1개를 설명한다. 이 문서의 필드, 상태명, 예시는 실제 구현([`routers/recommendations.py`](../src/classicfy_backend/routers/recommendations.py), [`schemas/recommendations.py`](../src/classicfy_backend/schemas/recommendations.py), [`services/ranking.py`](../src/classicfy_backend/services/ranking.py), [`repositories/recommendations.py`](../src/classicfy_backend/repositories/recommendations.py))를 기준으로 한다. 검증 기록은 [`recommendations-verification.md`](recommendations-verification.md)에 있다. 예시의 ID와 값은 설명용 가상 값이다.

## 1. 엔드포인트

```http
GET /api/v1/compositions/{compositionID}/recommendations
Authorization: Bearer <ACCESS_TOKEN>
```

- 인증: 기존 API와 같은 Supabase Auth Bearer Token. 사용자는 토큰에서 정해지며 사용자 ID를 요청으로 지정할 수 없다. 익명 사용자는 403이다. 설정과 오류 형식은 [`auth-api.md`](auth-api.md)를 따른다.
- 경로 변수 `compositionID`: 문자열 작품 ID(1자 이상, NUL 문자 불가). 쿼리 변수와 요청 본문은 없다.
- 읽기 전용 API이며 응답 본문에 임베딩 배열은 없다. 사용자 프로필 행이 먼저 있어야 한다(`POST /users/me/initialize`).
- 이 요청은 **간접적으로** AI 서버 호출과 `user_era_embedding` 쓰기를 일으킬 수 있다(6절). 응답은 그 완료를 기다리지 않는다.

## 2. 응답

```json
{
  "compositionID": "composition_example",
  "eraGroup": "baroque",
  "personalizationStatus": "personalized",
  "unavailableReason": null,
  "embeddingFreshness": "confirmed_current",
  "total": 3,
  "rankedCount": 3,
  "items": [
    {"performanceID": "performance_a", "artistID": "artist_a", "artistName": "Artist A", "albumName": null,
     "eraGroup": "baroque", "youtubeVideoID": "video_a", "clipStartSeconds": 35.2, "clipEndSeconds": 65.8,
     "fullDurationSeconds": 540.0,
     "features": {"tempo": 0.43, "dynamics": 0.73, "rubato": 0.1, "articulation": -0.09, "pedaling": -0.04},
     "keywords": {"energy": "역동적인", "flexibility": "밀당하는", "texture": "또렷한"},
     "rank": 1, "similarityScore": 0.912345},
    {"performanceID": "performance_b", "artistID": "artist_b", "artistName": "Artist B", "albumName": "Album B",
     "eraGroup": "baroque", "youtubeVideoID": "video_b", "clipStartSeconds": 10.0, "clipEndSeconds": 40.0,
     "fullDurationSeconds": 610.5,
     "features": {"tempo": -0.2, "dynamics": -0.35, "rubato": -0.6, "articulation": 0.1, "pedaling": -0.3},
     "keywords": {"energy": "차분한", "flexibility": "정석적인", "texture": null},
     "rank": 2, "similarityScore": 0.5},
    {"performanceID": "performance_c", "artistID": "artist_c", "artistName": null, "albumName": null,
     "eraGroup": "baroque", "youtubeVideoID": "video_c", "clipStartSeconds": 0.0, "clipEndSeconds": 30.0,
     "fullDurationSeconds": 480.0,
     "features": {"tempo": 0.25, "dynamics": -0.1, "rubato": 0.4, "articulation": 0.3, "pedaling": 0.5},
     "keywords": {"energy": null, "flexibility": "밀당하는", "texture": "부드러운"},
     "rank": 3, "similarityScore": -0.1}
  ]
}
```

| 필드 | 설명 |
|---|---|
| `compositionID` | 요청한 작품 ID |
| `eraGroup` | 작품의 시대. `baroque`, `classical_transition`, `romantic_impressionist` 또는 `null`(작품 시대가 없거나 지원 값이 아님) |
| `personalizationStatus` | `personalized` 또는 `unavailable` |
| `unavailableReason` | `personalized`이면 `null`, `unavailable`이면 3절의 값 중 하나 |
| `embeddingFreshness` | `confirmed_current`, `refreshing`, `refresh_failed`, `unknown` (5절) |
| `total` | `items` 개수. 그 작품의 연주 전체 |
| `rankedCount` | `rank`가 있는 항목 수 |
| `items[]` | 기존 연주 요약 필드(`PerformanceSummary`: `performanceID`, `artistID`, `artistName`, `albumName`, `eraGroup`, `youtubeVideoID`, `clipStartSeconds`, `clipEndSeconds`, `fullDurationSeconds`, `features`, `keywords`, 의미와 NULL 규칙은 [`catalog-api.md`](catalog-api.md))에 `rank`, `similarityScore`를 더한 것. `features`/`keywords`는 표시용이며 순위 계산에 쓰지 않음 |
| `rank` | 1부터 연속인 정수, 순위를 계산할 수 없으면 `null` |
| `similarityScore` | 코사인 유사도를 소수 6자리로 반올림한 값(-1.0~1.0), 순위가 없으면 `null`. **사용자 만족 확률이 아니며** 사용자 화면에 표시하지 않는다 |

### 응답 불변식

응답 모델이 스스로 검사하며 위반하면 500이다(조용히 모순된 응답을 내지 않는다).

1. `total == len(items)`, `rankedCount ==` `rank`가 있는 항목 수.
2. `rank`는 `1..rankedCount`가 빠짐없이 순서대로 나타나고, `rank`가 `null`인 항목은 모두 그 뒤에 온다.
3. `rank`와 `similarityScore`는 함께 값이 있거나 함께 `null`이다.
4. `personalizationStatus == "personalized"` ⇔ `unavailableReason == null`.
5. `personalized`이면 `rankedCount >= 1`, `unavailable`이면 `rankedCount == 0`.

## 3. 개인화 상태와 불가 사유

| `unavailableReason` | 조건 (위에서부터 먼저 맞는 것) |
|---|---|
| `era_unavailable` | 작품의 시대가 `null`이거나 지원하지 않는 값 |
| `no_taste_input` | 이 시대에 현재 유효한 선호 입력이 없다. 입력은 그 시대의 A/B Cold Start 완료 플래그 또는 그 시대의 좋아요(연주·작품 시대가 모두 그 시대)다. 입력이 없는 시대의 `user_era_embedding` 행이 남아 있어도 무시한다 |
| `not_computed` | 입력은 있으나 그 시대의 임베딩 행이 없다(AI 계산 전 등) |
| `invalid_embedding` | 저장된 사용자 임베딩이 계약(64개 유한 숫자, 영벡터 아님, \|L2 norm − 1\| ≤ 0.001)에 맞지 않는다 |
| `no_rankable_candidates` | 사용자 임베딩은 유효하나 순위를 매길 후보가 하나도 없다(연주가 없는 작품 포함) |

**unavailable도 정상 200이다.** 개인화 불가는 서버 오류가 아니라 사용자의 현재 상태이므로, 클라이언트가 같은 요청으로 일반 탐색(전체 연주 목록)을 이어갈 수 있게 연주 전체를 `rank: null`, `similarityScore: null`로 카탈로그 순서(연주자명, `performanceID` 오름차순)로 돌려준다. 새 사용자, 계산 대기, 데이터 이상을 모두 HTTP 오류로 표현하면 Android가 목록 자체를 잃기 때문이다. 데이터 이상(`invalid_embedding`, 완료된 Cold Start인데 임베딩 행이 없는 경우, 순위 불가 후보)은 운영자용 경고 로그(`classicfy.recommendation`)에 ID와 개수만 남기고 벡터는 남기지 않는다.

```json
{"compositionID":"composition_example","eraGroup":"baroque","personalizationStatus":"unavailable","unavailableReason":"no_taste_input","embeddingFreshness":"unknown","total":2,"rankedCount":0,"items":[{"performanceID":"performance_a","artistID":"artist_a","artistName":"Artist A","albumName":null,"eraGroup":"baroque","youtubeVideoID":"video_a","clipStartSeconds":35.2,"clipEndSeconds":65.8,"fullDurationSeconds":540.0,"features":null,"keywords":null,"rank":null,"similarityScore":null},{"performanceID":"performance_b","artistID":"artist_b","artistName":"Artist B","albumName":null,"eraGroup":"baroque","youtubeVideoID":"video_b","clipStartSeconds":10.0,"clipEndSeconds":40.0,"fullDurationSeconds":610.5,"features":null,"keywords":null,"rank":null,"similarityScore":null}]}
```

일부 후보만 순위가 없는 `personalized` 응답(예: 한 연주의 임베딩이 NULL)은 순위가 있는 항목 뒤에 `rank: null` 항목이 카탈로그 순서로 붙는다.

## 4. 순위 계산

- **전체 반환:** 작품의 연주 전체를 돌려준다. Top-N 자르기, 페이지네이션, 좋아요한 연주 제외는 없다. **이미 좋아요한 연주도 후보에 포함**되며 다른 연주와 같은 규칙으로 순위가 매겨진다. 숨기거나 구분할지는 클라이언트가 정한다.
- **사용 벡터:** 사용자의 해당 시대(작품의 `eraGroup`) **현재** `user_era_embedding.embedding`만 쓴다. 다른 시대의 임베딩은 쓰지 않는다. `abInitialEmbedding`은 순위 계산에 쓰지 않으며 이 API는 어떤 컬럼도 수정하지 않는다.
- **유사도:** `dot(user, candidate) / (‖user‖ · ‖candidate‖)`. 두 벡터의 **실제 노름**을 쓰며 벡터를 다시 정규화하거나 보정하지 않는다. 합산은 `math.fsum`이며 부동소수점 오차로 ±1을 넘는 값은 [-1, 1]로 자른다. 정렬은 pgvector가 아닌 Python에서 수행한다(실제 카탈로그에서 pgvector와의 일치를 확인한 결과는 검증 문서).
- **정렬과 동점:** 반올림 **전** 점수 내림차순, 같으면 `performanceID` 오름차순. 이 순서대로 `rank`는 1부터 빈틈없이 매긴다. 동점이어도 같은 `rank`를 쓰지 않는다. 따라서 `similarityScore`가 6자리까지 같아 보이는 연주도 순위는 서로 다르다.
- **반올림:** `similarityScore`는 응답으로 만들 때만 소수 6자리로 반올림한다(`-0.0`은 `0.0`으로 바꾼다). 순위는 반올림 값으로 정하지 않는다.
- **순위를 계산할 수 없는 후보:** 연주 임베딩이 `NULL`이거나 계약에 맞지 않거나, 연주의 시대가 작품의 시대와 다르면 `rank: null`, `similarityScore: null`이다. 이들은 순위가 있는 후보 뒤에 카탈로그 순서로 놓이며 응답을 실패시키지 않는다.

## 5. 임베딩 최신성 `embeddingFreshness`

**개인화 가능 여부와 최신성은 별개다.** `personalized`여도 `refreshing`일 수 있다(예전 임베딩으로 순위를 낸 것). 최신성은 서버 프로세스의 Scheduler 메모리 상태와 DB의 `requestVersion`을 비교해 정한다. Scheduler 상태는 **DB 조회 이전**에 읽는다. 그 사이 완료된 계산이 있어도 "확인됨"으로 잘못 판정하지 않고 더 보수적으로(`unknown`/`refreshing`) 판정하는 방향의 경쟁만 허용된다.

| 값 | 판정 기준 (위에서부터) |
|---|---|
| `confirmed_current` | 이 프로세스의 Scheduler가 이번 요청의 DB `requestVersion`과 **같은 Version**의 계산·저장 완료를 기억한다 |
| `refresh_failed` | 이 프로세스의 Scheduler가 이번 `requestVersion` 이상의 Version에서 실패를 기록했다 |
| `refreshing` | Scheduler 작업이 실행·대기 중이며 등록된 최신 Version이 `requestVersion` 이상이다 |
| `unknown` | 그 밖의 모든 경우. Scheduler 비활성(`CLASSICFY_AI_SERVER_URL` 미설정), 이 프로세스에 사용자 상태 없음(재시작 직후 포함), 상태를 안정적으로 읽지 못함 |

추가 규칙: 사용할 수 있는 사용자 임베딩이 없는 응답(`era_unavailable`, `no_taste_input`, `not_computed`, `invalid_embedding`)에서는 `confirmed_current`를 `unknown`으로 낮춘다. 없는 임베딩이 최신이라고 말하지 않기 위해서다.

**`confirmed_current`는 완전한 최신성 보증이 아니다.** 계산 완료 Version이 DB에 저장되지 않으므로(ERD에 컬럼 없음) 이 상태는 "이 프로세스가 직접 처리해 기억하는 Version이 현재 Version과 같다"는 의미일 뿐이다. 다른 프로세스·재시작·메모리 상태 손실 이후에는 알 수 없고(`unknown`), 이는 임베딩이 오래되었다는 뜻도 아니다.

## 6. Scheduler 연동 계약 (`ensure_current`)

- 이 API는 **이미 저장된 현재 임베딩**으로 즉시 응답한다. AI 계산 완료를 기다리지 않는다.
- 응답 직전 다음 조건이 **모두** 맞을 때만 `scheduler.ensure_current(userID, requestVersion)`을 요청한다.
  1. Scheduler가 활성이다(`CLASSICFY_AI_SERVER_URL` 설정).
  2. 최신성이 `unknown`이다(`confirmed_current`, `refreshing`, `refresh_failed`이면 요청하지 않는다).
  3. 사용자에게 **현재 유효한 선호 입력**이 있다: 어떤 시대든 A/B Cold Start 완료 플래그가 1이거나 좋아요가 하나라도 있다. (조회한 작품의 시대와 무관하다.)
- 입력이 전혀 없는 사용자에게는 계산을 예약하지 않는다. 좋아요를 모두 삭제해 `requestVersion`만 올라간 사용자도 같다.
- 요청은 **DB 읽기 트랜잭션과 연결이 종료된 뒤** 하며 `await`하지 않는다. 호출 실패는 삼키고 예외 클래스 이름만 경고 로그로 남긴다. 응답은 영향을 받지 않는다.
- Scheduler의 기존 규칙이 그대로 적용된다: 같은 Version이 이미 등록·완료된 경우 무시(중복 계산 방지), debounce 후 AI 호출, 요청 Version과 저장 시점의 DB Version이 같을 때만 `user_era_embedding` 저장. 이미 **실패로 기록된 Version은 자동으로 다시 계산하지 않는다.** 더 높은 Version의 실제 변경(좋아요 변경, A/B 최초 완료)이 있어야 재개되며, 그때까지 이 API는 `refresh_failed`를 보고한다.
- 저장은 기존 AI 저장 경로와 같아서 `abInitialEmbedding`은 보존되고 `requestVersion`은 올라가지 않는다.
- 결과적으로 **GET이 간접적인 AI 서버 호출과 DB 쓰기를 일으킬 수 있다.** 같은 Version에 대해서는 반복 GET이 추가 계산을 만들지 않는다.

### 알려진 한계

- **완료 Version 미저장:** 계산을 마친 Version을 DB에 저장하지 않으므로 DB만으로 최신 여부를 알 수 없다. 서버 재시작 후에는 `unknown`이고, 선호 입력이 있으면 `ensure_current`로 **다시 계산될 수 있다**(이미 최신이었어도).
- **단일 프로세스 전제:** 상태는 프로세스 메모리에만 있다. 다중 Worker·다중 인스턴스에서는 프로세스마다 최신성 판정이 다르고 중복 계산이 생길 수 있다(오래된 결과 저장은 Version 대조로 막힌다).
- **드문 무동작 상태:** Scheduler는 요청 Version이 이미 등록된 `latest_version` 이하이면 새 작업을 만들지 않는다. 그 Version에 대해 실행 중인 작업도, 완료·실패 기록도 없는 상태가 되면 최신성은 `unknown`으로 남고 `ensure_current`는 아무것도 하지 않는다. 기존 Scheduler 설계의 한계이며 이번에 코드로 해결하지 않았다.
- **검증 범위:** 실제 스레드 수준 경쟁은 검증하지 않았다. 상태·DB 스냅샷 경쟁은 결정적으로 주입한 테스트로만 확인했다(검증 문서).

## 7. 오류

| 상태 | 의미 |
|---|---|
| 200 | 정상. `unavailable` 응답과 연주가 없는 작품(`no_rankable_candidates`, 빈 `items`)도 200 |
| 401 | 토큰 누락·무효 (`WWW-Authenticate: Bearer`) |
| 403 | 익명 Auth 사용자 |
| 404 | `{"detail":"Composition not found"}` 또는 `{"detail":"User profile not found"}` |
| 422 | 경로 변수 오류(NUL 문자 등) |
| 503 | DB 설정 누락·연결 실패 또는 Auth 장애 (`{"detail":"Catalog database unavailable"}` / `{"detail":"Authentication service unavailable"}`) |
| 500 | 내부 오류, 응답 불변식 위반, 사용자 상태(`requestVersion`, `isEraColdStart`) 이상 (`{"detail":"Internal server error"}`) |

응답에 SQL, 접속 문자열, 스택 트레이스를 포함하지 않는다. 읽기는 한 개의 REPEATABLE READ, READ ONLY 트랜잭션에서 하며(프로필 상태, 사용자 임베딩, 후보 전체가 같은 시점) 연결 제한은 기존 값(5초)을 따른다.

## 8. Android 연동 계약

이 절은 Backend가 보장하는 데이터 계약과 팀이 정한 화면 구성 규칙을 정리한 것이다. 본문은 6단계(Android 연동 전) 작성 기준이다. 이후 Android가 연동되어 2026-12-06에 실기기 사용을 서버 기록으로 대조했다([`deployment-record.md`](deployment-record.md) 6절). 아래 화면 규칙·ID 매핑이 앱에 그대로 구현되었는지는 [Android 저장소](https://github.com/ClassicFy-Capstone/classicfy-android)를 기준으로 하며 여기서 확인하지 않았다. **Android 코드는 이 저장소에서 구현·테스트하지 않았다.** 화면 구성은 응답 필드를 클라이언트에서 조합하는 규칙이며 Backend는 스타일 그룹을 만들지 않는다.

### 일반 작품 진입

- **내 스타일:** `rank` 상위 최대 2개.
- **다른 스타일:** 내 스타일에 배정되지 않은 후보 중 **유사도가 낮은** 순서로 최대 2개.

### 홈에서 특정 연주를 선택해 진입

- 선택한 연주를 별도로 표시하고 스타일 후보에서 제외한다.
- 내 스타일 최대 1개, 다른 스타일 최대 2개.
- 전체 보기에는 선택한 연주도 포함한다.

### 공통 규칙

- `rank`가 유효한 연주만 스타일 그룹에 배정하고, 한 연주를 두 그룹에 중복 배정하지 않는다.
- 실제 존재하는 추천 연주의 버튼만 표시한다. 비활성 빈 버튼, Placeholder, 빈자리를 두지 않으며 "추가로 표시할 연주 없음", "다른 스타일 추천 없음" 같은 안내 문구를 표시하지 않는다.
- `personalizationStatus == "unavailable"`이면 스타일 버튼을 표시하지 않고 전체 보기 중심으로 탐색을 허용한다.
- 전체 보기에는 실제 후보 전체를 유지한다. "가까운 순"은 `rank` 순서, "먼 순"은 순위가 있는 후보의 **정확한 역순**이며, `rank`가 `null`인 후보는 두 정렬 모두 마지막에 둔다.
- `similarityScore`는 사용자 만족 확률이 아니며 사용자 화면에 표시하지 않는다.
- 후보 전체는 있으나 순위 가능한 후보가 없으면(`no_rankable_candidates` 등) 빈 작품 안내를 표시하지 않는다.

### 후보 수별 일반 진입 구성 (순위가 있는 후보 기준)

| 순위 있는 후보 | 구성 |
|---|---|
| 4개 이상 | 내 스타일 2 + 다른 스타일 2 |
| 3개 | 내 스타일 2 + 다른 스타일 1 |
| 2개 | 내 스타일 2 |
| 1개 | 내 스타일 1 |
| 0개 | 스타일 버튼 없음. 연주가 실제로 없으면 빈 연주 목록 처리 |

2026-12-02 실제 카탈로그(읽기 전용 검증)에서 작품별 연주 수는 0개 8작품, 1개 9작품, 2개 40작품, 3개 68작품, 4개 이상 354작품이다. 순위 가능 후보가 정확히 1개인 작품은 9개였다. 후보가 적은 작품이 실제로 있으므로 위 부족 처리가 필요하다. **연주가 없는 8개 작품의 검색 노출 정책은 확정되지 않았으며** Android 또는 Catalog UX 후속 검토 사항으로 남긴다(이번에 기능을 바꾸지 않았다. 현재 검색은 연주가 있는 작품만 반환한다).

### ID와 메타데이터 매핑

아래 규칙은 STEP 2 읽기 전용 분석에서 **로컬 CSV 파일끼리** 비교해 확인한 결과다. 실제 Supabase와 Android CSV의 모든 ID를 전수 대조한 것은 아니며(STEP 4-B의 실제 검증은 카탈로그 정합성과 임베딩 검사였다), Android 코드는 이 저장소에서 구현·테스트하지 않았다.

**연주 ID.** Android 로컬 CSV의 `perf_id` 숫자 부분을 **정수로 해석**(선행 0 제거)한 뒤 Backend 접두사 `performance_`를 붙이는 규칙이 로컬 CSV 비교에서 확인되었다. STEP 2에서 Android CSV 4,619행의 연주 ID와 대응 작품 ID가 Backend 로컬 CSV와 일치한다고 보고되었다.

| Android ID | Backend `performanceID` |
|---|---|
| `atepp_02075` | `performance_2075` |
| `atepp_02077` | `performance_2077` |
| `atepp_05753` | `performance_5753` |
| `atepp_05755` | `performance_5755` |
| `atepp_00206` | `performance_206` |
| `atepp_00220` | `performance_220` |

로컬 Backend CSV에서는 `sourcePerformanceID`가 `performanceID`와 같았다. 따라서 `sourcePerformanceID`를 Android의 선행 0이 있는 원본 ID라고 가정하지 않는다.

**작품 ID.** 일반 ATEPP 작품은 `atepp_composition_397` → `composition_397`처럼 대응한다. 다만 Android에는 일부 특수 작품 ID와 Mock 데이터가 있으므로 모든 ID에 단순 문자열 치환이 통한다고 주장하지 않는다. 매핑 대상과 예외는 실제 Android 연동 단계에서 확인한다.

**승인된 A/B Cold Start 문항.** Backend의 승인 설정([`cold_start_questions.py`](../src/classicfy_backend/cold_start_questions.py))과 대조해 아래와 같이 일치함을 확인했다.

| 시대 | 작품 | A (Android / Backend) | B (Android / Backend) |
|---|---|---|---|
| `baroque` | `composition_397` | `atepp_02075` / `performance_2075` | `atepp_02077` / `performance_2077` |
| `classical_transition` | `composition_1155` | `atepp_05753` / `performance_5753` | `atepp_05755` / `performance_5755` |
| `romantic_impressionist` | `composition_76` | `atepp_00206` / `performance_206` | `atepp_00220` / `performance_220` |

(Android 쪽 ID는 STEP 2 분석 보고서의 값이며, Backend 쪽 값은 위 코드 파일에서 직접 대조했다.)

> 위 표는 STEP 2 당시의 기록이다. 이후 Cold Start 문항이 바뀌었고, 위 연주는 기존 기록 복원 전용 이전 문항이 되었다. 현재 문항은 [`cold-start-api.md`](cold-start-api.md) 6절을 따른다.

기존 카탈로그 응답 필드를 그대로 재사용한다. Android와 Backend의 시간 필드·앨범명 차이, Android 특징 태그와 새 `features`/`keywords`의 대응 관계는 후속 Android 연동에서 해결할 사항으로 유지한다.

## 9. 관련 문서

[`catalog-api.md`](catalog-api.md) · [`auth-api.md`](auth-api.md) · [`likes-api.md`](likes-api.md) · [`cold-start-api.md`](cold-start-api.md) · [`ai-embedding-integration.md`](ai-embedding-integration.md) · [`recommendations-verification.md`](recommendations-verification.md)
