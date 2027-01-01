"""STL export options: resolution, ASCII or binary (I1.3)."""
import os
import struct
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import pytest  # noqa: E402

from freeshape import kernel as K  # noqa: E402


def _filleted_cylinder():
    cyl = K.cylinder((0, 0, 0), (0, 0, 1), 10, 20)
    return K.fillet(cyl, K.edges(cyl), 2)


def _tris(path):
    return struct.unpack("<I", open(path, "rb").read()[80:84])[0]


def test_coarse_has_fewer_triangles_than_fine(tmp_path):
    coarse, fine = str(tmp_path / "c.stl"), str(tmp_path / "f.stl")
    K.export_stl([_filleted_cylinder()], coarse, defl=0.2, angle=28.6)      # degrees (upstream v3.4 ruling 6)
    K.export_stl([_filleted_cylinder()], fine, defl=0.05, angle=17.2)
    assert 0 < _tris(coarse) < _tris(fine)


def test_the_angle_is_in_degrees_not_radians(tmp_path):
    """A plain cylinder with a deviation loose enough that the angle alone sets the facets: 30 degrees is about 12
    sides to the circle, 10 degrees about 36. (Read as radians, 30 would be no limit at all.)"""
    cyl = K.cylinder((0, 0, 0), (0, 0, 1), 10, 20)
    wide, narrow = str(tmp_path / "w.stl"), str(tmp_path / "n.stl")
    K.export_stl([cyl], wide, defl=1.0, angle=30)
    K.export_stl([cyl], narrow, defl=1.0, angle=10)
    assert 0 < _tris(wide) < 150 and _tris(narrow) > 2 * _tris(wide)


def test_ascii_and_binary(tmp_path):
    a, b = str(tmp_path / "a.stl"), str(tmp_path / "b.stl")
    K.export_stl([_filleted_cylinder()], a, ascii=True)
    K.export_stl([_filleted_cylinder()], b)
    assert open(a, "rb").read(5) == b"solid"
    data = open(b, "rb").read()
    assert len(data) == 84 + 50 * _tris(b)


def test_default_equals_explicit_medium(tmp_path):
    """With no options the kernel writes upstream's Medium (0.05 mm, 17 degrees): the fork's old default, 0.05 mm
    and 0.3 rad, to within a fifth of a degree."""
    d, f = str(tmp_path / "d.stl"), str(tmp_path / "f.stl")
    K.export_stl([_filleted_cylinder()], d)
    K.export_stl([_filleted_cylinder()], f, *K.STL_RESOLUTIONS["medium"], ascii=False)
    assert _tris(d) == _tris(f)


def test_document_export_passes_options(tmp_path):
    from test_ux_core import _studio
    doc = _studio(1)
    coarse = str(tmp_path / "c.stl")
    fine = str(tmp_path / "f.stl")
    ascii_ = str(tmp_path / "a.stl")
    doc.export(fine)
    doc.export(coarse, options={"defl": 0.2, "angle": 28.6})
    doc.export(ascii_, options={"ascii": True})
    assert _tris(coarse) == _tris(fine)          # a box has the same mesh at any resolution
    assert open(ascii_, "rb").read(5) == b"solid"
    assert open(fine, "rb").read(5) != b"solid" or len(open(fine, "rb").read()) == 84 + 50 * _tris(fine)


