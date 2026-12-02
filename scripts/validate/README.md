# 검증 도구 (`scripts/validate/`)

## `catalog_post_load.sql`

카탈로그 적재 직후 건수·참조·시대 일치를 확인하는 SQL입니다. 적재 문서([`scripts/load/README.md`](../load/README.md))를 참고하세요.

## `verify_catalog_readonly.py` — 카탈로그·연주 임베딩 읽기 전용 검증

**목적.** 서비스 카탈로그와 `performance.performanceEmbedding`이 추천 API의 계약을 만족하는지 확인하고, Backend의 Python 코사인 순위(`classicfy_backend.services.ranking`)가 pgvector의 계산과 같은 결과를 내는지 대표 작품에서 교차 검증합니다. 검사 항목: 작품·연주 건수, 작품당 연주 수 분포, 연주와 작품의 시대 일치, 재생 메타데이터(영상 ID, 클립 시작·끝, 전체 길이, 연주자명) 누락·순서 오류, 임베딩 유효성(NULL, 영벡터, 차원, 유한 값, L2 노름 허용 오차), 순위 가능 후보 수, Python 대 pgvector 점수 오차(허용 1e-5)와 순위 일치(전체 역전 쌍 검사, 근접 동점 기준 1e-6), 소표본 소요 시간.

**하지 않는 일.** 사용자 취향이나 추천 품질(만족도, NDCG 등)을 평가하지 않습니다. 추천 HTTP API의 성능 측정 도구도 아닙니다(인증, 네트워크, 동시 요청, AI 계산 시간은 측정하지 않으며, 출력의 시간은 이 도구 안의 SQL 조회와 순위 계산 시간입니다). AI 서버와 추천 API를 호출하지 않습니다.

**필요 환경.** 저장소의 Python 가상환경(패키지 `classicfy_backend` 설치됨, 새 패키지 불필요)과 서버 측 환경 변수 `CLASSICFY_DATABASE_URL`. 승인된 DB에서만 실행하세요. 접속 문자열은 출력하지 않으며 저장소·로그·문서에 남기지 마세요.

**안전 조건.**
- 모든 문장이 `read_connection`의 `READ ONLY`, `REPEATABLE READ` 트랜잭션 하나에서 실행됩니다. 시작 시 두 설정을 확인하고 하나라도 다르면 종료 코드 2로 중단합니다. 종료 직전에 읽기 전용 상태를 다시 확인합니다. 연결 제한 5초, 문장 제한 60초입니다.
- 모든 문장 텍스트가 `SELECT`, `WITH`, `SHOW`로 시작하는지 전송 전에 검사하며 아니면 거부합니다.
- 조회 대상은 `public.composition`, `public.performance`, `public.artist`, `public.composer`와 pgvector 확장 메타데이터뿐입니다. 사용자 테이블(`user_profile`, `user_like`, `user_era_embedding`, `user_explored_work`)은 조회하지 않습니다. 실제 사용자 ID, 임베딩 배열, 접속 문자열은 출력하지 않습니다.

**실행 (Windows PowerShell).** 저장소 루트에서 실행합니다. 접속 문자열은 화면에 보이지 않게 입력합니다.

```powershell
cd C:\Users\krghu\Projects\classicfy-backend
$s = Read-Host "CLASSICFY_DATABASE_URL" -AsSecureString
$env:CLASSICFY_DATABASE_URL = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s))
.\.venv\Scripts\python.exe scripts\validate\verify_catalog_readonly.py --expected-compositions 479 --expected-performances 4120 | Tee-Object $env:TEMP\verify_result.txt
"exit=$LASTEXITCODE"
Remove-Item Env:CLASSICFY_DATABASE_URL
Remove-Item $env:TEMP\verify_result.txt   # 확인 후 삭제. 결과 파일을 저장소에 넣지 마세요.
```

**기대 수량 인자.** `--expected-compositions N`, `--expected-performances N`은 선택입니다. 지정하면 실제 수량과 비교해 다르면 `PROBLEMS`에 추가하고 종료 코드 1이 됩니다. 지정하지 않으면 실제 수량만 출력하고 비교하지 않습니다(예전에 쓰던 고정값과 다르다는 이유만으로 문제로 보지 않습니다). 음수나 정수가 아닌 값은 DB 접속 전에 거부합니다(종료 코드 2). `--help`로 도움말을 볼 수 있습니다.

**종료 코드.**

| 코드 | 의미 |
|---|---|
| 0 | 검증을 끝냈고 `PROBLEMS`가 없음 |
| 1 | 검증은 끝났지만 `PROBLEMS`가 있어 검토 필요. 건수 불일치, 임베딩·시대·메타데이터 이상, 교차 검증 누락·불일치 등. Backend 기능 실패를 뜻하는 것은 아님 |
| 2 | 연결 실패, 안전 조건 위반(읽기 전용·격리 수준·pgvector 확인 실패), 잘못된 인자, 실행 중 오류 |

**검증 이력.** 이 도구의 이전 실행 버전을 2026-12-02 실제 Supabase 카탈로그에 사용했고 종료 코드 0, `PROBLEMS: none`이었습니다(결과: [`docs/recommendations-verification.md`](../../docs/recommendations-verification.md) 4절). 그 버전은 기대 수량을 코드에 고정(479/4,120)해 두었습니다. 저장소에 보존한 이 버전은 기대 수량을 인자로 받도록 바꾼 것이며, 이 변경을 포함한 전체가 실제 DB에서 다시 실행된 것은 아닙니다.
