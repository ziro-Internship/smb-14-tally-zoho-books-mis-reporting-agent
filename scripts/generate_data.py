"""Day 4: make synthetic (fake) data for your agent. Never use real people's data.

Run: python scripts/generate_data.py --rows 200
     python scripts/generate_data.py --validate-only   # re-check the CSVs already in data/

Makes the four tables from DATA_SCHEMA.md as CSV files in data/:
customers.csv, invoices.csv, invoice_items.csv, payments.csv.
--rows is the number of invoices. Customers, invoice lines and payments are sized from it.

Every name, GSTIN-like ID, phone, email and amount is made up (Faker en_IN, fixed seed).
All money uses Decimal, rounded half-up to 2 places. After writing, the script reads the
CSVs back and runs the validation rules from DATA_SCHEMA.md section 7. It exits with
code 1 if any rule fails.
"""
import argparse
import csv
import random
import sys
from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from faker import Faker

DATA_DIR = Path(__file__).resolve().parents[1] / "data"

# Our own (fictional) business is registered in Telangana: same-state sales carry CGST + SGST,
# other states carry IGST. See DATA_SCHEMA.md section 2.
SELLER_STATE = "Telangana"

# city -> (state, GST state code). Weights make most customers local, like a real Hyderabad SMB.
CITIES = {
    "Hyderabad": ("Telangana", "36"),
    "Warangal": ("Telangana", "36"),
    "Bengaluru": ("Karnataka", "29"),
    "Chennai": ("Tamil Nadu", "33"),
    "Pune": ("Maharashtra", "27"),
    "Mumbai": ("Maharashtra", "27"),
    "Delhi": ("Delhi", "07"),
    "Vijayawada": ("Andhra Pradesh", "37"),
    "Visakhapatnam": ("Andhra Pradesh", "37"),
    "Kochi": ("Kerala", "32"),
    "Jaipur": ("Rajasthan", "08"),
}
CITY_WEIGHTS = [30, 10, 10, 6, 6, 8, 6, 8, 6, 5, 5]

CUSTOMER_TYPES = ["Distributor", "Retailer", "Corporate", "Individual"]
CUSTOMER_TYPE_WEIGHTS = [25, 40, 20, 15]
CREDIT_DAYS = {"Distributor": [30, 45, 60], "Retailer": [15, 30], "Corporate": [30, 45], "Individual": [0, 7]}

INVOICE_STATUSES = ["Draft", "Unpaid", "Partially Paid", "Paid", "Cancelled"]
PAYMENT_MODES = ["UPI", "NEFT", "RTGS", "Cheque", "Cash", "Card"]
ACCOUNT_TYPES = ["Bank", "Cash"]
PAYMENT_STATUSES = ["Completed", "Pending", "Failed"]

# GST rate -> items sold at that rate: (name, min unit price, max unit price, min margin, max margin).
# Rates are illustrative only, not tax advice. One invoice uses items of a single rate.
CATALOG = {
    Decimal("5"): [
        ("Basmati rice, 25 kg bag", 1800, 2600, 0.12, 0.20),
        ("Toor dal, 30 kg bag", 3000, 4200, 0.10, 0.18),
        ("Refined sunflower oil, 15 L tin", 1900, 2500, 0.08, 0.15),
        ("Tea leaves, 1 kg pack", 380, 650, 0.20, 0.35),
    ],
    Decimal("12"): [
        ("Cotton bed linen set", 900, 1600, 0.25, 0.40),
        ("Cotton bath towel, pack of 4", 450, 900, 0.25, 0.40),
        ("Packaged drinking water, case of 12 x 1 L", 180, 260, 0.15, 0.25),
        ("Ayurvedic hair oil, 500 ml", 220, 420, 0.30, 0.45),
    ],
    Decimal("18"): [
        ("Stainless steel storage container (10 L)", 650, 950, 0.22, 0.32),
        ("LED panel light 18 W", 350, 700, 0.25, 0.40),
        ("Ergonomic office chair", 3800, 7500, 0.20, 0.35),
        ("A4 copier paper, box of 5 reams", 1100, 1500, 0.10, 0.18),
        ("Pressure cooker 5 L", 1400, 2400, 0.20, 0.30),
        ("Annual maintenance service visit", 1500, 4000, 0.45, 0.65),
    ],
    Decimal("28"): [
        ("Split air conditioner 1.5 ton", 32000, 42000, 0.10, 0.16),
        ("Inverter battery 150 Ah", 11000, 15500, 0.12, 0.18),
    ],
}
RATE_WEIGHTS = [25, 25, 40, 10]

