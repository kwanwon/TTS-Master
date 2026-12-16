import os
import math
import queue
import threading
import wave
from collections import OrderedDict
import numpy as np
from typing import Optional

from PyQt6.QtWidgets import (
    QGraphicsView, QGraphicsScene, QGraphicsRectItem, QGraphicsSimpleTextItem,
    QGraphicsItem, QMenu, QListWidget, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QSlider, QFrame, QApplication
)
from PyQt6.QtCore import Qt, pyqtSignal, QMimeData, QThread, QRectF, QPointF
from PyQt6.QtGui import (
    QColor, QPen, QBrush, QDrag, QPainter, QFont, QPolygonF, QPixmap
)

BASE_PPS = 100      # 기본 pixels per second
TRACK_HEIGHT = 54
RULER_HEIGHT = 32
NUM_TRACKS = 5
TRACK_COLORS = ["#1a2738", "#2b2218", "#162b24", "#231b33", "#1c2331"]
TRACK_ACCENT_COLORS = ["#3b82f6", "#f59e0b", "#10b981", "#8b5cf6", "#64748b"]
TRACK_NAMES = [
    "트랙 1 (BGM)",
    "트랙 2 (신호음)",
    "트랙 3 (단계·안내)",
    "트랙 4 (구령·박자)",
    "트랙 5 (보조 트랙)",
]
TRACK_SHORT_NAMES = [
    "T1 BGM",
    "T2 신호음",
    "T3 단계·안내",
    "T4 구령·박자",
    "T5 보조",
]
DEFAULT_MIN_DURATION = 600       # 기본 최소 10분 확보
BUFFER_AFTER_LAST_CLIP = 180     # 클립 끝 뒤 항상 3분(180초) 여유 공간 자동 확보
TOTAL_DURATION = DEFAULT_MIN_DURATION  # 하위 호환용 기본값

AUDIO_EXTENSIONS = (".wav", ".mp3", ".m4a", ".ogg", ".flac")

# Bounded LRU waveform peak cache keyed by (abs_path, mtime) -> list[float] in [0.0, 1.0]
_MAX_WAVEFORM_CACHE = 200
_WAVEFORM_CACHE: OrderedDict[tuple[str, float], list[float]] = OrderedDict()
_WAVEFORM_BY_PATH: dict[str, list[float]] = {}
_WAVEFORM_LOCK = threading.Lock()


def _waveform_cache_key(file_path: str) -> tuple[str, float]:
    abs_path = os.path.abspath(file_path) if file_path else ""
    try:
        mtime = os.path.getmtime(abs_path) if abs_path and os.path.exists(abs_path) else 0.0
    except Exception:
        mtime = 0.0
    return (abs_path, mtime)


def get_cached_waveform(file_path: str) -> Optional[list[float]]:
    if not file_path:
        return None
    key = _waveform_cache_key(file_path)
    with _WAVEFORM_LOCK:
        peaks = _WAVEFORM_CACHE.get(key)
        if peaks is not None:
            _WAVEFORM_CACHE.move_to_end(key)
        return peaks


def get_cached_waveform_fast(abs_path: str) -> Optional[list[float]]:
    """Lock-free/syscall-free fast lookup for paintEvent (avoids disk stat() every frame)."""
    if not abs_path:
        return None
    return _WAVEFORM_BY_PATH.get(abs_path)


