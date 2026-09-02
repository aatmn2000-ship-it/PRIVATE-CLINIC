"""Lazy module loading - the core of the "only the working module runs" design.

A **module** is one navigable section of the application (Patients, Billing,
Pharmacy...). Each is described by a :class:`ModuleSpec` that is pure metadata:
id, title, icon, permission, and the import path of the class that builds its
widget.

The registry reads specs without importing anything, so start-up costs nothing.
:class:`ModuleHost` imports a module the first time the user opens it, keeps at
most ``keep_warm`` modules resident, and tears the rest down - calling their
``shutdown()`` hook, dropping references and running the collector so the
memory actually returns to the OS.

Consequences, all deliberate:

* cold start only imports the shell and the dashboard
* a workstation that never opens Payroll never pays for importing it
* a module that fails to import degrades to an error card instead of taking
  the whole application down
* per-module load time is measured and reported
"""

from __future__ import annotations

import gc
import importlib
import sys
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from shifa.core.exceptions import ModuleLoadError, ModuleNotRegisteredError
from shifa.core.logging_setup import get_logger

__all__ = [
    "BUILTIN_MODULES",
    "LoadedModule",
    "ModuleHost",
    "ModuleRegistry",
    "ModuleSpec",
    "ModuleWidget",
]

_LOG = get_logger("modules")


@runtime_checkable
class ModuleWidget(Protocol):
    """What a module's widget must provide. Everything but the widget itself
    is optional, so a module can be as simple as a single ``QWidget``."""

    def activate(self) -> None: ...


@dataclass(slots=True, frozen=True)
class ModuleSpec:
    """Metadata describing one section. No import happens to build this."""

    id: str
    title: str
    title_ur: str
    icon: str
    permission: str
    entry: str                      # "shifa.ui.modules.patients:PatientsModule"
    group: str = "clinical"
    order: int = 100
    description: str = ""
    keyboard: str = ""              # optional shortcut, e.g. "Ctrl+1"
    preload: bool = False
    heavy: bool = False             # unload aggressively on low-memory machines

    @property
    def module_path(self) -> str:
        return self.entry.split(":", 1)[0]

    @property
    def class_name(self) -> str:
        return self.entry.split(":", 1)[1]

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "title_ur": self.title_ur,
                "icon": self.icon, "permission": self.permission, "group": self.group,
                "order": self.order, "description": self.description,
                "keyboard": self.keyboard, "heavy": self.heavy}


