"""FS-78: an extrude keeps its sketch region when lines drawn later cut that region up.

A region is named from the pieces of the curves round its outside, so a line across it, or one that only
meets one of those curves, leaves no region of the stored name. The extrude then failed, though the area it
used was all still there ("Modifying the sketch broke this extrude but the circle that it used still exists.
There are just extra lines there"). `resolve_regions(split=True)` now gives the regions that tile the old
one; a region whose outline is really gone still fails, in words a person can read."""
import copy
import math

import pytest

from conftest import add, only_part, region_refs, sketch_feature
from freeshape import features as F
from freeshape import kernel as K
from freeshape.document import Document
from freeshape.sketch import Sketch

R, DEPTH = 10.0, 5.0
DISC = math.pi * R * R


def edit_sketch(doc, sid, change):
    """Rebuild the model with sketch `sid` changed by change(sketch)."""
    f = copy.deepcopy(doc.feature(sid))
    s = Sketch.from_dict(f["params"]["sketch"])
    change(s)
    f["params"]["sketch"] = s.to_dict()
    doc.replace_feature(f)


def line(s, a, b):
    """A line between two (x, y); a point at the origin is the sketch's own origin point."""
    pt = lambda q: "origin" if tuple(q) == (0, 0) else s.add_point(*q)
    return s.add_line(pt(a), pt(b))


def polar(r, deg):
    return (r * math.cos(math.radians(deg)), r * math.sin(math.radians(deg)))


def disc_doc(extra=None, pick=None, op="new", **params):
    """A circle of radius R at the origin (and what `extra` draws), extruded: (doc, sketch id, extrude)."""
    doc = Document()

    def build(s):
        s.add_circle("origin", R)
        if extra:
            extra(s)
    sid = sketch_feature(doc, build)
    ex = add(doc, "extrude", regions=region_refs(doc, sid, pick), depth=DEPTH, op=op, **params)
    return doc, sid, ex


def volume(doc):
    return K.volume(only_part(doc).shape)


def assert_same_extrude(doc, ex, area=DISC):
    assert not doc.errors, doc.errors
    assert volume(doc) == pytest.approx(area * DEPTH, rel=1e-6)
    assert ex["id"] not in doc.state.recovered           # an exact tiling, not a guess


# --------------------------------------------------------------------------- (a) lines cut the region into pieces

@pytest.mark.parametrize("cut, pieces", [
    (lambda s: line(s, (-R, 0), (R, 0)), 2),                                    # a chord, end to end
    (lambda s: line(s, (-15, 0), (15, 0)), 2),                                  # a line right across, overshooting
    (lambda s: [line(s, (0, 0), polar(R, a)) for a in (0, 120, 240)], 3),       # three radii from the centre
    (lambda s: [line(s, polar(15, a), polar(15, a + 180)) for a in (0, 45, 90, 135)], 8),
], ids=["chord", "line-across", "radii", "star"])
def test_region_cut_into_pieces_is_extruded_whole(cut, pieces):
    doc, sid, ex = disc_doc()
    name = ex["params"]["regions"][0]["name"]
    edit_sketch(doc, sid, cut)
    sr = doc.state.sketches[sid]
    assert len(sr.regions) == pieces and name not in sr.region_names      # the picked region has no name now
    assert_same_extrude(doc, ex)
    faces = F.resolve_regions(doc.state, ex["params"]["regions"], split=True)
    assert len(faces) == pieces


