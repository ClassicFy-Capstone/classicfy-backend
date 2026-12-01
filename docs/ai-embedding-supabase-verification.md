# AI 사용자 Embedding 연동 — 실제 Supabase + Mock AI 통합 검증 (STEP 4-A)

Backend 4단계 구현(`docs/ai-embedding-integration.md`)을 **실제 Supabase DB와 로컬 Mock AI 서버**로 검증한 결과다. 사용자가 PowerShell에서 Precheck와 통합 검증 스크립트를 직접 실행했고, 이 문서는 전달받은 실행 결과를 기록한다(문서 작성 과정에서 Supabase에 추가 접속하거나 테스트를 재실행하지 않았다). 인증 정보, Access Token, DB URL, 비밀번호, 계정 UUID·이메일, 전체 Embedding 배열은 기록하지 않는다. 계정은 A/B 별칭만 사용한다.

**범위 한계(요약)**: 실제 AI 서버와의 연동은 검증하지 않았다. Mock AI의 벡터는 연동 흐름을 확인하기 위한 테스트 값이며 모델의 계산 정확도나 추천 품질을 입증하지 않는다.

## 1. 검증 대상 및 환경

| 항목 | 내용 |
|---|---|
| DB | 실제 ClassicFy Supabase PostgreSQL 17.12, pgvector 0.8.2 |
| DB 접속 역할 | `postgres` (제한된 운영용 DB 역할이 아님) |
| 인증 | 실제 Supabase Auth Access Token, STEP 3에서 사용한 테스트 계정 A/B |
| Backend | 기존 4단계 구현 그대로(코드 변경 없음), 로컬 loopback에서 실행 |
| AI 서버 | **로컬 loopback Mock** (실제 AI 서버 미접속). 정규화된 one-hot 테스트 벡터 반환, 응답 지연·HTTP 500 주입 지원, 요청 횟수·내용 기록, 요청의 64차원·L2 norm 검증 |
| 테스트 전용 설정 | Debounce **6초**, 재시도 대기 **1초·2초**, 최대 재시도 2회. 운영 기본값(Debounce 2초, 재시도 2초·5초)은 변경하지 않음 |
| 실행 방식 | 검증 스크립트는 저장소 밖 임시 위치에서 관리(저장소에 포함하지 않음). DB 연결은 읽기 전용이며 모든 변경은 실제 Likes API를 통해 수행 |

## 2. 사전 점검(Precheck, 읽기 전용) 결과

| 항목 | 결과 |
|---|---|
| 카탈로그 | Composition 479개, Performance 4,120개 (기대값과 일치) |
| 사용자 프로필 | 2개 (테스트 계정 A/B) |
| 초기 `user_era_embedding` | 0행 |
| DB 역할 권한 | `user_era_embedding` SELECT·INSERT·UPDATE·DELETE, `user_profile` UPDATE, `user_like` INSERT·DELETE 모두 확보 |
| RLS | `user_profile`, `user_like`, `user_era_embedding` 모두 활성화. 기존 authenticated SELECT 정책 확인 |
| 바로크 Performance | 446개 — NULL Embedding 0, 차원·정규화 오류 0, 작품·연주 시대 불일치 0 |
| 계정 | A/B 모두 익명 아님, 초기 상태 `isEraColdStart=[0,0,0]`, `eraKeyword` NULL, 좋아요·Embedding·탐색 기록 0 |
| 초기 requestVersion | 계정 A: 10, 계정 B: 2 |

검증에 사용한 Performance (모두 `baroque`, 64차원, L2 norm 1.000000, 서로 다른 작품):

| Performance | Composition |
|---|---|
| performance_10571 | composition_1520 |
| performance_10585 | composition_1522 |
| performance_10590 | composition_1524 |
| performance_10592 | composition_1525 |

## 3. 시나리오별 결과

**총 41개 확인 항목 모두 통과, 실패 0.** Mock AI 총 요청 횟수는 **8회**였다.

| 시나리오 | 항목 | 성공 기준과 실제 결과 |
|---|---|---|
| A. 정상 연동 | 9/9 | 좋아요 PUT 201·`changed=true`. requestVersion 10 → 11. Debounce 후 AI 요청 1회, Snapshot(Version·좋아요·A/B 없음·요청 필드)이 DB와 일치. 실제 Supabase에 `user_era_embedding` 행 생성, 저장 벡터가 Mock 응답과 일치, `abInitialEmbedding` NULL 유지, `updatedAt` 설정, AI 저장으로 requestVersion 증가 없음, 해당 시대(baroque)만 저장 |
| B. 중복 PUT | 3/3 | 기존 정책대로 HTTP 200·`changed=false`, requestVersion 변화 없음, 추가 AI 요청 0회 |
| C. Debounce | 10/10 | 실제 변경 4건(등록 2, 취소 1, 재등록 1) 모두 성공. 요청 간격 0.78·0.90·0.88·0.90초(Debounce 6초 미만으로 하나의 구간 확인). requestVersion 11 → 15. AI 요청 **1회**, 최종 Snapshot·Version 일치, 재등록한 좋아요의 최신 `createdAt` 전달, 최종 Mock 벡터 저장 |
| D. 오래된 응답·마지막 좋아요 삭제 | 8/8 | AI 응답을 15초 지연시킨 뒤 요청 실행 중 A/B 미완료 시대의 마지막 좋아요 삭제. 해당 Embedding 행 즉시 삭제, Version +1 확인. 지연된 이전 응답이 도착해도 행이 재생성되지 않음, Version 변화 없음, 최신 Snapshot이 비어 있어 추가 AI 호출 생략(해당 시나리오 AI 요청은 진행 중이던 1회뿐) |
| E. AI 장애·복구 | 8/8 | 정상 Embedding 생성 후 Mock이 HTTP 500 반환. 좋아요 변경은 정상 저장, 최초 1회 + 재시도 2회(총 3회) 후 종료, 재시도는 같은 최신 Snapshot 사용, 기존 Embedding 보존, 좋아요·Version 정상. 장애 해제 후 새 실제 변경이 들어오자 정상 계산 재개(복구 후 AI 요청 1회) |
| F. 사용자 격리 | 3/3 | 계정 B의 상태(Version 포함) 변화 없음, 모든 AI 요청이 계정 A 대상, 모든 Mock 요청이 API 계약(64차원·정규화) 충족 |

