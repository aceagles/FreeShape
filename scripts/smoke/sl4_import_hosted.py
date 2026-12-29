"""Large-assembly smoke (slice S4, gate I4.8), hosted form: runs sl4_import.py with `--hosted`.

scripts/smoke/run_all.sh runs each s*.py once with no arguments, so this one-line script is how the cumulative gate
(and CI) runs the `--hosted` form. Prints `SMOKE SL4 OK` and exits 0, or the reason and exits 1.
"""
import os
import runpy
import sys

sys.argv = [sys.argv[0], "--hosted"]
runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "sl4_import.py"), run_name="__main__")
