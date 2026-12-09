import os
import re
import math
import uuid
import time
import shutil
import pygame
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel,
    QGroupBox, QComboBox, QFileDialog, QMessageBox, QProgressBar,
    QApplication, QSlider, QTextEdit, QSplitter, QListWidgetItem,
    QDialog, QCheckBox, QFrame, QDoubleSpinBox
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QTimer
from PyQt6.QtGui import QFont

from ui.daw_timeline import (
    DAWTimeline, AssetListWidget, TrackHeaderPanel, AudioClipItem,
    NUM_TRACKS, TRACK_NAMES
)
from utils.effects_generator import ensure_default_effects
from ui.shuttle_run_dialog import ShuttleRunDialog
from ui.sparring_dialog import SparringDialog
from ui.warmup_dialog import WarmupDialog


class AudioProcessorThread(QThread):
    progress = pyqtSignal(int)
    finished = pyqtSignal(str, str)

    def __init__(self, mode, params):
        super().__init__()
        self.mode = mode
        self.params = params

    def run(self):
        try:
            from pydub import AudioSegment

            if self.mode in ("mix", "preview"):
                timeline_data = list(self.params["timeline"])
                output_file = self.params["output"]
                track_vols = self.params.get("track_vols", [1.0] * NUM_TRACKS)
                track_muted = self.params.get("track_muted", [False] * NUM_TRACKS)
                track_solo = self.params.get("track_solo", [False] * NUM_TRACKS)
                has_solo = any(track_solo)

                self.progress.emit(10)
                timeline_data.sort(key=lambda x: x["time"])
                max_end_ms = 1000
                for item in timeline_data:
                    dur_sec = item.get("duration", 0.0)
                    end_ms = int(round((item["time"] + max(dur_sec, 0.0)) * 1000))
                    if end_ms > max_end_ms:
                        max_end_ms = end_ms

                bgm = AudioSegment.silent(duration=max_end_ms, frame_rate=44100)
                self.progress.emit(25)

                audio_cache: dict[str, AudioSegment] = {}
                total_clips = max(1, len(timeline_data))

                for idx, item in enumerate(timeline_data):
                    fpath = item.get("file", "")
                    if not fpath or not os.path.exists(fpath):
                        continue

                    t_idx = item.get("track", 0)
                    is_solo = track_solo[t_idx] if 0 <= t_idx < len(track_solo) else False
                    is_muted = track_muted[t_idx] if 0 <= t_idx < len(track_muted) else False
                    if (has_solo and not is_solo) or (not has_solo and is_muted):
                        continue

                    t_vol = track_vols[t_idx] if 0 <= t_idx < len(track_vols) else 1.0
                    if t_vol <= 0.005:
                        continue

                    raw_audio = audio_cache.get(fpath)
                    if raw_audio is None:
                        raw_audio = AudioSegment.from_file(fpath)
                        audio_cache[fpath] = raw_audio

                    # Non-destructive source slicing [source_start, source_start + duration]
                    src_start_ms = max(0, int(round(item.get("source_start", 0.0) * 1000)))
                    if src_start_ms >= len(raw_audio):
                        continue

                    dur_ms = int(round(item.get("duration", 0.0) * 1000))
                    if dur_ms > 0:
                        end_slice_ms = min(len(raw_audio), src_start_ms + dur_ms)
                        overlay_audio = raw_audio[src_start_ms:end_slice_ms]
                    else:
                        overlay_audio = raw_audio[src_start_ms:]

                    if len(overlay_audio) <= 0:
                        continue

                    # Non-destructive fade in/out
                    fade_in_ms = min(len(overlay_audio), max(0, int(round(item.get("fade_in", 0.0) * 1000))))
                    fade_out_ms = min(len(overlay_audio), max(0, int(round(item.get("fade_out", 0.0) * 1000))))
                    if fade_in_ms > 0:
                        overlay_audio = overlay_audio.fade_in(fade_in_ms)
                    if fade_out_ms > 0:
                        overlay_audio = overlay_audio.fade_out(fade_out_ms)

                    # Clip gain + track fader gain
                    clip_db = 20.0 * math.log10(max(t_vol, 0.005)) if t_vol != 1.0 else 0.0
                    total_db = float(item.get("vol", 0.0)) + clip_db
                    if abs(total_db) >= 0.05:
                        overlay_audio = overlay_audio + total_db

                    insert_ms = max(0, int(round(item["time"] * 1000)))
                    end_time_ms = insert_ms + len(overlay_audio)
                    if end_time_ms > len(bgm):
                        bgm = bgm + AudioSegment.silent(duration=end_time_ms - len(bgm), frame_rate=44100)

                    bgm = bgm.overlay(overlay_audio, position=insert_ms)
                    prog = 25 + int(65 * (idx + 1) / total_clips)
                    self.progress.emit(prog)

                self.progress.emit(95)
                try:
                    from pydub.effects import normalize
                    if bgm.max_dBFS >= -0.2:
                        bgm = normalize(bgm, headroom=0.5)
                except Exception:
                    pass

                base, ext = os.path.splitext(output_file)
                export_fmt = ext.lstrip(".").lower()
                if export_fmt not in ("wav", "mp3", "ogg", "m4a", "flac"):
                    export_fmt = "wav"
                    output_file = f"{output_file}.wav"
                bgm.export(output_file, format=export_fmt)
                self.progress.emit(100)

                if self.mode == "preview":
                    self.finished.emit("preview_success", output_file)
                else:
                    self.finished.emit("success", f"믹싱이 성공적으로 완료되었습니다:\n{output_file}")

        except Exception as e:
            self.finished.emit("error", f"오류 발생:\n{str(e)}")


class TTSAssetThread(QThread):
    finished = pyqtSignal(str, str, str)  # status, info (file_path or error_msg), text

    def __init__(self, tts_engine, text, speed, save_path):
        super().__init__()
        self.tts_engine = tts_engine
        self.text = text
        self.speed = speed
        self.save_path = save_path

    def run(self):
        try:
            if not self.tts_engine.load_model():
                err_msg = getattr(self.tts_engine, "last_error", "") or "TTS 엔진 로드에 실패했습니다."
                self.finished.emit("error", err_msg, self.text)
                return

            audio_data = self.tts_engine.generate_audio(self.text, speed=self.speed)
            if audio_data:
                os.makedirs(os.path.dirname(self.save_path), exist_ok=True)
                audio_data.export(self.save_path, format="wav")
                self.finished.emit("success", self.save_path, self.text)
            else:
                err_msg = getattr(self.tts_engine, "last_error", "")
                if not err_msg:
                    err_msg = (
                        "오디오 생성에 실패했습니다.\n"
                        "선택한 음성의 참조 파일이 없거나 엔진 설정 오류입니다.\n"
                        "'Edge-TTS (초고음질 온라인)' 엔진을 선택해 보세요."
                    )
                self.finished.emit("error", err_msg, self.text)
        except Exception as e:
            self.finished.emit("error", f"생성 중 에러 발생: {e}", self.text)