def test_wheel_spokes_patterned_over_two_picked_sectors():
    """The report: a wheel face with two concentric circles and two spokes 20 degrees apart (one drawn twice);
    the hub's two sectors are extruded; a circular pattern then adds copies of the spokes, each ending at its
    own point at the centre, and one pair that meets off centre."""
    hub = math.pi * 7.5 ** 2

    def wheel(s):
        s.add_circle("origin", 15.0)
        s.add_circle("origin", 7.5)
        top = s.add_point(0, 15)
        s.add_line("origin", top)
        s.add_line(top, "origin")                        # the same spoke again
        s.add_line(s.add_point(*polar(15, 70)), "origin")

    doc = Document()
    sid = sketch_feature(doc, wheel)
    refs = region_refs(doc, sid, lambda i: i["area"] < hub + 1 and abs(math.hypot(i["c"][0], i["c"][1])) < 7.5)
    assert sorted(round(r["area"], 3) for r in refs) == [round(hub * 20 / 360, 3), round(hub * 340 / 360, 3)]
    ex = add(doc, "extrude", regions=refs, depth=DEPTH, op="new")

    def pattern(s):
        for k in range(1, 5):
            centre = s.add_point(0, 0)                   # plain copies: not the origin point itself
            s.add_line(s.add_point(*polar(15, 90 + 60 * k)), centre)
            s.add_line(s.add_point(*polar(15, 70 + 60 * k)), centre)
        off = s.add_point(3.66, -1.98)
        s.add_line(s.add_point(16.65, 5.52), off)
        s.add_line(s.add_point(14.77, 2.60), off)
    edit_sketch(doc, sid, pattern)
    sr = doc.state.sketches[sid]
    big = max(refs, key=lambda r: r["area"])
    assert big["name"] not in sr.region_names and len(sr.regions) > 12
    assert_same_extrude(doc, ex, hub)


def test_both_halves_cut_again_are_extruded_whole():
    """Two regions bounded by the same curves (the halves a chord makes), both picked: together they are found."""
    doc, sid, ex = disc_doc(extra=lambda s: line(s, (-R, 0), (R, 0)))
    assert len(ex["params"]["regions"]) == 2
    edit_sketch(doc, sid, lambda s: line(s, (0, -R), (0, R)))
    assert len(doc.state.sketches[sid].regions) == 4
    assert_same_extrude(doc, ex)
    assert len(F.resolve_regions(doc.state, ex["params"]["regions"], split=True)) == 4


def test_one_half_cut_again_is_not_guessed_at():
    """One of two regions the same curves bound: the name of a curve's piece changes with the other curves of
    the sketch, so nothing says which half was picked. The extrude fails; it does not take the wrong half."""
    doc, sid, ex = disc_doc(extra=lambda s: line(s, (-R, 0), (R, 0)), pick=lambda i: i["c"][1] > 0)
    assert volume(doc) == pytest.approx(DISC / 2 * DEPTH, rel=1e-6)
    edit_sketch(doc, sid, lambda s: line(s, (0, -R), (0, R)))
    assert_lost(doc, ex)


def test_a_piece_reached_by_two_references_is_used_once():
    doc, sid, ex = disc_doc()
    edit_sketch(doc, sid, lambda s: line(s, (-R, 0), (R, 0)))
    half = region_refs(doc, sid, lambda i: i["c"][1] > 0)
    f = copy.deepcopy(ex)
    f["params"]["regions"] = ex["params"]["regions"] + half          # the whole disc (now two halves) and one half
    doc.replace_feature(f)
    assert len(F.resolve_regions(doc.state, f["params"]["regions"], split=True)) == 2
    assert_same_extrude(doc, f)


def test_split_region_follows_a_later_dimension_change():
    doc = Document()

    def build(s):
        s.add_constraint("radius", s.add_circle("origin", R), value=R)
    sid = sketch_feature(doc, build)
    ex = add(doc, "extrude", regions=region_refs(doc, sid), depth=DEPTH, op="new")
    edit_sketch(doc, sid, lambda s: line(s, (-30, 0), (30, 0)))
    assert_same_extrude(doc, ex)

    def grow(s):
        next(c for c in s.constraints if c["type"] == "radius")["value"] = 12.0
        s.solve()
    edit_sketch(doc, sid, grow)
    assert_same_extrude(doc, ex, math.pi * 144)


# --------------------------------------------------------------------------- (b) a line that touches or lies outside

@pytest.mark.parametrize("cut", [
    lambda s: line(s, (20, 0), (30, 5)),               # apart from the circle
    lambda s: line(s, (R, 0), (30, 5)),                # outside, ending on the circle
    lambda s: line(s, (R, -8), (R, 8)),                # tangent to it
], ids=["apart", "ends-on-circle", "tangent"])
def test_line_outside_the_region_leaves_the_extrude_alone(cut):
    doc, sid, ex = disc_doc()
    edit_sketch(doc, sid, cut)
    assert len(doc.state.sketches[sid].regions) == 1
    assert_same_extrude(doc, ex)


