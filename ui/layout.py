import sys
import os
import shutil
import platform
import subprocess
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QTextEdit, QPlainTextEdit, QPushButton, QComboBox, QListWidget,
    QGroupBox, QFileDialog, QMessageBox, QTabWidget, QScrollArea,
    QProgressBar, QSlider, QInputDialog, QSizePolicy, QRadioButton, QLineEdit
)
from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QIcon

# 코어 모듈 임포트
from core.tts_engine import TTSEngine
from core.ai_generator import AIGenerator, extract_text_from_file, fetch_text_from_url, load_common_settings
from ui.ai_settings_dialog import GlobalAISettingsDialog
from utils.project_manager import ProjectManager
from utils.model_installer import ModelInstallerThread
from utils.hangul_composer import compose_hangul_jamo, bind_hangul_composer
import pygame
from PyQt6.QtCore import Qt as _QtUnused  # keep compatibility


class AIScriptWorker(QThread):
    finished_ok = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, prompt: str, doc_text: str = "", existing_draft: str = "", parent=None):
        super().__init__(parent)
        self.prompt = prompt
        self.doc_text = doc_text
        self.existing_draft = existing_draft

    def run(self):
        try:
            gen = AIGenerator()
            script = gen.generate_draft(
                user_text=self.prompt,
                difficulty_level="3단계",
                document_text=self.doc_text,
                existing_draft=self.existing_draft,
            )
            if script.startswith("오류:"):
                self.failed.emit(script)
            else:
                self.finished_ok.emit(script)
        except Exception as e:
            self.failed.emit(str(e))

class ClickableSlider(QSlider):
    """
    QSlider 기본 pageStep(10) 버그(클릭 시 0.5x <-> 1.5x 널뛰기)를 원천 차단하고,
    마우스 클릭 지점으로 즉시 부드럽게 이동하며 1.0x(표준 배속) 자석 스냅을 지원하는 고정밀 슬라이더
    """
    def __init__(self, orientation=Qt.Orientation.Horizontal, parent=None):
        super().__init__(orientation, parent)
        self.setSingleStep(1)
        self.setPageStep(1)  # 10단위 점프 버그 방지 (1단위 정밀 제어)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def wheelEvent(self, event):
        event.ignore()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            slider_width = max(1, self.width())
            slider_min = self.minimum()
            slider_max = self.maximum()
            pos_x = event.position().x() if hasattr(event, 'position') else event.x()
            ratio = max(0.0, min(1.0, pos_x / float(slider_width)))
            exact_val = slider_min + ratio * (slider_max - slider_min)

            # 1.0x (값 10) 부근 클릭 시 10(1.0x)으로 강력한 자석 흡착
            if 9.4 <= exact_val <= 10.6:
                target_val = 10
            else:
                target_val = int(round(exact_val))

            self.setValue(target_val)
            event.accept()
        super().mousePressEvent(event)

