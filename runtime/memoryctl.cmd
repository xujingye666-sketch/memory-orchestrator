@echo off
setlocal
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
rem The interpreter is the `python = "..."` line of this Runtime's config, the same one the hooks use.
rem cmd decodes the UTF-8 config in the console code page, so read it under 65001 and give the old one back.
for /f "tokens=*" %%L in ('chcp') do for %%N in (%%L) do set "MEMORY_CODEPAGE=%%N"
chcp 65001 >nul
set "MEMORY_PYTHON="
for /f "usebackq tokens=1,* delims==" %%A in ("%~dp0config\agent-memory.toml") do (
    for /f "tokens=1" %%K in ("%%A") do if "%%K"=="python" if not defined MEMORY_PYTHON for /f "tokens=*" %%V in ("%%B") do set "MEMORY_PYTHON=%%~V"
)
chcp %MEMORY_CODEPAGE:.=% >nul
if not defined MEMORY_PYTHON (
    echo memoryctl: no python = "..." line in %~dp0config\agent-memory.toml 1>&2
    exit /b 2
)
"%MEMORY_PYTHON%" "%~dp0scripts\memoryctl.py" %*
