#!/usr/bin/env python3
"""
Categorize WhatsApp chat export from a group of Israeli e-commerce store owners.

Pipeline:
  1. Read whatsapp.txt (utf-8).
  2. Parse into individual messages (joining multi-line messages).
  3. Strip out noise (system lines, attachments, bare links, one/two-word msgs).
  4. Batch the survivors (~40 per batch).
  5. Tag each message with Claude (claude-sonnet-4-6) into one taxonomy category.
  6. Collect responses into a master list.
  7. Save to categorized.json.
  8. Print a summary (total + per-category counts).
"""

import json
import os
import re
import sys
import time
from collections import Counter

from dotenv import load_dotenv
import anthropic

# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
HERE = os.path.dirname(os.path.abspath(__file__))
INPUT_FILE = os.path.join(HERE, "whatsapp.txt")
OUTPUT_FILE = os.path.join(HERE, "categorized.json")

MODEL = "claude-sonnet-4-6"
BATCH_SIZE = 15
MAX_TOKENS = 8000
RETRY_WAIT_SECONDS = 5

CATEGORIES = [
    "payments_processing",
    "payouts_settlement",
    "disputes_chargebacks",
    "invoicing",
    "vat_tax",
    "bookkeeping_accounting",
    "support_service",
    "inventory_management",
    "shipping_logistics",
    "platform_tech",
    "marketing_ads",
    "recommendations_vendors",
    "other",
]

# A message header looks like: "10/9/24, 15:09 - Sender Name: message"
# Day/month may be 1 or 2 digits; year 2 or 4 digits; time 24h H:MM or HH:MM.
MSG_HEADER_RE = re.compile(
    r"^(?P<date>\d{1,2}/\d{1,2}/\d{2,4}),\s+(?P<time>\d{1,2}:\d{2})\s+-\s+(?P<rest>.*)$"
)

# Within "rest", split sender from body at the first ": ". System lines have no
# "sender: body" structure, so this returns None for them.
SENDER_BODY_RE = re.compile(r"^(?P<sender>[^:]+):\s?(?P<body>.*)$", re.DOTALL)


# --------------------------------------------------------------------------- #
# 2. Parsing
# --------------------------------------------------------------------------- #
def parse_messages(path):
    """Parse the export into a list of dicts: {date, time, sender, body}.

    Lines that don't start with a timestamp are treated as continuations of the
    previous message and joined with a newline. Lines without a "sender: body"
    structure (system notices) get sender=None and are filtered out later.
    """
    messages = []
    current = None  # accumulates raw text lines for the in-progress message

    def flush(buf):
        if buf is None:
            return
        date, time_, raw = buf
        m = SENDER_BODY_RE.match(raw)
        if m:
            sender = m.group("sender").strip()
            body = m.group("body").strip()
        else:
            # System notice (no sender) — keep so noise filter can drop it.
            sender = None
            body = raw.strip()
        messages.append(
            {"date": date, "time": time_, "sender": sender, "body": body}
        )

    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            # Strip stray LRM/RLM/zero-width marks WhatsApp sprinkles in.
            probe = line.lstrip("‎‏‪‫‬ ")
            header = MSG_HEADER_RE.match(probe)
            if header:
                flush(current)
                current = [
                    header.group("date"),
                    header.group("time"),
                    header.group("rest"),
                ]
            else:
                if current is not None:
                    # Continuation of the current multi-line message.
                    current[2] += "\n" + line
                # else: leading junk before the first timestamp — ignore.
        flush(current)

    return messages


# --------------------------------------------------------------------------- #
# 3. Noise filtering
# --------------------------------------------------------------------------- #
SYSTEM_MARKERS = (
    "Messages and calls are end-to-end encrypted",
    "joined using this group's invite link",
    "joined using a group link",
    "was added",
    "created group",
    "left",
    "removed",
    "changed the subject",
    "changed this group's icon",
    "changed the group description",
    "changed their phone number",
    "You're now an admin",
    "added you",
    "turned on admin approval",
    "This message was deleted",
    "You deleted this message",
    "<Media omitted>",
    "null",
)

URL_RE = re.compile(r"https?://\S+|www\.\S+")
EDIT_TAG_RE = re.compile(r"<This message was edited>\s*$")
# Treat letters across scripts (incl. Hebrew) + digits as "word" characters.
WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)


