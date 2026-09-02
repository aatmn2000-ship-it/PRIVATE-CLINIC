"""Appointments, doctor schedules and the OPD queue."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any, ClassVar

from shifa.core.exceptions import DuplicateError, NotFoundError, ValidationError
from shifa.core.timeutil import (
    end_of_day,
    from_db_date,
    from_hhmm,
    from_iso,
    start_of_day,
    to_hhmm,
    to_iso,
    today,
)
from shifa.core.validation import Field, validate_choice
from shifa.services.base import BaseService, ServiceContext

__all__ = ["APPOINTMENT_STATUSES", "AppointmentService", "DoctorService"]

APPOINTMENT_STATUSES = ("booked", "checked_in", "in_consultation", "completed",
                        "cancelled", "no_show", "rescheduled")
ACTIVE_STATUSES = ("booked", "checked_in", "in_consultation")
APPOINTMENT_SOURCES = ("walk_in", "phone", "online", "referral", "followup")


class DoctorService(BaseService):
    table: ClassVar[str] = "doctors"
    permission_prefix: ClassVar[str] = "staff"
    title_column: ClassVar[str] = "full_name"
    search_columns: ClassVar[tuple[str, ...]] = ("full_name", "specialization", "qualification")
    default_sort: ClassVar[str] = "full_name"
    default_sort_dir: ClassVar[str] = "ASC"
    fields: ClassVar[tuple[Field, ...]] = (
        Field("full_name", "Doctor name", "name", required=True),
        Field("qualification", "Qualification", "text", max_len=120),
        Field("specialization", "Specialization", "text", max_len=120),
        Field("pmdc_no", "PMDC registration", "text", max_len=40),
        Field("consultation_fee_paisa", "Consultation fee", "money"),
        Field("followup_fee_paisa", "Follow-up fee", "money"),
        Field("color", "Calendar colour", "text", max_len=9),
    )

    def active(self) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM doctors WHERE is_active = 1 ORDER BY full_name")

    def set_schedule(self, doctor_id: int, weekday: int, start_time: str, end_time: str,
                     slot_minutes: int = 15) -> int:
        """Define (or replace) one weekly clinic slot for a doctor."""
        self.ctx.require("appointments.edit", what="change clinic timings")
        if not 0 <= int(weekday) <= 6:
            raise ValidationError("Weekday must be 0 (Monday) to 6 (Sunday)", field="weekday")
        start, end = from_hhmm(start_time), from_hhmm(end_time)
        if start is None or end is None or end <= start:
            raise ValidationError("End time must be after the start time", field="end_time")
        if not 5 <= int(slot_minutes) <= 240:
            raise ValidationError("Slot length must be between 5 and 240 minutes",
                                  field="slot_minutes")
        if not self.exists(int(doctor_id)):
            raise NotFoundError(f"Doctor #{doctor_id} does not exist")
        with self.db.transaction():
            self.db.execute(
                "DELETE FROM clinic_schedules WHERE doctor_id = ? AND weekday = ?",
                (int(doctor_id), int(weekday)))
            return self.db.insert("clinic_schedules", {
                "doctor_id": int(doctor_id), "weekday": int(weekday),
                "start_time": to_hhmm(start), "end_time": to_hhmm(end),
                "slot_minutes": int(slot_minutes),
            })

    def schedule_for(self, doctor_id: int) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT * FROM clinic_schedules WHERE doctor_id = ? AND is_active = 1 "
            "ORDER BY weekday, start_time", (int(doctor_id),))

    def slots_on(self, doctor_id: int, day: date,
                 slot_minutes: int | None = None) -> list[dict[str, str]]:
        """Concrete bookable slots for a doctor on a given day."""
        day = from_db_date(day) if isinstance(day, str) else day
        schedules = self.db.query(
            "SELECT * FROM clinic_schedules WHERE doctor_id = ? AND weekday = ? "
            "AND is_active = 1", (int(doctor_id), day.weekday()))
        if not schedules:
            return []
        taken = {
            str(from_iso(r["scheduled_at"]).strftime("%H:%M"))
            for r in self.db.query(
                "SELECT scheduled_at FROM appointments WHERE doctor_id = ? AND "
                "date(substr(scheduled_at,1,10)) = ? AND status NOT IN "
                "('cancelled','no_show')", (int(doctor_id), day.isoformat()))
        }
        out: list[dict[str, str]] = []
        for schedule in schedules:
            step = int(slot_minutes or schedule["slot_minutes"] or 15)
            cursor = datetime.combine(day, from_hhmm(schedule["start_time"]) or time(9, 0))
            finish = datetime.combine(day, from_hhmm(schedule["end_time"]) or time(21, 0))
            while cursor < finish:
                label = cursor.strftime("%H:%M")
                out.append({"time": label,
                            "available": "no" if label in taken else "yes"})
                cursor += timedelta(minutes=step)
        return out


class AppointmentService(BaseService):
    table: ClassVar[str] = "appointments"
    permission_prefix: ClassVar[str] = "appointments"
    title_column: ClassVar[str] = "appt_no"
    search_columns: ClassVar[tuple[str, ...]] = ("appt_no", "reason")
    default_sort: ClassVar[str] = "scheduled_at"
    fields: ClassVar[tuple[Field, ...]] = (
        Field("patient_id", "Patient", "integer", required=True),
        Field("doctor_id", "Doctor", "integer", required=True),
        Field("scheduled_at", "Appointment time", "datetime", required=True),
        Field("duration_min", "Duration (minutes)", "integer", minimum=5, maximum=480),
        Field("reason", "Reason", "text", max_len=300),
        Field("source", "Source", "choice", choices=APPOINTMENT_SOURCES),
        Field("fee_paisa", "Fee", "money"),
    )

    def __init__(self, context: ServiceContext) -> None:
        super().__init__(context)
        self.doctors = DoctorService(context)

    # ------------------------------------------------------------------
    def book(self, data: dict[str, Any]) -> int:
        self._check("create")
        payload = self._validate(data)
        scheduled = payload["scheduled_at"]
        if isinstance(scheduled, str):
            scheduled = from_iso(scheduled)
        if scheduled is None:
            raise ValidationError("Appointment time is required", field="scheduled_at")
        payload["scheduled_at"] = to_iso(scheduled)
        payload["duration_min"] = int(payload.get("duration_min") or 15)

        patient_id = int(payload["patient_id"])
        doctor_id = int(payload["doctor_id"])
        if not self.db.exists("patients", "id = ?", (patient_id,)):
            raise NotFoundError("That patient does not exist")
        if not self.db.exists("doctors", "id = ?", (doctor_id,)):
            raise NotFoundError("That doctor does not exist")

        clash = self.find_clash(doctor_id, scheduled, payload["duration_min"])
        if clash:
            raise DuplicateError(
                f"Doctor already booked at {clash['scheduled_at']}",
                details={"conflicting_id": clash["id"]},
                user_message=(f"That slot is already taken (appointment "
                              f"{clash['appt_no']}). Please choose another time."))

        payload["appt_no"] = self._next_number(scheduled)
        payload.setdefault("status", "booked")
        payload.setdefault("source", "walk_in")
        payload["created_by"] = self.ctx.user_id
        payload.setdefault("token_no", self._next_token(scheduled))
        with self.db.transaction():
            row_id = self.db.insert(self.table, payload)
        self._audit("created", row_id, summary=f"Booked {payload['appt_no']}")
        self._after_write(row_id, {"appt_no": payload["appt_no"]}, is_new=True)
        return row_id

    def _next_number(self, when: datetime) -> str:
        return self.db.next_sequence(
            f"appt_{when.year}{when.month:02d}", prefix=f"A{when.strftime('%y%m')}-", padding=4)

    def _next_token(self, when: datetime) -> int:
        day = when.date().isoformat()
        current = self.db.scalar(
            "SELECT COALESCE(MAX(token_no), 0) FROM appointments WHERE "
            "date(substr(scheduled_at,1,10)) = ? AND status NOT IN ('cancelled','no_show')",
            (day,), 0)
        return int(current) + 1

    def find_clash(self, doctor_id: int, when: datetime, duration_min: int,
                   exclude_id: int | None = None) -> dict[str, Any] | None:
        start = when
        finish = when + timedelta(minutes=max(1, int(duration_min)))
        for row in self.db.query(
                "SELECT id, appt_no, scheduled_at, duration_min FROM appointments "
                "WHERE doctor_id = ? AND status NOT IN ('cancelled','no_show') "
                "AND date(substr(scheduled_at,1,10)) = ?",
                (int(doctor_id), start.date().isoformat())):
            existing_start = from_iso(row["scheduled_at"])
            if existing_start is None:
                continue
            existing_end = existing_start + timedelta(
                minutes=int(row["duration_min"] or 15))
            if exclude_id and int(row["id"]) == int(exclude_id):
                continue
            if start < existing_end and existing_start < finish:
                return row
        return None

    # ------------------------------------------------------------------
    def change_status(self, row_id: int, status: str, *, reason: str = "") -> int:
        self._check("edit" if status in ("rescheduled",) else
                    ("cancel" if status in ("cancelled", "no_show") else "checkin"))
        status = validate_choice(status, APPOINTMENT_STATUSES, field="status")
        stamp = to_iso(datetime.now())
        updates: dict[str, Any] = {"status": status}
        if status == "checked_in":
            updates["checked_in_at"] = stamp
        elif status == "in_consultation":
            updates["started_at"] = stamp
        elif status == "completed":
            updates["completed_at"] = stamp
        elif status in ("cancelled", "no_show"):
            updates["cancel_reason"] = (reason or status)[:300]
        with self.db.transaction():
            changed = self.db.update(self.table, int(row_id), updates)
        self._audit("status_changed", row_id, summary=f"Appointment #{row_id} -> {status}",
                    details={"status": status, "reason": reason})
        self._after_write(int(row_id), {"status": status}, is_new=False)
        return changed

    def check_in(self, row_id: int) -> dict[str, Any]:
        self._check("checkin")
        row = self.db.get(self.table, int(row_id))
        if row["status"] in ("completed", "cancelled", "no_show"):
            raise ValidationError(
                f"Cannot check in a {row['status']} appointment",
                user_message="This appointment is already closed.")
        self.change_status(int(row_id), "checked_in")
        return self.db.get(self.table, int(row_id))

    def cancel(self, row_id: int, reason: str) -> int:
        self._check("cancel")
        if not (reason or "").strip():
            raise ValidationError("A cancellation reason is required", field="reason")
        return self.change_status(int(row_id), "cancelled", reason=reason)

    def reschedule(self, row_id: int, new_time: datetime) -> int:
        self._check("edit")
        row = self.db.get(self.table, int(row_id))
        new_time = from_iso(new_time) if isinstance(new_time, str) else new_time
        clash = self.find_clash(int(row["doctor_id"]), new_time,
                                int(row["duration_min"] or 15), exclude_id=int(row_id))
        if clash:
            raise DuplicateError("That slot is already taken",
                                 details={"conflicting_id": clash["id"]},
                                 user_message="That slot is already taken.")
        with self.db.transaction():
            changed = self.db.update(self.table, int(row_id), {
                "scheduled_at": to_iso(new_time), "status": "booked",
                "token_no": self._next_token(new_time), "cancel_reason": None,
            })
        self._audit("rescheduled", row_id, summary=f"Moved to {to_iso(new_time)}")
        return changed

    # ------------------------------------------------------------------
    def for_day(self, day: date | str | None = None, *, doctor_id: int | None = None,
                status: str | None = None) -> list[dict[str, Any]]:
        self._check("view")
        day = from_db_date(day) if isinstance(day, str) else (day or today())
        clauses = ["date(substr(a.scheduled_at,1,10)) = ?"]
        params: list[Any] = [day.isoformat()]
        if doctor_id:
            clauses.append("a.doctor_id = ?")
            params.append(int(doctor_id))
        if status:
            clauses.append("a.status = ?")
            params.append(status)
        return self.db.query(
            "SELECT a.*, p.mr_number, p.first_name, p.last_name, p.gender, p.dob, "
            "d.full_name AS doctor_name FROM appointments a "
            "JOIN patients p ON p.id = a.patient_id "
            "JOIN doctors d ON d.id = a.doctor_id "
            f"WHERE {' AND '.join(clauses)} ORDER BY a.scheduled_at, a.token_no", params)

    def queue(self, day: date | str | None = None) -> list[dict[str, Any]]:
        """Today's OPD queue in token order."""
        self._check("view")
        day = from_db_date(day) if isinstance(day, str) else (day or today())
        return self.db.query(
            "SELECT a.id, a.appt_no, a.token_no, a.scheduled_at, a.status, a.reason, "
            "p.mr_number, p.first_name, p.last_name, p.gender, d.full_name AS doctor_name "
            "FROM appointments a JOIN patients p ON p.id = a.patient_id "
            "JOIN doctors d ON d.id = a.doctor_id "
            "WHERE date(substr(a.scheduled_at,1,10)) = ? AND a.status IN "
            "('booked','checked_in','in_consultation') "
            "ORDER BY a.token_no, a.scheduled_at", (day.isoformat(),))

    def next_waiting(self) -> dict[str, Any] | None:
        rows = self.queue()
        waiting = [r for r in rows if r["status"] == "checked_in"]
        return waiting[0] if waiting else (rows[0] if rows else None)

    def for_patient(self, patient_id: int, *, limit: int = 50) -> list[dict[str, Any]]:
        self._check("view")
        return self.db.query(
            "SELECT a.*, d.full_name AS doctor_name FROM appointments a "
            "JOIN doctors d ON d.id = a.doctor_id WHERE a.patient_id = ? "
            "ORDER BY a.scheduled_at DESC LIMIT ?", (int(patient_id), max(1, min(limit, 500))))

    def followups_due(self, *, days: int = 7) -> list[dict[str, Any]]:
        self._check("view")
        upper = (today() + timedelta(days=max(1, days))).isoformat()
        return self.db.query(
            "SELECT e.id, e.follow_up_date, p.mr_number, p.first_name, p.last_name, "
            "d.full_name AS doctor_name FROM encounters e "
            "JOIN patients p ON p.id = e.patient_id "
            "LEFT JOIN doctors d ON d.id = e.doctor_id "
            "WHERE e.follow_up_date IS NOT NULL AND e.follow_up_date BETWEEN ? AND ? "
            "ORDER BY e.follow_up_date", (today().isoformat(), upper))

    def statistics(self, day: date | str | None = None) -> dict[str, Any]:
        day = from_db_date(day) if isinstance(day, str) else (day or today())
        day_text = day.isoformat()
        by_status = self.db.query(
            "SELECT status, COUNT(*) AS n FROM appointments "
            "WHERE date(substr(scheduled_at,1,10)) = ? GROUP BY status", (day_text,))
        totals = {r["status"]: r["n"] for r in by_status}
        booked = sum(totals.get(s, 0) for s in ("booked", "checked_in", "in_consultation"))
        return {
            "date": day_text,
            "total": int(self.db.scalar(
                "SELECT COUNT(*) FROM appointments WHERE date(substr(scheduled_at,1,10)) = ?",
                (day_text,), 0)),
            "booked": booked,
            "completed": totals.get("completed", 0),
            "cancelled": totals.get("cancelled", 0),
            "no_show": totals.get("no_show", 0),
            "waiting": totals.get("checked_in", 0),
            "revenue_paisa": int(self.db.scalar(
                "SELECT COALESCE(SUM(fee_paid_paisa), 0) FROM appointments "
                "WHERE date(substr(scheduled_at,1,10)) = ?", (day_text,), 0) or 0),
        }

    def is_clinic_day(self, doctor_id: int, day: date) -> bool:
        if self.db.exists("clinic_holidays", "holiday = ?", (day.isoformat(),)):
            return False
        return self.db.exists("clinic_schedules",
                              "doctor_id = ? AND weekday = ? AND is_active = 1",
                              (int(doctor_id), day.weekday()))


def day_bounds(day: date) -> tuple[str, str]:
    """ISO bounds for a whole clinic day (used by reports)."""
    return to_iso(start_of_day(day)), to_iso(end_of_day(day))
