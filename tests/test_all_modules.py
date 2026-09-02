"""Every lazily loaded module, walked through its real lifecycle.

The whole application is built on lazy loading: a module is only imported and
built the first time the user clicks it. That is what keeps cold start at
~250 ms, but it also means a module that crashes on construction is *invisible*
to every other test - nothing touches it until someone navigates to it in
production, at which point the user gets an error card.

So this file does what the shell does: for all 13 modules, import it, construct
it against a live context, build the widget, activate it (which refreshes data),
deactivate it, and shut it down. A regression in any module's build path fails
here instead of in front of a patient.
"""

from __future__ import annotations

import importlib

import pytest

from shifa.core.lazy import BUILTIN_MODULES, ModuleRegistry


def _load(spec):
    module_path, _, class_name = spec.entry.partition(":")
    return getattr(importlib.import_module(module_path), class_name)


@pytest.mark.parametrize("module_id", [m.id for m in BUILTIN_MODULES])
def test_module_builds_and_runs_its_lifecycle(qapp, clinic, module_id):
    spec = ModuleRegistry(BUILTIN_MODULES).get(module_id)
    cls = _load(spec)

    module = cls(clinic.context, spec)

    # .widget is lazy - touching it is what actually builds the screen.
    widget = module.widget
    assert widget is not None, f"{module_id} built no widget"
    assert widget is module.widget, f"{module_id} rebuilt its widget on re-access"

    # activate() is where a module loads its data; this is the path that throws
    # in production when a service signature has drifted.
    module.activate()
    module.deactivate()
    module.shutdown()


@pytest.mark.parametrize("module_id", [m.id for m in BUILTIN_MODULES])
def test_module_permission_gate_matches_the_registry(qapp, clinic, module_id):
    """The shell hides modules the user cannot open; the module must agree."""
    spec = ModuleRegistry(BUILTIN_MODULES).get(module_id)
    cls = _load(spec)
    module = cls(clinic.context, spec)

    # the owner holds "*", so every module must be permitted for this context
    assert module.can(spec.permission), (
        f"{module_id} requires {spec.permission!r}, which the owner context denies")


def test_all_thirteen_modules_are_discoverable():
    registry = ModuleRegistry(BUILTIN_MODULES)
    assert len(registry.ids()) == 13
    for module_id in registry.ids():
        spec = registry.get(module_id)
        module_path, _, class_name = spec.entry.partition(":")
        module = importlib.import_module(module_path)
        assert hasattr(module, class_name), (
            f"{module_id} advertises {class_name} in {module_path}, "
            f"which does not define it")


def test_modules_are_grouped_for_the_navigation_menu():
    registry = ModuleRegistry(BUILTIN_MODULES)
    groups = registry.groups(can=lambda _permission: True)
    assert groups, "no navigation groups"
    listed = [spec.id for specs in groups.values() for spec in specs]
    assert sorted(listed) == sorted(registry.ids()), (
        "every module must appear in exactly one navigation group")


def test_only_permitted_modules_are_visible(qapp, clinic):
    registry = ModuleRegistry(BUILTIN_MODULES)

    everything = registry.visible(can=lambda _permission: True)
    assert len(everything) == 13

    nothing = registry.visible(can=lambda _permission: False)
    assert nothing == [], "a user with no permissions must see no modules"

    patients_only = registry.visible(can=lambda p: p == "patients.view")
    assert [spec.id for spec in patients_only] == ["patients"]


def test_a_module_reports_errors_without_raising(qapp, clinic):
    """A failing module must degrade to a message, never propagate into Qt."""
    spec = ModuleRegistry(BUILTIN_MODULES).get("dashboard")
    cls = _load(spec)
    module = cls(clinic.context, spec)
    module.widget          # build it

    # report_error is called from inside Qt callbacks where an escaping
    # exception would be swallowed by the event loop and leave a blank window.
    module.report_error(RuntimeError("probe"), title="Test")
    if module.status_label is not None:
        assert module.status_label.text(), "the error should reach the status line"
    module.shutdown()
