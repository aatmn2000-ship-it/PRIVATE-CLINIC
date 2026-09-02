-- ===========================================================================
-- Shifa Clinic Suite - initial schema (version 1)
--
-- Conventions
--   * Amounts are INTEGER paisa (1 PKR = 100 paisa). No REAL money, ever.
--   * Timestamps are ISO-8601 TEXT with an explicit UTC offset.
--   * Dates are ISO-8601 TEXT (YYYY-MM-DD) so they sort correctly.
--   * Columns ending in _enc hold AES-GCM ciphertext produced by the key vault.
--   * Every mutable table has created_at / updated_at maintained by triggers.
-- ===========================================================================

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------------
-- Application metadata & sequences
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS app_meta (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS sequences (
    name       TEXT PRIMARY KEY,
    prefix     TEXT NOT NULL DEFAULT '',
    last_value INTEGER NOT NULL DEFAULT 0,
    padding    INTEGER NOT NULL DEFAULT 5
);

CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT,
    category   TEXT NOT NULL DEFAULT 'general',
    updated_at TEXT,
    updated_by INTEGER
);

-- ---------------------------------------------------------------------------
-- Security: roles, permissions, users, sessions, audit
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS roles (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    key         TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    description TEXT,
    is_system   INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT,
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS permissions (
    key         TEXT PRIMARY KEY,
    module      TEXT NOT NULL,
    description TEXT NOT NULL,
    created_at  TEXT
);

CREATE TABLE IF NOT EXISTS role_permissions (
    role_id         INTEGER NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
    permission_key  TEXT NOT NULL REFERENCES permissions(key) ON DELETE CASCADE,
    granted_at      TEXT,
    PRIMARY KEY (role_id, permission_key)
);

CREATE TABLE IF NOT EXISTS users (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    username            TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name        TEXT NOT NULL,
    password_hash       TEXT NOT NULL,
    algorithm           TEXT NOT NULL DEFAULT 'scrypt',
    role_id             INTEGER NOT NULL REFERENCES roles(id),
    is_active           INTEGER NOT NULL DEFAULT 1,
    is_owner            INTEGER NOT NULL DEFAULT 0,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    failed_attempts     INTEGER NOT NULL DEFAULT 0,
    locked_until        TEXT,
    last_login_at       TEXT,
    last_login_host     TEXT,
    password_changed_at TEXT,
    phone_enc           TEXT,
    email               TEXT,
    signature_text      TEXT,
    created_at          TEXT,
    updated_at          TEXT
);
CREATE INDEX IF NOT EXISTS idx_users_role ON users(role_id);
CREATE INDEX IF NOT EXISTS idx_users_active ON users(is_active);

CREATE TABLE IF NOT EXISTS user_preferences (
    user_id     INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    theme       TEXT,
    language    TEXT,
    home_module TEXT,
    ui_json     TEXT,
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    id           TEXT PRIMARY KEY,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    workstation  TEXT,
    host_address TEXT,
    started_at   TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    ended_at     TEXT,
    end_reason   TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id, started_at);

CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          TEXT NOT NULL,
    user_id     INTEGER,
    username    TEXT,
    action      TEXT NOT NULL,
    entity      TEXT,
    entity_id   TEXT,
    summary     TEXT,
    severity    TEXT NOT NULL DEFAULT 'INFO',
    host        TEXT,
    ip_address  TEXT,
    module      TEXT,
    details     TEXT,
    hash_chain  TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_at ON audit_log(at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_log(user_id, at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_log(entity, entity_id);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_log(action);

-- ---------------------------------------------------------------------------
-- Patients
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS patients (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    mr_number           TEXT NOT NULL UNIQUE,
    first_name          TEXT NOT NULL,
    last_name           TEXT,
    father_husband_name TEXT,
    gender              TEXT NOT NULL DEFAULT 'male'
                        CHECK (gender IN ('male','female','other','unknown')),
    dob                 TEXT,
    age_years           INTEGER,
    blood_group         TEXT CHECK (blood_group IN
                        ('A+','A-','B+','B-','AB+','AB-','O+','O-','unknown')),
    marital_status      TEXT CHECK (marital_status IN
                        ('single','married','divorced','widowed','unknown')),
    cnic_enc            TEXT,
    cnic_last4          TEXT,
    phone_enc           TEXT,
    alt_phone_enc       TEXT,
    email               TEXT,
    address_enc         TEXT,
    city                TEXT,
    emergency_name      TEXT,
    emergency_phone_enc TEXT,
    allergies           TEXT,
    chronic_conditions  TEXT,
    family_history      TEXT,
    insurance_provider  TEXT,
    insurance_number    TEXT,
    photo_path          TEXT,
    occupation          TEXT,
    referred_by         TEXT,
    registered_by       INTEGER REFERENCES users(id),
    balance_paisa       INTEGER NOT NULL DEFAULT 0,
    visit_count         INTEGER NOT NULL DEFAULT 0,
    last_visit_at       TEXT,
    is_archived         INTEGER NOT NULL DEFAULT 0,
    row_version         INTEGER NOT NULL DEFAULT 1,
    created_at          TEXT,
    updated_at          TEXT
);
CREATE INDEX IF NOT EXISTS idx_patients_name ON patients(first_name, last_name);
CREATE INDEX IF NOT EXISTS idx_patients_phone4 ON patients(cnic_last4);
CREATE INDEX IF NOT EXISTS idx_patients_city ON patients(city);
CREATE INDEX IF NOT EXISTS idx_patients_created ON patients(created_at DESC);

CREATE TABLE IF NOT EXISTS patient_documents (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id  INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    doc_type    TEXT NOT NULL DEFAULT 'other',
    title       TEXT NOT NULL,
    file_path   TEXT NOT NULL,
    sha256      TEXT,
    size_bytes  INTEGER,
    notes       TEXT,
    uploaded_by INTEGER REFERENCES users(id),
    created_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_patdocs_patient ON patient_documents(patient_id);

-- ---------------------------------------------------------------------------
-- Clinical: encounters, vitals, diagnoses, prescriptions
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS encounters (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    encounter_no    TEXT NOT NULL UNIQUE,
    patient_id      INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    encounter_type  TEXT NOT NULL DEFAULT 'OPD'
                    CHECK (encounter_type IN ('OPD','IPD','EMG','FOLLOWUP','TELE','PROC')),
    doctor_id       INTEGER REFERENCES users(id),
    visit_date      TEXT NOT NULL,
    started_at      TEXT,
    ended_at        TEXT,
    chief_complaint TEXT,
    history         TEXT,
    examination     TEXT,
    diagnosis_text  TEXT,
    icd_codes       TEXT,
    plan            TEXT,
    advice          TEXT,
    notes_enc       TEXT,
    status          TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open','completed','cancelled')),
    follow_up_date  TEXT,
    fee_paisa       INTEGER NOT NULL DEFAULT 0,
    row_version     INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT,
    updated_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_enc_patient ON encounters(patient_id, visit_date DESC);
CREATE INDEX IF NOT EXISTS idx_enc_doctor ON encounters(doctor_id, visit_date DESC);
CREATE INDEX IF NOT EXISTS idx_enc_date ON encounters(visit_date DESC);

CREATE TABLE IF NOT EXISTS vitals (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    encounter_id   INTEGER NOT NULL REFERENCES encounters(id) ON DELETE CASCADE,
    taken_at       TEXT NOT NULL,
    taken_by       INTEGER REFERENCES users(id),
    temperature_c  REAL,
    pulse          INTEGER,
    resp_rate      INTEGER,
    bp_systolic    INTEGER,
    bp_diastolic   INTEGER,
    weight_kg      REAL,
    height_cm      REAL,
    bmi            REAL,
    spo2           INTEGER,
    glucose_mg_dl  REAL,
    head_cm        REAL,
    notes          TEXT,
    created_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_vitals_enc ON vitals(encounter_id, taken_at DESC);

CREATE TABLE IF NOT EXISTS prescriptions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    rx_no          TEXT NOT NULL UNIQUE,
    patient_id     INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    encounter_id   INTEGER REFERENCES encounters(id) ON DELETE SET NULL,
    prescriber_id  INTEGER REFERENCES users(id),
    issued_at      TEXT NOT NULL,
    instructions   TEXT,
    diagnosis      TEXT,
    status         TEXT NOT NULL DEFAULT 'issued'
                   CHECK (status IN ('issued','partially_dispensed','dispensed','cancelled')),
    dispensed_at   TEXT,
    row_version    INTEGER NOT NULL DEFAULT 1,
    created_at     TEXT,
    updated_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_rx_patient ON prescriptions(patient_id, issued_at DESC);

CREATE TABLE IF NOT EXISTS prescription_items (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    prescription_id  INTEGER NOT NULL REFERENCES prescriptions(id) ON DELETE CASCADE,
    product_id       INTEGER,
    medicine_name    TEXT NOT NULL,
    generic_name     TEXT,
    dosage           TEXT,
    frequency        TEXT,
    duration_days    INTEGER,
    quantity         INTEGER NOT NULL DEFAULT 0,
    route            TEXT,
    instructions     TEXT,
    dispensed_qty    INTEGER NOT NULL DEFAULT 0,
    sort_order       INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_rxitems_rx ON prescription_items(prescription_id);

-- ---------------------------------------------------------------------------
-- Appointments & OPD queue
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS doctors (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER REFERENCES users(id) ON DELETE SET NULL,
    full_name       TEXT NOT NULL,
    qualification   TEXT,
    specialization  TEXT,
    pmdc_no         TEXT,
    consultation_fee_paisa INTEGER NOT NULL DEFAULT 0,
    followup_fee_paisa     INTEGER NOT NULL DEFAULT 0,
    color           TEXT,
    is_active       INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT,
    updated_at      TEXT
);

CREATE TABLE IF NOT EXISTS clinic_schedules (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    doctor_id     INTEGER NOT NULL REFERENCES doctors(id) ON DELETE CASCADE,
    weekday       INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    start_time    TEXT NOT NULL,
    end_time      TEXT NOT NULL,
    slot_minutes  INTEGER NOT NULL DEFAULT 15,
    max_patients  INTEGER NOT NULL DEFAULT 0,
    is_active     INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT,
    UNIQUE (doctor_id, weekday, start_time)
);

CREATE TABLE IF NOT EXISTS clinic_holidays (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    holiday     TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    created_at  TEXT
);

CREATE TABLE IF NOT EXISTS appointments (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    appt_no         TEXT NOT NULL UNIQUE,
    patient_id      INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    doctor_id       INTEGER NOT NULL REFERENCES doctors(id),
    scheduled_at    TEXT NOT NULL,
    duration_min    INTEGER NOT NULL DEFAULT 15,
    reason          TEXT,
    status          TEXT NOT NULL DEFAULT 'booked'
                    CHECK (status IN ('booked','checked_in','in_consultation','completed',
                                      'cancelled','no_show','rescheduled')),
    token_no        INTEGER,
    checked_in_at   TEXT,
    started_at      TEXT,
    completed_at    TEXT,
    cancel_reason   TEXT,
    source          TEXT NOT NULL DEFAULT 'walk_in'
                    CHECK (source IN ('walk_in','phone','online','referral','followup')),
    is_followup     INTEGER NOT NULL DEFAULT 0,
    fee_paisa       INTEGER NOT NULL DEFAULT 0,
    fee_paid_paisa  INTEGER NOT NULL DEFAULT 0,
    encounter_id    INTEGER REFERENCES encounters(id) ON DELETE SET NULL,
    created_by      INTEGER REFERENCES users(id),
    row_version     INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT,
    updated_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_appt_sched ON appointments(scheduled_at);
CREATE INDEX IF NOT EXISTS idx_appt_doctor_day ON appointments(doctor_id, scheduled_at);
CREATE INDEX IF NOT EXISTS idx_appt_status ON appointments(status, scheduled_at);
CREATE INDEX IF NOT EXISTS idx_appt_patient ON appointments(patient_id, scheduled_at DESC);

-- ---------------------------------------------------------------------------
-- Service catalogue, invoicing & payments
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS service_catalog (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    code          TEXT NOT NULL UNIQUE,
    name          TEXT NOT NULL,
    category      TEXT NOT NULL DEFAULT 'consultation',
    description   TEXT,
    unit_price_paisa INTEGER NOT NULL DEFAULT 0,
    cost_paisa    INTEGER NOT NULL DEFAULT 0,
    tax_pct       REAL NOT NULL DEFAULT 0,
    is_active     INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT,
    updated_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_services_category ON service_catalog(category, is_active);

CREATE TABLE IF NOT EXISTS invoices (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_no        TEXT NOT NULL UNIQUE,
    patient_id        INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    encounter_id      INTEGER REFERENCES encounters(id) ON DELETE SET NULL,
    invoice_date      TEXT NOT NULL,
    due_date          TEXT,
    subtotal_paisa    INTEGER NOT NULL DEFAULT 0,
    discount_pct      REAL NOT NULL DEFAULT 0,
    discount_paisa    INTEGER NOT NULL DEFAULT 0,
    tax_pct           REAL NOT NULL DEFAULT 0,
    tax_paisa         INTEGER NOT NULL DEFAULT 0,
    grand_total_paisa INTEGER NOT NULL DEFAULT 0,
    paid_paisa        INTEGER NOT NULL DEFAULT 0,
    balance_paisa     INTEGER NOT NULL DEFAULT 0,
    status            TEXT NOT NULL DEFAULT 'unpaid'
                      CHECK (status IN ('unpaid','partial','paid','cancelled','refunded')),
    notes             TEXT,
    created_by        INTEGER REFERENCES users(id),
    row_version       INTEGER NOT NULL DEFAULT 1,
    created_at        TEXT,
    updated_at        TEXT
);
CREATE INDEX IF NOT EXISTS idx_inv_patient ON invoices(patient_id, invoice_date DESC);
CREATE INDEX IF NOT EXISTS idx_inv_date ON invoices(invoice_date DESC);
CREATE INDEX IF NOT EXISTS idx_inv_status ON invoices(status);

CREATE TABLE IF NOT EXISTS invoice_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id      INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    description     TEXT NOT NULL,
    category        TEXT NOT NULL DEFAULT 'service',
    quantity        REAL NOT NULL DEFAULT 1,
    unit_price_paisa INTEGER NOT NULL DEFAULT 0,
    discount_paisa  INTEGER NOT NULL DEFAULT 0,
    tax_paisa       INTEGER NOT NULL DEFAULT 0,
    line_total_paisa INTEGER NOT NULL DEFAULT 0,
    ref_type        TEXT,
    ref_id          INTEGER,
    sort_order      INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_invitems_inv ON invoice_items(invoice_id);

CREATE TABLE IF NOT EXISTS payments (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_no    TEXT NOT NULL UNIQUE,
    invoice_id    INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    amount_paisa  INTEGER NOT NULL CHECK (amount_paisa > 0),
    method        TEXT NOT NULL DEFAULT 'cash'
                  CHECK (method IN ('cash','card','bank_transfer','mobile_wallet',
                                    'cheque','insurance','credit','other')),
    txn_ref       TEXT,
    paid_at       TEXT NOT NULL,
    received_by   INTEGER REFERENCES users(id),
    notes         TEXT,
    is_refund     INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_payments_inv ON payments(invoice_id);
CREATE INDEX IF NOT EXISTS idx_payments_date ON payments(paid_at DESC);

-- ---------------------------------------------------------------------------
-- Pharmacy / inventory
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS suppliers (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL UNIQUE,
    contact_person  TEXT,
    phone           TEXT,
    email           TEXT,
    address         TEXT,
    ntn             TEXT,
    drug_license_no TEXT,
    opening_balance_paisa INTEGER NOT NULL DEFAULT 0,
    payment_terms_days INTEGER NOT NULL DEFAULT 30,
    is_active       INTEGER NOT NULL DEFAULT 1,
    notes           TEXT,
    created_at      TEXT,
    updated_at      TEXT
);

CREATE TABLE IF NOT EXISTS products (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    sku             TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL,
    generic_name    TEXT,
    category        TEXT NOT NULL DEFAULT 'medicine',
    dosage_form     TEXT,
    strength        TEXT,
    pack_size       INTEGER NOT NULL DEFAULT 1,
    unit            TEXT NOT NULL DEFAULT 'unit',
    purchase_price_paisa INTEGER NOT NULL DEFAULT 0,
    sale_price_paisa     INTEGER NOT NULL DEFAULT 0,
    tax_pct         REAL NOT NULL DEFAULT 0,
    reorder_level   INTEGER NOT NULL DEFAULT 10,
    expiry_alert_days INTEGER NOT NULL DEFAULT 90,
    requires_rx     INTEGER NOT NULL DEFAULT 0,
    is_controlled   INTEGER NOT NULL DEFAULT 0,
    rack_location   TEXT,
    barcode         TEXT,
    stock_qty       REAL NOT NULL DEFAULT 0,
    is_active       INTEGER NOT NULL DEFAULT 1,
    row_version     INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT,
    updated_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_products_name ON products(name);
CREATE INDEX IF NOT EXISTS idx_products_category ON products(category, is_active);
CREATE INDEX IF NOT EXISTS idx_products_generic ON products(generic_name);

CREATE TABLE IF NOT EXISTS stock_batches (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id     INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    batch_no       TEXT NOT NULL,
    expiry_date    TEXT,
    qty_received   REAL NOT NULL DEFAULT 0,
    qty_remaining  REAL NOT NULL DEFAULT 0,
    unit_cost_paisa INTEGER NOT NULL DEFAULT 0,
    supplier_id    INTEGER REFERENCES suppliers(id),
    grn_no         TEXT,
    received_at    TEXT NOT NULL,
    is_quarantined INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT,
    UNIQUE (product_id, batch_no, expiry_date)
);
CREATE INDEX IF NOT EXISTS idx_batches_expiry ON stock_batches(expiry_date);
CREATE INDEX IF NOT EXISTS idx_batches_product ON stock_batches(product_id, expiry_date);

CREATE TABLE IF NOT EXISTS stock_movements (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id     INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    batch_id       INTEGER REFERENCES stock_batches(id) ON DELETE SET NULL,
    movement_type  TEXT NOT NULL
                   CHECK (movement_type IN ('IN','OUT','ADJUST','EXPIRE','RETURN','DAMAGE','TRANSFER')),
    quantity       REAL NOT NULL,
    unit_cost_paisa INTEGER NOT NULL DEFAULT 0,
    ref_type       TEXT,
    ref_id         INTEGER,
    reason         TEXT,
    moved_at       TEXT NOT NULL,
    moved_by       INTEGER REFERENCES users(id),
    created_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_movements_product ON stock_movements(product_id, moved_at DESC);
CREATE INDEX IF NOT EXISTS idx_movements_date ON stock_movements(moved_at DESC);

CREATE TABLE IF NOT EXISTS purchase_orders (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    po_no         TEXT NOT NULL UNIQUE,
    supplier_id   INTEGER NOT NULL REFERENCES suppliers(id),
    order_date    TEXT NOT NULL,
    expected_date TEXT,
    status        TEXT NOT NULL DEFAULT 'draft'
                  CHECK (status IN ('draft','ordered','partial','received','cancelled')),
    subtotal_paisa INTEGER NOT NULL DEFAULT 0,
    tax_paisa     INTEGER NOT NULL DEFAULT 0,
    total_paisa   INTEGER NOT NULL DEFAULT 0,
    notes         TEXT,
    created_by    INTEGER REFERENCES users(id),
    created_at    TEXT,
    updated_at    TEXT
);

CREATE TABLE IF NOT EXISTS purchase_order_items (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    po_id         INTEGER NOT NULL REFERENCES purchase_orders(id) ON DELETE CASCADE,
    product_id    INTEGER NOT NULL REFERENCES products(id),
    quantity      REAL NOT NULL DEFAULT 0,
    unit_cost_paisa INTEGER NOT NULL DEFAULT 0,
    line_total_paisa INTEGER NOT NULL DEFAULT 0,
    received_qty  REAL NOT NULL DEFAULT 0,
    batch_no      TEXT,
    expiry_date   TEXT,
    created_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_poitems_po ON purchase_order_items(po_id);

-- ---------------------------------------------------------------------------
-- Laboratory
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS lab_panels (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    code          TEXT NOT NULL UNIQUE,
    name          TEXT NOT NULL,
    category      TEXT NOT NULL DEFAULT 'biochemistry',
    sample_type   TEXT,
    price_paisa   INTEGER NOT NULL DEFAULT 0,
    turnaround_h  INTEGER NOT NULL DEFAULT 24,
    components    TEXT,
    ref_range     TEXT,
    unit          TEXT,
    is_active     INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT,
    updated_at    TEXT
);

CREATE TABLE IF NOT EXISTS lab_tests (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    test_no         TEXT NOT NULL UNIQUE,
    patient_id      INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    encounter_id    INTEGER REFERENCES encounters(id) ON DELETE SET NULL,
    panel_id        INTEGER REFERENCES lab_panels(id),
    test_name       TEXT NOT NULL,
    ordered_by      INTEGER REFERENCES users(id),
    ordered_at      TEXT NOT NULL,
    sample_collected_at TEXT,
    sample_type     TEXT,
    priority        TEXT NOT NULL DEFAULT 'routine'
                    CHECK (priority IN ('routine','urgent','stat')),
    status          TEXT NOT NULL DEFAULT 'ordered'
                    CHECK (status IN ('ordered','collected','in_process','reported','cancelled')),
    result_value    TEXT,
    result_numeric  REAL,
    result_unit     TEXT,
    ref_range       TEXT,
    is_abnormal     INTEGER NOT NULL DEFAULT 0,
    interpretation  TEXT,
    reported_by     INTEGER REFERENCES users(id),
    reported_at     TEXT,
    price_paisa     INTEGER NOT NULL DEFAULT 0,
    billed          INTEGER NOT NULL DEFAULT 0,
    invoice_id      INTEGER REFERENCES invoices(id) ON DELETE SET NULL,
    row_version     INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT,
    updated_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_lab_patient ON lab_tests(patient_id, ordered_at DESC);
CREATE INDEX IF NOT EXISTS idx_lab_status ON lab_tests(status, ordered_at DESC);

-- ---------------------------------------------------------------------------
-- Accounts, expenses, ledger
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS accounts_ledger (
    account_code  TEXT PRIMARY KEY,
    account_name  TEXT NOT NULL,
    account_type  TEXT NOT NULL
                  CHECK (account_type IN ('asset','liability','equity','income','expense')),
    parent_code   TEXT REFERENCES accounts_ledger(account_code),
    is_system     INTEGER NOT NULL DEFAULT 0,
    is_active     INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT
);

CREATE TABLE IF NOT EXISTS ledger_entries (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_date    TEXT NOT NULL,
    account_code  TEXT NOT NULL REFERENCES accounts_ledger(account_code),
    description   TEXT NOT NULL,
    debit_paisa   INTEGER NOT NULL DEFAULT 0,
    credit_paisa  INTEGER NOT NULL DEFAULT 0,
    ref_type      TEXT,
    ref_id        INTEGER,
    created_by    INTEGER REFERENCES users(id),
    created_at    TEXT,
    CHECK (debit_paisa = 0 OR credit_paisa = 0)
);
CREATE INDEX IF NOT EXISTS idx_ledger_date ON ledger_entries(entry_date DESC);
CREATE INDEX IF NOT EXISTS idx_ledger_account ON ledger_entries(account_code, entry_date DESC);

CREATE TABLE IF NOT EXISTS expenses (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    expense_no    TEXT NOT NULL UNIQUE,
    category      TEXT NOT NULL,
    description   TEXT NOT NULL,
    amount_paisa  INTEGER NOT NULL CHECK (amount_paisa > 0),
    expense_date  TEXT NOT NULL,
    payment_method TEXT NOT NULL DEFAULT 'cash',
    vendor        TEXT,
    account_code  TEXT REFERENCES accounts_ledger(account_code),
    receipt_path  TEXT,
    approved_by   INTEGER REFERENCES users(id),
    created_by    INTEGER REFERENCES users(id),
    notes         TEXT,
    created_at    TEXT,
    updated_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_expenses_date ON expenses(expense_date DESC);
CREATE INDEX IF NOT EXISTS idx_expenses_cat ON expenses(category, expense_date DESC);

-- ---------------------------------------------------------------------------
-- Staff & payroll
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS staff (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    staff_no        TEXT NOT NULL UNIQUE,
    user_id         INTEGER REFERENCES users(id) ON DELETE SET NULL,
    full_name       TEXT NOT NULL,
    father_name     TEXT,
    cnic_enc        TEXT,
    gender          TEXT NOT NULL DEFAULT 'male'
                    CHECK (gender IN ('male','female','other')),
    dob             TEXT,
    designation     TEXT NOT NULL,
    department      TEXT,
    qualification   TEXT,
    phone_enc       TEXT,
    email           TEXT,
    address         TEXT,
    join_date       TEXT NOT NULL,
    leave_date      TEXT,
    basic_salary_paisa INTEGER NOT NULL DEFAULT 0,
    allowances_paisa   INTEGER NOT NULL DEFAULT 0,
    deductions_paisa   INTEGER NOT NULL DEFAULT 0,
    bank_name       TEXT,
    bank_account_enc TEXT,
    emergency_contact TEXT,
    is_active       INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT,
    updated_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_staff_active ON staff(is_active, designation);

CREATE TABLE IF NOT EXISTS staff_attendance (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    staff_id    INTEGER NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
    work_date   TEXT NOT NULL,
    check_in    TEXT,
    check_out   TEXT,
    status      TEXT NOT NULL DEFAULT 'present'
                CHECK (status IN ('present','absent','leave','half_day','holiday')),
    hours       REAL,
    overtime_h  REAL NOT NULL DEFAULT 0,
    notes       TEXT,
    created_at  TEXT,
    updated_at  TEXT,
    UNIQUE (staff_id, work_date)
);
CREATE INDEX IF NOT EXISTS idx_attendance_date ON staff_attendance(work_date DESC);

CREATE TABLE IF NOT EXISTS payroll_runs (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    period_year    INTEGER NOT NULL,
    period_month   INTEGER NOT NULL,
    generated_at   TEXT NOT NULL,
    generated_by   INTEGER REFERENCES users(id),
    total_gross_paisa INTEGER NOT NULL DEFAULT 0,
    total_net_paisa   INTEGER NOT NULL DEFAULT 0,
    status         TEXT NOT NULL DEFAULT 'draft'
                   CHECK (status IN ('draft','approved','paid','cancelled')),
    approved_by    INTEGER REFERENCES users(id),
    approved_at    TEXT,
    notes          TEXT,
    created_at     TEXT,
    UNIQUE (period_year, period_month)
);

CREATE TABLE IF NOT EXISTS payroll_slips (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id         INTEGER NOT NULL REFERENCES payroll_runs(id) ON DELETE CASCADE,
    staff_id       INTEGER NOT NULL REFERENCES staff(id),
    basic_paisa    INTEGER NOT NULL DEFAULT 0,
    allowances_paisa INTEGER NOT NULL DEFAULT 0,
    overtime_paisa INTEGER NOT NULL DEFAULT 0,
    deductions_paisa INTEGER NOT NULL DEFAULT 0,
    tax_paisa      INTEGER NOT NULL DEFAULT 0,
    net_paisa      INTEGER NOT NULL DEFAULT 0,
    paid_at        TEXT,
    method         TEXT,
    created_at     TEXT,
    UNIQUE (run_id, staff_id)
);
CREATE INDEX IF NOT EXISTS idx_slips_staff ON payroll_slips(staff_id);

-- ---------------------------------------------------------------------------
-- Resilience: backups, autosave journal, notifications
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS backups (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    filename     TEXT NOT NULL,
    full_path    TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    size_bytes   INTEGER NOT NULL DEFAULT 0,
    sha256       TEXT NOT NULL,
    kind         TEXT NOT NULL DEFAULT 'full'
                 CHECK (kind IN ('full','incremental','pre_restore','pre_upgrade','manual')),
    trigger      TEXT NOT NULL DEFAULT 'manual',
    schema_version INTEGER,
    app_version  TEXT,
    encrypted    INTEGER NOT NULL DEFAULT 0,
    verified     INTEGER NOT NULL DEFAULT 0,
    record_count INTEGER,
    note         TEXT,
    hostname     TEXT
);
CREATE INDEX IF NOT EXISTS idx_backups_created ON backups(created_at DESC);

CREATE TABLE IF NOT EXISTS autosave_journal (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    entity      TEXT NOT NULL,
    entity_id   TEXT,
    session_id  TEXT,
    payload     TEXT NOT NULL,
    saved_at    TEXT NOT NULL,
    recovered   INTEGER NOT NULL DEFAULT 0,
    hostname    TEXT
);
CREATE INDEX IF NOT EXISTS idx_autosave_entity ON autosave_journal(entity, entity_id, saved_at DESC);

CREATE TABLE IF NOT EXISTS notifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER REFERENCES users(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL DEFAULT 'info',
    title       TEXT NOT NULL,
    body        TEXT,
    link_module TEXT,
    is_read     INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id, is_read, created_at DESC);

-- ---------------------------------------------------------------------------
-- Networked workstations
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS workstations (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    host_address  TEXT,
    mac_hint      TEXT,
    role          TEXT NOT NULL DEFAULT 'client',
    paired_at     TEXT NOT NULL,
    last_seen_at  TEXT,
    fingerprint   TEXT,
    is_trusted    INTEGER NOT NULL DEFAULT 1,
    notes         TEXT
);

-- ---------------------------------------------------------------------------
-- updated_at triggers
-- ---------------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_patients_touch AFTER UPDATE ON patients
BEGIN UPDATE patients SET updated_at = strftime('%Y-%m-%dT%H:%M:%S','now','localtime')
      WHERE id = NEW.id; END;

CREATE TRIGGER IF NOT EXISTS trg_encounters_touch AFTER UPDATE ON encounters
BEGIN UPDATE encounters SET updated_at = strftime('%Y-%m-%dT%H:%M:%S','now','localtime')
      WHERE id = NEW.id; END;

CREATE TRIGGER IF NOT EXISTS trg_invoices_touch AFTER UPDATE ON invoices
BEGIN UPDATE invoices SET updated_at = strftime('%Y-%m-%dT%H:%M:%S','now','localtime')
      WHERE id = NEW.id; END;

CREATE TRIGGER IF NOT EXISTS trg_products_touch AFTER UPDATE ON products
BEGIN UPDATE products SET updated_at = strftime('%Y-%m-%dT%H:%M:%S','now','localtime')
      WHERE id = NEW.id; END;

CREATE TRIGGER IF NOT EXISTS trg_appointments_touch AFTER UPDATE ON appointments
BEGIN UPDATE appointments SET updated_at = strftime('%Y-%m-%dT%H:%M:%S','now','localtime')
      WHERE id = NEW.id; END;

-- ---------------------------------------------------------------------------
-- Full text search over patient names for instant type-ahead
-- ---------------------------------------------------------------------------
CREATE VIRTUAL TABLE IF NOT EXISTS patients_fts USING fts5(
    mr_number, first_name, last_name, father_husband_name, city,
    content='patients', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER IF NOT EXISTS trg_patients_fts_ai AFTER INSERT ON patients BEGIN
    INSERT INTO patients_fts(rowid, mr_number, first_name, last_name, father_husband_name, city)
    VALUES (NEW.id, NEW.mr_number, NEW.first_name, COALESCE(NEW.last_name,''),
            COALESCE(NEW.father_husband_name,''), COALESCE(NEW.city,''));
END;

CREATE TRIGGER IF NOT EXISTS trg_patients_fts_ad AFTER DELETE ON patients BEGIN
    INSERT INTO patients_fts(patients_fts, rowid, mr_number, first_name, last_name,
                             father_husband_name, city)
    VALUES ('delete', OLD.id, OLD.mr_number, OLD.first_name, COALESCE(OLD.last_name,''),
            COALESCE(OLD.father_husband_name,''), COALESCE(OLD.city,''));
END;

CREATE TRIGGER IF NOT EXISTS trg_patients_fts_au AFTER UPDATE ON patients BEGIN
    INSERT INTO patients_fts(patients_fts, rowid, mr_number, first_name, last_name,
                             father_husband_name, city)
    VALUES ('delete', OLD.id, OLD.mr_number, OLD.first_name, COALESCE(OLD.last_name,''),
            COALESCE(OLD.father_husband_name,''), COALESCE(OLD.city,''));
    INSERT INTO patients_fts(rowid, mr_number, first_name, last_name, father_husband_name, city)
    VALUES (NEW.id, NEW.mr_number, NEW.first_name, COALESCE(NEW.last_name,''),
            COALESCE(NEW.father_husband_name,''), COALESCE(NEW.city,''));
END;