def _downsample_mono_peaks(samples: np.ndarray, sample_rate: int) -> list[float]:
    if samples.size == 0 or sample_rate <= 0:
        return []
    if samples.ndim > 1:
        mono = np.mean(np.abs(samples.astype(np.float32)), axis=1)
    else:
        mono = np.abs(samples.astype(np.float32))
    duration_sec = mono.size / float(sample_rate)
    n_buckets = max(60, min(2400, int(duration_sec * 25)))
    if mono.size <= n_buckets:
        peaks = mono
    else:
        step = max(1, mono.size // n_buckets)
        usable = (mono.size // step) * step
        peaks = mono[:usable].reshape(-1, step).max(axis=1)
    max_val = float(peaks.max()) if peaks.size > 0 else 0.0
    if max_val > 1e-9:
        peaks = peaks / max_val
    return [float(round(v, 3)) for v in peaks]


def extract_waveform_peaks(file_path: str) -> Optional[list[float]]:
    """Extracts and caches normalized peak envelope for waveform display."""
    if not file_path or not os.path.exists(file_path):
        return None
    key = _waveform_cache_key(file_path)
    with _WAVEFORM_LOCK:
        if key in _WAVEFORM_CACHE:
            return _WAVEFORM_CACHE[key]

    peaks: list[float] = []
    # 1. Fast path via soundfile (WAV/FLAC/OGG)
    try:
        import soundfile as sf
        data, sr = sf.read(file_path, dtype="float32", always_2d=False)
        peaks = _downsample_mono_peaks(data, sr)
    except Exception:
        peaks = []

    # 2. Pure Python wave fallback for PCM WAV
    if not peaks and file_path.lower().endswith(".wav"):
        try:
            with wave.open(file_path, "rb") as wf:
                sr = wf.getframerate()
                n_ch = wf.getnchannels()
                sw = wf.getsampwidth()
                raw = wf.readframes(wf.getnframes())
            dtype_map = {1: np.int8, 2: np.int16, 4: np.int32}
            dt = dtype_map.get(sw)
            if dt is not None and raw:
                arr = np.frombuffer(raw, dtype=dt)
                if n_ch > 1:
                    arr = arr.reshape(-1, n_ch)
                peaks = _downsample_mono_peaks(arr, sr)
        except Exception:
            peaks = []

    # 3. pydub fallback (MP3, M4A, etc.)
    if not peaks:
        try:
            from pydub import AudioSegment
            seg = AudioSegment.from_file(file_path)
            arr = np.array(seg.get_array_of_samples())
            if seg.channels > 1:
                arr = arr.reshape(-1, seg.channels)
            peaks = _downsample_mono_peaks(arr, seg.frame_rate)
        except Exception:
            peaks = []

    if peaks:
        with _WAVEFORM_LOCK:
            _WAVEFORM_CACHE[key] = peaks
            _WAVEFORM_CACHE.move_to_end(key)
            _WAVEFORM_BY_PATH[key[0]] = peaks
            while len(_WAVEFORM_CACHE) > _MAX_WAVEFORM_CACHE:
                old_k, _ = _WAVEFORM_CACHE.popitem(last=False)
                if not any(k[0] == old_k[0] for k in _WAVEFORM_CACHE):
                    _WAVEFORM_BY_PATH.pop(old_k[0], None)
        return peaks
    return None


class WaveformLoaderThread(QThread):
    """Single queued background worker that extracts waveforms without spawning per-clip threads."""
    waveformReady = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._queue: queue.Queue[Optional[str]] = queue.Queue()
        self._pending: set[str] = set()
        self._pending_lock = threading.Lock()
        self._stop_event = threading.Event()

    def request(self, file_path: str):
        if not file_path or self._stop_event.is_set():
            return
        if get_cached_waveform(file_path) is not None:
            return
        abs_path = os.path.abspath(file_path)
        with self._pending_lock:
            if abs_path in self._pending:
                return
            self._pending.add(abs_path)
        self._queue.put(abs_path)

    def run(self):
        while not self._stop_event.is_set():
            try:
                path = self._queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if path is None or self._stop_event.is_set():
                break
            try:
                if extract_waveform_peaks(path):
                    self.waveformReady.emit(path)
            except Exception:
                pass
            finally:
                with self._pending_lock:
                    self._pending.discard(path)

    def stop(self):
        self._stop_event.set()
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass
        self.wait(1500)


class AudioClipItem(QGraphicsRectItem):
    """Non-destructive DAW timeline clip supporting trimming, cross-track dragging, fades, and waveforms."""

    def __init__(
        self,
        text: str,
        file_path: str,
        duration_sec: float,
        track_idx: int,
        time_sec: float,
        pps: float,
        vol_db: float = 0.0,
        locked: bool = False,
        source_start_sec: float = 0.0,
        source_duration_sec: Optional[float] = None,
        fade_in_sec: float = 0.0,
        fade_out_sec: float = 0.0,
        parent=None,
    ):
        super().__init__(parent)
        self.text = text
        self.file_path = file_path
        self.track_idx = max(0, min(NUM_TRACKS - 1, int(track_idx)))
        self.time_sec = max(0.0, float(time_sec))
        self.pps = float(pps)
        self.vol_db = float(vol_db)

        raw_dur = max(0.05, float(duration_sec))
        s_start = max(0.0, float(source_start_sec))
        if source_duration_sec is None:
            s_dur = s_start + raw_dur
        else:
            s_dur = max(s_start + raw_dur, float(source_duration_sec), 0.05)

        self.source_duration_sec = max(0.05, s_dur)
        self.source_start_sec = max(0.0, min(s_start, self.source_duration_sec - 0.05))
        self.duration_sec = max(0.05, min(raw_dur, self.source_duration_sec - self.source_start_sec))
        self.fade_in_sec = max(0.0, min(float(fade_in_sec), self.duration_sec))
        self.fade_out_sec = max(0.0, min(float(fade_out_sec), self.duration_sec))
        self.y_pos = 0.0

        self._hover_edge: Optional[str] = None
        self._drag_mode: Optional[str] = None
        self._drag_moved = False
        self._press_scene_pos = QPointF()
        self._orig_time = 0.0
        self._orig_duration = 0.0
        self._orig_source_start = 0.0
        self._drag_items: list[tuple["AudioClipItem", float, int]] = []
        self._locked_flag = bool(locked)
        self._abs_path = os.path.abspath(file_path) if file_path else ""
        self._wave_cache_key = None
        self._wave_pixmap: Optional[QPixmap] = None

        self.setFlags(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setAcceptHoverEvents(True)
        self._update_geometry()

    def set_locked(self, locked: bool):
        self._locked_flag = bool(locked)
        if locked:
            self._hover_edge = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
        self.update()

    def _timeline(self) -> Optional["DAWTimeline"]:
        sc = self.scene()
        if sc and sc.views():
            v = sc.views()[0]
            if isinstance(v, DAWTimeline):
                return v
        return None

    def _resolve_color(self) -> str:
        txt = self.text.lower()
        if self.track_idx == 0 or "[bgm" in txt or "bgm" in txt:
            return "#2563eb"
        if ("★" in self.text or "단계 멘트" in self.text or "단계]" in self.text) and "신호음" not in self.text:
            return "#059669"
        if (self.text.startswith("#") or "누적" in self.text or "회]" in self.text) and "신호음" not in self.text:
            return "#7c3aed"
        if (
            any(k in self.text for k in ("[출발 준비]", "[훈련 종료]", "[호흡·풀기]", "멘트", "구령"))
            or ("[카운트다운]" in self.text and "비프" not in self.text)
        ):
            return "#0284c7"
        if any(k in self.text for k in ("신호음", "비프", "휘슬", "신호")) or any(k in txt for k in ("beep", "whistle", "drum")):
            return "#d97706"
        colors = ["#2563eb", "#d97706", "#059669", "#7c3aed", "#475569"]
        return colors[self.track_idx % len(colors)]

    def is_trimmed(self) -> bool:
        return (
            self.source_start_sec > 0.02
            or (self.source_start_sec + self.duration_sec) < (self.source_duration_sec - 0.02)
        )

    def _refresh_tooltip(self):
        trim_note = " (편집됨)" if self.is_trimmed() else ""
        fade_note = ""
        if self.fade_in_sec > 0.01 or self.fade_out_sec > 0.01:
            fade_note = f"\n페이드: IN {self.fade_in_sec:.1f}s / OUT {self.fade_out_sec:.1f}s"
        self.setToolTip(
            f"{self.text}{trim_note}\n"
            f"시작: {self.time_sec:.2f}s | 길이: {self.duration_sec:.2f}s (원본 {self.source_duration_sec:.2f}s)\n"
            f"원본 구간: {self.source_start_sec:.2f}s ~ {self.source_start_sec + self.duration_sec:.2f}s | 볼륨: {self.vol_db:+.1f}dB"
            f"{fade_note}"
        )

    def _update_geometry(self, update_tooltip: bool = True):
        self.prepareGeometryChange()
        width_px = max(self.duration_sec * self.pps, 14.0)
        height_px = TRACK_HEIGHT - 10
        self.setRect(0, 0, width_px, height_px)

        x_pos = self.time_sec * self.pps
        self.y_pos = self.track_idx * TRACK_HEIGHT + RULER_HEIGHT + 5
        self.setPos(x_pos, self.y_pos)

        if update_tooltip:
            self._refresh_tooltip()
        self.update()

    def rescale(self, new_pps: float):
        self.pps = float(new_pps)
        self._update_geometry()

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "file": self.file_path,
            "time": self.time_sec,
            "track": self.track_idx,
            "duration": self.duration_sec,
            "source_start": self.source_start_sec,
            "source_duration": self.source_duration_sec,
            "vol": self.vol_db,
            "fade_in": self.fade_in_sec,
            "fade_out": self.fade_out_sec,
        }

    def paint(self, painter: QPainter, option, widget=None):
        rect = self.rect()
        w = rect.width()
        h = rect.height()
        if w <= 0 or h <= 0:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setClipRect(rect)

        base_color = QColor(self._resolve_color())
        painter.setBrush(QBrush(base_color))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(rect, 4.0, 4.0)

        # 1. Waveform bars sliced strictly to [source_start_sec, source_start_sec + duration_sec] (QPixmap-cached)
        peaks = get_cached_waveform_fast(self._abs_path)
        if peaks and self.source_duration_sec > 0.05 and w >= 12:
            try:
                dpr = min(2.0, max(1.0, float(painter.device().devicePixelRatioF())))
            except Exception:
                dpr = 1.0
            pw = max(12, int(round(w)))
            ph = max(10, int(round(h)))
            wave_key = (
                pw,
                ph,
                round(self.source_start_sec, 3),
                round(self.duration_sec, 3),
                id(peaks),
                round(dpr, 2),
            )
            if self._wave_cache_key != wave_key or self._wave_pixmap is None:
                pix = QPixmap(int(round(pw * dpr)), int(round(ph * dpr)))
                pix.setDevicePixelRatio(dpr)
                pix.fill(Qt.GlobalColor.transparent)
                wp = QPainter(pix)
                wp.setRenderHint(QPainter.RenderHint.Antialiasing, False)
                n_peaks = len(peaks)
                start_ratio = max(0.0, min(1.0, self.source_start_sec / self.source_duration_sec))
                end_ratio = max(start_ratio, min(1.0, (self.source_start_sec + self.duration_sec) / self.source_duration_sec))
                i0 = max(0, min(n_peaks - 1, int(start_ratio * n_peaks)))
                i1 = max(i0 + 1, min(n_peaks, int(math.ceil(end_ratio * n_peaks))))
                slice_len = i1 - i0
                n_bars = max(4, min(int(w / 2.2), 360))
                mid_y = h * 0.56
                amp_h = max(4.0, (h - 14.0) * 0.44)
                wp.setPen(QPen(QColor(255, 255, 255, 76), 1.2))
                for b in range(n_bars):
                    b0 = i0 + int((b * slice_len) / n_bars)
                    b1 = i0 + int(((b + 1) * slice_len) / n_bars)
                    if b1 <= b0:
                        b1 = min(i1, b0 + 1)
                    pk = max(peaks[b0:b1]) if b0 < len(peaks) else 0.0
                    if pk > 0.02:
                        bx = 2.0 + (b + 0.5) * ((w - 4.0) / n_bars)
                        bh = max(1.5, pk * amp_h)
                        wp.drawLine(QPointF(bx, mid_y - bh), QPointF(bx, mid_y + bh))
                wp.end()
                self._wave_cache_key = wave_key
                self._wave_pixmap = pix
            painter.drawPixmap(0, 0, self._wave_pixmap)

        # 2. Fade-in / Fade-out ramp shading
        if self.fade_in_sec > 0.01:
            fw = min(w, self.fade_in_sec * self.pps)
            poly = QPolygonF([QPointF(0, 0), QPointF(fw, 0), QPointF(0, h)])
            painter.setBrush(QBrush(QColor(15, 23, 42, 130)))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPolygon(poly)
            painter.setPen(QPen(QColor(248, 250, 252, 180), 1.2))
            painter.drawLine(QPointF(0, h), QPointF(fw, 0))

        if self.fade_out_sec > 0.01:
            fw = min(w, self.fade_out_sec * self.pps)
            poly = QPolygonF([QPointF(w - fw, 0), QPointF(w, 0), QPointF(w, h)])
            painter.setBrush(QBrush(QColor(15, 23, 42, 130)))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPolygon(poly)
            painter.setPen(QPen(QColor(248, 250, 252, 180), 1.2))
            painter.drawLine(QPointF(w - fw, 0), QPointF(w, h))

        # 3. Trim edge handles
        if w >= 18 and not self._locked_flag:
            left_active = self._hover_edge == "left" or self._drag_mode == "trim_left"
            right_active = self._hover_edge == "right" or self._drag_mode == "trim_right"
            if left_active:
                painter.fillRect(QRectF(0, 0, 4.5, h), QColor("#fde047"))
            elif self.isSelected():
                painter.fillRect(QRectF(1, 6, 2.5, h - 12), QColor(255, 255, 255, 160))
            if right_active:
                painter.fillRect(QRectF(w - 4.5, 0, 4.5, h), QColor("#fde047"))
            elif self.isSelected():
                painter.fillRect(QRectF(w - 3.5, 6, 2.5, h - 12), QColor(255, 255, 255, 160))

        # 4. Selection / default border
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self.isSelected():
            painter.setPen(QPen(QColor("#fbbf24"), 2.4))
            painter.drawRoundedRect(rect.adjusted(1.0, 1.0, -1.0, -1.0), 3.5, 3.5)
        else:
            painter.setPen(QPen(QColor("#0f172a"), 1.0))
            painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 4.0, 4.0)

        # 5. Crisp elided text labels (never overlap or leak outside rect)
        if w >= 20:
            top_font = QFont(painter.font())
            top_font.setPointSize(9 if w >= 40 else 8)
            top_font.setBold(True)
            painter.setFont(top_font)
            painter.setPen(QColor("#ffffff"))
            fm = painter.fontMetrics()
            elided = fm.elidedText(self.text, Qt.TextElideMode.ElideRight, int(max(8, w - 10)))
            painter.drawText(QRectF(5, 2, w - 10, 17), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided)

            if w >= 52:
                sub_font = QFont(painter.font())
                sub_font.setPointSize(8)
                sub_font.setBold(False)
                painter.setFont(sub_font)
                painter.setPen(QColor("#e2e8f0"))
                vol_str = f" {self.vol_db:+.1f}dB" if abs(self.vol_db) >= 0.1 else ""
                trim_str = " ✂" if self.is_trimmed() else ""
                meta_txt = f"{self.time_sec:.1f}s · {self.duration_sec:.1f}s{vol_str}{trim_str}"
                sub_elided = painter.fontMetrics().elidedText(meta_txt, Qt.TextElideMode.ElideRight, int(max(8, w - 10)))
                painter.drawText(QRectF(5, h - 17, w - 10, 15), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, sub_elided)

        painter.restore()

    def _edge_hit_test(self, local_x: float) -> Optional[str]:
        w = self.rect().width()
        if w < 18:
            return None
        edge_px = min(8.0, w * 0.25)
        if local_x <= edge_px:
            return "left"
        if local_x >= (w - edge_px):
            return "right"
        return None

    def _set_hover_edge(self, edge: Optional[str]):
        if self._hover_edge != edge:
            self._hover_edge = edge
            self.update()

    def hoverMoveEvent(self, event):
        view = self._timeline()
        if not view or view.tool_mode == "lock" or view._clips_locked:
            self._set_hover_edge(None)
            self.setCursor(Qt.CursorShape.ArrowCursor)
        elif view.tool_mode == "razor":
            self._set_hover_edge(None)
            self.setCursor(Qt.CursorShape.CrossCursor)
            view._update_razor_guide(event.scenePos().x())
        else:
            edge = self._edge_hit_test(event.pos().x())
            self._set_hover_edge(edge)
            if edge in ("left", "right"):
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            else:
                self.setCursor(Qt.CursorShape.OpenHandCursor)
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event):
        self._set_hover_edge(None)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        view = self._timeline()
        if view and view.tool_mode == "razor":
            view._hide_razor_guide()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event):
        view = self._timeline()
        if event.button() == Qt.MouseButton.LeftButton and view is not None:
            if view.tool_mode == "razor":
                raw_t = max(0.0, event.scenePos().x() / self.pps)
                use_snap = view.snap_enabled and not bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
                if use_snap:
                    tol = min(6.0 / max(self.pps, 1.0), 0.12)
                    split_t, _ = view.snap_time(raw_t, exclude_items={self}, include_grid=False, tol_override=tol)
                else:
                    split_t = raw_t
                view.clipSplitAtTimeRequested.emit(self, split_t)
                event.accept()
                return

            if view.tool_mode == "lock" or view._clips_locked:
                event.ignore()
                return

            mods = event.modifiers()
            if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier):
                self.setSelected(not self.isSelected())
            elif mods & Qt.KeyboardModifier.ShiftModifier:
                self.setSelected(True)
            else:
                if not self.isSelected():
                    view._scene.clearSelection()
                    self.setSelected(True)
            view.selectionInfoChanged.emit()

            edge = self._edge_hit_test(event.pos().x())
            self._drag_mode = "trim_left" if edge == "left" else ("trim_right" if edge == "right" else "move")
            self._drag_moved = False
            self._press_scene_pos = event.scenePos()
            self._orig_time = self.time_sec
            self._orig_duration = self.duration_sec
            self._orig_source_start = self.source_start_sec

            selected = view.selected_clips()
            if self not in selected:
                selected = [self]
            self._drag_items = [(it, it.time_sec, it.track_idx) for it in selected]
            view.begin_drag_snapshot()
            self.setCursor(
                Qt.CursorShape.SizeHorCursor if self._drag_mode != "move" else Qt.CursorShape.ClosedHandCursor
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        view = self._timeline()
        if event.button() == Qt.MouseButton.LeftButton and view is not None and view.tool_mode != "razor":
            t = max(0.0, event.scenePos().x() / self.pps)
            view.set_playhead_time(t)
            view.playheadSeek.emit(t, True)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        view = self._timeline()
        if not self._drag_mode or view is None:
            super().mouseMoveEvent(event)
            return

        if not self._drag_moved:
            if (event.scenePos() - self._press_scene_pos).manhattanLength() < 3.0:
                event.accept()
                return
            self._drag_moved = True

        use_snap = view.snap_enabled and not bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
        dx_sec = (event.scenePos().x() - self._press_scene_pos.x()) / self.pps

        if self._drag_mode == "trim_left":
            cand_start = max(0.0, self._orig_time + dx_sec)
            snap_ref = None
            if use_snap:
                cand_start, snap_ref = view.snap_time(cand_start, exclude_items={self})
            delta = cand_start - self._orig_time
            min_delta = max(-self._orig_source_start, -self._orig_time)
            max_delta = self._orig_duration - 0.05
            delta = max(min_delta, min(max_delta, delta))
            self.time_sec = self._orig_time + delta
            self.source_start_sec = self._orig_source_start + delta
            self.duration_sec = self._orig_duration - delta
            self.fade_in_sec = min(self.fade_in_sec, self.duration_sec)
            self.fade_out_sec = min(self.fade_out_sec, self.duration_sec)
            self._update_geometry(update_tooltip=False)
            view.show_snap_guide(snap_ref)

        elif self._drag_mode == "trim_right":
            cand_end = max(self._orig_time + 0.05, self._orig_time + self._orig_duration + dx_sec)
            snap_ref = None
            if use_snap:
                cand_end, snap_ref = view.snap_time(cand_end, exclude_items={self})
            max_dur = self.source_duration_sec - self._orig_source_start
            new_dur = max(0.05, min(max_dur, cand_end - self._orig_time))
            self.duration_sec = new_dur
            self.fade_in_sec = min(self.fade_in_sec, self.duration_sec)
            self.fade_out_sec = min(self.fade_out_sec, self.duration_sec)
            self._update_geometry(update_tooltip=False)
            view.show_snap_guide(snap_ref)

        elif self._drag_mode == "move":
            min_orig_t = min(ot for _, ot, _ in self._drag_items)
            snap_ref = None
            if len(self._drag_items) > 1:
                cand_group_start = max(0.0, min_orig_t + dx_sec)
                if use_snap:
                    moved_set = {it for it, _, _ in self._drag_items}
                    snapped_start, ref_s = view.snap_time(cand_group_start, exclude_items=moved_set)
                    cand_group_start = snapped_start
                    snap_ref = ref_s
                dx_final = cand_group_start - min_orig_t
            else:
                dragged_orig_t = self._orig_time
                cand_start = max(0.0, dragged_orig_t + dx_sec)
                if use_snap:
                    moved_set = {it for it, _, _ in self._drag_items}
                    snapped_start, ref_s = view.snap_time(cand_start, exclude_items=moved_set)
                    snapped_end, ref_e = view.snap_time(cand_start + self.duration_sec, exclude_items=moved_set)
                    if ref_s is not None and (ref_e is None or abs(snapped_start - cand_start) <= abs((snapped_end - self.duration_sec) - cand_start)):
                        cand_start = snapped_start
                        snap_ref = ref_s
                    elif ref_e is not None:
                        cand_start = max(0.0, snapped_end - self.duration_sec)
                        snap_ref = ref_e
                    else:
                        cand_start = snapped_start
                dx_final = cand_start - dragged_orig_t

            if min_orig_t + dx_final < 0.0:
                dx_final = -min_orig_t

            dy_px = event.scenePos().y() - self._press_scene_pos.y()
            if len(self._drag_items) > 3 and abs(dy_px) < TRACK_HEIGHT * 0.75:
                dy_tracks = 0
            else:
                dy_tracks = int(round(dy_px / TRACK_HEIGHT))
            min_orig_tr = min(otr for _, _, otr in self._drag_items)
            max_orig_tr = max(otr for _, _, otr in self._drag_items)
            dy_tracks = max(-min_orig_tr, min(NUM_TRACKS - 1 - max_orig_tr, dy_tracks))

            for it, ot, otr in self._drag_items:
                it.time_sec = max(0.0, ot + dx_final)
                it.track_idx = otr + dy_tracks
                it._update_geometry(update_tooltip=False)
            view.show_snap_guide(snap_ref)

        view.selectionInfoChanged.emit()
        event.accept()

    def mouseReleaseEvent(self, event):
        view = self._timeline()
        if self._drag_mode and view is not None:
            view.hide_snap_guide()
            if self._drag_moved:
                if self._drag_mode == "move":
                    for it, _, _ in self._drag_items:
                        it._refresh_tooltip()
                else:
                    self._refresh_tooltip()
                view.commit_drag_snapshot()
                view._ensure_duration_for_clips()
                view.timelineChanged.emit()
                view.selectionInfoChanged.emit()
            else:
                view.discard_drag_snapshot()
            was_move = self._drag_mode == "move"
            self._drag_mode = None
            self._drag_moved = False
            self._drag_items = []
            self.setCursor(Qt.CursorShape.OpenHandCursor if was_move else Qt.CursorShape.SizeHorCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event):
        event.ignore()


class TrackHeaderPanel(QWidget):
    """Fixed left panel displaying live playhead timestamp + per-track Select/Start/Mute/Solo/Volume controls."""
    mixSettingsChanged = pyqtSignal()
    trackClearRequested = pyqtSignal(int)
    trackSelectAllRequested = pyqtSignal(int, bool)
    trackSetStartRequested = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(236)
        self.setStyleSheet("background-color: #0f172a; border-right: 1px solid #334155;")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Ruler corner header showing live playhead time
        corner = QFrame()
        corner.setFixedHeight(RULER_HEIGHT)
        corner.setStyleSheet("background-color: #1e293b; border-bottom: 1px solid #475569;")
        corner_lay = QHBoxLayout(corner)
        corner_lay.setContentsMargins(8, 0, 8, 0)
        corner_lay.setSpacing(4)

        lbl_pos = QLabel("위치")
        lbl_pos.setStyleSheet("color: #94a3b8; font-size: 11px; font-weight: bold; border: none;")
        self.playhead_lbl = QLabel("00:00.00")
        self.playhead_lbl.setStyleSheet(
            "color: #f8fafc; font-size: 13px; font-weight: bold; font-family: monospace; border: none;"
        )
        self.playhead_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        corner_lay.addWidget(lbl_pos)
        corner_lay.addWidget(self.playhead_lbl, stretch=1)
        layout.addWidget(corner)

        self.vol_sliders: list[QSlider] = []
        self.vol_labels: list[QLabel] = []
        self.mute_buttons: list[QPushButton] = []
        self.solo_buttons: list[QPushButton] = []

        for idx in range(NUM_TRACKS):
            row = QFrame()
            row.setFixedHeight(TRACK_HEIGHT)
            row.setStyleSheet(
                "QFrame { background-color: #111827; border-bottom: 1px solid #334155; }"
            )
            row_h = QHBoxLayout(row)
            row_h.setContentsMargins(0, 0, 6, 0)
            row_h.setSpacing(6)

            accent = QFrame()
            accent.setFixedWidth(4)
            accent.setStyleSheet(f"background-color: {TRACK_ACCENT_COLORS[idx % len(TRACK_ACCENT_COLORS)]}; border: none;")
            row_h.addWidget(accent)

            inner = QVBoxLayout()
            inner.setContentsMargins(0, 4, 0, 4)
            inner.setSpacing(2)

            top_r = QHBoxLayout()
            top_r.setContentsMargins(0, 0, 0, 0)
            top_r.setSpacing(3)
            title = QLabel(TRACK_SHORT_NAMES[idx] if idx < len(TRACK_SHORT_NAMES) else f"T{idx + 1}")
            title.setStyleSheet("color: #f1f5f9; font-size: 11px; font-weight: bold; border: none;")

            btn_sel_all = QPushButton("전체")
            btn_sel_all.setFixedHeight(18)
            btn_sel_all.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn_sel_all.setToolTip(
                f"📌 {TRACK_NAMES[idx]} 클립 전체 선택\n"
                "선택 후 아무 클립이나 좌우로 드래그하면 트랙 통째로 이동합니다.\n"
                "(Ctrl/Shift 누르고 클릭하면 다른 트랙도 함께 선택)"
            )
            btn_sel_all.setStyleSheet(
                "QPushButton { background-color: #1e293b; color: #cbd5e1; border: 1px solid #334155;"
                " border-radius: 3px; font-size: 10px; font-weight: bold; padding: 0px 5px; }"
                "QPushButton:hover { background-color: #2563eb; color: white; border-color: #60a5fa; }"
            )
            btn_sel_all.clicked.connect(
                lambda _=False, t=idx: self.trackSelectAllRequested.emit(
                    t,
                    bool(
                        QApplication.keyboardModifiers()
                        & (
                            Qt.KeyboardModifier.ControlModifier
                            | Qt.KeyboardModifier.MetaModifier
                            | Qt.KeyboardModifier.ShiftModifier
                        )
                    ),
                )
            )

            btn_set_start = QPushButton("⏱시작")
            btn_set_start.setFixedHeight(18)
            btn_set_start.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn_set_start.setToolTip(
                f"⏱️ {TRACK_NAMES[idx]} 시작 위치 정하기\n"
                "이 트랙 전체의 시작 시간(초)을 입력하거나 빨간선 위치로 한 번에 옮깁니다."
            )
            btn_set_start.setStyleSheet(
                "QPushButton { background-color: #1e293b; color: #99f6e4; border: 1px solid #334155;"
                " border-radius: 3px; font-size: 10px; font-weight: bold; padding: 0px 5px; }"
                "QPushButton:hover { background-color: #0d9488; color: white; border-color: #2dd4bf; }"
            )
            btn_set_start.clicked.connect(lambda _=False, t=idx: self.trackSetStartRequested.emit(t))

            btn_clr = QPushButton("✕")
            btn_clr.setFixedSize(16, 16)
            btn_clr.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn_clr.setToolTip(f"{TRACK_NAMES[idx]} 클립 전체 비우기")
            btn_clr.setStyleSheet(
                "QPushButton { background: transparent; color: #64748b; border: none; font-size: 10px; font-weight: bold; }"
                "QPushButton:hover { color: #f87171; }"
            )
            btn_clr.clicked.connect(lambda _=False, t=idx: self.trackClearRequested.emit(t))
            top_r.addWidget(title, stretch=1)
            top_r.addWidget(btn_sel_all)
            top_r.addWidget(btn_set_start)
            top_r.addWidget(btn_clr)
            inner.addLayout(top_r)

            bot_r = QHBoxLayout()
            bot_r.setContentsMargins(0, 0, 0, 0)
            bot_r.setSpacing(4)

            btn_m = QPushButton("M")
            btn_m.setCheckable(True)
            btn_m.setFixedSize(20, 18)
            btn_m.setToolTip(f"🔇 {TRACK_SHORT_NAMES[idx]} 음소거 (Mute)\n이 트랙 소리만 끕니다.")
            btn_m.setStyleSheet(
                "QPushButton { background-color: #1e293b; color: #94a3b8; border: 1px solid #334155; border-radius: 3px; font-size: 10px; font-weight: bold; }"
                "QPushButton:checked { background-color: #dc2626; color: white; border-color: #ef4444; }"
            )
            btn_m.toggled.connect(lambda _=False: self.mixSettingsChanged.emit())

            btn_s = QPushButton("S")
            btn_s.setCheckable(True)
            btn_s.setFixedSize(20, 18)
            btn_s.setToolTip(f"🎧 {TRACK_SHORT_NAMES[idx]} 단독 듣기 (Solo)\n이 트랙 소리만 혼자 듣습니다.")
            btn_s.setStyleSheet(
                "QPushButton { background-color: #1e293b; color: #94a3b8; border: 1px solid #334155; border-radius: 3px; font-size: 10px; font-weight: bold; }"
                "QPushButton:checked { background-color: #d97706; color: white; border-color: #f59e0b; }"
            )
            btn_s.toggled.connect(lambda _=False: self.mixSettingsChanged.emit())

            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(0, 100)
            slider.setValue(100)
            slider.setToolTip(f"🔊 {TRACK_NAMES[idx]} 트랙 볼륨 (0~100%)")

            val_lbl = QLabel("100%")
            val_lbl.setFixedWidth(34)
            val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            val_lbl.setStyleSheet("color: #cbd5e1; font-size: 11px; border: none;")

            slider.valueChanged.connect(lambda v, l=val_lbl: l.setText(f"{v}%"))
            slider.sliderReleased.connect(self.mixSettingsChanged.emit)

            bot_r.addWidget(btn_m)
            bot_r.addWidget(btn_s)
            bot_r.addWidget(slider, stretch=1)
            bot_r.addWidget(val_lbl)
            inner.addLayout(bot_r)

            row_h.addLayout(inner, stretch=1)
            layout.addWidget(row)

            self.mute_buttons.append(btn_m)
            self.solo_buttons.append(btn_s)
            self.vol_sliders.append(slider)
            self.vol_labels.append(val_lbl)

        layout.addStretch(1)

    def set_playhead_display(self, time_sec: float):
        t = max(0.0, float(time_sec))
        m = int(t // 60)
        s = t % 60.0
        self.playhead_lbl.setText(f"{m:02d}:{s:05.2f}")

    def get_track_volumes(self) -> list[float]:
        return [s.value() / 100.0 for s in self.vol_sliders]

    def get_track_muted(self) -> list[bool]:
        return [b.isChecked() for b in self.mute_buttons]

    def get_track_solo(self) -> list[bool]:
        return [b.isChecked() for b in self.solo_buttons]


class DAWTimeline(QGraphicsView):
    itemDropped = pyqtSignal(str, str, float, int)
    playheadSeek = pyqtSignal(float, bool)

    # 컨텍스트 메뉴 & 편집 시그널
    clipSplitRequested = pyqtSignal(object)                  # item (split at playhead)
    clipSplitAtTimeRequested = pyqtSignal(object, float)     # item, time_sec
    clipTrimRequested = pyqtSignal(object, str, float)       # item, "left"|"right", time_sec
    clipRestoreRequested = pyqtSignal(object)                # item
    clipFadeRequested = pyqtSignal(object, str)              # item, "in"|"out"|"clear"
    clipCopyRequested = pyqtSignal(object)                   # item (or list)
    clipDeleteRequested = pyqtSignal(object)                 # item (or list)
    clipRippleDeleteRequested = pyqtSignal(list)             # [AudioClipItem, ...]
    clipDuplicateRequested = pyqtSignal(list)                # [AudioClipItem, ...]
    alignToZeroRequested = pyqtSignal(bool)                  # selected_only
    pasteRequested = pyqtSignal(float, int)                  # time_sec, track_idx
    externalFileDropped = pyqtSignal(str, float, int)        # path, time_sec, track_idx
    timelineChanged = pyqtSignal()                           # 타임라인 변경 시 자동 믹싱 트리거
    selectionInfoChanged = pyqtSignal()
    historyChanged = pyqtSignal(bool, bool)                  # can_undo, can_redo
    playheadDisplayChanged = pyqtSignal(float)
    playPauseRequested = pyqtSignal()
    toolModeChanged = pyqtSignal(str)
    zoomChanged = pyqtSignal(int)
    bgmEightBeatRequested = pyqtSignal(object)                 # item or None
    trackSelectAllRequested = pyqtSignal(int, bool)            # track_idx, additive
    trackSetStartRequested = pyqtSignal(int)                   # track_idx
    trackMoveToPlayheadRequested = pyqtSignal(int)             # track_idx

    MAX_HISTORY = 50

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)

        self.pps = BASE_PPS
        self.playhead_time = 0.0
        self.total_duration_sec = DEFAULT_MIN_DURATION
        self.tool_mode = "select"  # "select" | "razor" | "lock"
        self.snap_enabled = True
        self._is_scrubbing = False
        self._clips_locked = False
        self._bg_items = []
        self._playhead_line = None
        self._playhead_head = None
        self._snap_guide_line = None
        self._razor_guide_line = None
        self._razor_time_label = None

        self._undo_stack: list[list[dict]] = []
        self._redo_stack: list[list[dict]] = []
        self._drag_before_snapshot: Optional[list[dict]] = None

        self._waveform_worker = WaveformLoaderThread(self)
        self._waveform_worker.waveformReady.connect(self._on_waveform_ready)
        self._waveform_worker.start()

        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)

        self._rebuild_background()
        self._build_playhead()
        self.timelineChanged.connect(self._ensure_duration_for_clips)
        self._scene.selectionChanged.connect(self.selectionInfoChanged.emit)

    def shutdown(self):
        if self._waveform_worker is not None:
            self._waveform_worker.stop()
            self._waveform_worker = None

    def _on_waveform_ready(self, abs_path: str):
        norm = os.path.abspath(abs_path)
        for item in self._scene.items():
            if isinstance(item, AudioClipItem) and os.path.abspath(item.file_path) == norm:
                item.update()

    # ── 도구 / 잠금 / 스냅 ────────────────────────────────────
    def set_tool_mode(self, mode: str):
        if mode not in ("select", "razor", "lock"):
            mode = "select"
        self.tool_mode = mode
        self._clips_locked = (mode == "lock")
        for item in self._scene.items():
            if isinstance(item, AudioClipItem):
                item.set_locked(self._clips_locked)
        if mode == "razor":
            self.viewport().setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
            self._hide_razor_guide()
        self.toolModeChanged.emit(mode)

    def set_clips_locked(self, locked: bool):
        self.set_tool_mode("lock" if locked else "select")

    def set_snap_enabled(self, enabled: bool):
        self.snap_enabled = bool(enabled)

    def selected_clips(self) -> list[AudioClipItem]:
        return [it for it in self._scene.selectedItems() if isinstance(it, AudioClipItem)]

    def all_clips(self) -> list[AudioClipItem]:
        return [it for it in self._scene.items() if isinstance(it, AudioClipItem)]

    def clips_on_track(self, track_idx: int) -> list[AudioClipItem]:
        return sorted(
            [c for c in self.all_clips() if c.track_idx == int(track_idx)],
            key=lambda c: c.time_sec,
        )

    def select_track_clips(self, track_idx: int, additive: bool = False) -> list[AudioClipItem]:
        clips = self.clips_on_track(track_idx)
        if not additive:
            self._scene.clearSelection()
        for c in clips:
            c.setSelected(True)
        self.selectionInfoChanged.emit()
        return clips

    def select_track_clips_from(self, clip: AudioClipItem) -> list[AudioClipItem]:
        clips = [
            c for c in self.clips_on_track(clip.track_idx)
            if c.time_sec >= (clip.time_sec - 1e-4)
        ]
        self._scene.clearSelection()
        for c in clips:
            c.setSelected(True)
        self.selectionInfoChanged.emit()
        return clips

    def shift_clips_to_start(
        self,
        clips: list[AudioClipItem],
        target_start_sec: float,
        push_undo: bool = True,
    ) -> float:
        valid = [c for c in clips if isinstance(c, AudioClipItem) and c.scene() is self._scene]
        if not valid:
            return 0.0
        min_t = min(c.time_sec for c in valid)
        target = max(0.0, float(target_start_sec))
        delta = target - min_t
        return self.shift_clips_by_delta(valid, delta, push_undo=push_undo)

    def shift_clips_by_delta(
        self,
        clips: list[AudioClipItem],
        delta_sec: float,
        push_undo: bool = True,
    ) -> float:
        valid = [c for c in clips if isinstance(c, AudioClipItem) and c.scene() is self._scene]
        if not valid:
            return 0.0
        min_t = min(c.time_sec for c in valid)
        delta = float(delta_sec)
        if min_t + delta < 0.0:
            delta = -min_t
        if abs(delta) < 1e-6:
            return 0.0
        if push_undo:
            self.push_undo_state()
        for c in valid:
            c.time_sec = max(0.0, round(c.time_sec + delta, 4))
            c._update_geometry(update_tooltip=True)
        self._ensure_duration_for_clips()
        self.timelineChanged.emit()
        self.selectionInfoChanged.emit()
        return delta

    # ── Undo / Redo 스냅샷 ──────────────────────────────────
    def capture_state(self) -> list[dict]:
        clips = sorted(self.all_clips(), key=lambda c: (c.track_idx, c.time_sec))
        return [c.to_dict() for c in clips]

    def _emit_history(self):
        self.historyChanged.emit(len(self._undo_stack) > 0, len(self._redo_stack) > 0)

    def push_undo_state(self, snapshot: Optional[list[dict]] = None):
        snap = snapshot if snapshot is not None else self.capture_state()
        if self._undo_stack and self._undo_stack[-1] == snap:
            return
        self._undo_stack.append(snap)
        if len(self._undo_stack) > self.MAX_HISTORY:
            self._undo_stack.pop(0)
        self._redo_stack.clear()
        self._emit_history()

    def begin_drag_snapshot(self):
        self._drag_before_snapshot = self.capture_state()

    def commit_drag_snapshot(self):
        if self._drag_before_snapshot is not None:
            after = self.capture_state()
            if after != self._drag_before_snapshot:
                self.push_undo_state(self._drag_before_snapshot)
            self._drag_before_snapshot = None

    def discard_drag_snapshot(self):
        self._drag_before_snapshot = None

    def clear_history(self):
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._drag_before_snapshot = None
        self._emit_history()

    def restore_state(self, snapshot: list[dict]):
        self.blockSignals(True)
        try:
            for item in list(self._scene.items()):
                if isinstance(item, AudioClipItem):
                    self._scene.removeItem(item)
            for c in snapshot:
                self._add_clip_internal(
                    text=c["text"],
                    file_path=c["file"],
                    time_sec=c["time"],
                    track_idx=c["track"],
                    duration_sec=c["duration"],
                    vol_db=c.get("vol", 0.0),
                    source_start_sec=c.get("source_start", 0.0),
                    source_duration_sec=c.get("source_duration", None),
                    fade_in_sec=c.get("fade_in", 0.0),
                    fade_out_sec=c.get("fade_out", 0.0),
                )
        finally:
            self.blockSignals(False)
        self._ensure_duration_for_clips()
        self.timelineChanged.emit()
        self.selectionInfoChanged.emit()

    def undo(self) -> bool:
        if not self._undo_stack:
            return False
        curr = self.capture_state()
        prev = self._undo_stack.pop()
        self._redo_stack.append(curr)
        self.restore_state(prev)
        self._emit_history()
        return True

    def redo(self) -> bool:
        if not self._redo_stack:
            return False
        curr = self.capture_state()
        nxt = self._redo_stack.pop()
        self._undo_stack.append(curr)
        self.restore_state(nxt)
        self._emit_history()
        return True

    # ── 스냅 헬퍼 ──────────────────────────────────────────
    def snap_time(
        self,
        candidate_sec: float,
        exclude_items: Optional[set] = None,
        include_grid: bool = True,
        tol_override: Optional[float] = None,
    ) -> tuple[float, Optional[float]]:
        cand = max(0.0, float(candidate_sec))
        tol = float(tol_override) if tol_override is not None else min(8.0 / max(self.pps, 1.0), 0.15)
        excl = exclude_items or set()

        anchors = [0.0, max(0.0, self.playhead_time)]
        for item in self._scene.items():
            if isinstance(item, AudioClipItem) and item not in excl:
                anchors.append(item.time_sec)
                anchors.append(item.time_sec + item.duration_sec)

        best_anchor = None
        best_dist = tol
        for a in anchors:
            d = abs(cand - a)
            if d <= best_dist:
                best_dist = d
                best_anchor = a

        if best_anchor is not None:
            return max(0.0, best_anchor), best_anchor

        if include_grid:
            if self.pps >= 160:
                grid = 0.1
            elif self.pps >= 80:
                grid = 0.25
            elif self.pps >= 40:
                grid = 0.5
            else:
                grid = 1.0
            nearest_grid = round(cand / grid) * grid
            if abs(cand - nearest_grid) <= tol:
                return max(0.0, nearest_grid), None

        return cand, None

    # ── 배경 및 눈금자 ─────────────────────────────────────
    def _clear_bg(self):
        for item in self._bg_items:
            if item.scene() is self._scene:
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
        needed_duration = int(math.ceil(needed_duration / 30.0) * 30)

        if needed_duration != self.total_duration_sec:
            self.total_duration_sec = needed_duration
            self._rebuild_background()
            self._build_playhead()

    def _rebuild_background(self):
        self._clear_bg()
        self._scene.setBackgroundBrush(QBrush(QColor("#1e293b")))

        total_w = self.total_duration_sec * self.pps
        total_h = RULER_HEIGHT + NUM_TRACKS * TRACK_HEIGHT + 8
        self._scene.setSceneRect(0, 0, total_w, total_h)

        # Ruler background bar
        ruler_bg = self._scene.addRect(
            0, 0, total_w, RULER_HEIGHT,
            QPen(QColor("#334155"), 1),
            QBrush(QColor("#0f172a")),
        )
        ruler_bg.setZValue(-2)
        self._bg_items.append(ruler_bg)

        # Track lanes (no floating labels on canvas — labels live in TrackHeaderPanel!)
        for t in range(NUM_TRACKS):
            y = t * TRACK_HEIGHT + RULER_HEIGHT
            bg_hex = TRACK_COLORS[t % len(TRACK_COLORS)]
            rect = self._scene.addRect(
                0, y, total_w, TRACK_HEIGHT,
                QPen(QColor("#334155"), 1),
                QBrush(QColor(bg_hex)),
            )
            rect.setZValue(-2)
            self._bg_items.append(rect)

        if self.pps >= 120:
            major_step, minor_step = 5, 1
        elif self.pps >= 50:
            major_step, minor_step = 5, 1
        elif self.total_duration_sec <= 1800:
            major_step, minor_step = 15, 5
        else:
            major_step, minor_step = 30, 10

        grid_pen = QPen(QColor(148, 163, 184, 28), 1)
        for i in range(0, self.total_duration_sec + 1, minor_step):
            x = i * self.pps
            if i % major_step == 0:
                tick = self._scene.addLine(x, 0, x, RULER_HEIGHT, QPen(QColor("#94a3b8"), 1))
                self._bg_items.append(tick)

                gline = self._scene.addLine(x, RULER_HEIGHT, x, total_h, grid_pen)
                gline.setZValue(-1)
                self._bg_items.append(gline)

                if i >= 60 and i % 60 == 0:
                    time_str = f"{i // 60}m"
                elif i >= 60:
                    time_str = f"{i // 60}m{i % 60}s"
                else:
                    time_str = f"{i}s"

                t_item = self._scene.addSimpleText(time_str)
                t_item.setBrush(QBrush(QColor("#cbd5e1")))
                t_item.setPos(x + 3, 4)
                font = t_item.font()
                font.setPointSize(max(7, min(9, int(self.pps / 12))))
                t_item.setFont(font)
                t_item.setZValue(-1)
                self._bg_items.append(t_item)
            else:
                tick = self._scene.addLine(x, RULER_HEIGHT - 8, x, RULER_HEIGHT, QPen(QColor("#475569"), 1))
                self._bg_items.append(tick)

    # ── 플레이헤드 & 가이드라인 ──────────────────────────────
    def _build_playhead(self):
        for attr in ("_playhead_line", "_playhead_head", "_snap_guide_line", "_razor_guide_line", "_razor_time_label"):
            old = getattr(self, attr, None)
            if old is not None and old.scene() is self._scene:
                self._scene.removeItem(old)
            setattr(self, attr, None)

        total_h = RULER_HEIGHT + NUM_TRACKS * TRACK_HEIGHT + 8
        self._playhead_line = self._scene.addLine(0, 0, 0, total_h, QPen(QColor("#ef4444"), 2))
        self._playhead_line.setZValue(100)

        head_poly = QPolygonF([QPointF(-6, 0), QPointF(6, 0), QPointF(0, 10)])
        self._playhead_head = self._scene.addPolygon(
            head_poly,
            QPen(QColor("#ffffff"), 0.8),
            QBrush(QColor("#ef4444")),
        )
        self._playhead_head.setZValue(101)

        self._snap_guide_line = self._scene.addLine(0, RULER_HEIGHT, 0, total_h, QPen(QColor("#22d3ee"), 1.5, Qt.PenStyle.DashLine))
        self._snap_guide_line.setZValue(98)
        self._snap_guide_line.setVisible(False)

        self._razor_guide_line = self._scene.addLine(0, 0, 0, total_h, QPen(QColor("#fde047"), 1.5, Qt.PenStyle.DashLine))
        self._razor_guide_line.setZValue(95)
        self._razor_guide_line.setVisible(False)

        self._razor_time_label = self._scene.addSimpleText("0.0s")
        self._razor_time_label.setBrush(QBrush(QColor("#fde047")))
        f = self._razor_time_label.font()
        f.setPointSize(8)
        f.setBold(True)
        self._razor_time_label.setFont(f)
        self._razor_time_label.setZValue(96)
        self._razor_time_label.setVisible(False)

        self.set_playhead_time(self.playhead_time)

    def set_playhead_time(self, time_sec: float, auto_scroll: bool = False):
        t = max(0.0, float(time_sec))
        self.playhead_time = t
        x = t * self.pps
        total_h = RULER_HEIGHT + NUM_TRACKS * TRACK_HEIGHT + 8
        if self._playhead_line is not None:
            self._playhead_line.setVisible(True)
            self._playhead_line.setLine(x, 0, x, total_h)
        if self._playhead_head is not None:
            self._playhead_head.setVisible(True)
            self._playhead_head.setPos(x, 0)
        self.playheadDisplayChanged.emit(t)

        if auto_scroll and self.viewport().width() > 40:
            hbar = self.horizontalScrollBar()
            vw = self.viewport().width()
            cur_left = hbar.value()
            if x > cur_left + vw * 0.85 or x < cur_left:
                hbar.setValue(max(0, int(x - vw * 0.25)))

    def show_snap_guide(self, snap_sec: Optional[float]):
        if self._snap_guide_line is None:
            return
        if snap_sec is None:
            self._snap_guide_line.setVisible(False)
        else:
            x = snap_sec * self.pps
            total_h = RULER_HEIGHT + NUM_TRACKS * TRACK_HEIGHT + 8
            self._snap_guide_line.setLine(x, RULER_HEIGHT, x, total_h)
            self._snap_guide_line.setVisible(True)

    def hide_snap_guide(self):
        if self._snap_guide_line is not None:
            self._snap_guide_line.setVisible(False)

    def _update_razor_guide(self, scene_x: float):
        if self._razor_guide_line is None or self._razor_time_label is None:
            return
        t = max(0.0, scene_x / self.pps)
        if self.snap_enabled:
            t, _ = self.snap_time(t, include_grid=False)
        x = t * self.pps
        total_h = RULER_HEIGHT + NUM_TRACKS * TRACK_HEIGHT + 8
        self._razor_guide_line.setLine(x, 0, x, total_h)
        self._razor_guide_line.setVisible(True)
        m = int(t // 60)
        s = t % 60.0
        self._razor_time_label.setText(f"✂ {m:02d}:{s:04.1f}")
        self._razor_time_label.setPos(x + 4, 14)
        self._razor_time_label.setVisible(True)

    def _hide_razor_guide(self):
        if self._razor_guide_line is not None:
            self._razor_guide_line.setVisible(False)
        if self._razor_time_label is not None:
            self._razor_time_label.setVisible(False)

    # ── 줌 ─────────────────────────────────────────────────
    def wheelEvent(self, event):
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier):
            delta = event.angleDelta().y()
            factor = 1.25 if delta > 0 else 1.0 / 1.25
            new_pps = int(round(max(8, min(400, self.pps * factor))))
            if new_pps != int(self.pps):
                self._apply_zoom(new_pps)
                self.zoomChanged.emit(new_pps)
            event.accept()
        else:
            super().wheelEvent(event)

    def _apply_zoom(self, new_pps):
        old_pps = max(self.pps, 1.0)
        vw = self.viewport().width()
        hbar = self.horizontalScrollBar()
        old_scroll = hbar.value()
        old_ph_screen_x = self.playhead_time * old_pps - old_scroll
        keep_ph = (vw > 40) and (0 <= old_ph_screen_x <= vw)
        old_center_sec = (old_scroll + vw * 0.5) / old_pps if vw > 0 else 0.0

        self.pps = max(8, min(400, float(new_pps)))
        self._rebuild_background()
        for item in self._scene.items():
            if isinstance(item, AudioClipItem):
                item.rescale(self.pps)
        self._build_playhead()
        if vw > 0:
            if keep_ph:
                new_scroll = max(0, int(self.playhead_time * self.pps - old_ph_screen_x))
                hbar.setValue(new_scroll)
            elif old_center_sec > 0:
                new_scroll = max(0, int(old_center_sec * self.pps - vw * 0.5))
                hbar.setValue(new_scroll)

    def zoom_to_playhead(self, target_pps: int = 180) -> int:
        target = max(8, min(400, int(target_pps)))
        self._apply_zoom(target)
        vw = max(200, self.viewport().width())
        new_scroll = max(0, int(self.playhead_time * self.pps - vw * 0.5))
        self.horizontalScrollBar().setValue(new_scroll)
        self.zoomChanged.emit(target)
        return target

    def fit_to_view(self) -> int:
        clips = self.all_clips()
        if not clips:
            self._apply_zoom(BASE_PPS)
            self.zoomChanged.emit(BASE_PPS)
            return BASE_PPS
        max_end = max(c.time_sec + c.duration_sec for c in clips)
        vw = max(400, self.viewport().width() - 40)
        target_pps = int(round(max(8.0, min(200.0, vw / max(max_end, 10.0)))))
        self._apply_zoom(target_pps)
        self.horizontalScrollBar().setValue(0)
        self.zoomChanged.emit(target_pps)
        return target_pps

    # ── 드래그 앤 드롭 (보관함 클립 & 외부 오디오 파일) ─────
    def dragEnterEvent(self, event):
        mime = event.mimeData()
        if mime.hasFormat("application/x-audio-clip"):
            event.acceptProposedAction()
            return
        if mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile() and url.toLocalFile().lower().endswith(AUDIO_EXTENSIONS):
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        mime = event.mimeData()
        if mime.hasFormat("application/x-audio-clip") or mime.hasUrls():
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event):
        mime = event.mimeData()
        pos = self.mapToScene(event.position().toPoint())
        time_sec = max(0.0, pos.x() / self.pps)
        if self.snap_enabled:
            time_sec, _ = self.snap_time(time_sec)
        track_idx = int((pos.y() - RULER_HEIGHT) / TRACK_HEIGHT)
        track_idx = max(0, min(NUM_TRACKS - 1, track_idx))

        if mime.hasFormat("application/x-audio-clip"):
            raw = mime.data("application/x-audio-clip").data().decode("utf-8")
            text, file_path = raw.split("|||", 1)
            self.itemDropped.emit(text, file_path, time_sec, track_idx)
            event.acceptProposedAction()
            return

        if mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    path = url.toLocalFile()
                    if path.lower().endswith(AUDIO_EXTENSIONS):
                        self.externalFileDropped.emit(path, time_sec, track_idx)
            event.acceptProposedAction()
            return

        super().dropEvent(event)

    # ── 클립 CRUD / 직렬화 ──────────────────────────────────
    def _add_clip_internal(
        self,
        text: str,
        file_path: str,
        time_sec: float,
        track_idx: int,
        duration_sec: float,
        vol_db: float = 0.0,
        source_start_sec: float = 0.0,
        source_duration_sec: Optional[float] = None,
        fade_in_sec: float = 0.0,
        fade_out_sec: float = 0.0,
    ) -> AudioClipItem:
        item = AudioClipItem(
            text=text,
            file_path=file_path,
            duration_sec=duration_sec,
            track_idx=track_idx,
            time_sec=time_sec,
            pps=self.pps,
            vol_db=vol_db,
            locked=self._clips_locked,
            source_start_sec=source_start_sec,
            source_duration_sec=source_duration_sec,
            fade_in_sec=fade_in_sec,
            fade_out_sec=fade_out_sec,
        )
        self._scene.addItem(item)
        if self._waveform_worker is not None and file_path:
            self._waveform_worker.request(file_path)
        return item

    def add_clip(
        self,
        text: str,
        file_path: str,
        time_sec: float,
        track_idx: int,
        duration_sec: float,
        vol_db: float = 0.0,
        source_start_sec: float = 0.0,
        source_duration_sec: Optional[float] = None,
        fade_in_sec: float = 0.0,
        fade_out_sec: float = 0.0,
    ) -> AudioClipItem:
        item = self._add_clip_internal(
            text=text,
            file_path=file_path,
            time_sec=time_sec,
            track_idx=track_idx,
            duration_sec=duration_sec,
            vol_db=vol_db,
            source_start_sec=source_start_sec,
            source_duration_sec=source_duration_sec,
            fade_in_sec=fade_in_sec,
            fade_out_sec=fade_out_sec,
        )
        if not self.signalsBlocked():
            self._ensure_duration_for_clips()
            self.timelineChanged.emit()
        return item

    def get_timeline_data(self) -> list[dict]:
        data = []
        for item in self._scene.items():
            if isinstance(item, AudioClipItem):
                data.append(item.to_dict())
        return data

    def clear_track(self, track_idx: int):
        clips = [it for it in self._scene.items() if isinstance(it, AudioClipItem) and it.track_idx == track_idx]
        if not clips:
            return
        self.push_undo_state()
        for item in clips:
            self._scene.removeItem(item)
        self._ensure_duration_for_clips()
        self.timelineChanged.emit()
        self.selectionInfoChanged.emit()

    def clear_all(self):
        changed = False
        for item in list(self._scene.items()):
            if isinstance(item, AudioClipItem):
                self._scene.removeItem(item)
                changed = True
        self.total_duration_sec = DEFAULT_MIN_DURATION
        self.playhead_time = 0.0
        self._rebuild_background()
        self._build_playhead()
        if changed and not self.signalsBlocked():
            self.timelineChanged.emit()
        self.selectionInfoChanged.emit()

    # ── 마우스 이벤트 (플레이헤드 이동 / 가위 / 박스선택) ─────
    def mousePressEvent(self, event):
        pos = self.mapToScene(event.pos())
        if event.button() == Qt.MouseButton.LeftButton:
            # 1) 눈금자 영역 또는 클립 잠금 상태에서는 플레이헤드 스크러빙
            if pos.y() <= RULER_HEIGHT or self.tool_mode == "lock" or self._clips_locked:
                time_sec = max(0.0, pos.x() / self.pps)
                self._is_scrubbing = True
                self.set_playhead_time(time_sec)
                self.playheadSeek.emit(time_sec, False)
                event.accept()
                return

            # 2) 가위 모드: 클립 위라면 AudioClipItem.mousePressEvent가 처리, 빈 공간은 플레이헤드 이동
            item = self.itemAt(event.pos())
            is_clip = isinstance(item, AudioClipItem)
            if self.tool_mode == "razor":
                if is_clip:
                    super().mousePressEvent(event)
                    return
                time_sec = max(0.0, pos.x() / self.pps)
                self.set_playhead_time(time_sec)
                self.playheadSeek.emit(time_sec, True)
                event.accept()
                return

            # 3) 선택 모드에서 클립 위 클릭
            if is_clip:
                super().mousePressEvent(event)
                return

            # 4) 빈 공간 + Shift -> 드래그 박스 다중 선택
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
                super().mousePressEvent(event)
                return

            # 5) 빈 공간 일반 클릭 -> 선택 해제 + 플레이헤드 스크러빙
            self._scene.clearSelection()
            time_sec = max(0.0, pos.x() / self.pps)
            self._is_scrubbing = True
            self.set_playhead_time(time_sec)
            self.playheadSeek.emit(time_sec, False)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        pos = self.mapToScene(event.pos())
        if self._is_scrubbing:
            time_sec = max(0.0, pos.x() / self.pps)
            self.set_playhead_time(time_sec)
            self.playheadSeek.emit(time_sec, False)
        elif self.tool_mode == "razor":
            self._update_razor_guide(pos.x())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.dragMode() == QGraphicsView.DragMode.RubberBandDrag:
            super().mouseReleaseEvent(event)
            self.setDragMode(QGraphicsView.DragMode.NoDrag)
            self.selectionInfoChanged.emit()
            return
        if self._is_scrubbing:
            pos = self.mapToScene(event.pos())
            time_sec = max(0.0, pos.x() / self.pps)
            self.set_playhead_time(time_sec)
            self.playheadSeek.emit(time_sec, True)
            self._is_scrubbing = False
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event):
        self._hide_razor_guide()
        super().leaveEvent(event)

    # ── 단축키 (Space, S, V, C, Del, Ctrl+Z/Y/C/V/D/A, 방향키) ─
    def keyPressEvent(self, event):
        key = event.key()
        mods = event.modifiers()
        ctrl = bool(mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier))
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)

        if key == Qt.Key.Key_Space and not ctrl:
            self.playPauseRequested.emit()
            event.accept()
            return
        if ctrl and key == Qt.Key.Key_Z:
            if shift:
                self.redo()
            else:
                self.undo()
            event.accept()
            return
        if ctrl and key == Qt.Key.Key_Y:
            self.redo()
            event.accept()
            return
        if ctrl and key == Qt.Key.Key_A:
            for c in self.all_clips():
                c.setSelected(True)
            self.selectionInfoChanged.emit()
            event.accept()
            return
        if ctrl and key == Qt.Key.Key_C:
            sel = self.selected_clips()
            if sel:
                self.clipCopyRequested.emit(sel if len(sel) > 1 else sel[0])
            event.accept()
            return
        if ctrl and key == Qt.Key.Key_V:
            sel = self.selected_clips()
            target_tr = sel[0].track_idx if sel else 0
            self.pasteRequested.emit(max(0.0, self.playhead_time), target_tr)
            event.accept()
            return
        if ctrl and key == Qt.Key.Key_B:
            sel = self.selected_clips()
            self.clipSplitRequested.emit(sel if len(sel) > 1 else (sel[0] if sel else None))
            event.accept()
            return
        if ctrl and key == Qt.Key.Key_D:
            sel = self.selected_clips()
            if sel:
                if shift:
                    self.clipRippleDeleteRequested.emit(sel)
                else:
                    self.clipDeleteRequested.emit(sel if len(sel) > 1 else sel[0])
            event.accept()
            return
        if ctrl and key == Qt.Key.Key_R:
            sel = self.selected_clips()
            if sel:
                self.clipDuplicateRequested.emit(sel)
            event.accept()
            return

        if not ctrl:
            if key == Qt.Key.Key_V:
                self.set_tool_mode("select")
                event.accept()
                return
            if key == Qt.Key.Key_C:
                self.set_tool_mode("razor")
                event.accept()
                return
            if key == Qt.Key.Key_S:
                sel = self.selected_clips()
                if sel:
                    self.clipSplitRequested.emit(sel if len(sel) > 1 else sel[0])
                else:
                    self.clipSplitRequested.emit(None)
                event.accept()
                return
            if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
                sel = self.selected_clips()
                if sel:
                    if shift:
                        self.clipRippleDeleteRequested.emit(sel)
                    else:
                        self.clipDeleteRequested.emit(sel if len(sel) > 1 else sel[0])
                event.accept()
                return
            if key in (Qt.Key.Key_BracketLeft, Qt.Key.Key_BracketRight):
                step = 0.5 if shift else (0.02 if alt else 0.1)
                delta = -step if key == Qt.Key.Key_BracketLeft else step
                new_t = max(0.0, self.playhead_time + delta)
                self.set_playhead_time(new_t)
                self.playheadSeek.emit(new_t, True)
                event.accept()
                return
            if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
                new_pps = min(400, int(round(self.pps * 1.25)))
                self._apply_zoom(new_pps)
                self.zoomChanged.emit(new_pps)
                event.accept()
                return
            if key == Qt.Key.Key_Minus:
                new_pps = max(8, int(round(self.pps / 1.25)))
                self._apply_zoom(new_pps)
                self.zoomChanged.emit(new_pps)
                event.accept()
                return
            if key == Qt.Key.Key_0:
                self.fit_to_view()
                event.accept()
                return
            if key == Qt.Key.Key_Home:
                self.set_playhead_time(0.0)
                self.playheadSeek.emit(0.0, True)
                event.accept()
                return
            if key == Qt.Key.Key_Escape:
                self._scene.clearSelection()
                if self.tool_mode == "razor":
                    self.set_tool_mode("select")
                self.selectionInfoChanged.emit()
                event.accept()
                return
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                step = 1.0 if shift else (0.02 if alt else 0.1)
                delta = -step if key == Qt.Key.Key_Left else step
                sel = self.selected_clips()
                if sel and not self._clips_locked:
                    snap_before = self.capture_state()
                    min_t = min(c.time_sec for c in sel)
                    if min_t + delta < 0.0:
                        delta = -min_t
                    if abs(delta) > 1e-6:
                        for c in sel:
                            c.time_sec = max(0.0, c.time_sec + delta)
                            c._update_geometry()
                        self.push_undo_state(snap_before)
                        self._ensure_duration_for_clips()
                        self.timelineChanged.emit()
                        self.selectionInfoChanged.emit()
                else:
                    new_t = max(0.0, self.playhead_time + delta)
                    self.set_playhead_time(new_t)
                    self.playheadSeek.emit(new_t, True)
                event.accept()
                return

        super().keyPressEvent(event)

    # ── 컨텍스트 메뉴 ────────────────────────────────────────
    @staticmethod
    def _fmt_sec(sec: float) -> str:
        t = max(0.0, float(sec))
        m = int(t // 60)
        s = t % 60.0
        return f"{m:02d}:{s:04.1f}"

    def contextMenuEvent(self, event):
        pos = event.pos()
        scene_pos = self.mapToScene(pos)
        click_time = max(0.0, scene_pos.x() / self.pps)
        item = self._scene.itemAt(scene_pos, self.transform())
        if item and not isinstance(item, AudioClipItem) and isinstance(item.parentItem(), AudioClipItem):
            item = item.parentItem()

        menu = QMenu(self)

        if isinstance(item, AudioClipItem):
            if not item.isSelected():
                self._scene.clearSelection()
                item.setSelected(True)
            selected = self.selected_clips() or [item]

            ph_inside = (item.time_sec + 0.05) < self.playhead_time < (item.time_sec + item.duration_sec - 0.05)
            click_inside = (item.time_sec + 0.05) < click_time < (item.time_sec + item.duration_sec - 0.05)

            act_split_ph = menu.addAction(f"✂️ 빨간선({self._fmt_sec(self.playhead_time)})에서 자르기 (Ctrl+B / S)")
            act_split_ph.setEnabled(ph_inside)

            act_split_click = menu.addAction(f"✂️ 클릭 위치({self._fmt_sec(click_time)})에서 바로 자르기")
            act_split_click.setEnabled(click_inside)

            act_trim_left = menu.addAction("⟸ 빨간선 앞부분 잘라내고 버리기")
            act_trim_left.setEnabled(ph_inside)

            act_trim_right = menu.addAction("⟹ 빨간선 뒷부분 잘라내고 버리기")
            act_trim_right.setEnabled(ph_inside)

            menu.addSeparator()
            act_fadein = menu.addAction("↗️ 페이드 인 (1초) 적용")
            act_fadeout = menu.addAction("↘️ 페이드 아웃 (1초) 적용")
            act_fadeclear = menu.addAction("✖️ 페이드 해제")
            act_fadeclear.setEnabled(item.fade_in_sec > 0.01 or item.fade_out_sec > 0.01)

            menu.addSeparator()
            act_bgm_8beat = menu.addAction("🥁 이 브금 속도에 맞춰 끝까지 8박자 구령 넣기")

            menu.addSeparator()
            tr_label = TRACK_SHORT_NAMES[item.track_idx] if item.track_idx < len(TRACK_SHORT_NAMES) else f"T{item.track_idx + 1}"
            act_sel_track = menu.addAction(f"📌 이 트랙 전체 선택 ({tr_label})")
            act_sel_after = menu.addAction("➡️ 이 클립부터 뒤쪽 전체 선택 (같은 트랙)")
            act_track_start = menu.addAction(f"⏱️ {tr_label} 시작 위치 정하기...")
            act_track_to_ph = menu.addAction(f"📍 {tr_label} 전체를 빨간선({self._fmt_sec(self.playhead_time)})으로 이동")

            menu.addSeparator()
            act_align_zero = menu.addAction("⏮️ 0초로 당기기")
            act_restore = menu.addAction("↩️ 잘린 원본 길이 복원")
            act_restore.setEnabled(item.is_trimmed())

            menu.addSeparator()
            act_copy = menu.addAction("📋 복사 (Ctrl+C)")
            act_dup = menu.addAction("📑 바로 뒤에 복제 (Ctrl+R)")
            act_del = menu.addAction("🗑️ 삭제 (Ctrl+D / Del)")
            act_ripple = menu.addAction("⬅️ 삭제 후 뒤 클립 앞으로 당기기 (Shift+Del)")

            action = menu.exec(event.globalPos())
            if action is None:
                return
            if action == act_split_ph:
                self.clipSplitAtTimeRequested.emit(item, self.playhead_time)
            elif action == act_split_click:
                self.clipSplitAtTimeRequested.emit(item, click_time)
            elif action == act_trim_left:
                self.clipTrimRequested.emit(item, "left", self.playhead_time)
            elif action == act_trim_right:
                self.clipTrimRequested.emit(item, "right", self.playhead_time)
            elif action == act_fadein:
                self.clipFadeRequested.emit(item, "in")
            elif action == act_fadeout:
                self.clipFadeRequested.emit(item, "out")
            elif action == act_fadeclear:
                self.clipFadeRequested.emit(item, "clear")
            elif action == act_bgm_8beat:
                self.bgmEightBeatRequested.emit(item)
            elif action == act_sel_track:
                self.trackSelectAllRequested.emit(item.track_idx, False)
            elif action == act_sel_after:
                self.select_track_clips_from(item)
            elif action == act_track_start:
                self.trackSetStartRequested.emit(item.track_idx)
            elif action == act_track_to_ph:
                self.trackMoveToPlayheadRequested.emit(item.track_idx)
            elif action == act_align_zero:
                self.alignToZeroRequested.emit(True)
            elif action == act_restore:
                self.clipRestoreRequested.emit(item)
            elif action == act_copy:
                self.clipCopyRequested.emit(selected if len(selected) > 1 else item)
            elif action == act_dup:
                self.clipDuplicateRequested.emit(selected)
            elif action == act_del:
                self.clipDeleteRequested.emit(selected if len(selected) > 1 else item)
            elif action == act_ripple:
                self.clipRippleDeleteRequested.emit(selected)
        else:
            track_idx = int((scene_pos.y() - RULER_HEIGHT) / TRACK_HEIGHT)
            track_idx = max(0, min(NUM_TRACKS - 1, track_idx))
            tr_label = TRACK_SHORT_NAMES[track_idx] if track_idx < len(TRACK_SHORT_NAMES) else f"T{track_idx + 1}"
            has_tr_clips = len(self.clips_on_track(track_idx)) > 0

            act_move_ph = menu.addAction(f"📍 빨간선 여기로 이동 ({self._fmt_sec(click_time)})")
            act_paste = menu.addAction("📋 여기에 붙여넣기 (Ctrl+V)")
            menu.addSeparator()
            act_sel_track = menu.addAction(f"📌 이 트랙 전체 선택 ({tr_label})")
            act_sel_track.setEnabled(has_tr_clips)
            act_track_start = menu.addAction(f"⏱️ {tr_label} 시작 위치 정하기...")
            act_track_start.setEnabled(has_tr_clips)
            act_track_to_ph = menu.addAction(f"📍 {tr_label} 전체를 빨간선({self._fmt_sec(self.playhead_time)})으로 이동")
            act_track_to_ph.setEnabled(has_tr_clips)
            menu.addSeparator()
            act_align_all = menu.addAction("⏮️ 전체 클립 앞 빈 공간 없애기 (0초로 정렬)")
            act_align_all.setEnabled(len(self.all_clips()) > 0)

            action = menu.exec(event.globalPos())
            if action is None:
                return
            if action == act_move_ph:
                self.set_playhead_time(click_time)
                self.playheadSeek.emit(click_time, True)
            elif action == act_paste:
                self.pasteRequested.emit(click_time, track_idx)
            elif action == act_sel_track:
                self.trackSelectAllRequested.emit(track_idx, False)
            elif action == act_track_start:
                self.trackSetStartRequested.emit(track_idx)
            elif action == act_track_to_ph:
                self.trackMoveToPlayheadRequested.emit(track_idx)
            elif action == act_align_all:
                self.alignToZeroRequested.emit(False)


class AssetListWidget(QListWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)

    def startDrag(self, supportedActions):
        item = self.currentItem()
        if not item:
            return
        drag = QDrag(self)
        mime_data = QMimeData()
        text = item.text()
        file_path = item.data(Qt.ItemDataRole.UserRole)
        mime_data.setData(
            "application/x-audio-clip",
            f"{text}|||{file_path}".encode("utf-8"),
        )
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
