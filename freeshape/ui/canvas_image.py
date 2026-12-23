"""The picture of a Canvas as the desktop draws it (FS-78): decoded by Qt and turned upright by its Exif orientation.

Qt's decoder ignores the orientation tag (QImageReader.autoTransform is off by default, and its PNG reader never
reads eXIf), while the server sizes a canvas as the picture is shown (freeshape/image_info.py) and a browser draws it
upright. So the tag is read here from the header, by image_info, and the decoded picture is turned to match: the
same rule for both formats on all three sides.
"""
from __future__ import annotations

from PySide6.QtGui import QImage, QTransform

from .. import image_info as II

# Exif orientation -> (mirror left to right first, then degrees clockwise): the picture as shown from the one stored
_UPRIGHT = {1: (False, 0), 2: (True, 0), 3: (False, 180), 4: (True, 180),
            5: (True, 270), 6: (False, 90), 7: (True, 90), 8: (False, 270)}


def upright(img: QImage, orientation: int) -> QImage:
    """`img` as stored, turned the way Exif `orientation` (1 to 8) says it is shown."""
    mirror, turn = _UPRIGHT.get(orientation, (False, 0))
    if mirror:
        img = img.transformed(QTransform.fromScale(-1, 1))
    if turn:
        img = img.transformed(QTransform().rotate(turn))       # y points down: a positive angle turns clockwise
    return img


def decode(raw) -> QImage | None:
    """The QImage of a canvas image's bytes, upright; None when Qt cannot decode it."""
    img = QImage.fromData(raw)
    if img.isNull():
        return None
    try:
        orientation = II.read_info(raw).orientation
    except II.ImageError:
        orientation = 1
    return upright(img, orientation)