# --------------------------------------------------------------------------- (c) the outline's curves are cut

@pytest.mark.parametrize("cut", [
    lambda s: line(s, (15, 0), (5, 0)),                # from outside to a loose end inside
    lambda s: line(s, (R, 0), (5, 0)),                 # from the circle to a loose end inside
    lambda s: line(s, (-3, 0), (3, 0)),                # loose inside, touching nothing
], ids=["crosses-in", "from-circle-in", "loose-inside"])
def test_outline_curve_cut_without_splitting_the_region(cut):
    doc, sid, ex = disc_doc()
    edit_sketch(doc, sid, cut)
    assert len(doc.state.sketches[sid].regions) == 1
    assert_same_extrude(doc, ex)


def test_rectangle_whose_sides_are_cut_by_a_crossing_line():
    """Lines as the outline: each side the new line crosses is cut in two, and the region in two."""
    doc = Document()

    def rect(s):
        p = [s.add_point(x, y) for x, y in ((0, 0.5), (40, 0.5), (40, 20), (0, 20))]
        for a, b in zip(p, p[1:] + p[:1]):
            s.add_line(a, b)
    sid = sketch_feature(doc, rect)
    ex = add(doc, "extrude", regions=region_refs(doc, sid), depth=DEPTH, op="new")
    edit_sketch(doc, sid, lambda s: line(s, (10, -5), (25, 30)))
    assert len(doc.state.sketches[sid].regions) == 2
    assert_same_extrude(doc, ex, 40 * 19.5)


def _corner_line_case(with_outer, twice=False):
    """A 40 x 19.5 rectangle extruded, then a line drawn across one corner, between two ADJACENT sides: it cuts
    off a 9.5 x 9.5 triangle. `with_outer` False drops `outer` from the region reference first, which is how
    every reference saved before the upstream v3.4 merge looks."""
    doc = Document()

    def rect(s):
        p = [s.add_point(x, y) for x, y in ((0, 0.5), (40, 0.5), (40, 20), (0, 20))]
        for a, b in zip(p, p[1:] + p[:1]):
            s.add_line(a, b)
    sid = sketch_feature(doc, rect)
    refs = region_refs(doc, sid)
    assert all("outer" in r and r.get("name") for r in refs)
    if not with_outer:
        refs = [{k: v for k, v in r.items() if k not in ("outer", "twins", "twin")} for r in refs]
    if twice:
        refs = refs + [dict(r) for r in refs]
    ex = add(doc, "extrude", regions=refs, depth=DEPTH, op="new")
    edit_sketch(doc, sid, lambda s: line(s, (30.5, 0.5), (40, 10)))
    assert len(doc.state.sketches[sid].regions) == 2 and not doc.errors, doc.errors
    return doc, ex


# The two tests below pin a behaviour that is OPEN FOR THE OWNER (merge-notes-v3.4/RULINGS.md, card 16 "Sketch
# region cut by a later line", 2026-12-24): they say what the merge does today, not what was decided. A line between
# two adjacent sides leaves one region whose outline still runs along all four old sides. Card 2's outline match
# takes that region (the corner is cut off, as upstream's notch); the fork's tiling would keep the corner (FS-78:
# "there are just extra lines there"). features.resolve_regions uses the tiling only where the two cover the same
# area (`_same_area`), so a reference that carries `outer` loses the corner. A line between OPPOSITE sides keeps
# the whole area either way (test_rectangle_whose_sides_are_cut_by_a_crossing_line).

def test_corner_line_cuts_the_extrude_for_a_reference_with_outer():
    doc, ex = _corner_line_case(with_outer=True)
    assert volume(doc) == pytest.approx((40 * 19.5 - 9.5 * 9.5 / 2) * DEPTH, rel=1e-6)       # 734.875 mm2
    assert ex["id"] in doc.state.recovered


