# BRM (Blend & Recipe Management) — 배합·레시피 관리

> 배합 실적(DHR)·레시피 관리, 점도 분석, 근태 기능을 갖춘 FastAPI 웹 애플리케이션.
> (구 IRMS. 화면 브랜드는 BRM이지만 **내부 코드 식별자는 IRMS 유지** — `window.IRMS`
>  네임스페이스, `IRMS_ENV`·`IRMS_DATA_DIR` 등 환경변수, 배치파일. 리네이밍 위험으로 보존.)
> UI·대화에서 '잉크/ink' 단어 금지(내부 컬럼 ink_name 은 잔존 허용). 재고/발주/채팅 기능은 제거됨(AI 도우미 `/api/assistant/*` 는 별도 기능으로 존재).

## Project Level
**Level: Dynamic** (FastAPI 웹서버 + SQLite + Jinja2 템플릿 + 인증/세션 + Cloudflare Tunnel)

## Quick Start

```bash
# 설치
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
pip install -r requirements-dev.txt

# 부트스트랩 + smoke 테스트
python tools/bootstrap_irms.py --run-smoke

# 실행 (개발)
uvicorn src.main:app --reload
# 브라우저: http://127.0.0.1:8000/

# 운영 PC (포트 9000, 창 하나로 서버 + 자동 업데이트)
run_auto.bat              # serve.py — 주기적 git pull 감시 후 자동 재시작

# 기타 배치 파일
run_irms.bat              # 일반 실행
run_irms_intranet.bat     # 인트라넷 실행 (reload 없음)
run_tunnel.bat            # 터널 실행 (외부 접근)
# update_and_run.bat(serve.py 도입 전 방식)·setup_server.bat(최초 설치) 는 docs/ops-infra-flows.md 의 주의를 먼저 읽는다
```

## Architecture

```
┌──────────────┐     ┌──────────────────┐     ┌──────────┐
│  Browser     │────▶│  FastAPI App     │────▶│  SQLite  │
│  (Jinja2)    │     │  src/main.py     │     │  data/   │
│              │◀────│  (routers/)      │     │          │
└──────────────┘     └──────────────────┘     └──────────┘
                            │
                     ┌──────▼──────┐
                     │  Middleware  │
                     │  - Session   │
                     │  - CSRF      │
                     │  - Rate Limit│
                     │  - Security  │
                     └─────────────┘
```

### 주요 디렉토리 구조

