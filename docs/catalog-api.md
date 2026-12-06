# 음악 카탈로그 조회 API (개발용)

기본 경로는 `/api/v1`입니다. 카탈로그 API 4개는 `Authorization: Bearer <ACCESS_TOKEN>`으로 Supabase Auth 인증이 필요합니다. `/health`는 인증 없이 접근합니다. Android에는 PostgreSQL 접속 문자열을 넣지 말고 API로만 조회하세요. Swagger UI는 `/docs`에서 볼 수 있습니다. 인증 설정과 사용법은 [인증·프로필 문서](auth-api.md)를 참고하세요.

## 엔드포인트

| GET 경로 | 요청 | 정상 응답 |
| --- | --- | --- |
| `/health` | 없음 | `{"status":"ok"}`. DB 조회 없음 |
| `/api/v1/compositions` | `q`, `eraGroup`, `limit`, `offset` | `items`, `total`, `limit`, `offset` |
| `/api/v1/compositions/{compositionID}` | 문자열 작품 ID | 작품 상세 |
| `/api/v1/compositions/{compositionID}/performances` | 문자열 작품 ID | `compositionID`, `items`, `total` |
| `/api/v1/performances/{performanceID}` | 문자열 연주 ID | 연주 상세 |

모든 ID는 DB의 문자열 ID 그대로 반환합니다. 응답의 필드명은 camelCase입니다. 존재하지 않는 추천 점수나 순위를 만들지 않습니다.

### 작품 검색

`q`는 작품 제목이나 작곡가 이름의 대소문자를 구분하지 않는 부분 검색어입니다. 앞뒤 공백을 제거하며 빈 문자열은 전체 목록으로 처리합니다. 최대 100자입니다. `%`, `_`, `!`는 SQL 패턴이 아닌 일반 문자로 검색합니다. 한국어 별칭, 오타 교정, 전문 검색, 자동완성은 지원하지 않습니다.

작품 번호 기호 `Op`, `BWV`, `K`, `D`, `L`, `M`, `S` 뒤의 마침표·공백 표기 차이는 같은 번호로 검색합니다(예: `K 331`, `K. 331`, `K331` → `K.331`; `Op27` → `Op. 27`; `BWV846` → `BWV 846`). 기호가 글자 바로 뒤에 붙지 않고 숫자가 바로 이어질 때만 적용합니다. 검색어가 번호로 끝나면 그 번호 뒤에 숫자가 더 이어지는 제목은 이 규칙으로 찾지 않습니다(`Op 2`는 `Op. 27`을 찾지 않음). 기존 부분 검색은 그대로이므로 `Op.2`처럼 제목과 같은 표기로 입력하면 이전처럼 `Op.27`도 나옵니다. 다른 기호(`No`, `Hob`, `KV`, `Opus` 등)와 그 밖의 공백·문장부호는 바꾸지 않습니다. 이 규칙으로만 찾은 작품은 아래 관련도 6단계에 놓입니다.

`eraGroup`은 `baroque`, `classical_transition`, `romantic_impressionist` 중 하나입니다. `q`와 함께 주면 두 조건을 모두 적용합니다. `limit`은 기본 20, 범위 1~100이고 `offset`은 기본 0, 최소 0입니다. `total`은 필터 적용 후 페이지를 나누기 전의 작품 수입니다. `q`가 없으면 정렬은 작곡가명, 작품 제목, `compositionID` 오름차순이며 NULL 이름·제목은 마지막에 둡니다.

`q`가 있으면 검색 조건과 `total`은 그대로 두고 관련도 순서로 정렬합니다. 대표 이름은 Android `composerDisplayName()`과 같은 16명 매핑(예: Wolfgang Amadeus Mozart → Mozart)이며 매핑에 없는 작곡가는 전체 이름입니다. 작품명은 Android `formatWorkDisplayTitle()`처럼 제목 앞의 작곡가 전체 이름 또는 대표 이름과 뒤따르는 구분자(`:`, `：`, `-`, `–`, `—`)를 뗀 값입니다. 모든 비교는 대소문자를 구분하지 않습니다.

