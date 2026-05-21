# doongzi-doc-worker

둥지 서비스 문서 처리 워커 모음. 백엔드(`doongzi-backend`)에서 큐로 작업을 던지면 이 repo의 워커들이 받아서 처리한다.

| 워커 | 실행 방식 | 역할 |
| :--- | :--- | :--- |
| `clause-worker` | Docker 컨테이너 (GPU) | 계약서 특약 RAG 검색 |
| `ocr-worker` | Docker 컨테이너 (GPU) | 등기부등본 PDF OCR |
| `ledger-parser-worker` | Docker 컨테이너 (CPU) | 건축물대장 PDF pdfplumber 파싱 |
| `issuance-worker` | Windows 네이티브 (uv) | 인터넷등기소·세움터 자동 발급 |

워커별 상세 사용법은 각 디렉토리 README 참고:

- [clause-worker/README.md](clause-worker/README.md)
- [ocr-worker/README.md](ocr-worker/README.md)
- [ledger-parser-worker/README.md](ledger-parser-worker/README.md)
- [issuance-worker/README.md](issuance-worker/README.md)

---

## 사전 조건

- Windows + WSL2 + Docker Desktop (또는 Linux + Docker) — clause/ocr/ledger용
- NVIDIA GPU + nvidia-container-toolkit — clause/ocr용
- Python + uv — issuance용
- Tailscale — dev/prod 환경에서 EC2 Redis/RDS 접근 시
- 각 워커 디렉토리에 `.env.local` / `.env.dev` / `.env.prod` 파일 (값은 팀 노션 참고)

---

## 환경 분리 정책

실행 환경은 `local` / `dev` / `prod` 세 가지이며, **같은 워커를 서로 다른 환경으로 동시에 띄울 수 없다.**

clause/ocr/ledger는 `up` 시점에 `scripts/env-guard.sh`가 충돌을 검사하고 거부한다:

```bash
$ docker compose ls --quiet
clause-local
$ make clause-up ENV=dev
[env-guard] 'clause' 워커가 다른 ENV로 이미 떠있습니다:
  - clause-local  (down 명령: make clause-down ENV=local)
```

전환하려면 먼저 down 후 다시 up. issuance는 foreground 실행이라 가드 미적용 — 다른 환경 창을 수동으로 닫고 재실행.

> active task가 있는 상태에서 down하면 그 task는 잠시 stale 상태로 빠지지만, 백엔드 sweeper가 heartbeat 끊긴 task를 자동 회수하므로 운영상 문제 없음.

---

## 사용법 (Makefile)

기본 환경은 `local`. 다른 환경은 `ENV=dev` 식으로 명시한다.

### Clause Worker

```bash
make clause-up              # local 환경 기동 (--build 포함)
make clause-up ENV=dev      # dev 환경 기동
make clause-down
make clause-down ENV=dev
make clause-logs            # follow logs
make clause-ps
```

> 최초 1회 또는 법령 갱신 시 데이터 적재 필요 — [clause-worker/README.md](clause-worker/README.md) 참고

### OCR Worker

```bash
make ocr-up
make ocr-up ENV=dev
make ocr-down
make ocr-logs
make ocr-ps
```

### Ledger Parser Worker

```bash
make ledger-up
make ledger-up ENV=dev
make ledger-down
make ledger-logs
make ledger-ps
```

### Issuance Worker (Windows 네이티브)

```bash
make issuance-install       # uv sync (최초 1회 또는 의존성 변경 시)
make issuance-run           # local 환경 foreground 실행
make issuance-run ENV=dev
make issuance-clean         # Chrome 비정상 종료 시 남은 잠금 파일 정리
```

종료는 Ctrl+C 후 창에서 엔터 (`start.bat` 내부 `pause` 때문).

### 일괄 제어

```bash
make up-all                 # clause + ocr + ledger 같은 환경으로 일괄 기동
make up-all ENV=dev
make down-all
make down-all ENV=dev
make ps-all
```

issuance는 foreground 실행이라 일괄 제어에서 제외 — 별도 창에서 수동 실행.

---

## 환경 전환

```bash
make down-all ENV=local
make up-all ENV=dev
```

---

## 디렉토리 구조

```
doongzi-doc-worker/
├── Makefile                # 최상위 dispatch
├── clause-worker/          # GPU + Docker (RAG)
├── ocr-worker/             # GPU + Docker (OCR)
├── ledger-parser-worker/   # CPU + Docker (건축물대장 pdfplumber 파싱)
├── issuance-worker/        # Windows 네이티브 (정부24)
├── scripts/
│   └── env-guard.sh        # clause/ocr/ledger 환경 충돌 가드
└── references/             # 운영 참고 자료
```
