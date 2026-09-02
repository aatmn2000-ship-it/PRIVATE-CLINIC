"""Security: crypto, key vault, passwords, RBAC, audit chain, sessions."""

from __future__ import annotations

import time

import pytest

from shifa.core.exceptions import (
    AuthenticationError,
    CryptoError,
    KeyVaultError,
    LockoutError,
    ValidationError,
)
from shifa.security.audit import canonical_json, sanitize
from shifa.security.crypto import (
    FieldCipher,
    constant_time_equals,
    derive_key,
    generate_key,
    is_encrypted,
    sha256_hex,
)
from shifa.security.keyvault import KeyVault, VaultInfo
from shifa.security.passwords import (
    check_password_strength,
    generate_temporary_password,
    hash_password,
    needs_rehash,
    score_password,
    verify_password,
)
from shifa.security.rbac import (
    BUILTIN_ROLES,
    MODULES,
    PermissionCatalog,
    all_builtin_roles,
    role_from_builtin,
)

OWNER_PASSWORD = "Sh1fa-Cl1nic!Owner"
RECEPTION_PASSWORD = "R3cepti0n-Desk!2026"

# ---------------------------------------------------------------------------
# field cipher
# ---------------------------------------------------------------------------


def test_cipher_round_trip():
    cipher = FieldCipher(generate_key())
    token = cipher.encrypt("03001234567", associated="patient:1:phone_enc")
    assert is_encrypted(token)
    assert cipher.decrypt(token, associated="patient:1:phone_enc") == "03001234567"


def test_cipher_binds_ciphertext_to_its_owner():
    cipher = FieldCipher(generate_key())
    token = cipher.encrypt("17301-1234567-1", associated="patient:1:cnic_enc")
    with pytest.raises(CryptoError):
        cipher.decrypt(token, associated="patient:2:cnic_enc")


def test_two_encryptions_of_the_same_value_differ():
    cipher = FieldCipher(generate_key())
    a = cipher.encrypt("secret", associated="x")
    b = cipher.encrypt("secret", associated="x")
    assert a != b
    assert cipher.decrypt(a, associated="x") == "secret"


def test_cipher_passes_through_empty_and_plain_values():
    cipher = FieldCipher(generate_key())
    assert cipher.encrypt(None) is None
    assert cipher.encrypt("") == ""
    assert cipher.decrypt(None) is None
    # A legacy plaintext value survives untouched.
    assert cipher.decrypt("03001234567", associated="x") == "03001234567"
    assert cipher.decrypt_many({"phone": "a", "cnic": "b"}) == {
        "phone": "a", "cnic": "b"}


def test_cipher_rejects_forged_tokens():
    cipher = FieldCipher(generate_key())
    with pytest.raises(CryptoError):
        cipher.decrypt("v1$not$valid", associated="x")


def test_cipher_rejects_a_wrong_sized_key():
    with pytest.raises(CryptoError):
        FieldCipher(b"too-short")


def test_bit_flip_in_ciphertext_is_detected():
    import base64

    cipher = FieldCipher(generate_key())
    token = cipher.encrypt("important", associated="x")
    prefix, nonce, sealed = token.split("$", 2)
    raw = bytearray(base64.urlsafe_b64decode(sealed.encode()))
    raw[-1] ^= 0x01
    tampered = f"{prefix}${nonce}${base64.urlsafe_b64encode(bytes(raw)).decode()}"
    with pytest.raises(CryptoError):
        cipher.decrypt(tampered, associated="x")


def test_derive_key_is_deterministic_and_salt_sensitive():
    low_cost = {"iterations": 1000}
    a = derive_key("passphrase", b"salt" * 4, **low_cost)
    assert a == derive_key("passphrase", b"salt" * 4, **low_cost)
    assert a != derive_key("passphrase", b"pepper" * 4, **low_cost)
    assert a != derive_key("other", b"salt" * 4, **low_cost)
    assert len(a) == 32


def test_hash_helpers():
    assert sha256_hex(b"x") == sha256_hex("x")
    assert constant_time_equals(b"abc", b"abc")
    assert not constant_time_equals(b"abc", b"abd")
    assert not constant_time_equals(b"abc", b"abcd")


# ---------------------------------------------------------------------------
# key vault
# ---------------------------------------------------------------------------


