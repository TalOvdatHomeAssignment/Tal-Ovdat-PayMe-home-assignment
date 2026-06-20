#!/usr/bin/env python3
"""
Analyze the tagged WhatsApp dataset (categorized.json).

PART 1 (local, no API):
  For the money-layer categories, compute counts, money-mention rate, and
  pain-level breakdown, plus up to 8 sample messages per category (prioritizing
  high pain + mentions_money). Print and save to stats.json.

PART 2 (one Claude call):
  Send the stats + samples to claude-sonnet-4-6 acting as a product strategist
  and ask for the single highest-value opportunity plus the top 3 overall.
  Print and save to opportunities.md.
"""

import json
import os
import sys

from dotenv import load_dotenv
import anthropic

# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
HERE = os.path.dirname(os.path.abspath(__file__))
INPUT_FILE = os.path.join(HERE, "categorized.json")
STATS_FILE = os.path.join(HERE, "stats.json")
OPPS_FILE = os.path.join(HERE, "opportunities.md")

MODEL = "claude-sonnet-4-6"
MAX_TOKENS = 4000
SAMPLES_PER_CATEGORY = 8

MONEY_LAYER_CATEGORIES = [
    "payments_processing",
    "payouts_settlement",
    "disputes_chargebacks",
    "invoicing",
    "vat_tax",
    "bookkeeping_accounting",
    "support_service",
]

PAYME_CONTEXT = (
    "PayMe is an Israeli fintech offering payments, payouts, invoicing, and "
    "bookkeeping for small businesses. This data is from a WhatsApp group of "
    "Israeli e-commerce merchants discussing their problems. Identify the single "
    "highest commercial-value opportunity PayMe could build for this audience, "
    "then propose the top 3 opportunities overall. For each: the problem, who it "
    "hurts, why it's commercially valuable to PayMe specifically, and the main "
    "tradeoff or risk of building it. Ground your reasoning in the stats and the "
    "actual quotes. Be specific, not generic."
)

PAIN_ORDER = {"high": 0, "medium": 1, "low": 2}


# --------------------------------------------------------------------------- #
# PART 1 — local stats
# --------------------------------------------------------------------------- #
def is_money(rec):
    return rec.get("mentions_money") is True


def sample_rank(rec):
    """Sort key: high pain first, then money-mentioning first."""
    pain = PAIN_ORDER.get(rec.get("pain_level"), 3)
    money = 0 if is_money(rec) else 1
    return (pain, money)


def compute_stats(records):
    """Return an ordered dict of per-category stats for the money-layer cats."""
    stats = {}
    for category in MONEY_LAYER_CATEGORIES:
        recs = [r for r in records if r.get("category") == category]
        total = len(recs)
        money_recs = [r for r in recs if is_money(r)]
        money_count = len(money_recs)
        money_pct = round(100 * money_count / total, 1) if total else 0.0

        pain = {"high": 0, "medium": 0, "low": 0}
        for r in recs:
            level = r.get("pain_level")
            if level in pain:
                pain[level] += 1

        # Samples: prioritize high pain + mentions_money, keep full text.
        ranked = sorted(recs, key=sample_rank)
        samples = [
            {
                "message": r.get("message", ""),
                "sender": r.get("sender", "unknown"),
                "date": r.get("date", ""),
                "pain_level": r.get("pain_level"),
                "mentions_money": r.get("mentions_money"),
                "names_a_vendor": r.get("names_a_vendor"),
            }
            for r in ranked[:SAMPLES_PER_CATEGORY]
        ]

        stats[category] = {
            "total_messages": total,
            "mentions_money_count": money_count,
            "mentions_money_pct": money_pct,
            "pain_breakdown": pain,
            "samples": samples,
        }
    return stats