def test_corner_line_case_is_the_same_when_the_region_is_listed_twice():
    """One region listed twice in a feature is not two regions the same curves bound: the twins rule (which uses
    the tiling) must not fire."""
    doc, ex = _corner_line_case(with_outer=True, twice=True)
    assert volume(doc) == pytest.approx((40 * 19.5 - 9.5 * 9.5 / 2) * DEPTH, rel=1e-6)
    assert ex["id"] in doc.state.recovered


def test_corner_line_keeps_the_extrude_for_a_reference_without_outer():
    doc, ex = _corner_line_case(with_outer=False)
    assert_same_extrude(doc, ex, 40 * 19.5)                                                  # 780 mm2, not recovered


# --------------------------------------------------------------------------- a region that is really gone

def assert_lost(doc, ex):
    err = doc.errors.get(ex["id"])
    assert err, "the extrude should have failed"
    first, _, rest = err.partition("\n")
    assert first == ("The sketch region this feature uses is gone: the sketch changed and its outline is no "
                     "longer there. Edit this feature and pick the region again.")
    assert "SKT" not in first and ";" not in first          # no reference grammar in what a person reads
    assert rest == "Element: " + ex["params"]["regions"][0]["name"]


def test_deleted_outline_curve_still_fails_in_plain_words():
    doc, sid, ex = disc_doc(extra=lambda s: line(s, (20, 0), (30, 5)))

    def drop_circle(s):
        cid = next(k for k, e in s.entities.items() if e["type"] == "circle")
        del s.entities[cid]
    edit_sketch(doc, sid, drop_circle)
    assert_lost(doc, ex)


def test_outline_replaced_by_another_curve_fails():
    doc, sid, ex = disc_doc()

    def swap(s):
        s.entities.clear()
        s.add_circle("origin", R)                        # a new circle in the same place: another curve
        line(s, (-R, 0), (R, 0))
    edit_sketch(doc, sid, swap)
    assert_lost(doc, ex)


def test_outline_that_no_longer_closes_fails():
    doc = Document()
    ids = []

    def rect(s):
        p = [s.add_point(x, y) for x, y in ((0, 0.5), (40, 0.5), (40, 20), (0, 20))]
        ids.extend(s.add_line(a, b) for a, b in zip(p, p[1:] + p[:1]))
    sid = sketch_feature(doc, rect)
    ex = add(doc, "extrude", regions=region_refs(doc, sid), depth=DEPTH, op="new")

    def open_up(s):
        s.entities[ids[0]]["p2"] = s.add_point(30.0, 0.5)        # the first side now stops short of the corner
        line(s, (100, 100), (110, 100))
    edit_sketch(doc, sid, open_up)
    assert_lost(doc, ex)


def test_region_with_a_hole_is_not_guessed_at():
    """The ring between two circles is named from the outer circle alone. Once spokes join the inner circle to
    it, nothing in the reference says the middle was a hole, so the extrude fails and is not filled in."""
    doc, sid, ex = disc_doc(extra=lambda s: s.add_circle("origin", 4.0), pick=lambda i: i["area"] > 100)
    assert ex["params"]["regions"][0]["loops"] == 2
    edit_sketch(doc, sid, lambda s: line(s, (-R, 0), (R, 0)))
    assert_lost(doc, ex)


def test_thin_extrude_does_not_take_the_pieces():
    """A thin extrude walls each region's outline: the pieces would add walls along the new line."""
    doc, sid, ex = disc_doc(creation="thin", thickness1=1.0)
    edit_sketch(doc, sid, lambda s: line(s, (-R, 0), (R, 0)))
    assert_lost(doc, ex)


def test_strict_callers_keep_the_one_name_rule():
    doc, sid, ex = disc_doc()
    edit_sketch(doc, sid, lambda s: line(s, (-R, 0), (R, 0)))
    with pytest.raises(K.KernelError) as e:
        F.resolve_regions(doc.state, ex["params"]["regions"])
    assert e.value.element_name == ex["params"]["regions"][0]["name"]
    assert str(e.value).startswith("The sketch region this feature uses is gone")