class AudioEditorTab(QWidget):
    _BTN_TOOL_CSS = (
        "QPushButton { background-color: #1e293b; color: #cbd5e1; border: 1px solid #334155;"
        " border-radius: 4px; padding: 4px 10px; font-weight: bold; font-size: 12px; }"
        "QPushButton:hover { background-color: #334155; color: white; }"
        "QPushButton:checked { background-color: #2563eb; color: white; border-color: #60a5fa; }"
    )
    _BTN_ACTION_CSS = (
        "QPushButton { background-color: #1e293b; color: #e2e8f0; border: 1px solid #334155;"
        " border-radius: 4px; padding: 4px 9px; font-size: 12px; }"
        "QPushButton:hover { background-color: #334155; }"
        "QPushButton:disabled { color: #64748b; background-color: #0f172a; border-color: #1e293b; }"
    )

    def __init__(self, main_window=None):
        super().__init__()
        self.main_window = main_window
        self.last_dir = ""
        self.bgm_file_path = ""
        self.bgm_length = 0.0
        self.current_time = 0.0
        self.is_playing = False
        self.is_paused = False
        self._was_playing = False
        self._is_scrubbing_timeline = False
        self._timeline_was_playing = False
        self._play_after_auto_mix = False
        self._updating_inspector = False
        self.copied_clips: list[dict] = []
        self.copied_clip = None
        self.processor = None
        self.auto_mix_path = os.path.join(os.getcwd(), "projects", "temp_tts", "auto_mix.wav")
        self.is_auto_mixing = False
        self.auto_mix_pending = False

        if not pygame.mixer.get_init():
            pygame.mixer.init()
        if pygame.mixer.get_num_channels() < 12:
            pygame.mixer.set_num_channels(12)
        pygame.mixer.set_reserved(6)
        self.preview_channel = pygame.mixer.Channel(6)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_slider)

        self.auto_mix_timer = QTimer(self)
        self.auto_mix_timer.setSingleShot(True)
        self.auto_mix_timer.timeout.connect(self.request_background_mix)

        os.makedirs("effects", exist_ok=True)
        os.makedirs(os.path.join("projects", "temp_tts"), exist_ok=True)

        self.init_ui()

    def init_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(6)

        # --- 1. 상단: 플레이어 · 편집 툴바 · 5트랙 타임라인 · 클립 인스펙터 ---
        top_widget = QWidget()
        top_layout = QVBoxLayout(top_widget)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(5)

        # 1-1. 플레이어 & 마법사 상단 바
        player_layout = QHBoxLayout()
        player_layout.setSpacing(6)
        self.bgm_lbl = QLabel("전체 타임라인 (0.0s)")
        self.bgm_lbl.setStyleSheet("font-weight: bold; color: #38bdf8;")
        btn_bgm_load = QPushButton("🎵 오디오(BGM) 추가")
        btn_bgm_load.clicked.connect(self.add_bgm_track)

        self.btn_shuttle_run = QPushButton("🏃‍♂️ 셔틀런 음원 마법사")
        self.btn_shuttle_run.setStyleSheet(
            "QPushButton { background-color: #0284c7; color: white; font-weight: bold;"
            " padding: 6px 10px; border-radius: 4px; border: 1px solid #0369a1; }"
            "QPushButton:hover { background-color: #0369a1; }"
        )
        self.btn_shuttle_run.setToolTip("🏃‍♂️ 실내 왕복달리기(셔틀런) 체력측정 및 훈련용 비프음+구령 음원을 자동 생성합니다.")
        self.btn_shuttle_run.clicked.connect(self.open_shuttle_run_wizard)

        self.btn_sparring = QPushButton("🥋 스파링 & 기능성 인터벌 마법사")
        self.btn_sparring.setStyleSheet(
            "QPushButton { background-color: #be185d; color: white; font-weight: bold;"
            " padding: 6px 10px; border-radius: 4px; border: 1px solid #9d174d; }"
            "QPushButton:hover { background-color: #9d174d; }"
        )
        self.btn_sparring.setToolTip("🥋 기능성 서킷 인터벌, 미트 릴레이, 반사 반응, 라운드 스파링 훈련 음원을 자동 생성합니다.")
        self.btn_sparring.clicked.connect(self.open_sparring_wizard)

        self.btn_warmup = QPushButton("🧘‍♂️ 준비운동·스트레칭 마법사")
        self.btn_warmup.setStyleSheet(
            "QPushButton { background-color: #0d9488; color: white; font-weight: bold;"
            " padding: 6px 10px; border-radius: 4px; border: 1px solid #0f766e; }"
            "QPushButton:hover { background-color: #0f766e; }"
        )
        self.btn_warmup.setToolTip("🧘‍♂️ 도장 정통 전신 체조, 8박자 구령, 스트레칭 등 준비운동 음원을 자동 생성합니다.")
        self.btn_warmup.clicked.connect(self.open_warmup_wizard)

        self.btn_jump_rope = QPushButton("🪢 음악줄넘기 마법사")
        self.btn_jump_rope.setStyleSheet(
            "QPushButton { background-color: #4f46e5; color: white; font-weight: bold;"
            " padding: 6px 10px; border-radius: 4px; border: 1px solid #4338ca; }"
            "QPushButton:hover { background-color: #4338ca; }"
        )
        self.btn_jump_rope.setToolTip("🪢 음악줄넘기 전용 편집 탭(진도별 세분화·BPM 비트 가이드·한/영 난이도)으로 이동합니다.")
        self.btn_jump_rope.clicked.connect(self.open_jump_rope_tab)

        self.time_lbl = QLabel("00:00.0 / 00:00.0")
        self.time_lbl.setFixedWidth(120)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.sliderPressed.connect(self.on_slider_pressed)
        self.slider.sliderMoved.connect(self.on_slider_moved)
        self.slider.sliderReleased.connect(self.on_slider_released)
        self.slider.actionTriggered.connect(self.on_slider_action)

        self.btn_play = QPushButton("▶️ 재생")
        self.btn_pause = QPushButton("⏸️ 일시정지")
        self.btn_stop = QPushButton("⏹️ 처음으로")
        self.btn_play.clicked.connect(self.play_timeline)
        self.btn_pause.clicked.connect(self.pause_timeline)
        self.btn_stop.clicked.connect(self.stop_timeline)

        player_layout.addWidget(btn_bgm_load)
        player_layout.addWidget(self.btn_shuttle_run)
        player_layout.addWidget(self.btn_sparring)
        player_layout.addWidget(self.btn_warmup)
        player_layout.addWidget(self.btn_jump_rope)
        player_layout.addWidget(self.bgm_lbl)
        player_layout.addWidget(self.time_lbl)
        player_layout.addWidget(self.slider)
        player_layout.addWidget(self.btn_play)
        player_layout.addWidget(self.btn_pause)
        player_layout.addWidget(self.btn_stop)
        top_layout.addLayout(player_layout)

        # 1-2. 직관적 DAW 편집 툴바
        toolbar_frame = QFrame()
        toolbar_frame.setStyleSheet(
            "QFrame { background-color: #0f172a; border: 1px solid #334155; border-radius: 6px; }"
        )
        toolbar_lay = QHBoxLayout(toolbar_frame)
        toolbar_lay.setContentsMargins(8, 4, 8, 4)
        toolbar_lay.setSpacing(6)

        self.btn_tool_select = QPushButton("🖱️ 선택 (V)")
        self.btn_tool_select.setCheckable(True)
        self.btn_tool_select.setChecked(True)
        self.btn_tool_select.setStyleSheet(self._BTN_TOOL_CSS)
        self.btn_tool_select.setToolTip("클립 선택, 드래그 이동(트랙 간 이동 포함), 양끝 길이 조절")

        self.btn_tool_razor = QPushButton("✂️ 가위 (C)")
        self.btn_tool_razor.setCheckable(True)
        self.btn_tool_razor.setStyleSheet(self._BTN_TOOL_CSS)
        self.btn_tool_razor.setToolTip("클립 위를 클릭한 지점에서 즉시 자릅니다")

        self.btn_tool_lock = QPushButton("🔒 잠금")
        self.btn_tool_lock.setCheckable(True)
        self.btn_tool_lock.setStyleSheet(self._BTN_TOOL_CSS)
        self.btn_tool_lock.setToolTip("켜짐: 클립 실수로 이동 방지 (어디를 클릭해도 빨간선 이동)")
        # Legacy compatibility alias
        self.cb_lock_clips = self.btn_tool_lock

        self.btn_tool_select.clicked.connect(lambda: self._on_tool_button_clicked("select"))
        self.btn_tool_razor.clicked.connect(lambda: self._on_tool_button_clicked("razor"))
        self.btn_tool_lock.clicked.connect(lambda: self._on_tool_button_clicked("lock" if self.btn_tool_lock.isChecked() else "select"))

        self.btn_split_ph = QPushButton("✂️ 빨간선 자르기 (S)")
        self.btn_split_ph.setStyleSheet(self._BTN_ACTION_CSS)
        self.btn_split_ph.setToolTip("현재 빨간선 위치에서 클립을 비파괴 분할합니다")
        self.btn_split_ph.clicked.connect(self.split_at_playhead)

        self.btn_ripple_del = QPushButton("⬅️ 삭제 후 당기기")
        self.btn_ripple_del.setStyleSheet(self._BTN_ACTION_CSS)
        self.btn_ripple_del.setToolTip("선택 클립을 삭제하고 뒤 클립들을 빈 공간만큼 앞으로 당깁니다 (Shift+Del)")
        self.btn_ripple_del.clicked.connect(lambda: self.on_clip_ripple_delete(None))

        self.btn_align_zero = QPushButton("⏮️ 0초 정렬")
        self.btn_align_zero.setStyleSheet(self._BTN_ACTION_CSS)
        self.btn_align_zero.setToolTip("선택 클립(미선택 시 전체 클립) 앞의 빈 공간을 없애 0초부터 시작하게 맞춥니다")
        self.btn_align_zero.clicked.connect(self._on_align_zero_clicked)

        self.btn_undo = QPushButton("↩️ 실행취소")
        self.btn_undo.setStyleSheet(self._BTN_ACTION_CSS)
        self.btn_undo.setEnabled(False)
        self.btn_undo.setToolTip("Ctrl+Z")

        self.btn_redo = QPushButton("↪️ 다시실행")
        self.btn_redo.setStyleSheet(self._BTN_ACTION_CSS)
        self.btn_redo.setEnabled(False)
        self.btn_redo.setToolTip("Ctrl+Y / Ctrl+Shift+Z")

        self.btn_duplicate = QPushButton("📑 복제")
        self.btn_duplicate.setStyleSheet(self._BTN_ACTION_CSS)
        self.btn_duplicate.setToolTip("선택 클립 바로 뒤에 복제 (Ctrl+D)")
        self.btn_duplicate.clicked.connect(lambda: self.on_clip_duplicate(None))

        self.btn_delete_clip = QPushButton("🗑️ 삭제")
        self.btn_delete_clip.setStyleSheet(self._BTN_ACTION_CSS)
        self.btn_delete_clip.setToolTip("선택 클립 삭제 (Del)")
        self.btn_delete_clip.clicked.connect(lambda: self.on_clip_delete(None))

        self.cb_snap = QCheckBox("🧲 스냅")
        self.cb_snap.setChecked(True)
        self.cb_snap.setStyleSheet("color: #e2e8f0; font-size: 12px;")
        self.cb_snap.setToolTip("드래그/트리밍 시 클립 경계·빨간선·박자 격자에 자동 흡착 (Alt 누르면 임시 해제)")

        btn_zoom_out = QPushButton("-")
        btn_zoom_out.setFixedWidth(24)
        btn_zoom_out.setStyleSheet(self._BTN_ACTION_CSS)
        btn_zoom_out.clicked.connect(lambda: self.zoom_slider.setValue(max(10, self.zoom_slider.value() - 20)))

        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(10, 300)
        self.zoom_slider.setValue(100)
        self.zoom_slider.setFixedWidth(95)
        self.zoom_slider.valueChanged.connect(self.on_zoom_changed)

        btn_zoom_in = QPushButton("+")
        btn_zoom_in.setFixedWidth(24)
        btn_zoom_in.setStyleSheet(self._BTN_ACTION_CSS)
        btn_zoom_in.clicked.connect(lambda: self.zoom_slider.setValue(min(300, self.zoom_slider.value() + 20)))

        self.btn_zoom_fit = QPushButton("맞춤")
        self.btn_zoom_fit.setStyleSheet(self._BTN_ACTION_CSS)
        self.btn_zoom_fit.setToolTip("전체 클립 길이에 맞춰 타임라인 가로 배율 자동 맞춤")

        toolbar_lay.addWidget(self.btn_tool_select)
        toolbar_lay.addWidget(self.btn_tool_razor)
        toolbar_lay.addWidget(self.btn_tool_lock)
        toolbar_lay.addWidget(self._make_vsep())
        toolbar_lay.addWidget(self.btn_split_ph)
        toolbar_lay.addWidget(self.btn_ripple_del)
        toolbar_lay.addWidget(self.btn_align_zero)
        toolbar_lay.addWidget(self._make_vsep())
        toolbar_lay.addWidget(self.btn_undo)
        toolbar_lay.addWidget(self.btn_redo)
        toolbar_lay.addWidget(self.btn_duplicate)
        toolbar_lay.addWidget(self.btn_delete_clip)
        toolbar_lay.addStretch(1)
        toolbar_lay.addWidget(self.cb_snap)
        toolbar_lay.addWidget(QLabel("🔍"))
        toolbar_lay.addWidget(btn_zoom_out)
        toolbar_lay.addWidget(self.zoom_slider)
        toolbar_lay.addWidget(btn_zoom_in)
        toolbar_lay.addWidget(self.btn_zoom_fit)

        top_layout.addWidget(toolbar_frame)

        # 1-3. 고정 왼쪽 트랙 헤더 + 5트랙 DAW 타임라인
        timeline_container = QFrame()
        timeline_container.setMinimumHeight(324)
        timeline_container.setStyleSheet("QFrame { background-color: #0f172a; border: 1px solid #334155; border-radius: 4px; }")
        timeline_row = QHBoxLayout(timeline_container)
        timeline_row.setContentsMargins(0, 0, 0, 0)
        timeline_row.setSpacing(0)

        self.track_header = TrackHeaderPanel()
        self.track_vol_sliders = self.track_header.vol_sliders

        self.timeline_view = DAWTimeline()
        timeline_row.addWidget(self.track_header)
        timeline_row.addWidget(self.timeline_view, stretch=1)
        top_layout.addWidget(timeline_container, stretch=1)

        # 1-4. 선택 클립 미세 조정 인스펙터 바
        inspector_frame = QFrame()
        inspector_frame.setFixedHeight(40)
        inspector_frame.setStyleSheet(
            "QFrame { background-color: #111827; border: 1px solid #334155; border-radius: 5px; }"
        )
        insp_lay = QHBoxLayout(inspector_frame)
        insp_lay.setContentsMargins(10, 3, 10, 3)
        insp_lay.setSpacing(8)

        self.lbl_inspector_hint = QLabel(
            "💡 팁: 클립 양끝 드래그로 앞/뒤 길이 조절 · 가위(C)로 클릭 즉시 자르기 · 더블클릭으로 빨간선 이동 · Space 재생 · Ctrl+Z 실행취소"
        )
        self.lbl_inspector_hint.setStyleSheet("color: #94a3b8; font-size: 12px; border: none;")
        insp_lay.addWidget(self.lbl_inspector_hint, stretch=1)

        self.inspector_controls = QWidget()
        self.inspector_controls.setStyleSheet(
            "QWidget { background: transparent; border: none; }"
            "QDoubleSpinBox { background-color: #1e293b; color: #f8fafc; border: 1px solid #475569;"
            " border-radius: 4px; padding: 2px 4px; font-weight: bold; }"
            "QDoubleSpinBox:focus { border-color: #38bdf8; }"
        )
        ic_lay = QHBoxLayout(self.inspector_controls)
        ic_lay.setContentsMargins(0, 0, 0, 0)
        ic_lay.setSpacing(6)

        self.lbl_sel_name = QLabel("")
        self.lbl_sel_name.setMaximumWidth(180)
        self.lbl_sel_name.setStyleSheet("color: #fbbf24; font-weight: bold; font-size: 12px;")

        self.spin_clip_start = QDoubleSpinBox()
        self.spin_clip_start.setRange(0.0, 36000.0)
        self.spin_clip_start.setDecimals(2)
        self.spin_clip_start.setSingleStep(0.1)
        self.spin_clip_start.setSuffix("s")
        self.spin_clip_start.setFixedWidth(78)

        self.spin_clip_dur = QDoubleSpinBox()
        self.spin_clip_dur.setRange(0.05, 36000.0)
        self.spin_clip_dur.setDecimals(2)
        self.spin_clip_dur.setSingleStep(0.1)
        self.spin_clip_dur.setSuffix("s")
        self.spin_clip_dur.setFixedWidth(78)

        self.spin_clip_vol = QDoubleSpinBox()
        self.spin_clip_vol.setRange(-30.0, 18.0)
        self.spin_clip_vol.setDecimals(1)
        self.spin_clip_vol.setSingleStep(0.5)
        self.spin_clip_vol.setSuffix("dB")
        self.spin_clip_vol.setFixedWidth(78)

        self.spin_clip_fin = QDoubleSpinBox()
        self.spin_clip_fin.setRange(0.0, 30.0)
        self.spin_clip_fin.setDecimals(1)
        self.spin_clip_fin.setSingleStep(0.2)
        self.spin_clip_fin.setSuffix("s")
        self.spin_clip_fin.setFixedWidth(68)

        self.spin_clip_fout = QDoubleSpinBox()
        self.spin_clip_fout.setRange(0.0, 30.0)
        self.spin_clip_fout.setDecimals(1)
        self.spin_clip_fout.setSingleStep(0.2)
        self.spin_clip_fout.setSuffix("s")
        self.spin_clip_fout.setFixedWidth(68)

        self.btn_restore_clip = QPushButton("↩️ 원본 복원")
        self.btn_restore_clip.setStyleSheet(self._BTN_ACTION_CSS)
        self.btn_restore_clip.clicked.connect(self._on_restore_selected_clicked)

        for lbl_txt, wid in (
            ("시작:", self.spin_clip_start),
            ("길이:", self.spin_clip_dur),
            ("볼륨:", self.spin_clip_vol),
            ("페이드IN:", self.spin_clip_fin),
            ("페이드OUT:", self.spin_clip_fout),
        ):
            lbl = QLabel(lbl_txt)
            lbl.setStyleSheet("color: #cbd5e1; font-size: 11px;")
            ic_lay.addWidget(lbl)
            ic_lay.addWidget(wid)

        ic_lay.insertWidget(0, self.lbl_sel_name)
        ic_lay.addWidget(self.btn_restore_clip)
        ic_lay.addStretch(1)
        self.inspector_controls.setVisible(False)
        insp_lay.addWidget(self.inspector_controls, stretch=1)
        top_layout.addWidget(inspector_frame)

        # 시그널 연결
        self.cb_snap.toggled.connect(self.timeline_view.set_snap_enabled)
        self.btn_undo.clicked.connect(self.timeline_view.undo)
        self.btn_redo.clicked.connect(self.timeline_view.redo)
        self.btn_zoom_fit.clicked.connect(self.timeline_view.fit_to_view)

        self.track_header.mixSettingsChanged.connect(self.trigger_auto_mix)
        self.track_header.trackClearRequested.connect(self.timeline_view.clear_track)

        self.timeline_view.playheadDisplayChanged.connect(self.track_header.set_playhead_display)
        self.timeline_view.historyChanged.connect(self._on_history_changed)
        self.timeline_view.selectionInfoChanged.connect(self._refresh_inspector)
        self.timeline_view.toolModeChanged.connect(self._sync_tool_buttons)
        self.timeline_view.zoomChanged.connect(self._sync_zoom_slider)
        self.timeline_view.playPauseRequested.connect(self.toggle_play_pause)

        self.timeline_view.itemDropped.connect(self.on_item_dropped_on_timeline)
        self.timeline_view.externalFileDropped.connect(self.on_external_file_dropped)
        self.timeline_view.clipSplitRequested.connect(self.on_clip_split)
        self.timeline_view.clipSplitAtTimeRequested.connect(self.split_clip_at_time)
        self.timeline_view.clipTrimRequested.connect(self.on_clip_trim)
        self.timeline_view.clipRestoreRequested.connect(self.on_clip_restore)
        self.timeline_view.clipFadeRequested.connect(self.on_clip_fade)
        self.timeline_view.clipCopyRequested.connect(self.on_clip_copy)
        self.timeline_view.clipDeleteRequested.connect(self.on_clip_delete)
        self.timeline_view.clipRippleDeleteRequested.connect(self.on_clip_ripple_delete)
        self.timeline_view.clipDuplicateRequested.connect(self.on_clip_duplicate)
        self.timeline_view.alignToZeroRequested.connect(self.on_align_to_zero)
        self.timeline_view.pasteRequested.connect(self.on_paste_requested)
        self.timeline_view.playheadSeek.connect(self.on_playhead_seek)
        self.timeline_view.timelineChanged.connect(self.trigger_auto_mix)

        self.spin_clip_start.valueChanged.connect(self._on_inspector_changed)
        self.spin_clip_dur.valueChanged.connect(self._on_inspector_changed)
        self.spin_clip_vol.valueChanged.connect(self._on_inspector_changed)
        self.spin_clip_fin.valueChanged.connect(self._on_inspector_changed)
        self.spin_clip_fout.valueChanged.connect(self._on_inspector_changed)

        # --- 2. 하단: 보관함 및 생성기 ---
        bottom_widget = QWidget()
        bottom_layout = QHBoxLayout(bottom_widget)
        bottom_layout.setContentsMargins(0, 0, 0, 0)

        lib_group = QGroupBox("🗂️ 만들어둔 소리 보관함 (타임라인으로 드래그 또는 더블클릭)")
        lib_layout = QVBoxLayout()
        self.asset_list = AssetListWidget()
        self.asset_list.itemDoubleClicked.connect(self.insert_asset_at_playhead)
        lib_layout.addWidget(self.asset_list)

        lib_btn_row = QHBoxLayout()
        btn_add_ext = QPushButton("➕ 외부 효과음/오디오 불러오기")
        btn_add_ext.clicked.connect(self.add_external_asset)
        btn_insert_at_ph = QPushButton("📍 빨간선 위치에 바로 넣기")
        btn_insert_at_ph.clicked.connect(lambda: self.insert_asset_at_playhead(self.asset_list.currentItem()))
        lib_btn_row.addWidget(btn_add_ext)
        lib_btn_row.addWidget(btn_insert_at_ph)
        lib_layout.addLayout(lib_btn_row)
        lib_group.setLayout(lib_layout)

        self.load_default_effects_to_library()

        gen_group = QGroupBox("✍️ 즉시 TTS 만들어서 보관함에 넣기")
        gen_layout = QVBoxLayout()
        self.insert_text = QTextEdit()
        self.insert_text.setPlaceholderText("여기에 텍스트를 입력하고 버튼을 누르세요. (예: 다 같이 준비, 하앗!)")

        import sys
        font = self.insert_text.font()
        font.setFamily("Apple SD Gothic Neo" if sys.platform == "darwin" else "Malgun Gothic")
        font.setPointSize(14)
        self.insert_text.setFont(font)
        self.btn_insert = QPushButton("🎙️ TTS 생성 후 보관함에 추가")
        self.btn_insert.setStyleSheet("background-color: #f39c12; color: white; font-weight: bold; padding: 12px;")
        self.btn_insert.clicked.connect(self.generate_tts_to_asset)

        engine_status_layout = QHBoxLayout()
        self.engine_status_lbl = QLabel("확인 중...")
        self.engine_status_lbl.setStyleSheet("color: gray; font-size: 11px;")
        btn_reset_engine = QPushButton("⚠️ 엔진 잠금 강제 해제")
        btn_reset_engine.setStyleSheet("background-color: #c0392b; color: white; font-size: 10px; padding: 3px 6px;")
        btn_reset_engine.setToolTip("이전에 오류 이후 엔진이 잠기면 누르세요")
        btn_reset_engine.clicked.connect(self.force_reset_engine)
        engine_status_layout.addWidget(self.engine_status_lbl)
        engine_status_layout.addWidget(btn_reset_engine)

        gen_layout.addWidget(self.insert_text)
        gen_layout.addWidget(self.btn_insert)
        gen_layout.addLayout(engine_status_layout)
        gen_group.setLayout(gen_layout)

        self.engine_status_timer = QTimer(self)
        self.engine_status_timer.timeout.connect(self.refresh_engine_status)
        self.engine_status_timer.start(1000)

        bottom_layout.addWidget(lib_group, stretch=2)
        bottom_layout.addWidget(gen_group, stretch=1)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(top_widget)
        splitter.addWidget(bottom_widget)
        splitter.setSizes([500, 180])
        main_layout.addWidget(splitter, stretch=1)

        # --- 3. 최종 출력 ---
        export_group = QGroupBox("🚀 최종 믹싱 및 다운로드")
        export_layout = QVBoxLayout()
        h_export = QHBoxLayout()
        self.format_combo = QComboBox()
        self.format_combo.addItems(["wav", "mp3", "ogg"])
        self.btn_preview_mix = QPushButton("🎧 전체 타임라인 미리듣기")
        self.btn_preview_mix.setStyleSheet("background-color: #27ae60; color: white; font-weight: bold; padding: 10px;")
        self.btn_preview_mix.clicked.connect(self.preview_full_mix)
        self.btn_export = QPushButton("🚀 최종 믹싱 파일 저장 (Export)")
        self.btn_export.setStyleSheet("background-color: #e74c3c; color: white; font-weight: bold; padding: 10px;")
        self.btn_export.clicked.connect(self.exec_mixing)

        h_export.addWidget(QLabel("저장 포맷:"))
        h_export.addWidget(self.format_combo)
        h_export.addWidget(self.btn_preview_mix)
        h_export.addWidget(self.btn_export)
        export_layout.addLayout(h_export)
        self.progress_bar = QProgressBar()
        export_layout.addWidget(self.progress_bar)
        export_group.setLayout(export_layout)
        main_layout.addWidget(export_group)

    @staticmethod
    def _make_vsep() -> QFrame:
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.VLine)
        sep.setStyleSheet("color: #334155;")
        return sep

    # ── 툴바 / 인스펙터 / 상태 동기화 ────────────────────────
    def _on_tool_button_clicked(self, mode: str):
        self.timeline_view.set_tool_mode(mode)

    def _sync_tool_buttons(self, mode: str):
        for btn, key in (
            (self.btn_tool_select, "select"),
            (self.btn_tool_razor, "razor"),
            (self.btn_tool_lock, "lock"),
        ):
            btn.blockSignals(True)
            btn.setChecked(mode == key)
            btn.blockSignals(False)

    def _on_history_changed(self, can_undo: bool, can_redo: bool):
        self.btn_undo.setEnabled(can_undo)
        self.btn_redo.setEnabled(can_redo)

    def _sync_zoom_slider(self, pps_val: int):
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(max(10, min(300, int(pps_val))))
        self.zoom_slider.blockSignals(False)

    def on_zoom_changed(self, val):
        self.timeline_view._apply_zoom(val)

    def _refresh_inspector(self):
        sel = self.timeline_view.selected_clips()
        if len(sel) == 1:
            clip = sel[0]
            self.lbl_inspector_hint.setVisible(False)
            self.inspector_controls.setVisible(True)
            self._updating_inspector = True
            try:
                self.lbl_sel_name.setText(clip.text)
                self.spin_clip_start.setValue(clip.time_sec)
                max_dur = max(0.05, clip.source_duration_sec - clip.source_start_sec)
                self.spin_clip_dur.setRange(0.05, max_dur)
                self.spin_clip_dur.setValue(clip.duration_sec)
                self.spin_clip_vol.setValue(clip.vol_db)
                self.spin_clip_fin.setRange(0.0, max(0.0, clip.duration_sec))
                self.spin_clip_fin.setValue(clip.fade_in_sec)
                self.spin_clip_fout.setRange(0.0, max(0.0, clip.duration_sec))
                self.spin_clip_fout.setValue(clip.fade_out_sec)
                self.btn_restore_clip.setEnabled(clip.is_trimmed())
            finally:
                self._updating_inspector = False
        elif len(sel) > 1:
            self.inspector_controls.setVisible(False)
            self.lbl_inspector_hint.setVisible(True)
            self.lbl_inspector_hint.setText(
                f"선택됨: {len(sel)}개 클립 (함께 드래그 이동 · Del 삭제 · Shift+Del 삭제 후 당기기 · Ctrl+D 복제)"
            )
        else:
            self.inspector_controls.setVisible(False)
            self.lbl_inspector_hint.setVisible(True)
            self.lbl_inspector_hint.setText(
                "💡 팁: 클립 양끝 드래그로 앞/뒤 길이 조절 · 가위(C)로 클릭 즉시 자르기 · 더블클릭으로 빨간선 이동 · Space 재생 · Ctrl+Z 실행취소"
            )

    def _on_inspector_changed(self, _val=None):
        if self._updating_inspector:
            return
        sel = self.timeline_view.selected_clips()
        if len(sel) != 1:
            return
        clip = sel[0]
        self.timeline_view.push_undo_state()
        clip.time_sec = max(0.0, self.spin_clip_start.value())
        max_dur = max(0.05, clip.source_duration_sec - clip.source_start_sec)
        clip.duration_sec = max(0.05, min(max_dur, self.spin_clip_dur.value()))
        clip.vol_db = self.spin_clip_vol.value()
        clip.fade_in_sec = max(0.0, min(clip.duration_sec, self.spin_clip_fin.value()))
        clip.fade_out_sec = max(0.0, min(clip.duration_sec, self.spin_clip_fout.value()))
        clip._update_geometry()
        self.timeline_view._ensure_duration_for_clips()
        self.timeline_view.timelineChanged.emit()
        self._refresh_inspector()

    def _on_restore_selected_clicked(self):
        sel = self.timeline_view.selected_clips()
        if len(sel) == 1:
            self.on_clip_restore(sel[0])

    def _on_align_zero_clicked(self):
        has_sel = len(self.timeline_view.selected_clips()) > 0
        self.on_align_to_zero(has_sel)

    def toggle_play_pause(self):
        if self.is_playing:
            self.pause_timeline()
        else:
            self.play_timeline()

    # ── 믹싱 & 재생 ──────────────────────────────────────────
    def _release_mixer_file(self):
        """Windows에서 pygame.mixer.music이 파일을 점유해 덮어쓰기/삭제가 실패하는 문제 방지"""
        try:
            if pygame.mixer.get_init():
                pygame.mixer.music.stop()
                if hasattr(pygame.mixer.music, "unload"):
                    pygame.mixer.music.unload()
        except Exception:
            pass
        self.is_playing = False
        self.is_paused = False
        if hasattr(self, "timer") and self.timer.isActive():
            self.timer.stop()

    def _collect_mix_params(self, output_file: str) -> dict:
        return {
            "timeline": self.timeline_view.get_timeline_data(),
            "output": output_file,
            "track_vols": self.track_header.get_track_volumes(),
            "track_muted": self.track_header.get_track_muted(),
            "track_solo": self.track_header.get_track_solo(),
        }

    def trigger_auto_mix(self):
        self.auto_mix_timer.start(450)

    def request_background_mix(self):
        if self.is_auto_mixing:
            self.auto_mix_pending = True
            return

        timeline_data = self.timeline_view.get_timeline_data()
        if not timeline_data:
            self.bgm_length = 0.0
            self.update_ui_time()
            self._release_mixer_file()
            if os.path.exists(self.auto_mix_path):
                try:
                    os.remove(self.auto_mix_path)
                except Exception:
                    pass
            return

        max_len = 0.0
        for item in timeline_data:
            end_t = item["time"] + item.get("duration", 0.0)
            if end_t > max_len:
                max_len = end_t

        self.bgm_length = max(max_len, 1.0)

        mix_dir = os.path.dirname(self.auto_mix_path)
        os.makedirs(mix_dir, exist_ok=True)
        tmp_mix_path = os.path.join(mix_dir, f"auto_mix_{uuid.uuid4().hex[:8]}.wav")

        params = self._collect_mix_params(tmp_mix_path)

        self.is_auto_mixing = True
        self.bgm_lbl.setText("⚙️ 오디오 믹싱 중...")

        self.auto_mixer = AudioProcessorThread("preview", params)
        self.auto_mixer.finished.connect(self.on_auto_mix_finished)
        self.auto_mixer.start()

    def on_auto_mix_finished(self, status, msg):
        self.is_auto_mixing = False
        if status == "preview_success":
            try:
                from pydub import AudioSegment
                self._release_mixer_file()
                old_path = self.auto_mix_path
                self.auto_mix_path = msg
                if old_path and old_path != self.auto_mix_path and os.path.exists(old_path):
                    try:
                        os.remove(old_path)
                    except Exception:
                        pass
                audio = AudioSegment.from_file(self.auto_mix_path)
                self.bgm_length = len(audio) / 1000.0
                if self.bgm_length > 0:
                    self.current_time = max(0.0, min(self.current_time, self.bgm_length))
                self.bgm_lbl.setText("✅ 실시간 재생 준비 완료")
                self.update_ui_time()
                self.timeline_view.set_playhead_time(self.current_time)
            except Exception as e:
                print(f"[AudioEditor] 믹싱 결과 로드 오류: {e}")
                self.bgm_lbl.setText("⚠️ 오디오 준비 오류 (재시도 필요)")
                self._play_after_auto_mix = False
        else:
            print(f"[AudioEditor] 자동 믹싱 실패: {msg}")
            self.bgm_lbl.setText("❌ 오디오 믹싱 실패 (파일 확인 필요)")
            self._play_after_auto_mix = False

        if self.auto_mix_pending:
            self.auto_mix_pending = False
            self.request_background_mix()
        elif self._play_after_auto_mix and status == "preview_success":
            self._play_after_auto_mix = False
            self.play_timeline()

    def add_bgm_track(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "오디오(BGM) 추가", self.last_dir, "Audio Files (*.wav *.mp3 *.ogg *.m4a *.flac)"
        )
        if path:
            self.last_dir = os.path.dirname(path)
            self.on_external_file_dropped(path, 0.0, 0)

    def _probe_audio_duration(self, file_path: str) -> float:
        try:
            from pydub import AudioSegment
            return len(AudioSegment.from_file(file_path)) / 1000.0
        except Exception:
            import soundfile as sf
            info = sf.info(file_path)
            return float(info.frames) / float(max(info.samplerate, 1))

    def on_external_file_dropped(self, file_path: str, time_sec: float, track_idx: int):
        try:
            duration_sec = self._probe_audio_duration(file_path)
        except Exception as e:
            QMessageBox.warning(self, "오류", f"오디오 로드 실패: {e}")
            return
        prefix = "[BGM]" if track_idx == 0 else "[효과음]"
        self.timeline_view.push_undo_state()
        self.timeline_view.add_clip(
            f"{prefix} {os.path.basename(file_path)}",
            file_path,
            max(0.0, time_sec),
            track_idx,
            duration_sec,
        )

    def format_time(self, seconds):
        m = int(seconds // 60)
        s = seconds % 60
        return f"{m:02d}:{s:04.1f}"

    def update_ui_time(self):
        self.time_lbl.setText(f"{self.format_time(self.current_time)} / {self.format_time(self.bgm_length)}")
        if self.bgm_length > 0 and not self.slider.isSliderDown():
            val = int((self.current_time / self.bgm_length) * 1000)
            self.slider.blockSignals(True)
            self.slider.setValue(val)
            self.slider.blockSignals(False)

    def play_timeline(self):
        if self.auto_mix_timer.isActive():
            self.auto_mix_timer.stop()
            self._play_after_auto_mix = True
            self.request_background_mix()
            return
        if self.is_auto_mixing:
            self._play_after_auto_mix = True
            self.bgm_lbl.setText("⏳ 믹싱 완료 후 자동 재생됩니다...")
            return
        if not os.path.exists(self.auto_mix_path):
            QMessageBox.information(self, "알림", "타임라인에 재생할 클립이 없습니다.")
            return

        if not pygame.mixer.get_init():
            try:
                pygame.mixer.init()
            except Exception as e:
                QMessageBox.warning(self, "오디오 장치 오류", f"사운드 장치를 초기화할 수 없습니다: {e}")
                return

        if self.bgm_length > 0 and self.current_time >= self.bgm_length - 0.2:
            self.current_time = 0.0
            self.update_ui_time()
            self.timeline_view.set_playhead_time(0.0)

        if getattr(self, "is_paused", False) and pygame.mixer.music.get_busy():
            try:
                pygame.mixer.music.unpause()
                self.is_playing = True
                self.is_paused = False
                self.play_start_time = time.time()
                self.play_start_offset = self.current_time
                self.timer.start(50)
                return
            except Exception:
                pass

        if not self.is_playing:
            try:
                pygame.mixer.music.stop()
                pygame.mixer.music.load(self.auto_mix_path)
                pygame.mixer.music.set_volume(1.0)
                pygame.mixer.music.play(start=self.current_time)
                self.is_playing = True
                self.is_paused = False
                self.play_start_time = time.time()
                self.play_start_offset = self.current_time
                self.timer.start(50)
            except Exception as e:
                QMessageBox.warning(self, "재생 실패", f"오디오를 재생할 수 없습니다:\n{e}")

    def pause_timeline(self):
        if self.is_playing:
            pygame.mixer.music.pause()
            self.is_playing = False
            self.is_paused = True
            self.timer.stop()

    def stop_timeline(self):
        self._play_after_auto_mix = False
        self._release_mixer_file()
        self.current_time = 0.0
        self.update_ui_time()
        self.timeline_view.set_playhead_time(0.0)

    def update_slider(self):
        if self.is_playing:
            elapsed = time.time() - self.play_start_time
            self.current_time = self.play_start_offset + elapsed
            if self.current_time >= self.bgm_length and self.bgm_length > 0:
                self.stop_timeline()
                return
            self.update_ui_time()
            self.timeline_view.set_playhead_time(self.current_time, auto_scroll=True)

    def on_slider_pressed(self):
        if self.is_playing:
            self.pause_timeline()
            self._was_playing = True
        else:
            self._was_playing = False

    def on_slider_moved(self, val):
        if self.bgm_length <= 0:
            return
        self.current_time = (val / 1000.0) * self.bgm_length
        self.time_lbl.setText(f"{self.format_time(self.current_time)} / {self.format_time(self.bgm_length)}")
        self.timeline_view.set_playhead_time(self.current_time, auto_scroll=True)

    def on_slider_action(self, action):
        if action in (
            QSlider.SliderAction.SliderPageStepAdd,
            QSlider.SliderAction.SliderPageStepSub,
        ) and not self.slider.isSliderDown():
            QTimer.singleShot(0, self._seek_to_slider_position)

    def _seek_to_slider_position(self):
        if self.bgm_length <= 0:
            return
        was_playing = self.is_playing
        val = self.slider.value()
        self.current_time = (val / 1000.0) * self.bgm_length
        self.is_paused = False
        try:
            if pygame.mixer.get_init():
                pygame.mixer.music.stop()
        except Exception:
            pass
        if hasattr(self, "timer") and self.timer.isActive():
            self.timer.stop()
        self.update_ui_time()
        self.timeline_view.set_playhead_time(self.current_time)
        if was_playing:
            self.is_playing = False
            self.play_timeline()

    def on_slider_released(self):
        val = self.slider.value()
        self.current_time = (val / 1000.0) * self.bgm_length
        self.is_paused = False
        try:
            if pygame.mixer.get_init():
                pygame.mixer.music.stop()
        except Exception:
            pass
        self.update_ui_time()
        self.timeline_view.set_playhead_time(self.current_time)
        if self._was_playing:
            self.is_playing = False
            self.play_timeline()

    # ── 에셋 관리 ──────────────────────────────────────────
    def generate_tts_to_asset(self):
        text = self.insert_text.toPlainText().strip()
        if not text:
            QMessageBox.warning(self, "경고", "생성할 텍스트를 입력하세요.")
            return
        if not self.main_window:
            return

        if self.main_window.tts_engine.is_busy:
            QMessageBox.warning(
                self, "생성 불가",
                "현재 다른 탭에서 음성을 생성하는 중입니다.\n잠시 후 다시 시도해 주세요.",
            )
            return

        speed_val = self.main_window.speed_slider.value() / 10.0
        engine_name = self.main_window.engine_combo.currentText()
        voice_name = self.main_window.voice_combo.currentText()

        self.main_window.tts_engine.switch_engine(engine_name)
        self.main_window.tts_engine.set_voice(voice_name)
        self.main_window.tts_engine.use_api = False

        temp_filename = f"{uuid.uuid4().hex[:8]}.wav"
        save_path = os.path.join("projects", "temp_tts", temp_filename)

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.insert_text.clearFocus()
        self.insert_text.setReadOnly(True)
        self.btn_insert.setText("⚙️ 변환 중...")

        self.tts_thread = TTSAssetThread(self.main_window.tts_engine, text, speed_val, save_path)
        self.tts_thread.finished.connect(self.on_tts_generated)
        self.tts_thread.start()

    def on_tts_generated(self, status, info, text):
        try:
            QApplication.restoreOverrideCursor()
        except Exception:
            pass
        self.insert_text.setReadOnly(False)
        self.btn_insert.setText("🎙️ TTS 생성 후 보관함에 추가")

        if status == "success":
            self.add_asset_item(f"[TTS] {text}", info)
            self.insert_text.clear()
            self.bgm_lbl.setText("✅ 음성 변환 완료! 보관함에서 더블클릭해 타임라인에 넣으세요.")
        else:
            QMessageBox.warning(self, "오류", info)

    def refresh_engine_status(self):
        if not self.main_window:
            return
        engine = self.main_window.tts_engine
        if engine.is_busy:
            self.engine_status_lbl.setText("🔴 엔진 사용 중 (생성 중...)")
            self.engine_status_lbl.setStyleSheet("color: #e74c3c; font-size: 11px; font-weight: bold;")
        else:
            self.engine_status_lbl.setText("🟢 엔진 준비됨 (생성 가능)")
            self.engine_status_lbl.setStyleSheet("color: #27ae60; font-size: 11px;")

    def force_reset_engine(self):
        if not self.main_window:
            return
        self.main_window.tts_engine.is_busy = False
        QApplication.restoreOverrideCursor()
        self.insert_text.setDisabled(False)
        QMessageBox.information(
            self, "초기화 완료",
            "엔진 잠금이 강제로 해제되었습니다.\n이제 다시 TTS 생성이 가능합니다.",
        )

    def add_external_asset(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "오디오 파일 선택", self.last_dir, "Audio Files (*.wav *.mp3 *.m4a *.ogg *.flac)"
        )
        if path:
            self.last_dir = os.path.dirname(path)
            self.add_asset_item(f"[효과음] {os.path.basename(path)}", path)

    def add_asset_item(self, display_text, file_path):
        item = QListWidgetItem(display_text)
        item.setData(Qt.ItemDataRole.UserRole, file_path)
        self.asset_list.addItem(item)

    def insert_asset_at_playhead(self, list_item):
        if list_item is None:
            QMessageBox.information(self, "알림", "보관함에서 타임라인에 넣을 소리를 먼저 선택하세요.")
            return
        file_path = list_item.data(Qt.ItemDataRole.UserRole)
        text = list_item.text()
        if not file_path or not os.path.exists(file_path):
            QMessageBox.warning(self, "오류", "오디오 파일을 찾을 수 없습니다.")
            return
        try:
            duration_sec = self._probe_audio_duration(file_path)
        except Exception as e:
            QMessageBox.warning(self, "오류", f"오디오 로드 실패: {e}")
            return
        if "[BGM]" in text:
            tr = 0
        elif "[효과음]" in text:
            tr = 1
        elif "[TTS]" in text:
            tr = 2
        else:
            tr = 4
        t = max(0.0, self.timeline_view.playhead_time)
        self.timeline_view.push_undo_state()
        clip = self.timeline_view.add_clip(text, file_path, t, tr, duration_sec)
        self.timeline_view._scene.clearSelection()
        clip.setSelected(True)
        self.timeline_view.selectionInfoChanged.emit()

    def on_item_dropped_on_timeline(self, text, file_path, time_sec, track_idx):
        try:
            duration_sec = self._probe_audio_duration(file_path)
        except Exception as e:
            QMessageBox.warning(self, "오류", f"오디오 로드 실패: {e}")
            return
        self.timeline_view.push_undo_state()
        clip = self.timeline_view.add_clip(text, file_path, time_sec, track_idx, duration_sec)
        self.timeline_view._scene.clearSelection()
        clip.setSelected(True)
        self.timeline_view.selectionInfoChanged.emit()

    # ── 비파괴 타임라인 편집 핸들러 ──────────────────────────
    @staticmethod
    def _clean_split_title(title: str) -> str:
        return re.sub(r"\s+\(\d+\)$", "", title or "클립")

    def split_at_playhead(self) -> bool:
        ph = max(0.0, self.timeline_view.playhead_time)
        selected = self.timeline_view.selected_clips()
        targets = [
            c for c in selected
            if (c.time_sec + 0.05) <= ph <= (c.time_sec + c.duration_sec - 0.05)
        ]
        if not targets:
            targets = [
                c for c in self.timeline_view.all_clips()
                if (c.time_sec + 0.05) <= ph <= (c.time_sec + c.duration_sec - 0.05)
            ]
        if not targets:
            self.bgm_lbl.setText("⚠️ 빨간선 위치에 자를 클립이 없습니다.")
            return False

        self.timeline_view.push_undo_state()
        self.timeline_view.blockSignals(True)
        last_right = None
        try:
            for item in targets:
                res = self.split_clip_at_time(item, ph, push_undo=False, _batched=True)
                if res:
                    last_right = res[1]
            if last_right is not None:
                self.timeline_view._scene.clearSelection()
                last_right.setSelected(True)
        finally:
            self.timeline_view.blockSignals(False)

        self.timeline_view._ensure_duration_for_clips()
        self.timeline_view.timelineChanged.emit()
        self.timeline_view.selectionInfoChanged.emit()
        return True

    def on_clip_split(self, item_or_items):
        if item_or_items is None:
            self.split_at_playhead()
            return
        if isinstance(item_or_items, list):
            self.split_at_playhead()
            return
        ph = self.timeline_view.playhead_time
        if not ((item_or_items.time_sec + 0.05) <= ph <= (item_or_items.time_sec + item_or_items.duration_sec - 0.05)):
            self.bgm_lbl.setText("⚠️ 자르기 기준선(빨간 줄)을 클립 중간으로 옮긴 뒤 자르세요.")
            return
        self.split_clip_at_time(item_or_items, ph, push_undo=True)

    def split_clip_at_time(
        self,
        item: AudioClipItem,
        split_time_sec: float,
        push_undo: bool = True,
        _batched: bool = False,
    ):
        offset = split_time_sec - item.time_sec
        if offset < 0.05 or offset > (item.duration_sec - 0.05):
            if not _batched:
                self.bgm_lbl.setText("⚠️ 자르기 위치가 클립 양끝에 너무 가깝습니다.")
            return None

        if push_undo:
            self.timeline_view.push_undo_state()

        base_txt = self._clean_split_title(item.text)
        left_dur = offset
        right_dur = item.duration_sec - offset
        left_fin = min(item.fade_in_sec, left_dur)
        right_fout = min(item.fade_out_sec, right_dur)

        was_blocked = self.timeline_view.signalsBlocked()
        self.timeline_view.blockSignals(True)
        try:
            self.timeline_view.scene().removeItem(item)
            left_clip = self.timeline_view._add_clip_internal(
                text=f"{base_txt} (1)",
                file_path=item.file_path,
                time_sec=item.time_sec,
                track_idx=item.track_idx,
                duration_sec=left_dur,
                vol_db=item.vol_db,
                source_start_sec=item.source_start_sec,
                source_duration_sec=item.source_duration_sec,
                fade_in_sec=left_fin,
                fade_out_sec=0.0,
            )
            right_clip = self.timeline_view._add_clip_internal(
                text=f"{base_txt} (2)",
                file_path=item.file_path,
                time_sec=item.time_sec + offset,
                track_idx=item.track_idx,
                duration_sec=right_dur,
                vol_db=item.vol_db,
                source_start_sec=item.source_start_sec + offset,
                source_duration_sec=item.source_duration_sec,
                fade_in_sec=0.0,
                fade_out_sec=right_fout,
            )
            if not _batched:
                self.timeline_view._scene.clearSelection()
                right_clip.setSelected(True)
        finally:
            self.timeline_view.blockSignals(was_blocked)

        if not _batched:
            self.timeline_view._ensure_duration_for_clips()
            self.timeline_view.timelineChanged.emit()
            self.timeline_view.selectionInfoChanged.emit()

        return left_clip, right_clip

    def on_clip_trim(self, item: AudioClipItem, side: str, cut_time_sec: float):
        offset = cut_time_sec - item.time_sec
        if offset < 0.05 or offset > (item.duration_sec - 0.05):
            return
        self.timeline_view.push_undo_state()
        if side == "left":
            item.time_sec = cut_time_sec
            item.source_start_sec += offset
            item.duration_sec -= offset
            item.fade_in_sec = 0.0
            item.fade_out_sec = min(item.fade_out_sec, item.duration_sec)
        else:
            item.duration_sec = offset
            item.fade_out_sec = 0.0
            item.fade_in_sec = min(item.fade_in_sec, item.duration_sec)
        item._update_geometry()
        self.timeline_view._ensure_duration_for_clips()
        self.timeline_view.timelineChanged.emit()
        self.timeline_view.selectionInfoChanged.emit()

    def on_clip_restore(self, item: AudioClipItem):
        if not item.is_trimmed():
            return
        self.timeline_view.push_undo_state()
        item.source_start_sec = 0.0
        item.duration_sec = item.source_duration_sec
        item._update_geometry()
        self.timeline_view._ensure_duration_for_clips()
        self.timeline_view.timelineChanged.emit()
        self.timeline_view.selectionInfoChanged.emit()

    def on_clip_fade(self, item_or_items, fade_type: str):
        items = item_or_items if isinstance(item_or_items, list) else [item_or_items]
        items = [c for c in items if isinstance(c, AudioClipItem)]
        if not items:
            return
        self.timeline_view.push_undo_state()
        for c in items:
            if fade_type == "in":
                c.fade_in_sec = min(1.0, c.duration_sec * 0.5)
            elif fade_type == "out":
                c.fade_out_sec = min(1.0, c.duration_sec * 0.5)
            else:
                c.fade_in_sec = 0.0
                c.fade_out_sec = 0.0
            c._update_geometry()
        self.timeline_view.timelineChanged.emit()
        self.timeline_view.selectionInfoChanged.emit()

    def on_clip_copy(self, item_or_items):
        if isinstance(item_or_items, list):
            items = [c for c in item_or_items if isinstance(c, AudioClipItem)]
        elif isinstance(item_or_items, AudioClipItem):
            items = [item_or_items]
        else:
            items = self.timeline_view.selected_clips()
        if not items:
            return
        self.copied_clips = [c.to_dict() for c in items]
        self.copied_clip = self.copied_clips[0]
        self.bgm_lbl.setText(f"📋 {len(self.copied_clips)}개 클립 복사됨 (Ctrl+V로 붙여넣기)")

    def on_clip_delete(self, item_or_items=None):
        if isinstance(item_or_items, list):
            items = [c for c in item_or_items if isinstance(c, AudioClipItem)]
        elif isinstance(item_or_items, AudioClipItem):
            items = [item_or_items]
        else:
            items = self.timeline_view.selected_clips()
        if not items:
            return
        self.timeline_view.push_undo_state()
        for c in items:
            if c.scene() is self.timeline_view.scene():
                self.timeline_view.scene().removeItem(c)
        self.timeline_view._ensure_duration_for_clips()
        self.timeline_view.timelineChanged.emit()
        self.timeline_view.selectionInfoChanged.emit()

    def on_clip_ripple_delete(self, items=None):
        targets = items if items else self.timeline_view.selected_clips()
        targets = [c for c in targets if isinstance(c, AudioClipItem)]
        if not targets:
            return
        self.timeline_view.push_undo_state()

        removed_by_track: dict[int, list[tuple[float, float]]] = {}
        target_set = set(targets)
        for c in targets:
            removed_by_track.setdefault(c.track_idx, []).append((c.time_sec, c.duration_sec))
            if c.scene() is self.timeline_view.scene():
                self.timeline_view.scene().removeItem(c)

        for tr, spans in removed_by_track.items():
            for c in self.timeline_view.all_clips():
                if c.track_idx == tr and c not in target_set:
                    shift = sum(dur for t0, dur in spans if (t0 + dur) <= c.time_sec + 1e-3)
                    if shift > 0.0:
                        c.time_sec = max(0.0, c.time_sec - shift)
                        c._update_geometry()

        self.timeline_view._ensure_duration_for_clips()
        self.timeline_view.timelineChanged.emit()
        self.timeline_view.selectionInfoChanged.emit()

    def on_align_to_zero(self, selected_only: bool = False):
        targets = self.timeline_view.selected_clips() if selected_only else self.timeline_view.all_clips()
        if not targets:
            return
        min_t = min(c.time_sec for c in targets)
        if min_t <= 1e-4:
            return
        self.timeline_view.push_undo_state()
        for c in targets:
            c.time_sec = max(0.0, c.time_sec - min_t)
            c._update_geometry()
        self.timeline_view._ensure_duration_for_clips()
        self.timeline_view.timelineChanged.emit()
        self.timeline_view.selectionInfoChanged.emit()

    def on_clip_duplicate(self, items=None):
        targets = items if items else self.timeline_view.selected_clips()
        targets = [c for c in targets if isinstance(c, AudioClipItem)]
        if not targets:
            return
        min_t = min(c.time_sec for c in targets)
        max_end = max(c.time_sec + c.duration_sec for c in targets)
        span = max(0.1, max_end - min_t)

        self.timeline_view.push_undo_state()
        self.timeline_view.blockSignals(True)
        new_clips = []
        try:
            for c in targets:
                nc = self.timeline_view._add_clip_internal(
                    text=c.text,
                    file_path=c.file_path,
                    time_sec=c.time_sec + span,
                    track_idx=c.track_idx,
                    duration_sec=c.duration_sec,
                    vol_db=c.vol_db,
                    source_start_sec=c.source_start_sec,
                    source_duration_sec=c.source_duration_sec,
                    fade_in_sec=c.fade_in_sec,
                    fade_out_sec=c.fade_out_sec,
                )
                new_clips.append(nc)
            self.timeline_view._scene.clearSelection()
            for nc in new_clips:
                nc.setSelected(True)
        finally:
            self.timeline_view.blockSignals(False)
        self.timeline_view._ensure_duration_for_clips()
        self.timeline_view.timelineChanged.emit()
        self.timeline_view.selectionInfoChanged.emit()

    def on_paste_requested(self, time_sec: float, track_idx: int):
        if not self.copied_clips:
            selected_items = self.asset_list.selectedItems()
            if not selected_items:
                self.bgm_lbl.setText("⚠️ 먼저 클립을 복사하거나 보관함에서 소리를 선택하세요.")
                return
            item = selected_items[0]
            file_path = item.data(Qt.ItemDataRole.UserRole)
            text = item.text()
            try:
                duration_sec = self._probe_audio_duration(file_path)
                self.timeline_view.push_undo_state()
                clip = self.timeline_view.add_clip(text, file_path, time_sec, track_idx, duration_sec)
                self.timeline_view._scene.clearSelection()
                clip.setSelected(True)
                self.timeline_view.selectionInfoChanged.emit()
            except Exception as e:
                QMessageBox.warning(self, "오류", f"오디오 로드 실패: {e}")
            return

        min_t = min(c["time"] for c in self.copied_clips)
        min_tr = min(c["track"] for c in self.copied_clips)
        self.timeline_view.push_undo_state()
        self.timeline_view.blockSignals(True)
        pasted = []
        try:
            for c in self.copied_clips:
                dt = c["time"] - min_t
                dtr = c["track"] - min_tr
                target_tr = max(0, min(NUM_TRACKS - 1, track_idx + dtr))
                nc = self.timeline_view._add_clip_internal(
                    text=c["text"],
                    file_path=c["file"],
                    time_sec=max(0.0, time_sec + dt),
                    track_idx=target_tr,
                    duration_sec=c["duration"],
                    vol_db=c.get("vol", 0.0),
                    source_start_sec=c.get("source_start", 0.0),
                    source_duration_sec=c.get("source_duration", None),
                    fade_in_sec=c.get("fade_in", 0.0),
                    fade_out_sec=c.get("fade_out", 0.0),
                )
                pasted.append(nc)
            self.timeline_view._scene.clearSelection()
            for nc in pasted:
                nc.setSelected(True)
        finally:
            self.timeline_view.blockSignals(False)
        self.timeline_view._ensure_duration_for_clips()
        self.timeline_view.timelineChanged.emit()
        self.timeline_view.selectionInfoChanged.emit()

    def on_playhead_seek(self, time_sec, is_release):
        if self.bgm_length > 0:
            time_sec = max(0.0, min(time_sec, self.bgm_length))
        else:
            time_sec = max(0.0, time_sec)

        if not is_release:
            if not self._is_scrubbing_timeline:
                self._is_scrubbing_timeline = True
                self._timeline_was_playing = self.is_playing
                if self.is_playing:
                    self.pause_timeline()
            self.current_time = time_sec
            self.update_ui_time()
            return

        was_playing = self._timeline_was_playing or self.is_playing
        self._is_scrubbing_timeline = False
        self._timeline_was_playing = False
        self.current_time = time_sec
        self.is_paused = False
        try:
            if pygame.mixer.get_init():
                pygame.mixer.music.stop()
        except Exception:
            pass
        self.update_ui_time()
        self.timeline_view.set_playhead_time(self.current_time)
        if was_playing:
            self.is_playing = False
            self.play_timeline()

    # ── 최종 믹싱 & Export ──────────────────────────────────
    def preview_full_mix(self):
        timeline_data = self.timeline_view.get_timeline_data()
        if not timeline_data:
            QMessageBox.warning(self, "경고", "배치된 클립이 없습니다.")
            return

        self._release_mixer_file()
        mix_dir = os.path.join(os.getcwd(), "projects", "temp_tts")
        os.makedirs(mix_dir, exist_ok=True)
        output_file = os.path.join(mix_dir, f"preview_mix_{uuid.uuid4().hex[:8]}.wav")
        params = self._collect_mix_params(output_file)

        self.btn_export.setEnabled(False)
        self.btn_preview_mix.setEnabled(False)
        self.btn_preview_mix.setText("⚙️ 전체 타임라인 믹싱 중... (잠시만 기다려주세요)")
        QApplication.processEvents()
        self.processor = AudioProcessorThread("preview", params)
        self.processor.progress.connect(self.progress_bar.setValue)
        self.processor.finished.connect(self.on_process_finished)
        self.processor.start()

    def exec_mixing(self):
        timeline_data = self.timeline_view.get_timeline_data()
        if not timeline_data:
            QMessageBox.warning(self, "경고", "저장할 오디오가 없습니다.")
            return

        fmt = self.format_combo.currentText().strip().lower() or "wav"
        suggested = getattr(self, "last_suggested_filename", "")
        if suggested:
            base = os.path.splitext(suggested)[0]
            default_name = f"{base}.{fmt}"
        else:
            default_name = f"final_mixed.{fmt}"

        default_full_path = os.path.join(self.last_dir, default_name) if self.last_dir else default_name
        output_file, _ = QFileDialog.getSaveFileName(
            self, "최종 믹싱 오디오 저장", default_full_path,
            f"Audio Files (*.{fmt})",
        )

        if output_file:
            self.last_dir = os.path.dirname(output_file)
            base, ext = os.path.splitext(output_file)
            if not ext or ext.lstrip(".").lower() not in ("wav", "mp3", "ogg", "m4a", "flac"):
                output_file = f"{output_file}.{fmt}"

            params = self._collect_mix_params(output_file)
            self.btn_export.setEnabled(False)
            self.btn_preview_mix.setEnabled(False)
            self.btn_export.setText("⚙️ 믹싱 및 저장 중... (잠시만 기다려주세요)")
            QApplication.processEvents()
            self.processor = AudioProcessorThread("mix", params)
            self.processor.progress.connect(self.progress_bar.setValue)
            self.processor.finished.connect(self.on_process_finished)
            self.processor.start()

    def on_process_finished(self, status, msg):
        self.btn_export.setEnabled(True)
        self.btn_preview_mix.setEnabled(True)
        self.btn_preview_mix.setText("🎧 전체 타임라인 미리듣기")
        self.btn_export.setText("🚀 최종 믹싱 파일 저장 (Export)")

        if status == "success":
            QMessageBox.information(self, "성공", "파일 저장이 완료되었습니다!\n" + msg)
        elif status == "preview_success":
            try:
                self._release_mixer_file()
                old_path = self.auto_mix_path
                self.auto_mix_path = msg
                if old_path and old_path != self.auto_mix_path and os.path.exists(old_path):
                    try:
                        os.remove(old_path)
                    except Exception:
                        pass
                pygame.mixer.music.load(msg)
                pygame.mixer.music.play()
                self.is_playing = True
                self.is_paused = False
                self.current_time = 0.0
                self.play_start_time = time.time()
                self.play_start_offset = 0.0

                from pydub import AudioSegment
                audio = AudioSegment.from_file(msg)
                self.bgm_length = len(audio) / 1000.0
                self.timeline_view.set_playhead_time(0.0)
                self.timer.start(100)
                self.bgm_lbl.setText("🎧 [타임라인 전체 미리듣기 재생 중]")
                QMessageBox.information(self, "미리듣기", "전체 타임라인 믹싱본이 플레이어에서 재생됩니다.")
            except Exception as e:
                QMessageBox.warning(self, "오류", f"재생 실패: {e}")
        else:
            QMessageBox.warning(self, "오류", msg)

    def load_default_effects_to_library(self):
        try:
            ensure_default_effects()
            effects_dir = "effects"
            if not os.path.exists(effects_dir):
                return

            labels = {
                "beep.wav": "🔔 [효과음] 880Hz 전자 비프음",
                "whistle.wav": "📢 [효과음] 심판 호각(휘슬)",
                "stage_bell.wav": "🎵 [효과음] 단계 상승 차임벨",
                "countdown.wav": "⏱️ [효과음] 3-2-1 출발 카운트다운",
                "drum.wav": "🥁 [효과음] 대북 타격음",
            }

            existing_paths = set()
            for i in range(self.asset_list.count()):
                it = self.asset_list.item(i)
                if it:
                    existing_paths.add(it.data(Qt.ItemDataRole.UserRole))

            for fname, disp_name in labels.items():
                fpath = os.path.join(effects_dir, fname)
                if os.path.exists(fpath) and fpath not in existing_paths:
                    self.add_asset_item(disp_name, fpath)
        except Exception as e:
            print(f"[AudioEditor] 기본 효과음 로드 경고: {e}")

    # ── 마법사 타임라인 로드 (잠금 해제 기본값) ──────────────
    def _populate_wizard_clips(self, clips: list[dict], res: dict):
        self.timeline_view.blockSignals(True)
        try:
            for c in clips:
                self.timeline_view.add_clip(
                    c["text"],
                    c["file"],
                    c["time"],
                    c["track"],
                    c["duration"],
                    vol_db=c.get("vol", 0.0),
                    source_start_sec=c.get("source_start", 0.0),
                    source_duration_sec=c.get("source_duration", None),
                    fade_in_sec=c.get("fade_in", 0.0),
                    fade_out_sec=c.get("fade_out", 0.0),
                )
        finally:
            self.timeline_view.blockSignals(False)

        self.timeline_view.clear_history()
        self.timeline_view._ensure_duration_for_clips()
        self.bgm_length = res.get("total_duration_sec", 60.0)
        self.current_time = 0.0
        self.last_suggested_filename = res.get("suggested_filename", "")
        self.timeline_view.set_playhead_time(0.0)
        self.update_ui_time()
        self._apply_wizard_master_audio(res.get("master_audio_path", ""))
        self.timeline_view.set_tool_mode("select")
        self.timeline_view.fit_to_view()
        self._refresh_inspector()

    def open_shuttle_run_wizard(self):
        try:
            tts_eng = self.main_window.tts_engine if self.main_window else None
            dlg = ShuttleRunDialog(parent=self, tts_engine=tts_eng)
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.generated_result:
                res = dlg.generated_result
                clips = res.get("timeline_clips", [])
                if not clips:
                    return
                if self.main_window and hasattr(self.main_window, "tabs"):
                    self.main_window.tabs.setCurrentWidget(self)
                if self.timeline_view.get_timeline_data():
                    r = QMessageBox.question(
                        self, "타임라인 정리",
                        "현재 타임라인에 기존 클립들이 있습니다.\n기존 클립을 모두 지우고 새 셔틀런 음원으로 교체하시겠습니까?",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.Yes,
                    )
                    if r == QMessageBox.StandardButton.Yes:
                        self.timeline_view.clear_all()

                self._populate_wizard_clips(clips, res)
                t_layout = res.get("track_layout", "multi")
                if t_layout == "single":
                    layout_info = "트랙 1: 배경음악(BGM) | 트랙 2: 훈련 트랙 (신호음+구령 순차 정렬)"
                elif t_layout == "split":
                    layout_info = "트랙 1: 배경음악(BGM) | 트랙 2: 신호음 | 트랙 3: 음성 구령"
                else:
                    layout_info = "트랙 1: BGM | 트랙 2: 신호음 | 트랙 3: 단계·안내 | 트랙 4: 누적 숫자 | 트랙 5: 보조 트랙"
                QMessageBox.information(
                    self, "로드 완료",
                    f"🎉 {int(res['distance'])}m {res['target_stages']}단계 셔틀런 트랙이 타임라인에 완벽히 로드되었습니다!\n"
                    f"{layout_info}\n\n"
                    "클립을 바로 드래그·트리밍·가위 자르기로 자유롭게 편집할 수 있습니다.\n"
                    "[▶️ 재생] 버튼을 눌러 소리를 확인해 보세요.",
                )
        except Exception as e:
            import traceback
            traceback.print_exc()
            QMessageBox.critical(self, "마법사 실행 오류", f"셔틀런 마법사 실행 중 오류가 발생했습니다:\n{e}")

    def open_sparring_wizard(self, initial_tab: int = 0, initial_prompt: str = "", initial_doc_text: str = ""):
        try:
            tts_eng = self.main_window.tts_engine if self.main_window else None
            tab_idx = initial_tab if isinstance(initial_tab, int) else 0
            prompt_str = initial_prompt if isinstance(initial_prompt, str) else ""
            doc_str = initial_doc_text if isinstance(initial_doc_text, str) else ""
            dlg = SparringDialog(
                parent=self, tts_engine=tts_eng,
                initial_tab=tab_idx, initial_prompt=prompt_str, initial_doc_text=doc_str,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.generated_result:
                res = dlg.generated_result
                clips = res.get("timeline_clips", [])
                if not clips:
                    return
                if self.main_window and hasattr(self.main_window, "tabs"):
                    self.main_window.tabs.setCurrentWidget(self)
                if self.timeline_view.get_timeline_data():
                    r = QMessageBox.question(
                        self, "타임라인 정리",
                        "현재 타임라인에 기존 클립들이 있습니다.\n기존 클립을 모두 지우고 새 훈련 음원으로 교체하시겠습니까?",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.Yes,
                    )
                    if r == QMessageBox.StandardButton.Yes:
                        self.timeline_view.clear_all()

                self._populate_wizard_clips(clips, res)
                mode_name = res.get("mode_name", "스파링 훈련")
                QMessageBox.information(
                    self, "로드 완료",
                    f"🎉 [{mode_name}] 트랙이 타임라인에 완벽히 로드되었습니다!\n"
                    "트랙 1: 배경음악(BGM) | 트랙 2: 신호음(호각/비프) | 트랙 3: 훈련 구령 음성\n\n"
                    "클립을 바로 드래그·트리밍·가위 자르기로 자유롭게 편집할 수 있습니다.",
                )
        except Exception as e:
            import traceback
            traceback.print_exc()
            QMessageBox.critical(self, "마법사 실행 오류", f"스파링 마법사 실행 중 오류가 발생했습니다:\n{e}")

    def _apply_wizard_master_audio(self, master_path: str):
        if hasattr(self, "auto_mix_timer") and self.auto_mix_timer.isActive():
            self.auto_mix_timer.stop()
        self.auto_mix_pending = False
        if master_path and os.path.exists(master_path):
            mix_dir = os.path.dirname(self.auto_mix_path)
            os.makedirs(mix_dir, exist_ok=True)
            new_mix_path = os.path.join(mix_dir, f"auto_mix_{uuid.uuid4().hex[:8]}.wav")
            self._release_mixer_file()
            try:
                shutil.copy2(master_path, new_mix_path)
                old_path = self.auto_mix_path
                self.auto_mix_path = new_mix_path
                if old_path and old_path != self.auto_mix_path and os.path.exists(old_path):
                    try:
                        os.remove(old_path)
                    except Exception:
                        pass
                self.bgm_lbl.setText("✅ 실시간 재생 준비 완료")
            except Exception as e:
                print(f"[AudioEditor] 마스터 오디오 복사 실패 -> 자동 믹싱 전환: {e}")
                self.trigger_auto_mix()
        else:
            self.trigger_auto_mix()

    def open_warmup_wizard(self, initial_prompt: str = "", initial_doc_text: str = ""):
        try:
            tts_eng = self.main_window.tts_engine if self.main_window else None
            prompt_str = initial_prompt if isinstance(initial_prompt, str) else ""
            doc_str = initial_doc_text if isinstance(initial_doc_text, str) else ""
            dlg = WarmupDialog(
                parent=self, tts_engine=tts_eng,
                initial_prompt=prompt_str, initial_doc_text=doc_str,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.generated_result:
                res = dlg.generated_result
                clips = res.get("timeline_clips", [])
                if not clips:
                    return
                if self.main_window and hasattr(self.main_window, "tabs"):
                    self.main_window.tabs.setCurrentWidget(self)
                if self.timeline_view.get_timeline_data():
                    r = QMessageBox.question(
                        self, "타임라인 정리",
                        "현재 타임라인에 기존 클립들이 있습니다.\n기존 클립을 모두 지우고 새 준비운동 음원으로 교체하시겠습니까?",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.Yes,
                    )
                    if r == QMessageBox.StandardButton.Yes:
                        self.timeline_view.clear_all()

                self._populate_wizard_clips(clips, res)
                routine_name = res.get("routine_name", "준비운동")
                QMessageBox.information(
                    self, "로드 완료",
                    f"🎉 [{routine_name}] 트랙이 타임라인에 완벽히 로드되었습니다!\n"
                    "트랙 1: 배경음악(BGM) | 트랙 2: 신호음(차임벨) | 트랙 3: 사범 멘트 & 8박자 구령\n\n"
                    "클립을 바로 드래그·트리밍·가위 자르기로 자유롭게 편집할 수 있습니다.",
                )
        except Exception as e:
            import traceback
            traceback.print_exc()
            QMessageBox.critical(self, "마법사 실행 오류", f"준비운동 마법사 실행 중 오류가 발생했습니다:\n{e}")

    def open_jump_rope_tab(self):
        if self.main_window and hasattr(self.main_window, "jump_rope_tab") and hasattr(self.main_window, "tabs"):
            self.main_window.tabs.setCurrentWidget(self.main_window.jump_rope_tab)

    def load_wizard_timeline(self, res: dict, title: str = "음악줄넘기"):
        clips = res.get("timeline_clips", [])
        if not clips:
            return
        if self.main_window and hasattr(self.main_window, "tabs"):
            self.main_window.tabs.setCurrentWidget(self)
        if self.timeline_view.get_timeline_data():
            r = QMessageBox.question(
                self, "타임라인 정리",
                f"현재 타임라인에 기존 클립들이 있습니다.\n기존 클립을 모두 지우고 새 {title} 음원으로 교체하시겠습니까?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if r == QMessageBox.StandardButton.Yes:
                self.timeline_view.clear_all()

        self._populate_wizard_clips(clips, res)
        routine_name = res.get("routine_name", title)
        QMessageBox.information(
            self, "로드 완료",
            f"🎉 [{routine_name}] 트랙이 타임라인에 완벽히 로드되었습니다!\n"
            "트랙 1: 배경음악(BGM) | 트랙 2: 신호음 | 트랙 3: 지도 멘트 | 트랙 4: 박자·구령 | 트랙 5: 리듬비트·숨고르기\n\n"
            "클립을 바로 드래그·트리밍·가위 자르기로 자유롭게 편집할 수 있습니다.",
        )

    def shutdown(self):
        try:
            self.timer.stop()
            self.auto_mix_timer.stop()
            self.engine_status_timer.stop()
            self._release_mixer_file()
            self.timeline_view.shutdown()
        except Exception:
            pass

    def closeEvent(self, event):
        self.shutdown()
        super().closeEvent(event)
