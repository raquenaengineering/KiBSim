@echo off
rem Start Ki-PIDA without KiCad's toolbar button.
rem
rem Fallback for when KiCad does not launch plugins (it happens now and then with
rem KiCad 10: no plugin starts until the project is reopened). KiCad must be running
rem with the board open in the PCB Editor; Ki-PIDA connects to it like the button
rem does. With several KiCad windows open, only the first one started can serve
rem Ki-PIDA; the board Ki-PIDA works on is shown in its window title.
rem
rem Uses the Python environment KiCad created for the plugin, so the toolbar
rem button must have worked at least once on this computer.

setlocal
set "PLUGIN_DIR=%~dp0"
set "PLUGIN_ENV=%LOCALAPPDATA%\KiCad\10.0\python-environments\com.github.raquenaengineering.kipida-pyside6"

if not exist "%PLUGIN_ENV%\Scripts\pythonw.exe" (
    echo Ki-PIDA's Python environment was not found:
    echo   %PLUGIN_ENV%
    echo.
    echo KiCad creates it the first time the Ki-PIDA toolbar button is used.
    echo Start Ki-PIDA once from KiCad's PCB Editor, then this launcher works too.
    pause
    exit /b 1
)

rem No KICAD_API_SOCKET / KICAD_API_TOKEN: Ki-PIDA uses KiCad's default socket
set "KICAD_API_SOCKET="
set "KICAD_API_TOKEN="
start "" "%PLUGIN_ENV%\Scripts\pythonw.exe" "%PLUGIN_DIR%ipc_entry.py"
