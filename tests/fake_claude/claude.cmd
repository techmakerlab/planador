@echo off
rem Windows cannot run the fake CLI script itself: the test run's Python does.
"%PLANADOR_TEST_PYTHON%" "%~dp0claude" %*
