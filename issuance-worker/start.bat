@echo off
cd /d %~dp0
set PYTHONPATH=%~dp0

if "%~1"=="" (
    set ENV_MODE=local
) else (
    set ENV_MODE=%~1
)

echo [issuance-worker] ENV_MODE=%ENV_MODE%
uv run python -m celery -A worker.celery_app worker -Q issuance --pool=solo --loglevel=info
pause