class GenerateAudioThread(QThread):
    finished_signal = pyqtSignal(str)
    
    def __init__(self, tts_engine, text, speed_val, parent=None):
        super().__init__(parent)
        self.tts_engine = tts_engine
        self.text = text
        self.speed_val = speed_val
        
    def run(self):
        file_path = ""
        try:
            import os
            import uuid
            # 로드가 안되어 있으면 므저 스레드에서 로드 (UI 차단 방지)
            self.tts_engine.load_model()
            audio = self.tts_engine.generate_audio(self.text, speed=self.speed_val)
            if audio:
                os.makedirs(os.path.join("projects", "temp_tts"), exist_ok=True)
                temp_filename = f"gen_{uuid.uuid4().hex[:8]}.wav"
                file_path = os.path.join("projects", "temp_tts", temp_filename)
                audio.export(file_path, format="wav")
        except Exception as e:
            print("오디오 생성 오류:", e)
            if hasattr(self.tts_engine, 'last_error'):
                self.tts_engine.last_error = f"오디오 생성 중 오류 발생: {str(e)}"
        finally:
            self.finished_signal.emit(file_path)

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("TTS 컨트롤 및 AI 마스터 운동 스케줄러 (Qwen3-TTS 탑재)")
        try:
            screen = QApplication.primaryScreen()
            avail = screen.availableGeometry() if screen else None
        except Exception:
            avail = None
        if avail is not None:
            self.resize(min(1100, max(820, avail.width() - 32)), min(850, max(580, avail.height() - 48)))
        else:
            self.resize(1100, 850)

        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(600)
        self._autosave_timer.timeout.connect(self.auto_save_state)
        
        # 앱 창 아이콘 설정
        for icon_path in [
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "icon.png"),
            os.path.join(getattr(sys, '_MEIPASS', ''), "assets", "icon.png") if hasattr(sys, '_MEIPASS') else "",
            os.path.join(os.path.expanduser("~"), ".aimaster_tts", "assets", "icon.png"),
            "assets/icon.png"
        ]:
            if icon_path and os.path.exists(icon_path):
                self.setWindowIcon(QIcon(icon_path))
                break
        
        self.tts_engine = TTSEngine()
        self.project_manager = ProjectManager()
        
        self.last_dir = ""
        self.installer_thread = None
        self.updater = None
        self.temp_playback_file = ""
        self.playback_state = "STOPPED"
        
        pygame.mixer.init()
        if pygame.mixer.get_num_channels() < 12:
            pygame.mixer.set_num_channels(12)
        pygame.mixer.set_reserved(6)
        self.preview_channel = pygame.mixer.Channel(7) # 채널 7 사용 (스케줄러 채널 0~5와 분리)
        
        self.custom_voice_names = {f"user{i}": f"내 목소리 {i}" for i in range(1, 11)}
        self.init_ui()
        self.connect_signals()
        self.load_saved_project()
        self.refresh_voice_status()
        
    def load_saved_project(self):
        state = self.project_manager.load_state()
        
        # UI 업데이트 중 시그널 발생(연쇄 저장 등) 방지
        self.local_input_text.blockSignals(True)
        self.api_input_text.blockSignals(True)
        self.engine_combo.blockSignals(True)
        self.voice_combo.blockSignals(True)
        self.speed_slider.blockSignals(True)
        
        if state.get("custom_voice_names"):
            self.custom_voice_names = state["custom_voice_names"]
        self.update_voice_combo_items()
        
        if state.get("local_input_text"):
            self.local_input_text.setPlainText(state["local_input_text"])
        if state.get("api_input_text"):
            self.api_input_text.setPlainText(state["api_input_text"])
        if state.get("last_dir"):
            self.last_dir = state["last_dir"]
        saved_engine = state.get("engine_combo", "Edge-TTS (초고음질 온라인)")
        saved_voice = state.get("voice_combo", None)
        
        if saved_engine:
            ok_avail, _ = TTSEngine.check_engine_availability(saved_engine)
            if not ok_avail:
                saved_engine = "Edge-TTS (초고음질 온라인)"
                saved_voice = None
            elif "Qwen3" in saved_engine:
                # 시작 시 무거운 Qwen3 모델이 아직 다운로드되지 않은 상태라면 가벼운 Edge-TTS로 안전하게 기본 설정
                repo_id = "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice" if "0.6B" in saved_engine else "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"
                helper = ModelInstallerThread(repo_id=repo_id)
                if not helper._check_local_cache():
                    saved_engine = "Edge-TTS (초고음질 온라인)"
                    saved_voice = None
            self.engine_combo.setCurrentText(saved_engine)
        if state.get("speed_slider"):
            self.speed_slider.setValue(state["speed_slider"])
            self.on_speed_changed(state["speed_slider"])
        self.update_custom_voice_ui()
            
        self.local_input_text.blockSignals(False)
        self.api_input_text.blockSignals(False)
        self.engine_combo.blockSignals(False)
        self.voice_combo.blockSignals(False)
        self.speed_slider.blockSignals(False)
        
        # 엔진 변경 처리 수동 호출 시 저장된 화자 복원 보호
        self.on_engine_changed(self.engine_combo.currentText(), restore_voice=saved_voice, is_startup=True)
            
    def schedule_auto_save(self):
        self._autosave_timer.start()

    def auto_save_state(self):
        state_dict = {
            "local_input_text": self.local_input_text.toPlainText(),
            "api_input_text": self.api_input_text.toPlainText(),
            "last_dir": getattr(self, "last_dir", ""),
            "engine_combo": getattr(self, "engine_combo", type("Dummy",(),{"currentText":lambda: ""})).currentText(),
            "voice_combo": getattr(self, "voice_combo", type("Dummy",(),{"currentText":lambda: ""})).currentText(),
            "speed_slider": getattr(self, "speed_slider", type("Dummy",(),{"value":lambda: 10})).value(),
            "custom_voice_names": getattr(self, "custom_voice_names", {})
        }
        
        if hasattr(self, 'scheduler_tab'):
            self.scheduler_tab.save_state()
        if hasattr(self, 'jump_rope_tab'):
            self.jump_rope_tab.save_state()
            
        import json
        import os
        try:
            os.makedirs("projects", exist_ok=True)
            with open(os.path.join("projects", "last_session.json"), "w", encoding="utf-8") as f:
                json.dump(state_dict, f, ensure_ascii=False, indent=4)
        except Exception:
            pass
            
    def init_ui(self):
        # 상단 메뉴바 구성 (설정 및 수련자료 / 도움말)
        menubar = self.menuBar()
        settings_menu = menubar.addMenu("설정 및 수련자료(&S)")
        act_ai_settings = settings_menu.addAction("⚙️ AI 키·구글링크·공통 수련자료 통합 설정")
        act_ai_settings.triggered.connect(self.open_global_ai_settings)

        help_menu = menubar.addMenu("도움말(&H)")
        act_update = help_menu.addAction("🔄 최신 업데이트 확인")
        act_update.triggered.connect(self.manual_check_update)
        act_about = help_menu.addAction("ℹ️ 프로그램 정보")
        act_about.triggered.connect(self.show_about_dialog)

        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QHBoxLayout(central_widget)
        
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        
        # 최상단 헤더 바 (앱 타이틀, AI·수련자료 통합 설정, 업데이트 확인 버튼)
        top_bar = QHBoxLayout()
        from utils.auto_updater import AutoUpdater
        cur_v = AutoUpdater().current_version
        title_lbl = QLabel(f"🎙️ AI 마스터 TTS 컨트롤러 (v{cur_v})")
        title_lbl.setStyleSheet("font-size: 14px; font-weight: bold; color: #2563eb;")
        top_bar.addWidget(title_lbl)
        top_bar.addStretch()

        self.btn_open_web_manual = QPushButton("📖 온라인 사용 설명서")
        self.btn_open_web_manual.setToolTip("무료 Gemini API 키 발급법, 1분 설치법, 화면 구성 상세 가이드 웹페이지를 엽니다.")
        self.btn_open_web_manual.setStyleSheet("""
            QPushButton {
                background-color: #f59e0b;
                color: #0b0f19;
                font-weight: 800;
                padding: 4px 12px;
                border-radius: 4px;
                border: 1px solid #d97706;
            }
            QPushButton:hover {
                background-color: #d97706;
                color: #ffffff;
            }
        """)
        self.btn_open_web_manual.clicked.connect(self.open_web_manual)
        top_bar.addWidget(self.btn_open_web_manual)

        self.btn_global_ai_settings = QPushButton("⚙️ AI·수련자료 통합 설정")
        self.btn_global_ai_settings.setToolTip("Gemini API Key, 구글 드라이브 공유 링크, 수련계획표 파일, 공통 기본 정보를 한곳에서 설정합니다.")
        self.btn_global_ai_settings.setStyleSheet("""
            QPushButton {
                background-color: #7c3aed;
                color: white;
                font-weight: bold;
                padding: 4px 12px;
                border-radius: 4px;
                border: 1px solid #6d28d9;
            }
            QPushButton:hover {
                background-color: #6d28d9;
            }
        """)
        self.btn_global_ai_settings.clicked.connect(self.open_global_ai_settings)
        top_bar.addWidget(self.btn_global_ai_settings)
        
        self.btn_check_update = QPushButton("🔄 최신 업데이트 확인")
        self.btn_check_update.setStyleSheet("""
            QPushButton {
                background-color: #2563eb;
                color: white;
                font-weight: bold;
                padding: 4px 12px;
                border-radius: 4px;
                border: 1px solid #1d4ed8;
            }
            QPushButton:hover {
                background-color: #1d4ed8;
            }
        """)
        self.btn_check_update.clicked.connect(self.manual_check_update)
        top_bar.addWidget(self.btn_check_update)
        left_layout.addLayout(top_bar)
        
        self.tabs = QTabWidget()
        
        # ----------------------------------------------------
        # [탭 1] TTS 엔진 및 목소리 설정 (기존 1,3번 통합)
        # ----------------------------------------------------
        tab1 = QWidget()
        tab1_layout = QVBoxLayout(tab1)
        
        # 1. 엔진 선택 파트
        engine_group = QGroupBox("TTS 인공지능 엔진 및 모델 선택")
        engine_layout = QVBoxLayout()
        
        h_engine = QHBoxLayout()
        self.engine_combo = QComboBox()
        self.engine_combo.addItems([
            "Edge-TTS (초고음질 온라인)",
            "Qwen3-TTS (0.6B)",
            "Qwen3-TTS (1.7B)",
            "Coqui XTTS v2"
        ])
        h_engine.addWidget(QLabel("사용할 엔진:"))
        h_engine.addWidget(self.engine_combo)
        engine_layout.addLayout(h_engine)
        
        # 프로그래스바 (Qwen3 모델 다운로드용)
        self.dl_progress = QProgressBar()
        self.dl_progress.setValue(0)
        self.dl_progress.hide()
        engine_layout.addWidget(self.dl_progress)
        
        self.dl_status = QLabel("엔진을 변경하면 최초 1회 다운로드가 진행될 수 있습니다.")
        self.dl_status.setStyleSheet("color: gray;")
        engine_layout.addWidget(self.dl_status)
        
        engine_group.setLayout(engine_layout)
        tab1_layout.addWidget(engine_group)
        
        # 2. 목소리 및 속도 설정 파트
        voice_group = QGroupBox("목소리 및 출력 속도 설정")
        voice_layout = QVBoxLayout()
        
        h_voice = QHBoxLayout()
        self.voice_combo = QComboBox()
        # Items will be populated by update_voice_combo_items()
        h_voice.addWidget(QLabel("음성 선택:"))
        h_voice.addWidget(self.voice_combo)
        voice_layout.addLayout(h_voice)

        # 모델 특성 및 사용 안내 레이블
        self.voice_desc_lbl = QLabel("")
        self.voice_desc_lbl.setStyleSheet("color: #3498db; font-size: 12px; padding: 2px 4px;")
        self.voice_desc_lbl.setWordWrap(True)
        voice_layout.addWidget(self.voice_desc_lbl)
        
        h_speed = QHBoxLayout()
        lbl_speed_title = QLabel("출력 속도:")
        lbl_speed_title.setStyleSheet("font-weight: bold;")
        h_speed.addWidget(lbl_speed_title)

        self.speed_slider = ClickableSlider(Qt.Orientation.Horizontal)
        self.speed_slider.setMinimum(5)   # 0.5x
        self.speed_slider.setMaximum(20)  # 2.0x
        self.speed_slider.setValue(10)    # 1.0x 기본
        self.speed_slider.setSingleStep(1)
        self.speed_slider.setPageStep(1)  # 10단위 널뛰기 점프 원천 방지
        self.speed_slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.speed_slider.setTickInterval(1)
        h_speed.addWidget(self.speed_slider, 1)

        self.speed_label = QLabel("속도: 1.0x (표준)")
        self.speed_label.setFixedWidth(125)
        self.speed_label.setStyleSheet("font-weight: bold; color: #16a34a; font-size: 13px;")
        h_speed.addWidget(self.speed_label)

        # 기본 표준 속도(1.0x) 즉시 초기화 버튼
        self.btn_reset_speed = QPushButton("⏮️ 1.0x (표준)")
        self.btn_reset_speed.setToolTip("기본 배속인 1.0x (표준 속도)로 즉시 재설정합니다.")
        self.btn_reset_speed.setStyleSheet("padding: 3px 8px; font-weight: bold; background-color: #f1f5f9; color: #0f172a; border: 1px solid #cbd5e1; border-radius: 4px;")
        self.btn_reset_speed.clicked.connect(lambda: self.set_speed_preset(10))
        h_speed.addWidget(self.btn_reset_speed)

        # 주요 배속 빠른 선택 버튼
        btn_speed_08 = QPushButton("0.8x")
        btn_speed_08.setToolTip("차분하고 느린 속도 (0.8x)")
        btn_speed_08.setStyleSheet("padding: 3px 6px; font-size: 11px;")
        btn_speed_08.clicked.connect(lambda: self.set_speed_preset(8))
        h_speed.addWidget(btn_speed_08)

        btn_speed_10 = QPushButton("1.0x")
        btn_speed_10.setToolTip("기본 보통 속도 (1.0x)")
        btn_speed_10.setStyleSheet("padding: 3px 6px; font-size: 11px; font-weight: bold; color: #16a34a;")
        btn_speed_10.clicked.connect(lambda: self.set_speed_preset(10))
        h_speed.addWidget(btn_speed_10)

        btn_speed_12 = QPushButton("1.2x")
        btn_speed_12.setToolTip("약간 빠른 속도 (1.2x)")
        btn_speed_12.setStyleSheet("padding: 3px 6px; font-size: 11px;")
        btn_speed_12.clicked.connect(lambda: self.set_speed_preset(12))
        h_speed.addWidget(btn_speed_12)

        btn_speed_15 = QPushButton("1.5x")
        btn_speed_15.setToolTip("빠른 안내 속도 (1.5x)")
        btn_speed_15.setStyleSheet("padding: 3px 6px; font-size: 11px;")
        btn_speed_15.clicked.connect(lambda: self.set_speed_preset(15))
        h_speed.addWidget(btn_speed_15)

        voice_layout.addLayout(h_speed)
        
        voice_group.setLayout(voice_layout)
        tab1_layout.addWidget(voice_group)
        
        # 3. 텍스트 입력 및 스트리밍 파트 (좌우 분할)
        split_layout = QHBoxLayout()
        
        # API 키 불러오기
        self.api_key = None
        self.settings_file = "settings.json"
        self.load_settings()

        # macOS 한글 IME(두벌식) 조합 세션을 온전히 보존하면서 붙여넣기 및 전송 시 완벽 조합을 보장하는 고성능 TextEdit
        from utils.hangul_composer import compose_hangul_jamo

        class CustomTextEdit(QTextEdit):
            def __init__(self, parent=None, layout_ref=None, is_api=False):
                super().__init__(parent)
                self.layout_ref = layout_ref
                self.is_api = is_api
                from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
                self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, True)
                self.textChanged.connect(self._on_text_changed)

            def _on_text_changed(self):
                # macOS NFD 자모 분리 현상 전용 보정 (Windows IME 조합 중 커서/글자 깨짐 방지)
                if sys.platform != "darwin":
                    return
                text = self.toPlainText()
                # 낱개 자모(호환 자모 또는 NFD)가 포함되어 있을 때만 실시간 자동 결합 수행
                has_jamo = any('\u3131' <= ch <= '\u318e' or '\u1100' <= ch <= '\u11ff' for ch in text)
                if not has_jamo:
                    return

                composed = compose_hangul_jamo(text)
                if composed != text:
                    cursor = self.textCursor()
                    pos = cursor.position()
                    diff = len(text) - len(composed)
                    self.blockSignals(True)
                    self.setPlainText(composed)
                    new_pos = max(0, pos - diff)
                    cursor.setPosition(min(new_pos, len(composed)))
                    self.setTextCursor(cursor)
                    self.blockSignals(False)

            def insertFromMimeData(self, source):
                """클립보드 등 외부 텍스트 붙여넣기 시 분리된 한글 자모(NFD)를 온전한 한글로 즉시 조합 삽입"""
                if source.hasText():
                    composed = compose_hangul_jamo(source.text())
                    self.insertPlainText(composed)
                else:
                    super().insertFromMimeData(source)

            def focusOutEvent(self, event):
                """입력 포커스를 벗어날 때 혹시 남아있는 분리 자모가 있다면 온전한 한글로 안전 보정"""
                super().focusOutEvent(event)
                text = self.toPlainText()
                composed = compose_hangul_jamo(text)
                if composed != text:
                    cursor = self.textCursor()
                    pos = cursor.position()
                    self.setPlainText(composed)
                    cursor.setPosition(min(pos, len(composed)))
                    self.setTextCursor(cursor)

            def keyPressEvent(self, event):
                from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
                if event.key() == Qt.Key.Key_Return and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                    # Enter 즉시 송출 시에도 최종 조합 정규화 후 실행
                    text = self.toPlainText()
                    composed = compose_hangul_jamo(text)
                    if composed != text:
                        self.setPlainText(composed)
                    if self.layout_ref:
                        if self.is_api and hasattr(self.layout_ref, 'api_stream_audio_logic'):
                            self.layout_ref.api_stream_audio_logic()
                        elif not self.is_api and hasattr(self.layout_ref, 'local_stream_audio_logic'):
                            self.layout_ref.local_stream_audio_logic()
                else:
                    super().keyPressEvent(event)

        from PyQt6.QtGui import QFont

        # ==========================================
        # 3-1. 좌측: 로컬 모드 그룹
        # ==========================================
        local_group = QGroupBox("💻 로컬 모드 (오디오 파일 생성/보관함 저장)")
        local_layout = QVBoxLayout()

        guide_box = QTextEdit()
        guide_box.setReadOnly(True)
        guide_box.setMaximumHeight(92)
        guide_box.setStyleSheet(
            "background-color: #fef9e7; color: #784212; "
            "border: 1px solid #f0b429; border-radius: 5px; "
            "padding: 5px; font-size: 12px;"
        )
        guide_box.setPlainText(
            "💡 [1번 탭 ➔ 각 운동 플랫폼 마법사 창 직통 연동 안내]\n"
            "• 아래 입력칸에 운동 요구사항(예: 서킷 팔굽혀펴기 2회, 빠른발차기 5회)을 적고 [🚀 플랫폼 창 열기 & 템플릿 생성]을 누르면,\n"
            "  해당 플랫폼 마법사 창(서킷·릴레이·반응·콤비·스파링·준비운동·셔틀런)이 자동으로 열리며 즉석 템플릿이 세팅됩니다!\n"
            "• 현재 창에서 일반 안내방송 대본을 만들려면 [🎙️ 현재 창 대본 생성]을 누른 뒤 한글 수정 후 [🔄 수정한 한글로 다시 생성]을 누르세요."
        )
        local_layout.addWidget(guide_box)

        # 🤖 초간편 AI 수업 대본 즉석 템플릿 & 플랫폼 창 자동 열기 박스
        ai_box_layout = QVBoxLayout()
        ai_box_layout.setSpacing(5)

        # 1) 원클릭 플랫폼 마법사 바로 열기 버튼 행
        h_quick_wizards = QHBoxLayout()
        lbl_qw = QLabel("⚡ 플랫폼 바로 열기:")
        lbl_qw.setStyleSheet("font-weight: bold; color: #475569; font-size: 12px;")
        h_quick_wizards.addWidget(lbl_qw)

        btn_qw_sparring = QPushButton("🥋 서킷·스파링 마법사 열기")
        btn_qw_sparring.setToolTip("서킷 인터벌 / 릴레이 미트 / 반응 훈련 / 스텝 콤비 / 정규 스파링 마법사 창을 바로 엽니다.\n(아래 입력칸에 적은 요구사항이 있으면 함께 전달됩니다)")
        btn_qw_sparring.setStyleSheet("background-color: #be185d; color: white; font-weight: bold; padding: 4px 8px; border-radius: 5px; font-size: 12px;")
        btn_qw_sparring.clicked.connect(lambda: self._open_platform_from_tab1("circuit"))
        h_quick_wizards.addWidget(btn_qw_sparring)

        btn_qw_warmup = QPushButton("🧘‍♂️ 준비운동 마법사 열기")
        btn_qw_warmup.setToolTip("준비운동·스트레칭·요가 음원 마법사 창을 바로 엽니다.\n(아래 입력칸에 적은 요구사항이 있으면 함께 전달됩니다)")
        btn_qw_warmup.setStyleSheet("background-color: #16a34a; color: white; font-weight: bold; padding: 4px 8px; border-radius: 5px; font-size: 12px;")
        btn_qw_warmup.clicked.connect(lambda: self._open_platform_from_tab1("warmup"))
        h_quick_wizards.addWidget(btn_qw_warmup)

        btn_qw_shuttle = QPushButton("🏃‍♂️ 셔틀런 마법사 열기")
        btn_qw_shuttle.setToolTip("실내 셔틀런(오래달리기) 음원 생성 마법사 창을 바로 엽니다.")
        btn_qw_shuttle.setStyleSheet("background-color: #d97706; color: white; font-weight: bold; padding: 4px 8px; border-radius: 5px; font-size: 12px;")
        btn_qw_shuttle.clicked.connect(lambda: self._open_platform_from_tab1("shuttle"))
        h_quick_wizards.addWidget(btn_qw_shuttle)

        btn_qw_jumprope = QPushButton("🪢 음악줄넘기 마법사")
        btn_qw_jumprope.setToolTip("음악줄넘기 전용 편집 탭(진도별 세분화·BPM 리듬·한/영 난이도)으로 바로 이동합니다.")
        btn_qw_jumprope.setStyleSheet("background-color: #4f46e5; color: white; font-weight: bold; padding: 4px 8px; border-radius: 5px; font-size: 12px;")
        btn_qw_jumprope.clicked.connect(lambda: self._open_platform_from_tab1("jump_rope"))
        h_quick_wizards.addWidget(btn_qw_jumprope)
        h_quick_wizards.addStretch()
        ai_box_layout.addLayout(h_quick_wizards)

        # 2) 요구사항 입력 시 전달할 대상 플랫폼 선택
        h_target_row = QHBoxLayout()
        lbl_target = QLabel("🎯 실행 대상 플랫폼:")
        lbl_target.setStyleSheet("font-weight: bold; color: #5b21b6; font-size: 12px;")
        h_target_row.addWidget(lbl_target)

        self.combo_ai_target_platform = QComboBox()
        self.combo_ai_target_platform.addItem("🎯 자동 감지 (입력 내용에 맞춰 해당 플랫폼 마법사 창 자동 열기 - 추천)", "auto")
        self.combo_ai_target_platform.addItem("🔥 [마법사 창 열기] 기능성 서킷 인터벌 탭으로 전달", "circuit")
        self.combo_ai_target_platform.addItem("🔄 [마법사 창 열기] 1:1/1:2/1:3 릴레이 미트 탭으로 전달", "relay")
        self.combo_ai_target_platform.addItem("⚡ [마법사 창 열기] 스텝 & 실전 반응 탭으로 전달", "reaction")
        self.combo_ai_target_platform.addItem("🔥 [마법사 창 열기] 스텝 + 콤비네이션 연타 탭으로 전달", "combo")
        self.combo_ai_target_platform.addItem("🥊 [마법사 창 열기] 정규 스파링 라운드 탭으로 전달", "round")
        self.combo_ai_target_platform.addItem("🧘‍♂️ [마법사 창 열기] 준비운동·스트레칭 마법사로 전달", "warmup")
        self.combo_ai_target_platform.addItem("🪢 [전용 탭 열기] 음악줄넘기 마법사 탭으로 전달", "jump_rope")
        self.combo_ai_target_platform.addItem("🏃‍♂️ [마법사 창 열기] 셔틀런 음원 마법사로 전달", "shuttle")
        self.combo_ai_target_platform.addItem("🎙️ [현재 창] 아래 일반 TTS 대본 편집창에 바로 생성", "general_tts")
        h_target_row.addWidget(self.combo_ai_target_platform, 1)
        ai_box_layout.addLayout(h_target_row)

        # 3) 넓은 요구사항 입력창 (macOS 한글 자모 분리 방지 내장)
        self.txt_ai_script_prompt = QTextEdit()
        bind_hangul_composer(self.txt_ai_script_prompt)
        self.txt_ai_script_prompt.setPlaceholderText(
            "🤖 운동 요구사항 입력: 예) 서킷으로 팔굽혀펴기 2회, 빠른발차기 5회, 버피 2회 할거야 / 스텝 뛰다가 3연타 반응 훈련 등"
        )
        self.txt_ai_script_prompt.setMinimumHeight(56)
        self.txt_ai_script_prompt.setMaximumHeight(72)
        self.txt_ai_script_prompt.setStyleSheet(
            "border: 2px solid #8b5cf6; border-radius: 6px; padding: 6px 8px; font-size: 13px; font-weight: bold;"
        )
        ai_box_layout.addWidget(self.txt_ai_script_prompt)

        h_ai_script = QHBoxLayout()
        self.btn_ai_script_link = QPushButton("🔗 구글링크")
        self.btn_ai_script_link.setToolTip("구글 드라이브 / 문서 / 시트 공유 링크에서 수련계획표를 불러옵니다.")
        self.btn_ai_script_link.setStyleSheet("background-color: #2563eb; color: white; font-weight: bold; padding: 5px 8px; border-radius: 5px; font-size: 12px;")
        self.btn_ai_script_link.clicked.connect(self._on_ai_load_script_gdrive)
        h_ai_script.addWidget(self.btn_ai_script_link)

        self.btn_ai_script_file = QPushButton("📂 파일")
        self.btn_ai_script_file.setToolTip("내 컴퓨터의 수련계획표(.txt, .docx, .md, .csv)를 불러옵니다.")
        self.btn_ai_script_file.setStyleSheet("background-color: #0284c7; color: white; font-weight: bold; padding: 5px 8px; border-radius: 5px; font-size: 12px;")
        self.btn_ai_script_file.clicked.connect(self._on_ai_load_script_file)
        h_ai_script.addWidget(self.btn_ai_script_file)

        self.btn_ai_script_gen = QPushButton("🚀 플랫폼 창 열기 & 템플릿 생성")
        self.btn_ai_script_gen.setToolTip("입력한 요구사항에 맞는 플랫폼 마법사 창(서킷/스파링/준비운동 등)을 자동으로 열고 즉석 템플릿을 생성합니다.")
        self.btn_ai_script_gen.setStyleSheet("background-color: #7c3aed; color: white; font-weight: bold; padding: 5px 10px; border-radius: 5px; font-size: 12px;")
        self.btn_ai_script_gen.clicked.connect(self._on_ai_generate_script)
        h_ai_script.addWidget(self.btn_ai_script_gen)

        self.btn_ai_script_direct = QPushButton("🎙️ 현재 창 대본 생성")
        self.btn_ai_script_direct.setToolTip("플랫폼 창을 열지 않고 바로 아래 일반 TTS 대본 편집창에 대본을 생성합니다.")
        self.btn_ai_script_direct.setStyleSheet("background-color: #4f46e5; color: white; font-weight: bold; padding: 5px 8px; border-radius: 5px; font-size: 12px;")
        self.btn_ai_script_direct.clicked.connect(lambda: self._on_ai_generate_script(force_general_tts=True))
        h_ai_script.addWidget(self.btn_ai_script_direct)

        self.btn_ai_script_refine = QPushButton("🔄 수정한 한글로 다시 생성")
        self.btn_ai_script_refine.setToolTip("아래 대본 편집창에서 한국어만 편하게 수정한 뒤 누르면, 수정한 한글에 맞춰 현장 영어 구령과 설명을 다시 맞춰줍니다!")
        self.btn_ai_script_refine.setStyleSheet("background-color: #059669; color: white; font-weight: bold; padding: 5px 8px; border-radius: 5px; font-size: 12px;")
        self.btn_ai_script_refine.clicked.connect(self._on_ai_refine_script)
        h_ai_script.addWidget(self.btn_ai_script_refine)

        ai_box_layout.addLayout(h_ai_script)
        local_layout.addLayout(ai_box_layout)

        self.local_input_text = CustomTextEdit(layout_ref=self, is_api=False)
        self.local_input_text.setMinimumHeight(210)
        self.local_input_text.setPlaceholderText(
            "✏️ 제공된 대본 템플릿 확인 및 자유 수정 (넓은 편집창)\n"
            "• 한국어로 동작이나 횟수를 수정한 뒤 위 [🔄 수정한 한글로 다시 생성]을 누르면 영어 구령이 자동으로 맞춰집니다!\n"
            "• 수정 완료 후 아래 [⚙️ 로컬 렌더링 및 재생] 또는 [⬇️ 오디오 파일로 저장]을 누르세요."
        )
        font_local = self.local_input_text.font()
        font_local.setFamily("Apple SD Gothic Neo" if sys.platform == "darwin" else "Malgun Gothic")
        font_local.setPointSize(14)
        self.local_input_text.setFont(font_local)
        local_layout.addWidget(self.local_input_text, stretch=1)

        h_local_action = QHBoxLayout()
        self.local_stream_btn = QPushButton("⚙️ 로컬 렌더링 및 재생 (Enter)")
        self.local_stream_btn.setStyleSheet("background-color: #3498db; color: white; font-weight: bold; padding: 8px;")
        self.local_save_btn = QPushButton("⬇️ 오디오 파일로 저장")
        self.local_save_btn.setStyleSheet("background-color: #2ecc71; color: white; font-weight: bold; padding: 8px;")
        h_local_action.addWidget(self.local_stream_btn)
        h_local_action.addWidget(self.local_save_btn)
        local_layout.addLayout(h_local_action)

        h_local_playback = QHBoxLayout()
        self.btn_play = QPushButton("▶️ 재생")
        self.btn_pause = QPushButton("⏸️ 일시정지")
        self.btn_stop = QPushButton("⏹️ 정지")
        self.btn_play.clicked.connect(self.play_temp_audio)
        self.btn_pause.clicked.connect(self.pause_temp_audio)
        self.btn_stop.clicked.connect(self.stop_temp_audio)
        for btn in [self.btn_play, self.btn_pause, self.btn_stop]:
            btn.setStyleSheet("padding: 8px; font-weight: bold;")
            btn.setDisabled(True)
            h_local_playback.addWidget(btn)
        local_layout.addLayout(h_local_playback)

        local_group.setLayout(local_layout)
        split_layout.addWidget(local_group, stretch=1)

        # ==========================================
        # 3-2. 우측: 실시간 즉시 방송 그룹 (무료 Edge-TTS / 유료 API 겸용)
        # ==========================================
        api_group = QGroupBox("⚡ 실시간 즉시 방송 (수업 중 원클릭 송출)")
        api_group.setStyleSheet("QGroupBox { border: 2px solid #e67e22; border-radius: 5px; margin-top: 1ex; } QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top center; padding: 0 3px; color: #e67e22; font-weight: bold; }")
        api_layout = QVBoxLayout()

        api_top_layout = QHBoxLayout()
        self.api_voice_combo = QComboBox()
        self.update_api_voice_combo_items()
        
        self.api_voice_combo.currentIndexChanged.connect(self.on_api_voice_changed)
        
        self.api_key_btn = QPushButton("🔑 유료 API Key 설정")
        self.api_key_btn.setStyleSheet("background-color: #f39c12; color: white; font-weight: bold;")
        self.api_key_btn.clicked.connect(self.setup_api_key)
        
        api_top_layout.addWidget(QLabel("화자 선택:"))
        api_top_layout.addWidget(self.api_voice_combo)
        api_top_layout.addWidget(self.api_key_btn)
        api_layout.addLayout(api_top_layout)

        api_guide = QLabel("※ [무료] 화자는 키 없이 무제한 즉시 송출되며, [유료 API] 화자는 API Key가 필요합니다.")
        api_guide.setStyleSheet("color: #27ae60; font-weight: bold;")
        api_layout.addWidget(api_guide)

        self.api_input_text = CustomTextEdit(layout_ref=self, is_api=True)
        self.api_input_text.setPlaceholderText("실시간 API 텍스트 입력 (예: 다들 조용히 해주세요!) [Enter: 즉시 재생]")
        font_api = self.api_input_text.font()
        font_api.setFamily("Apple SD Gothic Neo" if sys.platform == "darwin" else "Malgun Gothic")
        font_api.setPointSize(16) # 좀 더 크게
        self.api_input_text.setFont(font_api)
        api_layout.addWidget(self.api_input_text)

        self.api_stream_btn = QPushButton("⚡ 즉시 말하기 (Enter)")
        self.api_stream_btn.setStyleSheet("background-color: #e74c3c; color: white; font-weight: bold; padding: 12px; font-size: 16px;")
        api_layout.addWidget(self.api_stream_btn)

        self.api_stop_btn = QPushButton("⏹️ API 음성 정지")
        self.api_stop_btn.setStyleSheet("padding: 8px; font-weight: bold;")
        self.api_stop_btn.clicked.connect(self.stop_temp_audio)
        self.api_stop_btn.setDisabled(True)
        api_layout.addWidget(self.api_stop_btn)

        api_group.setLayout(api_layout)
        split_layout.addWidget(api_group, stretch=1)
        
        # 합치기
        split_container = QWidget()
        split_container.setLayout(split_layout)
        tab1_layout.addWidget(split_container, stretch=1)
        
        # 4. 목소리 복제 등록 (기존 3번 탭 컨텐츠)
        register_group = QGroupBox("내 목소리 복제 등록")
        reg_layout = QVBoxLayout()
        
        guide_label = QLabel("★ 맑은 곳에서 '크고 씩씩한 구령 톤'으로 5~10초 녹음한 파일을 등록하세요.")
        guide_label.setStyleSheet("font-weight: bold;")
        reg_layout.addWidget(guide_label)
        
        from PyQt6.QtWidgets import QScrollArea, QGridLayout
        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setMinimumHeight(150)
        scroll_widget = QWidget()
        self.user_voice_layout = QGridLayout(scroll_widget)
        
        # Populated by update_custom_voice_ui
        scroll_area.setWidget(scroll_widget)
        reg_layout.addWidget(scroll_area)
        
        self.voice_status_lbl = QLabel("상태: 등록 대기중")
        reg_layout.addWidget(self.voice_status_lbl)
        register_group.setLayout(reg_layout)
        tab1_layout.addWidget(register_group)
        

        
        self.tabs.addTab(tab1, "🎙️ TTS 엔진 & 목소리 설정")
        
        # ----------------------------------------------------
        # [탭 2] AI 마스터 (자동 스케줄)
        # ----------------------------------------------------
        from ui.scheduler_tab import SchedulerTab
        self.scheduler_tab = SchedulerTab()
        self.tabs.addTab(self.scheduler_tab, "🧠 AI 마스터 (자동 스케줄)")
        
        # ----------------------------------------------------
        # [탭 3] 음악 편집기 (Audio Editor)
        # ----------------------------------------------------
        from ui.audio_editor_tab import AudioEditorTab
        self.audio_editor_tab = AudioEditorTab(main_window=self)
        self.tabs.addTab(self.audio_editor_tab, "🎵 음악 편집기")

        # ----------------------------------------------------
        # [탭 4] 음악줄넘기 마법사 (전용 편집 탭)
        # ----------------------------------------------------
        from ui.jump_rope_tab import JumpRopeTab
        self.jump_rope_tab = JumpRopeTab(main_window=self)
        self.tabs.addTab(self.jump_rope_tab, "🪢 음악줄넘기 마법사")
        
        left_layout.addWidget(self.tabs)
        
        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setWidget(left_panel)
        scroll_area.setStyleSheet("QScrollArea { border: none; }")
        
        main_layout.addWidget(scroll_area)
        
    def update_voice_combo_items(self, target_voice=None):
        current = target_voice if target_voice else self.voice_combo.currentText()
        self.voice_combo.blockSignals(True)
        self.voice_combo.clear()
        
        engine_name = self.engine_combo.currentText()
        if "Edge-TTS" in engine_name:
            items = [
                "선히 (한국어 여성, 기본 추천)",
                "인준 (한국어 남성, 기본 추천)",
                "현수 (한국어 남성, 다국어)",
                "Jenny (미국 영어 여성)",
                "Guy (미국 영어 남성)",
                "Nanami (일본어 여성)",
                "Xiaoxiao (중국어 여성)",
            ]
            self.voice_combo.addItems(items)
        else:
            custom_items = [f"{self.custom_voice_names.get(f'user{i}', f'내 목소리 {i}')} (voice_samples/user{i}.wav)" for i in range(1, 11)]
            self.voice_combo.addItems(custom_items + [
                "기본 남자 1 (voice_samples/male.wav)",
                "기본 여자 1 (voice_samples/female.wav)",
                "--- Qwen3 내장 기본 목소리 ---",
                "소희 (차분한 여성)",
                "라이언 (중후한 남성)",
                "에이든 (밝은 남성)",
                "오노_안나 (귀여운 여성)",
                "비비안 (활발한 여성)",
                "세레나 (친절한 여성)",
                "Uncle_Fu (엄격한 남성)",
                "딜런 (진지한 남성)",
                "에릭 (차분한 남성)"
            ])
            sep_idx = self.voice_combo.findText("--- Qwen3 내장 기본 목소리 ---")
            if sep_idx >= 0 and hasattr(self.voice_combo.model(), "item"):
                sep_item = self.voice_combo.model().item(sep_idx)
                if sep_item:
                    sep_item.setEnabled(False)
        
        if current:
            idx = self.voice_combo.findText(current)
            if idx >= 0:
                self.voice_combo.setCurrentIndex(idx)
            elif "Edge-TTS" not in engine_name:
                sohee_idx = self.voice_combo.findText("소희 (차분한 여성)")
                self.voice_combo.setCurrentIndex(sohee_idx if sohee_idx >= 0 else 0)
            else:
                self.voice_combo.setCurrentIndex(0)
        elif "Edge-TTS" not in engine_name:
            sohee_idx = self.voice_combo.findText("소희 (차분한 여성)")
            self.voice_combo.setCurrentIndex(sohee_idx if sohee_idx >= 0 else 0)
        else:
            self.voice_combo.setCurrentIndex(0)
        self.voice_combo.blockSignals(False)
        self.update_voice_desc(self.voice_combo.currentText())

    def update_voice_desc(self, voice_name: str):
        """선택된 화자 및 모델에 대한 상세 설명 및 팁을 실시간 표시"""
        vn = (voice_name or "").lower()
        if "현수" in vn:
            desc = "💡 [현수 - 다국어 특화] 한국어+영어 혼용 문장에 가장 추천! 태그 없이도 영어를 유창한 원어민 발음으로 읽어줍니다."
            color = "#27ae60"
        elif "선히" in vn:
            desc = "💡 [선히 - 한국어 여성] 맑고 친절한 표준 아나운서 톤. 체육관 일반 공지, 준비운동 및 수련 안내에 가장 적합합니다."
            color = "#3498db"
        elif "인준" in vn:
            desc = "💡 [인준 - 한국어 남성] 또렷하고 신뢰감 있는 표준 남성 톤. 절도 있는 구령 및 공식 수련 방송에 추천합니다."
            color = "#3498db"
        elif "jenny" in vn or "guy" in vn:
            desc = "💡 [미국 영어 원어민] 100% 미국 본토 발음의 영문 전용 나레이션 보이스입니다."
            color = "#9b59b6"
        elif "소희" in vn:
            desc = "💡 [소희 - Qwen3 로컬 AI] 내 컴퓨터 자체 AI 모델. 인터넷 없이 동작하는 차분한 여성 보이스입니다."
            color = "#e67e22"
        elif "라이언" in vn:
            desc = "💡 [라이언 - Qwen3 로컬 AI] 내 컴퓨터 자체 AI 모델. 묵직하고 중후한 남성 보이스입니다."
            color = "#e67e22"
        elif "user" in vn or "내 목소리" in vn:
            desc = "💡 [내 목소리 복제] 1번 탭 우측 [🎤 등록] 버튼으로 등록하신 관장님의 실제 목소리 톤을 복제하여 송출합니다."
            color = "#e74c3c"
        elif "nanami" in vn:
            desc = "💡 [Nanami - 일본어] 자연스러운 일본어 원어민 음성입니다."
            color = "#1abc9c"
        elif "xiaoxiao" in vn:
            desc = "💡 [Xiaoxiao - 중국어] 자연스러운 중국어(보통화) 원어민 음성입니다."
            color = "#1abc9c"
        else:
            desc = "💡 선택하신 목소리의 고음질 음성 합성 파라미터가 적용되었습니다."
            color = "#7f8c8d"

        if hasattr(self, 'voice_desc_lbl'):
            self.voice_desc_lbl.setText(desc)
            self.voice_desc_lbl.setStyleSheet(f"color: {color}; font-size: 12px; font-weight: bold; padding: 2px 4px;")

    def update_api_voice_combo_items(self):
        current = self.api_voice_combo.currentText()
        self.api_voice_combo.blockSignals(True)
        self.api_voice_combo.clear()
        
        # 1. 무료 Edge-TTS 화자 (API 키 불필요)
        self.api_voice_combo.addItems([
            "[무료] 선히 (Edge-TTS 여성, 추천)",
            "[무료] 인준 (Edge-TTS 남성, 추천)",
            "[무료] 현수 (Edge-TTS 남성)",
        ])
        
        # 2. 유료 알리바바 DashScope 화자
        self.api_voice_combo.addItems([
            "[유료 API] 아나운서 (여성) - 약 1.6원/100자",
            "[유료 API] 아나운서 (남성) - 약 1.6원/100자",
            "[유료 API] 어린이 (여성) - 약 1.6원/100자",
            "[유료 API] 어린이 (남성) - 약 1.6원/100자",
        ])
        
        if hasattr(self, 'custom_api_voices') and self.custom_api_voices:
            self.api_voice_combo.addItems(list(self.custom_api_voices.keys()))
            
        self.api_voice_combo.addItem("✨ 새 커스텀 보이스 추가")
        
        if current:
            idx = self.api_voice_combo.findText(current)
            if idx >= 0:
                self.api_voice_combo.setCurrentIndex(idx)
            else:
                self.api_voice_combo.setCurrentIndex(0)
        else:
            self.api_voice_combo.setCurrentIndex(0)
        self.api_voice_combo.blockSignals(False)

    def update_custom_voice_ui(self):
        # Clear existing layout
        for i in reversed(range(self.user_voice_layout.count())): 
            widget = self.user_voice_layout.itemAt(i).widget()
            if widget:
                widget.setParent(None)
                
        for i in range(1, 11):
            key = f"user{i}"
            name = self.custom_voice_names.get(key, f"내 목소리 {i}")
            
            lbl = QLabel(name)
            lbl.setStyleSheet("font-weight: bold;")
            
            btn_rename = QPushButton("✏️ 이름")
            btn_rename.clicked.connect(lambda _, idx=i: self.rename_custom_voice(idx))
            
            btn_record = QPushButton("🎤 등록")
            btn_record.clicked.connect(lambda _, idx=i: self._register_speaker(self.custom_voice_names.get(f"user{idx}", f"내 목소리 {idx}"), f"user{idx}.wav"))
            
            self.user_voice_layout.addWidget(lbl, i-1, 0)
            self.user_voice_layout.addWidget(btn_rename, i-1, 1)
            self.user_voice_layout.addWidget(btn_record, i-1, 2)
            
    def rename_custom_voice(self, idx):
        key = f"user{idx}"
        old_name = self.custom_voice_names.get(key, f"내 목소리 {idx}")
        new_name, ok = QInputDialog.getText(self, "이름 변경", "새로운 이름을 입력하세요:", text=old_name)
        if ok and new_name.strip():
            self.custom_voice_names[key] = new_name.strip()
            self.update_custom_voice_ui()
            self.update_voice_combo_items()
            self.auto_save_state()
            self.refresh_voice_status()
        
    def _sync_api_voice_from_main(self, voice_text: str):
        if not hasattr(self, 'api_voice_combo') or not voice_text:
            return
        vt = voice_text.lower()
        target_keyword = None
        for kw in ["인준", "선히", "현수"]:
            if kw in vt:
                target_keyword = kw
                break
        if not target_keyword:
            male_kws = ["guy", "라이언", "에이든", "딜런", "에릭", "uncle", "남자", "남성"]
            female_kws = ["jenny", "소희", "안나", "비비안", "세레나", "여자", "여성", "nanami", "xiaoxiao"]
            if any(k in vt for k in male_kws):
                target_keyword = "인준"
            elif any(k in vt for k in female_kws):
                target_keyword = "선히"
        if target_keyword:
            self.api_voice_combo.blockSignals(True)
            for idx in range(self.api_voice_combo.count()):
                txt = self.api_voice_combo.itemText(idx)
                if target_keyword in txt:
                    self.api_voice_combo.setCurrentIndex(idx)
                    break
            self.api_voice_combo.blockSignals(False)

    def _sync_main_voice_from_api(self, index: int):
        if not hasattr(self, 'voice_combo') or index < 0:
            return
        txt = self.api_voice_combo.currentText()
        target_keyword = None
        for kw in ["인준", "선히", "현수"]:
            if kw in txt:
                target_keyword = kw
                break
        if target_keyword:
            self.voice_combo.blockSignals(True)
            for idx in range(self.voice_combo.count()):
                vt = self.voice_combo.itemText(idx)
                if target_keyword in vt:
                    self.voice_combo.setCurrentIndex(idx)
                    self.update_voice_desc(vt)
                    break
            self.voice_combo.blockSignals(False)

    def connect_signals(self):
        self.engine_combo.currentTextChanged.connect(self.on_engine_changed)
        self.speed_slider.valueChanged.connect(self.on_speed_changed)
        
        self.local_stream_btn.clicked.connect(self.local_stream_audio_logic)
        self.local_save_btn.clicked.connect(self.on_save_audio)
        self.api_stream_btn.clicked.connect(self.api_stream_audio_logic)
        
        self.local_input_text.textChanged.connect(self.schedule_auto_save)
        self.api_input_text.textChanged.connect(self.schedule_auto_save)
        
        self.engine_combo.currentTextChanged.connect(lambda _: self.schedule_auto_save())
        self.voice_combo.currentTextChanged.connect(self.update_voice_desc)
        self.voice_combo.currentTextChanged.connect(self._sync_api_voice_from_main)
        self.api_voice_combo.currentIndexChanged.connect(self._sync_main_voice_from_api)
        self.voice_combo.currentTextChanged.connect(lambda _: self.schedule_auto_save())
        self.speed_slider.valueChanged.connect(lambda _: self.schedule_auto_save())

    # --- 램 메모리 확인 (크로스 플랫폼) ---
    def check_system_ram(self):
        try:
            # Mac / Linux
            if platform.system() == "Darwin":
                output = subprocess.check_output(['sysctl', '-n', 'hw.memsize'])
                ram_gb = int(output.strip()) / (1024**3)
                return ram_gb
            elif platform.system() == "Windows":
                import psutil
                return psutil.virtual_memory().total / (1024**3)
        except Exception as e:
            return 16 # 확인 불가시 안전한 16GB로 간주
        return 16
        
    def _set_ui_locked(self, locked):
        self.local_stream_btn.setDisabled(locked)
        self.local_save_btn.setDisabled(locked)
        self.api_stream_btn.setDisabled(locked)
        
        # 동적으로 생성된 버튼들 잠금 처리
        from PyQt6.QtWidgets import QPushButton
        for i in range(self.user_voice_layout.count()):
            widget = self.user_voice_layout.itemAt(i).widget()
            if isinstance(widget, QPushButton):
                widget.setDisabled(locked)
        
    def on_engine_changed(self, engine_name, restore_voice=None, is_startup=False):
        ok_avail, reason = TTSEngine.check_engine_availability(engine_name)
        if not ok_avail:
            if not is_startup:
                QMessageBox.information(
                    self,
                    "고성능 업그레이드 전용 엔진 안내",
                    f"{engine_name} 엔진은 향후 고성능 PC 업그레이드 시 사용하는 로컬 AI 모델입니다.\n\n"
                    f"{reason}\n\n"
                    "자동으로 [Edge-TTS (초고음질 온라인)] 엔진으로 전환합니다.",
                )
            self.engine_combo.blockSignals(True)
            self.engine_combo.setCurrentText("Edge-TTS (초고음질 온라인)")
            self.engine_combo.blockSignals(False)
            engine_name = "Edge-TTS (초고음질 온라인)"
            restore_voice = None

        # 1.7B 선택시 RAM 체크
        if "1.7B" in engine_name:
            ram_gb = self.check_system_ram()
            if ram_gb <= 8.5: # 8GB 램 경고
                QMessageBox.warning(
                    self, "메모리 부족 경고", 
                    f"현재 시스템의 RAM이 {ram_gb:.1f}GB로 파악됩니다.\n"
                    "Qwen3-TTS 1.7B 모델은 8GB 램 환경에서 메모리 부족(OOM)으로 앱이 종료될 위험이 있습니다.\n"
                    "안정적인 사용을 위해 0.6B 모델을 강력히 권장합니다!"
                )
                
        # TTS 엔진 프록시 변경
        self.tts_engine.switch_engine(engine_name)
        self.update_voice_combo_items(target_voice=restore_voice)
        self.refresh_voice_status()
        
        if "Edge-TTS" in engine_name:
            self.dl_status.setText("Edge-TTS는 별도 다운로드 없이 즉시 고품질 음성을 합성합니다.")
            self.dl_status.setStyleSheet("color: #27ae60; font-weight: bold;")
            self.dl_progress.hide()
            self._set_ui_locked(False)
            return

        # 모델 설치가 필요한 Qwen 엔진의 경우
        if "Qwen3" in engine_name:
            repo_id = "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice" if "0.6B" in engine_name else "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"
            
            # 1. 이미 로컬 캐시에 설치되어 있는지 즉시 확인 (0.001초 Fast Path)
            installer_helper = ModelInstallerThread(repo_id=repo_id)
            cached_path = installer_helper._check_local_cache()
            if cached_path:
                self.dl_status.setText(f"{engine_name} 모델이 준비되었습니다. (합성 시 자동 실행)")
                self.dl_status.setStyleSheet("color: #27ae60; font-weight: bold;")
                self.dl_progress.hide()
                self._set_ui_locked(False)
                return

            if self.installer_thread is not None and self.installer_thread.isRunning():
                self.dl_status.setText("이전 모델 다운로드가 진행 중입니다. 완료 후 다시 시도해 주세요.")
                return

            # 2. 로컬 캐시가 없는 경우에만 백그라운드 다운로드 진행
            self.dl_status.setText(f"{engine_name} 모델 가중치를 확인 및 다운로드 중입니다...")
            self.dl_status.setStyleSheet("color: blue;")
            self.dl_progress.show()
            self.dl_progress.setValue(0)
            
            # 다운로드 중 UI 잠금
            self._set_ui_locked(True)
            self.installer_thread = ModelInstallerThread(repo_id=repo_id)
            self.installer_thread.progress.connect(self.dl_progress.setValue)
            self.installer_thread.log.connect(lambda msg: self.dl_status.setText(msg))
            self.installer_thread.finished_signal.connect(self.on_model_download_finished)
            self.installer_thread.start()
        else:
            self.dl_status.setText("Coqui 엔진은 백그라운드에서 로컬 모델을 사용합니다.")
            self.dl_status.setStyleSheet("color: green;")
            self.dl_progress.hide()
            self._set_ui_locked(False)

    def on_model_download_finished(self, success, msg):
        self._set_ui_locked(False)
        self.dl_progress.hide()
        if success:
            self.dl_status.setText(f"준비 완료! (합성 시 자동 로드)")
            self.dl_status.setStyleSheet("color: #27ae60; font-weight: bold;")
            # 메인 UI 스레드 블로킹 방지: load_model()은 GenerateAudioThread(백그라운드)에서 안전하게 자동 호출됨
        else:
            self.dl_status.setText(f"설치 실패: {msg}")
            self.dl_status.setStyleSheet("color: red;")
            
    def set_speed_preset(self, value):
        self.speed_slider.setValue(value)
        self.on_speed_changed(value)
        self.auto_save_state()

    def on_speed_changed(self, value):
        speed_val = round(value / 10.0, 1)
        if speed_val == 1.0:
            self.speed_label.setText("속도: 1.0x (표준)")
            self.speed_label.setStyleSheet("font-weight: bold; color: #16a34a; font-size: 13px;")
        elif speed_val < 1.0:
            self.speed_label.setText(f"속도: {speed_val}x (느림)")
            self.speed_label.setStyleSheet("font-weight: normal; color: #2563eb; font-size: 13px;")
        else:
            self.speed_label.setText(f"속도: {speed_val}x (빠름)")
            self.speed_label.setStyleSheet("font-weight: normal; color: #d97706; font-size: 13px;")
        
    def setup_api_key(self):
        from PyQt6.QtWidgets import QInputDialog, QMessageBox
        key, ok = QInputDialog.getText(self, "API Key 입력", "DashScope API Key를 입력하세요:\n(발급받은 알리바바 클라우드 키)", text=self.api_key if self.api_key else "")
        if ok and key.strip():
            self.api_key = key.strip()
            self.save_settings()
            QMessageBox.information(self, "성공", "API Key가 저장되었습니다.")

    def load_settings(self):
        import json
        self.custom_api_voices = {}
        if os.path.exists(self.settings_file):
            try:
                with open(self.settings_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.api_key = data.get("api_key", None)
                    self.custom_api_voices = data.get("custom_api_voices", {})
                    # 마이그레이션: 기존 단일 커스텀 보이스가 있으면 추가
                    if "custom_api_voice_id" in data and data["custom_api_voice_id"] and not self.custom_api_voices:
                        self.custom_api_voices["기존 커스텀 보이스"] = data["custom_api_voice_id"]
            except Exception:
                pass

    def save_settings(self):
        import json
        data = {"api_key": getattr(self, 'api_key', None), "custom_api_voices": getattr(self, 'custom_api_voices', {})}
        with open(self.settings_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)
            
    def on_api_voice_changed(self):
        current_text = self.api_voice_combo.currentText()
        if current_text == "✨ 새 커스텀 보이스 추가":
            from PyQt6.QtWidgets import QInputDialog, QMessageBox
            
            name, ok = QInputDialog.getText(self, "커스텀 보이스 이름", "어떤 목소리인지 이름을 입력하세요:\n(예: 운동목소리, 부드러운 목소리 등)")
            if not ok or not name.strip():
                self.update_api_voice_combo_items()
                self.api_voice_combo.setCurrentIndex(0)
                return
            name = name.strip()
            
            key, ok = QInputDialog.getText(self, "Custom Voice ID 입력", "알리바바 콘솔에서 발급받은\nVoice ID를 입력하세요:\n(예: cosyvoice-xxx)")
            if ok and key.strip():
                if not hasattr(self, 'custom_api_voices'):
                    self.custom_api_voices = {}
                self.custom_api_voices[name] = key.strip()
                self.save_settings()
                QMessageBox.information(self, "성공", f"'{name}' 커스텀 보이스가 추가되었습니다!")
                self.update_api_voice_combo_items()
                self.api_voice_combo.setCurrentText(name)
            else:
                self.update_api_voice_combo_items()
                self.api_voice_combo.setCurrentIndex(0)

    def local_stream_audio_logic(self):
        text = compose_hangul_jamo(self.local_input_text.toPlainText().strip())
        if not text:
            return
            
        speed_val = self.speed_slider.value() / 10.0
        engine_name = self.engine_combo.currentText()
        self.tts_engine.switch_engine(engine_name)
        self.tts_engine.set_voice(self.voice_combo.currentText())
        self.tts_engine.use_api = False
        self.tts_engine.api_key = self.api_key

        self.local_stream_btn.setDisabled(True)
        self.local_save_btn.setDisabled(True)
        self.dl_status.setText("로컬 렌더링 중...")
        QApplication.processEvents()
        
        self.stream_thread = GenerateAudioThread(self.tts_engine, text, speed_val)
        self.stream_thread.finished_signal.connect(self._on_local_stream_finished)
        self.stream_thread.finished.connect(self.stream_thread.deleteLater)
        self.stream_thread.start()

    def _on_local_stream_finished(self, file_path):
        self.local_stream_btn.setDisabled(False)
        self.local_save_btn.setDisabled(False)
        if file_path:
            self.temp_playback_file = file_path
            self.dl_status.setText("✅ 로컬 렌더링 완료! 재생 중...")
            self.local_stream_btn.setText("✅ 로컬 렌더링 완료 (다시 렌더링)")
            self.btn_play.setDisabled(False)
            self.btn_pause.setDisabled(False)
            self.btn_stop.setDisabled(False)
            self.playback_state = "STOPPED"
            self.play_temp_audio()
            QApplication.processEvents()
            
            # 방금 렌더링한 내용 저장 로직용 (텍스트, 속도, 화자 일치 여부 판별)
            self.last_rendered_text = compose_hangul_jamo(self.local_input_text.toPlainText().strip())
            self.last_rendered_speed = self.speed_slider.value() / 10.0
            self.last_rendered_voice = self.voice_combo.currentText()
        else:
            self.local_stream_btn.setText("⚙️ 로컬 렌더링 및 재생 (Enter)")
            err_msg = getattr(self.tts_engine, 'last_error', '') or "오류: 렌더링 실패."
            self.dl_status.setText(f"❌ {err_msg}")

    def api_stream_audio_logic(self):
        try:
            text = compose_hangul_jamo(self.api_input_text.toPlainText().strip())
            if not text:
                return

            current_api_text = self.api_voice_combo.currentText()
            speed_val = self.speed_slider.value() / 10.0

            # [무료 모드] Edge-TTS 화자인 경우 API 키 없이 즉시 무료 말하기
            if "[무료]" in current_api_text or "Edge-TTS" in current_api_text:
                self.tts_engine.switch_engine("Edge-TTS (초고음질 온라인)")
                # 우측 API 콤보박스 선택을 기준으로 하되, 상단 voice_combo가 남성/여성으로 일치하는 경우 우선 반영
                target_v = current_api_text
                main_v = self.voice_combo.currentText()
                if "인준" in current_api_text or "현수" in current_api_text or "선히" in current_api_text:
                    target_v = current_api_text
                for kw in ["인준", "현수", "선히"]:
                    if kw in main_v and kw in current_api_text:
                        target_v = kw
                        break
                self.tts_engine.set_voice(target_v)
                self.tts_engine.use_api = False
                voice_label = "인준" if "인준" in target_v else ("현수" if "현수" in target_v else "선히")
                self.dl_status.setText(f"⚡ [Edge-TTS] 실시간 음성 생성 중... (화자: {voice_label})")
            else:
                # [유료 모드] 알리바바 DashScope API
                if not TTSEngine.is_dashscope_available():
                    QMessageBox.information(
                        self,
                        "유료 API 모듈 미포함 안내",
                        "유료 DashScope API 모듈이 현재 버전에 포함되어 있지 않습니다.\n"
                        "무료 무제한 화자([무료] 선히/인준/현수)를 선택해 주세요."
                    )
                    return

                if not self.api_key:
                    QMessageBox.warning(self, "API Key 필요", "유료 음성을 사용하려면 DashScope API Key를 먼저 설정해주세요.\n무료 사용을 원하시면 '[무료]' 화자를 선택해 주세요.")
                    self.setup_api_key()
                    if not self.api_key:
                        return

                self.tts_engine.switch_engine("Qwen3-TTS (0.6B)")
                self.tts_engine.use_api = True
                self.tts_engine.api_key = self.api_key
                if hasattr(self, 'custom_api_voices') and current_api_text in self.custom_api_voices:
                    self.tts_engine.api_voice_selection = "커스텀 보이스"
                    self.tts_engine.custom_api_voice_id = self.custom_api_voices[current_api_text]
                else:
                    self.tts_engine.api_voice_selection = current_api_text
                    self.tts_engine.custom_api_voice_id = None
                self.dl_status.setText("⚡ [유료 API] 실시간 생성 중...")

            self.api_stream_btn.setDisabled(True)
            self.api_stop_btn.setDisabled(False)
            QApplication.processEvents()
            
            self.stream_thread = GenerateAudioThread(self.tts_engine, text, speed_val)
            self.stream_thread.finished_signal.connect(self._on_api_stream_finished)
            self.stream_thread.finished.connect(self.stream_thread.deleteLater)
            self.stream_thread.start()
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.api_stream_btn.setDisabled(False)
            self.api_stop_btn.setDisabled(True)
            self.dl_status.setText(f"❌ 음성 생성 오류: {e}")
            QMessageBox.critical(self, "음성 생성 오류", f"음성 생성 중 오류가 발생했습니다:\n{str(e)}")

    def _on_api_stream_finished(self, file_path):
        self.api_stream_btn.setDisabled(False)
        if file_path:
            self.temp_playback_file = file_path
            self.dl_status.setText("✅ API 재생 중! (자동 저장됨)")
            self.api_stream_btn.setText("⚡ API 완료 (다시 재생)")
            self.playback_state = "STOPPED"
            
            # API 자동 저장 (돈 낭비 방지)
            import os, shutil, datetime, re
            api_history_dir = os.path.join(os.getcwd(), "projects", "api_history")
            os.makedirs(api_history_dir, exist_ok=True)
            raw_text = self.api_input_text.toPlainText().strip()
            safe_text = re.sub(r'[\\/*?:"<>|\n]', "_", raw_text)[:20]
            timestamp = datetime.datetime.now().strftime("%y%m%d_%H%M%S")
            auto_save_path = os.path.join(api_history_dir, f"API_{timestamp}_{safe_text}.wav")
            try:
                shutil.copy(file_path, auto_save_path)
            except Exception as e:
                print(f"API 자동 저장 실패: {e}")
                
            self.play_temp_audio()
            QApplication.processEvents()
        else:
            self.api_stream_btn.setText("⚡ 즉시 말하기 (Enter)")
            err_msg = getattr(self.tts_engine, 'last_error', '') or "오류: API 생성 실패."
            self.dl_status.setText(f"❌ {err_msg}")

    def play_temp_audio(self):
        if not hasattr(self, 'temp_playback_file') or not self.temp_playback_file: return
        
        # 재생이 자연스럽게 끝난 경우 get_busy()는 False가 됩니다.
        if getattr(self, 'playback_state', 'STOPPED') == "STOPPED" or not pygame.mixer.music.get_busy():
            try:
                # pydub대신 pygame.mixer.music을 활용해 재생/정지/일시정지 완벽 지원
                pygame.mixer.music.load(self.temp_playback_file)
                pygame.mixer.music.play()
                self.playback_state = "PLAYING"
            except Exception as e:
                print("재생 오류:", e)
        elif getattr(self, 'playback_state', 'STOPPED') == "PAUSED":
            pygame.mixer.music.unpause()
            self.playback_state = "PLAYING"
            
    def pause_temp_audio(self):
        if pygame.mixer.music.get_busy():
            pygame.mixer.music.pause()
            self.playback_state = "PAUSED"
        
    def stop_temp_audio(self):
        pygame.mixer.music.stop()
        if hasattr(pygame.mixer.music, "unload"):
            try:
                pygame.mixer.music.unload()
            except Exception:
                pass
        self.playback_state = "STOPPED"

    def on_save_audio(self):
        text = compose_hangul_jamo(self.local_input_text.toPlainText().strip())
        if not text:
            QMessageBox.warning(self, "경고", "텍스트를 입력해주세요.")
            return
            
        speed_val = self.speed_slider.value() / 10.0
        current_voice = self.voice_combo.currentText()
        
        default_path = os.path.join(self.last_dir, "qwen_output.wav") if self.last_dir else "qwen_output.wav"
        save_path, _ = QFileDialog.getSaveFileName(self, "오디오 저장", default_path, "WAV Files (*.wav)")
        
        if not save_path:
            return
            
        if not os.path.splitext(save_path)[1]:
            save_path += ".wav"
            
        self.last_dir = os.path.dirname(save_path)
        self.auto_save_state()
        
        # [핵심] 사용자가 텍스트나 설정을 바꾸지 않고 방금 미리듣기한 것을 그대로 저장하려는 경우
        if (self.temp_playback_file and os.path.exists(self.temp_playback_file) and
            hasattr(self, 'last_rendered_text') and text == getattr(self, 'last_rendered_text', '') and
            speed_val == getattr(self, 'last_rendered_speed', 1.0) and
            current_voice == getattr(self, 'last_rendered_voice', '')):
            import shutil
            shutil.copy(self.temp_playback_file, save_path)
            QMessageBox.information(self, "성공", f"방금 미리듣기 하신 완벽한 오디오를 즉시 저장했습니다!\n{save_path}")
            return

        # 새로 렌더링이 필요한 경우
        self.tts_engine.set_voice(current_voice)
        self.tts_engine.use_api = False
        self.tts_engine.api_key = self.api_key
        self.tts_engine.load_model()
        
        self.dl_status.setText("오디오 렌더링 중... (최대 수십 초 소요)")
        QApplication.processEvents()
        
        audio = self.tts_engine.generate_audio(text, speed=speed_val)
        if audio:
            audio.export(save_path, format="wav")
            QMessageBox.information(self, "성공", f"오디오가 성공적으로 렌더링 및 저장되었습니다.\n{save_path}")
            self.dl_status.setText("저장 완료.")
        else:
            QMessageBox.warning(self, "오류", "오디오 생성에 실패했습니다.")

    # --- 기존 3번 탭 목소리 관리 로직 ---
    def refresh_voice_status(self):
        engine_raw = self.engine_combo.currentText()
        if "Edge-TTS" in engine_raw:
            self.voice_status_lbl.setText("상태: 초고음질 온라인 클라우드 엔진 (별도 음성 등록 없이 즉시 사용 가능)")
            self.voice_status_lbl.setStyleSheet("color: #27ae60; font-weight: bold;")
            return

        status_text = []
        engine_name = "Qwen3" if "Qwen3" in engine_raw else "Coqui"
        
        for i in range(1, 11):
            if os.path.exists(os.path.join("voice_samples", engine_name, f"user{i}.wav")):
                name = self.custom_voice_names.get(f"user{i}", f"내 목소리 {i}")
                status_text.append(f"✅ {name} ({engine_name})")
            
        if status_text:
            self.voice_status_lbl.setText("현재 선택된 엔진에 등록됨:\n" + "\n".join(status_text))
            self.voice_status_lbl.setStyleSheet("color: green;")
        else:
            self.voice_status_lbl.setText("상태: 현재 로컬 엔진에 등록된 목소리가 없습니다.\n즉시 생성을 원하시면 'Edge-TTS' 엔진을 선택하세요.")
            self.voice_status_lbl.setStyleSheet("color: #e67e22;")
            
    def _register_speaker(self, title, dest_filename):
        file_path, _ = QFileDialog.getOpenFileName(self, f"{title} 파일 선택 (3~10초 분량)", self.last_dir, "Audio Files (*.wav *.m4a *.mp3 *.ogg)")
        if file_path:
            self.last_dir = os.path.dirname(file_path)
            self.auto_save_state()
            
            engine_name = "Qwen3" if "Qwen3" in self.engine_combo.currentText() else "Coqui"
            target_dir = os.path.join("voice_samples", engine_name)
            os.makedirs(target_dir, exist_ok=True)
            dest_path = os.path.join(target_dir, dest_filename)
            
            try:
                from pydub import AudioSegment
                import noisereduce as nr
                import soundfile as sf
                import librosa
                import tempfile
                import numpy as np
                
                # 1. librosa로 오디오 로드 (단일 채널로 변환)
                y, sr = librosa.load(file_path, sr=None, mono=True)
                
                # 2. 주변 잡음(화이트 노이즈, 에어컨 소리 등) 자동 제거
                reduced_noise = nr.reduce_noise(y=y, sr=sr, stationary=True, prop_decrease=0.85)
                
                # 3. 앞뒤의 침묵 및 미세한 숨소리 쳐내기 (Trim)
                y_trimmed, _ = librosa.effects.trim(reduced_noise, top_db=25)
                
                # 임시 파일로 저장 후 pydub으로 로드 (Windows 파일 점유 충돌 방지를 위해 close 후 사용)
                temp_wav = tempfile.NamedTemporaryFile(delete=False, suffix=".wav")
                temp_wav_path = temp_wav.name
                temp_wav.close()
                try:
                    sf.write(temp_wav_path, y_trimmed, sr)
                    audio = AudioSegment.from_file(temp_wav_path)
                finally:
                    if os.path.exists(temp_wav_path):
                        os.remove(temp_wav_path)
                
                # 4. 외계어(Hallucination) 방지: 오디오 길이가 10초(10000ms)를 초과하면 앞부분 8초만 잘라냅니다.
                if len(audio) > 10000:
                    audio = audio[:8000]
                    QMessageBox.warning(self, "오디오 길이 조정", "음성 파일이 너무 깁니다 (10초 초과).\n인공지능의 '외계어 생성' 오류를 방지하기 위해 자동으로 앞부분 8초만 잘라서 등록했습니다.\n\n가장 좋은 품질을 원하신다면 잡음 없는 5~8초 길이의 명확한 음성을 새로 등록해 주세요.")
                
                # 5. 최종 깨끗해진 오디오 저장
                audio.export(dest_path, format="wav")
            except Exception as e:
                QMessageBox.critical(self, "오류", f"오디오 파일 처리 중 오류가 발생했습니다:\n{str(e)}\n\npydub/ffmpeg 설치를 확인해주세요.")
                return
                
            QMessageBox.information(self, "성공", f"{title} 목소리가 등록되었습니다!\nQwen3 엔진이 이 파일의 특징을 캐싱(추출)하여 복제합니다.")
            self.refresh_voice_status()

    def open_web_manual(self):
        """웹 브라우저로 공식 온라인 사용 설명서(설치, Gemini API 발급, 화면 가이드) 열기"""
        from PyQt6.QtGui import QDesktopServices
        from PyQt6.QtCore import QUrl
        QDesktopServices.openUrl(QUrl("https://kwanwon.github.io/TTS-Master/"))

    def open_global_ai_settings(self):
        """상단 메뉴 및 버튼에서 AI 키·구글 드라이브 링크·공통 수련계획표 통합 설정창 열기"""
        dlg = GlobalAISettingsDialog(self)
        if dlg.exec():
            common = load_common_settings()
            common_doc = (common.get("common_info", "") or common.get("common_doc_text", "")).strip()
            if common_doc and not getattr(self, '_ai_main_doc_text', ''):
                self._ai_main_doc_text = common_doc

    def _on_ai_load_script_gdrive(self):
        """구글 드라이브 / 구글 문서 / 시트 공유 링크에서 수련계획표를 불러와 즉시 TTS 대본 생성"""
        common = load_common_settings()
        default_url = common.get("gdrive_url", "")
        url, ok = QInputDialog.getText(
            self,
            "🔗 구글 드라이브 / 문서 공유 링크 불러오기",
            "구글 문서(Docs), 스프레드시트(Sheets), 드라이브 파일 공유 링크를 붙여넣으세요:\n"
            "(※ 링크가 있는 모든 사용자에게 '뷰어' 권한이 열려 있어야 합니다)",
            QLineEdit.EchoMode.Normal,
            default_url
        )
        if not ok or not url.strip():
            return

        result_text = fetch_text_from_url(url.strip())
        if not result_text or result_text.startswith("[링크 불러오기 오류"):
            QMessageBox.warning(self, "링크 불러오기 실패", result_text or "내용을 가져올 수 없습니다.")
            return

        self._ai_main_doc_text = result_text
        if hasattr(self, 'txt_ai_script_prompt') and not self.txt_ai_script_prompt.toPlainText().strip():
            self.txt_ai_script_prompt.setPlainText("[구글 드라이브 링크] 수련계획표 기반 수업 대본")

        self._on_ai_generate_script()

    def _on_ai_load_script_file(self):
        """수련계획표나 운동 메모 파일을 불러와 즉시 TTS 대본으로 자동 생성"""
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "수련계획표 / 운동 메모 파일 불러오기",
            "",
            "문서 파일 (*.txt *.md *.docx *.csv *.json);;모든 파일 (*)"
        )
        if not file_path:
            return

        doc_text = extract_text_from_file(file_path)
        if not doc_text or doc_text.startswith("[파일 읽기 오류"):
            QMessageBox.warning(self, "파일 읽기 실패", f"파일 내용을 읽을 수 없습니다.\n{doc_text}")
            return

        self._ai_main_doc_text = doc_text
        base_name = os.path.basename(file_path)
        if hasattr(self, 'txt_ai_script_prompt') and not self.txt_ai_script_prompt.toPlainText().strip():
            self.txt_ai_script_prompt.setPlainText(f"[{base_name}] 파일 기반 수업 대본")

        self._on_ai_generate_script()

    def _open_platform_from_tab1(self, target_platform: str):
        """1번 탭에서 입력된 요구사항/첨부 문서를 가지고 해당 운동 플랫폼 마법사 창을 즉시 오픈"""
        user_prompt = compose_hangul_jamo(self.txt_ai_script_prompt.toPlainText().strip()) if hasattr(self, 'txt_ai_script_prompt') else ""
        doc_text = getattr(self, '_ai_main_doc_text', '')
        if not doc_text:
            common = load_common_settings()
            doc_text = (common.get("common_info", "") or common.get("common_doc_text", "")).strip()

        if not hasattr(self, 'audio_editor_tab') or not self.audio_editor_tab:
            return

        tab_map = {"circuit": 0, "relay": 1, "reaction": 2, "combo": 3, "round": 4}
        if target_platform in tab_map:
            self.audio_editor_tab.open_sparring_wizard(
                initial_tab=tab_map[target_platform],
                initial_prompt=user_prompt,
                initial_doc_text=doc_text
            )
        elif target_platform == "warmup":
            self.audio_editor_tab.open_warmup_wizard(
                initial_prompt=user_prompt,
                initial_doc_text=doc_text
            )
        elif target_platform == "shuttle":
            self.audio_editor_tab.open_shuttle_run_wizard()
        elif target_platform == "jump_rope":
            if hasattr(self, "jump_rope_tab") and self.jump_rope_tab:
                self.tabs.setCurrentWidget(self.jump_rope_tab)
                if user_prompt or doc_text:
                    self.jump_rope_tab.receive_external_request(prompt=user_prompt, doc_text=doc_text)

    def _on_ai_generate_script(self, force_general_tts: bool = False):
        user_prompt = compose_hangul_jamo(self.txt_ai_script_prompt.toPlainText().strip()) if hasattr(self, 'txt_ai_script_prompt') else ""
        doc_text = getattr(self, '_ai_main_doc_text', '')
        if not doc_text:
            common = load_common_settings()
            doc_text = (common.get("common_info", "") or common.get("common_doc_text", "")).strip()

        selected_target = "general_tts" if force_general_tts else (
            self.combo_ai_target_platform.currentData() if hasattr(self, 'combo_ai_target_platform') else "auto"
        )

        # 사용자가 특정 플랫폼 창을 선택했으면 입력값이 없어도 즉시 해당 플랫폼 창 오픈 가능
        if not user_prompt and not doc_text:
            if selected_target in ("circuit", "relay", "reaction", "combo", "round", "warmup", "shuttle", "jump_rope"):
                self._open_platform_from_tab1(selected_target)
                return
            QMessageBox.information(
                self,
                "운동 요구사항 입력 안내",
                "원하는 수업 내용이나 운동 요구사항을 입력하거나 [🔗 구글링크] / [📂 파일]을 선택해 주세요.\n\n"
                "💡 입력 예시 (입력 후 실행하면 해당 플랫폼 창이 자동으로 열립니다!):\n"
                "• 서킷으로 팔굽혀펴기 2회, 빠른발차기 5회, 버피 2회 할거야\n"
                "• 릴레이 미트로 원투 펀치 후 돌려차기, 백스텝 받아차기\n"
                "• 발차기 전 고관절·햄스트링 집중 준비운동 스트레칭"
            )
            if hasattr(self, 'txt_ai_script_prompt'):
                self.txt_ai_script_prompt.setFocus()
            return

        # 대상 플랫폼 결정 (자동 감지 또는 수동 선택)
        target_platform = selected_target
        if target_platform == "auto":
            target_platform = AIGenerator.detect_target_platform(f"{user_prompt} {doc_text[:300]}")

        # 플랫폼 마법사 대상이면 즉시 해당 마법사 창을 열면서 요구사항 전달!
        if target_platform in ("circuit", "relay", "reaction", "combo", "round", "warmup", "shuttle", "jump_rope"):
            self._open_platform_from_tab1(target_platform)
            return

        # 현재 창(일반 TTS 대본 편집창)에 바로 대본 생성
        if hasattr(self, 'btn_ai_script_gen'):
            self.btn_ai_script_gen.setEnabled(False)
            self.btn_ai_script_gen.setText("⏳ 생성 중...")
        if hasattr(self, 'btn_ai_script_direct'):
            self.btn_ai_script_direct.setEnabled(False)
        if hasattr(self, 'btn_ai_script_refine'):
            self.btn_ai_script_refine.setEnabled(False)

        self._ai_script_worker = AIScriptWorker(prompt=user_prompt, doc_text=doc_text, parent=self)
        self._ai_script_worker.finished_ok.connect(self._on_ai_script_finished)
        self._ai_script_worker.failed.connect(self._on_ai_script_failed)
        self._ai_script_worker.finished.connect(self._ai_script_worker.deleteLater)
        self._ai_script_worker.start()

    def _on_ai_refine_script(self):
        """사용자가 한국어로 수정한 대본 내용을 바탕으로 현장 영어 구령과 설명을 다시 맞춰줌"""
        existing_draft = compose_hangul_jamo(self.local_input_text.toPlainText().strip()) if hasattr(self, 'local_input_text') else ""
        if not existing_draft:
            QMessageBox.information(
                self,
                "수정할 대본 없음",
                "아래 대본 편집창에 먼저 대본을 입력하거나 생성한 뒤 한글 내용을 수정해 주세요."
            )
            return

        user_prompt = compose_hangul_jamo(self.txt_ai_script_prompt.toPlainText().strip()) if hasattr(self, 'txt_ai_script_prompt') else ""
        doc_text = getattr(self, '_ai_main_doc_text', '')

        if hasattr(self, 'btn_ai_script_refine'):
            self.btn_ai_script_refine.setEnabled(False)
            self.btn_ai_script_refine.setText("⏳ 다시 생성 중...")
        if hasattr(self, 'btn_ai_script_gen'):
            self.btn_ai_script_gen.setEnabled(False)
        if hasattr(self, 'btn_ai_script_direct'):
            self.btn_ai_script_direct.setEnabled(False)

        self._ai_script_worker = AIScriptWorker(
            prompt=user_prompt,
            doc_text=doc_text,
            existing_draft=existing_draft,
            parent=self
        )
        self._ai_script_worker.finished_ok.connect(self._on_ai_script_finished)
        self._ai_script_worker.failed.connect(self._on_ai_script_failed)
        self._ai_script_worker.finished.connect(self._ai_script_worker.deleteLater)
        self._ai_script_worker.start()

    def _on_ai_script_finished(self, script_text: str):
        if hasattr(self, 'btn_ai_script_gen'):
            self.btn_ai_script_gen.setEnabled(True)
            self.btn_ai_script_gen.setText("🚀 플랫폼 창 열기 & 템플릿 생성")
        if hasattr(self, 'btn_ai_script_direct'):
            self.btn_ai_script_direct.setEnabled(True)
        if hasattr(self, 'btn_ai_script_refine'):
            self.btn_ai_script_refine.setEnabled(True)
            self.btn_ai_script_refine.setText("🔄 수정한 한글로 다시 생성")
        if hasattr(self, 'local_input_text'):
            self.local_input_text.setPlainText(script_text.strip())

    def _on_ai_script_failed(self, err_msg: str):
        if hasattr(self, 'btn_ai_script_gen'):
            self.btn_ai_script_gen.setEnabled(True)
            self.btn_ai_script_gen.setText("🚀 플랫폼 창 열기 & 템플릿 생성")
        if hasattr(self, 'btn_ai_script_direct'):
            self.btn_ai_script_direct.setEnabled(True)
        if hasattr(self, 'btn_ai_script_refine'):
            self.btn_ai_script_refine.setEnabled(True)
            self.btn_ai_script_refine.setText("🔄 수정한 한글로 다시 생성")
        QMessageBox.warning(self, "AI 대본 생성 오류", f"대본 생성 중 오류가 발생했습니다:\n{err_msg}")

    def manual_check_update(self):
        from utils.auto_updater import AutoUpdater
        if not hasattr(self, 'updater') or self.updater is None:
            self.updater = AutoUpdater(parent_widget=self)
        self.updater.check_for_updates_async(show_no_update_dialog=True)
        
    def show_about_dialog(self):
        from utils.auto_updater import AutoUpdater
        v = AutoUpdater().current_version
        QMessageBox.information(
            self,
            "프로그램 정보",
            f"🎙️ AI 마스터 (TTS 컨트롤러)\n\n"
            f"• 현재 버전: v{v}\n"
            f"• 개발 및 관리: 라이온 체육관 솔루션\n"
            f"• 최신 배포: GitHub Releases 연동\n"
        )

    def closeEvent(self, event):
        """윈도우/맥 닫기(X) 시 상태 저장, 락 정리 및 pygame 오디오 엔진 완전 정리"""
        try:
            if hasattr(self, "_autosave_timer") and self._autosave_timer.isActive():
                self._autosave_timer.stop()
            self.auto_save_state()
        except Exception:
            pass
        try:
            import tempfile
            lock_file = os.path.join(tempfile.gettempdir(), "aimaster_tts_running.lock")
            if os.path.exists(lock_file):
                os.remove(lock_file)
        except Exception:
            pass
        try:
            if hasattr(self, "scheduler_tab") and self.scheduler_tab:
                for s in list(self.scheduler_tab.play_threads.keys()):
                    self.scheduler_tab.on_stop(s)
        except Exception:
            pass
        try:
            if hasattr(self, "jump_rope_tab") and self.jump_rope_tab:
                self.jump_rope_tab.stop_preview()
        except Exception:
            pass
        try:
            import pygame
            if pygame.mixer.get_init():
                pygame.mixer.music.stop()
                if hasattr(pygame.mixer.music, "unload"):
                    pygame.mixer.music.unload()
                pygame.mixer.stop()
                pygame.mixer.quit()
        except Exception:
            pass
        event.accept()
        QApplication.quit()
        import os as _os
        _os._exit(0)

if __name__ == "__main__":
    app = QApplication(sys.argv)
    
    # --- 야간 모드 글씨 가려짐 방지 및 폰트 크기 확대 ---
    app.setStyle("Fusion")
    app.setStyleSheet("""
        * { font-size: 14px; }
        QWidget { background-color: #2b2b2b; color: #e0e0e0; }
        QLineEdit, QTextEdit, QComboBox, QListWidget, QProgressBar { background-color: #1e1e1e; color: #ffffff; border: 1px solid #555; }
        QPushButton { background-color: #404040; color: #ffffff; border: 1px solid #555; border-radius: 4px; padding: 5px; }
        QPushButton:hover { background-color: #505050; }
        QTabBar::tab { background: #3a3a3a; padding: 8px 20px; }
        QTabBar::tab:selected { background: #555555; color: #ffffff; font-weight: bold; }
        QGroupBox { border: 1px solid #555; margin-top: 1ex; }
        QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; padding: 0 3px; }
    """)
    
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
