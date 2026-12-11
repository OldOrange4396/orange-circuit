"""Drawing objects on the harness canvas, using the schematic graphics items."""

from PySide6.QtCore import QCoreApplication, QPointF, QRectF, Signal
from PySide6.QtGui import QTransform
from PySide6.QtWidgets import QGraphicsScene, QGraphicsSceneMouseEvent

from .canvas import DrawingGraphics, GRID, ImageItem, ShapeItem


SHAPE_MODES = ("rect", "ellipse", "arrow")


class HarnessGraphics(QGraphicsScene, DrawingGraphics):
    committed = Signal()

    def __init__(self, canvas, db):
        super().__init__(canvas)
        self.canvas = canvas
        self.db = db
        self.default_shape_color = "#212121"
        self.default_wire = {}
        self.dirty = False
        self.changed.connect(canvas.update)

    @property
    def export_mode(self):
        return self.canvas.export_mode

    def shape_ink(self, color):
        return self.canvas._drawing_ink(color)

    @staticmethod
    def _snap(pos):
        return QPointF(round(pos.x() / GRID) * GRID, round(pos.y() / GRID) * GRID)

    def mark_dirty(self):
        self.dirty = True

    def commit(self):
        if self.dirty:
            self.dirty = False
            self.committed.emit()

    def load(self, elements):
        self.clear()
        for element in elements:
            element = dict(element)
            if element.get("type") == "image":
                pixmap = self._pixmap_for_asset(element.get("asset_id"))
                if pixmap is not None:
                    self.addItem(ImageItem(element, pixmap, self))
            else:
                self.addItem(ShapeItem(element, self))
        self.dirty = False

    def elements(self):
        return [dict(item.element) for item in reversed(self.items())]

    def object_at(self, pos):
        return self.itemAt(pos, QTransform())

    def mouse_from_canvas(self, kind, event):
        scene_event = QGraphicsSceneMouseEvent(kind)
        scene_event.setScenePos(event.position())
        scene_event.setScreenPos(event.globalPosition().toPoint())
        scene_event.setButton(event.button())
        scene_event.setButtons(event.buttons())
        scene_event.setModifiers(event.modifiers())
        QCoreApplication.sendEvent(self, scene_event)

    def draw(self, painter, rect):
        if self.items():
            area = QRectF(rect)
            self.render(painter, area, area)
