"""Clinical records: encounters, vitals, diagnoses and prescriptions."""

from __future__ import annotations

from typing import Any, ClassVar

from shifa.core.exceptions import NotFoundError, ValidationError
from shifa.core.timeutil import to_iso, today
from shifa.core.validation import (
    MAX_NOTE_LEN,
    Field,
    validate_bmi_inputs,
    validate_choice,
    validate_range,
)
from shifa.services.base import BaseService

__all__ = [
    "ENCOUNTER_TYPES",
    "FREQUENCIES",
    "ROUTES",
    "EncounterService",
    "PrescriptionService",
    "VitalsService",
]

ENCOUNTER_TYPES = ("OPD", "IPD", "EMG", "FOLLOWUP", "TELE", "PROC")
ROUTES = ("oral", "iv", "im", "sc", "topical", "inhaled", "sublingual",
          "rectal", "ophthalmic", "otic", "nasal")
FREQUENCIES = ("once daily", "twice daily", "three times daily", "four times daily",
               "every 6 hours", "every 8 hours", "every 12 hours", "at bedtime",
               "as needed", "weekly", "stat")


class EncounterService(BaseService):
    table: ClassVar[str] = "encounters"
    permission_prefix: ClassVar[str] = "clinical"
    title_column: ClassVar[str] = "encounter_no"
    search_columns: ClassVar[tuple[str, ...]] = ("encounter_no", "chief_complaint",
                                                 "diagnosis_text")
    default_sort: ClassVar[str] = "visit_date"
    list_columns: ClassVar[tuple[str, ...]] = (
        "id", "encounter_no", "patient_id", "encounter_type", "doctor_id",
        "visit_date", "chief_complaint", "diagnosis_text", "status", "follow_up_date",
        "created_at",
    )
    fields: ClassVar[tuple[Field, ...]] = (
        Field("patient_id", "Patient", "integer", required=True),
        Field("encounter_type", "Visit type", "choice", choices=ENCOUNTER_TYPES),
        Field("visit_date", "Visit date", "date"),
        Field("chief_complaint", "Chief complaint", "multiline"),
        Field("history", "History", "multiline"),
        Field("examination", "Examination", "multiline"),
        Field("diagnosis_text", "Diagnosis", "multiline"),
        Field("icd_codes", "ICD codes", "text", max_len=200),
        Field("plan", "Plan", "multiline"),
        Field("advice", "Advice", "multiline"),
        Field("follow_up_date", "Follow-up date", "date"),
        Field("fee_paisa", "Consultation fee", "money"),
    )

    def open_encounter(self, data: dict[str, Any], *,
                       appointment_id: int | None = None) -> int:
        """Start a consultation, optionally linked to an appointment."""
        self._check("create")
        payload = self._validate(data)
        patient_id = int(payload["patient_id"])
        if not self.db.exists("patients", "id = ?", (patient_id,)):
            raise NotFoundError("That patient does not exist")
        payload.setdefault("encounter_type", "OPD")
        payload["visit_date"] = payload.get("visit_date") or today().isoformat()
        payload["encounter_no"] = self.db.next_sequence(
            f"enc_{today().year}{today().month:02d}",
            prefix=f"E{today().strftime('%y%m')}-", padding=4)
        payload["doctor_id"] = payload.get("doctor_id") or self._doctor_id_for_current_user()
        payload["status"] = "open"
        payload["started_at"] = to_iso(today())
        with self.db.transaction():
            row_id = self.db.insert(self.table, payload)
            if appointment_id:
                self.db.execute(
                    "UPDATE appointments SET encounter_id = ?, status = 'in_consultation', "
                    "started_at = ? WHERE id = ?",
                    (row_id, to_iso(today()), int(appointment_id)))
        self._audit("created", row_id, summary=f"Opened {payload['encounter_no']}")
        return row_id

    def _doctor_id_for_current_user(self) -> int | None:
        user_id = self.ctx.user_id
        if not user_id:
            return None
        return self.db.scalar("SELECT id FROM doctors WHERE user_id = ? LIMIT 1", (user_id,))

    def complete(self, row_id: int, data: dict[str, Any] | None = None) -> int:
        self._check("edit")
        payload = self._validate(data or {}, partial=True)
        payload["status"] = "completed"
        payload["ended_at"] = to_iso(today())
        with self.db.transaction():
            changed = self.db.update(self.table, int(row_id), payload)
            patient_id = self.db.scalar("SELECT patient_id FROM encounters WHERE id = ?",
                                        (int(row_id),))
            if patient_id:
                self.db.execute(
                    "UPDATE patients SET visit_count = visit_count + 1, last_visit_at = ? "
                    "WHERE id = ?", (to_iso(today()), patient_id))
                self.db.execute(
                    "UPDATE appointments SET status = 'completed', completed_at = ? "
                    "WHERE encounter_id = ?", (to_iso(today()), int(row_id)))
        self._audit("completed", row_id, summary=f"Completed encounter #{row_id}")
        return changed

    def for_patient(self, patient_id: int, *, limit: int = 100) -> list[dict[str, Any]]:
        self._check("view")
        return self.db.query(
            "SELECT e.*, d.full_name AS doctor_name FROM encounters e "
            "LEFT JOIN doctors d ON d.id = e.doctor_id WHERE e.patient_id = ? "
            "ORDER BY e.visit_date DESC, e.id DESC LIMIT ?",
            (int(patient_id), max(1, min(limit, 500))))

    def today_list(self, *, doctor_id: int | None = None) -> list[dict[str, Any]]:
        self._check("view")
        clauses = ["e.visit_date = ?"]
        params: list[Any] = [today().isoformat()]
        if doctor_id:
            clauses.append("e.doctor_id = ?")
            params.append(int(doctor_id))
        return self.db.query(
            "SELECT e.*, p.mr_number, p.first_name, p.last_name, p.gender, p.dob "
            "FROM encounters e JOIN patients p ON p.id = e.patient_id "
            f"WHERE {' AND '.join(clauses)} ORDER BY e.id DESC", params)


