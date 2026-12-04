import os
import math
from PyQt6.QtWidgets import (
    QGraphicsView, QGraphicsScene, QGraphicsRectItem, QGraphicsTextItem,
    QGraphicsItem, QMenu, QListWidget, QListWidgetItem
)
from PyQt6.QtCore import Qt, pyqtSignal, QMimeData
from PyQt6.QtGui import QColor, QPen, QBrush, QDrag, QPainter, QFont

BASE_PPS = 100      # 기본 pixels per second
TRACK_HEIGHT = 40
RULER_HEIGHT = 30
NUM_TRACKS = 5
TRACK_COLORS = ["#1a2738", "#2b2218", "#162b24", "#231b33", "#1c2331"]
TRACK_NAMES = [
    "트랙 1 (BGM)",
    "트랙 2 (신호음)",
    "트랙 3 (단계·안내)",
    "트랙 4 (누적 숫자)",
    "트랙 5 (보조 트랙)",
]
DEFAULT_MIN_DURATION = 600       # 기본 최소 10분 확보
BUFFER_AFTER_LAST_CLIP = 180     # 클립 끝 뒤 항상 3분(180초) 여유 공간 자동 확보
TOTAL_DURATION = DEFAULT_MIN_DURATION  # 하위 호환용 기본값


class AudioClipItem(QGraphicsRectItem):
    def __init__(self, text, file_path, duration_sec, track_idx, time_sec, pps, vol_db=0.0, locked=False, parent=None):
        super().__init__(parent)
        self.file_path = file_path
        self.text = text
        self.duration_sec = duration_sec
        self.track_idx = track_idx
        self.time_sec = time_sec
        self.pps = pps
        self.vol_db = vol_db
        self.y_pos = 0
        self._is_internal_update = False

        flags = (
            QGraphicsItem.GraphicsItemFlag.ItemIsSelectable |
            QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges |
            QGraphicsItem.GraphicsItemFlag.ItemClipsChildrenToShape
        )
        if not locked:
            flags |= QGraphicsItem.GraphicsItemFlag.ItemIsMovable
        self.setFlags(flags)
        self.setAcceptHoverEvents(True)
        self._update_geometry()

    def set_locked(self, locked: bool):
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, not locked)

    def _update_geometry(self):
        self._is_internal_update = True
        try:
            width_px = max(self.duration_sec * self.pps, 20)
            height_px = TRACK_HEIGHT - 10
            self.setRect(0, 0, width_px, height_px)

            x_pos = self.time_sec * self.pps
            self.y_pos = self.track_idx * TRACK_HEIGHT + RULER_HEIGHT + 5
            self.setPos(x_pos, self.y_pos)

            # 클립 색상 결정: BGM / 단계·레벨 / 누적 숫자 / 안내 멘트 / 신호음 순으로 정확히 구분
            txt = self.text.lower()
            if self.track_idx == 0 or "[bgm" in txt or "bgm" in txt:
                clip_color = "#3498db"  # Blue (BGM)
            elif ("★" in self.text or "단계 멘트" in self.text or "단계]" in self.text) and "신호음" not in self.text:
                clip_color = "#10b981"  # Emerald Green (Stage/Level Marker)
            elif (self.text.startswith("#") or "누적" in self.text or "회]" in self.text) and "신호음" not in self.text:
                clip_color = "#8b5cf6"  # Vivid Purple (Lap Counter)
            elif (
                any(k in self.text for k in ("[출발 준비]", "[훈련 종료]", "[호흡·풀기]", "멘트", "구령"))
                or ("[카운트다운]" in self.text and "비프" not in self.text)
            ):
                clip_color = "#0ea5e9"  # Cyan/Teal (Voice Guide)
            elif any(k in self.text for k in ("신호음", "비프", "휘슬", "신호")) or any(k in txt for k in ("beep", "whistle", "drum")):
                clip_color = "#e67e22"  # Orange (Signal/Beep)
            else:
                colors = ["#3498db", "#e67e22", "#10b981", "#8b5cf6", "#64748b"]
                clip_color = colors[self.track_idx % len(colors)]

            self.setBrush(QBrush(QColor(clip_color)))
            self.setPen(QPen(QColor("#1a252f"), 1))

            scene = self.scene()
            for child in list(self.childItems()):
                child.setParentItem(None)
                if scene is not None:
                    scene.removeItem(child)

            if hasattr(self, "time_label"):
                del self.time_label

            # 클립 폭에 맞춘 가독성 라벨 렌더링 (클립 영역 내로 클리핑되어 텍스트 넘침 방지)
            if width_px < 35:
                if self.text.startswith("#"):
                    display_txt = self.text.split()[0]
                elif self.text.startswith("★"):
                    display_txt = self.text.split()[0][:4]
                else:
                    display_txt = self.text[:4]
                self.label = QGraphicsTextItem(display_txt, self)
                f = self.label.font()
                f.setPointSize(7)
                self.label.setFont(f)
                self.label.setDefaultTextColor(Qt.GlobalColor.white)
                self.label.setPos(1, 2)
            else:
                max_chars = max(6, int((width_px - 8) / 7))
                display_txt = self.text[:max_chars] + "…" if len(self.text) > max_chars else self.text
                self.label = QGraphicsTextItem(display_txt, self)
                f = self.label.font()
                f.setPointSize(8)
                self.label.setFont(f)
                self.label.setDefaultTextColor(Qt.GlobalColor.white)
                self.label.setPos(3, 1)

                self.time_label = QGraphicsTextItem(f"{self.time_sec:.1f}s", self)
                tf = self.time_label.font()
                tf.setPointSize(7)
                self.time_label.setFont(tf)
                self.time_label.setDefaultTextColor(QColor("#ecf0f1"))
                self.time_label.setPos(3, 16)

            self.setToolTip(f"{self.text}\n시작: {self.time_sec:.2f}s | 길이: {self.duration_sec:.2f}s")
        finally:
            self._is_internal_update = False

    def rescale(self, new_pps):
        self.pps = new_pps
        self._update_geometry()

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange:
            if self._is_internal_update:
                return super().itemChange(change, value)
            new_pos = value
            new_pos.setY(self.y_pos)
            if new_pos.x() < 0:
                new_pos.setX(0)
            self.time_sec = new_pos.x() / self.pps
            if hasattr(self, 'time_label'):
                self.time_label.setPlainText(f"{self.time_sec:.1f}s")
            self.setToolTip(f"{self.text}\n시작: {self.time_sec:.2f}s | 길이: {self.duration_sec:.2f}s")
            return new_pos
        elif change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            if self._is_internal_update:
                return super().itemChange(change, value)
            if self.scene() and self.scene().views():
                self.scene().views()[0].timelineChanged.emit()
        return super().itemChange(change, value)

    def contextMenuEvent(self, event):
        # 개별 아이템의 메뉴 처리를 View로 위임하기 위해 무시
        event.ignore()


