# Shifa Clinic Suite — User Guide

A practical guide to running the clinic day to day. If you have not installed
the software yet, read [INSTALL.md](INSTALL.md) first.

*Clinic owner: Dr. Noor Faraz Afridi · Version 1.0.0 (2026.08.31)*

---

## Contents

1. [Starting and signing in](#starting-and-signing-in)
2. [The main window](#the-main-window)
3. [Keyboard shortcuts](#keyboard-shortcuts)
4. [The thirteen modules](#the-thirteen-modules)
5. [Recording a patient visit](#recording-a-patient-visit)
6. [Autosave: nothing you type is lost](#autosave-nothing-you-type-is-lost)
7. [Backups and restoring](#backups-and-restoring)
8. [English and اردو](#english-and-اردو)
9. [Staff accounts and permissions](#staff-accounts-and-permissions)
10. [The audit trail](#the-audit-trail)
11. [Money, dates and printing](#money-dates-and-printing)
12. [Safe mode and crash reports](#safe-mode-and-crash-reports)
13. [Daily and weekly routine](#daily-and-weekly-routine)

---

## Starting and signing in

Launch the application (desktop shortcut, or the `ShifaClinicSuite` launcher).
A splash screen appears briefly, then the sign-in dialog.

Enter your **username** and **password** and press sign in.

- After **5 failed attempts** the account is temporarily locked out. This is
  deliberate: it slows down anyone guessing passwords at the reception desk.
- The software **locks itself automatically** when nobody touches the keyboard
  for 10 minutes (configurable with `SHIFA_IDLE_LOCK_MINUTES`). Walk back and
  type your password to unlock — your open work is still there.
- Lock it yourself at any moment with **Ctrl+L** before stepping away from a
  shared PC.

Every sign-in is written to the audit trail.

---

## The main window

Three areas:

**Left — the navigation rail.** The thirteen modules, grouped under
**Overview**, **Clinical**, **Finance**, **Administration** and **System**. You
only see the modules your account is allowed to open.

**Centre — the module.** Click a module and it loads.

**Bottom — the status bar.** Six live indicators, left to right:

| Reads | Meaning |
|---|---|
| `Signed in: Dr. Noor Faraz Afridi` | who is working |
| `Module: Patients` | the module in front of you |
| *(module count)* | how many modules are resident in memory |
| `Auto-save: 8s` | how often open work is being journaled |
| `Last backup: …` | when the last backup was written |
| `This computer is the server` / `Connected to server` / `Offline` | network role |

Look at that bar when something feels wrong — it tells you whether you are on
the server, when you were last backed up, and whether autosave is live.

### Only one module is in memory at a time

The application loads a module when you click it and **unloads modules you are
not using**. That is why it starts in a fraction of a second and stays
responsive on an older clinic PC: it never holds all thirteen modules in RAM.
A module you open a second time may take a moment to load again — that is this
behaviour, working as intended.

---

## Keyboard shortcuts

| Keys | Action |
|---|---|
| **Ctrl+1** | Patients |
| **Ctrl+2** | Appointments |
| **Ctrl+3** | Consultation |
| **Ctrl+4** | Billing |
| **Ctrl+5** | Pharmacy |
| **Ctrl+L** | Lock the screen |
| **F5** | Refresh the current module |

Hover over a navigation button to see its shortcut in the tooltip.

---

## The thirteen modules

| Module | Group | What it is for |
|---|---|---|
| **Dashboard** | Overview | Today at a glance: queue, revenue, alerts |
| **Patients** | Clinical | Registration, search and the full patient record |
| **Appointments** | Clinical | Bookings, the OPD queue and doctor timetables |
| **Consultation** | Clinical | Encounters, vitals, diagnoses and prescriptions |
| **Billing** | Finance | Invoices, payments, discounts and refunds |
| **Accounts** | Finance | Expenses, chart of accounts and the ledger |
| **Pharmacy** | Administration | Stock, batches, expiry and dispensing |
| **Laboratory** | Administration | Test orders, results and reporting |
| **Staff & Payroll** | Administration | Staff records, attendance and payroll runs |
| **Reports** | Overview | Revenue, clinical and stock reporting with export |
| **Audit Trail** | System | Tamper-evident history of every action |
| **Backup & Recovery** | System | Backups, verification and restore |
| **Settings** | System | Clinic profile, users, security, network and diagnostics |

Most modules work the same way: a searchable **table** of records on one side,
and a **form** for the record you have selected on the other. Search, pick a
row, edit the form, save.

---

## Recording a patient visit

The everyday flow across four modules:

**1. Patients (Ctrl+1) — register or find the patient.**
Search by name, phone or MR number. New patient? Fill the form and save. Only
**first name** and **gender** are required, so a hurried registration is fast
and the rest can be completed later.

**2. Appointments (Ctrl+2) — book or queue.**
Add the patient to today's OPD queue, or book a future slot against a doctor's
timetable. The Dashboard shows the queue as it moves.

**3. Consultation (Ctrl+3) — record the encounter.**
Vitals, diagnosis and the prescription. Each encounter is tied to the patient,
so the full history is on one record.

**4. Billing (Ctrl+4) — invoice it.**
Create the invoice, take payment, apply a discount or issue a refund.

If your clinic dispenses medicine, **Pharmacy (Ctrl+5)** handles stock by
batch and expiry; **Laboratory** handles test orders and results.

**One important detail on money:** you always *type rupees*. The software
stores amounts internally as paisa so that rounding is exact, and displays
`Rs 12,345.67`. You never deal with the internal number.

---

## Autosave: nothing you type is lost

The moment you change a field, the software starts a timer and writes your
in-progress record to a journal every few seconds — **8 seconds by default**,
changeable with `SHIFA_AUTOSAVE_INTERVAL_SEC`. The status bar shows the
interval actually in use as `Auto-save: 8s`, so you can always see it working.

Three things follow from that, and they are the reason it exists:

**If the power fails or the application crashes**, your half-typed record is on
disk. At the next start-up you are asked:

> **Unsaved work found**
> The application did not close cleanly last time. *N* record(s) were
> autosaved and can be restored.
> *Choose Yes to reopen the first one, or No to discard them all.*

Answering **Yes** reopens the module that record belongs to, puts your typed
values back in the form and marks it unsaved — check it, then save properly.
Answering **No** throws the drafts away permanently.

**If you save the record**, its journal entry is retired automatically. There
is nothing left to recover, because there is nothing left to recover *from*.

**If a save is rejected** — a required field missing, a validation error — the
draft is **kept**, not thrown away. Fix the problem and save again; your typing
survives the rejection.

You do not have to manage any of this. There is no "save draft" button to
remember.

---

## Backups and restoring

Open **Backup & Recovery**.

| Button | What it does |
|---|---|
| **Create backup** | Writes a backup now and reports its size |
| **Verify** | Checks the most recent backup is intact and decryptable |
| **Refresh** | Re-reads the list from disk |

The list below shows every backup and the folder they live in.

Backups also run **automatically** — by default every 60 minutes, with 7 daily,
4 weekly and 12 monthly copies kept, older ones pruned. Each is encrypted with
AES-GCM and checksummed.

**Verify, don't assume.** A backup you have never restored is a hope, not a
plan. Press **Verify** regularly and do a real restore drill every few months.

**Keep a second copy off the machine.** Set `SHIFA_BACKUP_SECONDARY_PATH` to a
USB stick or a NAS share and every backup is written twice. A clinic PC that
fails takes its local backups with it; a second copy does not.

**Restoring** replaces the current database with the one in the backup. Close
the software on every workstation first, then restore from the server PC.

---

## English and اردو

The button in the navigation rail switches language instantly. It is labelled
with the language you are switching **to** — so in English it reads **اردو**,
and in Urdu it reads **English**.

Switching to Urdu mirrors the **entire interface right-to-left**, including
menus, forms and tables — not just the text. The choice is saved and comes
back on next launch. Both languages carry the same 83 interface strings, so
nothing is left untranslated.

You can also force it for the whole installation with `SHIFA_LANGUAGE=ur`,
`en`, or `auto` to follow Windows.

---

## Staff accounts and permissions

Do **not** share the owner login. Create one account per person in
**Settings → Staff**, and give each the role that matches their job.

There are 8 roles and 76 individual permissions. The important differences:

- **Owner** — every permission. Its role cannot be changed and it cannot be
  disabled.
- **Admin** — nearly everything (70 of 76 permissions).
- **Receptionist** — registration, appointments and billing, but **cannot** see
  sensitive clinical notes.

There is no delete operation for user accounts, by design: when someone leaves,
**deactivate** their account rather than removing it. That keeps the audit
trail — and the record of who did what — intact.

Separate accounts are what make the audit trail meaningful: it records *who*
did something. With a shared login, it records the same name for everybody.

---

## The audit trail

**Audit Trail** shows a tamper-evident history of every significant action —
who, what, when, from which machine, and from which module.

It is **tamper-evident**: entries are chained by hash, so editing or removing
one breaks the chain and the change is detectable. You can filter it, export it
to JSONL for an external review, and prune old entries (by default it keeps two
years).

Check it after anything unusual — a deleted record, an unexpected refund, a
login at an odd hour.

---

## Money, dates and printing

- **Currency** is Pakistani Rupees, displayed `Rs 12,345.67`. Set
  `SHIFA_CURRENCY` only if you have a reason to.
- **Time zone** is `Asia/Karachi`. All timestamps are stored with their
  offset, so daily reports match the clinic's wall clock, not UTC. A report
  for "today" means today *in Karachi*.
- **Reports** can be exported to CSV. Nine are built in: daily summary,
  revenue, income statement, patients, top diagnoses, stock, outstanding
  balances, staff performance and audit summary. CSV files are written with a
  BOM so that Excel opens Urdu text correctly rather than as mojibake.

---

## Safe mode and crash reports

**Safe mode** starts the software with optional modules and the network
listener disabled. Use it when something is failing:

```bash
shifa --safe-mode
```

After **three crashes inside a five-minute window** the software stops trying
to start normally and runs in safe mode instead, rather than looping on the
same failure.

When something goes wrong, look in the data folder:

- `logs/shifa.log` — the running log (10 MB × 10 rotated files)
- `crash_reports/` — one file per crash, with a full traceback

Those two are what to send when reporting a problem. Run `shifa --report` as
well and include its output — it captures the machine, the version and the
resolved paths.

---

## Daily and weekly routine

**Every day**

1. Sign in with your own account.
2. Check the **Dashboard** — queue, revenue, alerts.
3. Glance at the status bar: is it `This computer is the server` or
   `Connected to server`, and when was `Last backup`?
4. **Ctrl+L** whenever you leave a shared PC.

**Every week**

1. **Backup & Recovery → Verify.** Confirm the latest backup is intact.
2. Copy a backup off the machine (automatic if you set
   `SHIFA_BACKUP_SECONDARY_PATH`).
3. **Pharmacy** — review stock nearing expiry. The software expires batches on
   schedule and records the write-off, but a human should be watching.
4. **Audit Trail** — skim for anything unexpected.

**Every few months**

1. Do a **real restore drill** onto a scratch folder, and confirm the data
   opens. Use `SHIFA_DATA_DIR` to point at a scratch location so you never
   touch live data.
2. Review staff accounts: remove anyone who has left, and check roles still
   match the job each person actually does.

---

## Related documents

- [INSTALL.md](INSTALL.md) — installation, LAN setup, configuration, uninstall
- [../README.md](../README.md) — architecture, design decisions, testing
- [../AUDIT_REPORT.md](../AUDIT_REPORT.md) — the latest generated audit
