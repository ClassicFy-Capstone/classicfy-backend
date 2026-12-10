# 최신 자동화 테스트 결과

## 요약

| 실행 | Passed | Failed | Skipped | Warning |
| --- | ---: | ---: | ---: | ---: |
| 전체 (격리 PostgreSQL 포함) | **851** | **0** | **0** | **1** |
| DB 설정 없음 (비교용) | 586 | 0 | 265 | 1 |

- 격리 PostgreSQL이 필요한 테스트는 265개이고, 나머지 586개는 DB 없이 실행된다.
- 경고 1개는 `StarletteDeprecationWarning`(`starlette.testclient`의 `httpx` 사용 중단 예고)이다.
- DB 없는 실행의 skip 사유는 `CLASSICFY_TEST_DATABASE_URL` 미설정이다.

## 기준과 환경

| 항목 | 값 |
| --- | --- |
| 검증 기준 Commit | `d0222010cc00e149e98cb2eaa37b4730f7120c1c` (`main`, 파일 트리는 배포본 `584bfe8`과 동일) |
| 실행 날짜 | 2026-12-08 (KST), 전체 실행 03:05:04~03:13:52 (521.23초) |
| OS | Windows 11, 로컬 PC |
| Python | 3.12.10 |
| 주요 패키지 | pytest 9.2.0, fastapi 0.165.0, pydantic 2.14.4, psycopg 3.3.9, httpx 0.29.0 |
| PostgreSQL / pgvector | 16.16 / 0.8.7 |
| DB | `pgvector/pgvector:0.8.7-pg16-trixie`로 새로 만든 폐기용 컨테이너. 루프백 전용, 빈 `classicfy_test`. 실행 후 삭제 |
| 외부 연결 | 운영 접속 변수(`CLASSICFY_DATABASE_URL`, Supabase, AI 서버) 미설정. Auth와 AI는 `httpx.MockTransport` 등 Mock |

실행 중에 문서 파일을 수정했다. 코드, 테스트, Migration, 데이터는 기준 Commit과 같다.

## 실행 명령

전체 실행(Git Bash):

```bash
CLASSICFY_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:55433/classicfy_test ./.venv/Scripts/python.exe -m pytest -q -rs -p no:randomly
```

DB 없는 실행은 `CLASSICFY_TEST_DATABASE_URL`을 비우고 `python -m pytest -q -rs`를 실행했다. 재현 절차는 [README](../README.md)의 "테스트"를 따른다.

## 확인한 범위

- API 요청·응답 계약, 인증 처리(Mock Auth), 입력 검증
- 격리 PostgreSQL에서의 SQL, 트랜잭션, 동시성, RLS·GRANT(로컬 Auth 대역)
- 좋아요와 `requestVersion`, Cold Start, 추천 순위, 특징값, `eraKeyword`
- AI 계약 검증, Scheduler debounce·재시도 (Mock AI)

## 확인하지 못한 범위

- **PostgreSQL 17**과 pgvector 0.8.2(운영 버전)에서의 실행. 로컬에 있던 16 이미지를 사용했다.
- Linux에서의 실행, 운영 서버에 설치된 패키지 버전 조합
- 실제 Supabase Auth·DB, 실제 AI 서버, 네트워크·HTTPS 구성
- 부하·성능, 장시간 안정성
- Android 앱 동작
- 사용자 대상 추천 품질 Evaluation (자동화 테스트와 별개이며 실시하지 않음)

이전 단계의 수치(234, 385, 609, 744 등)는 각 검증 문서에 당시 기록으로 남아 있다.
