# PayMe Pulse — Analysis & Reconciliation Agents

This repo contains the agent pipeline behind **PayMe Pulse**, a product concept built for a PayMe product assignment. The task: take a messy WhatsApp export of e-commerce merchants discussing their problems, find the highest commercial-value opportunity, and build a proof of concept.

These scripts are the analysis and reconciliation engine behind that work. The merchant-facing prototype is separate.

---

## The approach

A two-stage analysis pipeline turned 12,396 raw messages into a ranked opportunity, then a reconciliation agent demonstrates the core product engine.

The principle throughout: **use deterministic code where the logic is exact (counting, matching financial records), and use the LLM only where reasoning or language is actually needed.** You don't want a model guessing which payments are missing.

---

## The scripts

### 1. `categorize.py` — classification agent
Reads the raw WhatsApp export, parses and de-noises it, then tags every one of the 12,396 messages by category, whether it mentions money, and pain level. Runs in batches via the Claude API. Output: `categorized.json`.

### 2. `analyze.py` — analysis & strategy
Computes hard statistics locally in plain Python (no LLM): per-category counts, money-mention rates, pain breakdown. Then passes the stats plus sample evidence to a single strategist call that ranks the opportunities by commercial value. Output: `opportunities.md` (included).

### 3. `reconcile.py` — reconciliation agent
The core product engine. Reconciles what customers were charged (`transactions.csv`) against what actually settled to the bank (`payouts.csv`), finds transactions that were charged but never settled (silent failures), and uses the Claude API to explain them in plain language for a non-technical merchant. The matching is deterministic; the explanation is the agent.

Run it:
```
python reconcile.py
```
It finds 3 silent failures totalling ₪3,200 out of 60 transactions, and prints a reconciliation report plus a plain-language explanation.

---

## Setup

```
pip install -r requirements.txt
```

Create a `.env` file with your key:
```
ANTHROPIC_API_KEY=your_key_here
```

Then run any script, e.g. `python reconcile.py`.

---

## Note on data
The raw WhatsApp export and the full `categorized.json` are not included, as the source data belongs to the assignment. `opportunities.md` (the strategic analysis output) is included.
