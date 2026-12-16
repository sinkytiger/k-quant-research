@echo off
REM K-Quant 일일 배치: KRX 스냅샷 증분 -> KIS 수급 증분 -> 공매도·신용 -> 대차잔고 -> 프로그램 매매 -> 외국인 지분율 -> KIS 뉴스 증분 -> 시장 지표 -> DART 공시 -> 페이퍼 NAV -> 대시보드 -> 분석 노트 Git 저장. 월 1회 run_monthly.
REM KRX 는 D일 데이터를 D+1 오전 8시 전후에 준다 -> 08:40 실행 권장.
REM PC 가 꺼져 있던 기간은 "마지막 저장일 이후"부터 받으므로 자동으로 메워진다.
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not exist "%PY%" set "PY=python"
set PYTHONWARNINGS=ignore
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd"') do set TODAY=%%i
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMM"') do set MONTH=%%i
if not exist logs mkdir logs
set "LOG=logs\daily_%TODAY%.log"

REM 따라잡기: 작업 스케줄러가 08:40 말고도 로그온·절전 해제 때 이 파일을 부른다 (PC 가 08:40 에 자고 있던 날을 위해).
REM 오늘 이미 끝났거나, 08:40 전(KRX 전날 데이터가 아직 없음)이거나, 일요일이면 그냥 끝낸다. 손으로 다시 돌릴 때는: run_daily.bat force
if /i not "%~1"=="force" (
  if exist "%LOG%" findstr /c:"daily end" "%LOG%" >nul && exit /b 0
  powershell -NoProfile -Command "$n=Get-Date; if ($n.DayOfWeek -eq 'Sunday' -or $n.ToString('HHmm') -lt '0840') { exit 1 }"
  if errorlevel 1 exit /b 0
)

echo ==== %date% %time% daily start >> "%LOG%"
"%PY%" scripts\collect_universe.py --update --markets stk ksq >> "%LOG%" 2>&1
echo [universe] exit %errorlevel% >> "%LOG%"
REM 시세 출처 병행 대조 (KRX Open API 2027-01-29 종료 대비): 최근 2거래일 저장 파일을 공공데이터포털과 비교만 한다 (파일은 안 바꿈).
REM 어제 값은 오전에 포털에 아직 없어서 2일을 본다. 결과는 데이터 폴더 raw\krx\source_log.jsonl.
"%PY%" scripts\collect_universe.py --source-check 2 >> "%LOG%" 2>&1
echo [source_check] exit %errorlevel% >> "%LOG%"
"%PY%" scripts\collect_flows.py --update >> "%LOG%" 2>&1
echo [flows] exit %errorlevel% >> "%LOG%"
"%PY%" scripts\collect_short_credit.py --update >> "%LOG%" 2>&1
echo [short_credit] exit %errorlevel% >> "%LOG%"
"%PY%" scripts\collect_lending.py --update >> "%LOG%" 2>&1
echo [lending] exit %errorlevel% >> "%LOG%"
"%PY%" scripts\collect_program.py --update >> "%LOG%" 2>&1
echo [program] exit %errorlevel% >> "%LOG%"
"%PY%" scripts\collect_foreign.py --update >> "%LOG%" 2>&1
echo [foreign] exit %errorlevel% >> "%LOG%"
"%PY%" scripts\collect_news.py --update >> "%LOG%" 2>&1
echo [news] exit %errorlevel% >> "%LOG%"
"%PY%" scripts\collect_market_extra.py >> "%LOG%" 2>&1
echo [market_extra] exit %errorlevel% >> "%LOG%"
"%PY%" scripts\collect_dart.py --update >> "%LOG%" 2>&1
echo [dart] exit %errorlevel% >> "%LOG%"
"%PY%" scripts\collect_corp_filings.py >> "%LOG%" 2>&1
echo [corp_filings] exit %errorlevel% >> "%LOG%"
"%PY%" scripts\paper_track.py --update --report >> "%LOG%" 2>&1
echo [paper] exit %errorlevel% >> "%LOG%"
"%PY%" scripts\build_dashboard.py >> "%LOG%" 2>&1
echo [dashboard] exit %errorlevel% >> "%LOG%"
"%PY%" scripts\sync_notes.py >> "%LOG%" 2>&1
echo [notes] exit %errorlevel% >> "%LOG%"

if not exist "logs\monthly_%MONTH%.stamp" (
  call "%~dp0run_monthly.bat"
  echo done > "logs\monthly_%MONTH%.stamp"
)
echo ==== %date% %time% daily end >> "%LOG%"
endlocal
