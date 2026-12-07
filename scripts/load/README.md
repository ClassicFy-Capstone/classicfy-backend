# AI 카탈로그 적재

이 스크립트는 `data/import/`의 네 CSV 전체를 먼저 검사합니다. 기본 실행은 DB에
접속하지 않는 dry-run입니다.

```bash
python scripts/load/catalog.py
```

검증이 끝나고 별도로 실제 적재가 승인된 경우에만 PostgreSQL 접속 문자열을 서버
환경 변수 `CLASSICFY_DATABASE_URL`에 설정하고 다음을 실행합니다. 접속 문자열이나
비밀번호를 저장소, 명령행 인수, 로그에 기록하지 마세요. Supabase의 클라이언트용
`service_role` JWT 키는 PostgreSQL 접속 문자열이 아닙니다. DB에 직접 적재할 수
있고 RLS로 카탈로그 행이 숨겨지지 않는 서버 측 역할의 접속 정보를 사용해야
합니다. 스크립트는 `row_security=off`로 기존 행 확인이 제한되는 연결을 거부합니다.

```bash
python -m pip install -r scripts/load/requirements.txt
python scripts/load/catalog.py --check-target
python scripts/load/catalog.py --apply
```

`--check-target`는 읽기 전용 트랜잭션에서 접속 호스트·포트, DB 이름·역할,
`extensions.vector` 타입과 네 `public` 카탈로그 테이블의 컬럼·행 수를 보여줍니다.
컬럼 목록이 초기 스키마와 다르면 중단합니다.
출력을 검토하고 네 테이블이 모두 0건인 경우에만 별도로 `--apply`를 실행하세요.
이 명령도 실제 DB에 접속하므로 명시적 운영 승인 이후에만 실행합니다.

`--apply`는 검증 후 한 트랜잭션에서 composer → artist → composition →
performance 순으로 INSERT합니다. 네 카탈로그 테이블 중 하나라도 기존 행이 있으면
쓰기 전에 중단합니다. UPSERT, UPDATE, DELETE를 사용하지 않습니다. 이후 제약조건
오류나 건수 불일치가 나면 트랜잭션 전체가 롤백됩니다. 사용자 테이블에는 접근하지
않습니다.

원본 5,082개 Performance 중 `youtubeMatchStatus=matched_auto`인 4,120개만
적재합니다. CSV의 `groupID`와 원본 트랙·영상 URL·매칭 상태·검토 메타데이터는
현재 DB 컬럼이 아니므로 제외합니다. `performanceEmbedding`은 64개 숫자의
pgvector 입력 문자열로, 상대 특징 두 배열은 PostgreSQL 배열로 변환합니다.
`clipStartSeconds`·`clipEndSeconds`는 `numeric(12,4)` 범위와 소수 자릿수를
검사한 Decimal 값으로 전달합니다.

적재 완료 후 읽기 전용 점검문은
`scripts/validate/catalog_post_load.sql`에 있습니다. DB에는
`youtubeMatchStatus`를 저장하지 않으므로, 필터의 근거는 dry-run 보고서와 원본
CSV의 SHA-256으로 보존해야 합니다.

## 연주 특징값 적재 (`performance_features.py`)

최종 특징 CSV(`axy_clip_relative_features_final.zip`의 `g_features_clip_relative.csv`)를 `data/import/performance_features.csv`로
그대로 복사해 사용합니다. 기준 SHA-256과 전체 절차는
[`docs/performance-features.md`](../../docs/performance-features.md)에 있습니다.

```bash
python scripts/load/performance_features.py                 # dry-run: DB 접속 없음
python scripts/load/performance_features.py --check-target  # 읽기 전용
python scripts/load/performance_features.py --apply         # 별도 운영 승인 후에만
```

dry-run은 5,082행, 중복 없는 ID, `performance.csv`와 같은 ID 집합·작품·시대,
다섯 특징값(컬럼 이름 기준 매핑)의 유한성과 [-1, 1] 범위, CSV 키워드 세 컬럼이
공용 키워드 함수 결과와 같은지를 검사합니다. `--apply`는 한 트랜잭션에서 DB의
모든 연주 행(현재 4,120개)이 CSV에 있고 작품·시대가 같은지 확인한 뒤 다섯
`feature*` 컬럼만 UPDATE합니다. 이미 다른 값이 들어 있으면 덮어쓰지 않고 중단하며,
적재 건수·읽어 들인 값·`relativeValue`/`relativeBinary`/`performanceEmbedding`
보존 해시 중 하나라도 어긋나면 전체를 롤백합니다. 같은 파일을 다시 적용하면 값이
바뀌지 않습니다. CSV에만 있는 962개(DB에 없는 연주)는 건너뜁니다.

`feature*` 컬럼 추가 이후 `catalog.py --check-target`은 이 다섯 컬럼을 추가로
허용합니다.
