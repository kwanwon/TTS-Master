import os
import pygame
import shutil
import math
import uuid
import time
from pathlib import Path
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QLineEdit,
    QGroupBox, QTableWidget, QTableWidgetItem, QHeaderView, QComboBox,
    QFileDialog, QMessageBox, QProgressBar, QApplication, QSlider, QTextEdit,
    QSizePolicy, QSplitter, QListWidgetItem, QDialog, QCheckBox
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QTimer
from ui.daw_timeline import DAWTimeline, AssetListWidget, NUM_TRACKS, TRACK_NAMES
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
                timeline_data = self.params['timeline']
                output_file = self.params['output']
                track_vols = self.params.get('track_vols', [1.0] * NUM_TRACKS)
                
                self.progress.emit(10)
                timeline_data.sort(key=lambda x: x['time'])
                max_end_ms = 1000
                for item in timeline_data:
                    dur_sec = item.get('duration', 0.0)
                    end_ms = int((item['time'] + max(dur_sec, 0.0)) * 1000)
                    if end_ms > max_end_ms:
                        max_end_ms = end_ms
                bgm = AudioSegment.silent(duration=max_end_ms, frame_rate=44100) # 전체 길이 한 번에 할당 (44.1kHz 표준 고정)
                self.progress.emit(30)
                
                for idx, item in enumerate(timeline_data):
                    if not os.path.exists(item['file']): continue
                    overlay_audio = AudioSegment.from_file(item['file'])
                    
                    t_idx = item.get('track', 0)
                    t_vol = track_vols[t_idx] if 0 <= t_idx < len(track_vols) else 1.0
                    if t_vol <= 0.01:
                        continue # 볼륨 0인 경우 패스
                        
                    clip_db = 0
                    if t_vol != 1.0:
                        import math
                        clip_db = 20 * math.log10(max(t_vol, 0.01))
                        
                    total_db = item['vol'] + clip_db
                    if total_db != 0:
                        overlay_audio = overlay_audio + total_db
                        
                    insert_ms = int(item['time'] * 1000)
                    end_time_ms = insert_ms + len(overlay_audio)
                    if end_time_ms > len(bgm):
                        silence_needed = end_time_ms - len(bgm)
                        bgm = bgm + AudioSegment.silent(duration=silence_needed)
                        
                    bgm = bgm.overlay(overlay_audio, position=insert_ms)
                    prog = 30 + int(60 * (idx + 1) / len(timeline_data))
                    self.progress.emit(prog)
                
                self.progress.emit(95)
                try:
                    from pydub.effects import normalize
                    if bgm.max_dBFS >= -0.2:
                        bgm = normalize(bgm, headroom=0.5)
                except Exception:
                    pass
                base, ext = os.path.splitext(output_file)
                export_fmt = ext.lstrip('.').lower()
                if export_fmt not in ('wav', 'mp3', 'ogg', 'm4a', 'flac'):
                    export_fmt = 'wav'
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
    finished = pyqtSignal(str, str, str) # status, info (file_path or error_msg), text
    
    def __init__(self, tts_engine, text, speed, save_path):
        super().__init__()
        self.tts_engine = tts_engine
        self.text = text
        self.speed = speed
        self.save_path = save_path
        
    def run(self):
        try:
            # 1. 모델/엔진 사전 로드
            if not self.tts_engine.load_model():
                err_msg = getattr(self.tts_engine, 'last_error', '') or "TTS 엔진 로드에 실패했습니다."
                self.finished.emit("error", err_msg, self.text)
                return

            # 2. 오디오 합성 실행
            audio_data = self.tts_engine.generate_audio(self.text, speed=self.speed)
            if audio_data:
                os.makedirs(os.path.dirname(self.save_path), exist_ok=True)
                audio_data.export(self.save_path, format="wav")
                self.finished.emit("success", self.save_path, self.text)
            else:
                err_msg = getattr(self.tts_engine, 'last_error', '')
                if not err_msg:
                    err_msg = "오디오 생성에 실패했습니다.\n선택한 음성의 참조 파일이 없거나 엔진 설정 오류입니다.\n'Edge-TTS (초고음질 온라인)' 엔진을 선택해 보세요."
                self.finished.emit("error", err_msg, self.text)
        except Exception as e:
            self.finished.emit("error", f"생성 중 에러 발생: {e}", self.text)

