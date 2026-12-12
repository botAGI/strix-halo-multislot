#!/usr/bin/env python3
"""Recompute the token-level comparisons of the journal (sections 5.6, 5.12, 5.14, 5.15, 7) from the dumps.

    verify_lp.py [results dir]          # default: ./results

Same arithmetic as accbench.lp_compare, and it reads both .json and .json.gz. For every pair it prints:
answers identical token for token, |dlogprob| of the chosen token on the common prefix (p99), mean approximate KL
over the shared top-5. The long-context prompts carry pseudonyms instead of tokens (see REDACTION.md); the
numbers are the same as on the raw dumps, because only "same token at the same position" is used.
"""
import gzip
import json
import math
import sys
from pathlib import Path

RES = Path(sys.argv[1] if len(sys.argv) > 1 else "results")
PAIRS = [
    ("lp-m0-a", "lp-m0-b", "no MTP twice (noise floor)"),
    ("lp-m0-a", "lppar-m0", "no MTP: one at a time vs 4 at once"),
    ("lp-m0-a", "lp-m2", "no MTP vs MTP 2, one at a time"),
    ("lppar-m0", "lppar-m2", "no MTP vs MTP 2, 4 at once"),
    ("lp-m0-a", "lp-mesa25", "Mesa 26.3.2 vs Mesa 25.2.8"),
    ("lp-m0-a", "lp-kv8-m0", "KV f16 vs KV q8_0 (K+V)"),
    ("lp-m0-a", "lp-kvv8-m0", "KV f16 vs V-only q8_0"),
    ("lp-m2", "lp-m3", "MTP 2 vs MTP 3"),
    ("lp-m2", "lp-gq-m2", "MTP 2 vs MTP 2 with GGML_VK_ALLOW_GRAPHICS_QUEUE=1"),
    ("lp-m2", "lp-postreboot-ref4", "MTP 2 morning vs fresh start after reboot, reference config"),
    ("lp-m2", "lp-final6-fresh", "MTP 2 morning vs fresh start after reboot, final config"),
    ("lp-m2", "lp-postreboot-m2", "MTP 2 morning vs after reboot, after smoke requests"),
    ("lp-final6-fresh", "lp-master-fresh", "node 2 vs the second machine, fresh start"),
    ("lp-master-fresh", "lp-master-postreboot", "second machine before vs after its reboot"),
]


def load(name):
    for p in (RES / f"acc-{name}.json", RES / f"acc-{name}.json.gz"):
        if p.exists():
            f = gzip.open(p, "rt", encoding="utf-8") if p.suffix == ".gz" else open(p, encoding="utf-8")
            with f:
                return {r["i"]: r for r in json.load(f)["lp"] if not r.get("error")}
    raise SystemExit(f"no dump for {name} in {RES}")


def compare(A, B):
    ident = 0
    dlp, kls = [], []
    key = lambda t, i: i if i is not None else t
    for i in sorted(set(A) & set(B)):
        a, b = A[i]["toks"], B[i]["toks"]
        n, j = min(len(a), len(b)), 0
        same = lambda x, y: (x["id"] == y["id"]) if (x.get("id") is not None and y.get("id") is not None) else (x["t"] == y["t"])
        while j < n and same(a[j], b[j]):
            dlp.append(abs((a[j]["lp"] or 0) - (b[j]["lp"] or 0)))
            pa = {key(t, i_): lp for t, i_, lp in a[j]["top"]}
            pb = {key(t, i_): lp for t, i_, lp in b[j]["top"]}
            kls.append(max(sum(math.exp(lp) * (lp - pb[t]) for t, lp in pa.items() if t in pb), 0.0))
            j += 1
        ident += j == len(a) == len(b)
    dlp.sort()
    q = lambda v, p: v[min(len(v) - 1, int(p * len(v)))] if v else float("nan")
    return ident, len(set(A) & set(B)), q(dlp, 0.99), (sum(kls) / len(kls) if kls else float("nan"))


for a, b, what in PAIRS:
    ident, n, p99, kl = compare(load(a), load(b))
    print(f"{ident:2d}/{n} identical | p99 |dlogprob| {p99:.3f} | mean KL {kl:.5f} | {what} ({a} vs {b})")
