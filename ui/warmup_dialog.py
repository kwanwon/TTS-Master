"""
Warmup, Stretching & Mobility Dialog (준비운동·스트레칭·요가 음원 마법사)
Author: Gemini & Antigravity
Provides an intuitive UI for dojo masters and fitness trainers:
- 5 Pre-built routines (Standard full, Quick express, Warmup & Agility, Flexibility, Yoga/Pilates)
- Korean & Easy Kids English dual-language selection
- Detailed coach instruction vs Fast cue-only mode toggle
- Rich tooltips (말풍선 도움말) on all controls for extreme ease of use
- Movement checklist editor (Add, Remove, Reorder, Edit cue texts)
- Tempo BPM slider (60~110 BPM)
- Auto-ducking BGM mixing & Direct timeline loading / WAV export
"""

import os
import sys
import re
import uuid
import subprocess
import shutil
import io
import math
import copy
import json
import asyncio
from typing import Optional, Dict, Any, List
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QRadioButton,
    QButtonGroup, QSpinBox, QSlider, QCheckBox, QFileDialog, QMessageBox, QComboBox,
    QProgressBar, QGroupBox, QScrollArea, QWidget, QLineEdit, QTextEdit, QTableWidget,
    QTableWidgetItem, QHeaderView, QAbstractItemView, QApplication, QInputDialog
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QTimer

import edge_tts
import utils.edge_tts_patch  # Microsoft Edge-TTS 2026 엔드포인트 패치
from pydub import AudioSegment
from pydub.effects import normalize

from core.warmup_engine import (
    WarmupEngine, ROUTINE_PRESETS, MASTER_MOVEMENTS, START_CUES, END_CUES
)
from core.shuttle_run_engine import ShuttleRunEngine
from core.ai_generator import AIGenerator, extract_text_from_file, fetch_text_from_url, load_common_settings
from ui.ai_settings_dialog import GlobalAISettingsDialog
from utils.effects_generator import ensure_default_effects
from utils.hangul_composer import bind_hangul_composer, compose_hangul_jamo


def vol_pct_to_db(pct: int) -> float:
    """선형 퍼센트(%) 볼륨을 데시벨(dB)로 변환"""
    if pct <= 0:
        return -60.0
    return round(20.0 * math.log10(pct / 100.0), 2)


def trim_audio_silence(seg: AudioSegment, threshold: float = -52.0) -> AudioSegment:
    """
    TTS 음성의 앞쪽 무음은 깔끔히 자르되 초성이 잘리지 않도록 180ms 안전 버퍼를 확보하고,
    뒤쪽은 말끝 여운이 툭 끊기지 않도록 800ms 안전 여백을 넉넉히 보장합니다.
    """
    try:
        from pydub.silence import detect_leading_silence
        lead = detect_leading_silence(seg, silence_threshold=threshold)
        trail = detect_leading_silence(seg.reverse(), silence_threshold=threshold)
        safe_lead = max(0, lead - 180)
        safe_trail = max(0, trail - 800)
        end_idx = max(safe_lead + 80, len(seg) - safe_trail)
        trimmed = seg[safe_lead:end_idx]
        return trimmed if len(trimmed) >= 80 else seg
    except Exception:
        return seg