1. 대표 이름 전체 일치
2. 대표 이름 시작 일치
3. 작품명 전체 일치
4. 작품명 시작 일치
5. 작곡가 전체 이름 또는 원래 제목에서 단어 시작 일치(맨 앞이거나 영문자·숫자가 아닌 문자 바로 뒤)
6. 그 밖의 부분 일치

같은 단계에서는 소문자로 바꾼 대표 이름, 작품명, `compositionID` 순서로 DB 기본 정렬 규칙(collation)에 따라 오름차순 정렬합니다. 따라서 Étude와 Etude처럼 악센트만 다른 제목이 나란히 놓이며, 세부 순서는 DB locale 설정에 따라 달라질 수 있습니다. 검색 자체는 악센트를 구분합니다. 특정 작곡가를 우대하는 규칙은 없습니다. 연주가 한 개 이상 있는 작품만 나오고 작품은 한 번씩만 나옵니다.

```http
GET /api/v1/compositions?q=Chopin&limit=20&offset=0
```

```json
{"items":[{"compositionID":"composition_example","title":"Ballade No. 1","composerID":"composer_example","composerName":"Frédéric Chopin","eraGroup":"romantic_impressionist","performanceCount":8}],"total":1,"limit":20,"offset":0}
```

### 작품 상세

```http
GET /api/v1/compositions/composition_example
```

```json
{"compositionID":"composition_example","title":"Ballade No. 1","composerID":"composer_example","composerName":"Frédéric Chopin","eraGroup":"romantic_impressionist","performanceCount":8}
```

`performanceCount`는 `performance` 테이블에서 계산합니다. 검색에서는 연주가 없는 작품을 제외하지만, 상세에서는 작품이 존재하면 `performanceCount: 0`으로 반환합니다. 작품을 찾지 못하면 404입니다.

### 작품별 연주 목록

```http
GET /api/v1/compositions/composition_example/performances
```

```json
{"compositionID":"composition_example","items":[{"performanceID":"performance_example","artistID":"artist_example","artistName":"Vladimir Ashkenazy","albumName":null,"eraGroup":"romantic_impressionist","youtubeVideoID":"video_example","clipStartSeconds":35.2,"clipEndSeconds":65.8,"fullDurationSeconds":540.0,"features":{"tempo":0.430452,"dynamics":0.734614,"rubato":0.096034,"articulation":-0.09403,"pedaling":-0.03868},"keywords":{"energy":"역동적인","flexibility":"밀당하는","texture":"또렷한"}}],"total":1}
```

해당 작품의 연주 전체를 반환합니다. 연주자명, `performanceID` 오름차순이며 NULL 연주자명은 마지막입니다. 현재 규모에서는 페이지를 나누지 않습니다. 작품이 존재하고 연주가 없으면 200과 빈 `items`를 반환합니다. 작품이 없으면 404입니다. 개인화 순위는 적용하지 않습니다.

### 연주 상세

```http
GET /api/v1/performances/performance_example
```

```json
{"performanceID":"performance_example","sourcePerformanceID":"source_example","compositionID":"composition_example","compositionTitle":"Ballade No. 1","composerID":"composer_example","composerName":"Frédéric Chopin","artistID":"artist_example","artistName":"Vladimir Ashkenazy","eraGroup":"romantic_impressionist","albumName":null,"youtubeVideoID":"video_example","clipStartSeconds":35.2,"clipEndSeconds":65.8,"fullDurationSeconds":540.0,"relativeBinary":[-1,1,0,1,-1],"relativeValue":[-3.2,2.1,0.0,1.4,-0.05],"features":{"tempo":0.430452,"dynamics":0.734614,"rubato":0.096034,"articulation":-0.09403,"pedaling":-0.03868},"keywords":{"energy":"역동적인","flexibility":"밀당하는","texture":"또렷한"}}
```

