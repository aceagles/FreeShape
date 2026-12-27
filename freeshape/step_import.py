"""Building the "import" feature of a STEP or BREP file, with no Qt: the desktop's Import STEP command
(`MainWindow.import_step_file`) and `freeshape serve` (POST .../import) both make the feature here.

The served feature carries the file's bytes inline (base64 `params.data`); `PartStudioDoc.add_feature` turns that
into a held blob before it first builds (I4.9). The desktop's is handed its Part Studio and holds the blob at once.
The parse happens when the feature builds, in the tab's worker."""
from __future__ import annotations

import base64
import os

from . import blobstore
from .document import PartStudioDoc
from .export_options import display_name

MAX_FILE_NAME = 100             # longest file name kept for display
STEP_MAGIC = b"ISO-10303-21;"
BREP_MAGIC = b"DBRep_DrawableShape"
_BOM = b"\xef\xbb\xbf"


def sniff(raw) -> str | None:
    """"step" or "brep" when `raw` starts, after a UTF-8 BOM and whitespace, with the magic of that format, else None."""
    head = bytes(raw[:64])
    if head.startswith(_BOM):
        head = head[len(_BOM):]
    head = head.lstrip()
    if head.startswith(STEP_MAGIC):
        return "step"
    if head.startswith(BREP_MAGIC):
        return "brep"
    return None


def clean_file_name(name, kind="step") -> str:
    """`name` as shown, never as a path: what follows the last `/` or `\\`, control characters dropped, at most
    MAX_FILE_NAME characters. A name with nothing left is "import.step" / "import.brep". The feature reads a file
    as BREP by its extension (`features.is_brep_name`), so the name ends in an extension of `kind`; where it does
    not, the right one is appended (`a.brep` holding STEP is `a.brep.step`)."""
    text = display_name(name)
    ext = ".brep" if kind == "brep" else ".step"
    if not text or set(text) <= {"."}:
        return "import" + ext
    exts = (".brep", ".brp") if kind == "brep" else (".step", ".stp")
    own = next((e for e in exts if text.lower().endswith(e)), None)
    stem = text[:-len(own)] if own else text
    own = text[len(stem):] if own else ext                   # the extension as the name spells it
    return stem[:MAX_FILE_NAME - len(own)] + own


def import_feature(fname, raw, doc=None) -> dict:
    """The import feature for the file `fname` holding `raw`. With `doc` it is made by `doc.make_feature` (the
    desktop: the id and the type's defaults come from the Part Studio) and `doc` holds the bytes as the feature's
    blob, so a big file is never copied into base64 text; without, the id is "", the bytes travel inline in
    `params.data` and the engine gives the feature its id and its blob when it adds it."""
    if doc is not None:
        f = doc.make_feature("import")
        f["name"] = "Import " + fname
        key = blobstore.key_of(raw)
        doc._blob_bytes[key] = raw          # held as the file's blob (I4.9), never as base64 text in the feature
        f["params"] = {"blob": key, "filename": fname}
        return f
    return import_feature_base64(fname, base64.b64encode(raw).decode())


def import_feature_base64(fname, text) -> dict:
    """`import_feature` without `doc` for bytes already written as base64 `text`, so a caller holding a big file can
    let go of the bytes before the edit is made (freeshape/serve.py `_import`)."""
    f = {"id": "", "type": "import", "suppressed": False, "name": "Import " + fname}
    f["params"] = {"data": text, "filename": fname}
    return f


def import_feature_blob(fname, key) -> dict:
    """`import_feature` for a file already kept among the tab's blobs under `key` (hosted mode: the edit then names
    the key and never carries the bytes)."""
    f = {"id": "", "type": "import", "suppressed": False, "name": "Import " + fname}
    f["params"] = {"blob": key, "filename": fname}
    return f


def new_studio(fname) -> PartStudioDoc:
    """An empty Part Studio named after the file (its name without the extension)."""
    doc = PartStudioDoc()
    doc.name = os.path.splitext(fname)[0]
    return doc