class WarmupSynthThread(QThread):
    """
    백그라운드 음성 합성 & 오디오 믹싱 쓰레드
    - 동작 안내 멘트 및 8박자/카운트다운 고속 캐시 합성
    - BGM 오토 더킹(Auto-Ducking) 및 신호음 믹싱
    """
    progress = pyqtSignal(int, str)
    finished = pyqtSignal(bool, str, dict)

    def __init__(self, params: Dict[str, Any], bgm_paths: List[str], tts_engine=None):
        super().__init__()
        self.params = params
        self.bgm_paths = bgm_paths
        self.tts_engine = tts_engine

    def run(self):
        try:
            if sys.platform == "win32":
                try:
                    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
                except Exception:
                    pass

            self.progress.emit(5, "준비운동 타임테이블 계산 및 신호음 점검 중...")
            ensure_default_effects()

            # 1. 타임라인 이벤트 계산
            schedule_data = WarmupEngine.build_timeline_events(self.params)
            events = schedule_data.get("events", [])
            duck_segments = schedule_data.get("duck_segments", [])
            total_duration_sec = schedule_data.get("total_duration_sec", 0.0)
            total_duration_ms = int(total_duration_sec * 1000)

            # 2. 음성 합성 설정 (한국어 및 영어)
            lang = self.params.get("language", "kr")
            speaker = self.params.get("voice_speaker", "선히(여성)")
            
            if lang in ("kr", "mix_kids", "dual_step"):
                voice_id = "ko-KR-SunHiNeural"
                if "인준" in speaker:
                    voice_id = "ko-KR-InJoonNeural"
                elif "현수" in speaker:
                    voice_id = "ko-KR-HyunsuMultilingualNeural"
            else:
                is_female = "선히" in speaker or "여성" in speaker or "Jenny" in speaker
                voice_id = "en-US-JennyNeural" if is_female else "en-US-GuyNeural"

            os.makedirs(os.path.join("projects", "temp_tts"), exist_ok=True)
            voice_cache: Dict[str, str] = {}

            voice_events = [ev for ev in events if ev["type"] in ("voice", "count")]
            total_voice_count = len(voice_events)

            self.progress.emit(10, f"음성 멘트 및 구령 합성 시작 (총 {total_voice_count}개 구간)...")

            async def _synth_voice_text(text: str, path: str, voice: str) -> None:
                tmp_mp3 = path.replace(".wav", "_raw.mp3")
                try:
                    comm = edge_tts.Communicate(text, voice, rate="+5%")
                    await comm.save(tmp_mp3)
                    if os.path.exists(tmp_mp3) and os.path.getsize(tmp_mp3) > 100:
                        seg = AudioSegment.from_file(tmp_mp3)
                        trimmed = trim_audio_silence(seg)
                        trimmed.export(path, format="wav")
                        if os.path.exists(tmp_mp3):
                            os.remove(tmp_mp3)
                        return
                except Exception as e_wtts:
                    print(f"[Warmup] Edge-TTS direct fail for '{text}': {e_wtts}")

                # Windows SAPI 폴백
                if sys.platform == "win32":
                    try:
                        import subprocess
                        num_ko = {'1':'일', '2':'이', '3':'삼', '4':'사', '5':'오', '6':'육', '7':'칠', '8':'팔', '9':'구', '10':'십'}
                        safe_txt = re.sub(r'(?<!\d)([1-9]|10)동작', lambda m: f"{num_ko.get(m.group(1), m.group(1))}동작", text)
                        safe_txt = safe_txt.replace("'", " ").replace('"', ' ')
                        ps_cmd = (
                            "Add-Type -AssemblyName System.Speech; "
                            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                            f"$s.SetOutputToWaveFile('{path}'); "
                            f"$s.Speak('{safe_txt}'); "
                            "$s.Dispose()"
                        )
                        subprocess.run(
                            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                            check=False, timeout=15,
                            creationflags=0x08000000 if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                        )
                    except Exception as e_sapi:
                        print(f"[Warmup] SAPI fallback fail: {e_sapi}")

            # 루프 돌며 음성 합성 (캐시 활용으로 중복 카운트 초고속 처리)
            for idx, ev in enumerate(voice_events):
                raw_text = ev["text"].strip()
                if not raw_text:
                    continue

                cache_key = f"{voice_id}_{raw_text}"
                if cache_key in voice_cache and os.path.exists(voice_cache[cache_key]):
                    ev["sound_file"] = voice_cache[cache_key]
                else:
                    safe_filename = f"warmup_{abs(hash(cache_key))}_{idx}.wav"
                    v_path = os.path.join("projects", "temp_tts", safe_filename)
                    asyncio.run(_synth_voice_text(raw_text, v_path, voice_id))
                    voice_cache[cache_key] = v_path
                    ev["sound_file"] = v_path

                # 실제 오디오 길이로 duration 갱신
                if ev.get("sound_file") and os.path.exists(ev["sound_file"]):
                    try:
                        actual_dur = len(AudioSegment.from_file(ev["sound_file"])) / 1000.0
                        ev["duration"] = round(actual_dur, 2)
                    except Exception:
                        pass

                pct = 10 + int(45 * (idx + 1) / max(1, total_voice_count))
                self.progress.emit(pct, f"사범 구령 및 안내 음성 합성 중... ({idx+1}/{total_voice_count})")

            # 3. 효과음 파일 경로 보정
            for ev in events:
                if ev["type"] in ("bell", "beep", "whistle"):
                    s_file = ev.get("sound_file", "stage_bell.wav")
                    full_p = os.path.join("effects", s_file)
                    if os.path.exists(full_p):
                        ev["sound_file"] = full_p
                        try:
                            ev["duration"] = round(len(AudioSegment.from_file(full_p)) / 1000.0, 2)
                        except Exception:
                            pass

            # 3-1. [핵심 음성 겹침 방지 엔진]
            # 실제 측정된 물리적 오디오 길이를 기반으로 타임스탬프를 순차 재배치하여 음성 겹침/뒤엉킴 0% 보장!
            trans_gap = self.params.get("trans_gap_sec", 0.5)
            events, duck_segments, total_duration_sec = WarmupEngine.cascade_realign_events(events, trans_gap_sec=trans_gap)
            total_duration_ms = int(total_duration_sec * 1000)

            self.progress.emit(60, "배경음악(BGM) 루프 및 믹싱 캔버스 준비 중...")

            # 4. 볼륨 및 더킹 파라미터 계산
            bgm_vol_pct = self.params.get("bgm_vol_pct", 60)
            voice_vol_pct = self.params.get("voice_vol_pct", 100)
            sig_vol_pct = self.params.get("signal_vol_pct", 95)
            duck_db_val = self.params.get("duck_db", -14.0)
            auto_ducking = self.params.get("auto_ducking", True)

            bgm_vol_db = vol_pct_to_db(bgm_vol_pct)
            voice_vol_db = vol_pct_to_db(voice_vol_pct)
            sig_vol_db = vol_pct_to_db(sig_vol_pct)

            # 5. 배경음악 준비
            bgm_clip_path = None
            bgm_warnings = []
            bgm_track_audio = AudioSegment.silent(duration=total_duration_ms)

            valid_bgm = [p for p in self.bgm_paths if os.path.exists(p)]
            if valid_bgm and bgm_vol_pct > 0:
                self.progress.emit(65, "배경음악 루프 생성 및 오토 더킹(Auto-Ducking) 적용 중...")
                bgm_raw = ShuttleRunEngine.build_seamless_bgm(
                    valid_bgm,
                    target_duration_ms=total_duration_ms,
                    crossfade_ms=2000
                )
                bgm_warnings = list(ShuttleRunEngine.last_bgm_errors)
                bgm_raw = bgm_raw + bgm_vol_db

                if auto_ducking and duck_segments:
                    bgm_raw = ShuttleRunEngine.apply_auto_ducking(bgm_raw, duck_segments, duck_db=duck_db_val)

                bgm_track_audio = bgm_raw[:total_duration_ms]
                bgm_clip_path = os.path.join("projects", "temp_tts", f"warmup_bgm_{uuid.uuid4().hex[:6]}.wav")
                bgm_track_audio.export(bgm_clip_path, format="wav")

            # 6. 마스터 오디오 합성 (WAV 내보내기용)
            self.progress.emit(75, "모든 트랙(음성+신호음+BGM) 통합 마스터링 중...")
            master_canvas = bgm_track_audio

            for idx, ev in enumerate(events):
                f_path = ev.get("sound_file", "")
                if not f_path or not os.path.exists(f_path):
                    continue

                try:
                    clip_seg = AudioSegment.from_file(f_path)
                    target_db = voice_vol_db if ev["type"] in ("voice", "count") else sig_vol_db
                    if target_db != 0:
                        clip_seg = clip_seg + target_db

                    ins_ms = int(ev["time"] * 1000)
                    if ins_ms + len(clip_seg) > len(master_canvas):
                        extra = (ins_ms + len(clip_seg)) - len(master_canvas)
                        master_canvas = master_canvas + AudioSegment.silent(duration=extra)

                    master_canvas = master_canvas.overlay(clip_seg, position=ins_ms)
                except Exception:
                    pass

                p = 75 + int(20 * (idx + 1) / max(1, len(events)))
                self.progress.emit(p, f"마스터 사운드 오버레이 합성 중... ({idx+1}/{len(events)})")

            master_canvas = normalize(master_canvas)
            output_master_path = os.path.join("projects", "temp_tts", f"warmup_master_{uuid.uuid4().hex[:6]}.wav")
            master_canvas.export(output_master_path, format="wav")

            # 7. 타임라인 클립 데이터 구성
            timeline_clips = []
            if bgm_clip_path and os.path.exists(bgm_clip_path):
                timeline_clips.append({
                    "text": "🎵 [배경음악] 워밍업 & 스트레칭 BGM (오토더킹 적용)",
                    "file": bgm_clip_path,
                    "time": 0.0,
                    "track": 0,
                    "duration": total_duration_sec
                })

            for ev in events:
                f_path = ev.get("sound_file", "")
                if f_path and os.path.exists(f_path):
                    timeline_clips.append({
                        "text": ev["text"],
                        "file": f_path,
                        "time": ev["time"],
                        "track": 1 if ev["type"] in ("bell", "beep", "whistle") else 2,
                        "duration": ev.get("duration", 1.0)
                    })

            self.progress.emit(100, "준비운동 오디오 생성이 완료되었습니다!")

            result_data = {
                "total_duration_sec": total_duration_sec,
                "timeline_clips": timeline_clips,
                "master_audio_path": output_master_path,
                "routine_name": self.params.get("routine_name", "준비운동"),
                "language": lang,
                "bgm_warnings": bgm_warnings,
            }

            self.finished.emit(True, "완료", result_data)

        except Exception as e:
            self.finished.emit(False, str(e), {})


class AIWarmupWorker(QThread):
    """백그라운드에서 AI 준비운동/스트레칭 즉석 템플릿 생성 및 한글 수정본 재작성 수행"""
    finished_ok = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(
        self,
        prompt: str,
        lang_mode: str,
        doc_text: str = "",
        refine_mode: bool = False,
        current_movements: Optional[List[Dict[str, Any]]] = None,
        parent=None
    ):
        super().__init__(parent)
        self.prompt = prompt
        self.lang_mode = lang_mode
        self.doc_text = doc_text
        self.refine_mode = refine_mode
        self.current_movements = current_movements or []

    def run(self):
        try:
            gen = AIGenerator()
            res = gen.generate_or_refine_warmup_routine(
                user_prompt=self.prompt,
                language_mode=self.lang_mode,
                doc_text=self.doc_text,
                refine_mode=self.refine_mode,
                current_movements=self.current_movements
            )
            self.finished_ok.emit(res)
        except Exception as e:
            self.failed.emit(str(e))