YEAR_START, YEAR_END = date(2025, 1, 1), date(2025, 12, 31)
PAISA = Decimal("0.01")
GSTIN_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

FIELDS = {
    "customers": ["customer_id", "customer_name", "email", "phone", "city", "state", "gstin",
                  "customer_type", "created_at"],
    "invoices": ["invoice_id", "customer_id", "invoice_date", "due_date", "subtotal", "gst_rate",
                 "cgst_amount", "sgst_amount", "igst_amount", "total_amount", "status"],
    "invoice_items": ["item_id", "invoice_id", "item_name", "quantity", "unit_price", "cost_price",
                      "revenue", "cost_amount", "gst_rate"],
    "payments": ["payment_id", "invoice_id", "payment_date", "payment_amount", "payment_mode",
                 "account_type", "payment_status"],
}


def money(x) -> Decimal:
    return Decimal(x).quantize(PAISA, rounding=ROUND_HALF_UP)


def gstin_check_char(first14: str) -> str:
    """The real GSTIN check character for the first 14 characters (base-36 checksum)."""
    total = 0
    for i, ch in enumerate(first14):
        product = GSTIN_CHARS.index(ch) * (1 if i % 2 == 0 else 2)
        total += product // 36 + product % 36
    return GSTIN_CHARS[(36 - total % 36) % 36]


def fake_gstin(state_code: str, n: int) -> str:
    """GSTIN-shaped test ID: placeholder PAN 'AAAAA' + number, and a deliberately WRONG check
    character, so it can never be a real registration."""
    first14 = f"{state_code}AAAAA{n % 10000:04d}{GSTIN_CHARS[10 + n % 26]}1Z"
    real = gstin_check_char(first14)
    return first14 + GSTIN_CHARS[(GSTIN_CHARS.index(real) + 1) % 36]


def random_date(start: date, end: date) -> date:
    return start + timedelta(days=random.randint(0, max((end - start).days, 0)))


def slug(text: str) -> str:
    return "".join(c for c in text.lower() if c.isalnum())[:20] or "customer"


def make_customers(n: int, fake: Faker) -> list[dict]:
    rows = []
    for i in range(1, n + 1):
        ctype = random.choices(CUSTOMER_TYPES, CUSTOMER_TYPE_WEIGHTS)[0]
        city = random.choices(list(CITIES), CITY_WEIGHTS)[0]
        state, code = CITIES[city]
        if ctype == "Individual":
            name = fake.name()
            email = f"{slug(name)}{i}@example.com"
            gstin = ""  # unregistered (B2C) buyer
        else:
            name = fake.company()
            if ctype == "Corporate" and not name.endswith(("Ltd", "LLP")):
                name += random.choice([" Pvt Ltd", " LLP"])
            email = f"accounts@{slug(name)}.example.com"
            gstin = fake_gstin(code, i)
        rows.append({
            "customer_id": f"C{i:03d}",
            "customer_name": name,
            "email": email,
            "phone": f"+91900000{i % 10000:04d}",  # fictional +91 90000 0xxxx range
            "city": city,
            "state": state,
            "gstin": gstin,
            "customer_type": ctype,
            "created_at": random_date(YEAR_START, date(2025, 6, 30)),
        })
    return rows


def make_invoice(customer: dict, inv_date: date) -> tuple[dict, list[dict]]:
    rate = random.choices(list(CATALOG), RATE_WEIGHTS)[0]
    picks = random.sample(CATALOG[rate], k=min(random.choice([1, 1, 2, 2, 3, 4]), len(CATALOG[rate])))
    big_buyer = customer["customer_type"] in ("Distributor", "Corporate")
    lines = []
    for name, lo, hi, mlo, mhi in picks:
        unit_price = money(random.randint(lo, hi))
        cost_price = money(unit_price * (1 - Decimal(str(round(random.uniform(mlo, mhi), 3)))))
        qty = random.randint(1, 3) if unit_price >= 10000 else random.randint(5, 120 if big_buyer else 30)
        if customer["customer_type"] == "Individual":
            qty = random.randint(1, 3)
        lines.append({
            "item_name": name, "quantity": qty, "unit_price": unit_price, "cost_price": cost_price,
            "revenue": money(qty * unit_price), "cost_amount": money(qty * cost_price), "gst_rate": money(rate),
        })
    subtotal = money(sum(line["revenue"] for line in lines))
    if customer["state"] == SELLER_STATE:
        cgst = sgst = money(subtotal * rate / 200)
        igst = money(0)
    else:
        cgst = sgst = money(0)
        igst = money(subtotal * rate / 100)
    invoice = {
        "customer_id": customer["customer_id"],
        "invoice_date": inv_date,
        "due_date": inv_date + timedelta(days=random.choice(CREDIT_DAYS[customer["customer_type"]])),
        "subtotal": subtotal, "gst_rate": money(rate),
        "cgst_amount": cgst, "sgst_amount": sgst, "igst_amount": igst,
        "total_amount": money(subtotal + cgst + sgst + igst),
    }
    return invoice, lines