```
src/
├── main.py              # FastAPI 앱 팩토리 (create_app)
├── config.py            # 환경 설정 (IRMS_ENV, SESSION_SECRET 등)
├── auth.py              # 인증 (이름 기반 책임자(workers 명단) + admin/admin 폴백, 권한 2단계)
├── blend_session.py     # 배합 작업자 세션 (이름 기반)
├── attendance_auth.py   # 근태 인증 (사번+비번, 자체 세션)
├── security.py          # 보안 헬퍼 (CSRF 등)
├── limiter.py           # Rate limiter (slowapi)
├── db/                  # connection/schema/migrations/queries/seeds/audit
├── routers/
│   ├── pages.py         # 페이지 라우트 (HTML)
│   ├── api.py           # API 라우터 조립 (모든 하위 라우터 include)
│   ├── auth_routes.py / admin_routes.py     # 로그인·비번변경 · 감사로그/서명/시트백업(책임자 전용)
│   ├── blend_routes.py                      # 배합 실적·DHR·점도연계·next-lot
│   ├── blend_session_routes.py / worker_routes.py  # 작업자 세션·명단
│   ├── viscosity_routes.py                  # 점도 등록·분석·반제품 설정
│   ├── recipe_{manager,operator,import}_routes.py  # 레시피
│   ├── dashboard_routes.py                  # 대시보드
│   ├── attendance_routes.py                 # 근태 (⚠ future annotations 금지 — 상단 주석)
│   ├── public_{attendance_alert,viscosity_reminder,material_usage,recipe_usage}_routes.py
│   │                    # 내부망 공개 API (트레이 알림 + 상위 재고 대시보드용 자재 불출량)
│   ├── assistant_routes.py · settings_routes.py · item_code_routes.py · material_lot_routes.py ·
│   │   lot_history_routes.py · blend_rescale_ack_routes.py · blend_lot_audit_routes.py ·
│   │   public_rescale_alert_routes.py   # AI 도우미(무로그인 스트리밍)·설정·품목코드·자재 LOT·LOT 이력·대사
│   │                    # 등록된 라우터의 정본은 api.py 다
│   └── models.py        # Pydantic 모델   (구 계량 API 는 제거 — /weighing 페이지는 /blend 리다이렉트만 잔존)
├── services/            # blend/viscosity/attendance_excel/dhr_{excel,pdf,cache}/
│                        # signature_*/record_delete/worker/import_parser/assistant/recipe_usage 등
└── middleware/          # internal_only(내부망 제한) · security_headers · tunnel_auth(터널 경유는 책임자 로그인 요구, 기본 켜짐) · login_origin

templates/              # Jinja2 (_base_app.html 상속)
├── entry.html          # 홈 런처 (근태/반제품 제조 게이트)
├── blend.html          # 배합 실적 입력 (+blend_login.html)
├── status.html         # 배합 기록 · DHR 출력
├── viscosity.html      # 점도 등록·추세·이상 분석
├── management.html     # 레시피 관리 (+management_login.html)
├── insight.html        # 배합 분석 (자재별 사용량 + 제품별 빈도·배치 상세)
├── dashboard.html      # 운영 대시보드
├── admin_users.html    # 사용자 관리 — 이용자 명단·책임자 지정·감사로그 (책임자 전용)
├── attendance*.html    # 근태 (메인/로그인/비번변경)
└── materials · lot_history · blend_lot_audit · blend_continuous · blend_drafts · _assistant 등 (목록의 정본은 src/routers/pages.py)

static/                 # 정적 파일 (css, js, vendor) — ?v= 캐시버스팅 필수
tests/                  # pytest — 라우터·서비스 시험은 .tmp-tests/pytest-data/irms.db 파일 DB(실행마다 새로 만듦), 단위 시험 다수는 :memory: · tests/js 는 node --test
tray_client/            # ★현장 배포 단위★ 「IRMS 현장 도우미」(IRMS-Notice) — 알림+저울 통합 트레이 앱
scale_agent/            # 저울 로직 라이브러리 (현장 도우미가 임포트) — ⚠️단독 배포 금지(현장 도우미로 대체됨)
serve.py / run_auto.bat # 운영: 단일 창 서버 + 자동 git pull 업데이트 (+ 일일 백업 뒤 취소 기록 정리·근태허가원 수집, 휴무 공지,
                        #   백업 실패 시 업데이트 보류, 결과는 <IRMS_DATA_DIR>/update-status.json)
data/                   # SQLite DB (런타임, gitignore)
scripts/ tools/         # 유틸리티 · 부트스트랩/스모크
```

## Key Commands

| 작업 | 명령어 |
|------|--------|
| 서버 실행 (개발) | `uvicorn src.main:app --reload` |
| 서버 실행 (배치) | `run_irms.bat` |
| 인트라넷 실행 | `run_irms_intranet.bat` |
| 터널 실행 | `run_tunnel.bat` |
| 부트스트랩 + smoke | `python tools/bootstrap_irms.py --run-smoke` |
| 테스트 | `python -m pytest tests -v` |
| JS 테스트 · 루트 위생 검사 (CI 가 함께 돌림) | `node --test tests/js/*.test.js` · `python tools/check_repo_hygiene.py` |
| smoke (개발) | `python tools/smoke_irms.py --mode development --seed-demo-data` |
| smoke (운영) | `python tools/smoke_irms.py --mode production --session-secret '...'` |
| 배합 조회·연구 (읽기 전용) | `python tools/blend_query.py catalog` · `... summary --from 2026-07-01 --json` |

> 조회 도구는 **기본이 실시간** — 사내망 운영 서버(`IRMS_API_URL`, 기본 `http://192.168.11.194:9000`)의
> 읽기 GET 을 그대로 부른다. 준비물 없음(경로·DB 복사·venv 불필요). 출력 첫 줄이
> `[실시간]`인지 `[스냅샷]`인지 확인하고 인용한다. `sql`·`schema`·`manual`·`rescale` 은
> 서버로 답할 수 없어 스냅샷 파일(`local-data/` 또는 `backups/`)이 필요하다. `--offline`·`--db`·
> `IRMS_QUERY_OFFLINE=1` 은 서버를 아예 부르지 않는다(테스트가 이걸 쓴다).

## Coding Conventions

- **화면(템플릿·CSS·JS 문구)을 만들거나 고치기 전에 `docs/ui-standard.md` 를 먼저 읽는다.**
  색·글자·간격은 토큰만, 문구는 조사 붙여쓰기·줄표 금지·한 문장 40자 규칙을 따른다.

