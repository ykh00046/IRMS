# BRM (배합·레시피 관리)

원료생산팀의 배합 실적과 레시피를 기록·관리하는 사내 웹 프로그램입니다.
화면 이름은 BRM이고, 코드와 환경변수 이름은 옛 이름 IRMS를 그대로 씁니다.

## 하는 일

- **배합**: 레시피대로 계량하고 자재 LOT과 함께 저장합니다. 여러 로트를 이어서 재는 다중 계량과 시험 배합도 있습니다.
- **배합 기록**: 저장된 기록을 찾아 배합일지(DHR)를 Excel·PDF로 냅니다.
- **점도**: 반제품 점도를 등록하고 추세와 이상을 봅니다.
- **레시피·자재**: 레시피 버전, 반응기별 지정, 품목코드, ERP 자재 LOT을 관리합니다.
- **분석**: 배합 분석, LOT 이력, LOT 대사를 봅니다.
- **근태**: 근태 조회와 근태허가원 대조를 합니다.

저울은 현장 PC의 「IRMS 현장 도우미」(`tray_client/`)가 배합 화면에 연결합니다.
도우미는 근태·점도·증량 알림도 띄웁니다.
재고 대시보드(Dashboard-Raw_material)가 이 서버에서 자재 사용량을 읽어 갑니다.

모든 레시피 값의 단위는 `g`입니다.

## 개발 PC에서 실행

```bat
python tools\bootstrap_irms.py --run-smoke
run_irms.bat
```

브라우저에서 `http://127.0.0.1:8000/`을 엽니다.

시험은 아래와 같이 돌립니다.

```bat
.venv\Scripts\python -m pytest tests
node --test tests/js/*.test.js
```

pytest를 같은 폴더에서 동시에 두 번 돌리면 시험 DB가 겹쳐 가짜 실패가 납니다.

## 운영 PC

- `run_auto.bat` 하나로 서버(포트 9000)를 켭니다. `main`에 푸시한 내용은 약 10분 안에 자동으로 적용됩니다.
- DB는 매일, 그리고 업데이트 직전에 자동 백업됩니다.
- 운영 기동은 `docs/ops-infra-flows.md`, 백업과 복구는 `docs/ops-backup-restore.md`를 봅니다.

환경변수는 `.env.example`에 모두 있습니다. 운영에서는 `IRMS_ENV=production`과 `IRMS_SESSION_SECRET`이 필요합니다.

## 문서

- `CLAUDE.md`: 구조, 명령, 개발 규칙
- `docs/_INDEX.md`: 현재 문서 목차
- `docs/ui-standard.md`: 화면을 고치기 전에 읽는 기준
- `docs/archive/`: 끝난 계획서와 보고서. 지금 동작의 근거로 쓰지 않습니다.
