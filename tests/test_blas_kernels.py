"""numpy's OpenBLAS kernels in this environment can do the sketch solver's largest least-squares solves.

The gate pins OpenBLAS kernels (OPENBLAS_CORETYPE, .github/workflows/gate.yml) so sketch goldens match across CPUs.
Forced Haswell kernels segfault a least-squares solve of about 500 x 250 and up on AMD Zen 4/5 (scipy-openblas 0.3.34,
2027-01-01), which upstream 3.4's solver reaches (test_qa_sketch_solver_fuzz): the crash took whole pytest shards down
with no test named. The solve runs in a child process, with the same environment, so a bad pin fails here by name."""
import os
import subprocess
import sys

CODE = """
import numpy as np
rng = np.random.default_rng(0)
for n, m in ((300, 150), (600, 300), (1200, 600)):
    a = rng.random((n, m)); b = rng.random(n)
    x = np.linalg.lstsq(a, b, rcond=None)[0]
    assert x.shape == (m,)
print("ok")
"""


def test_a_large_least_squares_solve_runs_with_this_environments_blas_kernels():
    r = subprocess.run([sys.executable, "-c", CODE], capture_output=True, text=True, timeout=300, env=dict(os.environ))
    assert r.returncode == 0 and r.stdout.strip() == "ok", (
        f"numpy lstsq died (exit {r.returncode}) with OPENBLAS_CORETYPE={os.environ.get('OPENBLAS_CORETYPE')!r}: "
        f"{r.stderr[-500:]}")