def pick_mode(amount: Decimal) -> str:
    if amount >= 200000:
        return random.choice(["RTGS", "NEFT"])
    if amount < 50000:
        return random.choices(["UPI", "Cash", "Card", "NEFT", "Cheque"], [40, 15, 10, 20, 15])[0]
    return random.choices(["NEFT", "UPI", "Cheque"], [50, 25, 25])[0]


def make_payments(invoice: dict) -> tuple[list[dict], str]:
    """Payments for one invoice and the status that follows from them."""
    total, start = invoice["total_amount"], invoice["invoice_date"]
    roll = random.random()
    if roll < 0.02:
        return [], "Draft"
    if roll < 0.05:
        return [], "Cancelled"
    scenario = random.choices(["full", "split", "partial", "none"], [45, 15, 20, 20])[0]
    if scenario == "full":
        amounts = [total]
    elif scenario == "split":
        first = money(total * Decimal(random.choice(["0.4", "0.5", "0.6"])))
        amounts = [first, total - first]
    elif scenario == "partial":
        amounts = [money(total * Decimal(random.choice(["0.25", "0.3", "0.5", "0.7"])))]
    else:
        amounts = []

    pays, day = [], start
    for amount in amounts:
        day = random_date(day, min(invoice["due_date"] + timedelta(days=45), YEAR_END))
        mode = pick_mode(amount)
        # Sometimes a cheque bounces or a UPI transfer fails first, then the customer pays again.
        if mode in ("Cheque", "UPI") and random.random() < 0.08:
            pays.append({"payment_date": day, "payment_amount": amount, "payment_mode": mode,
                         "payment_status": "Failed"})
            day = random_date(day, min(day + timedelta(days=10), YEAR_END))
            mode = "NEFT"
        pays.append({"payment_date": day, "payment_amount": amount, "payment_mode": mode,
                     "payment_status": "Completed"})
    # A cheque deposited near the end of the data period may still be clearing.
    if scenario in ("partial", "none") and random.random() < 0.15:
        paid = sum((p["payment_amount"] for p in pays if p["payment_status"] == "Completed"), Decimal(0))
        pays.append({"payment_date": random_date(day, YEAR_END), "payment_amount": money(total - paid),
                     "payment_mode": "Cheque", "payment_status": "Pending"})

    for p in pays:
        p["account_type"] = "Cash" if p["payment_mode"] == "Cash" else "Bank"
    received = sum((p["payment_amount"] for p in pays if p["payment_status"] == "Completed"), Decimal(0))
    status = "Paid" if received == total else "Partially Paid" if received > 0 else "Unpaid"
    return pays, status


