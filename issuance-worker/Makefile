# [가짜 타겟 선언]
.PHONY: install run clean

# ※ 이 Makefile은 로컬 개발 전용 (Windows 네이티브 Python + uv).
#   issuance-worker는 인터넷등기소·세움터 브라우저 자동화 때문에 컨테이너가 아닌
#   호스트 Chrome 프로파일(.chrome-profile)로 실행된다.
#
# ※ foreground 실행이라 env-guard 미적용. 다른 env 창은 사용자가 수동 종료해야 한다.

# 실행 환경 (local|dev|prod). start.bat이 인자로 받는다.
ENV ?= local

# ---------------------------------------------
# 1. 의존성
# ---------------------------------------------
install:
	uv sync

# ---------------------------------------------
# 2. 포그라운드 실행
# ---------------------------------------------
# 사용법: make run [ENV=local|dev|prod]
# start.bat 내부의 pause 때문에 종료는 Ctrl+C 후 창에서 엔터.
run:
	cmd.exe /c start.bat $(ENV)

# ---------------------------------------------
# 3. 청소 (Chrome 비정상 종료 시 남는 잠금 파일 제거)
# ---------------------------------------------
clean:
	powershell -NoProfile -Command "Remove-Item -Force -ErrorAction SilentlyContinue '.chrome-profile/Singleton*', '.chrome-profile/lockfile'"
