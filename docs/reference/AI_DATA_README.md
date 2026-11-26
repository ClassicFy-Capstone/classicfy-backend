# ClassicFy AXY 최종 대표구간 임베딩 데이터셋

기본 AXY 테스트의 최종 대표구간 임베딩 5,082개다. 서버 검증 기록과 원본 벡터의 SHA-256이 일치한다. 2026-11-25 KST 기준 공개 AXY API의 10문항과 30개 구간을 대조해 영상 ID와 소수점 시작·종료 시각, 영상 길이가 일치하는 것을 확인했다. [AXY 테스트](https://zm452aphtozqsx7raavvtwc6wi.srv.us/)

## 파일

- performance.csv에는 연주별 대표구간 메타데이터, 유튜브 타임라인과 실제 AXY 거리 계산에 쓰인 64차원 벡터가 있다. performanceEmbedding은 JSON 숫자 배열이다.
- composition.csv, composer.csv, artist.csv는 performance.csv의 키로 조인한다. CSV 인코딩은 UTF-8 BOM이다.
- embeddings.npz에는 원본 float32 벡터 e, z_ae, z_style과 같은 행 순서의 문자열 ID 배열이 들어 있다. 검색과 AXY 거리에 쓰인 벡터 e는 시대 안에서만 비교한다.
- axy_cases.csv에는 공개 테스트의 10문항과 A·X·Y 순서의 performanceID가 있다. 이 키로 연주의 타임라인을 조회할 수 있다.
- manifest.json에는 원본 해시와 검증 수치가 있다.

## 앨범명

- albumName은 ATEPP-metadata-1.2.csv의 album 값을 sourcePerformanceID로 연결한 원본 앨범명이다. 2026-11-26 KST에 5,082행 모두 보강했으며 누락은 없다. 예외 ID performance_11743는 원본 02439-2에 연결한다.

## 유튜브 타임라인

clipStartSeconds와 clipEndSeconds는 유튜브 영상 기준의 정확한 소수점 구간이다. fullDurationSeconds는 같은 영상의 전체 길이다. sourceClipStartSeconds, sourceClipEndSeconds와 sourceTrackDurationSeconds는 소스 트랙 기준이다. youtubeStartURL은 초 단위로 구간 시작점으로 이동하며, youtubeEmbedURL은 정수 초 단위로 시작과 종료를 지정한다. IFrame API에서 소수점 구간을 재현하려면 youtubeVideoID와 clipStartSeconds, clipEndSeconds를 사용한다.

- matched_auto 4,120개는 자동 정렬을 통과했다. 실제 테스트에 쓰인 30개가 여기에 포함된다.
- review_required 443개는 추정 구간이다. 사용 전 검토가 필요하다.
- video_unavailable 465개와 failed 54개는 재생 시각을 비워 두었다. 상태는 원본 매칭 시점 기준이다.
- 공개 테스트와 타임라인 데이터를 대조했다. 전체 영상을 개별 재생하거나 청음 검수한 기록은 이 ZIP에 포함되지 않는다.

## ID

performanceID와 sourcePerformanceID에는 performance_, compositionID에는 composition_, artistID에는 artist_, composerID에는 composer_ 접두사를 쓴다. 연주·작품·연주자의 원본 숫자를 유지하며 선행 0은 제거했다. 대표구간은 원본 ATEPP 연주당 한 행이므로 performanceID와 sourcePerformanceID가 같다. 외부 DB에 적재할 때 이 데이터셋의 ID 열은 문자열로 사용한다.

작곡가 이름에는 원본 숫자 ID가 없어 이름순으로 1부터 이 ZIP의 ID를 부여했다. 숫자만으로 표현할 수 없는 ATEPP 키 02439-2에는 전체 ATEPP의 기존 숫자 ID와 겹치지 않는 performance_11743를 부여했다. 기존 02439는 performance_2439다. 원본에 WorkGroup 매핑이 없어 composition.csv의 groupID는 비워 두었다.

## 주제부 상대 특징 (2026-11-26 보강)

performance.csv에 relativeValue와 relativeBinary를 추가했다. 두 셀 모두 길이 5의 JSON 배열이며 순서는 [템포, 다이나믹, 루바토, 아티큘레이션, 페달링]이다. 5,082행 모두 값이 있고 결측치를 0으로 대체하지 않았다.

계산 순서는 각 연주의 선정 주제부 대표값 → 같은 compositionID 연주들의 대표값 중앙값 → 내 대표값에서 중앙값 빼기다. 해당 연주 자신을 포함하며 최종 CSV의 각 연주 행을 한 표로 센다. 작품마다 최소 3개 연주가 있다. 기존 G나 위치별 중앙값 제거 후 평균을 재사용하지 않는다. 유튜브 재생 실패 여부와 무관하게 원본 MIDI 구간을 사용한다.

| 인덱스 | 특징 대표값 | relativeValue 단위 | 양수 의미 |
| --- | --- | --- | --- |
| 0 | 유효 박의 QPM 산술평균 (120 × 2^raw_tempo) | QPM 차이 | 더 빠름 |
| 1 | 유효 박의 onset velocity 평균 × 127 | MIDI velocity 차이 | 더 강함 |
| 2 | 주제부 log2 템포에서 자체 중앙값을 뺀 절댓값의 평균 | log2 비율 단위의 변동 크기 차이 | 템포 변동이 더 큼 |
| 3 | 기존 박별 log2(실제 음 길이 / 국소 템포로 환산한 악보 음가)의 평균 | log2 비율 차이 | 상대적으로 더 길게 유지 |
| 4 | CC64 ≥ 64인 시간 비율의 실제 박 길이 가중평균 | 비율 차이 (0.10 = 10%p) | 페달을 밟고 있는 비율이 더 높음 |

중간 계산은 반올림하지 않고, 최종 차이만 소수점 둘째 자리로 사사오입(ROUND_HALF_UP)한다. relativeBinary는 저장된 차이의 부호로 -1/0/1을 넣는다. 따라서 반올림 후 0.00은 중립 0이며 음의 0은 저장하지 않는다. 배열마다 단위가 다르므로 이 5개 값을 정규화 없이 그대로 거리 계산에 사용하지 않는다.

원본 selected_segments.csv에 대응하는 stages 및 candidate_masks/local_overrides의 승인된 유효 박만 사용했다. 경계에 걸친 박·결측 박은 제외하며, 대표구간 전체가 완전히 관측됐다는 의미는 아니다. 작품별 후보 번호는 같지만 연주마다 관측 가능한 박은 다를 수 있다. 자동 구간 대응은 청음 정답으로 검증된 것이 아니다.

- 최소 사용 박 수는 2개다. 주제부 내 완전한 박 대비 사용 박 비율이 80% 미만인 연주는 239개, 50% 미만은 5개다.
- 원본 클립 전체 시간 대비 사용한 유효 박 시간 합이 50% 미만인 연주는 51개다. 별도 추가 필터 없이 계산값을 보존했으며 서비스 활용 시 확인할 수 있도록 기록했다.
- relative_feature_audit.csv: 연주별 원본 ID, 사용 캐시·구간·박 수·관측 비율, 5개 대표값, 작품별 중앙값, 반올림 전 차이.
- relative_feature_protocol.json: 계산식, 단위, 반올림·결측 규칙, 원본 캐시 해시와 전수 검증 집계.
- 재생성: 작업공간 루트에서 capstone-2026-2-classicfy/.venv/bin/python diagnostics/classicfy_relative_features/enrich.py --apply. --apply 없이 검증만 실행할 수 있다.

## 연주 시대 분류 (2026-11-26 보강)

performance.csv의 eraGroup은 compositionID로 composition.csv의 eraGroup을 연결한 값이다. 5,082행 모두 누락 없이 일치한다. baroque 558개, classical_transition 2,303개, romantic_impressionist 2,221개이며, 작품의 시대 분류를 변경하면 연주 테이블도 함께 갱신해야 한다.

## 연주자 명칭 통일 (2026-11-26)

연주자 파일은 artist.csv, 연결 컬럼은 artistID, ID 값은 artist_숫자로 통일했다. 원본 ATEPP artist_id의 숫자는 그대로 유지한다. embeddings.npz의 연주자 ID 배열도 artist_ids로 통일했으며 CSV와 행별로 일치한다. e/z_ae/z_style 벡터 및 다른 배열의 바이트는 변경하지 않았다. 이전 파일 해시는 해당 생성 시점의 기록이며, 최신 파일 해시와 변경 검증은 artist_id_migration.json에 있다.
