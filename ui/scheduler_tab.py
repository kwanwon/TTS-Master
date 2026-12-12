import os
import json
import pygame
import re
import uuid
import tempfile
import traceback
from datetime import datetime
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QListWidget, QListWidgetItem,
    QTabWidget, QTabBar, QGroupBox, QLabel, QSlider, QTableWidget, QTableWidgetItem, QCheckBox,
    QComboBox, QHeaderView, QMenu, QInputDialog, QMessageBox, QFileDialog, QTimeEdit,
    QSplitter, QApplication, QDialog, QPlainTextEdit, QSizePolicy
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QTimer, QTime, QUrl, QMimeData
from PyQt6.QtGui import QAction, QKeySequence, QColor, QDropEvent, QDragEnterEvent, QDragMoveEvent, QBrush, QDrag, QFont

SCHEDULER_LOG_PATH = os.path.join("projects", "scheduler.log")


def _log_scheduler(msg: str):
    """Append timestamped scheduler event/error message to projects/scheduler.log."""
    try:
        os.makedirs("projects", exist_ok=True)
        if os.path.exists(SCHEDULER_LOG_PATH) and os.path.getsize(SCHEDULER_LOG_PATH) > 2 * 1024 * 1024:
            with open(SCHEDULER_LOG_PATH, "r", encoding="utf-8", errors="ignore") as rf:
                tail = rf.readlines()[-1000:]
            with open(SCHEDULER_LOG_PATH, "w", encoding="utf-8") as wf:
                wf.write("... (이전 로그 자동 정리됨) ...\n")
                wf.writelines(tail)
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] {msg}\n"
        with open(SCHEDULER_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


def ensure_scheduler_mixer():
    """Ensure pygame.mixer is initialized with >=12 channels and 0..5 reserved for sessions."""
    if not pygame.mixer.get_init():
        pygame.mixer.init()
    if pygame.mixer.get_num_channels() < 12:
        pygame.mixer.set_num_channels(12)
    pygame.mixer.set_reserved(6)


class PlaybackThread(QThread):
    item_playing = pyqtSignal(int, int)       # (run_id, index)
    item_skipped = pyqtSignal(int, int, str)  # (run_id, index, reason)
    playback_error = pyqtSignal(int, str)     # (run_id, error_msg)
    playback_finished = pyqtSignal(int)       # (run_id)

    def __init__(
        self,
        items,
        start_index=0,
        repeat=False,
        channel_id=0,
        run_id=0,
        session_name="",
        initial_volume=1.0,
        parent=None,
    ):
        super().__init__(parent)
        self.items = items  # List of dicts: {'path': path, 'delay': delay}
        self.start_index = start_index
        self.repeat = repeat
        self.channel_id = channel_id
        self.run_id = run_id
        self.session_name = session_name or f"수련{channel_id + 1}"
        self.initial_volume = max(0.0, min(1.0, float(initial_volume)))
        self._is_paused = False
        self._is_stopped = False

    def is_paused(self) -> bool:
        return self._is_paused

    def _decode_sound(self, path: str):
        """Load audio as pygame Sound; fallback to pydub WAV decode if SDL_mixer cannot load it."""
        tmp_wav = None
        try:
            sound = pygame.mixer.Sound(path)
            if sound.get_length() > 0.0:
                return sound, None, None
        except Exception as pg_err:
            last_err = pg_err
        else:
            last_err = ValueError("오디오 길이가 0초입니다")

        try:
            from pydub import AudioSegment
            seg = AudioSegment.from_file(path)
            if len(seg) <= 0:
                return None, None, "빈 오디오 파일(0ms)"
            tmp_wav = os.path.join(tempfile.gettempdir(), f"sched_play_{uuid.uuid4().hex[:8]}.wav")
            seg.export(tmp_wav, format="wav")
            sound = pygame.mixer.Sound(tmp_wav)
            return sound, tmp_wav, None
        except Exception as decode_err:
            if tmp_wav and os.path.exists(tmp_wav):
                try:
                    os.remove(tmp_wav)
                except Exception:
                    pass
            return None, None, f"{last_err} / pydub: {decode_err}"

    def run(self):
        try:
            ensure_scheduler_mixer()
            channel = pygame.mixer.Channel(self.channel_id)
            channel.set_volume(self.initial_volume)

            while not self._is_stopped:
                for i in range(self.start_index, len(self.items)):
                    if self._is_stopped:
                        break

                    item = self.items[i]
                    path = item.get('path', '')
                    delay = float(item.get('delay', 0.0) or 0.0)

                    if not path or not os.path.exists(path):
                        _log_scheduler(f"[{self.session_name}] 파일 없음 건너뜀 (#{i + 1}): {path}")
                        self.item_skipped.emit(self.run_id, i, "파일 없음")
                        continue

                    self.item_playing.emit(self.run_id, i)

                    sound, tmp_wav, decode_err = self._decode_sound(path)
                    if sound is None:
                        _log_scheduler(f"[{self.session_name}] 오디오 디코딩 실패 (#{i + 1}): {path} | {decode_err}")
                        self.item_skipped.emit(self.run_id, i, f"디코딩 실패: {decode_err}")
                        continue

                    try:
                        if not pygame.mixer.get_init():
                            ensure_scheduler_mixer()
                        channel = pygame.mixer.Channel(self.channel_id)
                        channel.set_volume(self.initial_volume)
                        channel.play(sound)

                        # Recover SDL audio stream if device changed / driver halted while no other session plays
                        if not channel.get_busy() and sound.get_length() >= 0.3 and not self._is_stopped:
                            _log_scheduler(
                                f"[{self.session_name}] SDL 채널 재생 시작 실패 — 오디오 복구 시도 ({os.path.basename(path)})"
                            )
                            other_busy = any(
                                pygame.mixer.Channel(cid).get_busy()
                                for cid in range(6)
                                if cid != self.channel_id
                            )
                            if not other_busy:
                                try:
                                    pygame.mixer.quit()
                                except Exception:
                                    pass
                                ensure_scheduler_mixer()
                                reload_target = tmp_wav if (tmp_wav and os.path.exists(tmp_wav)) else path
                                try:
                                    sound = pygame.mixer.Sound(reload_target)
                                except Exception:
                                    pass
                                channel = pygame.mixer.Channel(self.channel_id)
                                channel.set_volume(self.initial_volume)
                                channel.play(sound)

                            if not channel.get_busy() and not self._is_stopped:
                                err_msg = (
                                    f"[{self.session_name}] 오디오 출력 실패 ({os.path.basename(path)}) "
                                    f"— 상단 '🔊 오디오 재연결'을 눌러주세요."
                                )
                                _log_scheduler(err_msg)
                                self.playback_error.emit(self.run_id, err_msg)

                        paused_applied = False
                        while channel.get_busy() or self._is_paused:
                            if self._is_stopped:
                                channel.stop()
                                break
                            if self._is_paused:
                                if not paused_applied:
                                    channel.pause()
                                    paused_applied = True
                                self.msleep(50)
                                continue
                            if paused_applied:
                                channel.unpause()
                                paused_applied = False
                            self.msleep(50)
                    finally:
                        if tmp_wav and os.path.exists(tmp_wav):
                            try:
                                os.remove(tmp_wav)
                            except Exception:
                                pass

                    if self._is_stopped:
                        break

                    # Handle delay in 50ms increments so stop/pause remain immediate
                    delay_ms = int(delay * 1000)
                    waited = 0
                    while waited < delay_ms:
                        if self._is_stopped:
                            break
                        if self._is_paused:
                            while self._is_paused and not self._is_stopped:
                                self.msleep(50)
                            continue
                        self.msleep(50)
                        waited += 50

                if not self.repeat or self._is_stopped:
                    break
                self.start_index = 0  # If repeating, start from beginning
        except Exception as exc:
            _log_scheduler(f"[{self.session_name}] 재생 스레드 예외: {exc}\n{traceback.format_exc()}")
            self.playback_error.emit(self.run_id, f"[{self.session_name}] 재생 오류: {exc}")
        finally:
            self.playback_finished.emit(self.run_id)

    def pause(self):
        self._is_paused = not self._is_paused

    def stop(self):
        self._is_stopped = True
        self._is_paused = False

class HoverTabBar(QTabBar):
    """드래그 중에 탭 바 위에 마우스를 350ms 올리면 해당 탭으로 자동 스위칭"""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(350)
        self._hover_index = -1
        self._hover_timer.timeout.connect(self._on_hover_timeout)

    def _on_hover_timeout(self):
        if self._hover_index >= 0:
            parent_tab = self.parent()
            if isinstance(parent_tab, QTabWidget):
                parent_tab.setCurrentIndex(self._hover_index)

    def dragEnterEvent(self, event: QDragEnterEvent):
        event.acceptProposedAction()
        event.accept()

    def dragMoveEvent(self, event: QDragMoveEvent):
        pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
        idx = self.tabAt(pos)
        if idx >= 0 and idx != self.currentIndex():
            if idx != self._hover_index:
                self._hover_index = idx
                self._hover_timer.start()
        else:
            self._hover_timer.stop()
            self._hover_index = -1
        event.acceptProposedAction()
        event.accept()

    def dragLeaveEvent(self, event):
        self._hover_timer.stop()
        self._hover_index = -1


class AudioPlaylistWidget(QListWidget):
    total_time_changed = pyqtSignal()
    
    def __init__(self, session_name="수련1", scheduler_tab=None, parent=None):
        super().__init__(parent)
        self.session_name = session_name
        self.scheduler_tab = scheduler_tab
        
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QListWidget.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.setAlternatingRowColors(False)
        self.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        
        # 적당하고 쾌적한 컴팩트 크기 (높이 30px, 폰트 13px)
        self.setStyleSheet("""
            QListWidget {
                background-color: #1a1e24;
                border: 2px solid #30363d;
                border-radius: 8px;
                padding: 4px;
                font-size: 13px;
                color: #f0f6fc;
            }
            QListWidget::item {
                min-height: 28px;
                height: 30px;
                padding: 2px 10px;
                margin: 2px 2px;
                border-radius: 5px;
                background-color: #242933;
                border: 1px solid #323b47;
                color: #f0f6fc;
                font-size: 13px;
                font-weight: 500;
            }
            QListWidget::item:hover {
                background-color: #2f3846;
                border: 1px solid #58a6ff;
                color: #ffffff;
            }
            QListWidget::item:selected {
                background-color: #1f6feb;
                border: 1px solid #79c0ff;
                color: #ffffff;
                font-weight: bold;
            }
        """)
        
        self.undo_stack = []
        self.clipboard = []
        
        self.itemDoubleClicked.connect(self.edit_delay)

    def mousePressEvent(self, event):
        # 빈 공간을 클릭했을 때 선택 해제 -> 전체 재생 모드로 전환!
        pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
        item = self.itemAt(pos)
        if not item:
            self.clearSelection()
            self.setCurrentItem(None)
        super().mousePressEvent(event)
        
    def startDrag(self, supportedActions):
        selected = self.selectedItems()
        if not selected:
            return
            
        items_payload = []
        for item in selected:
            data = item.data(Qt.ItemDataRole.UserRole)
            if data:
                items_payload.append(dict(data))
                
        mime = QMimeData()
        mime.setData("application/x-aimaster-playlist-items", json.dumps(items_payload).encode("utf-8"))
        
        # OS 호환용 URLs 첨부
        urls = [QUrl.fromLocalFile(d['path']) for d in items_payload if os.path.exists(d.get('path', ''))]
        if urls:
            mime.setUrls(urls)
            
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.MoveAction | Qt.DropAction.CopyAction)

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls() or event.mimeData().hasFormat("application/x-aimaster-playlist-items") or isinstance(event.source(), AudioPlaylistWidget):
            event.acceptProposedAction()
            event.accept()
        else:
            super().dragEnterEvent(event)
            
    def dragMoveEvent(self, event: QDragMoveEvent):
        # [오토 스크롤] 드래그 중 창 상단/하단 가장자리에 마우스가 오면 자동으로 스크롤
        pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
        viewport_h = self.viewport().height()
        margin = 40
        scroll_bar = self.verticalScrollBar()
        
        if pos.y() < margin:
            speed = max(4, int((margin - pos.y()) / 2))
            scroll_bar.setValue(scroll_bar.value() - speed)
        elif pos.y() > viewport_h - margin:
            speed = max(4, int((pos.y() - (viewport_h - margin)) / 2))
            scroll_bar.setValue(scroll_bar.value() + speed)

        if event.mimeData().hasUrls():
            event.setDropAction(Qt.DropAction.CopyAction)
            event.acceptProposedAction()
            event.accept()
        elif event.mimeData().hasFormat("application/x-aimaster-playlist-items") or isinstance(event.source(), AudioPlaylistWidget):
            event.setDropAction(Qt.DropAction.MoveAction)
            event.acceptProposedAction()
            event.accept()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent):
        pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
        target_item = self.itemAt(pos)
        drop_row = self.row(target_item) if target_item else self.count()
        if drop_row < 0:
            drop_row = self.count()

        # 1. 수련 리스트 간 및 동일 리스트 내부 드래그 앤 드롭 이동
        if event.mimeData().hasFormat("application/x-aimaster-playlist-items") or isinstance(event.source(), AudioPlaylistWidget):
            items_payload = []
            if event.mimeData().hasFormat("application/x-aimaster-playlist-items"):
                try:
                    raw = event.mimeData().data("application/x-aimaster-playlist-items").data()
                    items_payload = json.loads(raw.decode("utf-8"))
                except Exception:
                    pass
                    
            source_widget = event.source()
            if not items_payload and isinstance(source_widget, AudioPlaylistWidget):
                items_payload = [item.data(Qt.ItemDataRole.UserRole) for item in source_widget.selectedItems() if item.data(Qt.ItemDataRole.UserRole)]

            if items_payload:
                if source_widget == self:
                    # 동일 위젯 내부 순서 재배치
                    selected_rows = sorted([self.row(item) for item in self.selectedItems()], reverse=True)
                    for r in selected_rows:
                        self.takeItem(r)
                        if r < drop_row:
                            drop_row -= 1
                    drop_row = max(0, min(drop_row, self.count()))
                    for i, data in enumerate(items_payload):
                        self.insert_audio_file(drop_row + i, data['path'], data.get('delay', 0.0))
                else:
                    # 다른 수련 위젯에서 드롭 (수련1,2 -> 수련3,4 등 교차 이동)
                    if isinstance(source_widget, AudioPlaylistWidget):
                        selected_rows = sorted([source_widget.row(item) for item in source_widget.selectedItems()], reverse=True)
                        for r in selected_rows:
                            source_widget.takeItem(r)
                        source_widget.total_time_changed.emit()

                    drop_row = max(0, min(drop_row, self.count()))
                    for i, data in enumerate(items_payload):
                        self.insert_audio_file(drop_row + i, data['path'], data.get('delay', 0.0))

                self.total_time_changed.emit()
                event.acceptProposedAction()
                event.accept()
                return

        # 2. OS 파일 탐색기(Finder)에서 음원 파일 및 폴더 드래그 앤 드롭
        if event.mimeData().hasUrls():
            audio_exts = ('.mp3', '.wav', '.ogg', '.m4a', '.aac', '.flac', '.wma')
            dropped_paths = []
            for url in event.mimeData().urls():
                p = url.toLocalFile()
                if not p:
                    continue
                if os.path.isdir(p):
                    # 폴더 드롭 시 내부 음원 재귀 탐색
                    for root, _, files in os.walk(p):
                        for f in sorted(files):
                            if f.lower().endswith(audio_exts):
                                dropped_paths.append(os.path.join(root, f))
                elif p.lower().endswith(audio_exts):
                    dropped_paths.append(p)

            if dropped_paths:
                drop_row = max(0, min(drop_row, self.count()))
                for i, p in enumerate(dropped_paths):
                    self.insert_audio_file(drop_row + i, p, 0.0, emit_signal=False)
                self.total_time_changed.emit()

            event.acceptProposedAction()
            event.accept()
            return

        super().dropEvent(event)
        self.total_time_changed.emit()

    def _build_playlist_item(self, path, delay=0.0):
        name = os.path.basename(path)
        exists = bool(path and os.path.exists(path))
        if exists:
            item = QListWidgetItem(f"{name} (딜레이: {delay}초)")
            item.setToolTip(path)
        else:
            item = QListWidgetItem(f"⚠️ [파일 없음] {name} (딜레이: {delay}초)")
            item.setForeground(QColor("#ff7b72"))
            item.setBackground(QColor("#3d1a1f"))
            item.setToolTip(f"⚠️ 파일을 찾을 수 없습니다 (삭제/이동됨):\n{path}")
        item.setData(Qt.ItemDataRole.UserRole, {'path': path, 'delay': float(delay)})
        return item

    def add_audio_file(self, path, delay=0.0, emit_signal=True):
        self.insert_audio_file(self.count(), path, delay, emit_signal=emit_signal)

    def insert_audio_file(self, row, path, delay=0.0, emit_signal=True):
        item = self._build_playlist_item(path, delay)
        self.insertItem(row, item)
        if emit_signal:
            self.total_time_changed.emit()

    def edit_delay(self, item):
        data = item.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        current_delay = data['delay']
        delay, ok = QInputDialog.getDouble(self, "딜레이 시간 수정", "대기할 딜레이 시간(초)을 입력하세요:", current_delay, 0.0, 3600.0, 1)
        if ok:
            data['delay'] = delay
            item.setData(Qt.ItemDataRole.UserRole, data)
            name = os.path.basename(data['path'])
            if os.path.exists(data['path']):
                item.setText(f"{name} (딜레이: {delay}초)")
            else:
                item.setText(f"⚠️ [파일 없음] {name} (딜레이: {delay}초)")
            self.total_time_changed.emit()
            
    def keyPressEvent(self, event):
        if event.modifiers() == Qt.KeyboardModifier.ControlModifier:
            if event.key() == Qt.Key.Key_C:
                self.copy_items()
            elif event.key() == Qt.Key.Key_X:
                self.cut_items()
            elif event.key() == Qt.Key.Key_V:
                self.paste_items()
            elif event.key() == Qt.Key.Key_Z:
                self.undo()
        elif event.key() == Qt.Key.Key_Delete or event.key() == Qt.Key.Key_Backspace:
            self.remove_items()
        elif event.key() == Qt.Key.Key_Escape:
            self.clearSelection()
            self.setCurrentItem(None)
        else:
            super().keyPressEvent(event)
            
    def copy_items(self):
        self.clipboard = []
        for item in self.selectedItems():
            self.clipboard.append(dict(item.data(Qt.ItemDataRole.UserRole)))
            
    def cut_items(self):
        self.copy_items()
        self.remove_items()
        
    def paste_items(self):
        if not self.clipboard:
            return
            
        row = self.currentRow()
        if row < 0:
            row = self.count()
        else:
            row += 1
            
        added_items = []
        for i, data in enumerate(self.clipboard):
            item = self._build_playlist_item(data['path'], data.get('delay', 0.0))
            self.insertItem(row + i, item)
            added_items.append(item)

        self.undo_stack.append(('paste', added_items))
        if len(self.undo_stack) > 50:
            self.undo_stack.pop(0)
        self.total_time_changed.emit()

    def remove_items(self):
        removed = []
        selected_rows = sorted([self.row(item) for item in self.selectedItems()], reverse=True)
        for row in selected_rows:
            item = self.takeItem(row)
            if item is not None:
                removed.append((row, item.data(Qt.ItemDataRole.UserRole)))
        if removed:
            # Store ascending rows so undo re-inserts at exact original positions
            removed.reverse()
            self.undo_stack.append(('remove', removed))
            if len(self.undo_stack) > 50:
                self.undo_stack.pop(0)
            self.total_time_changed.emit()

    def remove_missing_items(self) -> int:
        """Remove all missing-file entries from this playlist with undo support."""
        removed = []
        for row in range(self.count() - 1, -1, -1):
            item = self.item(row)
            data = item.data(Qt.ItemDataRole.UserRole) if item else None
            path = data.get('path', '') if data else ''
            if not path or not os.path.exists(path):
                self.takeItem(row)
                removed.append((row, data))
        if removed:
            removed.reverse()
            self.undo_stack.append(('remove', removed))
            if len(self.undo_stack) > 50:
                self.undo_stack.pop(0)
            self.total_time_changed.emit()
        return len(removed)

    def undo(self):
        if not self.undo_stack:
            return
        action = self.undo_stack.pop()
        type_ = action[0]

        if type_ == 'remove':
            items = sorted(action[1], key=lambda x: x[0])
            for row, data in items:
                if not data:
                    continue
                item = self._build_playlist_item(data['path'], data.get('delay', 0.0))
                self.insertItem(min(row, self.count()), item)
        elif type_ == 'paste':
            items = action[1]
            for item in items:
                row = self.row(item)
                if row >= 0:
                    self.takeItem(row)
        self.total_time_changed.emit()

    def transfer_to_session(self, target_session, is_move=True):
        """다른 수련 칸으로 선택 항목을 일괄 이동 또는 복사"""
        if not self.scheduler_tab or target_session not in self.scheduler_tab.playlists:
            return
            
        target_playlist = self.scheduler_tab.playlists[target_session]
        selected_items = self.selectedItems()
        if not selected_items:
            return
            
        items_data = [dict(item.data(Qt.ItemDataRole.UserRole)) for item in selected_items if item.data(Qt.ItemDataRole.UserRole)]
        
        if is_move:
            self.remove_items()
            
        for d in items_data:
            target_playlist.add_audio_file(d['path'], d.get('delay', 0.0))
            
        target_playlist.total_time_changed.emit()
        self.total_time_changed.emit()
        
    def contextMenuEvent(self, event):
        menu = QMenu(self)
        
        edit_action = menu.addAction("✏️ 딜레이 시간 수정")
        menu.addSeparator()
        
        # 다른 수련 칸으로 간편 이동 / 복사 서브메뉴
        if self.scheduler_tab:
            all_sessions = getattr(self.scheduler_tab, 'sessions', ["수련1", "수련2", "수련3", "수련4", "수련5", "수련6"])
            other_sessions = [s for s in all_sessions if s != self.session_name]
            
            move_menu = menu.addMenu("🚀 다른 수련으로 이동 ➡️")
            for s in other_sessions:
                act = move_menu.addAction(f"[{s}]로 이동")
                act.triggered.connect(lambda _, ts=s: self.transfer_to_session(ts, is_move=True))
                
            copy_menu = menu.addMenu("📋 다른 수련으로 복사 ➡️")
            for s in other_sessions:
                act = copy_menu.addAction(f"[{s}]로 복사")
                act.triggered.connect(lambda _, ts=s: self.transfer_to_session(ts, is_move=False))
            menu.addSeparator()

        deselect_action = menu.addAction("⬜ 선택 해제 (처음부터 전체 재생)")
        menu.addSeparator()
        clean_missing_action = menu.addAction("🧹 누락 파일 일괄 삭제")
        refresh_action = menu.addAction("🔄 파일 상태 새로고침")
        menu.addSeparator()
        copy_action = menu.addAction("복사 (Ctrl+C)")
        cut_action = menu.addAction("잘라내기 (Ctrl+X)")
        paste_action = menu.addAction("붙여넣기 (Ctrl+V)")
        remove_action = menu.addAction("삭제 (Del)")
        menu.addSeparator()
        undo_action = menu.addAction("되돌리기 (Ctrl+Z)")
        menu.addSeparator()
        sel_all_action = menu.addAction("전체 선택")

        action = menu.exec(self.mapToGlobal(event.pos()))

        if action == edit_action:
            item = self.itemAt(event.pos())
            if item:
                self.edit_delay(item)
        elif action == deselect_action:
            self.clearSelection()
            self.setCurrentItem(None)
        elif action == clean_missing_action:
            cnt = self.remove_missing_items()
            if self.scheduler_tab:
                if cnt > 0:
                    self.scheduler_tab._set_status_banner(
                        f"🧹 [{self.session_name}] 누락 파일 {cnt}개 정리 완료 (Ctrl+Z 복구 가능)",
                        "ok",
                    )
                else:
                    self.scheduler_tab._set_status_banner(
                        f"✅ [{self.session_name}] 누락된 파일이 없습니다",
                        "info",
                    )
        elif action == refresh_action:
            self.total_time_changed.emit()
        elif action == copy_action: self.copy_items()
        elif action == cut_action: self.cut_items()
        elif action == paste_action: self.paste_items()
        elif action == remove_action: self.remove_items()
        elif action == undo_action: self.undo()
        elif action == sel_all_action: self.selectAll()


