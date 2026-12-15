"""Export the live QGIS map canvas as a compact A4 PDF report."""

from __future__ import annotations

import datetime

from qgis.PyQt.QtCore import QMarginsF, QPointF, QRect, QSize, Qt
from qgis.PyQt.QtGui import (
    QColor,
    QFont,
    QPageLayout,
    QPageSize,
    QPainter,
    QPdfWriter,
    QPen,
    QPolygonF,
    QLinearGradient,
)
from qgis.PyQt.QtWidgets import QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

try:
    from .styles import SECONDARY_BUTTON_STYLE
    from ..core.path_manager import PathManager
    from ..core.reporting import resolve_report_path
except (ImportError, ValueError):
    from gui.styles import SECONDARY_BUTTON_STYLE
    from core.path_manager import PathManager
    from core.reporting import resolve_report_path


import math
import os
import tempfile
import uuid
from qgis.PyQt.QtWidgets import (QListWidget, QPlainTextEdit, QHBoxLayout, QFileDialog,
                                 QAbstractItemView, QListWidgetItem, QCheckBox)
from qgis.PyQt.QtGui import QImage, QPixmap, QIcon
from qgis.core import (QgsMapSettings, QgsMapRendererParallelJob, QgsCoordinateTransform,
                       QgsCoordinateReferenceSystem, QgsProject, QgsDistanceArea, QgsPointXY)