def generate(n_invoices: int, seed: int) -> dict[str, list[dict]]:
    fake = Faker("en_IN")
    Faker.seed(seed)
    random.seed(seed)

    customers = make_customers(max(3, n_invoices // 4), fake)
    weights = [random.choice([1, 1, 2, 3, 6]) for _ in customers]  # a few large accounts

    drafts = []
    for _ in range(n_invoices):
        cust = random.choices(customers, weights)[0]
        inv_date = random_date(max(cust["created_at"], date(2025, 1, 15)), date(2025, 12, 20))
        drafts.append((inv_date, cust))
    drafts.sort(key=lambda d: (d[0], d[1]["customer_id"]))  # invoice numbers run in date order

    invoices, items, payments = [], [], []
    for n, (inv_date, cust) in enumerate(drafts, start=1):
        invoice, lines = make_invoice(cust, inv_date)
        invoice_id = f"INV-2025-{n:04d}"
        pays, status = make_payments(invoice)
        invoices.append({"invoice_id": invoice_id, **invoice, "status": status})
        for line in lines:
            items.append({"item_id": f"IT{len(items) + 1:04d}", "invoice_id": invoice_id, **line})
        for p in pays:
            payments.append({"payment_id": "", "invoice_id": invoice_id, **p})

    payments.sort(key=lambda p: (p["payment_date"], p["invoice_id"]))
    for n, p in enumerate(payments, start=1):
        p["payment_id"] = f"PAY-2025-{n:04d}"
    return {"customers": customers, "invoices": invoices, "invoice_items": items, "payments": payments}


def write_csv(tables: dict[str, list[dict]]) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    for name, rows in tables.items():
        with open(DATA_DIR / f"{name}.csv", "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDS[name])
            writer.writeheader()
            for row in rows:
                writer.writerow({k: str(row[k]) for k in FIELDS[name]})


# ---------------------------------------------------------------- validation (DATA_SCHEMA.md section 7)

def read_csv() -> dict[str, list[dict]]:
    tables = {}
    for name in FIELDS:
        path = DATA_DIR / f"{name}.csv"
        if not path.exists():
            sys.exit(f"Missing {path}. Run: python scripts/generate_data.py --rows 200")
        with open(path, newline="", encoding="utf-8") as f:
            tables[name] = list(csv.DictReader(f))
    return tables


def validate(t: dict[str, list[dict]]) -> list[tuple[str, list[str]]]:
    """Returns (check name, problems) pairs. An empty problem list means the check passed."""
    results = []

    def check(name: str, problems: list[str]) -> None:
        results.append((name, problems))

    D = Decimal
    customers = {r["customer_id"]: r for r in t["customers"]}
    invoices = {r["invoice_id"]: r for r in t["invoices"]}
    lines_by_inv, pays_by_inv = defaultdict(list), defaultdict(list)
    for r in t["invoice_items"]:
        lines_by_inv[r["invoice_id"]].append(r)
    for r in t["payments"]:
        pays_by_inv[r["invoice_id"]].append(r)

    # 1. Unique, non-empty primary keys
    probs = []
    for table, key in [("customers", "customer_id"), ("invoices", "invoice_id"),
                       ("invoice_items", "item_id"), ("payments", "payment_id")]:
        ids = [r[key] for r in t[table]]
        dupes = {i for i in ids if ids.count(i) > 1} if len(set(ids)) != len(ids) else set()
        probs += [f"{table}: duplicate {key} {d}" for d in sorted(dupes)]
        probs += [f"{table}: empty {key}" for i in ids if not i]
    check("Duplicate IDs", probs)

    # Missing values (gstin may be empty only for Individual customers)
    probs = []
    for table, rows in t.items():
        for r in rows:
            for col in FIELDS[table]:
                if r.get(col, "") == "" and not (col == "gstin" and r["customer_type"] == "Individual"):
                    probs.append(f"{table}: {r[FIELDS[table][0]]} has no {col}")
    check("Missing values", probs)

    # 2-3. Foreign keys, every invoice has lines
    probs = [f"invoice {i} -> unknown customer {r['customer_id']}" for i, r in invoices.items()
             if r["customer_id"] not in customers]
    probs += [f"item {r['item_id']} -> unknown invoice {r['invoice_id']}" for r in t["invoice_items"]
              if r["invoice_id"] not in invoices]
    probs += [f"payment {r['payment_id']} -> unknown invoice {r['invoice_id']}" for r in t["payments"]
              if r["invoice_id"] not in invoices]
    probs += [f"invoice {i} has no lines" for i in invoices if not lines_by_inv[i]]
    check("Foreign keys", probs)

    # 4. Negative amounts / non-positive quantities
    probs = []
    money_cols = {"invoices": ["subtotal", "gst_rate", "cgst_amount", "sgst_amount", "igst_amount", "total_amount"],
                  "invoice_items": ["unit_price", "cost_price", "revenue", "cost_amount", "gst_rate"],
                  "payments": ["payment_amount"]}
    for table, cols in money_cols.items():
        for r in t[table]:
            probs += [f"{table}: {r[FIELDS[table][0]]} {c} = {r[c]}" for c in cols if D(r[c]) < 0]
    probs += [f"item {r['item_id']} quantity {r['quantity']}" for r in t["invoice_items"] if int(r["quantity"]) <= 0]
    probs += [f"payment {r['payment_id']} amount {r['payment_amount']}" for r in t["payments"]
              if D(r["payment_amount"]) <= 0]
    check("Negative amounts", probs)

    # 5. Line maths
    probs = []
    for r in t["invoice_items"]:
        q = D(r["quantity"])
        if D(r["revenue"]) != money(q * D(r["unit_price"])):
            probs.append(f"item {r['item_id']}: revenue != quantity x unit_price")
        if D(r["cost_amount"]) != money(q * D(r["cost_price"])):
            probs.append(f"item {r['item_id']}: cost_amount != quantity x cost_price")
    check("Line revenue and cost", probs)

    # 6-9. Subtotal, GST split, total
    gst_probs, total_probs = [], []
    for i, r in invoices.items():
        lines = lines_by_inv[i]
        sub, rate = D(r["subtotal"]), D(r["gst_rate"])
        cgst, sgst, igst = D(r["cgst_amount"]), D(r["sgst_amount"]), D(r["igst_amount"])
        if sub != sum((D(x["revenue"]) for x in lines), D(0)):
            total_probs.append(f"{i}: subtotal != sum of line revenue")
        if any(D(x["gst_rate"]) != rate for x in lines):
            gst_probs.append(f"{i}: lines have a different GST rate from the invoice")
        cust = customers.get(r["customer_id"])
        if cust and cust["state"] == SELLER_STATE:
            if not (cgst == sgst == money(sub * rate / 200) and igst == 0):
                gst_probs.append(f"{i}: intra-state GST should be CGST = SGST = subtotal x rate / 2")
        elif cust:
            if not (igst == money(sub * rate / 100) and cgst == sgst == 0):
                gst_probs.append(f"{i}: inter-state GST should be IGST = subtotal x rate")
        if D(r["total_amount"]) != sub + cgst + sgst + igst:
            total_probs.append(f"{i}: total != subtotal + CGST + SGST + IGST")
    check("GST calculations", gst_probs)
    check("Invoice totals", total_probs)

    # 11. Dates
    probs = []
    for i, r in invoices.items():
        if r["due_date"] < r["invoice_date"]:
            probs.append(f"{i}: due_date before invoice_date")
        cust = customers.get(r["customer_id"])
        if cust and r["invoice_date"] < cust["created_at"]:
            probs.append(f"{i}: invoiced before customer {cust['customer_id']} was created")
        if not ("2025-01-01" <= r["invoice_date"] <= "2025-12-31"):
            probs.append(f"{i}: invoice_date outside 2025")
    for r in t["payments"]:
        inv = invoices.get(r["invoice_id"])
        if inv and r["payment_date"] < inv["invoice_date"]:
            probs.append(f"{r['payment_id']}: paid before the invoice date")
        if r["payment_date"] > "2025-12-31":
            probs.append(f"{r['payment_id']}: payment_date after 2025")
    check("Dates", probs)

    # 12-14. Payments vs invoice total and status
    probs = []
    for i, r in invoices.items():
        total = D(r["total_amount"])
        received = sum((D(p["payment_amount"]) for p in pays_by_inv[i] if p["payment_status"] == "Completed"), D(0))
        if received > total:
            probs.append(f"{i}: completed payments {received} exceed total {total}")
        if r["status"] in ("Draft", "Cancelled"):
            if pays_by_inv[i]:
                probs.append(f"{i}: payment recorded against a {r['status']} invoice")
            continue
        expected = "Paid" if received == total else "Partially Paid" if received > 0 else "Unpaid"
        if r["status"] != expected:
            probs.append(f"{i}: status {r['status']} but payments say {expected}")
    for p in t["payments"]:
        if (p["payment_mode"] == "Cash") != (p["account_type"] == "Cash"):
            probs.append(f"{p['payment_id']}: account_type {p['account_type']} does not fit mode {p['payment_mode']}")
    check("Payment consistency", probs)

    # 15-16. GSTIN shape and allowed values
    probs = []
    for c in t["customers"]:
        g = c["gstin"]
        if g:
            code = next(v[1] for v in CITIES.values() if v[0] == c["state"])
            if len(g) != 15 or g[:2] != code:
                probs.append(f"{c['customer_id']}: GSTIN {g} wrong length or state code")
        if c["customer_type"] not in CUSTOMER_TYPES:
            probs.append(f"{c['customer_id']}: unknown customer_type {c['customer_type']}")
    probs += [f"{r['invoice_id']}: unknown status {r['status']}" for r in t["invoices"] if r["status"] not in INVOICE_STATUSES]
    for p in t["payments"]:
        if p["payment_mode"] not in PAYMENT_MODES or p["account_type"] not in ACCOUNT_TYPES \
                or p["payment_status"] not in PAYMENT_STATUSES:
            probs.append(f"{p['payment_id']}: value outside the allowed lists")
    check("GSTIN format and allowed values", probs)

    # 17. Synthetic-only guards
    probs = []
    for c in t["customers"]:
        if c["gstin"] and (c["gstin"][2:7] != "AAAAA" or gstin_check_char(c["gstin"][:14]) == c["gstin"][14]):
            probs.append(f"{c['customer_id']}: GSTIN is not a placeholder with an invalid check character")
        if not c["email"].endswith("example.com"):
            probs.append(f"{c['customer_id']}: email not on example.com")
        if not c["phone"].startswith("+91900000"):
            probs.append(f"{c['customer_id']}: phone outside the fictional range")
    check("Synthetic-only guards", probs)
    return results


def summary(t: dict[str, list[dict]]) -> list[str]:
    """Headline KPIs, calculated the same way the Day 6-7 tools will (DATA_SCHEMA.md section 6)."""
    D = Decimal
    live = {r["invoice_id"] for r in t["invoices"] if r["status"] not in ("Draft", "Cancelled")}
    lines = [r for r in t["invoice_items"] if r["invoice_id"] in live]
    revenue = sum((D(r["revenue"]) for r in lines), D(0))
    cost = sum((D(r["cost_amount"]) for r in lines), D(0))
    profit = revenue - cost
    margin = money(profit / revenue * 100) if revenue else None
    live_inv = [r for r in t["invoices"] if r["invoice_id"] in live]
    gst = sum((D(r["cgst_amount"]) + D(r["sgst_amount"]) + D(r["igst_amount"]) for r in live_inv), D(0))
    billed = sum((D(r["total_amount"]) for r in live_inv), D(0))
    received = sum((D(p["payment_amount"]) for p in t["payments"]
                    if p["payment_status"] == "Completed" and p["invoice_id"] in live), D(0))
    by_status = defaultdict(int)
    for r in t["invoices"]:
        by_status[r["status"]] += 1
    by_pay = defaultdict(int)
    for p in t["payments"]:
        by_pay[p["payment_status"]] += 1
    return [
        f"Total revenue      INR {revenue:,.2f}",
        f"Total cost         INR {cost:,.2f}",
        f"Gross profit       INR {profit:,.2f}",
        f"Gross margin       {margin}%" if margin is not None else "Gross margin       not available",
        f"Total GST          INR {gst:,.2f}",
        f"Billed (incl. GST) INR {billed:,.2f}",
        f"Received           INR {received:,.2f}",
        f"Outstanding        INR {billed - received:,.2f}",
        "Invoices by status " + ", ".join(f"{k} {v}" for k, v in sorted(by_status.items())),
        "Payments by status " + ", ".join(f"{k} {v}" for k, v in sorted(by_pay.items())),
    ]


def report(tables: dict[str, list[dict]]) -> bool:
    print("\nRows:", ", ".join(f"{k} {len(v)}" for k, v in tables.items()))
    ok = True
    print("\nValidation:")
    for name, problems in validate(tables):
        ok &= not problems
        print(f"  {'PASS' if not problems else 'FAIL'}  {name}" + (f" ({len(problems)} problems)" if problems else ""))
        for p in problems[:10]:
            print(f"        - {p}")
    print("\nSummary (Draft and Cancelled invoices excluded):")
    for line in summary(tables):
        print("  " + line)
    return ok


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=200, help="number of invoices to make")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--validate-only", action="store_true", help="only re-check the CSVs already in data/")
    args = ap.parse_args()
    if not args.validate_only:
        if args.rows < 1:
            sys.exit("--rows must be at least 1")
        write_csv(generate(args.rows, args.seed))
        print(f"Wrote {', '.join(f'{n}.csv' for n in FIELDS)} to {DATA_DIR}")
    sys.exit(0 if report(read_csv()) else 1)
