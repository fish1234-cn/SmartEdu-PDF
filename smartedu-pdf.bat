@echo off
chcp 65001 >nul
where smartedu-pdf >nul 2>nul
if %errorlevel%==0 (
  smartedu-pdf %*
  goto :eof
)
where python >nul 2>nul
if %errorlevel%==0 (
  python "%~dp0smartedu_pdf.py" %*
  goto :eof
)
py -3 "%~dp0smartedu_pdf.py" %*
