# Likes API — Backend 3단계

## 인증과 공통 규칙

모든 요청은 `Authorization: Bearer <ACCESS_TOKEN>`을 요구합니다. 기존 Supabase Auth 검증을 재사용하며 익명 사용자는 차단합니다. 사용자 UUID는 인증 결과에서만 가져옵니다. 프로필이 없으면 `404 User profile not found`이며 자동 생성하지 않습니다. 프로필 초기화는 기존 API를 사용합니다.

| Method | Endpoint | 정상 상태 |
| --- | --- | --- |
| PUT | `/api/v1/users/me/likes/{performanceID}` | 최초 등록 201, 기존 등록 200 |
| DELETE | `/api/v1/users/me/likes/{performanceID}` | 실제 취소·반복 취소 모두 200 |
| GET | `/api/v1/users/me/likes` | 전체 목록 200 |

세 API 모두 Request Body와 Query Parameter를 정의하지 않습니다. 전달하더라도 DB 작업에 사용하지 않습니다. `userID`, `requestVersion`, `createdAt`, `eraGroup`, `isEraColdStart`, `performanceEmbedding`을 클라이언트가 지정할 수 없습니다. Performance ID는 기존 문자열 ID이며 NUL 포함 경로 값은 DB 작업 전에 422입니다. 빈 경로는 mutation 입력이 아니며, `/likes/`는 `/likes`로 redirect된 뒤 HTTP Method에 따른 라우팅 결과를 반환합니다.

## 등록

```http
PUT /api/v1/users/me/likes/performance_10
Authorization: Bearer <ACCESS_TOKEN>
```

최초 등록은 201입니다.

```json
{"performanceID":"performance_10","isLiked":true,"changed":true,"createdAt":"2026-11-30T03:00:00Z"}
```

반복 등록은 200이며 `changed:false`이고 기존 `createdAt`을 유지합니다. 같은 작품의 여러 연주를 모두 보존합니다. A/B Cold Start 미완료 시대에도 등록할 수 있습니다. A/B 선택을 일반 좋아요에 자동 추가하지 않으며 신규 등록으로 Embedding을 만들거나 갱신하지 않습니다.

등록 시각은 DB `clock_timestamp()`로 생성합니다. 취소 후 재등록은 201과 새 시각을 반환합니다. 기존 시각이 NULL인 행의 중복 등록은 500이며 자동 보정하지 않습니다.

## 취소

```http
DELETE /api/v1/users/me/likes/performance_10
Authorization: Bearer <ACCESS_TOKEN>
```

```json
{"performanceID":"performance_10","isLiked":false,"changed":true,"createdAt":null}
```

반복 취소는 200과 `changed:false`를 반환합니다. 카탈로그에 없는 연주는 PUT·DELETE 모두 `404 Performance not found`입니다. 존재하는 연주를 좋아요하지 않은 상태의 DELETE는 정상 미변경 요청입니다. 기존 `createdAt`이 NULL이어도 실제 취소는 가능합니다.

| 해당 시대 Cold Start | 취소 후 해당 시대 좋아요 | 기존 Embedding 처리 |
| --- | --- | --- |
| 미완료 | 남아 있음 | 유지 |
| 미완료 | 없음 | 인증 사용자·해당 시대 행만 삭제 |
| 완료 | 남아 있음 | 유지 |
| 완료 | 없음 | Embedding 및 A/B 초기값 유지 |

삭제할 Embedding 행이 없어도 정상입니다. 중복 취소는 Embedding을 변경하지 않습니다. 시대 순서와 Python 인덱스는 `baroque:0`, `classical_transition:1`, `romantic_impressionist:2`이며 공통 `eras.py`에서 관리합니다. 비정상 Cold Start 배열은 500으로 중단합니다.

실제 삭제가 발생한 미완료 시대에서는 인증 사용자의 남은 좋아요 전체에 대해 Performance와 Composition의 시대를 함께 검사합니다. NULL·미지원 코드·시대 불일치가 하나라도 있으면 500이며, 좋아요 삭제와 버전 증가를 포함한 전체 트랜잭션을 rollback합니다. 문제 행을 제외하거나 자동 수정하지 않습니다. 다른 사용자의 비정상 좋아요는 이 검사에 포함하지 않습니다. 중복 취소와 Cold Start 완료 시대 취소에서는 이 추가 검사를 수행하지 않습니다.

시대 배열 매핑은 현재 저장소 명세를 따릅니다. 배열 순서와 값 의미(0=미완료, 1=완료)는 2026-11-30에 팀 합의가 확인되었습니다(CHECK-01 완료, [`likes-implementation-report.md`](likes-implementation-report.md)).

## 전체 목록

```http
GET /api/v1/users/me/likes
Authorization: Bearer <ACCESS_TOKEN>
```

```json
{
  "items": [
    {
      "performanceID": "performance_10",
      "compositionID": "composition_1",
      "compositionTitle": "Example Work",
      "composerID": "composer_1",
      "composerName": "Example Composer",
      "artistID": "artist_6",
      "artistName": "Example Artist",
      "eraGroup": "romantic_impressionist",
      "createdAt": "2026-11-30T03:00:00Z",
      "features": {"tempo": 0.43, "dynamics": 0.73, "rubato": 0.1, "articulation": -0.09, "pedaling": -0.04},
      "keywords": {"energy": "역동적인", "flexibility": "밀당하는", "texture": "또렷한"}
    }
  ],
  "total": 1
}
```