def test_key_vault_creates_then_reuses_a_key(tmp_path):
    vault = KeyVault(tmp_path / "vault")
    info = vault.open()
    assert isinstance(info, VaultInfo)
    assert info.fingerprint
    first = vault.cipher()
    token = first.encrypt("hello", associated="k")
    vault.lock()

    reopened = KeyVault(tmp_path / "vault")
    assert reopened.open().fingerprint == info.fingerprint
    assert reopened.cipher().decrypt(token, associated="k") == "hello"
    reopened.lock()


def test_key_vault_directory_permissions(tmp_path):
    vault = KeyVault(tmp_path / "vault")
    vault.open()
    files = list((tmp_path / "vault").iterdir())
    assert files
    for path in files:
        if path.is_file():
            assert path.stat().st_mode & 0o077 == 0, f"{path.name} is world readable"


def test_key_vault_creates_its_directory(tmp_path):
    vault = KeyVault(tmp_path / "nested" / "vault")
    assert vault.open().fingerprint
    assert (tmp_path / "nested" / "vault").is_dir()
    # The directory itself must not be group- or world-traversable.
    assert (tmp_path / "nested" / "vault").stat().st_mode & 0o077 == 0


def test_key_vault_rejects_a_corrupt_key_file(tmp_path):
    vault = KeyVault(tmp_path / "vault")
    vault.open()
    (tmp_path / "vault" / "master.key").write_bytes(b"not-a-real-key")
    with pytest.raises(KeyVaultError):
        KeyVault(tmp_path / "vault").open()


def test_key_vault_lock_blocks_decryption(tmp_path):
    vault = KeyVault(tmp_path / "vault")
    vault.open()
    assert vault.locked is False
    vault.lock()
    assert vault.locked is True
    with pytest.raises(KeyVaultError):
        vault.cipher()
    # A re-open (what an authenticated unlock does) restores access.
    vault.open()
    assert vault.locked is False
    assert vault.cipher() is not None


def test_key_rotation_swaps_the_key_and_calls_back(tmp_path):
    vault = KeyVault(tmp_path / "vault")
    vault.open()
    old_fingerprint = vault.open().fingerprint
    rows = [("patients", 10, "phone_enc"), ("patients", 20, "phone_enc")]
    seen = []

    def reencrypt(records, old_cipher, new_cipher):
        seen.append((len(records), old_cipher, new_cipher))
        assert old_cipher.encrypt("x", associated="p") != \
            new_cipher.encrypt("x", associated="p")
        return len(records)

    result = vault.rotate(rows, reencrypt)
    assert result["rotated"] == 2
    assert len(seen) == 1
    assert result["fingerprint"] != old_fingerprint


def test_rotation_keeps_the_previous_key_readable(tmp_path):
    """A partially rotated database must stay readable via the legacy key.

    This is the recovery path for a rotation interrupted halfway: rows still
    sealed with the old key have to decrypt, so the vault keeps the previous
    key alongside the new one.
    """
    vault = KeyVault(tmp_path / "vault")
    vault.open()
    old = vault.cipher()
    token = old.encrypt("before-rotation", associated="r:1")

    vault.rotate([("t", 1, "c")], lambda records, o, n: 0)
    legacy = vault.legacy_keys()
    assert legacy, "the previous key was discarded"

    # The new key cannot read the old token; the retained legacy key can.
    with pytest.raises(CryptoError):
        vault.cipher().decrypt(token, associated="r:1")
    recovered = [FieldCipher(k).decrypt(token, associated="r:1") for k in legacy]
    assert "before-rotation" in recovered





# ---------------------------------------------------------------------------
# passwords
# ---------------------------------------------------------------------------


def test_password_hash_round_trip():
    stored = hash_password("S3cret-Pass!")
    assert stored.startswith("scrypt$")
    assert verify_password("S3cret-Pass!", stored)
    assert not verify_password("wrong", stored)


def test_two_hashes_of_the_same_password_differ():
    assert hash_password("S3cret-Pass!") != hash_password("S3cret-Pass!")


def test_verification_survives_garbage_input():
    for bad in ("", "not-a-hash", "scrypt$1$1$1$x$y", "plaintext", None):
        assert not verify_password("x", bad)


def test_needs_rehash_detects_weak_parameters():
    assert needs_rehash("scrypt$4096$8$1$AAAA$BBBB")
    assert not needs_rehash(hash_password("S3cret-Pass!"))