**Debounce 절감 해석**: 즉시 호출 방식이라면 4번 호출했을 구간에서 실제 AI 호출은 1회였다(이 시나리오 한정 75% 감소). 테스트 전용 Debounce 6초 기준의 단일 시나리오 결과이며 운영 기본값 2초의 실측이나 운영 전체의 평균 절감률이 아니다.

## 4. 테스트 데이터 정리 결과

정리는 Backend Likes API로 이번 검증에서 만든 좋아요만 제거했다(마지막 좋아요 삭제 시 기존 정책에 따라 A/B 미완료 시대의 Embedding 행도 삭제). 정리 전 진행 중인 요청·재시도가 끝나기를 기다렸다. 다른 사용자 데이터와 카탈로그는 변경하지 않았다.

| 계정 | requestVersion (초기 → 최종) | likes | embeddings | isEraColdStart | eraKeyword | 탐색 기록 | 결과 |
|---|---|---|---|---|---|---|---|
| A | 10 → **24** | 0 | 0 | `[0,0,0]` | NULL | 0 | Version을 제외한 초기 상태 복원 |
| B | 2 → **2** | 0 | 0 | `[0,0,0]` | NULL | 0 | Version 포함 초기 상태 유지 |

requestVersion은 변경 이력을 보존하기 위해 강제로 되돌리지 않았다(A의 증가분 14는 실제 좋아요 변경 횟수와 같다). 추가 정리 작업은 필요하지 않다.

## 5. 미검증 사항 및 한계

- 실제 Supabase + **Mock AI** 검증이며 **실제 AI 서버 연동은 미검증**이다. 실제 AI 서버의 응답 시간, 인증·TLS 방식, 실제 응답 형식은 확인하지 않았다.
- Mock 벡터는 연동 확인용 테스트 값이다. 작품별 평균, 감쇠 가중평균, A/B 혼합 등 **모델 계산 정확도와 추천 품질은 입증하지 않았다.**
- 실제 환경에서 검증한 시대는 **바로크 한 개**다. 세 시대 전체와 시대 간 혼합 입력은 격리 PostgreSQL 자동화 테스트(381개)에 의존한다.
- **A/B 완료 시대**의 초기 Embedding 전달·보존 정책은 실제 DB에 인위적 초기값을 만들지 않았으므로 격리 PostgreSQL 테스트 결과에 의존한다.
- Debounce 6초, 재시도 대기 1초·2초는 **테스트 전용 설정**이다. 운영 기본값(2초, 2초·5초, 연결 3초·읽기 15초 Timeout)에서의 동작은 실측하지 않았다. 운영 기본 설정은 변경하지 않았다.
- DB 접속 역할 `postgres`의 동작을 검증한 것이며 별도의 **제한된 운영 DB 역할**(RLS 우회 여부·세부 권한)은 검증하지 않았다.
- 서버 재시작 시 메모리 작업 큐 유실, 단일 Worker 전제, `ensure_current()`를 호출하는 Router 부재 등 `docs/ai-embedding-integration.md` 5절의 한계는 그대로 유지된다. 이번 검증은 서버 재시작 복구를 다루지 않았다.
- 실제 Supabase에서의 대규모 동시성·장애 주입(DB 저장 중 오류 등)은 수행하지 않았으며 해당 근거는 격리 PostgreSQL 테스트다.

## 6. STEP 4-B(실제 AI 서버 연동)에서 필요한 최소 검증

동일 시나리오 전체를 반복하지 않고 실제 서버에서만 확인할 수 있는 항목에 집중한다.

1. **API 계약**: 실제 요청이 200으로 처리되는지, 응답이 `schemas/ai.py` 검증(UUID·Version·시대 합집합·64차원·L2 norm 0.001·`computedAt` UTC·`likeCount`/`workCount`/`abWeight`)을 통과하는지.
2. **인증·네트워크**: AI 서버의 인증/TLS 요구 여부(현재 요청에 인증 헤더 없음), 접속 주소와 방화벽.
3. **계산 결과**: 좋아요 1건·여러 작품·같은 작품 복수 연주에서 `likeCount`/`workCount`/`abWeight` 규칙과 저장된 벡터의 정상성(NaN·영벡터 없음). 가능하면 A/B 완료 시대 입력 1건(A/B 완료 사용자 데이터가 준비될 때).
4. **응답 시간**: 실제 지연 시간이 읽기 Timeout 15초와 Debounce 2초 기본값에 적합한지, 필요 시 설정 조정.
5. **운영 기본 설정 스모크**: 기본 Debounce·재시도 값으로 좋아요 1건의 종단간 저장 1회와 실제 장애(미접속) 시 기존 Embedding 보존.
6. **DB 역할**: 실제 배포에 사용할 제한된 DB 역할이 정해지면 `user_era_embedding` 쓰기와 프로필 잠금 권한을 확인.