def print_stats(stats):
    print("=" * 72)
    print("PART 1 — Money-layer category stats")
    print("=" * 72)
    header = f"{'category':<24}{'total':>7}{'$ cnt':>7}{'$ %':>7}{'high':>6}{'med':>6}{'low':>6}"
    print(header)
    print("-" * len(header))
    for category in MONEY_LAYER_CATEGORIES:
        s = stats[category]
        p = s["pain_breakdown"]
        print(
            f"{category:<24}"
            f"{s['total_messages']:>7}"
            f"{s['mentions_money_count']:>7}"
            f"{s['mentions_money_pct']:>6}%"
            f"{p['high']:>6}{p['medium']:>6}{p['low']:>6}"
        )
    print()

    # Show the prioritized samples per category.
    for category in MONEY_LAYER_CATEGORIES:
        s = stats[category]
        print(f"--- {category}: top {len(s['samples'])} sample messages ---")
        for i, sm in enumerate(s["samples"], 1):
            flags = []
            if sm["pain_level"]:
                flags.append(f"pain={sm['pain_level']}")
            if sm["mentions_money"]:
                flags.append("$")
            if sm["names_a_vendor"]:
                flags.append(f"vendor={sm['names_a_vendor']}")
            text = sm["message"].replace("\n", " ")
            print(f"  {i}. [{', '.join(flags)}] {text}")
        print()


# --------------------------------------------------------------------------- #
# PART 2 — strategist API call
# --------------------------------------------------------------------------- #
def build_strategist_prompt(stats):
    """Compact, readable stats + samples block for the model."""
    lines = []
    lines.append("STATS (money-layer categories):\n")
    for category in MONEY_LAYER_CATEGORIES:
        s = stats[category]
        p = s["pain_breakdown"]
        lines.append(
            f"- {category}: total={s['total_messages']}, "
            f"mentions_money={s['mentions_money_count']} ({s['mentions_money_pct']}%), "
            f"pain[high={p['high']}, medium={p['medium']}, low={p['low']}]"
        )

    lines.append("\nSAMPLE MESSAGES (prioritized: high pain + money), full text:\n")
    for category in MONEY_LAYER_CATEGORIES:
        s = stats[category]
        if not s["samples"]:
            continue
        lines.append(f"### {category}")
        for sm in s["samples"]:
            text = sm["message"].replace("\n", " ").strip()
            tag = f"(pain={sm['pain_level']}, money={sm['mentions_money']}"
            if sm["names_a_vendor"]:
                tag += f", vendor={sm['names_a_vendor']}"
            tag += ")"
            lines.append(f"  - {tag} {text}")
        lines.append("")

    data_block = "\n".join(lines)

    return (
        f"{PAYME_CONTEXT}\n\n"
        f"Here is the data to ground your analysis. The messages are mostly in "
        f"Hebrew; reason over them directly and quote them (translating to "
        f"English where helpful) to support each point.\n\n"
        f"{data_block}\n\n"
        f"Structure your answer in Markdown:\n"
        f"1. ## The single highest-value opportunity — name it, then justify with "
        f"specific stats and quotes.\n"
        f"2. ## Top 3 opportunities overall — for EACH: **Problem**, **Who it "
        f"hurts**, **Why it's valuable to PayMe specifically**, **Main "
        f"tradeoff/risk**.\n"
        f"Cite numbers from the stats and quote real messages. Be specific."
    )


def get_opportunities(stats):
    load_dotenv(os.path.join(HERE, ".env"))
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        sys.exit("ERROR: ANTHROPIC_API_KEY not found in .env")

    client = anthropic.Anthropic(api_key=api_key)
    prompt = build_strategist_prompt(stats)

    print("=" * 72)
    print("PART 2 — Calling Claude as product strategist...")
    print("=" * 72)
    resp = client.messages.create(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        messages=[{"role": "user", "content": prompt}],
    )
    return "".join(b.text for b in resp.content if b.type == "text")


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main():
    if not os.path.exists(INPUT_FILE):
        sys.exit(f"ERROR: {INPUT_FILE} not found. Run categorize.py first.")

    with open(INPUT_FILE, "r", encoding="utf-8") as fh:
        records = json.load(fh)
    print(f"Loaded {len(records)} tagged messages from {INPUT_FILE}\n")

    # PART 1
    stats = compute_stats(records)
    print_stats(stats)
    with open(STATS_FILE, "w", encoding="utf-8") as fh:
        json.dump(stats, fh, ensure_ascii=False, indent=2)
    print(f"Saved stats to {STATS_FILE}\n")

    # PART 2
    answer = get_opportunities(stats)
    print("\n" + answer + "\n")
    with open(OPPS_FILE, "w", encoding="utf-8") as fh:
        fh.write(answer.rstrip() + "\n")
    print(f"Saved opportunities to {OPPS_FILE}")


if __name__ == "__main__":
    main()