ID와 이름은 예시입니다. 작품명·작곡가명·연주자명은 NULL이면 JSON `null`입니다. `eraGroup`은 세 지원 코드 중 하나이고 `createdAt`은 필수 UTC ISO-8601 시각입니다. `createdAt` 내림차순, 동률이면 `performanceID` 오름차순으로 전체 목록을 반환합니다. `total`은 `items` 길이와 같습니다. 좋아요가 없으면 `{"items":[],"total":0}`입니다.

SQL 정렬에는 `createdAt DESC NULLS LAST`를 명시합니다. NULL 시각의 응답 모델 검증 실패 정책은 그대로이며, NULL 행을 정상 응답에 포함하거나 조용히 제외하지 않습니다.

Pagination·검색·시대 필터는 없습니다. `requestVersion`, 모든 Embedding, `relativeBinary`, `relativeValue`, YouTube 재생 정보는 반환하지 않습니다. 연주 특징값 `features`와 계산된 `keywords`는 반환하며, 특징값 적재 전이면 둘 다 `null`입니다(형식은 [`catalog-api.md`](catalog-api.md)). NULL 시각, 지원하지 않는/NULL 시대, 작품과 연주의 시대 불일치는 500입니다.

## 멱등성·requestVersion·트랜잭션

실제로 INSERT 또는 DELETE한 경우에만 `user_profile.requestVersion`을 SQL에서 1 증가시킵니다. 중복 요청·조회·rollback에서는 증가하지 않습니다. 버전은 서버 내부 값이며 응답하지 않습니다.

쓰기 요청은 기존 `write_connection()`의 READ COMMITTED 및 5초 timeout 정책을 사용합니다. 사용자 프로필 `SELECT FOR UPDATE`를 먼저 수행하여 같은 사용자의 요청을 직렬화합니다. 좋아요 변경, 버전 증가, 필요한 Embedding 삭제 및 응답 모델 검증은 하나의 트랜잭션에 포함되고 commit 성공 이후 응답합니다. GET은 기존 REPEATABLE READ·READ ONLY 트랜잭션에서 프로필과 JOIN 목록을 읽습니다.

남은 좋아요의 시대 유효성과 동일 시대 좋아요 존재 여부는 하나의 SELECT 문에서 같은 statement snapshot으로 판단합니다. 사용자 프로필 잠금이 별도 관리 작업의 동시 카탈로그 변경까지 직렬화하지는 않습니다.

Commit 이후 네트워크 응답이 유실되어도 재시도할 수 있습니다. 재시도의 `changed`는 그 요청에서 실제 변경했는지를 나타냅니다. 최초 요청의 실행 여부를 복원하는 값은 아닙니다.

## 오류

| 상태 | 의미 |
| --- | --- |
| 401 | 토큰 누락·무효. `WWW-Authenticate: Bearer` |
| 403 | 익명 사용자 |
| 404 | 프로필 미초기화 또는 존재하지 않는 연주 |
| 422 | NUL 등 경로 입력 검증 실패 |
| 500 | 데이터 정합성·응답 검증·DB Query·내부 오류 |
| 503 | DB 연결 또는 인증 서버 장애; 기존 DB 예외 정책상 lock timeout도 포함 |

기존 오류 문구를 유지합니다. DB 장애는 `{"detail":"Catalog database unavailable"}`, Auth 장애는 `{"detail":"Authentication service unavailable"}`, 내부 오류는 `{"detail":"Internal server error"}`입니다. SQL 원문·토큰·비밀번호·연결 정보를 반환하지 않습니다.

## Android 확인 사항과 제외 범위

Android는 PUT의 201·200 모두를 성공으로 처리하고 `isLiked`로 해당 요청의 처리 결과를 반영합니다. `changed`로 이번 요청의 실제 변경 여부를 구분하고, 등록의 UTC `createdAt`과 취소의 `null`을 처리해야 합니다. 목록 제목·이름의 nullable 처리와 `total == items.size`를 확인합니다. 프로필 404이면 기존 초기화 흐름을 사용합니다.

동일 Performance의 좋아요 변경 요청은 가능하면 순차 처리합니다. 요청 처리 중 좋아요 버튼을 일시 비활성화하거나 마지막 사용자 의도를 보존하는 요청 큐를 활용할 수 있습니다. 서버의 DB 처리 순서와 HTTP 응답 수신 순서가 다를 수 있으므로 이전 요청의 지연 응답으로 최신 UI 상태를 덮어쓰지 않아야 합니다.

HTTP 멱등성은 서로 반대되는 PUT·DELETE의 처리 순서까지 보장하지 않습니다. 응답을 받지 못했더라도 서버에서 이미 commit했을 가능성이 있습니다. 네트워크 오류나 응답 순서 불일치로 상태가 불확실하면 `GET /api/v1/users/me/likes`로 다시 동기화합니다. 이 대응을 위해 일반 Likes 응답에 requestVersion을 추가하지 않습니다.

**3단계 작성 당시의 범위 기록:** 3단계는 A/B 완료 API, AI HTTP 호출, Embedding 계산·저장, debounce·재시도 background 작업, 키워드 계산, 추천·Re-ranking, Android 코드 수정, AWS 배포를 포함하지 않았습니다. 이후 단계에서 A/B 완료 API([`cold-start-api.md`](cold-start-api.md)), AI 연동([`ai-embedding-integration.md`](ai-embedding-integration.md)), 추천([`recommendations-api.md`](recommendations-api.md)), 키워드([`era-keyword.md`](era-keyword.md))를 구현했고 운영에 배포했습니다([`deployment-record.md`](deployment-record.md)). Re-ranking은 구현하지 않았습니다.