def test_score_password_ranks_strength():
    assert score_password("").score == 0
    assert score_password("abc").score < 3
    assert score_password("Ab1!xQ9$mNp2").score >= 3


def test_check_password_strength_rejects_weak():
    with pytest.raises(ValidationError):
        check_password_strength("weak")
    assert check_password_strength("Ab1!xQ9$mNp2")


def test_temporary_password_is_strong_enough():
    for _ in range(5):
        assert score_password(generate_temporary_password(16)).score >= 2


# ---------------------------------------------------------------------------
# RBAC
# ---------------------------------------------------------------------------


def test_catalog_holds_every_permission():
    catalog = PermissionCatalog()
    permissions = catalog.all_permissions()
    assert len(permissions) == 76
    assert catalog.is_valid("patients.create")
    assert not catalog.is_valid("patients.fly")
    assert "patients" in catalog.modules_with_permissions()


def test_permission_keys_are_namespaced_by_module():
    for permission in PermissionCatalog().all_permissions():
        assert permission.key.startswith(f"{permission.module}.")
        assert permission.description


def test_builtin_roles_cover_the_whole_clinic():
    assert set(BUILTIN_ROLES) == {"admin", "owner", "doctor", "receptionist",
                                  "pharmacist", "lab", "accountant", "auditor"}
    for role in all_builtin_roles():
        assert role.permissions
        assert role.is_system


def test_admin_has_everything_except_the_destructive_set():
    role = role_from_builtin("admin")
    forbidden = {"backup.delete", "patients.delete", "settings.security",
                 "system.shutdown", "system.roles", "backup.configure"}
    assert not (set(role.permissions) & forbidden)
    assert role.has("patients.create")
    assert role.has("audit.view")


def test_receptionist_cannot_delete_records_or_touch_the_ledger():
    role = role_from_builtin("receptionist")
    assert role.has("patients.create")
    assert role.has("billing.payment")
    assert not role.has("patients.delete")
    assert not role.has("accounts.edit")
    assert not role.has("reports.export")
    assert not role.has("staff.payroll")


def test_auditor_can_read_but_not_write():
    role = role_from_builtin("auditor")
    assert role.has("audit.view")
    assert role.has("audit.export")
    assert not role.has("patients.edit")
    assert not role.has("billing.payment")


def test_owner_role_is_unrestricted():
    role = role_from_builtin("owner")
    assert role.permissions == {"*"}
    assert role.has("patients.delete")
    assert role.has("backup.delete")


def test_unknown_role_is_rejected():
    with pytest.raises(Exception):
        role_from_builtin("wizard")


def test_rbac_requires_a_signed_in_user(anonymous_clinic):
    """With no session there is no RBAC at all - every call refuses."""
    manager = anonymous_clinic.sessions
    with pytest.raises(AuthenticationError):
        manager.rbac()
    with pytest.raises(AuthenticationError):
        manager.require_user()
    with pytest.raises(AuthenticationError):
        manager.require("patients.create")
    assert manager.heartbeat() is False


def test_rbac_grants_for_the_owner(clinic):
    rbac = clinic.sessions.rbac()
    info = rbac.as_dict()
    assert info["role"] == "owner"
    assert info["grants_all"] is True
    rbac.require("patients.create")  # must not raise
    assert rbac.can("patients.delete")  # the wildcard grant is unrestricted
    # A wildcard role answers yes to everything, which is why it is the only
    # role allowed to hold "*".
    assert rbac.can_all("reports.view", "anything.at.all")
    assert "patients" in rbac.modules()


def test_rbac_can_all_is_conjunctive(clinic):
    """can_any/can_all only discriminate for roles with an explicit list."""
    clinic.create_user("front_desk", "receptionist")
    clinic.login_as("front_desk", RECEPTION_PASSWORD)
    rbac = clinic.sessions.rbac()
    assert rbac.as_dict()["grants_all"] is False
    assert rbac.can_any("patients.create", "accounts.edit")
    assert not rbac.can_all("patients.create", "accounts.edit")
    assert not rbac.can("nothing.here")


