@echo off
REM DEPRECATED: hosts now auto-deploy with the pull-deploy timer (deploy/auto-deploy.md).
REM Set VPS_HOST, VPS_USER (and optionally VPS_PORT, VPS_PATH) before running manually.
setlocal

powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0sync-code-to-vps.ps1" %*
exit /b %ERRORLEVEL%
