"""Patient registration and records.

Sensitive fields (CNIC, phone numbers, address, emergency contact) are stored
encrypted and are decrypted only when the caller holds ``patients.view_sensitive``.
Lists and type-ahead results never carry plaintext CNIC.
"""

from __future__ import annotations

from datetime import date
from typing import Any, ClassVar

from shifa.core.exceptions import DuplicateError, NotFoundError, ValidationError
from shifa.core.timeutil import age_from_dob, to_db_date, to_iso, today
from shifa.core.validation import (
    MAX_NAME_LEN,
    Field,
    clean_name,
    cnic_last4,
    validate_cnic,
    validate_email,
    validate_phone,
)
from shifa.services.base import BaseService, Page, ServiceContext

__all__ = [
    "BLOOD_GROUPS",
    "GENDERS",
    "MARITAL_STATUSES",
    "PAKISTANI_CITIES",
    "PatientService",
]

GENDERS = ("male", "female", "other", "unknown")
BLOOD_GROUPS = ("A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-", "unknown")
MARITAL_STATUSES = ("single", "married", "divorced", "widowed", "unknown")

#: Common cities, used for the type-ahead on the registration form.
PAKISTANI_CITIES = (
    "Karachi", "Lahore", "Islamabad", "Rawalpindi", "Faisalabad", "Multan",
    "Peshawar", "Quetta", "Hyderabad", "Sialkot", "Gujranwala", "Bahawalpur",
    "Sargodha", "Sukkur", "Abbottabad", "Mardan", "Mingora", "Mirpur",
    "Gilgit", "Muzaffarabad", "Dera Ismail Khan", "Kohat", "Nowshera",
    "Swabi", "Charsadda", "Taxila", "Wah Cantonment", "Attock", "Chakwal",
    "Jhelum", "Gujrat", "Sahiwal", "Okara", "Kasur", "Sheikhupura",
    "Rahim Yar Khan", "Dera Ghazi Khan", "Larkana", "Nawabshah", "Mirpur Khas",
)

#: Columns that hold ciphertext from the key vault.
_ENCRYPTED_COLUMNS = ("cnic_enc", "phone_enc", "alt_phone_enc", "address_enc",
                      "emergency_phone_enc")
#: The plaintext name each encrypted column is surfaced under.
_PLAINTEXT_NAMES = {
    "cnic_enc": "cnic",
    "phone_enc": "phone",
    "alt_phone_enc": "alt_phone",
    "address_enc": "address",
    "emergency_phone_enc": "emergency_phone",
}


