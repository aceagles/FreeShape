"""Folder mode never loads the hosted package: a fresh interpreter imports freeshape.serve and builds a server."""
import subprocess
import sys

CODE = """
import os, sys, tempfile
from freeshape import serve, doc_registry as docregistry
tmp = tempfile.mkdtemp()
root = os.path.join(tmp, "Documents")
os.makedirs(root)
registry = docregistry.DocRegistry(os.path.join(tmp, "data", docregistry.REGISTRY_NAME))
server = serve.make_server(None, 0, registry=registry, root=root)
serve.close_all(server)
print("LOADED:" + ",".join(sorted(m for m in sys.modules if m == "freeshape.hosted" or m.startswith("freeshape.hosted."))))
"""


def test_folder_mode_server_loads_no_hosted_module():
    proc = subprocess.run([sys.executable, "-c", CODE], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().splitlines()[-1] == "LOADED:", proc.stdout
