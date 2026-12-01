#!/usr/bin/env python3
"""Run every test of the gate project and print one total.   python3 tests/run_all.py   (about 70 seconds: the demo tests wait for a bucket to refill)"""
import os, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__))
total = passed = 0
for name in ("test_stack.py", "test_handler.py", "test_search.py", "test_loader.py", "test_demo.py", "test_index_count.py"):
    done = subprocess.run([sys.executable, os.path.join(HERE, name)], capture_output=True, text=True)
    last = [l for l in done.stdout.splitlines() if "checks passed" in l]
    n_ok, n_all = (int(last[-1].split()[0]), int(last[-1].split()[2])) if last else (0, 0)
    total, passed = total + n_all, passed + n_ok
    print(f"{name:18s} {last[-1].strip() if last else 'NO RESULT: ' + done.stderr.strip()[-200:]}")
print(f"\nTOTAL: {passed} of {total} checks passed")
raise SystemExit(0 if passed == total and total > 0 else 1)
