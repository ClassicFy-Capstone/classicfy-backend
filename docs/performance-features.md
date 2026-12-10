# 연주 특징값 저장 및 적재 절차

## 데이터

- 원본: 최종 특징 데이터 ZIP `axy_clip_relative_features_final.zip`
  (SHA-256 `1d8bfe7a575c6404a3da12988b8887a662e744dd18e3964b55d3aa634dd7e5d3`) 안의
  `g_features_clip_relative.csv` (5,082행, UTF-8 BOM)
- 저장소 내 위치: `data/import/performance_features.csv` (원본을 변경 없이 복사)
- SHA-256: `a1fafa4eaf81730b7ca2cb6b8b37dbb50dcf7fe9a7c69f143b81cdbd39fe9957`
- 이전 데이터셋(`g_features_relative.csv`, SHA-256 `1bc2d5aeeb8b09805c8210068836f31c515046a219ea5c91f1cfbaef1f673ae7`)은 더 이상 사용하지 않습니다.
- ZIP 전체, NPZ, 생성 코드, 특징 추출 원본은 저장소에 넣지 않습니다.
- CSV 컬럼 순서는 `tempo, rubato, dynamics, articulation, pedaling`입니다. 적재와
  API는 항상 컬럼 **이름**으로 매핑합니다. CSV의 다른 열(`relativeValue`,
  `relativeBinary`, `summary_*`, `relative_*`, `usedBeats`)은 적재하지 않습니다.

### 계산 기준

다섯 값은 `performance.csv`의 기존 `relativeValue`(선정 주제부 대표값 − 같은
`compositionID` 연주들의 대표값 중앙값, [`AI_DATA_README.md`](reference/AI_DATA_README.md))와
같은 정의를 반올림 없이 다시 계산한 뒤 정규화한 값입니다. 루바토도 기존 정의(주제부 log2
템포에서 자기 중앙값을 뺀 절댓값의 평균, 즉 템포 변동 크기의 작품 내 상대 비교)와 같습니다.

```
norm = clip(relative / q95(|relative|), -1, 1)   # q95는 0이 아닌 5,082개 값 기준, 소수 6자리
```

| 특징 | q95 scale | 단위 |
| --- | ---: | --- |
| tempo | 27.6357 | QPM |
| dynamics | 12.3847 | MIDI velocity |
| rubato | 0.101388 | log2 비율 |
| articulation | 0.435045 | log2 비율 |
| pedaling | 0.332084 | 비율 |

- 반올림 전 차이를 소수 둘째 자리 ROUND_HALF_UP로 반올림하면 기존 `relativeValue`
  25,410개 값과 모두 같습니다(로컬 전수 검증).
- 기존 `relativeBinary`는 반올림 **후** 부호이고, CSV의 `relativeBinary`와 새 특징값의
  부호는 반올림 **전** 부호입니다. 기존 값이 0인 1,323개(특징별 tempo 63, dynamics 8,
  rubato 780, articulation 193, pedaling 279)만 다르며, 0이 아닌 부호는 모두 같습니다.
  DB의 `relativeValue`/`relativeBinary`는 바꾸지 않고, 사용자 취향 계산은 새 특징값의 부호를 씁니다.

### 통계 (실제 CSV 기준)

- 정확히 0인 값: tempo·dynamics·rubato·articulation 각 266, pedaling 292
  (연주 수가 홀수인 작품의 중앙 연주 등, 결측이 아닌 정상 값)
- ±1 포화: 각 241, pedaling 240
- 키워드: energy 역동적인 1,234 · 차분한 1,231 · null 2,617 /
  flexibility 밀당하는 2,408 · 정석적인 2,408 · null 266 /
  texture 부드러운 1,305 · 또렷한 1,290 · null 2,487
- 연주별 키워드 개수: 0개 127 · 1개 1,288 · 2개 2,413 · 3개 1,254
- CSV 키워드 열과 공용 키워드 함수 결과 불일치 0건
- 서비스 대상(`matched_auto`) 4,120개 연주·471개 작품 모두 특징값 보유, Cold Start 현재 후보 6개와
  이전(복원 전용) 후보 6개 포함. 현재 후보 6개는 각각 키워드 3개가 생성됩니다. 이전 후보 중
  `performance_5755`, `performance_206`은 작품 중앙값에 가까워 키워드가 하나도 없습니다.

## DB 구조

`public.performance`에 `double precision` 컬럼 다섯 개를 추가합니다.

| 컬럼 | API `features` 키 |
| --- | --- |
| `featureTempo` | `tempo` |
| `featureDynamics` | `dynamics` |
| `featureRubato` | `rubato` |
| `featureArticulation` | `articulation` |
| `featurePedaling` | `pedaling` |