#: The full catalogue. Editing this list is how a deployment enables or hides
#: a section without touching any code.
BUILTIN_MODULES: tuple[ModuleSpec, ...] = (
    ModuleSpec("dashboard", "Dashboard", "\u0688\u06cc\u0634 \u0628\u0648\u0631\u0688",
               "\u25a3", "dashboard.view", "shifa.ui.modules.dashboard:DashboardModule",
               group="overview", order=10, preload=True,
               description="Today at a glance: queue, revenue, alerts."),
    ModuleSpec("patients", "Patients", "\u0645\u0631\u06cc\u0636",
               "\u263a", "patients.view", "shifa.ui.modules.patients:PatientsModule",
               group="clinical", order=20, keyboard="Ctrl+1",
               description="Registration, search and the full patient record."),
    ModuleSpec("appointments", "Appointments", "\u0627\u067e\u0648\u0627\u0626\u0646\u0679\u0645\u0646\u0679",
               "\u23f0", "appointments.view",
               "shifa.ui.modules.appointments:AppointmentsModule",
               group="clinical", order=30, keyboard="Ctrl+2",
               description="Bookings, the OPD queue and doctor timetables."),
    ModuleSpec("clinical", "Consultation", "\u0645\u0639\u0627\u0626\u0646\u06c1",
               "\u2695", "clinical.view", "shifa.ui.modules.clinical:ClinicalModule",
               group="clinical", order=40, keyboard="Ctrl+3",
               description="Encounters, vitals, diagnoses and prescriptions."),
    ModuleSpec("billing", "Billing", "\u0628\u0644\u06cc\u0646\u06af",
               "\u20b9", "billing.view", "shifa.ui.modules.billing:BillingModule",
               group="finance", order=50, keyboard="Ctrl+4",
               description="Invoices, payments, discounts and refunds."),
    ModuleSpec("pharmacy", "Pharmacy", "\u0641\u0627\u0631\u0645\u06cc\u0633\u06cc",
               "\u269b", "pharmacy.view", "shifa.ui.modules.pharmacy:PharmacyModule",
               group="operations", order=60, keyboard="Ctrl+5",
               description="Stock, batches, expiry and dispensing."),
    ModuleSpec("lab", "Laboratory", "\u0644\u06cc\u0628",
               "\u2697", "lab.view", "shifa.ui.modules.lab:LabModule",
               group="operations", order=70,
               description="Test orders, results and reporting."),
    ModuleSpec("accounts", "Accounts", "\u0627\u06a9\u0627\u0624\u0646\u0679\u0633",
               "\u2261", "accounts.view", "shifa.ui.modules.accounts:AccountsModule",
               group="finance", order=80, heavy=True,
               description="Expenses, chart of accounts and the ledger."),
    ModuleSpec("staff", "Staff & Payroll", "\u0639\u0645\u0644\u06c1",
               "\u2691", "staff.view", "shifa.ui.modules.staff:StaffModule",
               group="operations", order=90, heavy=True,
               description="Staff records, attendance and payroll runs."),
    ModuleSpec("reports", "Reports", "\u0631\u067e\u0648\u0631\u0679\u0633",
               "\u2263", "reports.view", "shifa.ui.modules.reports:ReportsModule",
               group="overview", order=100, heavy=True,
               description="Revenue, clinical and stock reporting with export."),
    ModuleSpec("audit", "Audit Trail", "\u0622\u0688\u0679 \u0679\u0631\u06cc\u0644",
               "\u270d", "audit.view", "shifa.ui.modules.audit_viewer:AuditModule",
               group="system", order=110, heavy=True,
               description="Tamper-evident history of every action."),
    ModuleSpec("backup", "Backup & Recovery", "\u0628\u06cc\u06a9 \u0627\u067e",
               "\u23fb", "backup.view", "shifa.ui.modules.backup:BackupModule",
               group="system", order=120, heavy=True,
               description="Backups, verification and restore."),
    ModuleSpec("settings", "Settings", "\u062a\u0631\u062a\u06cc\u0628\u0627\u062a",
               "\u2699", "settings.view", "shifa.ui.modules.settings:SettingsModule",
               group="system", order=130, heavy=True,
               description="Clinic profile, users, security, network and diagnostics."),
)


@dataclass(slots=True)
class LoadedModule:
    """A module that has actually been imported and instantiated."""

    spec: ModuleSpec
    instance: Any
    widget: Any
    loaded_at: float
    load_ms: float
    activations: int = 0
    last_used: float = 0.0
    error: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def age_sec(self) -> float:
        return time.monotonic() - self.loaded_at


class ModuleRegistry:
    """Knows what modules exist. Never imports them."""

    def __init__(self, specs: tuple[ModuleSpec, ...] = BUILTIN_MODULES) -> None:
        self._specs: dict[str, ModuleSpec] = {spec.id: spec for spec in specs}

    def all(self) -> list[ModuleSpec]:
        return sorted(self._specs.values(), key=lambda s: (s.group, s.order, s.id))

    def get(self, module_id: str) -> ModuleSpec:
        try:
            return self._specs[module_id]
        except KeyError:
            raise ModuleNotRegisteredError(
                f"Module {module_id!r} is not registered",
                details={"module_id": module_id, "known": sorted(self._specs)}) from None

    def has(self, module_id: str) -> bool:
        return module_id in self._specs

    def visible(self, can: Callable[[str], bool]) -> list[ModuleSpec]:
        return [spec for spec in self.all() if can(spec.permission)]

    def groups(self, can: Callable[[str], bool] | None = None) -> dict[str, list[ModuleSpec]]:
        grouped: dict[str, list[ModuleSpec]] = {}
        for spec in (self.visible(can) if can else self.all()):
            grouped.setdefault(spec.group, []).append(spec)
        return grouped

    def register(self, spec: ModuleSpec) -> None:
        self._specs[spec.id] = spec

    def ids(self) -> list[str]:
        return sorted(self._specs)

    def import_cost(self) -> dict[str, bool]:
        """Which modules are currently in ``sys.modules`` (diagnostics)."""
        return {spec.id: spec.module_path in sys.modules for spec in self._specs.values()}


