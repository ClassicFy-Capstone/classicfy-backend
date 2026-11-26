# ClassicFy Backend & Database

ClassicFy의 Supabase PostgreSQL 데이터베이스와 향후 AWS에서 실행할 FastAPI 백엔드를 관리하는 저장소입니다. 추천 정책은 백엔드에서 관리합니다. Android 앱(Kotlin + Jetpack Compose)과 AI 모델 개발 저장소는 이 저장소의 범위에 포함되지 않습니다.

## 현재 확정된 범위

- 데이터베이스: Supabase PostgreSQL Pro. `pgvector` 0.8.2는 `extensions` 스키마에서 활성화되어 있습니다.
- 음악 원천 데이터: 작품 479개, 원본 Performance 5,082개. 서비스 DB에는 YouTube 매칭이 정상인 Performance만 적재할 예정입니다.
- 현재 ERD의 테이블: `composer`, `artist`, `composition`, `performance`, `user_profile`, `user_like`, `user_era_embedding`, `user_explored_work` (8개).
- AI Embedding: 시대별 64차원. 저장 방식과 컬럼 정의는 ERD 및 AI 자료 확인 후 결정합니다.
- 이번 범위에서 A/B 원본 선택 이력, 추천 결과 이력, 만족·불만족, Re-ranking, 앱 내부 Evaluation 테이블은 만들지 않습니다.

## 디렉터리 구조

```text
.
├── AGENTS.md                    # 개발 규칙과 안전 수칙
├── README.md                    # 프로젝트 개요와 구조
├── docs/
│   └── db-setup-plan.md         # 테이블 생성·CSV 적재의 단계별 계획
├── supabase/
│   └── migrations/              # 승인된 ERD를 바탕으로 작성할 SQL 마이그레이션
├── scripts/
│   ├── load/                    # CSV 전처리·적재 스크립트
│   └── validate/                # 데이터와 적재 결과 검증 코드
├── src/
│   └── classicfy_backend/       # 향후 FastAPI 애플리케이션
├── tests/                       # 적재·검증·API 테스트
└── data/
    ├── raw/                     # 원본 입력 자료, 기본적으로 Git 제외
    └── staging/                 # 전처리 중간 산출물, Git 제외
```

현재는 각 코드 디렉터리만 마련했습니다. SQL 마이그레이션, 적재 스크립트, FastAPI 구현은 아직 없습니다. `data/raw/`와 `data/staging/`은 로컬 작업용이며 입력 자료와 생성 산출물은 기본적으로 Git에 포함하지 않습니다.

## 시작 전 필요한 자료

실제 ERD(각 테이블의 컬럼, 자료형, 키, 관계, 제약 조건 포함), 음악·아티스트·작곡가 데이터 파일 및 필드 설명, YouTube 매칭 판정 자료, 시대별 Embedding 파일과 작품·사용자 연결 기준이 필요합니다. 현재 저장소에는 이 자료가 없습니다. 자료를 검토하기 전에는 테이블 컬럼이나 자료형을 확정하지 않습니다.

테이블 생성 및 CSV 적재 순서는 [DB 설정 계획](docs/db-setup-plan.md)에 정리했습니다. 이 저장소의 변경 작업에는 [AGENTS.md](AGENTS.md)를 적용합니다.