class VitalsService(BaseService):
    table: ClassVar[str] = "vitals"
    permission_prefix: ClassVar[str] = "clinical"
    title_column: ClassVar[str] = "id"
    default_sort: ClassVar[str] = "taken_at"
    fields: ClassVar[tuple[Field, ...]] = (
        Field("encounter_id", "Encounter", "integer", required=True),
        Field("temperature_c", "Temperature (C)", "number", minimum=30, maximum=45),
        Field("pulse", "Pulse", "integer", minimum=20, maximum=250),
        Field("resp_rate", "Respiratory rate", "integer", minimum=4, maximum=80),
        Field("bp_systolic", "BP systolic", "integer", minimum=50, maximum=260),
        Field("bp_diastolic", "BP diastolic", "integer", minimum=20, maximum=180),
        Field("weight_kg", "Weight (kg)", "number", minimum=0.2, maximum=400),
        Field("height_cm", "Height (cm)", "number", minimum=20, maximum=260),
        Field("spo2", "SpO2 (%)", "integer", minimum=40, maximum=100),
        Field("glucose_mg_dl", "Glucose (mg/dL)", "number", minimum=10, maximum=1200),
        Field("head_cm", "Head circumference (cm)", "number", minimum=15, maximum=70),
        Field("notes", "Notes", "text", max_len=500),
    )

    def record(self, data: dict[str, Any]) -> int:
        self._check("create")
        payload = self._validate(data)
        if not self.db.exists("encounters", "id = ?", (int(payload["encounter_id"]),)):
            raise NotFoundError("That encounter does not exist")
        bmi = validate_bmi_inputs(payload.get("weight_kg"), payload.get("height_cm"))
        if bmi is not None:
            payload["bmi"] = float(bmi)
        for key in ("temperature_c", "weight_kg", "height_cm", "glucose_mg_dl"):
            value = payload.get(key)
            if value is not None:
                payload[key] = float(value)
        payload["taken_at"] = to_iso(today())
        payload["taken_by"] = self.ctx.user_id
        row_id = self.db.insert(self.table, payload)
        self._audit("recorded", row_id, summary=f"Vitals for encounter "
                                                f"#{payload['encounter_id']}")
        return row_id

    def for_encounter(self, encounter_id: int) -> list[dict[str, Any]]:
        self._check("view")
        return self.db.query("SELECT * FROM vitals WHERE encounter_id = ? "
                             "ORDER BY taken_at DESC, id DESC", (int(encounter_id),))

    def latest_for_patient(self, patient_id: int) -> dict[str, Any] | None:
        self._check("view")
        return self.db.query_one(
            "SELECT v.* FROM vitals v JOIN encounters e ON e.id = v.encounter_id "
            "WHERE e.patient_id = ? ORDER BY v.taken_at DESC, v.id DESC LIMIT 1",
            (int(patient_id),))

    @staticmethod
    def flags(vitals: dict[str, Any]) -> list[str]:
        """Clinical red flags surfaced on the encounter screen."""
        out: list[str] = []
        checks = (
            ("temperature_c", 38.0, None, "Fever"),
            ("temperature_c", None, 35.5, "Low temperature"),
            ("pulse", 100, None, "Tachycardia"),
            ("pulse", None, 60, "Bradycardia"),
            ("bp_systolic", 140, None, "High systolic BP"),
            ("bp_systolic", None, 90, "Low systolic BP"),
            ("bp_diastolic", 90, None, "High diastolic BP"),
            ("spo2", None, 94, "Low oxygen saturation"),
            ("resp_rate", 22, None, "Fast breathing"),
            ("glucose_mg_dl", 200, None, "High glucose"),
            ("glucose_mg_dl", None, 70, "Low glucose"),
            ("bmi", 30, None, "Obese range BMI"),
            ("bmi", None, 18.5, "Underweight BMI"),
        )
        for key, high, low, label in checks:
            value = vitals.get(key)
            if value is None:
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if (high is not None and number >= high) or (low is not None and number <= low):
                out.append(label)
        return out