class ModuleHost:
    """Loads, activates, caches and unloads modules on demand."""

    def __init__(
        self,
        registry: ModuleRegistry,
        factory: Callable[[ModuleSpec], Any],
        *,
        keep_warm: int = 2,
        unload_idle: bool = True,
        lazy: bool = True,
    ) -> None:
        self.registry = registry
        self.factory = factory
        self.keep_warm = max(0, keep_warm)
        self.unload_idle = unload_idle
        self.lazy = lazy
        self._loaded: OrderedDict[str, LoadedModule] = OrderedDict()
        self._current: str = ""
        self._errors: dict[str, str] = {}
        self._total_load_ms = 0.0
        self._unloads = 0

    # ------------------------------------------------------------------
    def load(self, module_id: str) -> LoadedModule:
        """Import and instantiate a module. Cached on subsequent calls."""
        if module_id in self._loaded:
            entry = self._loaded[module_id]
            self._loaded.move_to_end(module_id)
            return entry

        spec = self.registry.get(module_id)
        started = time.perf_counter()
        _LOG.info("loading module %s (%s)", module_id, spec.entry)
        try:
            instance = self.factory(spec)
        except ModuleLoadError as exc:
            # Raised by import_module_class for a bad entry point or a missing
            # dependency. Record it so describe()/error_for() can explain why
            # the section is unavailable, then let it propagate.
            self._errors[module_id] = str(exc)
            _LOG.error("module %s could not be imported: %s", module_id, exc)
            raise
        except Exception as exc:
            elapsed = (time.perf_counter() - started) * 1000
            message = f"{type(exc).__name__}: {exc}"
            self._errors[module_id] = message
            _LOG.exception("module %s failed to load after %.0f ms", module_id, elapsed)
            raise ModuleLoadError(
                f"Module {module_id} failed to load: {message}",
                details={"module": module_id, "entry": spec.entry},
                cause=exc,
                user_message="That section could not be opened. The details have been "
                             "written to the log.") from exc

        widget = getattr(instance, "widget", instance)
        elapsed = (time.perf_counter() - started) * 1000
        self._total_load_ms += elapsed
        entry = LoadedModule(spec=spec, instance=instance, widget=widget,
                             loaded_at=time.monotonic(), load_ms=elapsed,
                             last_used=time.monotonic())
        self._loaded[module_id] = entry
        self._errors.pop(module_id, None)
        _LOG.info("module %s ready in %.0f ms (%d resident)",
                  module_id, elapsed, len(self._loaded))
        self._enforce_limit(protect=module_id)
        return entry

    def activate(self, module_id: str) -> Any:
        """Load (if needed) and hand back the widget to display."""
        entry = self.load(module_id)
        entry.activations += 1
        entry.last_used = time.monotonic()
        if module_id in self._loaded:
            self._loaded.move_to_end(module_id)
        previous, self._current = self._current, module_id
        if previous and previous != module_id and previous in self._loaded:
            self._call_hook(self._loaded[previous], "deactivate")
        self._call_hook(entry, "activate")
        return entry.widget

    @property
    def current(self) -> str:
        return self._current

    def is_loaded(self, module_id: str) -> bool:
        return module_id in self._loaded

    # ------------------------------------------------------------------
    def unload(self, module_id: str, *, force: bool = False) -> bool:
        """Tear a module down and release its memory."""
        entry = self._loaded.get(module_id)
        if entry is None:
            return False
        if module_id == self._current and not force:
            return False
        self._call_hook(entry, "shutdown")
        widget = entry.widget
        for disposer in ("setParent", "deleteLater"):
            method = getattr(widget, disposer, None)
            if callable(method):
                try:
                    method() if disposer == "deleteLater" else method(None)
                except Exception:
                    pass
        entry.instance = None
        entry.widget = None
        self._loaded.pop(module_id, None)
        self._unloads += 1
        collected = gc.collect()
        _LOG.info("module %s unloaded (%d object(s) reclaimed)", module_id, collected)
        return True

    def _enforce_limit(self, *, protect: str = "") -> None:
        """Unload the least recently used modules until ``keep_warm`` is met.

        ``protect`` is the module that was just loaded: it is never a candidate
        for eviction, otherwise a host with ``keep_warm=1`` would unload the
        very module ``load()`` had just built.
        """
        if not self.unload_idle:
            return
        while len(self._loaded) > self.keep_warm:
            for module_id in list(self._loaded):
                if module_id in (self._current, protect):
                    continue
                if self.unload(module_id):
                    break
            else:  # only protected modules are resident - nothing left to trim
                break

    def unload_all(self, *, force: bool = False) -> int:
        count = 0
        for module_id in list(self._loaded):
            if self.unload(module_id, force=force):
                count += 1
        if force:
            self._current = ""
        return count

    def trim_to(self, limit: int) -> int:
        self.keep_warm = max(0, limit)
        self._enforce_limit()
        return len(self._loaded)

    @staticmethod
    def _call_hook(entry: LoadedModule, name: str) -> None:
        hook = getattr(entry.instance, name, None)
        if callable(hook):
            try:
                hook()
            except Exception:
                _LOG.exception("module %s hook %s() failed", entry.spec.id, name)

    # ------------------------------------------------------------------
    def error_for(self, module_id: str) -> str:
        return self._errors.get(module_id, "")

    def preload(self, can: Callable[[str], bool] | None = None) -> dict[str, float]:
        """Import modules flagged ``preload``. Runs after the first paint."""
        timings: dict[str, float] = {}
        for spec in self.registry.all():
            if not spec.preload:
                continue
            if can is not None and not can(spec.permission):
                continue
            try:
                timings[spec.id] = round(self.load(spec.id).load_ms, 1)
            except ModuleLoadError:
                timings[spec.id] = -1.0
        return timings

    def describe(self) -> dict[str, Any]:
        return {
            "registered": len(self.registry.ids()),
            "resident": len(self._loaded),
            "resident_ids": list(self._loaded),
            "current": self._current,
            "keep_warm": self.keep_warm,
            "total_load_ms": round(self._total_load_ms, 1),
            "unloads": self._unloads,
            "errors": dict(self._errors),
            "per_module": {
                module_id: {"load_ms": round(e.load_ms, 1),
                            "activations": e.activations,
                            "age_sec": round(e.age_sec, 1)}
                for module_id, e in self._loaded.items()
            },
            "imported": self.registry.import_cost(),
        }


def import_module_class(spec: ModuleSpec) -> type:
    """Import ``package.module:Class`` and return the class."""
    module_path, _, class_name = spec.entry.partition(":")
    if not module_path or not class_name:
        raise ModuleLoadError(f"Malformed module entry {spec.entry!r}",
                              details={"entry": spec.entry})
    try:
        module = importlib.import_module(module_path)
    except ImportError as exc:
        raise ModuleLoadError(
            f"Could not import {module_path}", details={"entry": spec.entry},
            cause=exc) from exc
    except Exception as exc:
        raise ModuleLoadError(
            f"{module_path} raised during import: {exc}",
            details={"entry": spec.entry}, cause=exc) from exc
    cls = getattr(module, class_name, None)
    if cls is None:
        raise ModuleLoadError(
            f"{module_path} has no class {class_name}", details={"entry": spec.entry})
    return cls