def test_rbac_filters_visible_permissions(anonymous_clinic):
    anonymous_clinic.login_owner()          # only an admin may create users
    anonymous_clinic.create_user("front_desk", "receptionist")
    anonymous_clinic.login_as("front_desk", RECEPTION_PASSWORD)
    rbac = anonymous_clinic.sessions.rbac()
    visible = rbac.filter_visible(["patients.create", "accounts.edit"])
    assert visible == ["patients.create"]


def test_every_module_is_gated():
    assert set(MODULES)
    catalog = PermissionCatalog()
    for module in MODULES:
        assert module in catalog.modules_with_permissions()


# ---------------------------------------------------------------------------
# audit chain
# ---------------------------------------------------------------------------


def test_canonical_json_is_stable():
    assert canonical_json({"b": 1, "a": 2}) == '{"a":2,"b":1}'


def test_sanitize_redacts_secret_keys():
    from shifa.core.logging_setup import REDACTED

    safe = sanitize({"password": "hunter2", "phone_enc": "0300", "safe": "ok"})
    assert safe["password"] == REDACTED
    assert safe["phone_enc"] == REDACTED
    assert safe["safe"] == "ok"


def test_sanitize_scrubs_pii_inside_strings():
    from shifa.core.logging_setup import REDACTED

    assert sanitize("17301-1234567-1") != "17301-1234567-1"
    assert REDACTED in sanitize("card 4111111111111111")


def test_audit_chain_verifies(clinic):
    trail = clinic.audit
    trail.record("test.one", summary="first")
    trail.record("test.two", summary="second")
    trail.record("test.three", summary="third")
    result = trail.verify_chain()
    assert result["checked"] >= 3
    assert result["intact"] is True
    assert result["broken_at_id"] is None


def test_audit_chain_detects_tampering(clinic):
    trail = clinic.audit
    for index in range(3):
        trail.record("test.tamper", summary=f"entry {index}")
    clinic.db.execute("UPDATE audit_log SET summary = 'edited' "
                      "WHERE summary = 'entry 1'")
    result = trail.verify_chain()
    assert result["intact"] is False
    assert result["broken_at_id"] is not None


def test_audit_query_filters(clinic):
    trail = clinic.audit
    trail.record("alpha.action", entity="patients", summary="needle in haystack")
    assert trail.query(search="needle")
    assert trail.query(action="alpha.action")
    assert trail.query(entity="patients")
    assert trail.count(action="alpha.action") == 1
    assert trail.stats()["total"] >= 1


def test_audit_redacts_when_storing(clinic):
    trail = clinic.audit
    trail.record("test.secret", details={"password": "hunter2", "safe": "ok"})
    entry = trail.query(action="test.secret")[0]
    from shifa.core.logging_setup import REDACTED

    assert entry.details["password"] == REDACTED
    assert entry.details["safe"] == "ok"


def test_audit_export_jsonl(clinic, tmp_root):
    trail = clinic.audit
    trail.record("test.export", summary="one")
    target = tmp_root / "audit.jsonl"
    written = trail.export_jsonl(target)
    assert written >= 1
    assert target.exists()
    assert "test.export" in target.read_text("utf-8")


def test_audit_prune(clinic):
    trail = clinic.audit
    for index in range(5):
        trail.record("test.prune", summary=str(index))
    assert trail.prune(keep_days=0) >= 0


def test_audit_records_the_signed_in_user(clinic):
    clinic.audit.record("test.user", summary="who am i", username="dr.noor",
                        user_id=1)
    entry = clinic.audit.query(action="test.user")[0]
    assert entry.username == "dr.noor"
    assert entry.user_id == 1
    assert entry.host


def test_session_activity_is_attributed(clinic):
    """Actions the session manager performs carry the user automatically."""
    clinic.sessions.login("dr.noor", OWNER_PASSWORD)
    entries = clinic.audit.query(limit=50)
    attributed = [e for e in entries if e.username == "dr.noor"]
    assert attributed, "login was not attributed to the user"
    assert any(e.action.startswith("auth.") for e in attributed)


# ---------------------------------------------------------------------------
# sessions
# ---------------------------------------------------------------------------


def test_login_and_logout(clinic):
    manager = clinic.sessions
    session = manager.login("dr.noor", OWNER_PASSWORD)
    assert session.user.display_name == "Dr. Noor Faraz Afridi"
    assert session.user.role_key == "owner"
    assert session.user.is_owner
    assert len(session.token) >= 32
    assert manager.require_user().username == "dr.noor"
    assert manager.heartbeat()
    manager.logout("test")
    with pytest.raises(AuthenticationError):
        manager.require_user()