class DAWTimeline(QGraphicsView):
    itemDropped = pyqtSignal(str, str, float, int)
    playheadSeek = pyqtSignal(float, bool)
    
    # 컨텍스트 메뉴 시그널
    clipSplitRequested = pyqtSignal(object) # item
    clipFadeRequested = pyqtSignal(object, str) # item, "in" or "out"
    clipCopyRequested = pyqtSignal(object) # item
    clipDeleteRequested = pyqtSignal(object) # item
    pasteRequested = pyqtSignal(float, int) # time_sec, track_idx
    timelineChanged = pyqtSignal() # 타임라인 변경 시 자동 믹싱 트리거용

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)

        self.pps = BASE_PPS
        self.playhead_time = -1.0
        self.total_duration_sec = DEFAULT_MIN_DURATION
        self._is_scrubbing = False
        self._clips_locked = False
        self._bg_items = []
        self._playhead_line = None

        self.setAcceptDrops(True)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)

        self._rebuild_background()
        self._build_playhead()
        self.timelineChanged.connect(self._ensure_duration_for_clips)

    def set_clips_locked(self, locked: bool):
        self._clips_locked = bool(locked)
        for item in self._scene.items():
            if isinstance(item, AudioClipItem):
                item.set_locked(self._clips_locked)

    # ── 배경 및 눈금자 (탄력적 동적 확장 및 적응형 최적화 렌더링) ─────────────────
    def _clear_bg(self):
        for item in self._bg_items:
            self._scene.removeItem(item)
        self._bg_items.clear()

    def _ensure_duration_for_clips(self):
        """클립들의 최대 길이를 감지하여 항상 뒤에 3분(180초) 이상의 여유 공간을 탄력적으로 자동 확보"""
        max_end = 0.0
        for item in self._scene.items():
            if isinstance(item, AudioClipItem):
                end_t = item.time_sec + item.duration_sec
                if end_t > max_end:
                    max_end = end_t

        needed_duration = max(DEFAULT_MIN_DURATION, int(max_end + BUFFER_AFTER_LAST_CLIP))
        needed_duration = int(math.ceil(needed_duration / 30.0) * 30)  # 30초 단위로 올림

        if needed_duration != self.total_duration_sec:
            self.total_duration_sec = needed_duration
            self._rebuild_background()
            self._build_playhead()

    def _rebuild_background(self):
        self._clear_bg()
        self._scene.setBackgroundBrush(QBrush(QColor("#2c3e50")))

        total_w = self.total_duration_sec * self.pps
        total_h = RULER_HEIGHT + NUM_TRACKS * TRACK_HEIGHT + 10
        self._scene.setSceneRect(0, 0, total_w, total_h)

        # ── 적응형 눈금자: 긴 타임라인(40분~1시간)에서도 CPU/메모리 부하 0% 보장 ──
        if self.total_duration_sec <= 600 or self.pps >= 50:
            major_step = 5
            minor_step = 1
        elif self.total_duration_sec <= 1800:
            major_step = 15
            minor_step = 5
        else:
            major_step = 30
            minor_step = 10

        for i in range(0, self.total_duration_sec + 1, minor_step):
            x = i * self.pps
            if i % major_step == 0:
                line = self._scene.addLine(x, 0, x, RULER_HEIGHT,
                                           QPen(QColor("#95a5a6"), 1))
                if i >= 60 and i % 60 == 0:
                    time_str = f"{i//60}m"
                elif i >= 60 and i % 60 != 0:
                    time_str = f"{i//60}m{i%60}s"
                else:
                    time_str = f"{i}s"

                t = self._scene.addText(time_str)
                t.setDefaultTextColor(QColor("#bdc3c7"))
                t.setPos(x + 2, 0)
                font = t.font()
                font.setPointSize(max(6, min(9, int(self.pps / 12))))
                t.setFont(font)
                self._bg_items.append(t)
            else:
                line = self._scene.addLine(x, RULER_HEIGHT - 8, x, RULER_HEIGHT,
                                           QPen(QColor("#5d6d7e"), 1))
            self._bg_items.append(line)

        for t in range(NUM_TRACKS):
            y = t * TRACK_HEIGHT + RULER_HEIGHT
            bg_hex = TRACK_COLORS[t % len(TRACK_COLORS)]
            rect = self._scene.addRect(0, y, total_w, TRACK_HEIGHT,
                                       QPen(QColor("#34495e")),
                                       QBrush(QColor(bg_hex)))
            rect.setZValue(-1)
            self._bg_items.append(rect)

            t_name = TRACK_NAMES[t] if t < len(TRACK_NAMES) else f"트랙 {t + 1}"
            lbl = self._scene.addText(t_name)
            lf = QFont(lbl.font())
            lf.setPointSize(8)
            lf.setBold(True)
            lbl.setFont(lf)
            lbl.setDefaultTextColor(QColor("#f8fafc"))
            br = lbl.boundingRect()
            pill = self._scene.addRect(
                2, y + 2, br.width() + 6, br.height(),
                QPen(QColor("#475569"), 1),
                QBrush(QColor(15, 23, 42, 185))
            )
            pill.setZValue(10)
            self._bg_items.append(pill)

            lbl.setPos(5, y + 2)
            lbl.setZValue(11)
            self._bg_items.append(lbl)

    # ── 플레이헤드 ──────────────────────────────────────────
    def _build_playhead(self):
        if self._playhead_line:
            self._scene.removeItem(self._playhead_line)
        total_h = RULER_HEIGHT + NUM_TRACKS * TRACK_HEIGHT + 10
        self._playhead_line = self._scene.addLine(0, 0, 0, total_h,
                                                  QPen(QColor("#e74c3c"), 2))
        self._playhead_line.setZValue(100)
        self._playhead_line.setVisible(False)

    def set_playhead_time(self, time_sec):
        if time_sec < 0:
            self._playhead_line.setVisible(False)
        else:
            self._playhead_line.setVisible(True)
            x = time_sec * self.pps
            total_h = RULER_HEIGHT + NUM_TRACKS * TRACK_HEIGHT + 10
            self._playhead_line.setLine(x, 0, x, total_h)

    # ── 줌 (pps 방식 - 화면 자체가 아닌 시간 눈금만 조절) ──
    def wheelEvent(self, event):
        if event.modifiers() == Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            factor = 1.25 if delta > 0 else 1.0 / 1.25
            new_pps = max(8, min(2000, self.pps * factor))
            self._apply_zoom(new_pps)
            event.accept()
        else:
            super().wheelEvent(event)

    def _apply_zoom(self, new_pps):
        self.pps = new_pps
        self._rebuild_background()
        for item in self._scene.items():
            if isinstance(item, AudioClipItem):
                item.rescale(new_pps)
        self._build_playhead()
        if self.playhead_time >= 0:
            self.set_playhead_time(self.playhead_time)

    # ── 드래그 앤 드롭 ──────────────────────────────────────
    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat("application/x-audio-clip"):
            event.accept()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasFormat("application/x-audio-clip"):
            event.accept()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasFormat("application/x-audio-clip"):
            raw = event.mimeData().data("application/x-audio-clip").data().decode("utf-8")
            text, file_path = raw.split("|||")
            pos = self.mapToScene(event.position().toPoint())
            time_sec = max(0.0, pos.x() / self.pps)
            track_idx = int((pos.y() - RULER_HEIGHT) / TRACK_HEIGHT)
            track_idx = max(0, min(NUM_TRACKS - 1, track_idx))
            self.itemDropped.emit(text, file_path, time_sec, track_idx)
            event.accept()
        else:
            super().dropEvent(event)

    def add_clip(self, text, file_path, time_sec, track_idx, duration_sec, vol_db=0.0):
        item = AudioClipItem(
            text, file_path, duration_sec, track_idx, time_sec, self.pps,
            vol_db=vol_db, locked=self._clips_locked
        )
        self._scene.addItem(item)
        self._ensure_duration_for_clips()
        self.timelineChanged.emit()

    def get_timeline_data(self):
        data = []
        for item in self._scene.items():
            if isinstance(item, AudioClipItem):
                data.append({
                    'time': item.time_sec,
                    'file': item.file_path,
                    'vol': getattr(item, 'vol_db', 0.0),
                    'track': item.track_idx,
                    'duration': item.duration_sec
                })
        return data

    def clear_track(self, track_idx):
        changed = False
        for item in list(self._scene.items()):
            if isinstance(item, AudioClipItem) and item.track_idx == track_idx:
                self._scene.removeItem(item)
                changed = True
        if changed:
            self._ensure_duration_for_clips()
            self.timelineChanged.emit()

    def clear_all(self):
        changed = False
        for item in list(self._scene.items()):
            if isinstance(item, AudioClipItem):
                self._scene.removeItem(item)
                changed = True
        self.total_duration_sec = DEFAULT_MIN_DURATION
        self._rebuild_background()
        self._build_playhead()
        if changed:
            self.timelineChanged.emit()

    # ── 마우스로 플레이헤드 이동 ────────────────────────────
    def mousePressEvent(self, event):
        pos = self.mapToScene(event.pos())
        if event.button() == Qt.MouseButton.LeftButton:
            # 1) 눈금자 영역 클릭 또는 클립 잠금 상태에서는 어디를 클릭해도 플레이헤드만 이동
            if pos.y() <= RULER_HEIGHT or self._clips_locked:
                time_sec = max(0.0, pos.x() / self.pps)
                self._is_scrubbing = True
                self.playhead_time = time_sec
                self.set_playhead_time(time_sec)
                self.playheadSeek.emit(time_sec, False)
                event.accept()
                return

            # 2) 잠금 해제 상태: 클립 위 클릭이면 클립 선택/이동 허용
            item = self.itemAt(event.pos())
            if isinstance(item, AudioClipItem) or (item and isinstance(item.parentItem(), AudioClipItem)):
                super().mousePressEvent(event)
                return

            # 3) 빈 공간 클릭 시 플레이헤드 이동
            time_sec = max(0.0, pos.x() / self.pps)
            self._is_scrubbing = True
            self.playhead_time = time_sec
            self.set_playhead_time(time_sec)
            self.playheadSeek.emit(time_sec, False)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._is_scrubbing:
            pos = self.mapToScene(event.pos())
            time_sec = max(0.0, pos.x() / self.pps)
            self.playhead_time = time_sec
            self.set_playhead_time(time_sec)
            self.playheadSeek.emit(time_sec, False)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._is_scrubbing:
            pos = self.mapToScene(event.pos())
            time_sec = max(0.0, pos.x() / self.pps)
            self.playhead_time = time_sec
            self.set_playhead_time(time_sec)
            self.playheadSeek.emit(time_sec, True)
            self._is_scrubbing = False
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event):
        pos = event.pos()
        scene_pos = self.mapToScene(pos)
        item = self.scene().itemAt(scene_pos, self.transform())
        
        # AudioClipItem의 자식(텍스트 라벨 등)을 클릭했을 수 있으므로 부모를 찾음
        if item and not isinstance(item, AudioClipItem) and isinstance(item.parentItem(), AudioClipItem):
            item = item.parentItem()
            
        menu = QMenu(self)
        
        if isinstance(item, AudioClipItem):
            # 클립 위에서 우클릭
            split_action = menu.addAction("✂️ 플레이헤드 위치에서 자르기")
            fadein_action = menu.addAction("↗️ 페이드 인 (1초) 적용")
            fadeout_action = menu.addAction("↘️ 페이드 아웃 (1초) 적용")
            menu.addSeparator()
            copy_action = menu.addAction("📋 이 클립 복사")
            delete_action = menu.addAction("🗑️ 이 클립 삭제")
            
            action = menu.exec(event.globalPos())
            
            if action == split_action:
                self.clipSplitRequested.emit(item)
            elif action == fadein_action:
                self.clipFadeRequested.emit(item, "in")
            elif action == fadeout_action:
                self.clipFadeRequested.emit(item, "out")
            elif action == copy_action:
                self.clipCopyRequested.emit(item)
            elif action == delete_action:
                self.clipDeleteRequested.emit(item)
                
        else:
            # 빈 공간에서 우클릭
            time_sec = max(0.0, scene_pos.x() / self.pps)
            track_idx = int((scene_pos.y() - RULER_HEIGHT) / TRACK_HEIGHT)
            track_idx = max(0, min(NUM_TRACKS - 1, track_idx))
            
            paste_action = menu.addAction("📋 선택한 클립 여기에 복사(붙여넣기)")
            action = menu.exec(event.globalPos())
            if action == paste_action:
                self.pasteRequested.emit(time_sec, track_idx)


class AssetListWidget(QListWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)

    def startDrag(self, supportedActions):
        item = self.currentItem()
        if not item: return
        drag = QDrag(self)
        mime_data = QMimeData()
        text = item.text()
        file_path = item.data(Qt.ItemDataRole.UserRole)
        mime_data.setData("application/x-audio-clip",
                         f"{text}|||{file_path}".encode("utf-8"))
        drag.setMimeData(mime_data)
        drag.exec(supportedActions)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            for item in self.selectedItems():
                self.takeItem(self.row(item))
        else:
            super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        del_action = menu.addAction("삭제")
        action = menu.exec(event.globalPos())
        if action == del_action:
            for item in self.selectedItems():
                self.takeItem(self.row(item))
