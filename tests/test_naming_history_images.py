"""F42: naming reads an operation's history without turning empty OCCT lists into Python lists (that conversion
is slow in the binding even for an empty list, and most elements have no image)."""
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.BRepTools import BRepTools_History

from freeshape import kernel as K
from freeshape import naming as N


def _faces():
    return K.faces(BRepPrimAPI_MakeBox(1.0, 2.0, 3.0).Shape())


def test_images_are_what_the_history_holds_for_modified_generated_removed_and_unknown():
    f = _faces()
    h = BRepTools_History()
    h.AddModified(f[0], f[1])
    h.AddModified(f[0], f[2])
    h.AddGenerated(f[0], f[3])
    h.Remove(f[4])
    modified = N._images(h, f[0], False)
    assert len(modified) == 2 and modified[0].IsSame(f[1]) and modified[1].IsSame(f[2])
    generated = N._images(h, f[0], True)
    assert len(generated) == 1 and generated[0].IsSame(f[3])
    assert N._images(h, f[4], False) == [] and N._images(h, f[4], True) == []      # removed
    assert N._images(h, f[5], False) == [] and N._images(h, f[5], True) == []      # the history knows nothing of it


class _Never:
    """An OCCT-list stand-in that says it is empty and must then not be walked."""

    def IsEmpty(self):
        return True

    def __iter__(self):
        raise AssertionError("an empty list was iterated")


class _History:
    def __init__(self, answer):
        self.answer = answer

    def IsRemoved(self, sub):
        return False

    def Modified(self, sub):
        return self.answer

    Generated = Modified


def test_an_empty_answer_is_not_iterated_and_a_failing_history_reads_as_nothing():
    assert N._images(_History(_Never()), object(), False) == []
    assert N._images(_History(_Never()), object(), True) == []
    assert N._images(_History(None), object(), False) == []      # no IsEmpty: degraded names, never an error