def test_login_records_the_workstation(clinic):
    session = clinic.sessions.login("dr.noor", OWNER_PASSWORD, host_address="10.0.0.5")
    assert session.host_address == "10.0.0.5"
    assert session.idle_seconds() >= 0
    assert session.is_expired() is False


def test_wrong_password_fails(clinic):
    with pytest.raises(AuthenticationError):
        clinic.sessions.login("dr.noor", "wrong-password")


def test_unknown_user_fails_the_same_way(clinic):
    with pytest.raises(AuthenticationError):
        clinic.sessions.login("nobody", "whatever")


def test_account_locks_after_too_many_attempts(anonymous_clinic):
    manager = anonymous_clinic.sessions
    for _ in range(manager.max_attempts):
        with pytest.raises((AuthenticationError, LockoutError)):
            manager.login("dr.noor", "wrong")
    with pytest.raises(LockoutError):
        manager.login("dr.noor", OWNER_PASSWORD)


def test_locked_account_is_audited(anonymous_clinic):
    manager = anonymous_clinic.sessions
    for _ in range(manager.max_attempts + 1):
        with pytest.raises((AuthenticationError, LockoutError)):
            manager.login("dr.noor", "wrong")
    actions = {entry.action for entry in anonymous_clinic.audit.query(limit=50)}
    assert actions & {"auth.login_failed", "auth.lockout", "auth.locked"}


def test_lock_and_unlock(anonymous_clinic):
    manager = anonymous_clinic.sessions
    session = manager.login("dr.noor", OWNER_PASSWORD)
    manager.lock("test")
    assert session.locked
    assert session.is_expired()          # a locked session counts as expired
    assert manager.heartbeat() is False
    with pytest.raises(AuthenticationError):
        manager.rbac()                   # locked out until the password is given
    assert manager.unlock("bad-password") is False
    assert manager.unlock(OWNER_PASSWORD) is True
    assert not session.locked
    assert manager.rbac().can("patients.create")


def test_rbac_is_gone_after_logout(anonymous_clinic):
    manager = anonymous_clinic.sessions
    manager.login("dr.noor", OWNER_PASSWORD)
    assert manager.rbac().can("patients.create")
    manager.logout("test")
    with pytest.raises(AuthenticationError):
        manager.rbac()


def test_password_change_requires_the_current_one(anonymous_clinic):
    manager = anonymous_clinic.sessions
    manager.login("dr.noor", OWNER_PASSWORD)
    with pytest.raises(AuthenticationError):
        manager.change_password("wrong", "N3w-Password!")
    manager.change_password(OWNER_PASSWORD, "N3w-Password!")
    manager.logout("test")
    assert manager.login("dr.noor", "N3w-Password!").user.username == "dr.noor"


def test_weak_new_password_is_refused(anonymous_clinic):
    manager = anonymous_clinic.sessions
    manager.login("dr.noor", OWNER_PASSWORD)
    with pytest.raises(ValidationError):
        manager.change_password(OWNER_PASSWORD, "weak")


def test_active_sessions_are_listed(clinic):
    clinic.sessions.login("dr.noor", OWNER_PASSWORD)
    sessions = clinic.sessions.active_sessions()
    assert isinstance(sessions, list)


def test_close_stale_sessions(clinic):
    clinic.sessions.login("dr.noor", OWNER_PASSWORD)
    assert clinic.sessions.close_stale(older_than_minutes=-1) >= 1


def test_expired_session_stops_working(anonymous_clinic):
    manager = anonymous_clinic.sessions
    session = manager.login("dr.noor", OWNER_PASSWORD)
    assert session.is_expired() is False
    session.idle_timeout_sec = 1
    session.last_activity = time.monotonic() - 30
    assert session.idle_seconds() >= 30
    assert session.is_expired()
    assert manager.heartbeat() is False


def test_a_zero_timeout_means_never_expire(anonymous_clinic):
    """``idle_timeout_sec <= 0`` disables the idle lock rather than expiring."""
    manager = anonymous_clinic.sessions
    session = manager.login("dr.noor", OWNER_PASSWORD)
    session.idle_timeout_sec = 0
    assert session.is_expired() is False
    assert manager.heartbeat() is True
