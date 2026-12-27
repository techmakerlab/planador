"""`planador addpath`: make the `planador` command work from any PowerShell or cmd window.

pip puts `planador.exe` in Python's Scripts folder, and on many installs that
folder is not on PATH. This adds it to the *user's* PATH (HKCU\\Environment),
appending and nothing else; the value's registry type is kept as it was.
To undo it, remove the folder again in Windows' "Edit environment variables
for your account".
"""

from __future__ import annotations

import ntpath
import os
import sys
import sysconfig


def scripts_dirs() -> list[str]:
    """Folders where pip may have put planador.exe, most likely first."""
    out = []
    for scheme in (None, "nt_user"):
        try:
            path = sysconfig.get_path("scripts") if scheme is None else sysconfig.get_path("scripts", scheme)
        except KeyError:
            continue
        if path and path not in out:
            out.append(path)
    return out


def _same(a: str, b: str) -> bool:
    # ntpath: Windows rules (case-insensitive, %VAR% expanded) whatever OS this runs on
    norm = lambda p: ntpath.normcase(ntpath.expandvars(p.strip().strip('"'))).rstrip("\\/")  # noqa: E731
    return norm(a) == norm(b)


def with_folder(path_value: str, folder: str) -> tuple[str, bool]:
    """The PATH value with `folder` at the end, and whether it changed."""
    if any(_same(part, folder) for part in path_value.split(";") if part.strip()):
        return path_value, False
    sep = "" if not path_value or path_value.endswith(";") else ";"
    return f"{path_value}{sep}{folder}", True


def run(args, winreg=None, exists=os.path.isfile, notify=None) -> int:
    if sys.platform != "win32" and winreg is None:
        print("Só no Windows. Em Linux o pip já instala o comando num lugar que está no PATH.")
        return 2
    if winreg is None:
        import winreg  # type: ignore[no-redef]
    folders = scripts_dirs()
    folder = next((f for f in folders if exists(os.path.join(f, "planador.exe"))), None)
    if folder is None:
        print("Não achei planador.exe em: " + "; ".join(folders))
        print('Instale primeiro, na pasta do projeto: py -m pip install -e .')
        return 1
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        try:
            value, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            value, kind = "", winreg.REG_EXPAND_SZ
        new_value, changed = with_folder(str(value), folder)
        if not changed:
            print(f"A pasta já está no seu PATH: {folder}")
            print("Se `planador` ainda não funciona, feche e abra o PowerShell.")
            return 0
        winreg.SetValueEx(key, "Path", 0, kind, new_value)
    if notify is None:
        notify = _broadcast
    try:
        notify()
    except Exception:  # noqa: BLE001  (only makes new windows pick it up sooner)
        pass
    print(f"Adicionei ao PATH do seu usuário: {folder}")
    print("Feche e abra o PowerShell. Depois é só digitar: planador")
    return 0


def _broadcast() -> None:
    """Tell running programs that the environment changed, so new consoles see the new PATH."""
    import ctypes

    result = ctypes.c_size_t()
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, ctypes.byref(result))
