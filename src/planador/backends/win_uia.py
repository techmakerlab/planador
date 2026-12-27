"""Element table from Windows UI Automation. Optional: needs the `comtypes` package.

EXPERIMENTAL: this file could not be run where Planador was developed (no
Windows there). It is off unless asked for (`--elements`), every call is
wrapped so that a failure only means "no element table", and a slow app
turns it off for the rest of the run.

Only what the gate and the planner need is read: control type, name,
rectangle, and the password / focus / enabled / off-screen flags. The value
of a field is never read.
"""

from __future__ import annotations

import re
import time

from ..elements import MAX_ELEMENTS, Element

# UI Automation ids
P_BOUNDING, P_CONTROL_TYPE, P_NAME, P_FOCUS, P_ENABLED, P_PASSWORD, P_OFFSCREEN = 30001, 30003, 30005, 30008, 30010, 30019, 30022
ROLES = {
    50000: "button",
    50031: "button",  # split button
    50002: "checkbox",
    50003: "combobox",
    50004: "field",
    50005: "link",
    50007: "listitem",
    50011: "menuitem",
    50013: "radio",
    50019: "tab",
    50024: "listitem",  # tree item
    50029: "listitem",  # data item
    50030: "document",
}
SEARCH = re.compile(r"\b(search|pesquis\w*|busca\w*)\b", re.I)
SLOW_S = 2.5


class UiaElements:
    def __init__(self, max_elements: int = MAX_ELEMENTS):
        import comtypes.client  # noqa: F401  (ImportError here means: pip install comtypes)

        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as uia_mod

        self._mod = uia_mod
        self._uia = comtypes.client.CreateObject(uia_mod.CUIAutomation, interface=uia_mod.IUIAutomation)
        self.max_elements = max_elements
        self.disabled = False
        self.slow = 0
        self.last_error: str | None = None
        self.last_seconds = 0.0
        self._condition = self._build_condition()
        self._request = self._uia.CreateCacheRequest()
        for pid in (P_BOUNDING, P_CONTROL_TYPE, P_NAME, P_FOCUS, P_ENABLED, P_PASSWORD, P_OFFSCREEN):
            self._request.AddProperty(pid)

    def _build_condition(self):
        u = self._uia
        types = None
        for control_type in ROLES:
            c = u.CreatePropertyCondition(P_CONTROL_TYPE, control_type)
            types = c if types is None else u.CreateOrCondition(types, c)
        usable = u.CreateAndCondition(
            u.CreatePropertyCondition(P_ENABLED, True), u.CreatePropertyCondition(P_OFFSCREEN, False)
        )
        return u.CreateAndCondition(types, usable)

    def snapshot(self) -> list[Element]:
        if self.disabled:
            return []
        t0 = time.monotonic()
        try:
            return self._snapshot()
        except Exception as exc:  # noqa: BLE001  (COM errors, a window that went away, ...)
            self.last_error = f"{type(exc).__name__}: {exc}"
            return []
        finally:
            self.last_seconds = time.monotonic() - t0
            if self.last_seconds > SLOW_S:
                self.slow += 1
                if self.slow >= 2:
                    self.disabled = True
                    self.last_error = "UI Automation ficou lento neste app; desliguei a tabela de elementos"

    def _snapshot(self) -> list[Element]:
        from .windows import foreground_window

        hwnd = foreground_window()
        if not hwnd:
            return []
        root = self._uia.ElementFromHandle(hwnd)
        found = root.FindAllBuildCache(self._mod.TreeScope_Descendants, self._condition, self._request)
        out: list[Element] = []
        for i in range(found.Length):
            if len(out) >= self.max_elements:
                break
            el = found.GetElement(i)
            role = ROLES.get(el.CachedControlType)
            if role is None:
                continue
            r = el.CachedBoundingRectangle
            w, h = r.right - r.left, r.bottom - r.top
            if w < 3 or h < 3:
                continue
            name = (el.CachedName or "").strip()
            password = bool(el.CachedIsPassword)
            if role == "field" and not password and SEARCH.search(name):
                role = "search"
            out.append(
                Element(
                    id=len(out) + 1,
                    role=role,
                    name=name,
                    rect=(int(r.left), int(r.top), int(w), int(h)),
                    password=password,
                    focused=bool(el.CachedHasKeyboardFocus),
                )
            )
        return out
