#!/usr/bin/env python3
"""
PayMe Pulse - reconciliation agent.

Reconciles what customers were charged (transactions.csv) against what actually
settled to the merchant's bank (payouts.csv), finds "silent failures" (charged
but never settled), and asks Claude to explain them in plain language.

  STEP 1 - generate two mock CSVs for "Terra & Thread" (June 2026).
  STEP 2 - reconcile in plain Python and print a report.
  STEP 3 - one Claude call (claude-sonnet-4-6) to explain the gaps.
"""

import csv
import os
import random
import sys
import time

from dotenv import load_dotenv
import anthropic

# Make the console safe + clean for a live demo (handles the shekel sign).
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # noqa: BLE001 - older interpreters; best effort only
    pass

# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
HERE = os.path.dirname(os.path.abspath(__file__))
TRANSACTIONS_FILE = os.path.join(HERE, "transactions.csv")
PAYOUTS_FILE = os.path.join(HERE, "payouts.csv")

MODEL = "claude-sonnet-4-6"
MAX_TOKENS = 1000
RETRY_WAIT_SECONDS = 5

STORE = "Terra & Thread"
NIS = "₪"  # shekel sign

# The three orders that are charged but never settled (the silent failures).
SILENT_FAILURE_IDS = {"TT-2841", "TT-2902", "TT-2977"}


# --------------------------------------------------------------------------- #
# STEP 1 - generate mock data
# --------------------------------------------------------------------------- #
FIRST_NAMES = [
    "Noa", "Yael", "Tamar", "Maya", "Shira", "Avigail", "Roni", "Hila",
    "Daniel", "Itai", "Omer", "Eitan", "Lior", "Amit", "Gal", "Yonatan",
    "Michal", "Dana", "Efrat", "Sivan", "Adi", "Tal", "Nadav", "Ronen",
    "Keren", "Inbar", "Liat", "Oren", "Asaf", "Naomi",
]
LAST_NAMES = [
    "Levi", "Cohen", "Mizrahi", "Avraham", "Friedman", "Shapira", "Barak",
    "Peretz", "Katz", "Golan", "Bar-On", "Azulay", "Sasson", "Harel",
    "Weiss", "Dahan", "Gabay", "Segal", "Tal", "Ben-David",
]


def generate_csvs():
    """Write transactions.csv and payouts.csv. Deterministic via a fixed seed."""
    random.seed(42)

    # The three mandated silent-failure orders.
    fixed = [
        {"order_id": "TT-2841", "date": "2026-06-03", "amount": 1180,
         "customer_name": "Noa Levi", "status": "charged"},
        {"order_id": "TT-2902", "date": "2026-06-08", "amount": 1340,
         "customer_name": "Itai Cohen", "status": "charged"},
        {"order_id": "TT-2977", "date": "2026-06-14", "amount": 680,
         "customer_name": "Maya Mizrahi", "status": "charged"},
    ]
    fixed_ids = {row["order_id"] for row in fixed}

    transactions = list(fixed)

    # ~57 more random orders to reach ~60 total.
    next_id = 2800
    while len(transactions) < 60:
        next_id += random.randint(1, 5)
        order_id = f"TT-{next_id}"
        if order_id in fixed_ids:
            continue
        day = random.randint(1, 28)
        amount = random.randint(150, 2500)
        name = f"{random.choice(FIRST_NAMES)} {random.choice(LAST_NAMES)}"
        transactions.append({
            "order_id": order_id,
            "date": f"2026-06-{day:02d}",
            "amount": amount,
            "customer_name": name,
            "status": "charged",
        })

    # Sort by date then id for a tidy, realistic-looking ledger.
    transactions.sort(key=lambda r: (r["date"], r["order_id"]))

    with open(TRANSACTIONS_FILE, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=["order_id", "date", "amount", "customer_name", "status"]
        )
        writer.writeheader()
        writer.writerows(transactions)

    # Payouts: a settlement for EVERY order except the three silent failures.
    payouts = []
    for t in transactions:
        if t["order_id"] in SILENT_FAILURE_IDS:
            continue  # never settled
        charge_day = int(t["date"].split("-")[2])
        settle_day = min(charge_day + random.randint(2, 3), 30)
        payouts.append({
            "order_id": t["order_id"],
            "settlement_date": f"2026-06-{settle_day:02d}",
            "settled_amount": t["amount"],
        })

    payouts.sort(key=lambda r: (r["settlement_date"], r["order_id"]))

    with open(PAYOUTS_FILE, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=["order_id", "settlement_date", "settled_amount"]
        )
        writer.writeheader()
        writer.writerows(payouts)

    return len(transactions), len(payouts)


