"""Repeatable 1024px CPU measurements. Run with python -m tests.benchmark_fusion."""

import json
import os
import platform
import time

import cv2
import numpy as np
import psutil

from app.core import fusion
from app.core.retouch import picture


def main():
    rng = np.random.default_rng(311)
    n = 1024
    base = rng.normal(139, 3, (n, n, 1)).astype(np.uint8).repeat(3, axis=2)
    mask = np.zeros((n, n), bool)
    mask[184:840, 165:849] = True
    src = base.copy()
    src[mask] = [168, 129, 98]
    base[395:630, 405:630] = 75
    cache = {}
    process = psutil.Process()
    opts = {"mode": "smart", "align": True, "width": 16, "manual": True}
    cv2.ocl.setUseOpenCL(False)

    def compare():
        t = time.perf_counter()
        choices, r, _ = fusion.compare(base, src, mask, opts, cache=cache)
        assert not np.any(choices["M"]["output"][~mask] != base[~mask])
        return (
            round(1000 * (time.perf_counter() - t), 1),
            len(choices),
            r["registration_cached"],
        )

    cold, count, hit = compare()
    assert not hit
    trials, quick = [], []
    for i in range(20):
        opts["left"] = {"light": i % 11 - 5, "width": 5 + i % 8}
        start = time.perf_counter()
        img, _ = fusion.manual_preview(*cache["manual"], opts)
        picture(img)
        quick.append(round(1000 * (time.perf_counter() - start), 1))
        elapsed, _, hit = compare()
        assert hit
        trials.append(elapsed)
        print(i, quick[-1], elapsed, flush=True)
    print(
        json.dumps(
            {
                "cpu": os.getenv("PROCESSOR_IDENTIFIER", platform.processor()),
                "ram_gib": round(psutil.virtual_memory().total / 2**30, 1),
                "peak_mib": round(
                    getattr(
                        process.memory_info(), "peak_wset", process.memory_info().rss
                    )
                    / 2**20,
                    1,
                ),
                "size": n,
                "layers": 1,
                "candidates": count,
                "cold_ms": cold,
                "warm_p95_ms": round(float(np.percentile(trials, 95)), 1),
                "preview_png_p95_ms": round(float(np.percentile(quick, 95)), 1),
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
