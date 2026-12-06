#!/usr/bin/env python3
"""Summarise a Sahara batch with the M177 metric set.

One row per round plus the pooled numbers, so a change can be judged without
re-deriving them by hand:

    mean depth              average number of images that completed
    boundary survival       sum(n) / sum(n+1), i.e. per-boundary success rate
    n<=3 share              how many rounds died in the first three images

Pass a tag range and, optionally, --split even to compare alternating arms
(run_batch.sh AB_HIRES writes the arm to the round's stdout, not the log, so
the split is by round parity).

Usage: batch-stats.py 4601 4720 [--split even] [--dir logs]
"""
import argparse
import glob
import os
import re
import statistics

LOG_RE = re.compile(r"lmi-sahara-r(\d+)-(\d+)\.log$")


def find_log(directory, tag):
    hits = glob.glob(os.path.join(directory, f"lmi-sahara-r{tag}-*.log"))
    if not hits:
        return None
    # Tags are reused across batches; always take the newest file.
    return max(hits, key=os.path.getmtime)


def round_depth(path):
    chain = re.findall(r"end_of_image: image=(\d+) status=0", open(path, errors="replace").read())
    return len(chain), ">".join(chain)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("first", type=int)
    ap.add_argument("last", type=int)
    ap.add_argument("--split", choices=["even", "odd"], help="report this arm only")
    ap.add_argument("--dir", default="/home/jin/lmi/logs")
    args = ap.parse_args()

    rows = []
    for tag in range(args.first, args.last + 1):
        if args.split == "even" and tag % 2:
            continue
        if args.split == "odd" and not tag % 2:
            continue
        path = find_log(args.dir, tag)
        if path is None:
            print(f"r{tag:<5} (no log)")
            continue
        depth, chain = round_depth(path)
        rows.append(depth)
        print(f"r{tag:<5} n={depth:<3} {chain or 'none'}")

    if not rows:
        return
    total = len(rows)
    mean = statistics.mean(rows)
    sem = statistics.stdev(rows) / total ** 0.5 if total > 1 else 0.0
    survival = sum(rows) / sum(r + 1 for r in rows)
    small = sum(1 for r in rows if r <= 3) / total
    print()
    print(f"rounds={total}  mean={mean:.3f} +-{sem:.3f}  "
          f"survival={survival:.1%}  n<=3={small:.1%}  max={max(rows)}")


if __name__ == "__main__":
    main()
