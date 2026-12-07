# 시대별 사용자 취향 키워드 (`eraKeyword`)

`user_profile.eraKeyword`는 사용자의 시대별 취향을 신규 연주 특징값의 **부호**로 집계해 만든
한국어 키워드다. 64차원 추천 임베딩·AI 요청 형식·추천 Ranking과는 별개이며 이들을 변경하지 않는다.
구현: `src/classicfy_backend/era_taste.py`(계산), `repositories/era_keywords.py`(저장·A/B 복원).

## 1. 계산

시대마다 독립적으로 계산한다.

1. **연주**: `features`의 다섯 값(`tempo`, `dynamics`, `rubato`, `articulation`, `pedaling`)을
   이름으로 읽어 각각 부호(-1, 0, +1)로 바꾼다. 기존 `relativeValue`/`relativeBinary`는 쓰지 않는다.
2. **작품**: 같은 작품의 좋아요 연주 부호 벡터를 산술평균한다. 평균을 다시 부호로 바꾸지 않는다.
3. **최근성**: 작품별 최근 좋아요 시각(작품 내 최댓값) 내림차순, 같으면 `compositionID` 문자열
   오름차순으로 정렬하고 순위 r(0부터)에 가중치 `0.95^r`(1, 0.95, 0.95², …)을 준다.
   좋아요 집계 = Σ(가중치 × 작품 평균) / Σ가중치.
4. **A/B 혼합**(임베딩과 같은 가중치 정책):

   | 입력 | 결과 |
   |---|---|
   | A/B 있음, 좋아요 작품 0개 | A/B 선택 연주의 부호 벡터 (가중치 1) |
   | A/B 있음, 좋아요 작품 1개 | 0.3 × A/B + 0.7 × 좋아요 집계 |
   | 좋아요 작품 2개 이상 | 좋아요 집계만 (A/B 가중치 0) |
   | A/B 없음, 좋아요 있음 | 좋아요 집계만 |
   | 입력 없음 | 계산하지 않음 |

5. 추가 L2 정규화는 하지 않는다(임베딩과 다른 점).
6. **키워드**: 최종 집계값에 연주 키워드와 같은 공통 함수(`performance_features.performance_keywords`)를
   적용한다.
   - energy: tempo·dynamics 모두 양수 `역동적인`, 모두 음수 `차분한`, 그 외 null
   - flexibility: rubato 양수 `밀당하는`, 음수 `정석적인`, 0이면 null
   - texture: articulation·pedaling 모두 음수 `또렷한`, 모두 양수 `부드러운`, 그 외 null

   루바토 규칙은 현재 데이터셋 규칙이며, 바꿔야 할 경우 이 공통 함수 한 곳에서 바꾼다.
7. **정확한 0**: 모든 계산은 `fractions.Fraction`(0.95 = 19/20)으로 한다. 수학적으로 상쇄되는 값은
   정확히 0이 되어 키워드가 null이 되고, 임계값을 두지 않으므로 작은 집계값도 키워드를 만든다.

A/B 선택 연주는 저장되지 않으므로, 저장된 `abInitialEmbedding`과 그 시대의 복원 후보(현재 문항 A/B와
이전 문항 A/B, `restore_candidate_ids`)의 `performanceEmbedding`이 **정확히 같은** 후보가 하나일 때만 그
연주로 본다(근사 비교 없음). 문항 목록은 [`cold-start-api.md`](cold-start-api.md) 6절에 있다.

## 2. 저장 형식

3 × 3 `text[][]`. 시대 순서는 `isEraColdStart`와 같은 `baroque`, `classical_transition`,
`romantic_impressionist`이고, 각 시대 안은 energy, flexibility, texture 순서다. 없는 축은 null.

```json
[["차분한", "정석적인", "부드러운"], ["역동적인", "밀당하는", null], [null, null, null]]
```

- 한 번도 계산할 입력이 없었던 사용자는 NULL(계산된 적 없음)을 유지한다.
- 입력이 없어진 시대는 `[null, null, null]`이다.

## 3. 갱신 흐름

- 기존 임베딩 계산 경로(`EmbeddingService.process`)에서 함께 계산한다. 같은 Snapshot(REPEATABLE READ)에서
  좋아요 연주와 A/B 선택 연주의 특징값을 읽는다. 이 값은 AI 요청에 포함하지 않는다.
- `save_results`가 프로필 잠금과 `requestVersion` 검증 후 **임베딩과 같은 트랜잭션**에서
  `eraKeyword`를 저장한다. stale 결과는 임베딩과 키워드를 모두 저장하지 않는다. `requestVersion`은 바꾸지 않는다.
- Snapshot에 입력이 없는 시대는 `[null, null, null]`로 정리한다.
- **좋아요 삭제**: A/B가 없는 시대의 마지막 좋아요를 지우면, 그 시대 임베딩 행을 지우는 같은 트랜잭션에서
  그 시대 키워드도 `[null, null, null]`로 정리한다. A/B 완료 시대는 다음 계산에서 A/B 기준 키워드로 돌아간다.
- **Cold Start 완료 직후**: 키워드는 완료 뒤 비동기로 실행되는 임베딩 계산에서 저장된다. 그 계산이 끝나기
  전에는 해당 시대 키워드가 비어 있을 수 있다. Cold Start API 자체는 `eraKeyword`를 바꾸지 않는다.

## 4. 예외 처리

키워드 문제는 임베딩 저장과 추천을 막지 않는다. 아래 경우 해당 시대(또는 전체)의 **기존 키워드를
그대로 두고** 로그를 남긴다. 임의 키워드를 만들지 않는다.

| 상황 | 처리 |
|---|---|
| 좋아요 연주나 A/B 선택 연주의 특징값 미적재 | 해당 시대 유지 |
| A/B 선택 연주를 정확히 하나로 복원할 수 없음 | 해당 시대 유지 |
| 저장된 `eraKeyword` 형식 이상 | 키워드 쓰기 생략(수리하지 않음) |
| 키워드 계산 중 예외 | 키워드 쓰기 생략 |

일시적 문제로 유지된 키워드는 데이터가 정상화된 뒤 다음 정상 취향 갱신(좋아요 변경 등)에서 다시 계산된다.
취향 입력 자체가 없어진 경우(위 3절)만 키워드를 정리한다. 형식 이상 값은 자동으로 고쳐지지 않는다.

## 5. 기존 사용자 backfill

`scripts/backfill/era_keywords.py`는 기존 사용자의 저장된 취향 입력으로 `eraKeyword`만 계산한다.
임베딩은 다시 계산하지 않고 위와 같은 Snapshot 읽기와 집계 함수를 쓴다.

```bash
python scripts/backfill/era_keywords.py           # dry-run: 쓰지 않고 건수만 출력
python scripts/backfill/era_keywords.py --apply   # 별도 승인 후에만
```

`--apply`는 사용자마다 프로필 잠금을 잡고 `requestVersion`이 계산 시점과 같을 때만 쓴다. 바뀐 사용자는
건너뛰고(`skipped_version_changed`) 일반 임베딩 계산이 처리한다. 사용자 ID는 출력하지 않는다.
특징값 적재 후에 실행해야 하며, 적재 전에는 모든 시대가 "유지"로 처리되어 아무것도 쓰지 않는다.
