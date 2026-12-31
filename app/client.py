"""The client profile (Day 17): everything that changes from one business to the next.

House rule: client details live in a YAML file (config/client.yaml by default), never in code; keys and
credentials stay in .env. Switching clients means pointing MIS_CLIENT_CONFIG at another file:

    MIS_CLIENT_CONFIG=config/client_beta.yaml uvicorn app.api:app

What the profile drives:
- company_name, recipient_name -> the PDF and the chat replies;
- report_recipient, reporting.approval_email -> who gets the approved report and who approves it;
- financial_year_start -> what "Q1" or "this quarter" means;
- reporting.mis_frequency -> weekly or monthly report (title, default period, scheduled run);
- data -> where the books come from: a folder of CSVs, or a folder of Tally XML exports;
- ledger_mappings -> which Tally ledgers are sales, GST, cash and bank for this client.

A broken profile raises ClientConfigError with a plain message. It never falls back to another
client's data.
"""
from __future__ import annotations

import csv
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "config" / "client.yaml"
CONFIG_ENV = "MIS_CLIENT_CONFIG"


class ClientConfigError(ValueError):
    """The client profile can't be used. The message is safe to show."""


# ---------------------------------------------------------------- the profile

class Reporting(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mis_frequency: Literal["weekly", "monthly"] = "weekly"
    recipient_name: str | None = None        # who the report is for, shown in the PDF
    approval_email: str | None = None        # who reviews and approves it


class DataSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["csv", "tally_xml"] = "csv"
    path: str = "data"                       # relative to the repo, or absolute (real books stay outside git)


class LedgerMappings(BaseModel):
    """Tally ledger names for this client (exact names, case ignored). Used when data.source is tally_xml."""
    model_config = ConfigDict(extra="forbid")
    sales_accounts: list[str] = Field(default_factory=list)
    cgst_ledgers: list[str] = Field(default_factory=list)
    sgst_ledgers: list[str] = Field(default_factory=list)
    igst_ledgers: list[str] = Field(default_factory=list)
    cash_accounts: list[str] = Field(default_factory=list)
    bank_accounts: list[str] = Field(default_factory=list)
    ignore_ledgers: list[str] = Field(default_factory=list)   # e.g. "Round Off": not sales, no warning


class ClientConfig(BaseModel):
    # Other keys (business_type, city, timezone, needs_approval, ...) are kept as they are.
    model_config = ConfigDict(extra="allow")

    client_id: str = "default"
    company_name: str = "Demo Client"
    financial_year_start: str = "04-01"
    currency: str = "INR"
    report_recipient: str | None = None
    reporting: Reporting = Field(default_factory=Reporting)
    data: DataSource = Field(default_factory=DataSource)
    ledger_mappings: LedgerMappings = Field(default_factory=LedgerMappings)

    @model_validator(mode="before")
    @classmethod
    def _older_keys(cls, values: Any) -> Any:
        # The first profile used client_name; company_name is the Day 17 name for it.
        if isinstance(values, dict) and "company_name" not in values and values.get("client_name"):
            values = {**values, "company_name": values["client_name"]}
        return values

    @field_validator("client_id")
    @classmethod
    def _client_id(cls, v: str) -> str:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", v):
            raise ValueError("use 1-40 lowercase letters, digits, '-' or '_' (it goes into file names)")
        return v

    @field_validator("financial_year_start")
    @classmethod
    def _fy_start(cls, v: Any) -> str:
        text = str(v).strip()
        found = re.fullmatch(r"(?:\d{4}-)?(\d{2})-(\d{2})", text)
        if not found or not 1 <= int(found.group(1)) <= 12 or found.group(2) != "01":
            raise ValueError("give the first day of a month, as MM-01 or YYYY-MM-01 (e.g. 04-01 for April)")
        return f"{found.group(1)}-01"

    @field_validator("currency")
    @classmethod
    def _currency(cls, v: str) -> str:
        if v.upper() != "INR":
            raise ValueError("only INR is supported: figures use Indian rupee formatting")
        return "INR"

    @property
    def fy_start_month(self) -> int:
        return int(self.financial_year_start[:2])

    @property
    def data_path(self) -> Path:
        path = Path(self.data.path)
        return path if path.is_absolute() else ROOT / path

    @property
    def report_title(self) -> str:
        return f"{self.reporting.mis_frequency.capitalize()} MIS Report"


def config_path() -> Path:
    raw = os.getenv(CONFIG_ENV, "").strip()
    if not raw:
        return DEFAULT_CONFIG
    path = Path(raw)
    return path if path.is_absolute() else ROOT / path


_cache: dict[tuple[str, float], ClientConfig] = {}


def load_client(path: Path | str | None = None) -> ClientConfig:
    """The active client profile (MIS_CLIENT_CONFIG, else config/client.yaml). Raises ClientConfigError."""
    path = Path(path) if path else config_path()
    try:
        stamp = path.stat().st_mtime
    except OSError:
        raise ClientConfigError(f"Client profile not found: {path.name}. Set {CONFIG_ENV} or create it.") from None
    key = (str(path.resolve()), stamp)
    if key not in _cache:
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as e:
            raise ClientConfigError(f"Client profile {path.name} is not valid YAML: {type(e).__name__}.") from None
        if not isinstance(raw, dict):
            raise ClientConfigError(f"Client profile {path.name} must be a YAML mapping of keys.")
        try:
            _cache[key] = ClientConfig.model_validate(raw)
        except ValidationError as e:
            problems = "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors())
            raise ClientConfigError(f"Client profile {path.name} has problems: {problems}") from None
    return _cache[key]


# ---------------------------------------------------------------- the client's books

@dataclass
class ClientBooks:
    """The four tables for run_sql, plus what the import had to skip or could not map."""
    tables: dict[str, list[dict[str, Any]]]
    skipped: list[dict[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def load_books(config: ClientConfig) -> ClientBooks:
    """Read the client's books from config.data. Read-only: nothing is ever written back."""
    folder = config.data_path
    if not folder.is_dir():
        raise ClientConfigError(f"Data folder for client '{config.client_id}' not found: {config.data.path}")
    if config.data.source == "csv":
        return ClientBooks(tables=_read_csv_tables(folder))
    return _read_tally_folder(folder, config.ledger_mappings)


def _read_csv_tables(folder: Path) -> dict[str, list[dict[str, Any]]]:
    from app.tools.sql_tool import TABLES

    tables = {}
    for table in TABLES:
        path = folder / f"{table}.csv"
        if not path.exists():
            raise ClientConfigError(f"{table}.csv not found in {folder.name}/.")
        with open(path, newline="", encoding="utf-8") as f:
            tables[table] = list(csv.DictReader(f))
    return tables


def _read_tally_folder(folder: Path, ledgers: LedgerMappings) -> ClientBooks:
    from app.ingest.tally_xml import parse_tally_xml

    files = sorted(folder.glob("*.xml"))
    if not files:
        raise ClientConfigError(f"No Tally XML exports (*.xml) found in {folder.name}/.")
    books = ClientBooks(tables={"customers": [], "invoices": [], "invoice_items": [], "payments": []})
    seen: dict[str, set[str]] = {"invoices": set(), "payments": set(), "invoice_items": set()}
    keys = {"invoices": "invoice_id", "payments": "payment_id", "invoice_items": "item_id"}
    for file in files:
        parsed = parse_tally_xml(file.read_bytes(), ledgers=ledgers.model_dump())
        books.skipped += [{**s, "file": file.name} for s in parsed["skipped"]]
        books.warnings += [f"{file.name}: {w}" for w in parsed["warnings"]]
        for table, key in keys.items():
            for row in parsed[table]:
                if row[key] in seen[table]:       # the same voucher in two exports: keep the first
                    books.skipped.append({"voucher": row[key], "reason": "duplicate (already imported)",
                                          "file": file.name})
                    continue
                seen[table].add(row[key])
                books.tables[table].append(row)

    # Tally names customers by their ledger; give them stable IDs (C001...) in name order.
    parties = sorted({row["customer_id"] for row in books.tables["invoices"]})
    ids = {name: f"C{n:03d}" for n, name in enumerate(parties, 1)}
    for row in books.tables["invoices"]:
        row["customer_id"] = ids[row["customer_id"]]
    books.tables["customers"] = [{"customer_id": cid, "customer_name": name} for name, cid in ids.items()]
    return books


def coverage_text(tables: dict[str, list[dict[str, Any]]]) -> str:
    dates = sorted(str(r["invoice_date"]) for r in tables.get("invoices", [])
                   if r.get("invoice_date") and r.get("status") not in ("Draft", "Cancelled"))
    return f"{dates[0]} to {dates[-1]}" if dates else "no live invoices"


def today_in_fy(config: ClientConfig, d: date) -> int:
    """The year the financial year containing d starts in."""
    return d.year if d.month >= config.fy_start_month else d.year - 1
