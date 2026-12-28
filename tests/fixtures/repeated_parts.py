"""Generated repeated-parts assembly: `shapes` distinct solids, each placed `copies` times on a grid, written as
an XCAF assembly (one shape label per distinct solid, `copies` located references to it), which is how a CAD
export writes repeated parts. The reader gives placed copies that share one TShape. No file is committed:
tests call `build(path)` into a temp folder."""
import random
import re

PITCH = 50.0            # mm, between neighbouring copies of a shape
COLUMNS = 5             # copies per grid row; rows follow along y
ROW_GAP = 50.0          # extra y distance between one shape's grid and the next
_TIMESTAMP = re.compile(rb"(FILE_NAME\s*\(\s*'[^']*'\s*,\s*)'[^']*'")

_NAUO = re.compile(rb"(NEXT_ASSEMBLY_USAGE_OCCURRENCE\()'[^']*'([^;]*);")


def spacing(pitch=PITCH):
    """The centre distance between copy 0 and copy 1 of any shape (they sit side by side along x)."""
    return float(pitch)


def _solid(i, rng):
    """Distinct solid number i, centred on the origin. Kinds cycle box, cylinder, holed plate; size and detail
    grow with i so triangle counts rise by well over 10x from the smallest to the largest."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.gp import gp_Pnt, gp_Ax2, gp_Dir
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Trsf, gp_Vec

    j = 1.0 + rng.uniform(-0.04, 0.04)
    grow = 1.0 + 0.5 * i / 11            # 1 .. 1.5 across the set
    kind = i % 3
    if kind == 0:
        shape = BRepPrimAPI_MakeBox(8 * grow * j, 6 * grow, 5 + i * 0.3).Shape()
    elif kind == 1:
        shape = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), 8 * grow * j, 12 + i).Shape()
    else:
        side = 30.0
        shape = BRepPrimAPI_MakeBox(side * j, side, 3).Shape()
        n = 2 + i // 3 * 1                # holes per side: 2..5
        step = side / (n + 1)
        for a in range(n):
            for b in range(n):
                hole = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(step * (a + 1) * j, step * (b + 1), -1),
                                                       gp_Dir(0, 0, 1)), 1.0 + 0.04 * i, 5).Shape()
                shape = BRepAlgoAPI_Cut(shape, hole).Shape()
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box)
    lo, hi = box.CornerMin(), box.CornerMax()
    x0, y0, z0, x1, y1, z1 = lo.X(), lo.Y(), lo.Z(), hi.X(), hi.Y(), hi.Z()
    t = gp_Trsf()
    t.SetTranslation(gp_Vec(-(x0 + x1) / 2, -(y0 + y1) / 2, -(z0 + z1) / 2))
    return BRepBuilderAPI_Transform(shape, t, True).Shape()


def solids(shapes=12, seed=1):
    """The `shapes` distinct solids for a seed."""
    rng = random.Random(seed)
    return [_solid(i, rng) for i in range(shapes)]


def centre(index, copy, pitch=PITCH):
    """Where copy `copy` of shape `index` sits (its centre)."""
    return (pitch * (copy % COLUMNS), (pitch * 4 + ROW_GAP) * index + pitch * (copy // COLUMNS), 0.0)


def build(path, shapes=12, copies=20, seed=1):
    """Write the STEP file to `path` and return it. Same arguments, same bytes."""
    from OCP.TDocStd import TDocStd_Document
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.XCAFDoc import XCAFDoc_DocumentTool, XCAFDoc_ShapeTool
    from OCP.STEPCAFControl import STEPCAFControl_Writer
    from OCP.STEPControl import STEPControl_AsIs
    from OCP.TopLoc import TopLoc_Location
    from OCP.gp import gp_Trsf, gp_Vec
    from OCP.TDataStd import TDataStd_Name

    doc = TDocStd_Document(TCollection_ExtendedString("fixture"))
    st = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    top = st.NewShape()
    TDataStd_Name.Set_s(top, TCollection_ExtendedString("repeated_parts"))
    for i, solid in enumerate(solids(shapes, seed)):
        label = st.AddShape(solid, False)
        TDataStd_Name.Set_s(label, TCollection_ExtendedString(f"part{i:02d}"))
        for c in range(copies):
            t = gp_Trsf()
            t.SetTranslation(gp_Vec(*centre(i, c)))
            st.AddComponent(top, label, TopLoc_Location(t))
    st.UpdateAssemblies()
    writer = STEPCAFControl_Writer()
    writer.SetNameMode(True)
    if not writer.Transfer(doc, STEPControl_AsIs):
        raise RuntimeError("STEP transfer failed")
    path = str(path)
    if writer.Write(path) != 1:           # IFSelect_RetDone
        raise RuntimeError(f"could not write {path}")
    with open(path, "rb") as fh:
        data = fh.read()
    # the writer stamps the time into FILE_NAME; pin it so a seed gives the same bytes
    data = _TIMESTAMP.sub(rb"\1'2000-01-01T00:00:00'", data, count=1)
    # placement ids come from a counter that runs across builds in one process: number them from 1 here
    n = iter(range(1, 10 ** 9))
    # The writer wraps a line at 72 columns, so the id's width decides where; the whole statement is rewritten
    # on one line.
    data = _NAUO.sub(lambda m: m.group(1) + b"'%d'" % next(n) + m.group(2).replace(b"\n  ", b"") + b";", data)
    with open(path, "wb") as fh:
        fh.write(data)
    return path
