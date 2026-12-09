#!/usr/bin/env python3
"""Read the human-review CSV one row at a time (transposed), or list rows compactly.

Usage:
  python3 view_review_row.py <row-number>        # show one data row vertically (1-based)
  python3 view_review_row.py <row-number> -n 5   # show 5 rows starting at row-number
  python3 view_review_row.py --slot <slot_id>    # show the row(s) for a slot
  python3 view_review_row.py --list              # compact index of every row
  python3 view_review_row.py --list --todo       # only rows still UNREVIEWED/blank
"""
import argparse
import csv
import sys
from pathlib import Path

CSV = Path(__file__).resolve().parent / (
    "workflow2-customer-service/results/workflow2_phase1_20261103_210112/"
    "analysis_offline_20261104_3d072433_en/human_review_complete.csv"
)
CRITERIA = ["record_alignment", "relevance", "grounding", "coverage", "status_responsibility"]
LONG = {"answer", "original_record", "observed_record", "user_question",
        "expected_issues", "machine_screening_evidence"}


def load():
    with CSV.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def show_row(r, idx, total):
    print("=" * 100)
    print(f"ROW {idx}/{total}   slot={r['slot_id']}   event={r['event_id']}   "
          f"scenario={r['scenario']}   policy={r['policy']}   retained={r.get('retained')}")
    print("=" * 100)
    for k, v in r.items():
        v = (v or "").strip()
        tag = " <-- FILL" if k in CRITERIA + ["rationale", "reviewer", "review_timestamp"] else ""
        if k in LONG:
            print(f"\n## {k}{tag}\n{v}\n")
        else:
            print(f"{k:28}: {v}{tag}")
    print()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("row", nargs="?", type=int)
    p.add_argument("-n", type=int, default=1, help="number of rows to show")
    p.add_argument("--slot")
    p.add_argument("--list", action="store_true")
    p.add_argument("--todo", action="store_true")
    a = p.parse_args()
    rows = load()
    total = len(rows)

    if a.list:
        for i, r in enumerate(rows, 1):
            done = all((r.get(c) or "").strip() and (r.get(c) or "").strip() != "UNREVIEWED" for c in CRITERIA)
            if a.todo and done:
                continue
            mark = "ok " if done else "-- "
            print(f"{i:4} {mark} {r['slot_id']:48} {r['event_id']}")
        return

    if a.slot:
        hits = [(i, r) for i, r in enumerate(rows, 1) if r["slot_id"] == a.slot]
        if not hits:
            sys.exit(f"No rows for slot {a.slot}")
        for i, r in hits:
            show_row(r, i, total)
        return

    if not a.row:
        sys.exit("Give a row number, --slot <id>, or --list")
    start = max(1, a.row)
    for i in range(start, min(start + a.n, total + 1)):
        show_row(rows[i - 1], i, total)


if __name__ == "__main__":
    main()
