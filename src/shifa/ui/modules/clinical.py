"""Consultation: encounters, vitals and prescriptions."""

from __future__ import annotations

from shifa.core.validation import Field
from shifa.ui.modules._base import RecordModule

__all__ = ["ClinicalModule"]


class ClinicalModule(RecordModule):
    id = "clinical"
    service_name = "encounters"
    permission = "clinical"
    columns = {
        "encounter_no": "Encounter",
        "patient_id": "Patient",
        "encounter_type": "Type",
        "visit_date": "Date",
        "chief_complaint": "Complaint",
        "diagnosis_text": "Diagnosis",
        "follow_up_date": "Follow-up",
        "status": "Status",
    }
    form_fields = [
        Field("patient_id", "Patient ID", "integer", required=True),
        Field("encounter_type", "Visit type", "choice",
              choices=("OPD", "IPD", "EMG", "FOLLOWUP", "TELE", "PROC")),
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
    ]

    def create(self, data):
        return self.service.open_encounter(data)