def test_assembly_export_passes_options(tmp_path, monkeypatch):
    from freeshape.assembly import AssemblyDoc
    seen = {}
    monkeypatch.setattr(K, "export_stl", lambda shapes, path, **kw: seen.update(kw))
    a = AssemblyDoc.__new__(AssemblyDoc)
    a.instances = [{"id": "i1"}]
    a.parts = {"i1": object()}
    a.world_shape = lambda iid: "shape"
    a.export("x.stl", options={"defl": 0.2, "angle": 28.6, "ascii": True})
    assert seen == {"defl": 0.2, "angle": 28.6, "ascii": True}
    seen.clear()
    a.export("x.stl")
    assert seen == {}
    a.export("x.stl", stl=K.STL_RESOLUTIONS["fine"])           # upstream's (deviation mm, angle degrees)
    assert seen == {"defl": 0.01, "angle": 6.0}
    seen.clear()
    a.export("x.stl", options={"defl": 0.2, "angle": 28.6}, stl=K.STL_RESOLUTIONS["fine"])     # the options win
    assert seen == {"defl": 0.2, "angle": 28.6}


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_dialog_values(qapp):
    from freeshape.ui.export_dialog import StlOptionsDialog
    d = StlOptionsDialog()
    assert d.options() == {"defl": 0.05, "angle": 17.2, "ascii": False}
    for name, (dv, av) in {"Coarse": (0.2, 28.6), "Medium": (0.1, 22.9), "Fine": (0.05, 17.2)}.items():
        assert d.set_preset(name) and d.preset() == name
        assert d.options() == {"defl": dv, "angle": av, "ascii": False}
    assert d.set_preset("Custom")
    d.defl_edit.setText("0.7")
    d.angle_edit.setText("9")
    d.format.setCurrentText("ASCII")
    assert d.options() == {"defl": 0.7, "angle": 9.0, "ascii": True}
    d.angle_edit.setText("0.3")                 # radians typed by habit: held to the least angle, not meshed at 0.3°
    d.defl_edit.setText("500")
    assert d.options() == {"defl": 10.0, "angle": 0.5, "ascii": True}


def test_dialog_lists_the_presets_in_plain_words(qapp):
    """Upstream's labels (v3.4), on the fork's dialog."""
    from freeshape.ui.export_dialog import StlOptionsDialog
    d = StlOptionsDialog()
    assert [d.resolution.itemText(i) for i in range(d.resolution.count())] == [
        "Coarse — small files, visible facets", "Medium — fine for most 3D printing",
        "Fine — smooth curves, bigger files", "Custom"]
    assert [d.resolution.itemData(i) for i in range(d.resolution.count())] == ["coarse", "medium", "fine", "custom"]


def test_dialog_reads_an_angle_stored_in_radians_as_degrees(qapp, tmp_path):
    """Before v3.4 the dialog saved the angle in radians; a settings file from then still gives the same mesh."""
    from PySide6.QtCore import QSettings
    from freeshape.ui.export_dialog import StlOptionsDialog, stored_angle_degrees
    s = QSettings(str(tmp_path / "old.ini"), QSettings.IniFormat)
    s.setValue("export_stl/resolution", "Custom")
    s.setValue("export_stl/defl", "0.07")
    s.setValue("export_stl/angle", "0.25")
    d = StlOptionsDialog(settings=s)
    assert d.options() == {"defl": 0.07, "angle": pytest.approx(14.3239, abs=1e-3), "ascii": False}
    d.angle_edit.setText("1.2")                 # 1.2 degrees, typed now: kept as degrees when read back
    d._accept()
    assert StlOptionsDialog(settings=s).options()["angle"] == 1.2
    assert stored_angle_degrees("0.3") == pytest.approx(17.1887, abs=1e-3) and stored_angle_degrees("17.2") == 17.2
    assert stored_angle_degrees("1.2", "deg") == 1.2


def test_dialog_remembers_last_choice(qapp, tmp_path):
    from PySide6.QtCore import QSettings
    from freeshape.ui.export_dialog import StlOptionsDialog
    s = QSettings(str(tmp_path / "x.ini"), QSettings.IniFormat)
    d = StlOptionsDialog(settings=s)
    d.set_preset("Coarse")
    d.format.setCurrentText("ASCII")
    d._accept()
    d2 = StlOptionsDialog(settings=s)
    assert d2.preset() == "Coarse" and d2.options() == {"defl": 0.2, "angle": 28.6, "ascii": True}