class PrescriptionService(BaseService):
    table: ClassVar[str] = "prescriptions"
    permission_prefix: ClassVar[str] = "clinical"
    title_column: ClassVar[str] = "rx_no"
    search_columns: ClassVar[tuple[str, ...]] = ("rx_no", "diagnosis", "instructions")
    default_sort: ClassVar[str] = "issued_at"
    fields: ClassVar[tuple[Field, ...]] = (
        Field("patient_id", "Patient", "integer", required=True),
        Field("encounter_id", "Encounter", "integer"),
        Field("instructions", "Instructions", "multiline"),
        Field("diagnosis", "Diagnosis", "text", max_len=300),
    )

    def issue(self, header: dict[str, Any],
              items: list[dict[str, Any]]) -> int:
        """Write a prescription with its medicine lines in one transaction."""
        self.ctx.require("clinical.prescribe", what="issue a prescription")
        payload = self._validate(header)
        if not self.db.exists("patients", "id = ?", (int(payload["patient_id"]),)):
            raise NotFoundError("That patient does not exist")
        if not items:
            raise ValidationError("Add at least one medicine", field="items",
                                  user_message="A prescription needs at least one medicine.")
        clean_items = [self._validate_item(i, n) for n, i in enumerate(items, start=1)]

        payload["rx_no"] = self.db.next_sequence(
            f"rx_{today().year}{today().month:02d}",
            prefix=f"RX{today().strftime('%y%m')}-", padding=4)
        payload["issued_at"] = to_iso(today())
        payload["prescriber_id"] = payload.get("prescriber_id") or self.ctx.user_id
        payload["status"] = "issued"
        with self.db.transaction():
            row_id = self.db.insert(self.table, payload)
            for order, item in enumerate(clean_items):
                item["prescription_id"] = row_id
                item["sort_order"] = order
                self.db.insert("prescription_items", item)
        self._audit("issued", row_id,
                    summary=f"Prescription {payload['rx_no']} ({len(clean_items)} item(s))")
        return row_id

    def _validate_item(self, item: dict[str, Any], position: int) -> dict[str, Any]:
        name = (item.get("medicine_name") or "").strip()
        if not name:
            raise ValidationError(f"Medicine #{position} has no name",
                                  field="medicine_name")
        quantity = validate_range(item.get("quantity"), field="quantity",
                                  minimum=0, maximum=100000, allow_empty=True)
        duration = validate_range(item.get("duration_days"), field="duration_days",
                                  minimum=0, maximum=3650, allow_empty=True)
        frequency = item.get("frequency")
        if frequency and frequency not in FREQUENCIES:
            # Free text is allowed ( Urdu instructions ) but capped in length.
            if len(str(frequency)) > 60:
                raise ValidationError("Frequency text is too long", field="frequency")
        route = item.get("route")
        if route:
            validate_choice(route, ROUTES, field="route")
        return {
            "product_id": item.get("product_id"),
            "medicine_name": name[:200],
            "generic_name": (item.get("generic_name") or None),
            "dosage": (item.get("dosage") or None),
            "frequency": frequency,
            "duration_days": None if duration is None else int(duration),
            "quantity": 0 if quantity is None else int(quantity),
            "route": route,
            "instructions": (str(item["instructions"])[:500]
                             if item.get("instructions") else None),
        }

    def items(self, prescription_id: int) -> list[dict[str, Any]]:
        self._check("view")
        return self.db.query(
            "SELECT * FROM prescription_items WHERE prescription_id = ? "
            "ORDER BY sort_order, id", (int(prescription_id),))

    def for_patient(self, patient_id: int, *, limit: int = 50) -> list[dict[str, Any]]:
        self._check("view")
        return self.db.query(
            "SELECT * FROM prescriptions WHERE patient_id = ? "
            "ORDER BY issued_at DESC, id DESC LIMIT ?",
            (int(patient_id), max(1, min(limit, 500))))

    def detail(self, prescription_id: int) -> dict[str, Any]:
        self._check("view")
        header = self.db.query_one(
            "SELECT r.*, p.mr_number, p.first_name, p.last_name, p.gender, p.dob, "
            "u.display_name AS prescriber_name FROM prescriptions r "
            "JOIN patients p ON p.id = r.patient_id "
            "LEFT JOIN users u ON u.id = r.prescriber_id WHERE r.id = ?",
            (int(prescription_id),))
        if header is None:
            raise NotFoundError(f"Prescription #{prescription_id} does not exist")
        header["items"] = self.items(int(prescription_id))
        return header

    def mark_dispensed(self, prescription_id: int, *, partial: bool = False) -> int:
        self.ctx.require("pharmacy.dispense", what="dispense a prescription")
        status = "partially_dispensed" if partial else "dispensed"
        with self.db.transaction():
            changed = self.db.update(self.table, int(prescription_id), {
                "status": status,
                "dispensed_at": to_iso(today()) if not partial else None,
            })
        self._audit("dispensed", prescription_id, summary=f"Prescription "
                                                          f"#{prescription_id} {status}")
        return changed

    def cancel(self, prescription_id: int, reason: str) -> int:
        self._check("edit")
        with self.db.transaction():
            changed = self.db.update(self.table, int(prescription_id), {
                "status": "cancelled",
                "instructions": ((reason or "cancelled")[:MAX_NOTE_LEN]),
            })
        self._audit("cancelled", prescription_id, severity="WARNING",
                    summary=f"Prescription #{prescription_id} cancelled")
        return changed
