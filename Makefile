# [가짜 타겟 선언]
# 폴더에 동명의 파일이 생겨도 명령어(make clause-up)가 실행되도록 보장
.PHONY: help \
        clause-up clause-down clause-logs clause-ps \
        ocr-up ocr-down ocr-logs ocr-ps \
        ledger-up ledger-down ledger-logs ledger-ps \
        issuance-run issuance-install issuance-clean \
        up-all down-all ps-all

# ※ clause / ocr / ledger 워커는 각 서브디렉터리 Makefile로 dispatch하고,
#   issuance 워커는 인터넷등기소·세움터 브라우저 자동화 때문에 Windows 네이티브로 foreground 실행한다.
#
# ※ 실행 환경은 local / dev / prod 세 가지이며 섞어 돌릴 수 없다.
#   clause / ocr / ledger는 up 시 같은 워커가 다른 env로 떠있으면 guard 스크립트가 명령 자체를 거부한다.
#   다른 env로 전환하려면 그 env를 먼저 수동 down 후 up. (진행 중 task 회수는 sweeper + heartbeat가 처리)
#   issuance는 foreground 실행이라 guard 미적용. 수동 종료 후 재실행

# 실행 환경 (local|dev|prod)
ENV ?= local

help:
	@echo "Usage: make <target> [ENV=local|dev|prod]"
	@echo ""
	@echo "Container workers:"
	@echo "  clause-up     clause-down     clause-logs     clause-ps"
	@echo "  ocr-up        ocr-down        ocr-logs        ocr-ps"
	@echo "  ledger-up     ledger-down     ledger-logs     ledger-ps"
	@echo ""
	@echo "Windows native worker:"
	@echo "  issuance-install    issuance-run    issuance-clean"
	@echo ""
	@echo "Bulk controls (issuance excluded):"
	@echo "  up-all        down-all        ps-all"

# ---------------------------------------------
# 1. Clause Worker (컨테이너, GPU)
# ---------------------------------------------
clause-up:
	$(MAKE) -C clause-worker up ENV=$(ENV)

clause-down:
	$(MAKE) -C clause-worker down ENV=$(ENV)

clause-logs:
	$(MAKE) -C clause-worker logs ENV=$(ENV)

clause-ps:
	$(MAKE) -C clause-worker ps ENV=$(ENV)

# ---------------------------------------------
# 2. OCR Worker (컨테이너, GPU)
# ---------------------------------------------
ocr-up:
	$(MAKE) -C ocr-worker up ENV=$(ENV)

ocr-down:
	$(MAKE) -C ocr-worker down ENV=$(ENV)

ocr-logs:
	$(MAKE) -C ocr-worker logs ENV=$(ENV)

ocr-ps:
	$(MAKE) -C ocr-worker ps ENV=$(ENV)

# ---------------------------------------------
# 3. Ledger Parser Worker (컨테이너, CPU)
# ---------------------------------------------
ledger-up:
	$(MAKE) -C ledger-parser-worker up ENV=$(ENV)

ledger-down:
	$(MAKE) -C ledger-parser-worker down ENV=$(ENV)

ledger-logs:
	$(MAKE) -C ledger-parser-worker logs ENV=$(ENV)

ledger-ps:
	$(MAKE) -C ledger-parser-worker ps ENV=$(ENV)

# ---------------------------------------------
# 4. Issuance Worker (Windows 네이티브, 정부24 자동화)
# ---------------------------------------------
# start.bat이 foreground + pause로 끝나므로 포그라운드 실행 한정
# 종료는 Ctrl+C 또는 창 닫기로 수행
issuance-run:
	$(MAKE) -C issuance-worker run ENV=$(ENV)

issuance-install:
	$(MAKE) -C issuance-worker install

# crashed chrome profile 잔여물 정리
issuance-clean:
	$(MAKE) -C issuance-worker clean

# ---------------------------------------------
# 5. 전체 워커 일괄 제어 (issuance는 수동 실행 필요)
# ---------------------------------------------
# clause의 db-init → clause-worker 순으로 올라간 뒤 ocr/ledger 기동
up-all: clause-up ocr-up ledger-up

down-all: clause-down ocr-down ledger-down

ps-all: clause-ps ocr-ps ledger-ps