# --------------------------------------------------------------------------- #
# STEP 2 - reconciliation (plain Python)
# --------------------------------------------------------------------------- #
def read_csv(path):
    with open(path, "r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def reconcile():
    transactions = read_csv(TRANSACTIONS_FILE)
    payouts = read_csv(PAYOUTS_FILE)

    settled_by_id = {p["order_id"]: p for p in payouts}

    total_charged = 0
    total_settled = sum(int(p["settled_amount"]) for p in payouts)
    silent_failures = []

    for t in transactions:
        if t["status"] != "charged":
            continue
        amount = int(t["amount"])
        total_charged += amount
        if t["order_id"] not in settled_by_id:
            silent_failures.append({
                "order_id": t["order_id"],
                "date": t["date"],
                "amount": amount,
                "customer_name": t["customer_name"],
            })

    gap = total_charged - total_settled
    failures_sum = sum(f["amount"] for f in silent_failures)

    return {
        "total_charged": total_charged,
        "total_settled": total_settled,
        "gap": gap,
        "silent_failures": silent_failures,
        "failures_count": len(silent_failures),
        "failures_sum": failures_sum,
        "tx_count": len([t for t in transactions if t["status"] == "charged"]),
    }


def money(n):
    return f"{NIS}{n:,}"


def print_report(r):
    line = "=" * 60
    print(line)
    print(f"  PayMe Pulse - Reconciliation Report")
    print(f"  Merchant: {STORE}   Period: June 2026")
    print(line)
    print(f"  Transactions charged : {r['tx_count']:>3}")
    print(f"  Total charged        : {money(r['total_charged']):>12}")
    print(f"  Total settled        : {money(r['total_settled']):>12}")
    print(f"  Reconciliation gap   : {money(r['gap']):>12}")
    print(line)
    if r["silent_failures"]:
        print(f"  SILENT FAILURES - charged but never settled: "
              f"{r['failures_count']} orders, {money(r['failures_sum'])}")
        print(f"  {'-' * 56}")
        print(f"  {'Order':<10}{'Date':<14}{'Amount':>12}   Customer")
        for f in r["silent_failures"]:
            print(f"  {f['order_id']:<10}{f['date']:<14}"
                  f"{money(f['amount']):>12}   {f['customer_name']}")
    else:
        print("  No silent failures - everything settled cleanly.")
    print(line)
    print()


# --------------------------------------------------------------------------- #
# STEP 3 - Claude explanation
# --------------------------------------------------------------------------- #
SYSTEM_PROMPT = (
    "You are PayMe Pulse, a reconciliation assistant built into PayMe that helps a "
    "small merchant. Explain in plain English which transactions were charged but "
    "never settled and what it means for their cash flow. Use two short sections "
    "with bold titles: 'What we found' and 'What to do next'. "
    "Posture for 'What to do next': PayMe Pulse resolves this proactively. Do NOT "
    "tell the merchant to contact or chase support, and do not give a numbered list "
    "of instructions. Frame the next step as the product automatically retrying the "
    "failed settlements on the merchant's behalf, with the merchant simply "
    "confirming. Keep 'What to do next' to one short message. "
    "Do not use double dashes or em dashes, use single dashes or commas. Keep dates "
    "as June. Be clear and calm, not salesy."
)


def build_user_message(r):
    lines = [
        f"Merchant: {STORE}",
        f"Period: June 2026",
        f"Total charged to customers: {money(r['total_charged'])}",
        f"Total settled to bank: {money(r['total_settled'])}",
        f"Reconciliation gap: {money(r['gap'])}",
        f"Silent failures (charged but never settled): "
        f"{r['failures_count']} orders totalling {money(r['failures_sum'])}",
        "",
        "The unsettled transactions:",
    ]
    for f in r["silent_failures"]:
        lines.append(
            f"- {f['order_id']}, charged {f['date']}, "
            f"{money(f['amount'])}, customer {f['customer_name']}"
        )
    return "\n".join(lines)


def explain(r):
    load_dotenv(os.path.join(HERE, ".env"))
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        sys.exit("ERROR: ANTHROPIC_API_KEY not found in .env")

    client = anthropic.Anthropic(api_key=api_key)
    user_message = build_user_message(r)

    for attempt in (1, 2):
        try:
            resp = client.messages.create(
                model=MODEL,
                max_tokens=MAX_TOKENS,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": user_message}],
            )
            return "".join(b.text for b in resp.content if b.type == "text")
        except Exception as exc:  # noqa: BLE001 - graceful, one retry
            if attempt == 1:
                print(f"  ! API error: {exc} - retrying in {RETRY_WAIT_SECONDS}s...")
                time.sleep(RETRY_WAIT_SECONDS)
            else:
                return f"(Could not generate explanation after retry: {exc})"


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main():
    n_tx, n_pay = generate_csvs()
    print(f"\nGenerated {n_tx} transactions and {n_pay} settlements "
          f"({TRANSACTIONS_FILE}, {PAYOUTS_FILE})\n")

    r = reconcile()
    print_report(r)

    print("-" * 60)
    print("  Plain-language explanation (from PayMe assistant)")
    print("-" * 60 + "\n")
    print(explain(r))
    print()


if __name__ == "__main__":
    main()
