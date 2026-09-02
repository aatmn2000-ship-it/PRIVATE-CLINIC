"""Login and unlock screens.

This is the gate on the whole application: nothing else loads until a user
authenticates, so a regression here means nobody can sign in. Both dialogs were
at 0% coverage.

The tests drive ``_submit()`` directly rather than ``LoginDialog.ask()``,
because ``ask()`` calls ``QDialog.exec()`` and a modal loop has nothing to
dismiss it in an offscreen run - it blocks forever.

Visibility is asserted with ``isHidden()`` rather than ``isVisible()``: the
dialog is never ``show()``n in a test, so Qt reports every child as not
visible regardless of its own flag.
"""

from __future__ import annotations

from shifa.ui.login import LoginDialog, UnlockDialog

OWNER_USERNAME = "dr.noor"
OWNER_PASSWORD = "Sh1fa-Cl1nic!Owner"


def _all_text(dialog) -> str:
    from PySide6.QtWidgets import QLabel

    return " ".join(label.text() for label in dialog.findChildren(QLabel))


# ---------------------------------------------------------------------------
# construction and branding
# ---------------------------------------------------------------------------


def test_the_login_dialog_builds_and_brands_itself(qapp, anonymous_clinic):
    from shifa.constants import CLINIC_NAME, CLINIC_OWNER

    dialog = LoginDialog(anonymous_clinic.context)

    assert dialog.isModal() is True
    assert dialog.session is None
    text = _all_text(dialog)
    # The clinic owner's name and the clinic name must be on the sign-in screen.
    assert CLINIC_OWNER in text
    assert CLINIC_NAME in text


def test_the_password_field_never_echoes_plaintext(qapp, anonymous_clinic):
    from PySide6.QtWidgets import QLineEdit

    dialog = LoginDialog(anonymous_clinic.context)

    assert dialog.password.echoMode() == QLineEdit.Password
    assert dialog.username.echoMode() != QLineEdit.Password


def test_the_version_line_names_the_product(qapp, anonymous_clinic):
    from shifa.constants import APP_DISPLAY_NAME
    from shifa.version import __version__

    dialog = LoginDialog(anonymous_clinic.context)
    line = dialog._version_line()

    assert APP_DISPLAY_NAME in line
    assert __version__ in line


def test_no_label_shows_a_raw_translation_key(qapp, anonymous_clinic):
    """A key missing from the catalogue renders as its own name, e.g. "login.title".

    The English catalogue was empty at one point, so the whole sign-in screen
    showed dotted key names. Guard the window that the user sees first.
    """
    import re

    dialog = LoginDialog(anonymous_clinic.context)

    for label in _all_text(dialog).split():
        assert not re.fullmatch(r"[a-z]+\.[a-z_.]+", label), (
            f"{label!r} is an untranslated catalogue key on the login screen")


def test_the_message_area_starts_hidden(qapp, anonymous_clinic):
    dialog = LoginDialog(anonymous_clinic.context)
    assert dialog.message.isHidden() is True
    assert dialog.message.text() == ""


# ---------------------------------------------------------------------------
# submitting
# ---------------------------------------------------------------------------


def test_submitting_empty_fields_fails_without_touching_the_server(qapp, anonymous_clinic):
    dialog = LoginDialog(anonymous_clinic.context)

    dialog._submit()

    assert dialog.session is None
    assert dialog.message.isHidden() is False
    assert dialog.message.text(), "the user must be told what went wrong"
    assert dialog._attempts == 1


def test_a_wrong_password_is_refused_and_the_field_cleared(qapp, anonymous_clinic):
    dialog = LoginDialog(anonymous_clinic.context)
    dialog.username.setText(OWNER_USERNAME)
    dialog.password.setText("definitely-not-the-password")

    dialog._submit()

    assert dialog.session is None
    assert dialog.message.isHidden() is False
    assert dialog.password.text() == "", "the password must not linger in the field"
    assert dialog._attempts == 1


def test_the_correct_password_produces_a_session(qapp, anonymous_clinic):
    dialog = LoginDialog(anonymous_clinic.context)
    dialog.username.setText(OWNER_USERNAME)
    dialog.password.setText(OWNER_PASSWORD)

    dialog._submit()

    assert dialog.session is not None
    assert dialog.session.user.username == OWNER_USERNAME
    assert dialog.password.text() == "", "the password must be cleared on success"
    assert dialog.message.isHidden() is True


def test_an_unexpected_backend_error_becomes_a_message_not_a_crash(
        qapp, anonymous_clinic, monkeypatch):
    """A database fault during login must not take the window down."""
    dialog = LoginDialog(anonymous_clinic.context)
    dialog.username.setText(OWNER_USERNAME)
    dialog.password.setText(OWNER_PASSWORD)

    def explode(*_args, **_kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(anonymous_clinic.context.sessions, "login", explode)

    dialog._submit()      # must not raise

    assert dialog.session is None
    assert dialog.message.isHidden() is False
    assert dialog.button.isEnabled(), "the button must come back so the user can retry"


def test_the_button_is_re_enabled_after_a_failure(qapp, anonymous_clinic):
    from shifa.ui.i18n import get_translator

    dialog = LoginDialog(anonymous_clinic.context)
    dialog.username.setText(OWNER_USERNAME)
    dialog.password.setText("wrong")

    dialog._submit()

    assert dialog.button.isEnabled() is True
    assert dialog.button.text() == get_translator().tr("login.button")


def test_repeated_failures_are_counted(qapp, anonymous_clinic):
    dialog = LoginDialog(anonymous_clinic.context)
    dialog.username.setText(OWNER_USERNAME)

    for _ in range(3):
        dialog.password.setText("wrong")
        dialog._submit()

    assert dialog._attempts == 3
    assert "3" in dialog.status.text()


# ---------------------------------------------------------------------------
# the idle-lock unlock screen
# ---------------------------------------------------------------------------


def test_the_unlock_dialog_builds_and_greets_the_user(qapp, clinic):
    from PySide6.QtWidgets import QLineEdit

    clinic.login_owner()
    dialog = UnlockDialog(clinic.context, OWNER_USERNAME)

    assert dialog.isModal() is True
    assert dialog.password.echoMode() == QLineEdit.Password
    # The greeting is interpolated, so the username must actually appear.
    assert OWNER_USERNAME in _all_text(dialog)


def test_unlocking_with_a_wrong_password_stays_locked(qapp, clinic):
    clinic.login_owner()
    clinic.sessions.lock()
    dialog = UnlockDialog(clinic.context, OWNER_USERNAME)
    dialog.password.setText("wrong-password")

    dialog._submit()

    assert dialog.message.isHidden() is False
    assert dialog.password.text() == ""


def test_unlocking_with_the_right_password_resumes(qapp, clinic):
    clinic.login_owner()
    clinic.sessions.lock()
    dialog = UnlockDialog(clinic.context, OWNER_USERNAME)
    dialog.password.setText(OWNER_PASSWORD)

    dialog._submit()

    assert dialog.message.isHidden() is True
    assert dialog.password.text() == ""
