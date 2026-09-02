"""Internationalisation: English and Urdu with right-to-left support.

A lightweight catalogue approach rather than ``.ts``/``.qm`` files, because:

* translations are plain Python, so they are testable and diffable
* the language can be switched at runtime without restarting
* Urdu text is stored as real Unicode, so no font embedding gymnastics

Switching to Urdu also flips the application layout direction to
``Qt.RightToLeft`` and prefers a Nastaliq/Naskh font when one is installed.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from typing import Any

__all__ = [
    "LANGUAGES",
    "Translator",
    "apply_layout_direction",
    "current_language",
    "get_translator",
    "set_language",
    "urdu_font_families",
]

LANGUAGES: tuple[str, ...] = ("en", "ur")
DEFAULT_LANGUAGE = "en"

#: Font families preferred for Urdu, in order. Qt falls back automatically.
_URDU_FONTS: tuple[str, ...] = (
    "Noto Nastaliq Urdu", "Jameel Noori Nastaleeq", "Nafees Nastaleeq",
    "Noto Naskh Arabic", "Segoe UI", "Tahoma",
)

_TRANSLATIONS: dict[str, dict[str, str]] = {
    # English is the source language: every key the interface can look up must
    # exist here, otherwise tr() falls through to returning the raw key and the
    # user sees "login.button" instead of "Sign in".
    "en": {
        # -- shell ------------------------------------------------------
        "app.name": "Shifa Clinic Suite",
        "app.tagline": "Dr. Noor Faraz Afridi",
        "nav.overview": "Overview",
        "nav.clinical": "Clinical",
        "nav.finance": "Finance",
        "nav.operations": "Administration",
        "nav.system": "System",
        "status.signed_in": "Signed in: {user}",
        "status.module": "Module: {module}",
        "status.online": "Connected to server",
        "status.offline": "Offline",
        "status.server": "This computer is the server",
        "status.clients": "Clients: {count}",
        "status.autosave": "Auto-save: {seconds}s",
        "status.backup": "Last backup: {when}",
        # -- common actions --------------------------------------------
        "action.new": "New",
        "action.save": "Save",
        "action.cancel": "Cancel",
        "action.delete": "Delete",
        "action.edit": "Edit",
        "action.search": "Search",
        "action.refresh": "Refresh",
        "action.print": "Print",
        "action.export": "Export",
        "action.close": "Close",
        "action.ok": "OK",
        "action.yes": "Yes",
        "action.no": "No",
        "action.back": "Back",
        "action.next": "Next",
        "action.previous": "Previous",
        "action.confirm": "Confirm",
        "action.lock": "Lock",
        "action.unlock": "Unlock",
        "action.sign_out": "Sign out",
        # -- login ------------------------------------------------------
        "login.title": "Sign in",
        "login.username": "Username",
        "login.password": "Password",
        "login.button": "Sign in",
        "login.locked": "This account is temporarily locked. Please try again later.",
        "login.failed": "Incorrect username or password.",
        "login.welcome": "Welcome back, {name}",
        # -- modules ----------------------------------------------------
        "module.dashboard": "Dashboard",
        "module.patients": "Patients",
        "module.appointments": "Appointments",
        "module.clinical": "Consultations",
        "module.billing": "Billing",
        "module.pharmacy": "Pharmacy",
        "module.lab": "Laboratory",
        "module.accounts": "Accounts",
        "module.staff": "Staff & Payroll",
        "module.reports": "Reports",
        "module.audit": "Audit trail",
        "module.backup": "Backup & Recovery",
        "module.settings": "Settings",
        # -- dashboard --------------------------------------------------
        "dash.today": "Today",
        "dash.patients": "Patients today",
        "dash.appointments": "Appointments today",
        "dash.queue": "OPD queue",
        "dash.revenue": "Revenue today",
        "dash.outstanding": "Outstanding",
        "dash.low_stock": "Low stock items",
        "dash.expiring": "Expiring within 120 days",
        "dash.alerts": "Alerts",
        # -- tables -----------------------------------------------------
        "table.rows": "{start}\u2013{end} of {total}",
        "table.page": "Page {page} of {pages}",
        "table.empty": "No records found.",
        "table.confirm_delete": "Delete this record? This cannot be undone.",
        # -- settings ---------------------------------------------------
        "settings.language": "Language",
        "settings.theme": "Theme",
        "settings.autosave": "Auto-save every (seconds)",
        "settings.backup": "Backups",
        "settings.network": "Network",
        "settings.users": "Users & roles",
        "settings.diagnostics": "Diagnostics",
        # -- backup -----------------------------------------------------
        "backup.create": "Create backup",
        "backup.restore": "Restore from backup",
        "backup.verify": "Verify",
        "backup.warning": "Restoring replaces the current database. A safety "
                          "backup is taken first.",
        # -- errors -----------------------------------------------------
        "error.title": "Something went wrong",
        "error.unexpected": "An unexpected error occurred. The details have been "
                            "written to the log.",
        "error.permission": "Your role is not allowed to do this.",
        "error.network": "Cannot reach the clinic server.",
    },
    "ur": {
        # -- shell ------------------------------------------------------
        "app.name": "شفہ کلینک سوٹ",
        "app.tagline": "ڈاکٹر نور فراز آفریدی",
        "nav.overview": "جائزہ",
        "nav.clinical": "کلینیکل",
        "nav.finance": "مالیات",
        "nav.operations": "انتظامیہ",
        "nav.system": "نظام",
        "status.signed_in": "سائن اِن: {user}",
        "status.module": "ماڈیول: {module}",
        "status.online": "سرور سے جڑا ہوا",
        "status.offline": "آف لائن",
        "status.server": "یہ کمپیوٹر سرور ہے",
        "status.clients": "کلائنٹ: {count}",
        "status.autosave": "خودکار محفوظ: {seconds} سیکنڈ",
        "status.backup": "آخری بیک اپ: {when}",
        # -- common actions --------------------------------------------
        "action.new": "نیا",
        "action.save": "محفوظ کریں",
        "action.cancel": "منسوخ",
        "action.delete": "حذف کریں",
        "action.edit": "ترمیم",
        "action.search": "تلاش",
        "action.refresh": "تازہ کریں",
        "action.print": "پرنٹ",
        "action.export": "ایکسپورٹ",
        "action.close": "بند کریں",
        "action.ok": "ٹھیک ہے",
        "action.yes": "جی ہاں",
        "action.no": "نہیں",
        "action.back": "واپس",
        "action.next": "اگلا",
        "action.previous": "پچھلا",
        "action.confirm": "تصدیق کریں",
        "action.lock": "لاک کریں",
        "action.unlock": "ان لاک کریں",
        "action.sign_out": "سائن آؤٹ",
        # -- login ------------------------------------------------------
        "login.title": "سائن اِن",
        "login.username": "صارف نام",
        "login.password": "پاس ورڈ",
        "login.button": "سائن اِن کریں",
        "login.locked": "اکاؤنٹ عارضی طور پر بند ہے۔ بعد میں کوشش کریں۔",
        "login.failed": "غلط صارف نام یا پاس ورڈ۔",
        "login.welcome": "خوش آمدید، {name}",
        # -- modules ----------------------------------------------------
        "module.dashboard": "ڈیش بورڈ",
        "module.patients": "مریض",
        "module.appointments": "اپائنٹمنٹس",
        "module.clinical": "معائنہ",
        "module.billing": "بلنگ",
        "module.pharmacy": "فارمیسی",
        "module.lab": "لیبارٹری",
        "module.accounts": "اکاؤنٹس",
        "module.staff": "عملہ اور تنخواہ",
        "module.reports": "رپورٹس",
        "module.audit": "آڈٹ ٹریل",
        "module.backup": "بیک اپ اور بحالی",
        "module.settings": "ترتیبات",
        # -- dashboard --------------------------------------------------
        "dash.today": "آج کا خلاصہ",
        "dash.patients": "مریض",
        "dash.appointments": "اپائنٹمنٹس",
        "dash.revenue": "آمدنی",
        "dash.queue": "قطار",
        "dash.alerts": "انتباہات",
        "dash.low_stock": "کم اسٹاک",
        "dash.expiring": "زیرِ اختتام ادویات",
        "dash.outstanding": "بقایا جات",
        # -- tables -----------------------------------------------------
        "table.empty": "کوئی ریکارڈ نہیں ملا۔",
        "table.rows": "{start} تا {end} از {total}",
        "table.page": "صفحہ {page} از {pages}",
        "table.confirm_delete": "کیا آپ واقعی یہ ریکارڈ حذف کرنا چاہتے ہیں؟",
        # -- errors -----------------------------------------------------
        "error.title": "خرابی",
        "error.unexpected": "ایک غیر متوقع خرابی پیش آئی۔ تفصیل لاگ میں محفوظ ہے۔",
        "error.permission": "آپ کے پاس اس عمل کی اجازت نہیں ہے۔",
        "error.network": "کلینک سرور سے رابطہ نہیں ہو سکا۔",
        # -- backup -----------------------------------------------------
        "backup.create": "بیک اپ بنائیں",
        "backup.restore": "بحال کریں",
        "backup.verify": "تصدیق کریں",
        "backup.warning": "بحالی موجودہ ڈیٹا کو بدل دے گی۔ پہلے حفاظتی بیک اپ لیا جائے گا۔",
        # -- settings ---------------------------------------------------
        "settings.language": "زبان",
        "settings.theme": "تھیم",
        "settings.autosave": "خودکار محفوظ (سیکنڈ)",
        "settings.backup": "بیک اپ وقفہ (منٹ)",
        "settings.network": "نیٹ ورک",
        "settings.users": "صارفین",
        "settings.diagnostics": "تشخیص",
    },
}


def urdu_font_families() -> list[str]:
    return list(_URDU_FONTS)


class Translator:
    """Thread-safe message catalogue with runtime language switching."""

    def __init__(self, language: str = "auto") -> None:
        self._lock = threading.RLock()
        self._language = DEFAULT_LANGUAGE
        self._listeners: list[Callable[[str], None]] = []
        self._misses: dict[str, int] = {}
        self.set_language(language)

    # ------------------------------------------------------------------
    def set_language(self, language: str) -> None:
        resolved = self.resolve(language)
        with self._lock:
            if resolved == self._language:
                return
            self._language = resolved
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(resolved)
            except Exception:
                pass

    @staticmethod
    def resolve(language: str) -> str:
        """Map ``auto`` and OS locales onto a supported language."""
        value = (language or "auto").strip().lower()
        if value in LANGUAGES:
            return value
        haystack = " ".join([
            os.environ.get("LANG", ""), os.environ.get("LC_ALL", ""),
            os.environ.get("LANGUAGE", ""),
        ]).lower()
        return "ur" if any(tag in haystack for tag in ("ur", "pk", "urdu")) else "en"

    @property
    def language(self) -> str:
        with self._lock:
            return self._language

    @property
    def is_rtl(self) -> bool:
        return self.language == "ur"

    # ------------------------------------------------------------------
    def tr(self, key: str, **kwargs: Any) -> str:
        """Translate ``key``; English is returned when no entry exists."""
        with self._lock:
            language = self._language
        table = _TRANSLATIONS.get(language, {})
        text = table.get(key)
        if text is None:
            text = _TRANSLATIONS["en"].get(key, key)
            if language != "en":
                self._misses[key] = self._misses.get(key, 0) + 1
        if kwargs:
            try:
                return text.format(**kwargs)
            except (KeyError, IndexError):  # pragma: no cover - defensive
                return text
        return text

    __call__ = tr

    def add(self, language: str, entries: dict[str, str]) -> None:
        """Merge extra entries (used by plugins and tests)."""
        with self._lock:
            _TRANSLATIONS.setdefault(language, {}).update(entries)

    def on_change(self, listener: Callable[[str], None]) -> None:
        with self._lock:
            self._listeners.append(listener)

    def coverage(self) -> dict[str, Any]:
        source = set(_TRANSLATIONS["en"]) | {
            key for table in _TRANSLATIONS.values() for key in table
        }
        report: dict[str, Any] = {"keys": len(source)}
        for language in LANGUAGES:
            table = _TRANSLATIONS.get(language, {})
            report[language] = {
                "translated": len(table),
                "missing": sorted(source - set(table))[:40],
                "missing_count": len(source - set(table)),
            }
        report["unresolved_lookups"] = dict(sorted(self._misses.items(),
                                                   key=lambda kv: -kv[1])[:20])
        return report


_translator: Translator | None = None
_translator_lock = threading.RLock()


def get_translator() -> Translator:
    global _translator
    with _translator_lock:
        if _translator is None:
            _translator = Translator(os.environ.get("SHIFA_LANGUAGE", "auto"))
        return _translator


def set_language(language: str) -> str:
    translator = get_translator()
    translator.set_language(language)
    return translator.language


def current_language() -> str:
    return get_translator().language


def apply_layout_direction(target: Any, language: str | None = None) -> bool:
    """Mirror ``target`` for right-to-left languages.

    Urdu is read right to left, so the interface has to be mirrored too, not
    merely re-fonted: navigation moves to the right edge, tables run right to
    left, and form labels sit on the right. Setting the direction on the
    :class:`~PySide6.QtWidgets.QApplication` propagates to every widget that
    has not pinned its own direction (the Qt default is
    ``LayoutDirectionAuto``), so one call covers the whole interface -
    including lazily loaded modules that are created afterwards.

    ``target`` may be the application or any widget, which makes this usable
    both from the launcher and from a test. Returns ``True`` when the result
    is right-to-left.
    """
    from PySide6.QtCore import Qt

    resolved = language or get_translator().language
    rtl = Translator.resolve(resolved) == "ur"
    direction = Qt.RightToLeft if rtl else Qt.LeftToRight
    # Only touch the direction when it actually changes; Qt otherwise fires
    # a layout-direction-changed event through the whole widget tree.
    if target.layoutDirection() != direction:
        target.setLayoutDirection(direction)
    return rtl