class PortalSyncWorker(QThread):
    """Background worker for 2-way Desktop <-> Web Portal cloud sync."""
    progress = pyqtSignal(str)
    completed = pyqtSignal(str, dict)
    failed = pyqtSignal(str)

    def __init__(self, mode: str, state_dict=None, parent=None):
        super().__init__(parent)
        self.mode = mode
        self.state_dict = state_dict or {}

    def run(self):
        try:
            from core import portal_sync

            if self.mode == "push":
                res = portal_sync.push_to_portal(
                    self.state_dict,
                    sync_settings=True,
                    progress_cb=lambda msg: self.progress.emit(msg),
                )
            else:
                res = portal_sync.pull_from_portal(
                    sync_settings=True,
                    progress_cb=lambda msg: self.progress.emit(msg),
                )
            self.completed.emit(self.mode, res)
        except Exception as exc:
            self.failed.emit(str(exc))


class _PortalPollWorker(QThread):
    """Non-blocking background check for remote portal scheduler revision."""
    checked = pyqtSignal(int, str)

    def run(self):
        try:
            from core import portal_sync
            info = portal_sync.check_remote_revision()
            rev = int(info.get("revision", 0) or 0)
            src = str(info.get("source", "") or "")
            self.checked.emit(rev, src)
        except Exception:
            pass


