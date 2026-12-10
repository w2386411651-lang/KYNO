#!/usr/bin/env python3
"""Only entry point; set CPU limits before importing numerical libraries."""
import os
import sys

for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
    os.environ[key] = "1"
os.environ["CUDA_VISIBLE_DEVICES"] = ""
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
sys.dont_write_bytecode = True
if os.name == "posix":
    os.nice(max(0, 10 - os.nice(0)))

from interface_metrics.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