- `performance_feature_range_check`: 각 값은 -1 이상 1 이하 (NaN·무한대 거부)
- `performance_feature_complete_check`: 다섯 값이 모두 NULL이거나 모두 값이 있음
- 키워드는 저장하지 않고 `classicfy_backend/performance_features.py`에서 계산합니다.
- 기존 `relativeValue`, `relativeBinary`, `performanceEmbedding`은 변경하지 않습니다.

## NULL 허용 정책 (확정)

다섯 `feature*` 컬럼은 전체 적재 후에도 **NULL 허용을 유지**하며, NOT NULL을 추가하는 별도
Migration은 만들지 않습니다. 값은 `performance_feature_complete_check`에 따라 다섯 개가 모두 NULL이거나
모두 유효한 값입니다. `catalog.py`로 적재한 연주 행은 특징값 적재 전까지 NULL이며, 이때 API의
`features`/`keywords`는 `null`입니다.

## 운영 반영 순서 (각 단계 별도 승인)

> 이 순서에 따라 2026-12-06에 백업, Migration, 특징값 4,120행 적재, `584bfe8` 배포, 키워드 backfill을 수행했습니다. 단계별 결과와 검증 범위는 [`deployment-record.md`](deployment-record.md)에 있습니다. 아래는 새 환경에 반영할 때의 절차입니다.

1. 실제로 복구할 수 있는 운영 DB 및 Backend 백업.
2. Migration `20261205000000_performance_features.sql` 적용 (NULL 허용 컬럼 추가).
   새 Backend 코드는 이 컬럼을 SELECT하므로 **Migration을 코드 배포보다 먼저** 적용해야 합니다.
   기존 Backend는 이 컬럼을 읽지 않으므로 컬럼 추가와 특징값 적재에 영향을 받지 않습니다.
3. 적재 전 CSV SHA-256을 위 기준값과 대조하고 `performance_features.py` dry-run → `--check-target`.
4. `--apply`로 서비스 연주 4,120개에 특징값 적재. `--check-target`에서 `rows_with_features`가
   `performance_rows`와 같은지, 기존 데이터 보존 해시 검증이 통과했는지 확인합니다.
5. 새 Backend 코드 배포 (특징값 적재가 끝난 상태로 응답에 `features`/`keywords` 포함).
6. 기존 사용자 키워드 backfill dry-run ([`era-keyword.md`](era-keyword.md) 5절).
7. 별도 승인 후 backfill `--apply`.
8. 실제 운영 API 검증.
9. 최신 Android 실기기 설치 및 검증. Android와 Backend는 같은 점검 시간에 전환하며, 버전이
   어긋난 구간에는 신규 A/B 제출을 하지 않습니다.

## 로컬 검증 요약 (최종 데이터셋, 2026-12-05, `classicfy_test`)

- 실제 4개 카탈로그 CSV 적재(4,120행) → Migration → 최종 특징 적재: 4,120행 갱신, CSV 전용 962행 제외
- DB 값과 CSV 값 전부 일치, CSV 키워드 5,082행 모두 공용 함수 결과와 일치
- 보존 해시(`relativeValue`, `relativeBinary`, `performanceEmbedding`, 작품·시대) 적재 전후 동일
- 작품 471개 연주 목록 API 4,120개 항목과 Cold Start 후보 6개 상세 API의 `features`/`keywords`가 CSV와 일치
- 부호값 집계(`era_taste.sign_vector` → `era_keywords`) 결과가 연주 키워드와 4,120행 모두 일치

이미 다른 특징값이 적재된 DB에서는 `--apply`가 덮어쓰지 않고 중단합니다(이전 데이터셋을
적재한 환경은 컬럼을 NULL로 되돌린 뒤 적재해야 합니다). 이 로컬 검증 시점(2026-12-05)에는 운영
DB 적재 전이었고, 운영 적재는 2026-12-06에 수행했습니다([`deployment-record.md`](deployment-record.md) 4절).

## 이전 데이터셋 기준 로컬 검증 (2026-12-05, 기록용)

- 실제 4개 카탈로그 CSV 적재(4,120행) → Migration → 특징 적재: 4,120행 갱신, CSV 전용 962행 제외
- DB 값과 CSV 값 전부 일치, CSV 키워드 5,082행 모두 공용 함수 결과와 일치
- 보존 해시(`relativeValue`, `relativeBinary`, `performanceEmbedding`, 작품·시대) 적재 전후 동일
- UPDATE 이후 강제 실패 시 0행 적재 상태로 롤백
- 작품 471개 연주 목록 API 4,120개 항목의 `features`/`keywords`가 CSV와 일치
