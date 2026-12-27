@echo off
rem Instala o Planador e roda o self-test.
cd /d "%~dp0"
py -m pip install . || goto :erro
echo.
echo O teste mexe no mouse e no teclado, envia imagens da sua tela a Anthropic e usa o seu plano do Claude.
echo Feche o que for privado. Para nao testar agora, feche esta janela.
pause
py -m planador selftest
echo.
echo O relatorio esta em planador-selftest.txt. Leia antes de publicar: ele mostra caminhos do seu PC e pode mostrar titulos de janelas.
pause
exit /b 0
:erro
echo.
echo A instalacao falhou. Confira se o Python 3.11+ esta instalado (comando: py --version).
pause
exit /b 1