def clean_body(body):
    """Remove trailing edit tags and the LRM marks WhatsApp adds to attachments."""
    body = EDIT_TAG_RE.sub("", body).strip()
    body = body.replace("‎", "").replace("‏", "").strip()
    return body


def is_noise(msg):
    """Return True if the message should NOT be sent to the LLM."""
    if msg["sender"] is None:
        return True  # system notice

    body = clean_body(msg["body"])
    if not body:
        return True

    # Any system-marker phrasing.
    for marker in SYSTEM_MARKERS:
        if marker in body:
            return True

    # Pure attachment lines, e.g. "Name.vcf (file attached)" or
    # "IMG-0001.jpg (file attached)". If stripping the attachment token leaves
    # nothing meaningful, it's noise.
    if "(file attached)" in body:
        residue = body.replace("(file attached)", "")
        residue = re.sub(r"\S+\.\w{2,5}\b", "", residue).strip()
        if len(WORD_RE.findall(residue)) <= 1:
            return True

    # Pure link (URL with no other meaningful text).
    no_urls = URL_RE.sub("", body).strip()
    if not no_urls and URL_RE.search(body):
        return True
    # Link + at most one stray word is still effectively a bare link.
    if URL_RE.search(body) and len(WORD_RE.findall(no_urls)) <= 1:
        return True

    # One- or two-word messages (greetings, "thanks", emoji-only, etc.).
    if len(WORD_RE.findall(body)) <= 2:
        return True

    return False


def filter_messages(messages):
    kept = []
    for m in messages:
        if not is_noise(m):
            m = dict(m)
            m["body"] = clean_body(m["body"])
            kept.append(m)
    return kept


# --------------------------------------------------------------------------- #
# 4 + 5. Batching & LLM tagging
# --------------------------------------------------------------------------- #
def build_prompt(batch):
    taxonomy = "\n".join(f"   - {c}" for c in CATEGORIES)
    # Number the messages so the model can align its output array to the input.
    lines = []
    for i, m in enumerate(batch):
        sender = m["sender"] or "unknown"
        # Keep each message on a single logical entry; collapse internal newlines.
        text = m["body"].replace("\n", " ").strip()
        lines.append(
            json.dumps(
                {"index": i, "date": m["date"], "sender": sender, "message": text},
                ensure_ascii=False,
            )
        )
    payload = "\n".join(lines)

    return f"""You are tagging WhatsApp messages from a group of Israeli e-commerce store owners. Most messages are in Hebrew.

For EACH input message, assign exactly ONE primary category from this taxonomy:
{taxonomy}

Category guidance:
   - payments_processing: issues accepting/charging customer payments, gateway errors
   - payouts_settlement: money not arriving, payout delays, "where is my money"
   - disputes_chargebacks: chargebacks, customer disputes, fraud, refunds
   - invoicing: creating/sending invoices, invoice requirements
   - vat_tax: VAT, tax reporting, חשבונית מס, compliance
   - bookkeeping_accounting: רואה חשבון, reconciliation, bookkeeping tools
   - support_service: complaints about a vendor's support being unreachable/unhelpful
   - inventory_management: stock, product trees, inventory sync
   - shipping_logistics: delivery, couriers, fulfillment
   - platform_tech: Shopify/Wix/WooCommerce setup, plugins, site building
   - marketing_ads: campaigns, social, ads, SEO
   - recommendations_vendors: asking for a tool/freelancer/service recommendation
   - other: anything that doesn't fit

For each message, return a JSON object with EXACTLY these keys:
{{ "i": <index>, "category": "...", "mentions_money": true/false, "pain_level": "low/medium/high", "names_a_vendor": "vendor name or null" }}

Rules:
- "i" must be the integer "index" of the message you are tagging (copy it through).
- Do NOT echo the message text, sender, or date back — return only the index and tags.
- "category" must be one of the taxonomy values verbatim.
- "mentions_money": true if the message references money, fees, prices, or amounts.
- "pain_level": how much frustration/urgency the message expresses (low/medium/high).
- "names_a_vendor": the specific tool/company/freelancer name if one is named, else null.
- Return one object per input message; every input index must appear exactly once.

Return ONLY a valid JSON array of these objects. No preamble, no explanation, no markdown fences.

Input messages (one JSON object per line):
{payload}
"""


