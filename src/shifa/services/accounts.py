"""Chart of accounts, expenses and the double-entry ledger."""

from __future__ import annotations

from datetime import date
from typing import Any, ClassVar

from shifa.core.exceptions import NotFoundError, ValidationError
from shifa.core.timeutil import to_db_date, today
from shifa.core.validation import Field, validate_choice, validate_range
from shifa.services.base import BaseService

__all__ = ["DEFAULT_CHART", "EXPENSE_CATEGORIES", "ExpenseService", "LedgerService"]

EXPENSE_CATEGORIES = (
    "rent", "utilities", "salaries", "medicines", "equipment", "maintenance",
    "laboratory", "marketing", "transport", "stationery", "taxes", "insurance",
    "miscellaneous",
)

#: Seed chart of accounts, installed with the schema data.
DEFAULT_CHART: tuple[tuple[str, str, str], ...] = (
    ("1000", "Assets", "asset"),
    ("1100", "Cash in hand", "asset"),
    ("1200", "Bank account", "asset"),
    ("1300", "Accounts receivable", "asset"),
    ("1400", "Inventory", "asset"),
    ("2000", "Liabilities", "liability"),
    ("2100", "Accounts payable", "liability"),
    ("2200", "Tax payable", "liability"),
    ("3000", "Owner's equity", "equity"),
    ("4000", "Income", "income"),
    ("4100", "Consultation income", "income"),
    ("4200", "Procedure income", "income"),
    ("4300", "Pharmacy sales", "income"),
    ("4400", "Laboratory income", "income"),
    ("5000", "Expenses", "expense"),
    ("5100", "Rent", "expense"),
    ("5200", "Utilities", "expense"),
    ("5300", "Salaries and wages", "expense"),
    ("5400", "Medicines and supplies", "expense"),
    ("5500", "Laboratory charges", "expense"),
    ("5900", "Miscellaneous expense", "expense"),
)

_CATEGORY_TO_ACCOUNT = {
    "rent": "5100", "utilities": "5200", "salaries": "5300", "medicines": "5400",
    "equipment": "1400", "maintenance": "5900", "laboratory": "5500",
    "marketing": "5900", "transport": "5900", "stationery": "5900",
    "taxes": "2200", "insurance": "5900", "miscellaneous": "5900",
}


class ExpenseService(BaseService):
    table: ClassVar[str] = "expenses"
    permission_prefix: ClassVar[str] = "accounts"
    title_column: ClassVar[str] = "expense_no"
    search_columns: ClassVar[tuple[str, ...]] = ("expense_no", "description", "vendor",
                                                 "category")
    default_sort: ClassVar[str] = "expense_date"
    list_columns: ClassVar[tuple[str, ...]] = (
        "id", "expense_no", "category", "description", "amount_paisa", "expense_date",
        "payment_method", "vendor", "created_at",
    )
    fields: ClassVar[tuple[Field, ...]] = (
        Field("category", "Category", "choice", required=True, choices=EXPENSE_CATEGORIES),
        Field("description", "Description", "text", required=True, max_len=300),
        Field("amount_paisa", "Amount", "money", required=True),
        Field("expense_date", "Date", "date"),
        Field("payment_method", "Payment method", "text", max_len=30),
        Field("vendor", "Vendor", "text", max_len=160),
        Field("notes", "Notes", "multiline"),
    )

    def record(self, data: dict[str, Any]) -> int:
        self._check("create")
        payload = self._validate(data)
        if int(payload.get("amount_paisa") or 0) <= 0:
            raise ValidationError("Amount must be greater than zero", field="amount_paisa",
                                  user_message="Enter an amount greater than zero.")
        payload["expense_no"] = self.db.next_sequence(
            f"exp_{today().year}", prefix=f"EXP-{today().year}-", padding=4)
        payload["expense_date"] = payload.get("expense_date") or today().isoformat()
        payload["created_by"] = self.ctx.user_id
        account_code = data.get("account_code") or _CATEGORY_TO_ACCOUNT.get(
            str(payload["category"]), "5900")
        payload["account_code"] = account_code
        with self.db.transaction():
            row_id = self.db.insert(self.table, payload)
            LedgerService(self.ctx).post(
                entry_date=str(payload["expense_date"]),
                lines=[(account_code, int(payload["amount_paisa"]), 0,
                        f"Expense: {payload['description'][:80]}"),
                       ("1100", 0, int(payload["amount_paisa"]), "Cash payment")],
                ref_type="expense", ref_id=row_id)
        self._audit("created", row_id,
                    summary=f"{payload['category']} expense {payload['amount_paisa']}")
        return row_id

    def by_category(self, *, since: date | None = None,
                    until: date | None = None) -> list[dict[str, Any]]:
        self._check("view")
        clauses: list[str] = []
        params: list[Any] = []
        if since:
            clauses.append("expense_date >= ?")
            params.append(to_db_date(since))
        if until:
            clauses.append("expense_date <= ?")
            params.append(to_db_date(until))
        clause = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return self.db.query(
            f"SELECT category, COUNT(*) AS n, COALESCE(SUM(amount_paisa),0) AS total "
            f"FROM expenses {clause} GROUP BY category ORDER BY total DESC", params)

    def statistics(self) -> dict[str, Any]:
        return {
            "total": int(self.db.scalar(
                "SELECT COALESCE(SUM(amount_paisa),0) FROM expenses", default=0) or 0),
            "this_month": int(self.db.scalar(
                "SELECT COALESCE(SUM(amount_paisa),0) FROM expenses "
                "WHERE strftime('%Y-%m', expense_date) = strftime('%Y-%m','now')",
                default=0) or 0),
            "count": self.count(),
            "by_category": self.by_category(),
        }


