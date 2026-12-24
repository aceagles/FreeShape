"""FS-78: a photo stored sideways with an Exif orientation tag is sized and drawn upright.

The rule, the same on the server, the Browser client and the desktop: a canvas shows its picture the way a photo viewer
does, the Exif orientation (a JPEG's Exif APP1, a PNG's eXIf) applied, and its size is the picture's as shown. For
orientations 5 to 8 the stored width and height swap. The server reads the tag from the header and decodes nothing;
the desktop turns Qt's decoded picture itself (Qt ignores the tag); a browser's image element obeys it.

Every test makes its images in code and passes alone by node id."""
import base64
import math
import struct
import zlib

import numpy as np
import pytest

from freeshape import image_info as II
from freeshape.document import Document
from test_canvas_feature import add_canvas, jpeg, png
from test_serve_canvas import MM, srv  # noqa: F401  (srv is a fixture)

# an image stored 40 x 20: shown 40 x 20 for orientations 1 to 4 and 20 x 40 for 5 to 8
SHOWN = {o: (20, 40) if o >= 5 else (40, 20) for o in range(1, 9)}


def tiff(orientation, order=">", extra=()):
    """An Exif TIFF block whose IFD0 holds the orientation tag (after the tags in `extra`, (tag, type, value))."""
    tags = [*extra, (0x0112, 3, orientation)]
    out = (b"MM" if order == ">" else b"II") + struct.pack(order + "HIH", 42, 8, len(tags))
    for tag, typ, value in tags:
        out += struct.pack(order + "HHIH", tag, typ, 1, value) + b"\x00\x00"
    return out + b"\x00\x00\x00\x00"


def with_exif(data, block):
    """A JPEG with an Exif APP1 holding `block` spliced in after its SOI, as a camera writes it."""
    body = b"Exif\x00\x00" + block
    return data[:2] + b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body + data[2:]


def with_exif_chunk(data, block):
    """A PNG with an eXIf chunk holding `block` after its IHDR."""
    chunk = struct.pack(">I", len(block)) + b"eXIf" + block + struct.pack(">I", zlib.crc32(b"eXIf" + block))
    return data[:33] + chunk + data[33:]


# =========================================================================== the header

@pytest.mark.parametrize("orientation", range(1, 9))
@pytest.mark.parametrize("order", [">", "<"])
def test_a_jpegs_exif_orientation_is_read_and_the_size_is_as_shown(orientation, order):
    info = II.read_info(with_exif(jpeg(40, 20), tiff(orientation, order, extra=[(0x010F, 2, 0)])))
    assert (info.width, info.height, info.orientation) == (40, 20, orientation)     # stored as it is
    assert info.shown_pixels() == SHOWN[orientation]
    assert np.allclose(info.default_size_mm(), np.array(SHOWN[orientation]) * MM)


@pytest.mark.parametrize("orientation", range(1, 9))
def test_a_pngs_exif_chunk_is_read_the_same_way(orientation):
    info = II.read_info(with_exif_chunk(png(40, 20), tiff(orientation)))
    assert (info.width, info.height, info.orientation) == (40, 20, orientation)
    assert info.shown_pixels() == SHOWN[orientation]


def test_a_quarter_turn_swaps_the_resolutions_too():
    # 300 dpi across and 150 dpi down as stored: shown turned, the 20 stored rows (150 dpi) run across
    ppm = lambda dpi: int(round(dpi / 0.0254))      # noqa: E731
    data = png(40, 20)
    phys = b"pHYs" + struct.pack(">IIB", ppm(300), ppm(150), 1)
    data = data[:33] + struct.pack(">I", 9) + phys + struct.pack(">I", zlib.crc32(phys)) + data[33:]
    info = II.read_info(with_exif_chunk(data, tiff(6)))
    assert np.allclose(info.default_size_mm(), (20 * 25.4 / 150, 40 * 25.4 / 300), atol=1e-3)


@pytest.mark.parametrize("block", [
    b"", b"XX\x00*\x00\x00\x00\x08", tiff(6)[:12], tiff(9), tiff(0), tiff(6).replace(b"\x00\x03", b"\x00\x04", 1)])
def test_an_unreadable_or_odd_tag_counts_as_upright_and_never_refuses_the_image(block):
    info = II.read_info(with_exif(jpeg(40, 20), block))
    assert (info.orientation, info.shown_pixels()) == (1, (40, 20))


def test_a_file_with_no_tag_is_as_stored():
    assert II.read_info(jpeg(40, 20)).orientation == 1 and II.read_info(png(40, 20)).orientation == 1


# =========================================================================== the canvas

