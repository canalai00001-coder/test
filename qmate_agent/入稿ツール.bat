@echo off
rem Open Q-mate and Hitomane in one screen (tabs, this PC only). Keep this window open while you use it.
cd /d "%~dp0"
call .venv\Scripts\activate.bat
python -m qmate_agent.portal
pause
