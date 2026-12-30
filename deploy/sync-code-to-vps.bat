@echo off
REM DEPRECATED: .github/workflows/deploy.yml is the canonical deployment workflow.
REM Set VPS_HOST, VPS_USER (and optionally VPS_PORT, VPS_PATH) before running manually.
setlocal

powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0sync-code-to-vps.ps1" %*
exit /b %ERRORLEVEL%