def extract_json_array(text):
    """Pull a JSON array out of the model's reply, tolerating stray wrapping."""
    text = text.strip()
    # Strip ```json ... ``` fences if the model added them despite instructions.
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
        text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("[")
        end = text.rfind("]")
        if start != -1 and end != -1 and end > start:
            return json.loads(text[start : end + 1])
        raise


TAG_KEYS = ("category", "mentions_money", "pain_level", "names_a_vendor")


def merge_tags(batch, tagged):
    """Merge index-keyed tag objects back onto the original full messages.

    The model returns only {"i", ...tags}; we rebuild the full records here so
    categorized.json keeps the message text, sender, and date.
    """
    by_index = {}
    for obj in tagged:
        if isinstance(obj, dict) and "i" in obj:
            try:
                by_index[int(obj["i"])] = obj
            except (TypeError, ValueError):
                continue

    merged = []
    for i, m in enumerate(batch):
        tag = by_index.get(i, {})
        record = {
            "message": m["body"],
            "sender": m["sender"] or "unknown",
            "date": m["date"],
            "category": tag.get("category", "other"),
            "mentions_money": tag.get("mentions_money", False),
            "pain_level": tag.get("pain_level", "low"),
            "names_a_vendor": tag.get("names_a_vendor"),
        }
        merged.append(record)
    return merged


def tag_batch(client, batch):
    """Call Claude for one batch, with a single retry on failure.

    Returns the full message records with tags merged back on by index.
    """
    prompt = build_prompt(batch)

    for attempt in (1, 2):
        try:
            resp = client.messages.create(
                model=MODEL,
                max_tokens=MAX_TOKENS,
                messages=[{"role": "user", "content": prompt}],
            )
            text = "".join(
                block.text for block in resp.content if block.type == "text"
            )
            tagged = extract_json_array(text)
            if not isinstance(tagged, list):
                raise ValueError("Model did not return a JSON array")
            return merge_tags(batch, tagged)
        except Exception as exc:  # noqa: BLE001 - graceful, with one retry
            if attempt == 1:
                print(f"    ! error: {exc} — retrying in {RETRY_WAIT_SECONDS}s...")
                time.sleep(RETRY_WAIT_SECONDS)
            else:
                print(f"    ! error again: {exc} — skipping this batch.")
                return []


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main():
    load_dotenv(os.path.join(HERE, ".env"))
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        sys.exit("ERROR: ANTHROPIC_API_KEY not found in .env")

    if not os.path.exists(INPUT_FILE):
        sys.exit(f"ERROR: input file not found: {INPUT_FILE}")

    client = anthropic.Anthropic(api_key=api_key)

    print(f"Reading {INPUT_FILE} ...")
    messages = parse_messages(INPUT_FILE)
    print(f"Parsed {len(messages)} raw messages.")

    kept = filter_messages(messages)
    print(
        f"Kept {len(kept)} messages after noise filtering "
        f"({len(messages) - len(kept)} dropped)."
    )

    batches = [kept[i : i + BATCH_SIZE] for i in range(0, len(kept), BATCH_SIZE)]
    total_batches = len(batches)
    print(f"Tagging in {total_batches} batches of up to {BATCH_SIZE} ...\n")

    results = []
    for n, batch in enumerate(batches, start=1):
        print(f"Processing batch {n} of {total_batches}...")
        tagged = tag_batch(client, batch)
        results.extend(tagged)

        # Incremental save so a long run is never lost on interruption.
        with open(OUTPUT_FILE, "w", encoding="utf-8") as fh:
            json.dump(results, fh, ensure_ascii=False, indent=2)

    print(f"\nSaved {len(results)} tagged messages to {OUTPUT_FILE}")

    # --- Summary ---
    counts = Counter(
        item.get("category", "unknown")
        for item in results
        if isinstance(item, dict)
    )
    print("\n=== Summary ===")
    print(f"Total messages tagged: {len(results)}")
    print("Per-category counts:")
    for category in CATEGORIES:
        print(f"  {category:<26} {counts.get(category, 0)}")
    # Any categories the model invented outside the taxonomy.
    extras = {k: v for k, v in counts.items() if k not in CATEGORIES}
    for k, v in sorted(extras.items(), key=lambda kv: -kv[1]):
        print(f"  {k:<26} {v}  (off-taxonomy)")


if __name__ == "__main__":
    main()