class AudioEditorTab(QWidget):
    def __init__(self, main_window=None):
        super().__init__()
        self.main_window = main_window
        self.last_dir = ""
        self.bgm_file_path = ""
        self.bgm_length = 0
        self.current_time = 0.0
        self.is_playing = False
        self.is_paused = False
        self._was_playing = False
        self._is_scrubbing_timeline = False
        self._timeline_was_playing = False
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
        
        # --- 1. 상단: 플레이어 및 타임라인 뷰어 ---
        top_widget = QWidget()
        top_layout = QVBoxLayout(top_widget)
        top_layout.setContentsMargins(0,0,0,0)
        
        # 플레이어 컨트롤 패널
        player_layout = QHBoxLayout()
        self.bgm_lbl = QLabel("전체 타임라인 (0.0s)")
        self.bgm_lbl.setStyleSheet("font-weight: bold; color: #2980b9;")
        btn_bgm_load = QPushButton("🎵 오디오(BGM) 추가")
        btn_bgm_load.clicked.connect(self.add_bgm_track)

        # 🏃‍♂️ 실내 셔틀런 음원 자동 생성 마법사 버튼
        self.btn_shuttle_run = QPushButton("🏃‍♂️ 셔틀런 음원 마법사")
        self.btn_shuttle_run.setStyleSheet("""
            QPushButton {
                background-color: #0284c7;
                color: white;
                font-weight: bold;
                padding: 6px 12px;
                border-radius: 4px;
                border: 1px solid #0369a1;
            }
            QPushButton:hover { background-color: #0369a1; }
        """)
        self.btn_shuttle_run.setToolTip("🏃‍♂️ 실내 왕복달리기(셔틀런) 체력측정 및 훈련용 비프음+구령 음원을 자동 생성합니다.")
        self.btn_shuttle_run.clicked.connect(self.open_shuttle_run_wizard)

        # 🥋 스파링 & 기능성 인터벌 마법사 버튼
        self.btn_sparring = QPushButton("🥋 스파링 & 기능성 인터벌 마법사")
        self.btn_sparring.setStyleSheet("""
            QPushButton {
                background-color: #be185d;
                color: white;
                font-weight: bold;
                padding: 6px 12px;
                border-radius: 4px;
                border: 1px solid #9d174d;
            }
            QPushButton:hover { background-color: #9d174d; }
        """)
        self.btn_sparring.setToolTip("🥋 기능성 서킷 인터벌(HIIT·순발력·민첩성·근력·대련), 1:1/1:2/1:3 미트 릴레이, 반사 반응, 콤비 연타, 라운드 스파링 훈련 음원을 자동 생성합니다.")
        self.btn_sparring.clicked.connect(self.open_sparring_wizard)

        # 🧘‍♂️ 준비운동·스트레칭 마법사 버튼
        self.btn_warmup = QPushButton("🧘‍♂️ 준비운동·스트레칭 마법사")
        self.btn_warmup.setStyleSheet("""
            QPushButton {
                background-color: #0d9488;
                color: white;
                font-weight: bold;
                padding: 6px 12px;
                border-radius: 4px;
                border: 1px solid #0f766e;
            }
            QPushButton:hover { background-color: #0f766e; }
        """)
        self.btn_warmup.setToolTip("🧘‍♂️ 도장 정통 전신 체조, 8박자 구령, 등배운동, 런지, 요가, 필라테스 등 사범 직강 준비운동 음원을 자동 생성합니다.")
        self.btn_warmup.clicked.connect(self.open_warmup_wizard)

        # 🪢 음악줄넘기 전용 마법사 탭 바로가기 버튼
        self.btn_jump_rope = QPushButton("🪢 음악줄넘기 마법사")
        self.btn_jump_rope.setStyleSheet("""
            QPushButton {
                background-color: #4f46e5;
                color: white;
                font-weight: bold;
                padding: 6px 12px;
                border-radius: 4px;
                border: 1px solid #4338ca;
            }
            QPushButton:hover { background-color: #4338ca; }
        """)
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

        # 트랙 볼륨 & 잠금 & 줌 컨트롤 패널
        ctrl_layout = QHBoxLayout()
        ctrl_layout.setContentsMargins(0, 5, 0, 5)
        self.track_vol_sliders = []
        vol_labels = ["T1 BGM", "T2 신호음", "T3 단계·안내", "T4 누적숫자", "T5 보조"]
        for i in range(NUM_TRACKS):
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(0, 100)
            slider.setValue(100)
            slider.setFixedWidth(58)
            slider.sliderReleased.connect(self.trigger_auto_mix)
            self.track_vol_sliders.append(slider)
            lbl_txt = vol_labels[i] if i < len(vol_labels) else f"T{i+1}"
            ctrl_layout.addWidget(QLabel(f"{lbl_txt}:"))
            ctrl_layout.addWidget(slider)

        ctrl_layout.addStretch()

        self.cb_lock_clips = QCheckBox("🔒 클립 잠금 (클릭=재생위치 이동)")
        self.cb_lock_clips.setToolTip(
            "켜짐: 타임라인 어디를 클릭해도 클립이 밀리지 않고 재생 위치만 이동합니다.\n"
            "꺼짐: 클립을 좌우로 드래그해 미세 편집할 수 있습니다."
        )
        ctrl_layout.addWidget(self.cb_lock_clips)

        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(20, 200) # 20 ~ 200 pps
        self.zoom_slider.setValue(100)
        self.zoom_slider.setFixedWidth(110)
        self.zoom_slider.valueChanged.connect(self.on_zoom_changed)
        ctrl_layout.addWidget(QLabel("🔍 타임라인 줌:"))
        ctrl_layout.addWidget(self.zoom_slider)

        top_layout.addLayout(ctrl_layout)

        # 타임라인 그래픽 뷰 (5트랙)
        self.timeline_view = DAWTimeline()
        self.timeline_view.setMinimumHeight(245)
        self.timeline_view.setMaximumHeight(300)
        self.cb_lock_clips.toggled.connect(self.timeline_view.set_clips_locked)
        self.timeline_view.itemDropped.connect(self.on_item_dropped_on_timeline)
        self.timeline_view.clipSplitRequested.connect(self.on_clip_split)
        self.timeline_view.clipFadeRequested.connect(self.on_clip_fade)
        self.timeline_view.clipCopyRequested.connect(self.on_clip_copy)
        self.timeline_view.clipDeleteRequested.connect(self.on_clip_delete)
        self.timeline_view.pasteRequested.connect(self.on_paste_requested)
        self.timeline_view.playheadSeek.connect(self.on_playhead_seek)
        self.timeline_view.timelineChanged.connect(self.trigger_auto_mix)
        top_layout.addWidget(self.timeline_view, stretch=0)
        
        # --- 2. 하단: 보관함 및 생성기 ---
        bottom_widget = QWidget()
        bottom_layout = QHBoxLayout(bottom_widget)
        bottom_layout.setContentsMargins(0,0,0,0)
        
        # 보관함 (Asset Library)
        lib_group = QGroupBox("🗂️ 만들어둔 소리 보관함 (위 타임라인으로 드래그 하세요)")
        lib_layout = QVBoxLayout()
        self.asset_list = AssetListWidget()
        lib_layout.addWidget(self.asset_list)
        
        btn_add_ext = QPushButton("➕ 외부 효과음/오디오 불러와서 보관함에 넣기")
        btn_add_ext.clicked.connect(self.add_external_asset)
        lib_layout.addWidget(btn_add_ext)
        lib_group.setLayout(lib_layout)

        # 기본 효과음 보관함 자동 적재
        self.load_default_effects_to_library()
        
        # TTS 생성기
        gen_group = QGroupBox("✍️ 즉시 TTS 만들어서 보관함에 넣기")
        gen_layout = QVBoxLayout()
        self.insert_text = QTextEdit()
        self.insert_text.setPlaceholderText("여기에 텍스트를 입력하고 버튼을 누르세요. (예: 다 같이 준비, 하앗!)")
        
        # Mac 환경 자소 분리 및 입력 불가 버그 방지를 위해 QFont 객체로 폰트 지정
        from PyQt6.QtGui import QFont
        import sys
        font = self.insert_text.font()
        font.setFamily("Apple SD Gothic Neo" if sys.platform == "darwin" else "Malgun Gothic")
        font.setPointSize(14)
        self.insert_text.setFont(font)
        self.btn_insert = QPushButton("🎙️ TTS 생성 후 보관함에 추가")
        self.btn_insert.setStyleSheet("background-color: #f39c12; color: white; font-weight: bold; padding: 15px;")
        self.btn_insert.clicked.connect(self.generate_tts_to_asset)
        
        # 엔진 상태 표시 줄
        engine_status_layout = QHBoxLayout()
        self.engine_status_lbl = QLabel("확인 중...")
        self.engine_status_lbl.setStyleSheet("color: gray; font-size: 11px;")
        btn_reset_engine = QPushButton("⚠️ 엔진 잠금 강제 해제")
        btn_reset_engine.setStyleSheet("background-color: #c0392b; color: white; font-size: 10px; padding: 3px 6px;")
        btn_reset_engine.setToolTip("이전에 툴갈 이후 엔진이 잠기면 누르세요")
        btn_reset_engine.clicked.connect(self.force_reset_engine)
        engine_status_layout.addWidget(self.engine_status_lbl)
        engine_status_layout.addWidget(btn_reset_engine)
        
        gen_layout.addWidget(self.insert_text)
        gen_layout.addWidget(self.btn_insert)
        gen_layout.addLayout(engine_status_layout)
        gen_group.setLayout(gen_layout)
        
        # 엔진 상태 자동 갱신 타이머
        self.engine_status_timer = QTimer(self)
        self.engine_status_timer.timeout.connect(self.refresh_engine_status)
        self.engine_status_timer.start(1000)  # 1초마다 갱신
        
        bottom_layout.addWidget(lib_group, stretch=2)
        bottom_layout.addWidget(gen_group, stretch=1)
        
        # 스플리터로 상하단 크기 조절 가능하게 구성
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(top_widget)
        splitter.addWidget(bottom_widget)
        splitter.setSizes([460, 180]) # 5트랙 타임라인에 맞춰 초기 비율 조정
        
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

    def on_zoom_changed(self, val):
        self.timeline_view._apply_zoom(val)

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

    def trigger_auto_mix(self):
        self.auto_mix_timer.start(500) # 0.5초 디바운스
        
    def request_background_mix(self):
        if self.is_auto_mixing:
            self.auto_mix_pending = True
            return
            
        timeline_data = self.timeline_view.get_timeline_data()
        if not timeline_data:
            # 타임라인이 비었음
            self.bgm_length = 0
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
            end_t = item['time'] + item.get('duration', 0.0)
            if end_t > max_len:
                max_len = end_t
                
        # 타임라인 UI 상 전체 길이를 max_len으로 설정하되, 최소 10초
        self.bgm_length = max(max_len, 10.0)

        # Windows 파일 락 회피: 매 믹싱마다 고유 임시 파일로 출력 후 포인터 교체
        mix_dir = os.path.dirname(self.auto_mix_path)
        os.makedirs(mix_dir, exist_ok=True)
        tmp_mix_path = os.path.join(mix_dir, f"auto_mix_{uuid.uuid4().hex[:8]}.wav")
            
        params = {
            'timeline': timeline_data,
            'output': tmp_mix_path,
            'track_vols': [slider.value() / 100.0 for slider in self.track_vol_sliders]
        }
        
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
            except Exception as e:
                print(f"[AudioEditor] 믹싱 결과 로드 오류: {e}")
                self.bgm_lbl.setText("⚠️ 오디오 준비 오류 (재시도 필요)")
        else:
            print(f"[AudioEditor] 자동 믹싱 실패: {msg}")
            self.bgm_lbl.setText("❌ 오디오 믹싱 실패 (파일 확인 필요)")
        
        if self.auto_mix_pending:
            self.auto_mix_pending = False
            self.request_background_mix()
            
    # --- 플레이어 로직 ---
    def add_bgm_track(self):
        path, _ = QFileDialog.getOpenFileName(self, "오디오(BGM) 추가", self.last_dir, "Audio Files (*.wav *.mp3 *.ogg *.m4a)")
        if path:
            self.last_dir = os.path.dirname(path)
            try:
                from pydub import AudioSegment
                audio = AudioSegment.from_file(path)
                duration_sec = len(audio) / 1000.0
                # 1번 트랙(인덱스 0)에 0.0초 위치로 추가
                self.timeline_view.add_clip(f"[BGM] {os.path.basename(path)}", path, 0.0, 0, duration_sec)
            except Exception as e:
                QMessageBox.warning(self, "오류", f"오디오 로드 실패: {e}")
                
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
        if self.is_auto_mixing:
            QMessageBox.information(self, "알림", "오디오 믹싱이 진행 중입니다. 잠시만 기다려주세요.")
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

        # 타임라인 끝에 도달한 상태에서 재생을 누르면 처음(0.0초)부터 다시 재생
        if self.bgm_length > 0 and self.current_time >= self.bgm_length - 0.2:
            self.current_time = 0.0
            self.update_ui_time()
            self.timeline_view.set_playhead_time(0.0)

        # 일시정지 상태에서 재개 시 unpause 처리
        if getattr(self, 'is_paused', False) and pygame.mixer.music.get_busy():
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
                # Pygame music start offset은 초 단위로 동작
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
        self._release_mixer_file()
        self.current_time = 0.0
        self.update_ui_time()
        self.timeline_view.set_playhead_time(-1)
        
    def update_slider(self):
        if self.is_playing:
            elapsed = time.time() - self.play_start_time
            self.current_time = self.play_start_offset + elapsed
            if self.current_time >= self.bgm_length and self.bgm_length > 0:
                self.stop_timeline()
                return
            self.update_ui_time()
            self.timeline_view.set_playhead_time(self.current_time)
                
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
        self.timeline_view.set_playhead_time(self.current_time)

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

    # --- 에셋 관리 및 타임라인 로직 ---
    def generate_tts_to_asset(self):
        text = self.insert_text.toPlainText().strip()
        if not text:
            QMessageBox.warning(self, "경고", "생성할 텍스트를 입력하세요.")
            return
        if not self.main_window: return
            
        # 엔진이 이미 1번 탭 등에서 사용 중이면 대기 안내
        if self.main_window.tts_engine.is_busy:
            QMessageBox.warning(self, "생성 불가",
                "현재 다른 탭에서 음성을 생성하는 중입니다.\n"
                "잠시 후 다시 시도해 주세요.")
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
        except:
            pass
        self.insert_text.setReadOnly(False)
        
        if status == "success":
            self.add_asset_item(f"[TTS] {text}", info)
            self.insert_text.clear()
            self.btn_insert.setText("음성 변환 및 삽입")
            QMessageBox.information(self, "변환 완료", "음성 변환이 완료되어 타임라인에 삽입되었습니다!")
        else:
            self.btn_insert.setText("음성 변환 및 삽입")
            QMessageBox.warning(self, "오류", info)

    def refresh_engine_status(self):
        """1초마다 엔진 상태를 확인해서 레이블에 표시"""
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
        """Segfault 후 is_busy가 잠긴 경우 강제로 초기화"""
        if not self.main_window:
            return
        self.main_window.tts_engine.is_busy = False
        QApplication.restoreOverrideCursor()
        self.insert_text.setDisabled(False)
        QMessageBox.information(self, "초기화 완료",
            "엔진 잠금이 강제로 해제되었습니다.\n이제 다시 TTS 생성이 가능합니다.")

    def add_external_asset(self):
        path, _ = QFileDialog.getOpenFileName(self, "오디오 파일 선택", self.last_dir, "Audio Files (*.wav *.mp3 *.m4a)")
        if path:
            self.last_dir = os.path.dirname(path)
            self.add_asset_item(f"[효과음] {os.path.basename(path)}", path)
            
    def add_asset_item(self, display_text, file_path):
        item = QListWidgetItem(display_text)
        item.setData(Qt.ItemDataRole.UserRole, file_path)
        self.asset_list.addItem(item)
        
    def on_item_dropped_on_timeline(self, text, file_path, time_sec, track_idx):
        from pydub import AudioSegment
        try:
            audio = AudioSegment.from_file(file_path)
            duration_sec = len(audio) / 1000.0
        except Exception as e:
            QMessageBox.warning(self, "오류", f"오디오 로드 실패: {e}")
            return
            
        self.timeline_view.add_clip(text, file_path, time_sec, track_idx, duration_sec)

    # --- 타임라인 컨텍스트 메뉴 핸들러 ---
    def on_clip_split(self, item):
        cut_time_sec = self.timeline_view.playhead_time - item.time_sec
        if cut_time_sec <= 0 or cut_time_sec >= item.duration_sec:
            QMessageBox.information(self, "알림", "자르기 기준선(빨간 줄)이 클립 중간에 있어야 합니다.")
            return
            
        try:
            from pydub import AudioSegment
            audio = AudioSegment.from_file(item.file_path)
            cut_ms = int(cut_time_sec * 1000)
            part1 = audio[:cut_ms]
            part2 = audio[cut_ms:]
            
            base_name = os.path.basename(item.file_path)
            name, ext = os.path.splitext(base_name)
            
            path1 = os.path.join(os.getcwd(), "projects", "temp_tts", f"{name}_part1_{uuid.uuid4().hex[:4]}{ext}")
            path2 = os.path.join(os.getcwd(), "projects", "temp_tts", f"{name}_part2_{uuid.uuid4().hex[:4]}{ext}")
            
            part1.export(path1, format=ext.replace(".", "") or "wav")
            part2.export(path2, format=ext.replace(".", "") or "wav")
            
            self.timeline_view.scene().removeItem(item)
            self.timeline_view.add_clip(item.text + " (1)", path1, item.time_sec, item.track_idx, cut_time_sec)
            self.timeline_view.add_clip(item.text + " (2)", path2, item.time_sec + cut_time_sec, item.track_idx, part2.duration_seconds)
            
        except Exception as e:
            QMessageBox.warning(self, "오류", f"자르기 중 오류 발생: {e}")

    def on_clip_fade(self, item, fade_type):
        try:
            from pydub import AudioSegment
            audio = AudioSegment.from_file(item.file_path)
            fade_ms = min(1000, len(audio))
            
            if fade_type == "in":
                audio = audio.fade_in(fade_ms)
            else:
                audio = audio.fade_out(fade_ms)
                
            base_name = os.path.basename(item.file_path)
            name, ext = os.path.splitext(base_name)
            new_path = os.path.join(os.getcwd(), "projects", "temp_tts", f"{name}_fade_{uuid.uuid4().hex[:4]}{ext}")
            
            audio.export(new_path, format=ext.replace(".", "") or "wav")
            
            self.timeline_view.scene().removeItem(item)
            self.timeline_view.add_clip(item.text, new_path, item.time_sec, item.track_idx, item.duration_sec)
            
        except Exception as e:
            QMessageBox.warning(self, "오류", f"페이드 효과 적용 중 오류 발생: {e}")

    def on_clip_copy(self, item):
        self.copied_clip = {
            "text": item.text,
            "file_path": item.file_path,
            "duration_sec": item.duration_sec
        }
        QMessageBox.information(self, "복사 완료", f"'{item.text}' 클립이 복사되었습니다.\n원하는 타임라인 빈 공간에서 우클릭 후 붙여넣으세요.")

    def on_clip_delete(self, item):
        self.timeline_view.scene().removeItem(item)
        self.timeline_view.timelineChanged.emit()

    def on_paste_requested(self, time_sec, track_idx):
        if not hasattr(self, 'copied_clip') or not self.copied_clip:
            # 타임라인 복사본이 없으면 보관함 선택 항목 시도
            selected_items = self.asset_list.selectedItems()
            if not selected_items:
                QMessageBox.information(self, "알림", "붙여넣을 클립을 먼저 복사하거나 보관함에서 선택하세요.")
                return
            item = selected_items[0]
            file_path = item.data(Qt.ItemDataRole.UserRole)
            text = item.text()
            try:
                from pydub import AudioSegment
                audio = AudioSegment.from_file(file_path)
                duration_sec = len(audio) / 1000.0
                self.timeline_view.add_clip(text, file_path, time_sec, track_idx, duration_sec)
            except Exception as e:
                QMessageBox.warning(self, "오류", f"오디오 로드 실패: {e}")
            return
            
        # 복사된 클립 붙여넣기
        c = self.copied_clip
        self.timeline_view.add_clip(c["text"] + " (복사본)", c["file_path"], time_sec, track_idx, c["duration_sec"])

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

    # --- 믹싱 로직 ---
    def preview_full_mix(self):
        timeline_data = self.timeline_view.get_timeline_data()
        if not timeline_data:
            QMessageBox.warning(self, "경고", "배치된 클립이 없습니다.")
            return

        self._release_mixer_file()
        mix_dir = os.path.join(os.getcwd(), "projects", "temp_tts")
        os.makedirs(mix_dir, exist_ok=True)
        output_file = os.path.join(mix_dir, f"preview_mix_{uuid.uuid4().hex[:8]}.wav")
        params = {
            'timeline': timeline_data,
            'output': output_file,
            'track_vols': [slider.value() / 100.0 for slider in self.track_vol_sliders]
        }
        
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
            
        fmt = self.format_combo.currentText().strip().lower()
        if not fmt:
            fmt = "wav"
            
        suggested = getattr(self, 'last_suggested_filename', '')
        if suggested:
            base = os.path.splitext(suggested)[0]
            default_name = f"{base}.{fmt}"
        else:
            default_name = f"final_mixed.{fmt}"

        default_full_path = os.path.join(self.last_dir, default_name) if self.last_dir else default_name
        output_file, _ = QFileDialog.getSaveFileName(
            self, "최종 믹싱 오디오 저장", default_full_path,
            f"Audio Files (*.{fmt})"
        )
        
        if output_file:
            self.last_dir = os.path.dirname(output_file)
            base, ext = os.path.splitext(output_file)
            if not ext:
                output_file = f"{output_file}.{fmt}"
            elif ext.lstrip('.').lower() not in ('wav', 'mp3', 'ogg', 'm4a', 'flac'):
                output_file = f"{output_file}.{fmt}"

            params = {
                'timeline': timeline_data,
                'output': output_file,
                'track_vols': [slider.value() / 100.0 for slider in self.track_vol_sliders]
            }
            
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
                self.timer.start(100)
                self.bgm_lbl.setText("🎧 [타임라인 전체 미리듣기 재생 중]")
                QMessageBox.information(self, "미리듣기", "전체 타임라인 믹싱본이 플레이어에서 재생됩니다.")
            except Exception as e:
                QMessageBox.warning(self, "오류", f"재생 실패: {e}")
        else:
            QMessageBox.warning(self, "오류", msg)

    def load_default_effects_to_library(self):
        """기본 필수 효과음 에셋(비프음, 휘슬, 차임벨 등)을 자동 생성 및 보관함에 추가"""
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
                "drum.wav": "🥁 [효과음] 대북 타격음"
            }
            
            # 중복 추가 방지: 이미 보관함에 있는지 확인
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

    def open_shuttle_run_wizard(self):
        """🏃‍♂️ 실내 셔틀런 음원 자동 생성 마법사 열기 및 타임라인 로드"""
        try:
            tts_eng = self.main_window.tts_engine if self.main_window else None
            dlg = ShuttleRunDialog(parent=self, tts_engine=tts_eng)
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.generated_result:
                res = dlg.generated_result
                clips = res.get("timeline_clips", [])
                if not clips:
                    return

                if self.main_window and hasattr(self.main_window, 'tabs'):
                    self.main_window.tabs.setCurrentWidget(self)

                # 기존 타임라인 정리 여부 확인
                if self.timeline_view.get_timeline_data():
                    r = QMessageBox.question(
                        self, "타임라인 정리",
                        "현재 타임라인에 기존 클립들이 있습니다.\n기존 클립을 모두 지우고 새 셔틀런 음원으로 교체하시겠습니까?",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.Yes
                    )
                    if r == QMessageBox.StandardButton.Yes:
                        self.timeline_view.clear_all()

                # 클립들을 타임라인에 배치 (불필요한 자동 재믹싱 시그널 차단)
                self.timeline_view.blockSignals(True)
                for c in clips:
                    self.timeline_view.add_clip(
                        c["text"],
                        c["file"],
                        c["time"],
                        c["track"],
                        c["duration"],
                        vol_db=c.get("vol", 0.0)
                    )
                self.timeline_view.blockSignals(False)
                if hasattr(self.timeline_view, "_ensure_duration_for_clips"):
                    self.timeline_view._ensure_duration_for_clips()

                # 플레이어 길이 설정 및 완성본 마스터 오디오를 auto_mix_path로 즉시 복사 (지연 없는 즉시 재생)
                self.bgm_length = res.get("total_duration_sec", 60.0)
                self.current_time = 0.0
                self.last_suggested_filename = res.get("suggested_filename", "")
                self.update_ui_time()

                self._apply_wizard_master_audio(res.get("master_audio_path", ""))
                self.cb_lock_clips.setChecked(True)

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
                    "소리가 엉키지 않고 멘트와 신호음이 순차적으로 정렬되었습니다.\n"
                    "[▶️ 재생] 버튼을 눌러 소리를 확인해 보세요."
                )
        except Exception as e:
            import traceback
            traceback.print_exc()
            QMessageBox.critical(self, "마법사 실행 오류", f"셔틀런 마법사 실행 중 오류가 발생했습니다:\n{e}")

    def open_sparring_wizard(self, initial_tab: int = 0, initial_prompt: str = "", initial_doc_text: str = ""):
        """🥋 스파링 훈련 마법사 열기 및 타임라인 로드"""
        try:
            tts_eng = self.main_window.tts_engine if self.main_window else None
            tab_idx = initial_tab if isinstance(initial_tab, int) else 0
            prompt_str = initial_prompt if isinstance(initial_prompt, str) else ""
            doc_str = initial_doc_text if isinstance(initial_doc_text, str) else ""
            dlg = SparringDialog(
                parent=self,
                tts_engine=tts_eng,
                initial_tab=tab_idx,
                initial_prompt=prompt_str,
                initial_doc_text=doc_str
            )
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.generated_result:
                res = dlg.generated_result
                clips = res.get("timeline_clips", [])
                if not clips:
                    return

                if self.main_window and hasattr(self.main_window, 'tabs'):
                    self.main_window.tabs.setCurrentWidget(self)

                # 기존 타임라인 정리 여부 확인
                if self.timeline_view.get_timeline_data():
                    r = QMessageBox.question(
                        self, "타임라인 정리",
                        "현재 타임라인에 기존 클립들이 있습니다.\n기존 클립을 모두 지우고 새 훈련 음원으로 교체하시겠습니까?",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.Yes
                    )
                    if r == QMessageBox.StandardButton.Yes:
                        self.timeline_view.clear_all()

                # 클립들을 타임라인에 배치 (배치 중 불필요한 background auto-mix 덮어쓰기 방지)
                self.timeline_view.blockSignals(True)
                for c in clips:
                    self.timeline_view.add_clip(
                        c["text"],
                        c["file"],
                        c["time"],
                        c["track"],
                        c["duration"],
                        vol_db=c.get("vol", 0.0)
                    )
                self.timeline_view.blockSignals(False)

                if hasattr(self.timeline_view, "_ensure_duration_for_clips"):
                    self.timeline_view._ensure_duration_for_clips()

                # 플레이어 길이 설정 및 완성본 마스터 오디오를 auto_mix_path로 즉시 복사 (지연 없는 즉시 재생)
                self.bgm_length = res.get("total_duration_sec", 60.0)
                self.current_time = 0.0
                self.last_suggested_filename = res.get("suggested_filename", "")
                self.update_ui_time()

                self._apply_wizard_master_audio(res.get("master_audio_path", ""))
                
                mode_name = res.get("mode_name", "스파링 훈련")
                QMessageBox.information(
                    self, "로드 완료",
                    f"🎉 [{mode_name}] 트랙이 타임라인에 완벽히 로드되었습니다!\n"
                    "트랙 1: 배경음악(BGM) | 트랙 2: 신호음(호각/비프) | 트랙 3: 훈련 구령 음성\n\n"
                    "[▶️ 재생] 버튼을 눌러 소리를 확인해 보세요."
                )
        except Exception as e:
            import traceback
            traceback.print_exc()
            QMessageBox.critical(self, "마법사 실행 오류", f"스파링 마법사 실행 중 오류가 발생했습니다:\n{e}")

    def _apply_wizard_master_audio(self, master_path: str):
        """마법사 완성 마스터 오디오를 즉시 재생 파일로 안전하게 복사 (Windows 파일 잠금 회피)"""
        if hasattr(self, "auto_mix_timer") and self.auto_mix_timer.isActive():
            self.auto_mix_timer.stop()
        self.auto_mix_pending = False
        if master_path and os.path.exists(master_path):
            import shutil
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
        """🧘‍♂️ 준비운동·스트레칭·요가 마법사 열기 및 타임라인 로드"""
        try:
            tts_eng = self.main_window.tts_engine if self.main_window else None
            prompt_str = initial_prompt if isinstance(initial_prompt, str) else ""
            doc_str = initial_doc_text if isinstance(initial_doc_text, str) else ""
            dlg = WarmupDialog(
                parent=self,
                tts_engine=tts_eng,
                initial_prompt=prompt_str,
                initial_doc_text=doc_str
            )
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.generated_result:
                res = dlg.generated_result
                clips = res.get("timeline_clips", [])
                if not clips:
                    return

                if self.main_window and hasattr(self.main_window, 'tabs'):
                    self.main_window.tabs.setCurrentWidget(self)

                # 기존 타임라인 정리 여부 확인
                if self.timeline_view.get_timeline_data():
                    r = QMessageBox.question(
                        self, "타임라인 정리",
                        "현재 타임라인에 기존 클립들이 있습니다.\n기존 클립을 모두 지우고 새 준비운동 음원으로 교체하시겠습니까?",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.Yes
                    )
                    if r == QMessageBox.StandardButton.Yes:
                        self.timeline_view.clear_all()

                # 클립들을 타임라인에 배치 (불필요한 자동 재믹싱 시그널 차단)
                self.timeline_view.blockSignals(True)
                for c in clips:
                    self.timeline_view.add_clip(
                        c["text"],
                        c["file"],
                        c["time"],
                        c["track"],
                        c["duration"],
                        vol_db=c.get("vol", 0.0)
                    )
                self.timeline_view.blockSignals(False)
                if hasattr(self.timeline_view, "_ensure_duration_for_clips"):
                    self.timeline_view._ensure_duration_for_clips()

                # 플레이어 길이 설정 및 완성본 마스터 오디오를 auto_mix_path로 즉시 복사 (지연 없는 즉시 재생)
                self.bgm_length = res.get("total_duration_sec", 60.0)
                self.current_time = 0.0
                self.update_ui_time()

                self._apply_wizard_master_audio(res.get("master_audio_path", ""))

                routine_name = res.get("routine_name", "준비운동")
                QMessageBox.information(
                    self, "로드 완료",
                    f"🎉 [{routine_name}] 트랙이 타임라인에 완벽히 로드되었습니다!\n"
                    "트랙 1: 배경음악(BGM) | 트랙 2: 신호음(차임벨) | 트랙 3: 사범 멘트 & 8박자 구령\n\n"
                    "[▶️ 재생] 버튼을 눌러 소리를 확인해 보세요."
                )
        except Exception as e:
            import traceback
            traceback.print_exc()
            QMessageBox.critical(self, "마법사 실행 오류", f"준비운동 마법사 실행 중 오류가 발생했습니다:\n{e}")

    def open_jump_rope_tab(self):
        """🪢 음악줄넘기 전용 편집 탭으로 즉시 이동"""
        if self.main_window and hasattr(self.main_window, "jump_rope_tab") and hasattr(self.main_window, "tabs"):
            self.main_window.tabs.setCurrentWidget(self.main_window.jump_rope_tab)

    def load_wizard_timeline(self, res: dict, title: str = "음악줄넘기"):
        """공통 마법사 생성 결과(5트랙 클립 + 마스터 오디오)를 DAW 타임라인에 적재"""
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
                QMessageBox.StandardButton.Yes
            )
            if r == QMessageBox.StandardButton.Yes:
                self.timeline_view.clear_all()

        self.timeline_view.blockSignals(True)
        for c in clips:
            self.timeline_view.add_clip(
                c["text"],
                c["file"],
                c["time"],
                c["track"],
                c["duration"],
                vol_db=c.get("vol", 0.0)
            )
        self.timeline_view.blockSignals(False)
        if hasattr(self.timeline_view, "_ensure_duration_for_clips"):
            self.timeline_view._ensure_duration_for_clips()

        self.bgm_length = res.get("total_duration_sec", 60.0)
        self.current_time = 0.0
        self.last_suggested_filename = res.get("suggested_filename", "")
        self.update_ui_time()

        self._apply_wizard_master_audio(res.get("master_audio_path", ""))
        self.cb_lock_clips.setChecked(True)

        routine_name = res.get("routine_name", title)
        QMessageBox.information(
            self, "로드 완료",
            f"🎉 [{routine_name}] 트랙이 타임라인에 완벽히 로드되었습니다!\n"
            "트랙 1: 배경음악(BGM) | 트랙 2: 신호음 | 트랙 3: 지도 멘트 | 트랙 4: 박자·구령 | 트랙 5: 리듬비트·숨고르기\n\n"
            "[▶️ 재생] 버튼을 눌러 소리를 확인해 보세요."
        )