class LedgerService(BaseService):
    table: ClassVar[str] = "ledger_entries"
    permission_prefix: ClassVar[str] = "accounts"
    title_column: ClassVar[str] = "description"
    search_columns: ClassVar[tuple[str, ...]] = ("description", "account_code")
    default_sort: ClassVar[str] = "entry_date"

    def seed_chart(self) -> int:
        """Install the default chart of accounts. Safe to call repeatedly."""
        created = 0
        with self.db.transaction():
            for code, name, account_type in DEFAULT_CHART:
                if not self.db.exists("accounts_ledger", "account_code = ?", (code,)):
                    self.db.insert("accounts_ledger", {
                        "account_code": code, "account_name": name,
                        "account_type": account_type, "is_system": 1})
                    created += 1
        return created

    def accounts(self) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT * FROM accounts_ledger WHERE is_active = 1 ORDER BY account_code")

    def post(self, *, entry_date: str, lines: list[tuple[str, int, int, str]],
             ref_type: str = "", ref_id: int | None = None) -> list[int]:
        """Post a balanced double-entry transaction.

        ``lines`` is ``[(account_code, debit_paisa, credit_paisa, description)]``.
        """
        self.ctx.require("accounts.create", what="post a ledger entry")
        if len(lines) < 2:
            raise ValidationError("A ledger entry needs at least two lines", field="lines")
        total_debit = sum(max(0, int(debit)) for _, debit, _, _ in lines)
        total_credit = sum(max(0, int(credit)) for _, _, credit, _ in lines)
        if total_debit != total_credit:
            raise ValidationError(
                f"Entry is unbalanced: debit {total_debit} vs credit {total_credit}",
                user_message="Debits and credits must be equal.")
        if total_debit == 0:
            raise ValidationError("The entry has no value", field="lines")
        for code, *_ in lines:
            if not self.db.exists("accounts_ledger", "account_code = ?", (code,)):
                raise NotFoundError(f"Account {code} does not exist")
        created: list[int] = []
        with self.db.transaction():
            for code, debit, credit, description in lines:
                created.append(self.db.insert(self.table, {
                    "entry_date": entry_date, "account_code": code,
                    "description": description[:300],
                    "debit_paisa": max(0, int(debit)),
                    "credit_paisa": max(0, int(credit)),
                    "ref_type": ref_type or None, "ref_id": ref_id,
                    "created_by": self.ctx.user_id,
                }))
        return created

    def balance(self, account_code: str, *, since: str | None = None,
                until: str | None = None) -> int:
        clauses = ["account_code = ?"]
        params: list[Any] = [account_code]
        if since:
            clauses.append("entry_date >= ?")
            params.append(since)
        if until:
            clauses.append("entry_date <= ?")
            params.append(until)
        row = self.db.query_one(
            f"SELECT COALESCE(SUM(debit_paisa),0) AS debit, "
            f"COALESCE(SUM(credit_paisa),0) AS credit FROM ledger_entries "
            f"WHERE {' AND '.join(clauses)}", params)
        account = self.db.query_one("SELECT account_type FROM accounts_ledger "
                                    "WHERE account_code = ?", (account_code,))
        debit, credit = int(row["debit"]), int(row["credit"])
        if account and account["account_type"] in ("liability", "equity", "income"):
            return credit - debit
        return debit - credit

    def trial_balance(self, *, as_of: str | None = None) -> list[dict[str, Any]]:
        self.ctx.require("accounts.view", what="view the trial balance")
        cutoff = as_of or today().isoformat()
        rows = self.db.query(
            "SELECT a.account_code, a.account_name, a.account_type, "
            "COALESCE(SUM(l.debit_paisa),0) AS debit, "
            "COALESCE(SUM(l.credit_paisa),0) AS credit "
            "FROM accounts_ledger a LEFT JOIN ledger_entries l "
            "ON l.account_code = a.account_code AND l.entry_date <= ? "
            "GROUP BY a.account_code ORDER BY a.account_code", (cutoff,))
        for row in rows:
            net = int(row["debit"]) - int(row["credit"])
            if row["account_type"] in ("liability", "equity", "income"):
                row["credit_balance_paisa"] = -net if net < 0 else 0
                row["debit_balance_paisa"] = net if net > 0 else 0
            else:
                row["debit_balance_paisa"] = net if net > 0 else 0
                row["credit_balance_paisa"] = -net if net < 0 else 0
        return rows

    def verify_balance(self) -> dict[str, Any]:
        debit = int(self.db.scalar("SELECT COALESCE(SUM(debit_paisa),0) FROM ledger_entries",
                                   default=0) or 0)
        credit = int(self.db.scalar("SELECT COALESCE(SUM(credit_paisa),0) FROM ledger_entries",
                                    default=0) or 0)
        return {"debit_paisa": debit, "credit_paisa": credit, "balanced": debit == credit,
                "entries": int(self.db.scalar("SELECT COUNT(*) FROM ledger_entries",
                                              default=0) or 0)}

    def statement(self, account_code: str, *, limit: int = 200) -> list[dict[str, Any]]:
        self._check("view")
        if not self.db.exists("accounts_ledger", "account_code = ?", (account_code,)):
            raise NotFoundError(f"Account {account_code} does not exist")
        return self.db.query(
            "SELECT * FROM ledger_entries WHERE account_code = ? "
            "ORDER BY entry_date DESC, id DESC LIMIT ?",
            (account_code, max(1, min(limit, 2000))))


def normalise_category(value: str) -> str:
    return validate_choice(value, EXPENSE_CATEGORIES, field="category")


def safe_amount(value: Any) -> int:
    number = validate_range(value, field="amount", minimum=0, maximum=10**12)
    return int(number or 0)