class SchedulerTab(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)

        ensure_scheduler_mixer()

        self.play_threads = {}
        self.sessions = ["수련1", "수련2", "수련3", "수련4", "수련5", "수련6"]
        self.playlists = {}       # Maps session name to AudioPlaylistWidget
        self.repeat_vars = {}     # Maps session name to QCheckBox
        self.time_labels = {}     # Maps session name to QLabel
        self.volume_sliders = {}  # Maps session name to QSlider
        self.pause_buttons = {}   # Maps session name to QPushButton
        self._duration_cache = {} # (path, mtime, size) -> length_sec

        # Concurrency & schedule guards
        self.active_run_ids = {}         # session -> current run_id
        self._run_counter = 0
        self._active_schedule_rows = {}  # session -> row index that auto-started it (or None for manual)
        self._triggered_starts = {}      # (row, "YYYY-MM-DD HH:MM") -> True
        self._triggered_stops = {}       # (row, "YYYY-MM-DD HH:MM") -> True
        self._is_loading_state = False

        # Debounced immediate auto-save timer
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(300)
        self._autosave_timer.timeout.connect(self.save_state)

        # Scheduling timer (1000ms polling + minute-level window to avoid missing :00s)
        self.schedule_timer = QTimer(self)
        self.schedule_timer.timeout.connect(self.check_schedule)
        self.schedule_timer.start(1000)

        # 재생 실시간 이퀄라이저 애니메이션 타이머 (재생 중일 때만 0.25초 주기 구동)
        self.anim_timer = QTimer(self)
        self.anim_timer.setInterval(250)
        self.anim_timer.timeout.connect(self._on_anim_tick)
        self.anim_frame = 0
        self.active_playing = {}  # session -> (item_index, base_text)

        # Web Portal Cloud Sync state
        self._sync_worker = None
        self._poll_worker = None
        self._last_portal_revision = 0
        self._portal_poll_timer = QTimer(self)
        self._portal_poll_timer.setInterval(30000)
        self._portal_poll_timer.timeout.connect(self._on_portal_poll_tick)

        self.init_ui()
        self.load_state()

    def _schedule_autosave(self):
        if self._is_loading_state:
            return
        self._autosave_timer.start()

    def _set_status_banner(self, text: str, level: str = "info"):
        if not hasattr(self, "lbl_status_banner"):
            return
        styles = {
            "info": "padding: 4px 10px; border-radius: 5px; font-weight: bold; color: #8b949e; background-color: #21262d;",
            "ok": "padding: 4px 10px; border-radius: 5px; font-weight: bold; color: #3fb950; background-color: #12261e; border: 1px solid #238636;",
            "warn": "padding: 4px 10px; border-radius: 5px; font-weight: bold; color: #ff7b72; background-color: #3d1a1f; border: 1px solid #f85149;",
        }
        self.lbl_status_banner.setStyleSheet(styles.get(level, styles["info"]))
        self.lbl_status_banner.setText(text)

    def init_ui(self):
        main_layout = QVBoxLayout(self)

        # Top Panel: Save / Load / Reconnect / Logs / Live Status Banner (compact fixed height)
        top_bar = QWidget()
        top_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        top_bar.setFixedHeight(38)
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(6)

        btn_save_state = QPushButton("💾 현재 스케줄 파일로 저장 (.json)")
        btn_load_state = QPushButton("📂 스케줄 파일 불러오기 (.json)")
        btn_reconnect_audio = QPushButton("🔊 오디오 재연결")
        btn_view_log = QPushButton("📄 로그 보기")
        btn_save_state.clicked.connect(self.save_to_file)
        btn_load_state.clicked.connect(self.load_from_file)
        btn_reconnect_audio.clicked.connect(self.on_reconnect_audio)
        btn_view_log.clicked.connect(self.on_open_log)

        self.lbl_status_banner = QLabel("✅ 자동 스케줄러 대기 중")
        self.lbl_status_banner.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.lbl_status_banner.setFixedHeight(30)
        self._set_status_banner("✅ 자동 스케줄러 대기 중", "info")

        top_layout.addWidget(btn_save_state)
        top_layout.addWidget(btn_load_state)
        top_layout.addWidget(btn_reconnect_audio)
        top_layout.addWidget(btn_view_log)
        top_layout.addWidget(self.lbl_status_banner, 1)
        main_layout.addWidget(top_bar, 0)

        # Compact Cloud Sync Bar (Desktop <-> Mobile Web Portal)
        sync_bar = QWidget()
        sync_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        sync_bar.setFixedHeight(34)
        sync_layout = QHBoxLayout(sync_bar)
        sync_layout.setContentsMargins(0, 0, 0, 0)
        sync_layout.setSpacing(6)

        self.btn_portal_push = QPushButton("☁️ 포털로 올리기 (PC→폰)")
        self.btn_portal_pull = QPushButton("📥 포털에서 적용 (폰→PC)")
        self.chk_auto_portal_sync = QCheckBox("🔄 포털 변경 자동 적용")
        self.lbl_portal_sync_status = QLabel("웹 포털 연동 대기")
        self.lbl_portal_sync_status.setStyleSheet("color: #8b949e; font-size: 12px;")

        self.btn_portal_push.clicked.connect(self.on_portal_push)
        self.btn_portal_pull.clicked.connect(self.on_portal_pull)
        self.chk_auto_portal_sync.toggled.connect(self._on_toggle_auto_portal_sync)

        sync_layout.addWidget(self.btn_portal_push)
        sync_layout.addWidget(self.btn_portal_pull)
        sync_layout.addWidget(self.chk_auto_portal_sync)
        sync_layout.addWidget(self.lbl_portal_sync_status, 1)
        main_layout.addWidget(sync_bar, 0)

        # Splitter for Tabs (Left) and Schedule Table (Right)
        content_splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left Panel: TabWidget for Sessions (3 Tabs, 2 Sessions per Tab)
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)

        self.tabs = QTabWidget()
        self.tabs.setTabBar(HoverTabBar(self.tabs))
        tab_pairs = [("수련1", "수련2"), ("수련3", "수련4"), ("수련5", "수련6")]

        for idx, (s1, s2) in enumerate(tab_pairs):
            tab = QWidget()
            tab_layout = QHBoxLayout(tab)

            # Splitter inside tab for two sessions
            tab_splitter = QSplitter(Qt.Orientation.Horizontal)

            p1 = self.create_session_panel(s1, idx * 2)
            p2 = self.create_session_panel(s2, idx * 2 + 1)

            tab_splitter.addWidget(p1)
            tab_splitter.addWidget(p2)

            tab_layout.addWidget(tab_splitter)
            self.tabs.addTab(tab, f"[{s1} & {s2}]")

        left_layout.addWidget(self.tabs)
        content_splitter.addWidget(left_panel)

        # Right Panel: Schedule Table
        right_panel = QGroupBox("자동 예약 스케줄러 (시간표)")
        right_layout = QVBoxLayout(right_panel)

        self.schedule_table = QTableWidget(20, 4)
        self.schedule_table.setHorizontalHeaderLabels(["사용", "시작 시간", "종료 시간", "대상 수련"])
        self.schedule_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)

        for row in range(20):
            # Checkbox
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk.setCheckState(Qt.CheckState.Unchecked)
            self.schedule_table.setItem(row, 0, chk)

            # Start Time
            start_te = QTimeEdit()
            start_te.setDisplayFormat("HH:mm")
            start_te.setTime(QTime(14 + (row // 2), 0 if row % 2 == 0 else 30))
            start_te.timeChanged.connect(lambda _, r=row: self._on_schedule_row_changed(r))
            self.schedule_table.setCellWidget(row, 1, start_te)

            # End Time
            end_te = QTimeEdit()
            end_te.setDisplayFormat("HH:mm")
            end_te.setTime(QTime(14 + (row // 2), 50 if row % 2 == 0 else 20))
            if row % 2 != 0:
                end_te.setTime(QTime(14 + (row // 2) + 1, 20))
            end_te.timeChanged.connect(lambda _, r=row: self._on_schedule_row_changed(r))
            self.schedule_table.setCellWidget(row, 2, end_te)

            # Session Combo
            combo = QComboBox()
            combo.addItems(self.sessions)
            combo.currentIndexChanged.connect(lambda _, r=row: self._on_schedule_row_changed(r))
            self.schedule_table.setCellWidget(row, 3, combo)

            self._validate_schedule_row(row)

        self.schedule_table.itemChanged.connect(lambda item: self._on_schedule_row_changed(item.row()))

        right_layout.addWidget(self.schedule_table)
        content_splitter.addWidget(right_panel)

        content_splitter.setSizes([800, 300])
        main_layout.addWidget(content_splitter, 1)

    def _validate_schedule_row(self, row: int):
        if row < 0 or row >= self.schedule_table.rowCount():
            return
        start_w = self.schedule_table.cellWidget(row, 1)
        end_w = self.schedule_table.cellWidget(row, 2)
        if not start_w or not end_w:
            return
        if end_w.time() <= start_w.time():
            end_w.setStyleSheet("border: 1px solid #f0883e;")
            end_w.setToolTip("⚠️ 종료 시간이 시작 시간보다 이르거나 같습니다 (수동/타 행 실행 시 자동 종료가 무시됩니다)")
        else:
            end_w.setStyleSheet("")
            end_w.setToolTip("")

    def _on_schedule_row_changed(self, row: int):
        self._validate_schedule_row(row)
        self._schedule_autosave()

    def create_session_panel(self, session, channel_id):
        panel = QWidget()
        layout = QVBoxLayout(panel)

        title = QLabel(f"=== {session} ===")
        title.setStyleSheet("font-weight: bold; font-size: 15px; color: #58a6ff; padding: 4px;")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        # Toolbar (큼직하고 넉넉한 버튼 패딩 적용)
        toolbar = QHBoxLayout()
        btn_add = QPushButton("🎵 파일 추가")
        btn_play = QPushButton("▶️ 재생")
        btn_pause = QPushButton("⏸")
        btn_stop = QPushButton("⏹ 정지")
        btn_clear = QPushButton("🗑 전체 삭제")

        for btn in (btn_add, btn_play, btn_pause, btn_stop, btn_clear):
            btn.setStyleSheet("""
                QPushButton {
                    min-height: 32px;
                    font-size: 12px;
                    font-weight: bold;
                    padding: 4px 8px;
                    border-radius: 6px;
                }
            """)

        self.pause_buttons[session] = btn_pause

        toolbar.addWidget(btn_add)
        toolbar.addWidget(btn_play)
        toolbar.addWidget(btn_pause)
        toolbar.addWidget(btn_stop)
        toolbar.addWidget(btn_clear)
        layout.addLayout(toolbar)

        # Playlist (수련 명칭 및 상위 탭 참조 전달)
        playlist = AudioPlaylistWidget(session, scheduler_tab=self)
        self.playlists[session] = playlist
        layout.addWidget(playlist)

        # Status & Volume
        status_layout = QHBoxLayout()
        time_lbl = QLabel("예상 소요: 00분 00초")
        time_lbl.setStyleSheet("font-weight: bold; color: #58a6ff;")
        self.time_labels[session] = time_lbl

        repeat_cb = QCheckBox("반복")
        self.repeat_vars[session] = repeat_cb

        vol_lbl = QLabel("볼륨:")
        vol_slider = QSlider(Qt.Orientation.Horizontal)
        vol_slider.setRange(0, 100)
        vol_slider.setValue(100)
        vol_slider.setFixedWidth(80)
        self.volume_sliders[session] = vol_slider

        status_layout.addWidget(time_lbl)
        status_layout.addStretch()
        status_layout.addWidget(repeat_cb)
        status_layout.addWidget(vol_lbl)
        status_layout.addWidget(vol_slider)
        layout.addLayout(status_layout)

        # Connections
        btn_add.clicked.connect(lambda _, s=session: self.on_add_files(s))
        btn_play.clicked.connect(lambda _, s=session: self.on_play(s, channel_id))
        btn_pause.clicked.connect(lambda _, s=session: self.on_pause(s))
        btn_stop.clicked.connect(lambda _, s=session: self.on_stop(s))
        btn_clear.clicked.connect(lambda _, s=session: self.on_clear_playlist(s))
        playlist.total_time_changed.connect(lambda s=session: self.update_total_time(s))
        repeat_cb.toggled.connect(lambda _: self._schedule_autosave())
        vol_slider.valueChanged.connect(lambda val, c=channel_id: self._on_volume_changed(c, val))

        return panel

    def on_clear_playlist(self, session):
        if session in self.playlists:
            self.playlists[session].clear()
            self.update_total_time(session)

    def _on_volume_changed(self, channel_id, val):
        self.update_volume(channel_id, val)
        self._schedule_autosave()

    def on_add_files(self, session):
        files, _ = QFileDialog.getOpenFileNames(self, "음원 파일 다중 선택", "", "Audio Files (*.mp3 *.wav *.ogg *.m4a)")
        if not files:
            return
        for file in files:
            self.playlists[session].add_audio_file(file, 0.0, emit_signal=False)
        self.playlists[session].total_time_changed.emit()

    def update_volume(self, channel_id, val):
        ensure_scheduler_mixer()
        channel = pygame.mixer.Channel(channel_id)
        channel.set_volume(val / 100.0)

    def _get_cached_audio_duration(self, path: str) -> float:
        try:
            st = os.stat(path)
            cache_key = (path, st.st_mtime_ns, st.st_size)
            if cache_key in self._duration_cache:
                return self._duration_cache[cache_key]
            dur = 0.0
            if path.lower().endswith(".wav"):
                try:
                    import wave
                    with wave.open(path, "rb") as wf:
                        sr = wf.getframerate()
                        if sr > 0:
                            dur = float(wf.getnframes()) / float(sr)
                except Exception:
                    dur = 0.0
            if dur <= 0.0:
                try:
                    import soundfile as sf
                    info = sf.info(path)
                    if info.samplerate > 0:
                        dur = float(info.frames) / float(info.samplerate)
                except Exception:
                    dur = 0.0
            if dur <= 0.0:
                try:
                    from pydub.utils import mediainfo
                    info = mediainfo(path)
                    dur = float(info.get("duration") or 0.0) if isinstance(info, dict) else 0.0
                except Exception:
                    dur = 0.0
            if dur <= 0.0:
                try:
                    ensure_scheduler_mixer()
                    sound = pygame.mixer.Sound(path)
                    dur = float(sound.get_length())
                except Exception:
                    from pydub import AudioSegment
                    seg = AudioSegment.from_file(path)
                    dur = len(seg) / 1000.0
            self._duration_cache[cache_key] = dur
            return dur
        except Exception:
            return 0.0

    def update_total_time(self, session):
        if self._is_loading_state:
            return
        playlist = self.playlists[session]
        total_seconds = 0.0
        missing_count = 0
        active_idx = self.active_playing[session][0] if session in self.active_playing else -1

        for i in range(playlist.count()):
            item = playlist.item(i)
            data = item.data(Qt.ItemDataRole.UserRole)
            path = data.get('path', '')
            delay = float(data.get('delay', 0.0) or 0.0)
            name = os.path.basename(path)
            exists = bool(path and os.path.exists(path))

            if exists:
                total_seconds += self._get_cached_audio_duration(path)
            else:
                missing_count += 1
            total_seconds += delay

            m, s = divmod(int(total_seconds), 60)
            if exists:
                base_label = f"[{m:02d}분 {s:02d}초] {name} (딜레이: {delay}초)"
            else:
                base_label = f"[{m:02d}분 {s:02d}초] ⚠️ [파일 없음] {name} (딜레이: {delay}초)"

            if i == active_idx:
                self.active_playing[session] = (active_idx, base_label)
            else:
                item.setText(base_label)
                if exists:
                    item.setForeground(QBrush())
                    item.setBackground(QBrush())
                    item.setToolTip(path)
                else:
                    item.setForeground(QColor("#ff7b72"))
                    item.setBackground(QColor("#3d1a1f"))
                    item.setToolTip(f"⚠️ 파일을 찾을 수 없습니다 (삭제/이동됨):\n{path}")

        m, s = divmod(int(total_seconds), 60)
        if missing_count > 0:
            self.time_labels[session].setText(f"예상 소요: {m:02d}분 {s:02d}초 | ⚠️ 누락 {missing_count}개")
            self.time_labels[session].setStyleSheet("font-weight: bold; color: #ff7b72;")
        else:
            self.time_labels[session].setText(f"예상 소요: {m:02d}분 {s:02d}초")
            self.time_labels[session].setStyleSheet("font-weight: bold; color: #58a6ff;")

        self._schedule_autosave()

    def on_play(self, session, channel_id, is_auto=False):
        if session in self.play_threads and self.play_threads[session].isRunning():
            return

        playlist = self.playlists[session]
        if playlist.count() == 0:
            return

        # Auto-scheduled runs always start from index 0; manual runs honor selection
        start_index = 0
        if not is_auto:
            selected = playlist.selectedIndexes()
            if selected:
                start_index = selected[0].row()

        # 재생 시작 시 파란색 선택 해제 -> 재생 녹색 애니메이션이 가려지지 않음!
        playlist.clearSelection()
        playlist.setCurrentItem(None)

        items = []
        for i in range(playlist.count()):
            items.append(playlist.item(i).data(Qt.ItemDataRole.UserRole))

        # Pre-check missing files from start_index onward
        missing_names = [
            os.path.basename(it.get('path', ''))
            for it in items[start_index:]
            if not it.get('path') or not os.path.exists(it['path'])
        ]
        if missing_names:
            self.update_total_time(session)
            preview_names = ", ".join(missing_names[:3])
            suffix = f" 외 {len(missing_names) - 3}개" if len(missing_names) > 3 else ""
            _log_scheduler(f"[{session}] 재생 전 누락 파일 {len(missing_names)}개 감지: {', '.join(missing_names)}")
            self._set_status_banner(
                f"⚠️ [{session}] 누락 파일 {len(missing_names)}개 감지 ({preview_names}{suffix})",
                "warn",
            )
            if not is_auto:
                if len(missing_names) >= len(items[start_index:]):
                    QMessageBox.warning(
                        self,
                        "재생 불가 — 파일 없음",
                        f"[{session}] 재생 구간에 있는 파일이 모두 삭제되었거나 찾을 수 없습니다.\n\n"
                        + "\n".join(f"• {n}" for n in missing_names[:5]),
                    )
                    return
                bullet_list = "\n".join(f"• {n}" for n in missing_names[:5])
                if len(missing_names) > 5:
                    bullet_list += f"\n... 외 {len(missing_names) - 5}개"
                ans = QMessageBox.question(
                    self,
                    "누락 파일 안내",
                    f"[{session}] 리스트에서 아래 {len(missing_names)}개 파일을 찾을 수 없습니다:\n\n"
                    f"{bullet_list}\n\n누락된 파일은 건너뛰고 나머지 파일만 재생할까요?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if ans != QMessageBox.StandardButton.Yes:
                    return
            elif len(missing_names) >= len(items[start_index:]):
                return

        if not is_auto:
            self._active_schedule_rows[session] = None

        self._run_counter += 1
        run_id = self._run_counter
        self.active_run_ids[session] = run_id

        repeat = self.repeat_vars[session].isChecked()
        vol = self.volume_sliders[session].value() / 100.0 if session in self.volume_sliders else 1.0
        if session in self.pause_buttons:
            self.pause_buttons[session].setText("⏸")

        _log_scheduler(
            f"[{'자동' if is_auto else '수동'} 재생 시작] {session} (run={run_id}, start={start_index}, items={len(items)}, repeat={repeat})"
        )

        thread = PlaybackThread(
            items,
            start_index=start_index,
            repeat=repeat,
            channel_id=channel_id,
            run_id=run_id,
            session_name=session,
            initial_volume=vol,
            parent=self,
        )
        thread.item_playing.connect(lambda rid, idx, s=session: self._on_item_playing(s, rid, idx))
        thread.item_skipped.connect(lambda rid, idx, reason, s=session: self._on_item_skipped(s, rid, idx, reason))
        thread.playback_error.connect(lambda rid, err_msg, s=session: self._on_playback_error(s, rid, err_msg))
        thread.playback_finished.connect(lambda rid, s=session: self._on_playback_finished(s, rid))
        thread.finished.connect(thread.deleteLater)

        self.play_threads[session] = thread
        thread.start()

    def _on_item_playing(self, session: str, run_id: int, idx: int):
        if self.active_run_ids.get(session) != run_id:
            return
        self.highlight_item(session, idx)

    def _on_item_skipped(self, session: str, run_id: int, idx: int, reason: str):
        if self.active_run_ids.get(session) != run_id:
            return
        playlist = self.playlists.get(session)
        name = ""
        if playlist and 0 <= idx < playlist.count():
            item = playlist.item(idx)
            data = item.data(Qt.ItemDataRole.UserRole) or {}
            name = os.path.basename(data.get("path", ""))
            item.setForeground(QColor("#ff7b72"))
            item.setBackground(QColor("#3d1a1f"))
        self._set_status_banner(f"⚠️ [{session}] 건너뜀: {name or idx+1} ({reason})", "warn")

    def _on_playback_error(self, session: str, run_id: int, err_msg: str):
        if self.active_run_ids.get(session) != run_id:
            return
        self._set_status_banner(f"🚨 {err_msg}", "warn")

    def _on_playback_finished(self, session: str, run_id: int):
        if self.active_run_ids.get(session) != run_id:
            return
        self.active_run_ids.pop(session, None)
        self._active_schedule_rows.pop(session, None)
        if session in self.pause_buttons:
            self.pause_buttons[session].setText("⏸")
        self.clear_highlight(session)

    def on_pause(self, session):
        if session in self.play_threads and self.play_threads[session].isRunning():
            thread = self.play_threads[session]
            thread.pause()
            if session in self.pause_buttons:
                self.pause_buttons[session].setText("▶️ 재개" if thread.is_paused() else "⏸")
            self._on_anim_tick()

    def on_stop(self, session):
        self.active_run_ids.pop(session, None)
        self._active_schedule_rows.pop(session, None)
        if session in self.play_threads:
            thread = self.play_threads[session]
            thread.stop()
            try:
                if pygame.mixer.get_init():
                    channel_id = int(session.replace("수련", "")) - 1
                    pygame.mixer.Channel(channel_id).stop()
            except Exception:
                pass
            if thread.isRunning():
                thread.wait(500)
        if session in self.pause_buttons:
            self.pause_buttons[session].setText("⏸")
        self.clear_highlight(session)

    def highlight_item(self, session, idx):
        playlist = self.playlists[session]
        # 이전 재생 항목 원복
        if session in self.active_playing:
            old_idx, old_base_txt = self.active_playing[session]
            if 0 <= old_idx < playlist.count():
                old_item = playlist.item(old_idx)
                old_item.setText(old_base_txt)
                old_data = old_item.data(Qt.ItemDataRole.UserRole) or {}
                if old_data.get('path') and os.path.exists(old_data['path']):
                    old_item.setBackground(QBrush())
                    old_item.setForeground(QBrush())
                else:
                    old_item.setForeground(QColor("#ff7b72"))
                    old_item.setBackground(QColor("#3d1a1f"))

        if 0 <= idx < playlist.count():
            item = playlist.item(idx)
            cur_txt = item.text()
            # 원본 텍스트 추출 (기존 애니메이션 접두사 및 재생중/일시정지 접미사 제거)
            base_txt = re.sub(r'^(?:🎵|▶️|🔊|🎶|⚡|⏸)\s*(?:▌|█▌|██|▌█)?\s*', '', cur_txt)
            base_txt = re.sub(r'\s*\[(?:🔊 재생중|일시정지됨)\]$', '', base_txt)

            self.active_playing[session] = (idx, base_txt)
            if not self.anim_timer.isActive():
                self.anim_timer.start()
            is_paused = (
                session in self.play_threads
                and self.play_threads[session].isRunning()
                and self.play_threads[session].is_paused()
            )
            if is_paused:
                item.setBackground(QColor("#9e6a03"))
                item.setForeground(QColor("#ffffff"))
                item.setText(f"⏸ {base_txt} [일시정지됨]")
            else:
                item.setBackground(QColor("#238636"))
                item.setForeground(QColor("#ffffff"))
                item.setText(f"▶️ █▌ {base_txt} [🔊 재생중]")
            playlist.scrollToItem(item, QListWidget.ScrollHint.PositionAtCenter)
            playlist.clearSelection()
            playlist.setCurrentItem(None)

    def clear_highlight(self, session):
        playlist = self.playlists[session]
        if session in self.active_playing:
            old_idx, old_base_txt = self.active_playing.pop(session)
            if 0 <= old_idx < playlist.count():
                old_item = playlist.item(old_idx)
                old_item.setText(old_base_txt)
                old_item.setBackground(QBrush())
                old_item.setForeground(QBrush())
        if not self.active_playing and self.anim_timer.isActive():
            self.anim_timer.stop()

        for i in range(playlist.count()):
            item = playlist.item(i)
            data = item.data(Qt.ItemDataRole.UserRole) or {}
            path = data.get('path', '')
            if path and os.path.exists(path):
                item.setBackground(QBrush())
                item.setForeground(QBrush())
            else:
                item.setForeground(QColor("#ff7b72"))
                item.setBackground(QColor("#3d1a1f"))

    def _on_anim_tick(self):
        """재생 중인 곡 실시간 이퀄라이저 애니메이션 프레임 업데이트"""
        if not self.active_playing:
            self.anim_timer.stop()
            return

        self.anim_frame = (self.anim_frame + 1) % 4
        EQ_FRAMES = ["🎵 ▌", "▶️ █▌", "🔊 ██", "🎶 ▌█"]
        PULSE_COLORS = ["#1b5e20", "#238636", "#2e7d32", "#238636"]

        icon = EQ_FRAMES[self.anim_frame]
        bg_col = QColor(PULSE_COLORS[self.anim_frame])

        for session, (idx, base_txt) in list(self.active_playing.items()):
            if session not in self.playlists:
                continue
            playlist = self.playlists[session]
            if 0 <= idx < playlist.count():
                item = playlist.item(idx)
                thread = self.play_threads.get(session)
                if thread and thread.isRunning() and thread.is_paused():
                    item.setText(f"⏸ {base_txt} [일시정지됨]")
                    item.setBackground(QColor("#9e6a03"))
                    item.setForeground(QColor("#ffffff"))
                else:
                    item.setText(f"{icon} {base_txt} [🔊 재생중]")
                    item.setBackground(bg_col)
                    item.setForeground(QColor("#ffffff"))

    def check_schedule(self):
        now = datetime.now()
        cur_hm = (now.hour, now.minute)
        date_hm = now.strftime("%Y-%m-%d %H:%M")

        # Keep per-minute dedupe sets small
        if self._triggered_starts:
            self._triggered_starts = {k: v for k, v in self._triggered_starts.items() if k[1] == date_hm}
        if self._triggered_stops:
            self._triggered_stops = {k: v for k, v in self._triggered_stops.items() if k[1] == date_hm}

        for row in range(20):
            chk = self.schedule_table.item(row, 0)
            if not chk or chk.checkState() != Qt.CheckState.Checked:
                continue

            start_time = self.schedule_table.cellWidget(row, 1).time()
            end_time = self.schedule_table.cellWidget(row, 2).time()
            session = self.schedule_table.cellWidget(row, 3).currentText()
            start_hm = (start_time.hour(), start_time.minute())
            end_hm = (end_time.hour(), end_time.minute())

            # 1. Auto-start (minute-level within first 15s of minute so App Nap / jitter never skips :00)
            if cur_hm == start_hm and now.second < 15 and (row, date_hm) not in self._triggered_starts:
                self._triggered_starts[(row, date_hm)] = True
                if session not in self.play_threads or not self.play_threads[session].isRunning():
                    channel_id = int(session.replace("수련", "")) - 1
                    self._active_schedule_rows[session] = row
                    _log_scheduler(
                        f"[자동 예약 시작] 행 {row + 1} ({start_hm[0]:02d}:{start_hm[1]:02d}~{end_hm[0]:02d}:{end_hm[1]:02d}) -> {session}"
                    )
                    self._set_status_banner(
                        f"🟢 [자동 예약 시작] {session} ({start_hm[0]:02d}:{start_hm[1]:02d} ~ {end_hm[0]:02d}:{end_hm[1]:02d})",
                        "ok",
                    )
                    self.on_play(session, channel_id, is_auto=True)

            # 2. Auto-stop (cross-row guard: only owning row or valid non-inverted manual session stops)
            if cur_hm == end_hm and now.second < 15 and (row, date_hm) not in self._triggered_stops:
                is_running = session in self.play_threads and self.play_threads[session].isRunning()
                if is_running:
                    self._triggered_stops[(row, date_hm)] = True
                    owner_row = self._active_schedule_rows.get(session)
                    can_stop = (owner_row == row) or (owner_row is None and start_hm < end_hm)
                    if can_stop:
                        _log_scheduler(
                            f"[자동 예약 종료] 행 {row + 1} ({end_hm[0]:02d}:{end_hm[1]:02d}) -> {session}"
                        )
                        self.on_stop(session)
                        chk.setCheckState(Qt.CheckState.Unchecked)
                        self._set_status_banner(
                            f"⏹ [자동 예약 종료] {session} ({end_hm[0]:02d}:{end_hm[1]:02d})",
                            "info",
                        )
                        self._schedule_autosave()
                    else:
                        owner_desc = f"행 {owner_row + 1}" if owner_row is not None else "수동"
                        _log_scheduler(
                            f"[교차 종료 차단] 행 {row + 1} 종료시각({end_hm[0]:02d}:{end_hm[1]:02d}) 무시 — 현재 {session}은 {owner_desc} 실행 중"
                        )

    def on_reconnect_audio(self):
        running_sessions = [s for s, t in self.play_threads.items() if t.isRunning()]
        if running_sessions:
            ans = QMessageBox.question(
                self,
                "오디오 엔진 재연결",
                f"현재 재생 중인 수련({', '.join(running_sessions)})을 멈추고 오디오 출력 장치를 재연결할까요?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            for s in running_sessions:
                self.on_stop(s)

        try:
            if pygame.mixer.get_init():
                pygame.mixer.stop()
                pygame.mixer.quit()
        except Exception:
            pass

        ensure_scheduler_mixer()
        for idx, sess in enumerate(self.sessions):
            vol = self.volume_sliders[sess].value() if sess in self.volume_sliders else 100
            pygame.mixer.Channel(idx).set_volume(vol / 100.0)

        _log_scheduler("[사용자 요청] 오디오 엔진 수동 재연결 완료 (채널 0~5 예약 복구)")
        self._set_status_banner("✅ 오디오 엔진 재연결 완료 (채널 0~5 예약 복구)", "ok")

    def on_open_log(self):
        if os.path.exists(SCHEDULER_LOG_PATH):
            try:
                with open(SCHEDULER_LOG_PATH, "r", encoding="utf-8", errors="ignore") as f:
                    lines = f.readlines()[-120:]
                log_text = "".join(lines) if lines else "(기록된 로그가 없습니다)"
            except Exception as e:
                log_text = f"로그 읽기 실패: {e}"
        else:
            log_text = f"아직 기록된 스케줄러 로그가 없습니다.\n(경로: {os.path.abspath(SCHEDULER_LOG_PATH)})"

        dlg = QDialog(self)
        dlg.setWindowTitle("📄 AI 마스터 자동 스케줄러 로그 (최근 120줄)")
        dlg.resize(760, 460)
        lay = QVBoxLayout(dlg)
        txt = QPlainTextEdit()
        txt.setReadOnly(True)
        txt.setPlainText(log_text)
        txt.verticalScrollBar().setValue(txt.verticalScrollBar().maximum())
        lay.addWidget(txt)
        btn_close = QPushButton("닫기")
        btn_close.clicked.connect(dlg.accept)
        lay.addWidget(btn_close)
        dlg.exec()

    def _get_state_dict(self):
        state = {
            "sessions": {},
            "schedules": []
        }
        # Save Sessions
        for session in self.sessions:
            playlist = self.playlists[session]
            items = []
            for i in range(playlist.count()):
                items.append(playlist.item(i).data(Qt.ItemDataRole.UserRole))
            state["sessions"][session] = {
                "repeat": self.repeat_vars[session].isChecked(),
                "volume": self.volume_sliders[session].value() if session in self.volume_sliders else 100,
                "items": items
            }
        # Save Schedules
        for row in range(20):
            chk = self.schedule_table.item(row, 0).checkState() == Qt.CheckState.Checked
            start = self.schedule_table.cellWidget(row, 1).time().toString("HH:mm")
            end = self.schedule_table.cellWidget(row, 2).time().toString("HH:mm")
            session = self.schedule_table.cellWidget(row, 3).currentText()
            state["schedules"].append({
                "checked": chk,
                "start": start,
                "end": end,
                "session": session
            })
        return state

    def _apply_state_dict(self, state):
        self._is_loading_state = True
        try:
            if "sessions" in state:
                for session, data in state["sessions"].items():
                    if session in self.sessions:
                        self.playlists[session].clear()
                        self.repeat_vars[session].setChecked(data.get("repeat", False))
                        if session in self.volume_sliders:
                            vol = int(data.get("volume", 100))
                            self.volume_sliders[session].setValue(max(0, min(100, vol)))
                        for item in data.get("items", []):
                            self.playlists[session].add_audio_file(item["path"], item.get("delay", 0.0))

            if "schedules" in state:
                for row, data in enumerate(state["schedules"]):
                    if row >= 20:
                        break
                    self.schedule_table.item(row, 0).setCheckState(
                        Qt.CheckState.Checked if data["checked"] else Qt.CheckState.Unchecked
                    )
                    self.schedule_table.cellWidget(row, 1).setTime(QTime.fromString(data["start"], "HH:mm"))
                    self.schedule_table.cellWidget(row, 2).setTime(QTime.fromString(data["end"], "HH:mm"))
                    self.schedule_table.cellWidget(row, 3).setCurrentText(data["session"])
        finally:
            self._is_loading_state = False

        total_missing = 0
        for session in self.sessions:
            self.update_total_time(session)
            pl = self.playlists[session]
            for i in range(pl.count()):
                p = (pl.item(i).data(Qt.ItemDataRole.UserRole) or {}).get("path", "")
                if not p or not os.path.exists(p):
                    total_missing += 1
        for row in range(20):
            self._validate_schedule_row(row)

        if total_missing > 0:
            self._set_status_banner(
                f"⚠️ 전체 리스트에서 파일 없음 {total_missing}개 감지 (빨간색 항목 확인 필요)",
                "warn",
            )
        else:
            self._set_status_banner("✅ 자동 스케줄러 대기 중 (모든 파일 정상)", "info")

    def save_state(self):
        # Atomic auto-save so mid-write crash never corrupts scheduler_state.json
        state = self._get_state_dict()
        try:
            os.makedirs("projects", exist_ok=True)
            dst = os.path.join("projects", "scheduler_state.json")
            tmp = os.path.join("projects", "scheduler_state.json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=4)
            os.replace(tmp, dst)
        except Exception as e:
            _log_scheduler(f"자동 저장 실패: {e}")

    def load_state(self):
        # Auto-load
        try:
            if not os.path.exists("projects/scheduler_state.json"):
                return
            with open("projects/scheduler_state.json", "r", encoding="utf-8") as f:
                state = json.load(f)
            self._apply_state_dict(state)
        except Exception as e:
            _log_scheduler(f"상태 불러오기 실패: {e}")

    def save_to_file(self):
        file_path, _ = QFileDialog.getSaveFileName(
            self, "스케줄 파일 저장", "",
            "JSON Files (*.json);;All Files (*)"
        )
        if file_path:
            if not os.path.splitext(file_path)[1]:
                file_path += ".json"
            try:
                state = self._get_state_dict()
                with open(file_path, "w", encoding="utf-8") as f:
                    json.dump(state, f, ensure_ascii=False, indent=4)
                QMessageBox.information(self, "성공", f"스케줄이 성공적으로 저장되었습니다:\n{file_path}")
            except Exception as e:
                QMessageBox.critical(self, "저장 오류", f"스케줄 파일 저장 중 오류가 발생했습니다:\n{e}")

    def _set_sync_busy(self, busy: bool, msg: str = ""):
        if hasattr(self, "btn_portal_push"):
            self.btn_portal_push.setEnabled(not busy)
        if hasattr(self, "btn_portal_pull"):
            self.btn_portal_pull.setEnabled(not busy)
        if msg and hasattr(self, "lbl_portal_sync_status"):
            self.lbl_portal_sync_status.setText(msg)

    def _on_toggle_auto_portal_sync(self, checked: bool):
        if checked:
            self._portal_poll_timer.start()
            self.lbl_portal_sync_status.setText("🔄 30초마다 포털 변경 감시 중")
        else:
            self._portal_poll_timer.stop()
            self.lbl_portal_sync_status.setText("웹 포털 자동 감시 꺼짐")

    def _on_portal_poll_tick(self):
        if self._sync_worker is not None and self._sync_worker.isRunning():
            return
        if self._poll_worker is not None and self._poll_worker.isRunning():
            return
        if any(t.isRunning() for t in self.play_threads.values()):
            return
        worker = _PortalPollWorker(parent=self)
        worker.checked.connect(self._on_portal_poll_result)
        worker.finished.connect(worker.deleteLater)
        self._poll_worker = worker
        worker.start()

    def _on_portal_poll_result(self, rev: int, src: str):
        if self._sync_worker is not None and self._sync_worker.isRunning():
            return
        if any(t.isRunning() for t in self.play_threads.values()):
            return
        if src == "web" and rev > self._last_portal_revision:
            self._start_portal_sync("pull", auto_triggered=True)

    def on_portal_push(self):
        self._start_portal_sync("push", auto_triggered=False)

    def on_portal_pull(self):
        self._start_portal_sync("pull", auto_triggered=False)

    def _start_portal_sync(self, mode: str, auto_triggered: bool = False):
        if self._sync_worker is not None and self._sync_worker.isRunning():
            return
        self._set_sync_busy(True, "☁️ 클라우드 동기화 진행 중...")
        state_dict = self._get_state_dict() if mode == "push" else None
        worker = PortalSyncWorker(mode, state_dict=state_dict, parent=self)
        worker.progress.connect(lambda m: self.lbl_portal_sync_status.setText(m))
        worker.completed.connect(lambda m, res: self._on_portal_sync_done(m, res, auto_triggered))
        worker.failed.connect(lambda err: self._on_portal_sync_failed(err, auto_triggered))
        worker.finished.connect(worker.deleteLater)
        self._sync_worker = worker
        worker.start()

    def _on_portal_sync_done(self, mode: str, res: dict, auto_triggered: bool):
        self._set_sync_busy(False)
        rev = int(res.get("revision", 0) or 0)
        if rev:
            self._last_portal_revision = rev
        now_hm = datetime.now().strftime("%H:%M:%S")
        if mode == "push":
            up_cnt = res.get("uploaded_files", 0)
            skip_cnt = res.get("skipped_files", 0)
            msg = f"✅ 포털 업로드 완료 (Rev #{rev} · 신규 {up_cnt}곡 / 기존 {skip_cnt}곡 · {now_hm})"
            self.lbl_portal_sync_status.setText(msg)
            self._set_status_banner(msg, "ok")
        else:
            remote_state = res.get("state") or {}
            self._apply_state_dict(remote_state)
            self.save_state()
            dl_cnt = res.get("downloaded_files", 0)
            msg = f"📥 포털 스케줄 적용 완료 (Rev #{rev} · 내려받기 {dl_cnt}곡 · {now_hm})"
            self.lbl_portal_sync_status.setText(msg)
            self._set_status_banner(msg, "ok")
            if not auto_triggered:
                QMessageBox.information(self, "포털 동기화 완료", msg)

    def _on_portal_sync_failed(self, err: str, auto_triggered: bool):
        self._set_sync_busy(False, f"⚠️ 동기화 오류: {err[:60]}")
        _log_scheduler(f"[포털 동기화 실패] {err}")
        if not auto_triggered:
            QMessageBox.warning(self, "포털 동기화 오류", f"동기화 중 오류가 발생했습니다:\n{err}")

    def load_from_file(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self, "스케줄 파일 불러오기", "",
            "All Files (*);;JSON Files (*.json)"
        )
        if file_path:
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    state = json.load(f)
                self._apply_state_dict(state)
                self._schedule_autosave()
                QMessageBox.information(self, "성공", f"스케줄을 성공적으로 불러왔습니다:\n{os.path.basename(file_path)}")
            except Exception as e:
                QMessageBox.critical(self, "불러오기 오류", f"스케줄 파일 형식이 올바르지 않거나 읽을 수 없습니다:\n{e}")