- **Python 3.11+** 권장
- **snake_case**: 함수, 변수, 모듈
- **PascalCase**: 클래스
- FastAPI 라우터는 `routers/`에 파일별 분리
- 서비스 로직은 `services/`, DB는 `db/`에 격리
- Jinja2 템플릿: `_base_app.html` 상속 구조
- 환경 설정: `.env` + `src/config.py` (환경변수 우선)
- `conftest.py`에서 테스트 환경변수 강제 설정 (`IRMS_ENV=test`)

## Important Notes

- **모든 레시피 값 단위**: `g` 고정
- **계량 모드**: 수동 입력 기본 + 저울 연동 옵션 (현장 도우미의 저울 토글이 로컬 127.0.0.1:8787 HTTP 로 배합 화면에 무게 전달 — 저울 코드는 scale_agent 패키지를 임포트)
- **현장 배포 단위는 tray_client(현장 도우미) 하나뿐**: 빌드는 `tray_client/build/build.bat` → `tray_client/build/Output/IRMS-Notice-Setup-{ver}.exe`. `scale_agent`는 라이브러리로만 쓰이며 **단독 설치 파일을 만들지 않는다** (2026-08-02 표류 사례: 대체 사실을 못 보고 standalone 설치 파일을 만들었다가 폐기. 현장 도우미가 부팅 시 구 IRMS-Scale 자동 실행 키를 청소하므로 standalone과 공존 불가). 저울 하드웨어 설정은 `%APPDATA%\IRMS-Scale\config.json`이 계속 소유(현장 도우미도 같은 파일 사용).
- **환경변수**: `IRMS_ENV`, `IRMS_SESSION_SECRET`, `IRMS_DATA_DIR`, `IRMS_SEED_DEMO_DATA`, `IRMS_TRAY_API_TOKEN`(운영에서는 `IRMS_REQUIRE_TRAY_API_TOKEN` 이 기본 켜짐 — 비면 기동 실패), `IRMS_TUNNEL_REQUIRE_LOGIN`, `IRMS_CANCELED_RETENTION_DAYS`, serve.py 의 `IRMS_PORT`·`IRMS_AUTO_INTERVAL`·`IRMS_AUTO_UPDATE`. 전체 목록은 `.env.example`
- **세션**: `SessionMiddleware` + CSRF 보호 (`starlette-csrf`)
- **Rate Limiting**: `slowapi` 적용
- **운영 환경**: `IRMS_ENV=production` 시 보안 강화 (HSTS, Secure 쿠키, Strict SameSite)
- **데모 데이터**: 개발 시 `IRMS_SEED_DEMO_DATA=1`로 자동 생성 (운영에서는 반드시 `0`)
- **Cloudflare Tunnel**: `cloudflared/` + `setup_tunnel.bat`으로 외부 접근 가능
- **런타임 산출물**: `tmp_*`, `data/`는 gitignore, 소스 기준 아님. 테스트·E2E·에이전트
  산출물(임시 `IRMS_DATA_DIR` 포함)은 반드시 `.tmp-tests/` 하위에 만든다. 루트에 `tmp_*`를
  새로 만들지 않는다(`tools/check_repo_hygiene.py` 가 루트 1단계 위반을 검사).
- **트레이 클라이언트**: `tray_client/`에 Windows 알림 트레이 앱 존재
- **DB 백업**: serve.py 가 매일 1회 + 업데이트 직전 자동 백업(`backups/irms_*.db`,
  SQLite 온라인 백업, 보존 `IRMS_BACKUP_KEEP_DAYS`=30일·최근 5개 항상 유지,
  `IRMS_BACKUP_MIRROR`로 2차 사본 폴더 지정 가능).
  백업은 생성 직후 자동 검증되며 실패본은 `.corrupt`로 격리됨, 상세는 `docs/ops-backup-restore.md`.
  **복구**: 서버 중지 → `python tools/restore_backup.py`(다른 파일은 `--backup`) → `run_auto.bat`.
  손으로 `.db` 만 복사하지 않는다 — `-wal`·`-shm` 이 남으면 옛 WAL 이 새 DB 위에 재생돼 데이터가 뒤섞인다
- **의존성 잠금**: 운영은 `requirements-lock.txt`(고정 버전) 우선 설치 — 무통제 업그레이드
  방지. 업그레이드 절차: 개발 PC에서 `pip install -r requirements.txt` → 전체 테스트/smoke
  통과 → `pip freeze > requirements-lock.txt` 커밋