class ReportingWidget(QWidget):
    """Capture independent map snapshots and assemble a landscape map book."""

    def __init__(self, iface, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.folder = tempfile.TemporaryDirectory()
        self.logo = QImage()
        layout = QVBoxLayout(self)
        hint = QLabel("Arrange the map and finish drawings first. Add each view as a page. "
                      "Drag pages to reorder. Select a page to edit its text.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.pages = QListWidget()
        self.pages.setDragDropMode(QAbstractItemView.InternalMove)
        self.pages.setIconSize(QSize(90,56))
        self.pages.setFixedHeight(155)
        self.pages.currentItemChanged.connect(self.load_text)
        layout.addWidget(self.pages)
        self.title_edit = QLineEdit("Thermal analysis")
        self.subtitle = QLineEdit()
        self.footer = QPlainTextEdit()
        self.footer.setFixedHeight(86)
        for widget, hint in zip(self.fields(), ["Page title","Subtitle, site or date","Observations or source notes"]):
            widget.setPlaceholderText(hint)
            widget.textChanged.connect(self.edit_text)
            layout.addWidget(widget)
        self.title_edit.setMaxLength(95)
        self.subtitle.setMaxLength(150)
        def buttons(*pairs):
            row = QHBoxLayout()
            for title,fn in pairs:
                btn = QPushButton(title)
                btn.setStyleSheet(SECONDARY_BUTTON_STYLE)
                btn.clicked.connect(fn)
                row.addWidget(btn)
            layout.addLayout(row)
        buttons(("Add view",self.add_view),("Update map",self.update_map),("Remove",self.remove))
        buttons(("Choose logo",self.choose_logo),("Clear logo",self.clear_logo))
        self.coordinates = QCheckBox("WGS 84 edges, north arrow and scale")
        self.coordinates.setChecked(True)
        layout.addWidget(self.coordinates)
        self.palette = QCheckBox("Colour scale for the top continuous ramp")
        self.palette.setChecked(True)
        layout.addWidget(self.palette)
        self.export_button = QPushButton("Export PDF")
        self.export_button.clicked.connect(self.export_current_canvas)
        layout.addWidget(self.export_button)
        self.status = QLabel("A4 landscape · 300 dpi. Empty list exports the live map.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addStretch()

    def fields(self):
        return self.title_edit,self.subtitle,self.footer

    def set_enabled(self, enabled):
        self.setEnabled(enabled)

    def choose_logo(self):
        path,_ = QFileDialog.getOpenFileName(self,"Report logo","","Logo (*.png *.jpg *.jpeg *.bmp)")
        if path:
            self.logo = QImage(path)
            self.status.setText("Unreadable image" if self.logo.isNull() else "Logo · "+os.path.basename(path))

    def clear_logo(self):
        self.logo = QImage()
        self.status.setText("Logo removed")

    def load_text(self,item,*args):
        if item:
            for w,value in zip(self.fields(),item.data(Qt.UserRole)["text"]):
                w.blockSignals(True)
                if w is self.footer:
                    w.setPlainText(value)
                else:
                    w.setText(value)
                w.blockSignals(False)

    def text_values(self):
        return [self.title_edit.text(),self.subtitle.text(),self.footer.toPlainText()]

    def edit_text(self,*args):
        item = self.pages.currentItem()
        if item:
            data = item.data(Qt.UserRole)
            data["text"] = self.text_values()
            item.setData(Qt.UserRole,data)
            item.setText(data["text"][0] or "Untitled")

    def remove(self):
        if self.pages.currentItem():
            item = self.pages.takeItem(self.pages.currentRow())
            os.unlink(item.data(Qt.UserRole)["path"])

    def update_map(self):
        self.capture(self.pages.currentItem())

    def add_view(self):
        self.capture(None)

    def capture(self,item):
        try:
            data = self.snapshot()
            if item is None:
                item = QListWidgetItem()
                item.setData(Qt.UserRole,data)
                self.pages.addItem(item)
            else:
                os.unlink(item.data(Qt.UserRole)["path"])
                item.setData(Qt.UserRole,data)
            item.setText(data["text"][0] or "Untitled")
            item.setIcon(QIcon(QPixmap(data["path"]).scaled(160,100,Qt.KeepAspectRatio,Qt.SmoothTransformation)))
            self.pages.setCurrentItem(item)
            self.status.setText("Captured map · {} pages. Update map after moving drawings.".format(self.pages.count()))
        except Exception as exc:
            self.status.setText(str(exc))

    def snapshot(self):
        canvas = self.iface.mapCanvas()
        ms = QgsMapSettings(canvas.mapSettings())
        size = ms.outputSize()
        if size.isEmpty() or not ms.layers():
            raise ValueError("Load and frame a map first.")
        out = size.scaled(2900,1500,Qt.KeepAspectRatio)
        ms.setOutputDpi(ms.outputDpi()*out.width()/size.width())
        ms.setOutputSize(out)
        job = QgsMapRendererParallelJob(ms)
        job.start()
        job.waitForFinished()
        image = job.renderedImage()
        path = os.path.join(self.folder.name,uuid.uuid4().hex+".png")
        if image.isNull() or job.errors() or not image.save(path):
            raise ValueError("Map rendering failed. Check visible layers and disk space.")
        data = dict(path=path,text=self.text_values(),crs=ms.destinationCrs().authid(),
                    date=datetime.datetime.now().strftime("%d %b %Y  %H:%M"))
        from qgis.core import QgsSingleBandPseudoColorRenderer, QgsColorRampShader
        for layer in ms.layers():
            renderer = layer.renderer() if hasattr(layer,"renderer") else None
            if isinstance(renderer,QgsSingleBandPseudoColorRenderer) and renderer.shader():
                fn = renderer.shader().rasterShaderFunction()
                if isinstance(fn,QgsColorRampShader) and fn.colorRampType()==QgsColorRampShader.Interpolated:
                    items = fn.colorRampItemList()
                    if items and items[-1].value>items[0].value:
                        data["ramp"] = [[i.value,i.color.name()] for i in items]
                        data["layer"] = layer.name()
                break
        if ms.destinationCrs().isValid():
            try:
                data.update(self.geography(ms))
            except Exception:
                pass
        return data

    @staticmethod
    def geography(ms):
        project = QgsProject.instance()
        crs = ms.destinationCrs()
        ll = QgsCoordinateReferenceSystem("EPSG:4326")
        tr = QgsCoordinateTransform(crs,ll,project)
        pixel = ms.mapToPixel()
        w,h = ms.outputSize().width(),ms.outputSize().height()
        def point(u,v):
            return pixel.toMapCoordinates(round(u*w),round(v*h))
        ticks = []
        for edge in range(4):
            for i in range(1,6):
                t = i/6.
                p = tr.transform(point(t,edge) if edge<2 else point(edge-2,t))
                ticks.append([edge,t,p.x(),p.y()])
        c = tr.transform(point(.5,.5))
        n = QgsCoordinateTransform(ll,crs,project).transform(QgsPointXY(c.x(),c.y()+.00001))
        q = pixel.transform(n.x(),n.y())
        angle = math.degrees(math.atan2(q.x()-round(w/2),round(h/2)-q.y()))
        dist = QgsDistanceArea()
        dist.setSourceCrs(crs,project.transformContext())
        dist.setEllipsoid("WGS84")
        metres = dist.measureLine(point(.4,.5),point(.6,.5))
        if not math.isfinite(metres) or metres<=0:
            raise ValueError("Invalid scale")
        return dict(ticks=ticks,angle=angle,metres=metres)

    @staticmethod
    def font(p,size,bold=False):
        font = QFont("Segoe UI")
        font.setPixelSize(size)
        font.setBold(bold)
        p.setFont(font)

    def paint(self,p,page,index,total,w,h):
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        navy = QColor("#153348")
        teal = QColor("#007D78")
        title,sub,notes = page["text"]
        x = 0
        if not self.logo.isNull():
            logo = self.logo.scaled(300,160,Qt.KeepAspectRatio,Qt.SmoothTransformation)
            p.drawImage(0,(180-logo.height())//2,logo)
            x = logo.width()+55
        p.setPen(navy)
        for value,y,size in [(title,0,74),(sub,104,41)]:
            self.font(p,size,y==0)
            while p.fontMetrics().horizontalAdvance(value)>w-x and size>22:
                size -= 2
                self.font(p,size,y==0)
            p.drawText(QRect(x,y,w-x,100 if y==0 else 70),Qt.AlignVCenter|Qt.AlignLeft,value)
        p.fillRect(0,194,w,8,teal)
        image = QImage(page["path"])
        box = image.size().scaled(w-360,h-820,Qt.KeepAspectRatio)
        left,top = (w-box.width())//2,300+(h-820-box.height())//2
        rect = QRect(left,top,box.width(),box.height())
        p.drawImage(rect,image)
        p.setPen(QPen(navy,3))
        p.drawRect(rect)
        if self.coordinates.isChecked() and "ticks" in page:
            self.font(p,29)
            for edge,t,lon,lat in page["ticks"]:
                if edge<2:
                    x = left+round(t*box.width())
                    y = top+edge*box.height()
                    p.drawLine(x,y,x,y+(14 if edge else -14))
                    label = "{:.5f}°{}".format(abs(lon),"E" if lon>=0 else "W")
                    p.drawText(QRect(x-145,y+(14 if edge else -64),290,50),Qt.AlignCenter,label)
                else:
                    x = left+(edge-2)*box.width()
                    y = top+round(t*box.height())
                    p.drawLine(x,y,x+(14 if edge==3 else -14),y)
                    p.save()
                    p.translate(x+(43 if edge==3 else -43),y)
                    p.rotate(-90)
                    label = "{:.5f}°{}".format(abs(lat),"N" if lat>=0 else "S")
                    p.drawText(QRect(-140,-26,280,52),Qt.AlignCenter,label)
                    p.restore()
            p.save()
            p.translate(w-78,385)
            p.rotate(page["angle"])
            p.setBrush(teal)
            p.drawPolygon(QPolygonF([QPointF(0,-58),QPointF(30,45),QPointF(0,24),QPointF(-30,45)]))
            self.font(p,35,True)
            p.drawText(QRect(-35,-111,70,50),Qt.AlignCenter,"N")
            p.restore()
            m = page["metres"]
            base = 10**math.floor(math.log10(m))
            length = max(k*base for k in (1,2,5) if k*base<=m)
            px = round(box.width()*.2*length/m)
            p.fillRect(0,h-383,px,10,navy)
            self.font(p,32)
            p.drawText(px+22,h-367,("{:g} km" .format(length/1000) if length>=1000 else "{:g} m".format(length))+" at centre")
        if self.palette.isChecked() and page.get("ramp"):
            ramp = page["ramp"]
            lo,hi = ramp[0][0],ramp[-1][0]
            mid = w//2
            gradient = QLinearGradient(mid-220,0,mid+220,0)
            for value,color in ramp:
                gradient.setColorAt((value-lo)/(hi-lo),QColor(color))
            p.fillRect(mid-220,h-389,440,22,gradient)
            self.font(p,30)
            p.drawText(QRect(mid-510,h-408,270,55),Qt.AlignRight|Qt.AlignVCenter,format(lo,".7g"))
            p.drawText(QRect(mid+240,h-408,270,55),Qt.AlignLeft|Qt.AlignVCenter,format(hi,".7g"))
            self.font(p,25)
            name = p.fontMetrics().elidedText(page["layer"],Qt.ElideMiddle,790)
            p.drawText(QRect(mid-400,h-366,800,34),Qt.AlignCenter,name)
        self.font(p,31)
        p.drawText(QRect(0,h-420,w,75),Qt.AlignRight|Qt.AlignVCenter,page["crs"]+"    /    "+page["date"])
        p.fillRect(0,h-330,w,3,teal)
        area = QRect(0,h-300,w,220)
        flags = Qt.TextWordWrap|Qt.AlignLeft|Qt.AlignTop
        for size in (43,38,34,30):
            self.font(p,size)
            bounds = p.boundingRect(area,flags,notes)
            if bounds.height()<=area.height() and bounds.width()<=w:
                break
        else:
            p.restore()
            raise ValueError("Shorten the notes on page {}.".format(index))
        p.drawText(area,flags,notes)
        self.font(p,33,True)
        p.setPen(teal)
        p.drawText(0,h-12,"TIPS    /    THERMAL ANALYSIS")
        p.drawText(QRect(0,h-65,w,65),Qt.AlignRight|Qt.AlignVCenter,"{}   /   {}".format(index,total))
        p.restore()

    def export_current_canvas(self):
        try:
            pages = [self.pages.item(i).data(Qt.UserRole) for i in range(self.pages.count())] or [self.snapshot()]
            if self.coordinates.isChecked() and any("ticks" not in page for page in pages):
                raise ValueError("Check map CRS or disable geographic labels before exporting.")
            folder = PathManager.get_activity_dir("reporting")
            path = resolve_report_path(folder)
            with tempfile.TemporaryDirectory(dir=folder) as temp:
                pdf = os.path.join(temp,"report.pdf")
                writer = QPdfWriter(pdf)
                writer.setResolution(300)
                writer.setPageLayout(QPageLayout(QPageSize(QPageSize.A4),QPageLayout.Landscape,
                                                  QMarginsF(12,12,12,12),QPageLayout.Millimeter))
                p = QPainter(writer)
                try:
                    if not p.isActive():
                        raise IOError("Cannot write report.")
                    for index,page in enumerate(pages,1):
                        if index>1 and not writer.newPage():
                            raise IOError("Could not add page.")
                        self.paint(p,page,index,len(pages),writer.width(),writer.height())
                finally:
                    p.end()
                    del p,writer
                os.rename(pdf,path)
            self.status.setText("Saved "+path)
            return path
        except Exception as exc:
            self.status.setText(str(exc))