@pytest.mark.parametrize("orientation", range(1, 9))
def test_a_new_canvas_on_a_tagged_photo_is_the_shape_it_is_shown(orientation):
    doc = Document()
    f = add_canvas(doc, with_exif(jpeg(40, 20), tiff(orientation)), filename="ipad.jpg")
    assert not doc.errors, doc.errors
    c = doc.state.canvases[f["id"]]
    assert c["pixels"] == list(SHOWN[orientation])
    assert np.allclose((c["width"], c["height"]), np.array(SHOWN[orientation]) * MM)


@pytest.mark.parametrize("orientation", [6, 8])
def test_one_size_typed_follows_the_shown_aspect(orientation):
    doc = Document()
    f = add_canvas(doc, with_exif(jpeg(40, 20), tiff(orientation)), filename="ipad.jpg", width=100.0)
    c = doc.state.canvases[f["id"]]
    assert math.isclose(c["width"], 100.0) and math.isclose(c["height"], 200.0)


def test_a_canvas_saved_before_the_fix_keeps_its_size():
    # a Document saved before FS-78 stored the width and height the upload proposed then: the stored pixels' shape
    doc = Document()
    f = add_canvas(doc, with_exif(jpeg(40, 20), tiff(6)), filename="old.jpg", width=40 * MM, height=20 * MM)
    c = doc.state.canvases[f["id"]]
    assert not doc.errors and np.allclose((c["width"], c["height"]), (40 * MM, 20 * MM))
    assert c["pixels"] == [20, 40]


def test_the_upload_route_answers_the_shown_size(srv):  # noqa: F811
    up = srv.upload(with_exif(jpeg(40, 20), tiff(6)), name="ipad.jpg")
    assert up["pixels"] == [20, 40]
    assert np.allclose((up["width"], up["height"]), (20 * MM, 40 * MM))


# =========================================================================== the desktop's picture

def _shown(stored, orientation):
    """What a photo viewer shows for the stored pixel rows (top row first), by the Exif definitions: an oracle
    written with numpy, apart from the Qt transforms under test."""
    return {1: lambda a: a, 2: lambda a: a[:, ::-1], 3: lambda a: a[::-1, ::-1], 4: lambda a: a[::-1, :],
            5: lambda a: a.transpose(1, 0, 2), 6: lambda a: np.rot90(a, -1), 7: lambda a: a[::-1, ::-1].transpose(1, 0, 2),
            8: lambda a: np.rot90(a, 1)}[orientation](stored)


@pytest.fixture
def qt():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _pixels(img):
    from PySide6.QtGui import QImage
    img = img.convertToFormat(QImage.Format_RGB888)
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    return np.frombuffer(bytes(img.constBits()), np.uint8).reshape(h, bpl)[:, :w * 3].reshape(h, w, 3)


@pytest.mark.parametrize("orientation", range(1, 9))
def test_the_desktop_draws_the_picture_upright(orientation, qt):
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QImage
    from freeshape.ui import canvas_image
    stored = np.zeros((3, 5, 3), np.uint8)              # 5 x 3, every pixel its own colour (lossless PNG)
    stored[..., 0] = np.arange(15).reshape(3, 5) * 16
    stored[..., 1] = 255 - stored[..., 0]
    img = QImage(stored.tobytes(), 5, 3, 15, QImage.Format_RGB888).copy()
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    assert img.save(buf, "PNG")
    data = with_exif_chunk(bytes(buf.data()), tiff(orientation))
    out = canvas_image.decode(data)
    assert np.array_equal(_pixels(out), _shown(stored, orientation))
    assert (out.width(), out.height()) == II.read_info(data).shown_pixels()


def test_the_desktop_turns_a_jpeg_by_its_app1_too(qt):
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QImage
    from freeshape.ui import canvas_image
    img = QImage(40, 20, QImage.Format_RGB32)
    img.fill(0xffcc3333)
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    assert img.save(buf, "JPG")
    out = canvas_image.decode(with_exif(bytes(buf.data()), tiff(6)))
    assert (out.width(), out.height()) == (20, 40)
    assert canvas_image.decode(b"not an image") is None


def test_the_window_decodes_a_dialogs_picture_upright(qt):
    """mainwindow's two decode sites go through canvas_image.decode (the dialog's inline picture shown here)."""
    from types import SimpleNamespace
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QImage
    from freeshape.ui.mainwindow import MainWindow
    img = QImage(40, 20, QImage.Format_RGB32)
    img.fill(0xff3333cc)
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    data = with_exif_chunk(bytes(buf.data()), tiff(8))
    fake = SimpleNamespace(dialog=SimpleNamespace(ftype="canvas", feature={"id": "F1", "params": {
        "data": base64.b64encode(data).decode()}}))
    key, out = MainWindow._dialog_canvas_image(fake, "F1")
    assert key and (out.width(), out.height()) == (20, 40)
