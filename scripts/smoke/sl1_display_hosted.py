"""Large-assembly smoke (slice S1, gate I1.6), hosted form: runs sl1_display.py with `--hosted`.

scripts/smoke/run_all.sh runs each s*.py once with no arguments, so this one-line script is how the cumulative gate
(and CI) runs the `--hosted` form. Prints `SMOKE SL1 OK` and exits 0, or the reason and exits 1.
"""
import os
import runpy
import sys

sys.argv = [sys.argv[0], "--hosted"]
runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "sl1_display.py"), run_name="__main__")
