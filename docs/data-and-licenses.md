# 데이터 출처 및 라이선스

2026-12-08 기준으로 확인한 내용이다. 법률 검토가 아니며, 확인하지 못한 조건은 **확인 필요**로 남긴다. 이 저장소에는 프로젝트 자체의 `LICENSE`가 없다. 라이선스 부여는 팀 합의 후 정한다.

## 1. ATEPP

카탈로그의 연주·작품·연주자 식별자와 앨범명은 ATEPP에서 왔다([`reference/AI_DATA_README.md`](reference/AI_DATA_README.md), 앨범명 원본은 `ATEPP-metadata-1.2.csv`).

- 공식 저장소: <https://github.com/tangjjbetsy/ATEPP>
- 논문: Huan Zhang, Jingjing Tang, Syed Rifat Mahmud Rafee, Simon Dixon, György Fazekas, "ATEPP: A Dataset of Automatically Transcribed Expressive Piano Performance", ISMIR 2022. <https://archives.ismir.net/ismir2022/paper/000053.pdf>
- 인용할 때는 공식 저장소 README의 BibTeX(`zhang2022atepp`)를 사용한다.
- 라이선스 표기: 공식 저장소 README의 License 절에 **"CC BY 4.0"**
- 이용 안내: 같은 저장소의 [`disclaimer.md`](https://github.com/tangjjbetsy/ATEPP/blob/master/disclaimer.md)(보증 없음, 이용자 책임)

**불확실한 점**

- 별도의 `LICENSE` 파일이 없고, "CC BY 4.0"이 코드·데이터셋·메타데이터 중 어디에 적용되는지 명시되어 있지 않다.
- 데이터셋의 원천 음반·영상에 대한 권리는 위 표기로 판단할 수 없다.
- CC BY 4.0이 적용된다면 출처 표시와 변경 사실 표시가 필요하다. 이 저장소의 데이터는 원본에서 선별·가공한 것이다(ID 접두사 부여, 대표 구간 선정, 영상 매칭, 특징값·임베딩 계산).

## 2. YouTube 매칭 데이터

`data/import/performance.csv`에는 영상 ID, URL, 구간 시각, 매칭 상태가 있다. 서비스 DB에는 `matched_auto` 4,120행만 적재했다. 자동 매칭 통과이며 개별 청음 검수를 뜻하지 않는다.

- 영상과 음원의 권리는 각 권리자에게 있다. 이 저장소에는 영상·음원 파일이 없다.
- 매칭 데이터의 이용·재배포 조건: **확인 필요**
- YouTube API 서비스 약관 및 재생 정책 준수 여부(구간 재생 방식 포함): **확인 필요**
- 영상은 삭제·비공개 전환될 수 있다.

## 3. 파생 데이터

| 데이터 | 위치 | 배포 조건 |
| --- | --- | --- |
| 64차원 연주 임베딩 | `data/import/performance.csv` | **확인 필요** (팀의 AI 산출물, 원천은 ATEPP) |
| 연주 특징값 5개 | `data/import/performance_features.csv` | **확인 필요** |
| 특징 계산 protocol, AI 인수 자료 | `docs/reference/` | **확인 필요** |

모델 학습·특징 추출에 사용한 외부 모델이나 코드의 라이선스는 이 저장소에서 확인할 수 없다. [AI 저장소](https://github.com/ClassicFy-Capstone/classicfy-ai) 쪽 확인이 필요하다.

## 4. 주요 Python 라이브러리

로컬 개발 환경에 설치된 패키지 메타데이터 기준이다. 의존성은 저장소에 포함하지 않는다. 운영 서버의 설치 버전은 다를 수 있다.

| 패키지 | 확인 버전 | 라이선스 | 용도 |
| --- | --- | --- | --- |
| fastapi | 0.165.0 | MIT | API |
| starlette | 1.10.0 | BSD-3-Clause | FastAPI 의존성 |
| pydantic | 2.14.4 | MIT | 검증 |
| pydantic-settings | 2.16.3 | MIT | 설정 |
| psycopg, psycopg-binary | 3.3.9 | **LGPL-3.0-only** | PostgreSQL |
| httpx | 0.29.0 | BSD-3-Clause | Auth·AI 호출 |
| anyio | 4.16.0 | MIT | httpx·Starlette 의존성 |
| uvicorn | 0.54.0 | BSD-3-Clause | 서버 실행 |
| pytest | 9.2.0 | MIT | 테스트 |

간접 의존성 전체의 라이선스 목록은 만들지 않았다.

## 5. 공개 전에 확인할 사항

- 1~3절의 **확인 필요** 항목
- 프로젝트 `LICENSE`의 팀 합의
- `reference/AI_DATA_README.md`에 있는 AXY 테스트 링크는 인수 시점(2026-11-25 KST)의 임시 공개 터널 주소다. 이 저장소의 코드·테스트·절차는 사용하지 않는다. 현재 접속 가능 여부는 확인하지 않았으므로 의존하지 않는다. 인수 자료 원문은 보존했으며, 저장소를 공개하기 전에 AI 담당자와 제거 여부를 정한다.