class WarmupDialog(QDialog):
    """
    준비운동 & 스트레칭 마법사 다이얼로그
    - AI 요구사항 입력 즉석 템플릿 생성 & 한글 수정 후 다시 생성 지원
    - 5대 대표 루틴 원클릭 프리셋
    - 한국어 / 쉬운 영어 구령 전환
    - 상세 코칭 vs 명칭만 빠른 구령 모드
    - 동작 목록 체크박스 및 순서 변경 테이블
    """

    def __init__(self, parent=None, tts_engine=None, initial_prompt: str = "", initial_doc_text: str = ""):
        super().__init__(parent)
        self.tts_engine = tts_engine
        self.synth_thread: Optional[WarmupSynthThread] = None
        self.generated_result: Optional[Dict[str, Any]] = None
        self._initial_prompt = (initial_prompt or "").strip()
        self._ai_loaded_doc_text = (initial_doc_text or "").strip()

        self.setWindowTitle("🧘‍♂️ 준비운동·스트레칭·요가 음원 생성 마법사")
        self.resize(980, 860)

        # 현재 편집 중인 동작 리스트 (MASTER_MOVEMENTS 복사본)
        self.current_movements: List[Dict[str, Any]] = [
            copy.deepcopy(m) for m in MASTER_MOVEMENTS
        ]
        # 기본값: standard_full
        for m in self.current_movements:
            m["enabled"] = m["id"] in ROUTINE_PRESETS["standard_full"]["movement_ids"]

        self.bgm_paths: List[str] = []

        self.init_ui()
        self.apply_preset("standard_full")

        if self._initial_prompt and hasattr(self, 'txt_ai_warmup_prompt'):
            self.txt_ai_warmup_prompt.setPlainText(self._initial_prompt)
        if self._initial_prompt or self._ai_loaded_doc_text:
            QTimer.singleShot(250, self._on_ai_generate_warmup)

    def init_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(10)

        # 1. 최상단 고정: AI 즉석 준비운동 템플릿 생성 & 한글 수정 후 다시 생성 바
        ai_top_box = QGroupBox("🤖 1단계: 준비운동·스트레칭 요구사항 입력 ➔ [✨ 즉석 템플릿 생성] & [🔄 수정한 한글로 다시 생성]")
        ai_top_box.setStyleSheet("""
            QGroupBox {
                background-color: #f0fdf4;
                border: 2px solid #16a34a;
                border-radius: 8px;
                margin-top: 8px;
                padding-top: 10px;
                font-weight: bold;
                color: #166534;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 6px;
            }
        """)
        ai_top_layout = QVBoxLayout(ai_top_box)
        ai_top_layout.setSpacing(6)

        ai_input_row = QHBoxLayout()
        self.txt_ai_warmup_prompt = QTextEdit()
        bind_hangul_composer(self.txt_ai_warmup_prompt)
        self.txt_ai_warmup_prompt.setPlaceholderText(
            "원하는 준비운동·스트레칭 구성을 편하게 타이핑하세요!\n"
            "(예: 발차기 전 고관절·햄스트링 집중 스트레칭 5가지 / 유치부 놀이형 점핑잭·목·어깨·무릎 체조)"
        )
        self.txt_ai_warmup_prompt.setMinimumHeight(52)
        self.txt_ai_warmup_prompt.setMaximumHeight(64)
        self.txt_ai_warmup_prompt.setStyleSheet(
            "background-color: #ffffff; color: #0f172a; font-weight: bold; font-size: 13px; "
            "padding: 6px; border: 2px solid #4ade80; border-radius: 6px;"
        )

        self.btn_ai_warmup_gen = QPushButton("✨ 즉석 템플릿 생성")
        self.btn_ai_warmup_gen.setStyleSheet(
            "background-color: #16a34a; color: white; font-weight: bold; font-size: 12px; padding: 10px 14px; border-radius: 6px;"
        )
        self.btn_ai_warmup_gen.clicked.connect(self._on_ai_generate_warmup)

        self.btn_ai_warmup_refine = QPushButton("🔄 표에서 수정한 한글로 영어·설명 다시 생성")
        self.btn_ai_warmup_refine.setToolTip(
            "아래 표에서 동작 명칭이나 사범 멘트를 한국어로 수정한 뒤 누르면,\n"
            "AI가 현장감 있는 쉬운 영어 구령과 설명으로 다시 맞춰줍니다."
        )
        self.btn_ai_warmup_refine.setStyleSheet(
            "background-color: #0284c7; color: white; font-weight: bold; font-size: 12px; padding: 10px 12px; border-radius: 6px;"
        )
        self.btn_ai_warmup_refine.clicked.connect(self._on_ai_refine_warmup)

        btn_gdrive = QPushButton("🔗 구글드라이브")
        btn_gdrive.setStyleSheet(
            "background-color: #0f766e; color: white; font-weight: bold; font-size: 11px; padding: 9px 10px; border-radius: 6px;"
        )
        btn_gdrive.clicked.connect(self._on_ai_load_gdrive_warmup)

        btn_file = QPushButton("📂 내 파일")
        btn_file.setStyleSheet(
            "background-color: #334155; color: white; font-weight: bold; font-size: 11px; padding: 9px 10px; border-radius: 6px;"
        )
        btn_file.clicked.connect(self._on_ai_load_file_warmup)

        btn_settings = QPushButton("⚙️ AI 설정")
        btn_settings.setStyleSheet(
            "background-color: #475569; color: white; font-weight: bold; font-size: 11px; padding: 9px 10px; border-radius: 6px;"
        )
        btn_settings.clicked.connect(self._on_open_ai_settings_warmup)

        ai_input_row.addWidget(self.txt_ai_warmup_prompt, 1)
        ai_input_row.addWidget(self.btn_ai_warmup_gen)
        ai_input_row.addWidget(self.btn_ai_warmup_refine)
        ai_input_row.addWidget(btn_gdrive)
        ai_input_row.addWidget(btn_file)
        ai_input_row.addWidget(btn_settings)
        ai_top_layout.addLayout(ai_input_row)
        main_layout.addWidget(ai_top_box)

        # 2. 메인 스크롤 영역
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content_widget = QWidget()
        content_layout = QVBoxLayout(content_widget)
        content_layout.setSpacing(12)

        # --- A (맨 위 배치). 동작 목록 및 순서 편집기 (즉석 템플릿 확인·수정) ---
        grp_moves = QGroupBox("1. 📋 준비운동 템플릿 확인·수정 및 순서 편집 (사범 멘트 더블클릭 수정 가능)")
        grp_moves.setStyleSheet("QGroupBox { font-weight: bold; border: 2px solid #22c55e; border-radius: 8px; margin-top: 6px; padding-top: 10px; }")
        grp_moves.setToolTip("체크박스를 끄면 해당 동작을 건너뛰며, 사범 멘트 칸을 더블클릭하여 직접 수정한 뒤 [🔄 수정한 한글로 영어·설명 다시 생성]을 누를 수 있습니다.")
        l_moves = QVBoxLayout(grp_moves)

        self.table_moves = QTableWidget()
        self.table_moves.setColumnCount(4)
        self.table_moves.setHorizontalHeaderLabels(["선택", "동작 명칭 (더블클릭 수정)", "사범 지도/구령 멘트 (더블클릭하여 자유롭게 수정)", "구령 방식"])
        self.table_moves.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table_moves.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table_moves.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table_moves.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table_moves.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_moves.setMinimumHeight(230)
        l_moves.addWidget(self.table_moves)

        h_tbl_btn = QHBoxLayout()
        btn_up = QPushButton("▲ 위로 이동")
        btn_up.clicked.connect(self.move_item_up)
        btn_down = QPushButton("▼ 아래로 이동")
        btn_down.clicked.connect(self.move_item_down)
        btn_check_all = QPushButton("전체 선택")
        btn_check_all.clicked.connect(lambda: self.toggle_all_checks(True))
        btn_uncheck_all = QPushButton("전체 해제")
        btn_uncheck_all.clicked.connect(lambda: self.toggle_all_checks(False))

        self.btn_ai_warmup_refine_bottom = QPushButton("🔄 표에서 수정한 한글로 영어·설명 다시 생성")
        self.btn_ai_warmup_refine_bottom.setStyleSheet(
            "background-color: #0284c7; color: white; font-weight: bold; padding: 6px 12px; border-radius: 5px;"
        )
        self.btn_ai_warmup_refine_bottom.clicked.connect(self._on_ai_refine_warmup)

        h_tbl_btn.addWidget(btn_up)
        h_tbl_btn.addWidget(btn_down)
        h_tbl_btn.addSpacing(10)
        h_tbl_btn.addWidget(btn_check_all)
        h_tbl_btn.addWidget(btn_uncheck_all)
        h_tbl_btn.addStretch()
        h_tbl_btn.addWidget(self.btn_ai_warmup_refine_bottom)
        l_moves.addLayout(h_tbl_btn)

        content_layout.addWidget(grp_moves)

        # --- B. 코스 프리셋 선택 ---
        grp_preset = QGroupBox("2. 🎯 기본 코스 프리셋 선택 및 나만의 템플릿 저장/불러오기")
        grp_preset.setToolTip("수업 목적이나 요일별 테마에 맞는 준비운동 루틴을 원클릭으로 불러오거나, 나만의 템플릿을 저장/불러오기 합니다.")
        l_preset = QVBoxLayout(grp_preset)

        h_pre = QHBoxLayout()
        h_pre.addWidget(QLabel("<b>테마 프리셋:</b>"))
        self.combo_preset = QComboBox()
        self.combo_preset.setToolTip("원하는 훈련 코스를 선택하면 위 동작 목록이 자동으로 구성됩니다.")
        for k, p in ROUTINE_PRESETS.items():
            self.combo_preset.addItem(p["name_kr"], k)
        self.combo_preset.addItem("✏️ [사용자 정의] 내 마음대로 직접 구성 (Custom)", "custom")
        self.combo_preset.currentIndexChanged.connect(self.on_preset_changed)
        h_pre.addWidget(self.combo_preset, 1)

        btn_save_tpl = QPushButton("💾 내 템플릿 저장")
        btn_save_tpl.setToolTip("현재 체크된 동작, 순서, 사범 멘트, 템포 설정을 JSON 파일로 저장하여 언제든 다시 불러올 수 있습니다.")
        btn_save_tpl.clicked.connect(self.save_custom_template)
        h_pre.addWidget(btn_save_tpl)

        btn_load_tpl = QPushButton("📂 내 템플릿 불러오기")
        btn_load_tpl.setToolTip("저장해둔 나만의 준비운동 템플릿(JSON) 파일을 불러와 즉시 세팅합니다.")
        btn_load_tpl.clicked.connect(self.load_custom_template)
        h_pre.addWidget(btn_load_tpl)

        l_preset.addLayout(h_pre)

        self.lbl_preset_desc = QLabel()
        self.lbl_preset_desc.setStyleSheet("color: #aaa; font-size: 12px; margin-left: 5px;")
        l_preset.addWidget(self.lbl_preset_desc)
        content_layout.addWidget(grp_preset)

        # --- C. 언어 및 멘트 진행 스타일 ---
        grp_style = QGroupBox("3. 🎙️ 구령 언어 & 멘트 진행 스타일")
        grp_style.setToolTip("사범님의 지도 방식과 언어를 설정합니다.")
        l_style = QVBoxLayout(grp_style)

        # 언어 선택 (수준별 4단계 맞춤 지도)
        h_style1 = QVBoxLayout()
        h_style1_title = QLabel("<b>구령 언어 (도장 연령·수준별 맞춤 지도):</b>")
        h_style1.addWidget(h_style1_title)

        row_lang1 = QHBoxLayout()
        self.rb_lang_kr = QRadioButton("🇰🇷 한국어 정규 (하나, 둘, 셋, 넷... 표준 사범 지도)")
        self.rb_lang_kr.setChecked(True)
        self.rb_lang_kr.setToolTip("친숙하고 힘찬 한국어 사범님 8박자 구령과 지도 멘트를 사용합니다.")

        self.rb_lang_mix = QRadioButton("🧒 [유치부/7세미만] 한-영 단어 믹스 (핸드, 넥, 점핑잭, 앞차기 투 더 페이스)")
        self.rb_lang_mix.setToolTip("7세 미만 유아 및 초등 저학년이 놀이처럼 재미있게 인체 부위와 동작 영어를 배울 수 있습니다.")
        row_lang1.addWidget(self.rb_lang_kr)
        row_lang1.addWidget(self.rb_lang_mix)
        h_style1.addLayout(row_lang1)

        row_lang2 = QHBoxLayout()
        self.rb_lang_dual = QRadioButton("🏫 [초등부/기초] 한국어 + 영어 순차 구령 (목운동 ➔ Neck exercise, let's go!)")
        self.rb_lang_dual.setToolTip("한국어로 먼저 동작을 이해하고, 바로 뒤따라 쉬운 영어 문장이 나와 자연스럽게 귀가 열립니다.")

        self.rb_lang_en = QRadioButton("🇺🇸 [중고등부/상급] 100% 원어민 영어 구령 (Full English Instruction)")
        self.rb_lang_en.setToolTip("글로벌 도장 수업 및 유학/국제반을 위한 100% 원어민 영어 사범 지도 구령입니다.")
        row_lang2.addWidget(self.rb_lang_dual)
        row_lang2.addWidget(self.rb_lang_en)
        h_style1.addLayout(row_lang2)

        self.lang_group = QButtonGroup(self)
        self.lang_group.addButton(self.rb_lang_kr, 0)
        self.lang_group.addButton(self.rb_lang_mix, 1)
        self.lang_group.addButton(self.rb_lang_dual, 2)
        self.lang_group.addButton(self.rb_lang_en, 3)
        self.lang_group.buttonClicked.connect(self.on_language_changed)

        l_style.addLayout(h_style1)

        h_style2 = QHBoxLayout()
        # 멘트 모드 선택
        h_style2.addWidget(QLabel("<b>진행 방식:</b>"))
        self.rb_mode_detailed = QRadioButton("🗣️ 자세 설명과 함께 진행 (초등부/신규 관원용)")
        self.rb_mode_detailed.setChecked(True)
        self.rb_mode_detailed.setToolTip("사범님이 동작 하나하나의 방법과 포인트를 친절하게 설명한 후 구령이 시작됩니다.")
        self.rb_mode_quick = QRadioButton("⚡ 명칭만 빠르게 진행 (선수부/상급반 쾌속 리듬)")
        self.rb_mode_quick.setToolTip("설명 없이 '무릎 돌리기, 시작!'처럼 동작 명칭만 외치고 즉시 구령으로 들어가 시간을 절약합니다.")

        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.rb_mode_detailed)
        self.mode_group.addButton(self.rb_mode_quick)
        self.mode_group.buttonClicked.connect(self.refresh_table_display)

        h_style2.addWidget(self.rb_mode_detailed)
        h_style2.addWidget(self.rb_mode_quick)
        h_style2.addStretch()
        l_style.addLayout(h_style2)

        # 템포 및 신호음
        h_style3 = QHBoxLayout()
        h_style3.addWidget(QLabel("<b>구령 템포(BPM):</b>"))
        self.slider_tempo = QSlider(Qt.Orientation.Horizontal)
        self.slider_tempo.setRange(50, 115)
        self.slider_tempo.setValue(85)
        self.slider_tempo.setToolTip("구령의 박자 빠르기를 조절합니다.\n• 60 BPM: 요가/정적 스트레칭\n• 85 BPM: 도장 표준 체조 (추천)\n• 105 BPM: 워밍업/점핑잭")
        self.lbl_tempo = QLabel("85 BPM (도장 표준)")
        self.slider_tempo.valueChanged.connect(self.on_tempo_changed)
        h_style3.addWidget(self.slider_tempo, 1)
        h_style3.addWidget(self.lbl_tempo)

        h_style3.addSpacing(20)
        h_style3.addWidget(QLabel("<b>전환 효과음:</b>"))
        self.combo_signal = QComboBox()
        self.combo_signal.addItem("🎵 맑은 차임벨 (추천)", "bell")
        self.combo_signal.addItem("🔔 전자 비프음", "beep")
        self.combo_signal.addItem("📢 심판 호각(휘슬)", "whistle")
        self.combo_signal.setToolTip("동작이 바뀔 때 울리는 신호음입니다.")
        h_style3.addWidget(self.combo_signal)
        l_style.addLayout(h_style3)

        content_layout.addWidget(grp_style)

        # --- D. 시작 & 종료 멘트 셀렉터 ---
        grp_cues = QGroupBox("4. 📣 시작 & 종료 안내 멘트 (다양한 선택형)")
        grp_cues.setToolTip("매일 같은 멘트 대신 상황에 맞게 시작 및 마무리 멘트를 자유롭게 고르거나 직접 수정할 수 있습니다.")
        l_cues = QVBoxLayout(grp_cues)

        h_c1 = QHBoxLayout()
        h_c1.addWidget(QLabel("<b>시작 멘트:</b>"))
        self.combo_start = QComboBox()
        self.combo_start.setToolTip("운동을 시작할 때 사범님이 외치는 오프닝 멘트입니다.")
        self.combo_start.currentIndexChanged.connect(self.on_start_combo_changed)
        h_c1.addWidget(self.combo_start, 1)
        l_cues.addLayout(h_c1)

        self.txt_start_cue = QLineEdit()
        bind_hangul_composer(self.txt_start_cue)
        self.txt_start_cue.setToolTip("선택한 시작 멘트를 필요에 따라 직접 수정할 수 있습니다.")
        l_cues.addWidget(self.txt_start_cue)

        h_c2 = QHBoxLayout()
        h_c2.addWidget(QLabel("<b>종료 멘트:</b>"))
        self.combo_end = QComboBox()
        self.combo_end.setToolTip("준비운동이 끝났을 때 관원들에게 휴식이나 다음 대기를 지시하는 멘트입니다.")
        self.combo_end.currentIndexChanged.connect(self.on_end_combo_changed)
        h_c2.addWidget(self.combo_end, 1)
        l_cues.addLayout(h_c2)

        self.txt_end_cue = QLineEdit()
        bind_hangul_composer(self.txt_end_cue)
        self.txt_end_cue.setToolTip("선택한 종료 멘트를 필요에 따라 직접 수정할 수 있습니다.")
        l_cues.addWidget(self.txt_end_cue)

        self.update_cue_combos()
        content_layout.addWidget(grp_cues)

        # --- E. 배경음악(BGM) 및 오토 더킹 ---
        grp_bgm = QGroupBox("5. 🎵 배경음악(BGM) & 볼륨 설정")
        grp_bgm.setToolTip("운동 중 흘러나올 배경음악을 지정하고, 사범 멘트 시 음악이 줄어드는 더킹(Auto-Ducking)을 설정합니다.")
        l_bgm = QVBoxLayout(grp_bgm)

        h_b1 = QHBoxLayout()
        self.lbl_bgm = QLabel("배경음악: (미지정 시 무음 믹싱)")
        btn_add_bgm = QPushButton("📂 BGM 파일 추가")
        btn_add_bgm.setToolTip("컴퓨터에 있는 MP3나 WAV 음악 파일을 선택하여 배경음악으로 지정합니다.")
        btn_add_bgm.clicked.connect(self.choose_bgm)
        btn_clr_bgm = QPushButton("초기화")
        btn_clr_bgm.clicked.connect(self.clear_bgm)

        h_b1.addWidget(self.lbl_bgm, 1)
        h_b1.addWidget(btn_add_bgm)
        h_b1.addWidget(btn_clr_bgm)
        l_bgm.addLayout(h_b1)

        h_b2 = QHBoxLayout()
        self.chk_ducking = QCheckBox("구령 및 멘트 출력 시 배경음악 자동 줄임 (오토 더킹)")
        self.chk_ducking.setChecked(True)
        self.chk_ducking.setToolTip("사범님의 목소리가 나올 때 음악 소리가 부드럽게 줄어들어 구령이 또렷하게 잘 들립니다.")
        h_b2.addWidget(self.chk_ducking)
        h_b2.addStretch()
        l_bgm.addLayout(h_b2)

        # 볼륨 슬라이더들
        h_b3 = QHBoxLayout()
        h_b3.addWidget(QLabel("BGM 볼륨:"))
        self.slider_bgm = QSlider(Qt.Orientation.Horizontal)
        self.slider_bgm.setRange(0, 100)
        self.slider_bgm.setValue(60)
        h_b3.addWidget(self.slider_bgm)

        h_b3.addWidget(QLabel("사범 음성 볼륨:"))
        self.slider_voice = QSlider(Qt.Orientation.Horizontal)
        self.slider_voice.setRange(0, 100)
        self.slider_voice.setValue(100)
        h_b3.addWidget(self.slider_voice)

        l_bgm.addLayout(h_b3)
        content_layout.addWidget(grp_bgm)

        scroll.setWidget(content_widget)
        main_layout.addWidget(scroll, 1)

        # 3. 하단 진행 바 & 액션 버튼
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        main_layout.addWidget(self.progress_bar)

        self.lbl_status = QLabel("준비 완료. [타임라인으로 로드] 또는 [WAV 파일 저장]을 클릭하세요.")
        self.lbl_status.setStyleSheet("color: #4a90e2; font-weight: bold;")
        main_layout.addWidget(self.lbl_status)

        h_bottom = QHBoxLayout()
        self.btn_generate_timeline = QPushButton("🚀 타임라인으로 바로 로드 (미세 편집/재생)")
        self.btn_generate_timeline.setStyleSheet("background-color: #2e7d32; color: white; font-weight: bold; padding: 10px; font-size: 13px;")
        self.btn_generate_timeline.setToolTip("합성된 모든 구령과 효과음, BGM을 음악 편집기 타임라인에 트랙별로 올려서 즉시 재생 및 수정합니다.")
        self.btn_generate_timeline.clicked.connect(lambda: self.start_generation(target="timeline"))

        self.btn_generate_wav = QPushButton("💾 완성본 WAV 파일로 직접 저장")
        self.btn_generate_wav.setStyleSheet("background-color: #1976d2; color: white; font-weight: bold; padding: 10px; font-size: 13px;")
        self.btn_generate_wav.setToolTip("타임라인을 거치지 않고 최종 믹싱된 완성 오디오 파일(WAV)로 컴퓨터에 바로 저장합니다.")
        self.btn_generate_wav.clicked.connect(lambda: self.start_generation(target="file"))

        btn_close = QPushButton("닫기")
        btn_close.clicked.connect(self.reject)

        h_bottom.addWidget(self.btn_generate_timeline, 2)
        h_bottom.addWidget(self.btn_generate_wav, 2)
        h_bottom.addWidget(btn_close, 1)
        main_layout.addLayout(h_bottom)

        self.refresh_table_display()

    def get_current_lang(self) -> str:
        """현재 선택된 4단계 수준별 언어 모드 반환"""
        if hasattr(self, "rb_lang_mix") and self.rb_lang_mix.isChecked():
            return "mix_kids"
        elif hasattr(self, "rb_lang_dual") and self.rb_lang_dual.isChecked():
            return "dual_step"
        elif hasattr(self, "rb_lang_en") and self.rb_lang_en.isChecked():
            return "en_advanced"
        return "kr"

    def update_cue_combos(self):
        """언어에 따라 시작 및 종료 멘트 콤보박스 갱신"""
        lang = self.get_current_lang()
        start_list = START_CUES.get(lang, START_CUES["kr"])
        end_list = END_CUES.get(lang, END_CUES["kr"])

        self.combo_start.blockSignals(True)
        self.combo_start.clear()
        for c in start_list:
            self.combo_start.addItem(c)
        self.combo_start.blockSignals(False)
        self.txt_start_cue.setText(self.combo_start.currentText())

        self.combo_end.blockSignals(True)
        self.combo_end.clear()
        for c in end_list:
            self.combo_end.addItem(c)
        self.combo_end.blockSignals(False)
        self.txt_end_cue.setText(self.combo_end.currentText())

    def on_language_changed(self):
        self.update_cue_combos()
        self.refresh_table_display()

    def on_start_combo_changed(self, idx):
        if idx >= 0:
            self.txt_start_cue.setText(self.combo_start.currentText())

    def on_end_combo_changed(self, idx):
        if idx >= 0:
            self.txt_end_cue.setText(self.combo_end.currentText())

    def on_tempo_changed(self, val):
        desc = "도장 표준 (추천)"
        if val < 70:
            desc = "느림 / 요가·스트레칭"
        elif val > 95:
            desc = "빠름 / 점핑잭·워밍업"
        self.lbl_tempo.setText(f"{val} BPM ({desc})")

    def on_preset_changed(self, idx):
        pkey = self.combo_preset.currentData()
        if pkey and pkey in ROUTINE_PRESETS:
            self.apply_preset(pkey)

    def apply_preset(self, pkey: str):
        if pkey not in ROUTINE_PRESETS:
            return
        pdata = ROUTINE_PRESETS[pkey]
        self.lbl_preset_desc.setText(pdata["description_kr"])
        self.slider_tempo.setValue(pdata.get("default_tempo_bpm", 85))

        active_ids = set(pdata["movement_ids"])
        # 순서도 프리셋의 movement_ids 순서대로 정렬
        m_dict = {m["id"]: m for m in self.current_movements}
        new_list = []
        for mid in pdata["movement_ids"]:
            if mid in m_dict:
                m = m_dict[mid]
                m["enabled"] = True
                new_list.append(m)

        # 나머지 동작들은 뒤에 비활성화 상태로 추가
        for m in self.current_movements:
            if m["id"] not in active_ids:
                m["enabled"] = False
                new_list.append(m)

        self.current_movements = new_list
        self.refresh_table_display()

    def refresh_table_display(self):
        """테이블 위젯에 현재 동작 목록 렌더링"""
        lang = self.get_current_lang()
        mode = "detailed" if self.rb_mode_detailed.isChecked() else "quick"

        self.table_moves.setRowCount(len(self.current_movements))

        for row, mov in enumerate(self.current_movements):
            # 0. 체크박스
            chk_item = QTableWidgetItem()
            chk_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            chk_item.setCheckState(Qt.CheckState.Checked if mov.get("enabled", True) else Qt.CheckState.Unchecked)
            self.table_moves.setItem(row, 0, chk_item)

            # 1. 명칭 (더블클릭 편집 가능)
            name_text, cue_text = WarmupEngine.get_movement_text(mov, lang, mode)
            name_item = QTableWidgetItem(name_text)
            tip_text = mov.get("tip", "바른 자세로 동작을 수행합니다.")
            name_item.setToolTip(f"더블클릭하여 동작 명칭을 수정할 수 있습니다.\n💡 <b>동작 방법:</b> {tip_text}")
            self.table_moves.setItem(row, 1, name_item)

            # 2. 사범 멘트 (더블클릭 편집 가능)
            cue_item = QTableWidgetItem(cue_text)
            cue_item.setToolTip(f"더블클릭하여 멘트를 원하는 대로 직접 수정할 수 있습니다.\n💡 동작 요령: {tip_text}")
            self.table_moves.setItem(row, 2, cue_item)

            # 3. 구령 방식
            ctype = mov.get("count_type", "8count_x2")
            ctype_desc = "8박자 x 2회"
            if ctype == "8count_x4":
                ctype_desc = "8박자 x 4회"
            elif ctype == "forward_back_8count":
                ctype_desc = "등배운동 (손바닥/팔꿈치/뒤로)"
            elif ctype in ("cadence_10reps", "reps_10"):
                ctype_desc = "케이던스 10회 (하나,둘,셋,하나!)"
            elif ctype == "single_rep_10":
                ctype_desc = "단일 10회 (하나!... 둘!...)"
            elif ctype == "alternate_20reps":
                ctype_desc = "교대 20회 (왼발/오른발)"
            elif ctype == "bridge_pattern":
                ctype_desc = "브릿지 (3초-3초-10초)"
            elif "hold" in ctype:
                ctype_desc = "30초 코어 유지" if "30s" in ctype else "15초 정적 유지"
            elif "breathing" in ctype:
                ctype_desc = "심호흡 안내"

            cnt_item = QTableWidgetItem(ctype_desc)
            cnt_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            cnt_item.setToolTip(f"구령 스타일: {ctype_desc}")
            self.table_moves.setItem(row, 3, cnt_item)

    def save_table_changes_to_memory(self):
        """테이블에서 사용자가 수정한 체크박스 상태, 동작 명칭, 사범 멘트 반영"""
        lang = self.get_current_lang()
        mode = "detailed" if self.rb_mode_detailed.isChecked() else "quick"
        lang_key = "mix" if lang == "mix_kids" else ("dual" if lang == "dual_step" else ("en" if lang in ("en", "en_advanced") else "kr"))

        for row in range(self.table_moves.rowCount()):
            if row < len(self.current_movements):
                mov = self.current_movements[row]
                chk_it = self.table_moves.item(row, 0)
                if chk_it:
                    mov["enabled"] = (chk_it.checkState() == Qt.CheckState.Checked)

                name_it = self.table_moves.item(row, 1)
                if name_it:
                    new_name = compose_hangul_jamo(name_it.text().strip())
                    if new_name:
                        mov["name_kr"] = new_name
                        if lang_key == "en":
                            mov["name_en"] = new_name

                cue_it = self.table_moves.item(row, 2)
                if cue_it:
                    new_txt = compose_hangul_jamo(cue_it.text().strip())
                    if mode == "detailed":
                        mov[f"instruction_{lang_key}"] = new_txt
                        mov["instruction_kr"] = new_txt
                    else:
                        mov[f"short_cue_{lang_key}"] = new_txt
                        mov["short_cue_kr"] = new_txt

    def _set_warmup_ai_buttons_state(self, enabled: bool, busy_text: Optional[str] = None):
        if hasattr(self, 'btn_ai_warmup_gen'):
            self.btn_ai_warmup_gen.setEnabled(enabled)
            if not busy_text:
                self.btn_ai_warmup_gen.setText("✨ 즉석 템플릿 생성")
        for btn_attr in ('btn_ai_warmup_refine', 'btn_ai_warmup_refine_bottom'):
            btn = getattr(self, btn_attr, None)
            if btn:
                btn.setEnabled(enabled)
                btn.setText(busy_text if busy_text else "🔄 표에서 수정한 한글로 영어·설명 다시 생성")

    def _on_open_ai_settings_warmup(self):
        dlg = GlobalAISettingsDialog(self)
        if dlg.exec():
            common = load_common_settings()
            common_doc = (common.get("common_info", "") or common.get("common_doc_text", "")).strip()
            if common_doc and not getattr(self, '_ai_loaded_doc_text', ''):
                self._ai_loaded_doc_text = common_doc
            self.lbl_status.setText("✅ AI 키 및 공통 수련계획표 설정이 반영되었습니다.")

    def _on_ai_load_gdrive_warmup(self):
        common = load_common_settings()
        default_url = common.get("gdrive_url", "")
        url, ok = QInputDialog.getText(
            self,
            "🔗 구글 드라이브 / 문서 링크 불러오기",
            "구글 문서(Docs), 스프레드시트(Sheets), 드라이브 파일 공유 링크를 붙여넣으세요:",
            QLineEdit.EchoMode.Normal,
            default_url
        )
        if not ok or not url.strip():
            return
        self.lbl_status.setText("⏳ 구글 드라이브 링크에서 내용을 불러오는 중...")
        QApplication.processEvents()
        result_text = fetch_text_from_url(url.strip())
        if not result_text or result_text.startswith("[링크 불러오기 오류"):
            QMessageBox.warning(self, "링크 불러오기 실패", result_text or "내용을 가져올 수 없습니다.")
            return
        self._ai_loaded_doc_text = result_text
        if not self.txt_ai_warmup_prompt.toPlainText().strip():
            self.txt_ai_warmup_prompt.setPlainText("[구글 드라이브 링크] 수련계획표 기반 준비운동·스트레칭")
        self._on_ai_generate_warmup()

    def _on_ai_load_file_warmup(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "수련계획표 / 준비운동 메모 파일 불러오기",
            "",
            "문서 파일 (*.txt *.md *.docx *.csv *.json);;모든 파일 (*)"
        )
        if not file_path:
            return
        doc_text = extract_text_from_file(file_path)
        if not doc_text or doc_text.startswith("[파일 읽기 오류"):
            QMessageBox.warning(self, "파일 읽기 실패", f"파일 내용을 읽을 수 없습니다.\n{doc_text}")
            return
        self._ai_loaded_doc_text = doc_text
        base_name = os.path.basename(file_path)
        if not self.txt_ai_warmup_prompt.toPlainText().strip():
            self.txt_ai_warmup_prompt.setPlainText(f"[{base_name}] 파일 기반 준비운동·스트레칭")
        self._on_ai_generate_warmup()

    def _on_ai_generate_warmup(self):
        user_prompt = compose_hangul_jamo(self.txt_ai_warmup_prompt.toPlainText().strip())
        doc_text = getattr(self, '_ai_loaded_doc_text', '')
        if not doc_text:
            common = load_common_settings()
            doc_text = (common.get("common_info", "") or common.get("common_doc_text", "")).strip()

        if not user_prompt and not doc_text:
            QMessageBox.information(
                self,
                "준비운동 요구사항 입력 안내",
                "상단 입력창에 원하는 준비운동이나 스트레칭 구성을 입력해 주세요.\n\n"
                "💡 입력 예시:\n"
                "• 발차기 전 고관절·햄스트링 집중 스트레칭 5가지\n"
                "• 유치부 놀이형 점핑잭, 목, 어깨, 무릎 체조\n"
                "• 운동 후 요가 및 호흡 쿨다운 스트레칭"
            )
            self.txt_ai_warmup_prompt.setFocus()
            return

        lang_mode = self.get_current_lang()
        self._set_warmup_ai_buttons_state(False)
        self.btn_ai_warmup_gen.setText("⏳ 즉석 템플릿 생성 중...")
        self.lbl_status.setText("🤖 요구사항에 맞는 준비운동·스트레칭 즉석 템플릿을 생성하고 있습니다...")

        self._ai_warmup_worker = AIWarmupWorker(
            prompt=user_prompt,
            lang_mode=lang_mode,
            doc_text=doc_text,
            refine_mode=False,
            parent=self
        )
        self._ai_warmup_worker.finished_ok.connect(self._on_ai_warmup_finished)
        self._ai_warmup_worker.failed.connect(self._on_ai_warmup_failed)
        self._ai_warmup_worker.start()

    def _on_ai_refine_warmup(self):
        self.save_table_changes_to_memory()
        active_moves = [m for m in self.current_movements if m.get("enabled", True)]
        if not active_moves:
            QMessageBox.information(self, "선택된 동작 없음", "표에서 최소 1개 이상의 동작을 선택하고 수정해 주세요.")
            return

        user_prompt = compose_hangul_jamo(self.txt_ai_warmup_prompt.toPlainText().strip())
        lang_mode = self.get_current_lang()
        self._set_warmup_ai_buttons_state(False, "⏳ 한글 수정본 재작성 중...")
        self.lbl_status.setText("🔄 표에서 수정하신 한글 동작·설명에 맞춰 현장 영어 구령과 코칭 멘트를 다시 작성 중입니다...")

        self._ai_warmup_worker = AIWarmupWorker(
            prompt=user_prompt,
            lang_mode=lang_mode,
            refine_mode=True,
            current_movements=active_moves,
            parent=self
        )
        self._ai_warmup_worker.finished_ok.connect(self._on_ai_warmup_finished)
        self._ai_warmup_worker.failed.connect(self._on_ai_warmup_failed)
        self._ai_warmup_worker.start()

    def _on_ai_warmup_finished(self, res: dict):
        self._set_warmup_ai_buttons_state(True)
        start_cue = res.get("start_cue", "").strip()
        end_cue = res.get("end_cue", "").strip()
        movements = res.get("movements", [])

        if start_cue:
            self.txt_start_cue.setText(start_cue)
        if end_cue:
            self.txt_end_cue.setText(end_cue)
        if movements:
            self.current_movements = movements
            custom_idx = self.combo_preset.findData("custom")
            if custom_idx >= 0:
                self.combo_preset.blockSignals(True)
                self.combo_preset.setCurrentIndex(custom_idx)
                self.combo_preset.blockSignals(False)
            self.lbl_preset_desc.setText("✨ AI 맞춤형 즉석 준비운동·스트레칭 루틴이 적용되었습니다.")
            self.refresh_table_display()

        self.lbl_status.setText("✨ 준비운동 템플릿이 완성되었습니다! 표에서 확인·수정한 뒤 아래 [타임라인으로 바로 로드]를 누르세요.")

    def _on_ai_warmup_failed(self, err_msg: str):
        self._set_warmup_ai_buttons_state(True)
        self.lbl_status.setText(f"⚠️ AI 생성 오류: {err_msg}")
        QMessageBox.warning(self, "AI 자동완성 오류", f"준비운동 템플릿 생성 중 오류가 발생했습니다:\n{err_msg}")

    def save_custom_template(self):
        """현재 편집 중인 루틴 전체(동작 목록, 순서, 멘트, 템포, 시작/종료멘트)를 JSON 템플릿 파일로 저장"""
        self.save_table_changes_to_memory()

        default_name = "나만의_준비운동_루틴.json"
        save_path, _ = QFileDialog.getSaveFileName(
            self, "나만의 준비운동 템플릿 저장",
            default_name,
            "JSON Files (*.json)"
        )
        if not save_path:
            return

        if not save_path.endswith(".json"):
            save_path += ".json"

        data = {
            "template_name": self.combo_preset.currentText(),
            "language": self.get_current_lang(),
            "coaching_mode": "detailed" if self.rb_mode_detailed.isChecked() else "quick",
            "tempo_bpm": self.slider_tempo.value(),
            "signal_type": self.combo_signal.currentData() or "bell",
            "start_cue": self.txt_start_cue.text().strip(),
            "end_cue": self.txt_end_cue.text().strip(),
            "movements": self.current_movements
        }

        try:
            with open(save_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            QMessageBox.information(
                self, "저장 완료",
                f"🎉 나만의 준비운동 템플릿이 성공적으로 저장되었습니다!\n파일: {os.path.basename(save_path)}"
            )
        except Exception as e:
            QMessageBox.critical(self, "저장 오류", f"템플릿 저장 중 오류가 발생했습니다:\n{str(e)}")

    def load_custom_template(self):
        """외부 JSON 템플릿 파일을 불러와 UI 및 동작 리스트에 즉시 반영"""
        file_path, _ = QFileDialog.getOpenFileName(
            self, "준비운동 템플릿 불러오기",
            "",
            "JSON Files (*.json)"
        )
        if not file_path or not os.path.exists(file_path):
            return

        try:
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            loaded_moves = data.get("movements", [])
            if not loaded_moves:
                QMessageBox.warning(self, "형식 오류", "템플릿 파일 내에 동작(movements) 데이터가 없습니다.")
                return

            self.current_movements = loaded_moves

            # 언어 복원 (4단계)
            saved_lang = data.get("language", "kr")
            if saved_lang == "mix_kids":
                self.rb_lang_mix.setChecked(True)
            elif saved_lang == "dual_step":
                self.rb_lang_dual.setChecked(True)
            elif saved_lang in ("en", "en_advanced"):
                self.rb_lang_en.setChecked(True)
            else:
                self.rb_lang_kr.setChecked(True)

            # 진행 모드 복원
            if data.get("coaching_mode") == "quick":
                self.rb_mode_quick.setChecked(True)
            else:
                self.rb_mode_detailed.setChecked(True)

            # 템포 복원
            if "tempo_bpm" in data:
                self.slider_tempo.setValue(data["tempo_bpm"])

            # 신호음 복원
            if "signal_type" in data:
                idx = self.combo_signal.findData(data["signal_type"])
                if idx >= 0:
                    self.combo_signal.setCurrentIndex(idx)

            # 멘트 복원
            if "start_cue" in data:
                self.txt_start_cue.setText(data["start_cue"])
            if "end_cue" in data:
                self.txt_end_cue.setText(data["end_cue"])

            # 프리셋 콤보박스를 [사용자 정의]로 변경
            custom_idx = self.combo_preset.findData("custom")
            if custom_idx >= 0:
                self.combo_preset.blockSignals(True)
                self.combo_preset.setCurrentIndex(custom_idx)
                self.combo_preset.blockSignals(False)
            tpl_name = data.get("template_name", os.path.basename(file_path))
            self.lbl_preset_desc.setText(f"📂 외부 템플릿 로드됨: {tpl_name}")

            self.refresh_table_display()
            QMessageBox.information(
                self, "불러오기 완료",
                f"✅ '{tpl_name}' 템플릿을 성공적으로 불러왔습니다!\n동작 목록과 설정이 화면에 반영되었습니다."
            )

        except Exception as e:
            QMessageBox.critical(self, "불러오기 오류", f"템플릿 파일을 읽는 중 오류가 발생했습니다:\n{str(e)}")

    def move_item_up(self):
        row = self.table_moves.currentRow()
        if row > 0:
            self.save_table_changes_to_memory()
            self.current_movements[row - 1], self.current_movements[row] = (
                self.current_movements[row], self.current_movements[row - 1]
            )
            self.refresh_table_display()
            self.table_moves.selectRow(row - 1)

    def move_item_down(self):
        row = self.table_moves.currentRow()
        if 0 <= row < len(self.current_movements) - 1:
            self.save_table_changes_to_memory()
            self.current_movements[row], self.current_movements[row + 1] = (
                self.current_movements[row + 1], self.current_movements[row]
            )
            self.refresh_table_display()
            self.table_moves.selectRow(row + 1)

    def toggle_all_checks(self, checked: bool):
        for row in range(self.table_moves.rowCount()):
            item = self.table_moves.item(row, 0)
            if item:
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def choose_bgm(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "배경음악(BGM) 선택", "", "Audio Files (*.mp3 *.wav *.ogg *.m4a)"
        )
        if files:
            self.bgm_paths = files
            names = ", ".join([os.path.basename(f) for f in files[:2]])
            if len(files) > 2:
                names += f" 외 {len(files)-2}곡"
            self.lbl_bgm.setText(f"배경음악: {names}")

    def clear_bgm(self):
        self.bgm_paths = []
        self.lbl_bgm.setText("배경음악: (미지정 시 무음 믹싱)")

    def start_generation(self, target: str = "timeline"):
        """오디오 합성 프로세스 시작"""
        self.save_table_changes_to_memory()

        active_count = sum(1 for m in self.current_movements if m.get("enabled", True))
        if active_count == 0:
            QMessageBox.warning(self, "선택 필요", "최소 하나 이상의 동작을 체크박스로 선택해 주세요.")
            return

        lang = self.get_current_lang()
        mode = "detailed" if self.rb_mode_detailed.isChecked() else "quick"
        sig = self.combo_signal.currentData() or "bell"

        params = {
            "language": lang,
            "coaching_mode": mode,
            "tempo_bpm": self.slider_tempo.value(),
            "signal_type": sig,
            "start_cue": self.txt_start_cue.text().strip(),
            "end_cue": self.txt_end_cue.text().strip(),
            "movements": self.current_movements,
            "bgm_vol_pct": self.slider_bgm.value(),
            "voice_vol_pct": self.slider_voice.value(),
            "signal_vol_pct": 95,
            "auto_ducking": self.chk_ducking.isChecked(),
            "duck_db": -14.0,
            "routine_name": self.combo_preset.currentText(),
            "target": target
        }

        self.btn_generate_timeline.setEnabled(False)
        self.btn_generate_wav.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.lbl_status.setText("준비운동 오디오 합성 및 믹싱을 시작합니다...")

        self.synth_thread = WarmupSynthThread(params, self.bgm_paths, self.tts_engine)
        self.synth_thread.progress.connect(self.on_synth_progress)
        self.synth_thread.finished.connect(lambda ok, msg, data: self.on_synth_finished(ok, msg, data, target))
        self.synth_thread.start()

    def on_synth_progress(self, pct: int, msg: str):
        self.progress_bar.setValue(pct)
        self.lbl_status.setText(msg)

    def on_synth_finished(self, ok: bool, msg: str, data: Dict[str, Any], target: str):
        self.btn_generate_timeline.setEnabled(True)
        self.btn_generate_wav.setEnabled(True)
        self.progress_bar.setVisible(False)

        if not ok:
            self.lbl_status.setText(f"❌ 생성 실패: {msg}")
            QMessageBox.critical(self, "생성 오류", f"음원 생성 중 오류가 발생했습니다:\n{msg}")
            return

        self.generated_result = data
        bgm_warnings = data.get("bgm_warnings") or []
        if bgm_warnings:
            QMessageBox.warning(
                self,
                "배경음악(BGM) 로드 경고",
                "일부 배경음악 파일을 불러오지 못해 무음으로 처리되었습니다:\n\n• "
                + "\n• ".join(bgm_warnings),
            )
        dur_sec = data.get("total_duration_sec", 0.0)
        m = int(dur_sec // 60)
        s = int(dur_sec % 60)

        if target == "timeline":
            QMessageBox.information(
                self, "생성 완료",
                f"🎉 총 {m}분 {s}초 분량의 준비운동 음원이 성공적으로 생성되었습니다!\n"
                "[확인]을 누르면 음악 편집기 타임라인으로 즉시 로드됩니다."
            )
            self.accept()
        else:
            # 직접 파일 저장
            save_path, _ = QFileDialog.getSaveFileName(
                self, "준비운동 완성 음원 저장",
                f"준비운동_{data.get('routine_name', '스트레칭')}_{m}분{s}초.wav",
                "Audio Files (*.wav *.mp3)"
            )
            if save_path:
                if not os.path.splitext(save_path)[1]:
                    save_path += ".wav"
                import shutil
                shutil.copy(data["master_audio_path"], save_path)
                QMessageBox.information(self, "저장 완료", f"파일이 성공적으로 저장되었습니다:\n{save_path}")
            self.accept()