`relativeBinary`와 `relativeValue` 배열은 DB에 저장된 순서 그대로 **tempo, dynamics, rubato, articulation, pedaling**을 뜻합니다. `relativeBinary`의 값은 -1, 0, 1입니다. `relativeValue`는 연속형 수치이며 앱에서 표시 자릿수를 정할 수 있습니다. `performanceEmbedding`은 응답에도 조회 SQL에도 없습니다. 연주가 없으면 404입니다.

### 연주 특징값 `features`와 키워드 `keywords`

연주 목록, 연주 상세, 추천 `items`, 좋아요 목록 `items`에 같은 형태로 포함됩니다.

- `features`: 최종 특징 데이터의 연주별 값 `tempo`, `dynamics`, `rubato`, `articulation`, `pedaling`(각각 -1 이상 1 이하 유한 실수). DB 컬럼 `featureTempo` 등 다섯 개에서 이름으로 매핑합니다. 기존 `relativeValue`와 같은 정의(작품 중앙값 대비 차이)를 -1~1로 정규화한 별도 컬럼이며, 기존 `relativeValue`/`relativeBinary` 배열은 그대로 유지됩니다.
- `keywords`: DB에 저장하지 않고 `features`에서 매 응답마다 계산합니다(`classicfy_backend/performance_features.py`의 단일 함수). 각 값은 `null`일 수 있습니다.
  - `energy`: tempo·dynamics가 모두 양수면 `역동적인`, 모두 음수면 `차분한`, 그 외 `null`
  - `flexibility`: rubato 양수면 `밀당하는`, 음수면 `정석적인`, 0이면 `null`
  - `texture`: articulation·pedaling이 모두 음수면 `또렷한`, 모두 양수면 `부드러운`, 그 외 `null`
- 특징값이 아직 적재되지 않은 연주(또는 적재 전 DB)에서는 `features`와 `keywords`가 둘 다 `null`입니다. 다섯 값 중 일부만 있는 상태는 DB 제약으로 막습니다. 적재 절차는 [`performance-features.md`](performance-features.md)를 참고하세요.

## NULL, 재생 시간 및 오류

스키마에서 NULL을 허용하는 제목·이름·시대·앨범·영상·시간·특징 배열 등은 DB 값이 NULL이면 JSON `null`로 반환합니다. `clipStartSeconds`와 `clipEndSeconds`의 `numeric` 값은 JSON 숫자로 변환합니다. `fullDurationSeconds`도 JSON 숫자 또는 `null`입니다. 세 시간 값은 모두 **YouTube 영상 기준 초**이고 `fullDurationSeconds`는 영상 전체 길이입니다. 클립 길이와 다릅니다. 영상 ID가 있어도 현재 재생 가능하다고 보장하지 않습니다. YouTube API 호출과 스트리밍은 이 API에 없습니다.

| 상태 | 의미 |
| --- | --- |
| 200 | 정상 조회, 빈 검색 결과, 또는 존재하는 작품의 빈 연주 목록 |
| 401 | 토큰 누락·잘못된 인증 헤더·유효하지 않은 토큰. `WWW-Authenticate: Bearer` 포함 |
| 403 | 익명 Auth 사용자 |
| 404 | 작품 또는 연주를 찾지 못함 (`{"detail":"Composition not found"}` 등) |
| 422 | 잘못된 검색 변수 또는 경로 변수 |
| 503 | DB 설정 누락·연결 실패 (`{"detail":"Catalog database unavailable"}`) 또는 Auth 장애·검증 불가 (`{"detail":"Authentication service unavailable"}`) |
| 500 | 내부 오류 (`{"detail":"Internal server error"}`) |

DB 오류 응답에는 SQL, 비밀번호, 접속 문자열, Stack Trace를 포함하지 않습니다. 요청마다 연결을 열고 조회를 읽기 전용 반복 읽기 트랜잭션에서 실행하며 연결·커서를 자동 종료합니다. 연결 제한 시간은 5초, SQL 실행 제한 시간은 5초입니다.