class PatientService(BaseService):
    table: ClassVar[str] = "patients"
    permission_prefix: ClassVar[str] = "patients"
    title_column: ClassVar[str] = "mr_number"
    search_columns: ClassVar[tuple[str, ...]] = ("mr_number", "first_name", "last_name",
                                                 "father_husband_name", "city")
    default_sort: ClassVar[str] = "id"
    list_columns: ClassVar[tuple[str, ...]] = (
        "id", "mr_number", "first_name", "last_name", "father_husband_name",
        "gender", "dob", "age_years", "blood_group", "city", "phone_enc",
        "cnic_last4", "visit_count", "last_visit_at", "balance_paisa",
        "is_archived", "created_at",
    )
    fields: ClassVar[tuple[Field, ...]] = (
        Field("first_name", "First name", "name", required=True, max_len=MAX_NAME_LEN),
        Field("last_name", "Last name", "name", max_len=MAX_NAME_LEN),
        Field("father_husband_name", "Father / husband name", "name", max_len=MAX_NAME_LEN),
        Field("gender", "Gender", "choice", required=True, choices=GENDERS),
        Field("dob", "Date of birth", "dob"),
        Field("blood_group", "Blood group", "choice", choices=BLOOD_GROUPS),
        Field("marital_status", "Marital status", "choice", choices=MARITAL_STATUSES),
        Field("cnic", "CNIC", "cnic"),
        Field("phone", "Mobile number", "phone"),
        Field("alt_phone", "Alternate number", "phone"),
        Field("email", "Email", "email"),
        Field("address", "Address", "multiline"),
        Field("city", "City", "text", max_len=60),
        Field("emergency_name", "Emergency contact", "name", max_len=MAX_NAME_LEN),
        Field("emergency_phone", "Emergency phone", "phone"),
        Field("allergies", "Allergies", "multiline"),
        Field("chronic_conditions", "Chronic conditions", "multiline"),
        Field("family_history", "Family history", "multiline"),
        Field("insurance_provider", "Insurance provider", "text", max_len=100),
        Field("insurance_number", "Insurance number", "text", max_len=60),
        Field("occupation", "Occupation", "text", max_len=80),
        Field("referred_by", "Referred by", "text", max_len=MAX_NAME_LEN),
    )

    _PLAINTEXT_FIELDS = {"cnic", "phone", "alt_phone", "address", "emergency_phone"}

    # ------------------------------------------------------------------
    # creation
    # ------------------------------------------------------------------
    def register(self, data: dict[str, Any]) -> int:
        """Register a new patient and return the new id."""
        self._check("create")
        payload = self._validate(data)
        plaintext = {k: payload.pop(k) for k in list(payload) if k in self._PLAINTEXT_FIELDS}

        payload["mr_number"] = data.get("mr_number") or self._next_mr_number()
        self.assert_unique("mr_number", payload["mr_number"],
                           message="That MR number is already allocated")
        self._apply_derived(payload, plaintext)

        existing = self._find_duplicate(payload, plaintext)
        if existing:
            raise DuplicateError(
                f"Probable duplicate of patient #{existing['id']}",
                details={"existing_id": existing["id"], "mr_number": existing["mr_number"]},
                user_message=(f"A patient with the same name and date of birth already "
                              f"exists (MR {existing['mr_number']}). Open that record "
                              f"instead, or change the details."))

        payload.update(self._encrypt(plaintext, associated=None))
        payload["registered_by"] = self.ctx.user_id
        with self.db.transaction():
            row_id = self.db.insert(self.table, payload)
            # Bind the ciphertext to the row id so it cannot be replayed elsewhere.
            self._rebind_secrets(row_id, plaintext)
        self._audit("created", row_id, summary=f"Registered {payload['mr_number']}")
        self._after_write(row_id, {"mr_number": payload["mr_number"]}, is_new=True)
        return row_id

    def _next_mr_number(self) -> str:
        return self.db.next_sequence("patient_mr", prefix="MR-", padding=5)

    def _apply_derived(self, payload: dict[str, Any], plaintext: dict[str, Any]) -> None:
        dob = payload.get("dob")
        if isinstance(dob, date):
            payload["dob"] = to_db_date(dob)
        if payload.get("dob"):
            payload["age_years"] = age_from_dob(payload["dob"])
        if "gender" not in payload or not payload["gender"]:
            payload["gender"] = "unknown"
        cnic = plaintext.get("cnic")
        payload["cnic_last4"] = cnic_last4(cnic)

    def _find_duplicate(self, payload: dict[str, Any],
                        plaintext: dict[str, Any]) -> dict[str, Any] | None:
        """Best-effort duplicate detection: exact CNIC, or same name + DOB."""
        cnic = plaintext.get("cnic")
        if cnic:
            # Ciphertext is randomised, so narrow on the deterministic last-4
            # index and then compare the decrypted values of the candidates.
            for row in self.db.iterate(
                    "SELECT id, mr_number, cnic_enc FROM patients WHERE cnic_last4 = ? "
                    "AND is_archived = 0", (cnic_last4(cnic),)):
                # The ciphertext is AAD-bound to its own row id, so the id has
                # to be supplied or the decrypt fails and the duplicate is missed.
                try:
                    stored = self._decrypt({"id": row["id"],
                                            "cnic_enc": row["cnic_enc"]})
                except Exception:
                    continue
                if stored.get("cnic") == cnic:
                    return {"id": row["id"], "mr_number": row["mr_number"]}
        if payload.get("dob") and payload.get("first_name"):
            row = self.db.query_one(
                "SELECT id, mr_number FROM patients WHERE first_name = ? "
                "AND COALESCE(last_name,'') = ? AND dob = ? AND is_archived = 0 LIMIT 1",
                (payload["first_name"], payload.get("last_name") or "", payload["dob"]))
            if row:
                return {"id": row["id"], "mr_number": row["mr_number"]}
        return None

    # ------------------------------------------------------------------
    # updates
    # ------------------------------------------------------------------
    def update(self, row_id: int, data: dict[str, Any], *, audit: bool = True,
               expect_version: int | None = None) -> int:
        self._check("edit")
        payload = self._validate(data, partial=True)
        plaintext = {k: payload.pop(k) for k in list(payload) if k in self._PLAINTEXT_FIELDS}
        if "dob" in payload:
            payload["dob"] = to_db_date(payload["dob"])
            payload["age_years"] = age_from_dob(payload["dob"])
        if "cnic" in plaintext:
            payload["cnic_last4"] = cnic_last4(plaintext["cnic"])
        if "mr_number" in payload:
            self.assert_unique("mr_number", payload["mr_number"], exclude_id=int(row_id),
                               message="That MR number is already allocated")
        with self.db.transaction():
            if payload:
                changed = self.db.update(self.table, int(row_id), payload,
                                         expect_version=expect_version)
            else:
                changed = 0
            if plaintext:
                self._write_secrets(int(row_id), plaintext)
                changed = max(changed, 1)
        if audit:
            self._audit("updated", row_id, summary=f"Updated patient #{row_id}")
        self._after_write(int(row_id), {"id": row_id}, is_new=False)
        return changed

    # ------------------------------------------------------------------
    # encryption helpers
    # ------------------------------------------------------------------
    @property
    def _cipher(self):
        cipher = self.ctx.cipher
        if cipher is None:
            raise ValidationError("Field encryption is not available on this installation")
        return cipher

    def _encrypt(self, plaintext: dict[str, Any], *,
                 associated: int | None = None) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, value in plaintext.items():
            column = self._column_for(name)
            out[column] = self._cipher.encrypt(value, associated=associated)
        return out

    def _decrypt(self, row: dict[str, Any], *, associated: int | None = None) -> dict[str, Any]:
        row_id = associated if associated is not None else row.get("id")
        out: dict[str, Any] = {}
        for column in _ENCRYPTED_COLUMNS:
            if column not in row:
                continue
            name = _PLAINTEXT_NAMES[column]
            try:
                out[name] = self._cipher.decrypt(row.get(column), associated=row_id)
            except Exception:
                out[name] = None
                out[f"{name}_unreadable"] = True
        return out

    @staticmethod
    def _column_for(plaintext_name: str) -> str:
        for column, name in _PLAINTEXT_NAMES.items():
            if name == plaintext_name:
                return column
        raise ValidationError(f"{plaintext_name} is not an encrypted field")

    def _write_secrets(self, row_id: int, plaintext: dict[str, Any]) -> None:
        payload = {}
        for name, value in plaintext.items():
            column = self._column_for(name)
            payload[column] = self._cipher.encrypt(value, associated=row_id)
        if payload:
            self.db.update(self.table, row_id, payload, touch=False)

    def _rebind_secrets(self, row_id: int, plaintext: dict[str, Any]) -> None:
        if not plaintext:
            return
        self._write_secrets(row_id, plaintext)

    # ------------------------------------------------------------------
    # reads
    # ------------------------------------------------------------------
    def detail(self, row_id: int, *, with_secrets: bool | None = None) -> dict[str, Any]:
        """Full patient record. Secrets are included only when permitted."""
        self._check("view")
        row = self.db.get(self.table, int(row_id))
        show = with_secrets if with_secrets is not None else self.ctx.can(
            self._permission("view_sensitive"))
        if show:
            row.update(self._decrypt(row, associated=int(row_id)))
        else:
            row = self._mask(row)
        row["age_years"] = age_from_dob(row.get("dob")) or row.get("age_years")
        return row

    def get(self, row_id: int, *, check_permission: bool = True) -> dict[str, Any]:
        if check_permission:
            return self.detail(int(row_id))
        return self._mask(self.db.get(self.table, int(row_id)))

    def list_page(self, **kwargs: Any) -> Page:
        page = super().list_page(**kwargs)
        # Never expose ciphertext or plaintext CNIC in a list view.
        for row in page.rows:
            self._mask(row, drop_cipher=True)
        return page

    def find_by_phone(self, phone: str) -> list[dict[str, Any]]:
        """Look a patient up by mobile number (front desk workflow)."""
        self._check("view")
        normalised = validate_phone(phone, allow_empty=False)
        if not normalised:
            return []
        results: list[dict[str, Any]] = []
        for row in self.db.iterate(
                "SELECT id, mr_number, first_name, last_name, phone_enc FROM patients "
                "WHERE is_archived = 0"):
            try:
                value = self._decrypt(row, associated=row["id"]).get("phone")
            except Exception:
                continue
            if value and value.replace("-", "").replace(" ", "") == \
                    normalised.replace("-", "").replace(" ", ""):
                results.append({"id": row["id"], "mr_number": row["mr_number"],
                                "first_name": row["first_name"],
                                "last_name": row["last_name"]})
        return results[:20]

    def quick_search(self, term: str, *, limit: int = 15) -> list[dict[str, Any]]:
        """Fast type-ahead backed by the FTS index."""
        self._check("view")
        term = (term or "").strip()
        if len(term) < 2:
            return []
        safe = "".join(ch for ch in term if ch.isalnum() or ch in " -_")
        if not safe:
            return []
        match = f'"{safe}"*'
        try:
            rows = self.db.query(
                "SELECT p.id, p.mr_number, p.first_name, p.last_name, p.gender, p.dob, "
                "p.city, p.cnic_last4 FROM patients_fts f "
                "JOIN patients p ON p.id = f.rowid "
                "WHERE patients_fts MATCH ? AND p.is_archived = 0 "
                "ORDER BY rank LIMIT ?", (match, max(1, min(limit, 100))))
        except Exception:
            return self.search(term, limit=limit)
        return rows or self.search(term, limit=limit)

    def recent(self, *, limit: int = 10) -> list[dict[str, Any]]:
        self._check("view")
        return self.db.query(
            "SELECT id, mr_number, first_name, last_name, gender, last_visit_at, "
            "visit_count FROM patients WHERE is_archived = 0 "
            "ORDER BY COALESCE(last_visit_at, created_at) DESC LIMIT ?",
            (max(1, min(limit, 100)),))

    def birthday_today(self) -> list[dict[str, Any]]:
        """Patients whose birthday is today - a small retention touch."""
        self._check("view")
        today_text = to_iso(today()) or ""
        mmdd = today_text[5:10]
        return self.db.query(
            "SELECT id, mr_number, first_name, last_name, dob FROM patients "
            "WHERE is_archived = 0 AND dob IS NOT NULL AND substr(dob, 6, 5) = ? "
            "ORDER BY first_name", (mmdd,))

    def record_visit(self, patient_id: int, *, when: str | None = None) -> None:
        """Bump the visit counters. Called by the clinical service."""
        stamp = when or to_iso(today())
        self.db.execute(
            "UPDATE patients SET visit_count = visit_count + 1, last_visit_at = ? "
            "WHERE id = ?", (stamp, int(patient_id)))

    def update_balance(self, patient_id: int, delta_paisa: int) -> int:
        self.db.execute(
            "UPDATE patients SET balance_paisa = balance_paisa + ? WHERE id = ?",
            (int(delta_paisa), int(patient_id)))
        return int(self.db.scalar("SELECT balance_paisa FROM patients WHERE id = ?",
                                  (int(patient_id),), 0))

    def outstanding(self) -> list[dict[str, Any]]:
        """Patients with an unpaid balance."""
        self._check("view")
        return self.db.query(
            "SELECT id, mr_number, first_name, last_name, phone_enc, balance_paisa "
            "FROM patients WHERE balance_paisa <> 0 AND is_archived = 0 "
            "ORDER BY ABS(balance_paisa) DESC LIMIT 200")

    def merge(self, keep_id: int, discard_id: int) -> dict[str, int]:
        """Merge a duplicate record into the surviving one.

        Child rows are re-pointed and the discarded patient is archived rather
        than deleted, so the history stays intact and auditable.
        """
        self.ctx.require("patients.merge", what="merge duplicate patients")
        keep_id, discard_id = int(keep_id), int(discard_id)
        if keep_id == discard_id:
            raise ValidationError("Choose two different patients")
        for ident in (keep_id, discard_id):
            if not self.exists(ident):
                raise NotFoundError(f"Patient #{ident} does not exist")

        # These are the child tables that carry a patient_id. "documents" is
        # really patient_documents in the schema.
        moved = {"encounters": 0, "appointments": 0, "invoices": 0,
                 "prescriptions": 0, "lab_tests": 0, "patient_documents": 0}
        with self.db.transaction():
            for table in moved:
                cursor = self.db.execute(
                    f"UPDATE {table} SET patient_id = ? WHERE patient_id = ?",
                    (keep_id, discard_id))
                moved[table] = int(cursor.rowcount)
            self.db.execute("UPDATE patients SET is_archived = 1, updated_at = ? WHERE id = ?",
                            (to_iso(today()), discard_id))
        self._audit("merged", keep_id, severity="WARNING",
                    summary=f"Merged patient #{discard_id} into #{keep_id}",
                    details={"moved": moved, "discarded": discard_id})
        return moved

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _mask(row: dict[str, Any], *, drop_cipher: bool = False) -> dict[str, Any]:
        """Hide ciphertext and replace CNIC with a masked form."""
        last4 = row.get("cnic_last4")
        for column in _ENCRYPTED_COLUMNS:
            if drop_cipher:
                row.pop(column, None)
            elif row.get(column):
                row[column] = "********"
        row["cnic"] = f"*****-*******-{last4}" if last4 else None
        if row.get("phone_enc") and not drop_cipher:
            row["phone"] = "**********"
        elif drop_cipher:
            row["phone"] = None
        return row

    def statistics(self) -> dict[str, Any]:
        total = self.count("is_archived = 0")
        today_text = to_db_date(today())
        # substr() keeps the stored local date; bare date() would normalise
        # the +05:00 offset to UTC and misfile the first five hours of the day.
        new_today = self.count("date(substr(created_at,1,10)) = ?", (today_text,))
        by_gender = self.db.query(
            "SELECT gender, COUNT(*) AS n FROM patients WHERE is_archived = 0 "
            "GROUP BY gender ORDER BY n DESC")
        by_city = self.db.query(
            "SELECT COALESCE(city,'(not recorded)') AS city, COUNT(*) AS n FROM patients "
            "WHERE is_archived = 0 GROUP BY city ORDER BY n DESC LIMIT 10")
        return {"total": total, "new_today": new_today, "by_gender": by_gender,
                "by_city": by_city,
                "archived": self.count("is_archived = 1")}


def validate_registration_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Standalone validation used by the LAN API before it reaches the service."""
    payload: dict[str, Any] = {}
    payload["first_name"] = clean_name(data.get("first_name"), field="first_name")
    payload["last_name"] = clean_name(data.get("last_name"), field="last_name",
                                      allow_empty=True)
    payload["gender"] = data.get("gender") or "unknown"
    payload["cnic"] = validate_cnic(data.get("cnic"))
    payload["phone"] = validate_phone(data.get("phone"))
    payload["email"] = validate_email(data.get("email"))
    return payload


def build_service(context: ServiceContext) -> PatientService:
    return PatientService(context)
