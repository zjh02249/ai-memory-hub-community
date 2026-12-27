@echo off
setlocal
set "PYTHONPATH=%~dp0..\src"
set "PYTHONIOENCODING=utf-8"
python -B -m ai_memory_hub sync %*
set "AMH_EXIT_CODE=%ERRORLEVEL%"
endlocal & exit /b %AMH_EXIT_CODE%
