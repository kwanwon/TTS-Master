import os
import re
import sys
import math
import uuid
import time
import shutil
import asyncio
import pygame
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel,
    QGroupBox, QComboBox, QFileDialog, QMessageBox, QProgressBar,
    QApplication, QSlider, QTextEdit, QSplitter, QListWidgetItem,
    QDialog, QCheckBox, QFrame, QDoubleSpinBox, QLineEdit,
    QAbstractSpinBox, QSpinBox, QGridLayout
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QTimer
from PyQt6.QtGui import QFont, QKeySequence, QShortcut

from ui.daw_timeline import (
    DAWTimeline, AssetListWidget, TrackHeaderPanel, AudioClipItem,
    NUM_TRACKS, TRACK_NAMES, TRACK_SHORT_NAMES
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

                    fade_in_ms = min(len(overlay_audio), max(0, int(round(item.get("fade_in", 0.0) * 1000))))
                    fade_out_ms = min(len(overlay_audio), max(0, int(round(item.get("fade_out", 0.0) * 1000))))
                    if fade_in_ms > 0:
                        overlay_audio = overlay_audio.fade_in(fade_in_ms)
                    if fade_out_ms > 0:
                        overlay_audio = overlay_audio.fade_out(fade_out_ms)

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

    def __init__(self, tts_engine, text, speed, save_path, voice_name: str = "", use_isolated_edge: bool = False):
        super().__init__()
        self.tts_engine = tts_engine
        self.text = text
        self.speed = speed
        self.save_path = save_path
        self.voice_name = voice_name
        self.use_isolated_edge = use_isolated_edge

    def run(self):
        try:
            if sys.platform == "win32":
                try:
                    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
                except Exception:
                    pass

            if self.use_isolated_edge:
                from core.tts_engine import EdgeTTSEngine
                eng = EdgeTTSEngine()
                eng.set_voice(self.voice_name or "선히")
                audio_data = eng.generate_audio(self.text, speed=self.speed)
                if audio_data:
                    os.makedirs(os.path.dirname(self.save_path), exist_ok=True)
                    audio_data.export(self.save_path, format="wav")
                    self.finished.emit("success", self.save_path, self.text)
                else:
                    err_msg = eng.last_error or "Edge-TTS 음성 생성에 실패했습니다. 네트워크 연결을 확인해 주세요."
                    self.finished.emit("error", err_msg, self.text)
                return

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
                        "위 목소리 선택에서 '선히 / 인준 / 현수 (Edge-TTS)'를 선택해 보세요."
                    )
                self.finished.emit("error", err_msg, self.text)
        except Exception as e:
            self.finished.emit("error", f"생성 중 에러 발생: {e}", self.text)


class ShortcutGuideDialog(QDialog):
    """Compact dark cheat sheet showing essential timeline keyboard & mouse shortcuts."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("⌨️ 음악 편집기 단축키 · 마우스 사용법")
        self.resize(620, 400)
        self.setStyleSheet(
            "QDialog { background-color: #0f172a; color: #f1f5f9; }"
            "QLabel { color: #e2e8f0; }"
            "QFrame#card { background-color: #1e293b; border: 1px solid #334155; border-radius: 6px; padding: 8px; }"
            "QPushButton { background-color: #2563eb; color: white; font-weight: bold; border-radius: 5px; padding: 6px 18px; }"
            "QPushButton:hover { background-color: #1d4ed8; }"
        )

        root = QVBoxLayout(self)
        root.setSpacing(10)

        hdr = QLabel("💡 마우스로 일일이 확대하지 않아도 아래 단축키로 즉시 자르고 지울 수 있습니다.")
        hdr.setStyleSheet("color: #fbbf24; font-weight: bold; font-size: 13px;")
        root.addWidget(hdr)

        grid = QGridLayout()
        grid.setSpacing(10)

        sections = [
            (
                "✂️ 자르기 · 지우기 (핵심)",
                [
                    ("Ctrl + B  또는  S", "빨간선 위치에서 클립 자르기 (재생 중 즉시 분할 가능)"),
                    ("Ctrl + D  또는  Del", "선택한 클립 삭제"),
                    ("Shift + Del", "삭제 후 뒤 클립 빈 공간 없이 앞으로 당기기"),
                    ("Ctrl + Z  /  Ctrl + Y", "실행취소 / 다시실행 (최대 50단계)"),
                    ("Ctrl + C / Ctrl + V", "클립 복사 / 빨간선 위치에 붙여넣기"),
                    ("Ctrl + R", "선택 클립 바로 뒤에 복제"),
                ],
            ),
            (
                "🎯 도구 · 위치 · 화면",
                [
                    ("Space", "재생 / 일시정지"),
                    ("V  /  C", "선택·이동 도구 (V)  /  클릭 즉시 자르기 가위 (C)"),
                    ("[  /  ]", "빨간선 0.1초씩 정밀 이동 (Shift: 0.5초)"),
                    ("←  /  →", "선택 클립 0.1초 미세 이동 (Shift: 1초 · Alt: 0.02초)"),
                    ("Ctrl + 휠  /  0", "타임라인 확대·축소  /  전체 화면 맞춤"),
                    ("Home", "빨간선을 맨 앞(0.0초)으로 이동"),
                ],
            ),
        ]

        for col, (title_txt, rows) in enumerate(sections):
            card = QFrame()
            card.setObjectName("card")
            cl = QVBoxLayout(card)
            cl.setSpacing(6)
            t_lbl = QLabel(title_txt)
            t_lbl.setStyleSheet("color: #38bdf8; font-weight: bold; font-size: 13px; border: none;")
            cl.addWidget(t_lbl)
            for key_str, desc_str in rows:
                r = QHBoxLayout()
                k = QLabel(key_str)
                k.setFixedWidth(135)
                k.setStyleSheet(
                    "background-color: #0f172a; color: #fde047; border: 1px solid #475569;"
                    " border-radius: 4px; padding: 2px 6px; font-weight: bold; font-size: 11px;"
                )
                d = QLabel(desc_str)
                d.setWordWrap(True)
                d.setStyleSheet("font-size: 11px; color: #e2e8f0; border: none;")
                r.addWidget(k)
                r.addWidget(d, 1)
                cl.addLayout(r)
            cl.addStretch(1)
            grid.addWidget(card, 0, col)

        root.addLayout(grid, 1)

        tips = QLabel(
            "🖱️ 마우스 꿀팁: ① 왼쪽 트랙 [전체] 클릭 후 아무 클립이나 드래그하면 트랙 통째 이동 · "
            "② [⏱시작]으로 트랙별 시작 시간(초) 지정 또는 빨간선으로 한 번에 이동 · "
            "③ 클립 양끝 드래그로 길이 조절 · ④ Shift+빈공간 드래그로 다중 선택"
        )
        tips.setWordWrap(True)
        tips.setStyleSheet("color: #cbd5e1; font-size: 11px; background-color: #1e293b; padding: 8px; border-radius: 5px;")
        root.addWidget(tips)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_close = QPushButton("확인 (닫기)")
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_close)
        root.addLayout(btn_row)


class _BgmProbeWorker(QThread):
    finished_probe = pyqtSignal(dict)

    def __init__(self, file_path: str, parent=None):
        super().__init__(parent)
        self.file_path = file_path

    def run(self):
        try:
            from core.jump_rope_engine import JumpRopeEngine
            info = JumpRopeEngine.detect_bgm_beat_grid(self.file_path)
        except Exception:
            info = {"bpm": None, "first_beat_sec": 0.0, "duration_sec": 0.0}
        self.finished_probe.emit(info)


class BgmEightBeatWorker(QThread):
    progress = pyqtSignal(int, str)
    finished_ok = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(
        self,
        bgm_clip_time: float,
        bgm_duration_sec: float,
        bpm: int,
        first_beat_sec: float,
        lang: str,
        count_style: str,
        voice_name: str,
        add_beat_guide: bool,
        intro_cue_mode: str = "ready",
        parent=None,
    ):
        super().__init__(parent)
        self.bgm_clip_time = max(0.0, float(bgm_clip_time))
        self.bgm_duration_sec = max(4.0, float(bgm_duration_sec))
        self.bpm = max(70, min(180, int(bpm)))
        self.first_beat_sec = max(0.0, float(first_beat_sec))
        self.lang = lang
        self.count_style = count_style
        self.voice_name = voice_name
        self.add_beat_guide = add_beat_guide
        self.intro_cue_mode = (intro_cue_mode or "ready").strip()

    def run(self):
        try:
            if sys.platform == "win32":
                try:
                    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
                except Exception:
                    pass

            import edge_tts
            import utils.edge_tts_patch  # noqa: F401
            from pydub import AudioSegment
            from core.jump_rope_engine import JumpRopeEngine, _trim_silence

            events, span_dur = JumpRopeEngine.build_full_bgm_8beat_events(
                total_duration_sec=self.bgm_duration_sec,
                bpm=self.bpm,
                first_beat_sec=self.first_beat_sec,
                lang=self.lang,
                count_style=self.count_style,
                use_pre_cue=(self.intro_cue_mode != "none"),
                intro_cue_mode=self.intro_cue_mode,
            )

            count_events = [e for e in events if e.get("type") in ("count", "pre_cue") and (e.get("text") or "").strip()]
            signal_events = [e for e in events if e.get("type") == "signal_beat"]
            unique_texts: list[tuple[str, float, bool]] = []
            seen: dict[tuple[str, float], int] = {}
            for ev in count_events:
                txt = ev["text"].strip()
                slot_s = float(ev.get("grid_slot_sec", 0.5) or 0.5)
                key = (txt, round(slot_s, 3))
                if key not in seen:
                    seen[key] = len(unique_texts)
                    unique_texts.append((txt, slot_s, bool(ev.get("force_en", False))))

            if "인준" in self.voice_name:
                ko_voice, en_voice = "ko-KR-InJoonNeural", "en-US-GuyNeural"
            elif "현수" in self.voice_name:
                ko_voice, en_voice = "ko-KR-HyunsuMultilingualNeural", "en-US-GuyNeural"
            else:
                ko_voice, en_voice = "ko-KR-SunHiNeural", "en-US-JennyNeural"

            cnt_rate = (
                "+34%" if self.bpm >= 146
                else ("+26%" if self.bpm >= 130 else ("+18%" if self.bpm >= 114 else "+10%"))
            )

            os.makedirs(os.path.join("projects", "temp_tts"), exist_ok=True)
            cache_paths: dict[tuple[str, float], tuple[str, float]] = {}

            async def _synth_all():
                total_u = max(1, len(unique_texts))
                for i, (txt, slot_s, force_en) in enumerate(unique_texts):
                    target_voice = en_voice if (self.lang != "kr" or force_en) else ko_voice
                    tmp_mp3 = os.path.join("projects", "temp_tts", f"bgm8_{uuid.uuid4().hex[:8]}.mp3")
                    out_wav = tmp_mp3.replace(".mp3", ".wav")
                    ok = False
                    for attempt in range(3):
                        try:
                            comm = edge_tts.Communicate(txt, target_voice, rate=cnt_rate)
                            await comm.save(tmp_mp3)
                            if os.path.exists(tmp_mp3) and os.path.getsize(tmp_mp3) > 100:
                                seg = AudioSegment.from_file(tmp_mp3)
                                seg = _trim_silence(seg, threshold=-40.0, lead_pad_ms=10, trail_pad_ms=20)
                                max_ms = int(round(slot_s * 1000.0 * 0.94))
                                if max_ms >= 140 and len(seg) > max_ms:
                                    ratio = min(1.22, len(seg) / float(max_ms))
                                    if ratio > 1.01:
                                        orig_sr = seg.frame_rate
                                        seg = seg._spawn(
                                            seg.raw_data,
                                            overrides={"frame_rate": int(round(orig_sr * ratio))},
                                        ).set_frame_rate(orig_sr)
                                    if len(seg) > max_ms:
                                        seg = seg[:max_ms].fade_out(min(25, len(seg) // 4))
                                seg.export(out_wav, format="wav")
                                cache_paths[(txt, round(slot_s, 3))] = (out_wav, round(len(seg) / 1000.0, 2))
                                ok = True
                                break
                        except Exception:
                            if attempt < 2:
                                await asyncio.sleep(0.3)
                        finally:
                            if os.path.exists(tmp_mp3):
                                try:
                                    os.remove(tmp_mp3)
                                except Exception:
                                    pass
                    if not ok and sys.platform == "win32":
                        pass
                    self.progress.emit(10 + int(65 * (i + 1) / total_u), f"구령 음성 준비 중... ({i + 1}/{total_u})")

            if unique_texts:
                asyncio.run(_synth_all())

            if count_events and not cache_paths:
                raise RuntimeError(
                    "구령 음성(TTS) 합성에 실패했습니다. 인터넷 연결 상태를 확인한 뒤 다시 시도해 주세요."
                )

            clips_out: list[dict] = []
            for ev in count_events:
                txt = ev["text"].strip()
                slot_s = float(ev.get("grid_slot_sec", 0.5) or 0.5)
                entry = cache_paths.get((txt, round(slot_s, 3)))
                if not entry:
                    continue
                wav_p, dur_s = entry
                clips_out.append({
                    "text": txt,
                    "file": wav_p,
                    "time": round(self.bgm_clip_time + float(ev["time"]), 3),
                    "track": int(ev.get("track", 3)),
                    "duration": dur_s,
                    "vol": 1.5,
                })

            if signal_events:
                sig_wavs = JumpRopeEngine.ensure_beat_signal_wavs(os.path.join("projects", "temp_tts"))
                sig_durs: dict[str, float] = {}
                for t_key, w_path in sig_wavs.items():
                    try:
                        sig_durs[t_key] = round(len(AudioSegment.from_file(w_path)) / 1000.0, 3)
                    except Exception:
                        sig_durs[t_key] = 0.06
                for ev in signal_events:
                    tone = ev.get("signal_tone", "tick")
                    w_path = sig_wavs.get(tone) or sig_wavs.get("tick", "")
                    if not w_path or not os.path.exists(w_path):
                        continue
                    clips_out.append({
                        "text": ev.get("text") or "🔔",
                        "file": w_path,
                        "time": round(self.bgm_clip_time + float(ev["time"]), 3),
                        "track": 3,
                        "duration": sig_durs.get(tone, 0.06),
                        "vol": 0.0,
                    })

            beat_start_sec = next(
                (float(e["time"]) for e in events if e.get("beat_active")),
                self.first_beat_sec,
            )
            if self.add_beat_guide:
                self.progress.emit(85, "4/4 리듬 비트 가이드 생성 중...")
                beat_start_ms = max(0, int(round(beat_start_sec * 1000)))
                total_ms = int(round(self.bgm_duration_sec * 1000))
                span_ms = max(500, total_ms - beat_start_ms)
                beat_seg = JumpRopeEngine.synthesize_beat_guide(
                    total_duration_ms=span_ms,
                    beat_windows=[(0, span_ms, self.bpm)],
                    default_bpm=self.bpm,
                    gain_db=-9.0,
                )
                beat_wav = os.path.join("projects", "temp_tts", f"bgm8_beat_{uuid.uuid4().hex[:6]}.wav")
                beat_seg.export(beat_wav, format="wav")
                clips_out.append({
                    "text": f"🥁 4/4 리듬 비트 ({self.bpm} BPM)",
                    "file": beat_wav,
                    "time": round(self.bgm_clip_time + beat_start_sec, 3),
                    "track": 4,
                    "duration": round(len(beat_seg) / 1000.0, 2),
                    "vol": 0.0,
                })

            self.progress.emit(100, "완료!")
            self.finished_ok.emit({
                "clips": clips_out,
                "bpm": self.bpm,
                "count_clips": sum(1 for c in clips_out if c["track"] == 3),
                "bgm_duration": self.bgm_duration_sec,
                "beat_start_sec": round(beat_start_sec, 2),
                "intro_cue_mode": self.intro_cue_mode,
            })
        except Exception as exc:
            self.failed.emit(str(exc))


class BgmEightBeatDialog(QDialog):
    """Analyzes a BGM clip's tempo & generates synced 8-beat counting from a user-chosen start position."""

    def __init__(self, bgm_clip: AudioClipItem, playhead_time: float = 0.0, parent=None):
        super().__init__(parent)
        self.bgm_clip = bgm_clip
        self.playhead_time = max(0.0, float(playhead_time))
        self.generated_result: dict | None = None
        self._probe_worker: _BgmProbeWorker | None = None
        self._worker: BgmEightBeatWorker | None = None
        self._detected_fb: float = 0.0
        self._user_set_start: bool = False

        max_start = max(10.0, round(bgm_clip.duration_sec - 0.5, 2))
        self._rel_playhead = max(0.0, min(max_start, round(self.playhead_time - bgm_clip.time_sec, 2)))

        self.setWindowTitle("🥁 BGM 속도에 맞춰 끝까지 8박자 구령 넣기")
        self.resize(520, 420)

        root = QVBoxLayout(self)
        root.setSpacing(10)

        info_lbl = QLabel(
            f"🎵 대상 음원: <b>{bgm_clip.text}</b><br>"
            f"⏱️ 배치 구간: {bgm_clip.time_sec:.1f}초 ~ {bgm_clip.time_sec + bgm_clip.duration_sec:.1f}초 "
            f"(총 <b>{bgm_clip.duration_sec:.1f}초</b> 끝까지 채움)"
        )
        info_lbl.setWordWrap(True)
        root.addWidget(info_lbl)

        self.lbl_detect = QLabel("🔍 음악 템포(BPM) · 첫 박자 자동 분석 중...")
        self.lbl_detect.setStyleSheet("color: #0284c7; font-weight: bold;")
        root.addWidget(self.lbl_detect)

        form = QGridLayout()
        form.setSpacing(8)

        form.addWidget(QLabel("음악 속도 (BPM):"), 0, 0)
        self.spin_bpm = QSpinBox()
        self.spin_bpm.setRange(70, 180)
        self.spin_bpm.setValue(120)
        self.spin_bpm.setSuffix(" BPM")
        self.spin_bpm.valueChanged.connect(self._update_schedule_preview)
        form.addWidget(self.spin_bpm, 0, 1)

        form.addWidget(QLabel("8박자 시작 위치 (초):"), 1, 0)
        start_row = QHBoxLayout()
        start_row.setContentsMargins(0, 0, 0, 0)
        start_row.setSpacing(5)
        self.spin_first_beat = QDoubleSpinBox()
        self.spin_first_beat.setRange(0.0, max_start)
        self.spin_first_beat.setDecimals(2)
        self.spin_first_beat.setSingleStep(0.10)
        self.spin_first_beat.setValue(0.0)
        self.spin_first_beat.setSuffix(" 초")
        if self._rel_playhead >= 0.5:
            self.spin_first_beat.setValue(self._rel_playhead)
            self._user_set_start = True
        self.spin_first_beat.valueChanged.connect(self._on_manual_start_changed)

        self.btn_use_playhead = QPushButton(f"📍 빨간선({self._rel_playhead:.2f}초)")
        self.btn_use_playhead.setToolTip("타임라인의 현재 빨간선 위치를 8박자 시작 위치로 바로 적용합니다.")
        self.btn_use_playhead.setStyleSheet(
            "QPushButton { background-color: #1e3a8a; color: #dbeafe; border: 1px solid #3b82f6;"
            " border-radius: 4px; padding: 4px 8px; font-size: 11px; font-weight: bold; }"
            "QPushButton:hover { background-color: #2563eb; color: white; }"
        )
        self.btn_use_playhead.clicked.connect(self._apply_playhead_start)

        self.btn_use_detected_fb = QPushButton("⚡ 감지 첫박자")
        self.btn_use_detected_fb.setEnabled(False)
        self.btn_use_detected_fb.setToolTip("BGM에서 자동 감지된 첫 박자 위치로 되돌립니다.")
        self.btn_use_detected_fb.setStyleSheet(
            "QPushButton { background-color: #334155; color: #f8fafc; border: 1px solid #475569;"
            " border-radius: 4px; padding: 4px 8px; font-size: 11px; }"
            "QPushButton:hover { background-color: #475569; }"
            "QPushButton:disabled { color: #64748b; }"
        )
        self.btn_use_detected_fb.clicked.connect(self._apply_detected_fb)

        start_row.addWidget(self.spin_first_beat, 1)
        start_row.addWidget(self.btn_use_playhead)
        start_row.addWidget(self.btn_use_detected_fb)
        form.addLayout(start_row, 1, 1)

        form.addWidget(QLabel("시작 전 준비 멘트:"), 2, 0)
        self.combo_intro_cue = QComboBox()
        from core.jump_rope_engine import JR_COUNT_STYLES, JR_INTRO_CUE_MODES
        for ik, ilbl in JR_INTRO_CUE_MODES.items():
            self.combo_intro_cue.addItem(ilbl, ik)
        self.combo_intro_cue.currentIndexChanged.connect(self._update_schedule_preview)
        form.addWidget(self.combo_intro_cue, 2, 1)

        form.addWidget(QLabel("구령 언어:"), 3, 0)
        self.combo_lang = QComboBox()
        self.combo_lang.addItem("한국어 (하나, 둘! · 셋, 넷!)", "kr")
        self.combo_lang.addItem("영어 (One, two! · Three, four!)", "en_only_1")
        self.combo_lang.currentIndexChanged.connect(self._update_schedule_preview)
        form.addWidget(self.combo_lang, 3, 1)

        form.addWidget(QLabel("구령 스타일:"), 4, 0)
        self.combo_style = QComboBox()
        for k, lbl in JR_COUNT_STYLES.items():
            self.combo_style.addItem(lbl, k)
        self.combo_style.currentIndexChanged.connect(self._update_schedule_preview)
        form.addWidget(self.combo_style, 4, 1)

        form.addWidget(QLabel("목소리 (화자):"), 5, 0)
        self.combo_voice = QComboBox()
        self.combo_voice.addItems([
            "선히 (한국어 여성 · 추천)",
            "인준 (한국어 남성)",
            "현수 (한국어 남성 · 다국어)",
        ])
        form.addWidget(self.combo_voice, 5, 1)

        root.addLayout(form)

        self.lbl_schedule_preview = QLabel("")
        self.lbl_schedule_preview.setWordWrap(True)
        self.lbl_schedule_preview.setStyleSheet(
            "background-color: #0f172a; color: #fde68a; border: 1px solid #f59e0b;"
            " border-radius: 5px; padding: 6px 8px; font-size: 11px; font-weight: bold;"
        )
        root.addWidget(self.lbl_schedule_preview)

        self.chk_beat_guide = QCheckBox("🥁 트랙 5에 4/4 리듬 비트(드럼)도 함께 넣기")
        self.chk_beat_guide.setChecked(True)
        root.addWidget(self.chk_beat_guide)

        self.chk_clear_t4 = QCheckBox("🧹 기존 트랙 4(구령·박자) 비우고 새로 넣기")
        self.chk_clear_t4.setChecked(True)
        root.addWidget(self.chk_clear_t4)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        root.addWidget(self.progress)

        btn_row = QHBoxLayout()
        btn_cancel = QPushButton("취소")
        btn_cancel.clicked.connect(self.reject)
        self.btn_run = QPushButton("🚀 브금 끝까지 8박자 넣기")
        self.btn_run.setStyleSheet("background-color: #4f46e5; color: white; font-weight: bold; padding: 8px 14px; border-radius: 5px;")
        self.btn_run.clicked.connect(self._start_build)
        btn_row.addStretch(1)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(self.btn_run)
        root.addLayout(btn_row)

        self._update_schedule_preview()

        # Launch async BPM detection
        self._probe_worker = _BgmProbeWorker(bgm_clip.file_path, parent=self)
        self._probe_worker.finished_probe.connect(self._on_probe_done)
        self._probe_worker.start()

    def _on_manual_start_changed(self, _val: float):
        self._user_set_start = True
        self._update_schedule_preview()

    def _apply_playhead_start(self):
        self._user_set_start = True
        self.spin_first_beat.setValue(self._rel_playhead)
        self._update_schedule_preview()

    def _apply_detected_fb(self):
        self._user_set_start = True
        self.spin_first_beat.setValue(self._detected_fb)
        self._update_schedule_preview()

    def _update_schedule_preview(self):
        bpm = max(70, int(self.spin_bpm.value()))
        beat_sec = 60.0 / bpm
        start_s = float(self.spin_first_beat.value())
        intro = self.combo_intro_cue.currentData() or "ready"
        is_en = (self.combo_lang.currentData() or "kr") != "kr"
        if intro == "none":
            if start_s > 0.05:
                msg = f"💡 미리보기: 0.0초~{start_s:.1f}초 음악 리듬만 ➔ {start_s:.1f}초부터 바로 8박자 시작!"
            else:
                msg = f"💡 미리보기: {start_s:.1f}초부터 예비 멘트 없이 바로 8박자 시작!"
        elif intro in ("ready", "ready_go"):
            cue_lbl = ("Ready!" if is_en else "준비!") if intro == "ready" else ("Ready, go!" if is_en else "준비, 시작!")
            pre_slot = 2.0 * beat_sec
            if start_s >= pre_slot:
                cue_t = start_s - pre_slot
                msg = f"💡 미리보기: 0.0초~{cue_t:.1f}초 리듬만 ➔ {cue_t:.1f}초 [{cue_lbl}] ➔ {start_s:.1f}초부터 8박자(띠·삐) 시작!"
            else:
                b1_t = start_s + pre_slot
                msg = f"💡 미리보기: {start_s:.1f}초 [{cue_lbl}] ➔ {b1_t:.1f}초부터 8박자(띠·삐) 시작!"
        else:
            cue_lbl = "5, 6, 7, 8!" if is_en else "다섯, 여섯, 일곱, 여덟!"
            pre_slot = 4.0 * beat_sec
            if start_s >= pre_slot:
                cue_t = start_s - pre_slot
                msg = f"💡 미리보기: 0.0초~{cue_t:.1f}초 리듬만 ➔ {cue_t:.1f}초 [{cue_lbl}] ➔ {start_s:.1f}초부터 8박자 시작!"
            else:
                b1_t = start_s + pre_slot
                msg = f"💡 미리보기: {start_s:.1f}초 [{cue_lbl}] ➔ {b1_t:.1f}초부터 8박자 시작!"
        self.lbl_schedule_preview.setText(msg)

    def _on_probe_done(self, info: dict):
        bpm = info.get("bpm")
        fb = float(info.get("first_beat_sec", 0.0) or 0.0)
        if bpm is not None:
            self.spin_bpm.setValue(max(70, min(180, int(bpm))))
            self._detected_fb = max(0.0, min(self.spin_first_beat.maximum(), round(fb, 2)))
            self.btn_use_detected_fb.setText(f"⚡ 첫박자({self._detected_fb:.2f}초)")
            self.btn_use_detected_fb.setEnabled(True)
            if not self._user_set_start:
                self.spin_first_beat.blockSignals(True)
                self.spin_first_beat.setValue(self._detected_fb)
                self.spin_first_beat.blockSignals(False)
            self.lbl_detect.setText(f"✅ 감지 완료: 약 {self.spin_bpm.value()} BPM · 감지 첫 박자 {self._detected_fb:.2f}초")
            self.lbl_detect.setStyleSheet("color: #16a34a; font-weight: bold;")
            self._update_schedule_preview()
        else:
            self.lbl_detect.setText("⚠️ 자동 감지 실패 — 아래 BPM과 시작 위치를 직접 맞춰주세요 (기본 120 BPM)")
            self.lbl_detect.setStyleSheet("color: #d97706; font-weight: bold;")

    def _start_build(self):
        self.btn_run.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setValue(5)
        self._worker = BgmEightBeatWorker(
            bgm_clip_time=self.bgm_clip.time_sec,
            bgm_duration_sec=self.bgm_clip.duration_sec,
            bpm=self.spin_bpm.value(),
            first_beat_sec=self.spin_first_beat.value(),
            lang=self.combo_lang.currentData() or "kr",
            count_style=self.combo_style.currentData() or "groovy_phrase",
            voice_name=self.combo_voice.currentText(),
            add_beat_guide=self.chk_beat_guide.isChecked(),
            intro_cue_mode=self.combo_intro_cue.currentData() or "ready",
            parent=self,
        )
        self._worker.progress.connect(lambda p, m: (self.progress.setValue(p), self.lbl_detect.setText(m)))
        self._worker.finished_ok.connect(self._on_done)
        self._worker.failed.connect(self._on_fail)
        self._worker.start()

    def _on_done(self, res: dict):
        res["clear_t4"] = self.chk_clear_t4.isChecked()
        res["clear_t5"] = self.chk_beat_guide.isChecked()
        self.generated_result = res
        self.accept()

    def _on_fail(self, err: str):
        self.btn_run.setEnabled(True)
        self.progress.setVisible(False)
        QMessageBox.warning(self, "생성 오류", f"8박자 구령 생성 중 오류가 발생했습니다:\n{err}")

    def closeEvent(self, event):
        for w in (self._probe_worker, self._worker):
            if w is not None and w.isRunning():
                w.wait(500)
        super().closeEvent(event)


class TrackStartOffsetDialog(QDialog):
    """Sets the starting timestamp of an entire track (or all non-BGM guidance tracks T2~T5 together)."""

    def __init__(
        self,
        track_idx: int,
        track_name: str,
        clip_count: int,
        current_start_sec: float,
        playhead_sec: float,
        has_other_guidance_tracks: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self.track_idx = int(track_idx)
        self.current_start_sec = max(0.0, float(current_start_sec))
        self.playhead_sec = max(0.0, float(playhead_sec))

        self.setWindowTitle(f"⏱️ {track_name} 시작 위치 정하기")
        self.resize(440, 235)

        root = QVBoxLayout(self)
        root.setSpacing(10)

        lbl_info = QLabel(
            f"📌 <b>{track_name}</b> (총 {clip_count}개 클립)<br>"
            f"현재 첫 클립 시작 위치: <b>{self.current_start_sec:.2f}초</b> — 모든 클립 간격을 유지한 채 한 번에 이동합니다."
        )
        lbl_info.setWordWrap(True)
        root.addWidget(lbl_info)

        row_spin = QHBoxLayout()
        row_spin.addWidget(QLabel("<b>새 시작 위치 (초):</b>"))
        self.spin_target = QDoubleSpinBox()
        self.spin_target.setRange(0.0, 36000.0)
        self.spin_target.setDecimals(2)
        self.spin_target.setSingleStep(0.10)
        self.spin_target.setSuffix(" 초")
        self.spin_target.setValue(self.current_start_sec)
        row_spin.addWidget(self.spin_target, 1)
        root.addLayout(row_spin)

        row_quick = QHBoxLayout()
        btn_ph = QPushButton(f"📍 현재 빨간선 위치 ({self.playhead_sec:.2f}초)")
        btn_ph.setStyleSheet(
            "QPushButton { background-color: #1e3a8a; color: #dbeafe; border: 1px solid #3b82f6;"
            " border-radius: 4px; padding: 5px 10px; font-weight: bold; }"
            "QPushButton:hover { background-color: #2563eb; color: white; }"
        )
        btn_ph.clicked.connect(lambda: self.spin_target.setValue(round(self.playhead_sec, 2)))

        btn_zero = QPushButton("⏮️ 0.00초로")
        btn_zero.clicked.connect(lambda: self.spin_target.setValue(0.0))
        row_quick.addWidget(btn_ph, 2)
        row_quick.addWidget(btn_zero, 1)
        root.addLayout(row_quick)

        row_nudge = QHBoxLayout()
        row_nudge.setSpacing(4)
        for delta, lbl in ((-1.0, "-1.0s"), (-0.5, "-0.5s"), (-0.1, "-0.1s"), (0.1, "+0.1s"), (0.5, "+0.5s"), (1.0, "+1.0s")):
            b = QPushButton(lbl)
            b.clicked.connect(lambda _=False, d=delta: self.spin_target.setValue(max(0.0, round(self.spin_target.value() + d, 2))))
            row_nudge.addWidget(b)
        root.addLayout(row_nudge)

        self.chk_move_guidance_group = QCheckBox(
            "🔗 BGM(T1) 제외 구령·안내·비트(T2~T5)도 같은 간격으로 함께 이동"
        )
        self.chk_move_guidance_group.setChecked(False)
        self.chk_move_guidance_group.setVisible(self.track_idx != 0 and has_other_guidance_tracks)
        root.addWidget(self.chk_move_guidance_group)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_cancel = QPushButton("취소")
        btn_cancel.clicked.connect(self.reject)
        btn_apply = QPushButton("✅ 시작 위치 적용")
        btn_apply.setStyleSheet(
            "background-color: #16a34a; color: white; font-weight: bold; padding: 7px 14px; border-radius: 5px;"
        )
        btn_apply.clicked.connect(self.accept)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_apply)
        root.addLayout(btn_row)

    def get_target_start_sec(self) -> float:
        return max(0.0, round(self.spin_target.value(), 3))

    def move_guidance_group(self) -> bool:
        return bool(self.chk_move_guidance_group.isVisible() and self.chk_move_guidance_group.isChecked())


class AudioEditorTab(QWidget):
    _BTN_TOOL_CSS = (
        "QPushButton { background-color: #1e293b; color: #cbd5e1; border: 1px solid #334155;"
        " border-radius: 4px; padding: 4px 8px; font-weight: bold; font-size: 11px; }"
        "QPushButton:hover { background-color: #334155; color: white; }"
        "QPushButton:checked { background-color: #2563eb; color: white; border-color: #60a5fa; }"
    )
    _BTN_ACTION_CSS = (
        "QPushButton { background-color: #1e293b; color: #e2e8f0; border: 1px solid #334155;"
        " border-radius: 4px; padding: 4px 8px; font-size: 11px; }"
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

        self._zoom_debounce_timer = QTimer(self)
        self._zoom_debounce_timer.setSingleShot(True)
        self._zoom_debounce_timer.setInterval(35)
        self._zoom_debounce_timer.timeout.connect(
            lambda: self.timeline_view._apply_zoom(self._pending_zoom_val)
        )
        self._pending_zoom_val = 100
        self._last_engine_busy = None

        os.makedirs("effects", exist_ok=True)
        os.makedirs(os.path.join("projects", "temp_tts"), exist_ok=True)

        self.init_ui()
        self._setup_shortcuts()

    def init_ui(self):
        # Styled speech-bubble QToolTip across the editor tab
        self.setStyleSheet(
            self.styleSheet()
            + "\nQToolTip { background-color: #0f172a; color: #f8fafc; border: 1.5px solid #fbbf24;"
            " border-radius: 6px; padding: 6px 9px; font-size: 12px; }"
        )

        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(6)

        # --- 1. 상단: 플레이어 · 편집 툴바 · 5트랙 타임라인 · 말풍선 · 인스펙터 ---
        top_widget = QWidget()
        top_layout = QVBoxLayout(top_widget)
        top_layout.setContentsMargins(0, 0, 0, 0)
        top_layout.setSpacing(4)

        # 1-1. 플레이어 & 마법사 상단 바
        player_layout = QHBoxLayout()
        player_layout.setSpacing(5)
        self.bgm_lbl = QLabel("전체 타임라인 (0.0s)")
        self.bgm_lbl.setStyleSheet("font-weight: bold; color: #38bdf8;")
        btn_bgm_load = QPushButton("🎵 오디오(BGM) 추가")
        btn_bgm_load.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_bgm_load.setToolTip("💬 배경음악(MP3/WAV)을 1번 트랙에 불러옵니다.")
        btn_bgm_load.clicked.connect(self.add_bgm_track)

        self.btn_shuttle_run = QPushButton("🏃‍♂️ 셔틀런 음원 마법사")
        self.btn_shuttle_run.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_shuttle_run.setStyleSheet(
            "QPushButton { background-color: #0284c7; color: white; font-weight: bold;"
            " padding: 6px 9px; border-radius: 4px; border: 1px solid #0369a1; }"
            "QPushButton:hover { background-color: #0369a1; }"
        )
        self.btn_shuttle_run.setToolTip("💬 실내 왕복달리기(셔틀런) 측정 음원을 자동 생성합니다.")
        self.btn_shuttle_run.clicked.connect(self.open_shuttle_run_wizard)

        self.btn_sparring = QPushButton("🥋 스파링 & 인터벌 마법사")
        self.btn_sparring.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_sparring.setStyleSheet(
            "QPushButton { background-color: #be185d; color: white; font-weight: bold;"
            " padding: 6px 9px; border-radius: 4px; border: 1px solid #9d174d; }"
            "QPushButton:hover { background-color: #9d174d; }"
        )
        self.btn_sparring.setToolTip("💬 인터벌·미트 릴레이·스파링 훈련 음원을 자동 생성합니다.")
        self.btn_sparring.clicked.connect(self.open_sparring_wizard)

        self.btn_warmup = QPushButton("🧘‍♂️ 준비운동 마법사")
        self.btn_warmup.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_warmup.setStyleSheet(
            "QPushButton { background-color: #0d9488; color: white; font-weight: bold;"
            " padding: 6px 9px; border-radius: 4px; border: 1px solid #0f766e; }"
            "QPushButton:hover { background-color: #0f766e; }"
        )
        self.btn_warmup.setToolTip("💬 준비운동·스트레칭 음원을 자동 생성합니다.")
        self.btn_warmup.clicked.connect(self.open_warmup_wizard)

        self.btn_jump_rope = QPushButton("🪢 음악줄넘기 마법사")
        self.btn_jump_rope.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_jump_rope.setStyleSheet(
            "QPushButton { background-color: #4f46e5; color: white; font-weight: bold;"
            " padding: 6px 9px; border-radius: 4px; border: 1px solid #4338ca; }"
            "QPushButton:hover { background-color: #4338ca; }"
        )
        self.btn_jump_rope.setToolTip("💬 음악줄넘기 전용 탭(급수 연습·BGM 끝까지 8박자·한/영 난이도)으로 이동합니다.")
        self.btn_jump_rope.clicked.connect(self.open_jump_rope_tab)

        self.time_lbl = QLabel("00:00.0 / 00:00.0")
        self.time_lbl.setFixedWidth(116)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.slider.sliderPressed.connect(self.on_slider_pressed)
        self.slider.sliderMoved.connect(self.on_slider_moved)
        self.slider.sliderReleased.connect(self.on_slider_released)
        self.slider.actionTriggered.connect(self.on_slider_action)

        self.btn_play = QPushButton("▶️ 재생")
        self.btn_pause = QPushButton("⏸️ 일시정지")
        self.btn_stop = QPushButton("⏹️ 처음으로")
        for b in (self.btn_play, self.btn_pause, self.btn_stop):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_play.setToolTip("💬 현재 빨간선 위치부터 재생 (단축키: Space)")
        self.btn_pause.setToolTip("💬 일시정지 (단축키: Space)")
        self.btn_stop.setToolTip("💬 처음으로 이동 (단축키: Home)")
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

        # 1-2. 직관적 DAW 편집 툴바 (핵심 기능 + 말풍선 툴팁 + 정밀 이동 + 단축키 설명서)
        toolbar_frame = QFrame()
        toolbar_frame.setStyleSheet(
            "QFrame { background-color: #0f172a; border: 1px solid #334155; border-radius: 6px; }"
        )
        toolbar_lay = QHBoxLayout(toolbar_frame)
        toolbar_lay.setContentsMargins(6, 4, 6, 4)
        toolbar_lay.setSpacing(4)

        self.btn_tool_select = QPushButton("🖱️ 선택 (V)")
        self.btn_tool_select.setCheckable(True)
        self.btn_tool_select.setChecked(True)
        self.btn_tool_select.setStyleSheet(self._BTN_TOOL_CSS)
        self.btn_tool_select.setToolTip("💬 선택·이동 도구 (V)\n클립 드래그(트랙 이동 포함) 및 양끝 길이 조절")

        self.btn_tool_razor = QPushButton("✂️ 가위 (C)")
        self.btn_tool_razor.setCheckable(True)
        self.btn_tool_razor.setStyleSheet(self._BTN_TOOL_CSS)
        self.btn_tool_razor.setToolTip("💬 가위 도구 (C)\n확대하지 않아도 클립 위를 클릭하면 그 지점에서 즉시 자릅니다.")

        self.btn_tool_lock = QPushButton("🔒 잠금")
        self.btn_tool_lock.setCheckable(True)
        self.btn_tool_lock.setStyleSheet(self._BTN_TOOL_CSS)
        self.btn_tool_lock.setToolTip("💬 클립 잠금\n클립 실수 이동을 막고 클릭 시 빨간선만 이동합니다.")
        self.cb_lock_clips = self.btn_tool_lock

        self.btn_tool_select.clicked.connect(lambda: self._on_tool_button_clicked("select"))
        self.btn_tool_razor.clicked.connect(lambda: self._on_tool_button_clicked("razor"))
        self.btn_tool_lock.clicked.connect(lambda: self._on_tool_button_clicked("lock" if self.btn_tool_lock.isChecked() else "select"))

        self.btn_split_ph = QPushButton("✂️ 자르기 (Ctrl+B)")
        self.btn_split_ph.setStyleSheet(self._BTN_ACTION_CSS)
        self.btn_split_ph.setToolTip("💬 빨간선 자르기 (Ctrl+B 또는 S)\n재생 중이거나 줌 축소 상태에서도 빨간선 위치에서 즉시 자릅니다.")
        self.btn_split_ph.clicked.connect(self.split_at_playhead)

        self.btn_delete_clip = QPushButton("🗑️ 삭제 (Ctrl+D)")
        self.btn_delete_clip.setStyleSheet(self._BTN_ACTION_CSS)
        self.btn_delete_clip.setToolTip("💬 클립 삭제 (Ctrl+D 또는 Del)\n선택한 클립을 지웁니다.")
        self.btn_delete_clip.clicked.connect(lambda: self.on_clip_delete(None))

        self.btn_ripple_del = QPushButton("⬅️ 당겨삭제")
        self.btn_ripple_del.setStyleSheet(self._BTN_ACTION_CSS)
        self.btn_ripple_del.setToolTip("💬 삭제 후 앞으로 당기기 (Shift+Del)\n선택 클립을 지우고 뒷부분을 빈 공간 없이 앞으로 당깁니다.")
        self.btn_ripple_del.clicked.connect(lambda: self.on_clip_ripple_delete(None))

        self.btn_align_zero = QPushButton("⏮️ 0초정렬")
        self.btn_align_zero.setStyleSheet(self._BTN_ACTION_CSS)
        self.btn_align_zero.setToolTip("💬 0초로 정렬\n앞부분 빈 공간을 없애 0초부터 시작하게 붙입니다.")
        self.btn_align_zero.clicked.connect(self._on_align_zero_clicked)

        self.btn_undo = QPushButton("↩️ 취소")
        self.btn_undo.setStyleSheet(self._BTN_ACTION_CSS)
        self.btn_undo.setEnabled(False)
        self.btn_undo.setToolTip("💬 실행취소 (Ctrl+Z)")

        self.btn_redo = QPushButton("↪️ 복구")
        self.btn_redo.setStyleSheet(self._BTN_ACTION_CSS)
        self.btn_redo.setEnabled(False)
        self.btn_redo.setToolTip("💬 다시실행 (Ctrl+Y)")

        self.btn_bgm_8beat = QPushButton("🥁 브금 8박자")
        self.btn_bgm_8beat.setStyleSheet(
            "QPushButton { background-color: #312e81; color: #e0e7ff; border: 1px solid #6366f1;"
            " border-radius: 4px; padding: 4px 9px; font-weight: bold; font-size: 11px; }"
            "QPushButton:hover { background-color: #4338ca; color: white; }"
        )
        self.btn_bgm_8beat.setToolTip(
            "💬 BGM 속도에 맞춰 끝까지 8박자 채우기\n트랙 1 배경음악의 BPM을 자동 감지해 곡 끝까지 8박자 구령을 배치합니다."
        )
        self.btn_bgm_8beat.clicked.connect(lambda: self.open_bgm_eight_beat_dialog(None))

        btn_nudge_back = QPushButton("◀0.1s")
        btn_nudge_back.setStyleSheet(self._BTN_ACTION_CSS)
        btn_nudge_back.setToolTip("💬 빨간선 0.1초 뒤로 미세 이동 (단축키: [ )\n확대하지 않고 정확한 자르기 위치를 맞춥니다.")
        btn_nudge_back.clicked.connect(lambda: self.nudge_playhead(-0.1))

        btn_nudge_fwd = QPushButton("0.1s▶")
        btn_nudge_fwd.setStyleSheet(self._BTN_ACTION_CSS)
        btn_nudge_fwd.setToolTip("💬 빨간선 0.1초 앞으로 미세 이동 (단축키: ] )")
        btn_nudge_fwd.clicked.connect(lambda: self.nudge_playhead(0.1))

        btn_zoom_ph = QPushButton("🔍 빨간선확대")
        btn_zoom_ph.setStyleSheet(self._BTN_ACTION_CSS)
        btn_zoom_ph.setToolTip("💬 빨간선 위치를 중심으로 한 번에 크게 확대합니다.")
        btn_zoom_ph.clicked.connect(lambda: self.timeline_view.zoom_to_playhead(180))

        self.cb_snap = QCheckBox("🧲 스냅")
        self.cb_snap.setChecked(True)
        self.cb_snap.setStyleSheet("color: #e2e8f0; font-size: 11px;")
        self.cb_snap.setToolTip("💬 자동 스냅 (Alt 누르면 임시 해제)\n클립 경계·빨간선에 맞춰 자석처럼 붙습니다.")

        btn_zoom_out = QPushButton("-")
        btn_zoom_out.setFixedWidth(22)
        btn_zoom_out.setStyleSheet(self._BTN_ACTION_CSS)
        btn_zoom_out.clicked.connect(lambda: self.zoom_slider.setValue(max(8, self.zoom_slider.value() - 20)))

        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(8, 400)
        self.zoom_slider.setValue(100)
        self.zoom_slider.setFixedWidth(82)
        self.zoom_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.zoom_slider.valueChanged.connect(self.on_zoom_changed)

        btn_zoom_in = QPushButton("+")
        btn_zoom_in.setFixedWidth(22)
        btn_zoom_in.setStyleSheet(self._BTN_ACTION_CSS)
        btn_zoom_in.clicked.connect(lambda: self.zoom_slider.setValue(min(400, self.zoom_slider.value() + 20)))

        self.btn_zoom_fit = QPushButton("맞춤")
        self.btn_zoom_fit.setStyleSheet(self._BTN_ACTION_CSS)
        self.btn_zoom_fit.setToolTip("💬 전체 클립이 한눈에 보이도록 맞춤 (단축키: 0)")

        self.btn_shortcut_guide = QPushButton("⌨️ 단축키")
        self.btn_shortcut_guide.setStyleSheet(
            "QPushButton { background-color: #1e293b; color: #fde047; border: 1px solid #f59e0b;"
            " border-radius: 4px; padding: 4px 8px; font-weight: bold; font-size: 11px; }"
            "QPushButton:hover { background-color: #334155; }"
        )
        self.btn_shortcut_guide.setToolTip("💬 단축키 설명서 열기 (F1)")
        self.btn_shortcut_guide.clicked.connect(self.show_shortcut_guide)

        self.btn_bubble_toggle = QPushButton("💬")
        self.btn_bubble_toggle.setCheckable(True)
        self.btn_bubble_toggle.setChecked(True)
        self.btn_bubble_toggle.setFixedWidth(26)
        self.btn_bubble_toggle.setStyleSheet(self._BTN_TOOL_CSS)
        self.btn_bubble_toggle.setToolTip("💬 상단 말풍선 가이드 켜기/끄기")

        for b in (
            self.btn_tool_select, self.btn_tool_razor, self.btn_tool_lock,
            self.btn_split_ph, self.btn_delete_clip, self.btn_ripple_del,
            self.btn_align_zero, self.btn_undo, self.btn_redo, self.btn_bgm_8beat,
            btn_nudge_back, btn_nudge_fwd, btn_zoom_ph, btn_zoom_out,
            btn_zoom_in, self.btn_zoom_fit, self.btn_shortcut_guide, self.btn_bubble_toggle,
            self.cb_snap,
        ):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        toolbar_lay.addWidget(self.btn_tool_select)
        toolbar_lay.addWidget(self.btn_tool_razor)
        toolbar_lay.addWidget(self.btn_tool_lock)
        toolbar_lay.addWidget(self._make_vsep())
        toolbar_lay.addWidget(self.btn_split_ph)
        toolbar_lay.addWidget(self.btn_delete_clip)
        toolbar_lay.addWidget(self.btn_ripple_del)
        toolbar_lay.addWidget(self.btn_align_zero)
        toolbar_lay.addWidget(self._make_vsep())
        toolbar_lay.addWidget(self.btn_undo)
        toolbar_lay.addWidget(self.btn_redo)
        toolbar_lay.addWidget(self._make_vsep())
        toolbar_lay.addWidget(self.btn_bgm_8beat)
        toolbar_lay.addWidget(self._make_vsep())
        toolbar_lay.addWidget(btn_nudge_back)
        toolbar_lay.addWidget(btn_nudge_fwd)
        toolbar_lay.addWidget(btn_zoom_ph)
        toolbar_lay.addStretch(1)
        toolbar_lay.addWidget(self.cb_snap)
        toolbar_lay.addWidget(btn_zoom_out)
        toolbar_lay.addWidget(self.zoom_slider)
        toolbar_lay.addWidget(btn_zoom_in)
        toolbar_lay.addWidget(self.btn_zoom_fit)
        toolbar_lay.addWidget(self.btn_shortcut_guide)
        toolbar_lay.addWidget(self.btn_bubble_toggle)
        top_layout.addWidget(toolbar_frame)

        # 1-2b. 상황별 말풍선 가이드 배너 (접고 닫기 가능)
        self.bubble_banner = QFrame()
        self.bubble_banner.setFixedHeight(26)
        self.bubble_banner.setStyleSheet(
            "QFrame { background-color: #1e293b; border: 1px solid #f59e0b; border-radius: 5px; }"
        )
        bb_lay = QHBoxLayout(self.bubble_banner)
        bb_lay.setContentsMargins(8, 0, 6, 0)
        bb_lay.setSpacing(6)
        self.lbl_bubble_text = QLabel(
            "💬 말풍선 팁: 재생 중에도 [Ctrl+B]로 즉시 자르고, [Ctrl+D]로 지우며, [ [ / ] ]로 확대 없이 0.1초씩 정밀 조정할 수 있어요!"
        )
        self.lbl_bubble_text.setStyleSheet("color: #fde68a; font-size: 11px; border: none;")
        btn_bb_close = QPushButton("✕")
        btn_bb_close.setFixedSize(16, 16)
        btn_bb_close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_bb_close.setStyleSheet(
            "QPushButton { background: transparent; color: #94a3b8; border: none; font-size: 11px; font-weight: bold; }"
            "QPushButton:hover { color: #f87171; }"
        )
        btn_bb_close.clicked.connect(lambda: self.btn_bubble_toggle.setChecked(False))
        bb_lay.addWidget(self.lbl_bubble_text, 1)
        bb_lay.addWidget(btn_bb_close)
        self.btn_bubble_toggle.toggled.connect(self.bubble_banner.setVisible)
        top_layout.addWidget(self.bubble_banner)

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
            "💡 팁: 클립 양끝 드래그 길이조절 · 더블클릭 빨간선 이동 · Ctrl+B 자르기 · Ctrl+D 삭제 · Space 재생 · Ctrl+Z 실행취소"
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

        # Multi-clip group start-position inspector (shown when 2+ clips or a whole track is selected)
        self.multi_inspector_controls = QWidget()
        self.multi_inspector_controls.setStyleSheet(
            "QWidget { background: transparent; border: none; }"
            "QDoubleSpinBox { background-color: #1e293b; color: #f8fafc; border: 1px solid #475569;"
            " border-radius: 4px; padding: 2px 4px; font-weight: bold; }"
            "QDoubleSpinBox:focus { border-color: #38bdf8; }"
        )
        mc_lay = QHBoxLayout(self.multi_inspector_controls)
        mc_lay.setContentsMargins(0, 0, 0, 0)
        mc_lay.setSpacing(6)

        self.lbl_multi_sel = QLabel("")
        self.lbl_multi_sel.setStyleSheet("color: #38bdf8; font-weight: bold; font-size: 12px;")

        lbl_mstart = QLabel("시작 위치:")
        lbl_mstart.setStyleSheet("color: #cbd5e1; font-size: 11px;")
        self.spin_multi_start = QDoubleSpinBox()
        self.spin_multi_start.setRange(0.0, 36000.0)
        self.spin_multi_start.setDecimals(2)
        self.spin_multi_start.setSingleStep(0.1)
        self.spin_multi_start.setSuffix("s")
        self.spin_multi_start.setFixedWidth(84)

        self.btn_multi_apply = QPushButton("적용")
        self.btn_multi_apply.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_multi_apply.setStyleSheet(
            "QPushButton { background-color: #16a34a; color: white; border: none;"
            " border-radius: 4px; padding: 4px 9px; font-size: 11px; font-weight: bold; }"
            "QPushButton:hover { background-color: #15803d; }"
        )
        self.btn_multi_apply.clicked.connect(self._on_multi_start_apply)

        self.btn_multi_to_ph = QPushButton("📍 빨간선으로")
        self.btn_multi_to_ph.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_multi_to_ph.setToolTip("선택된 모든 클립의 첫 시작을 현재 빨간선 위치로 한 번에 이동합니다.")
        self.btn_multi_to_ph.setStyleSheet(
            "QPushButton { background-color: #1e3a8a; color: #dbeafe; border: 1px solid #3b82f6;"
            " border-radius: 4px; padding: 4px 8px; font-size: 11px; font-weight: bold; }"
            "QPushButton:hover { background-color: #2563eb; color: white; }"
        )
        self.btn_multi_to_ph.clicked.connect(self._on_multi_to_playhead)

        mc_lay.addWidget(self.lbl_multi_sel)
        mc_lay.addWidget(lbl_mstart)
        mc_lay.addWidget(self.spin_multi_start)
        mc_lay.addWidget(self.btn_multi_apply)
        mc_lay.addWidget(self.btn_multi_to_ph)
        for delta, lbl in ((-0.5, "◀0.5s"), (-0.1, "◀0.1s"), (0.1, "0.1s▶"), (0.5, "0.5s▶")):
            b_nudge = QPushButton(lbl)
            b_nudge.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b_nudge.setStyleSheet(self._BTN_ACTION_CSS)
            b_nudge.clicked.connect(lambda _=False, d=delta: self._on_multi_nudge(d))
            mc_lay.addWidget(b_nudge)
        mc_lay.addStretch(1)
        self.multi_inspector_controls.setVisible(False)
        insp_lay.addWidget(self.multi_inspector_controls, stretch=1)
        top_layout.addWidget(inspector_frame)

        # 시그널 연결
        self.cb_snap.toggled.connect(self.timeline_view.set_snap_enabled)
        self.btn_undo.clicked.connect(self.timeline_view.undo)
        self.btn_redo.clicked.connect(self.timeline_view.redo)
        self.btn_zoom_fit.clicked.connect(self.timeline_view.fit_to_view)

        self.track_header.mixSettingsChanged.connect(self.trigger_auto_mix)
        self.track_header.trackClearRequested.connect(self.timeline_view.clear_track)
        self.track_header.trackSelectAllRequested.connect(self.on_select_track_clips)
        self.track_header.trackSetStartRequested.connect(self.open_track_start_dialog)

        self.timeline_view.playheadDisplayChanged.connect(self.track_header.set_playhead_display)
        self.timeline_view.historyChanged.connect(self._on_history_changed)
        self.timeline_view.selectionInfoChanged.connect(self._refresh_inspector)
        self.timeline_view.toolModeChanged.connect(self._sync_tool_buttons)
        self.timeline_view.zoomChanged.connect(self._sync_zoom_slider)
        self.timeline_view.playPauseRequested.connect(self.toggle_play_pause)
        self.timeline_view.bgmEightBeatRequested.connect(self.open_bgm_eight_beat_dialog)
        self.timeline_view.trackSelectAllRequested.connect(self.on_select_track_clips)
        self.timeline_view.trackSetStartRequested.connect(self.open_track_start_dialog)
        self.timeline_view.trackMoveToPlayheadRequested.connect(self.on_move_track_to_playhead)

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

        # --- 2. 하단: 보관함 및 빠른 TTS 생성기 (목소리 · 속도 조절 지원) ---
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

        gen_group = QGroupBox("✍️ 즉시 TTS 만들기 (목소리 · 속도 선택)")
        gen_layout = QVBoxLayout()
        gen_layout.setSpacing(5)

        # Quick Voice & Speed controls (independent of Tab 1!)
        qv_row = QHBoxLayout()
        qv_row.setSpacing(6)
        qv_row.addWidget(QLabel("목소리:"))
        self.quick_voice_combo = QComboBox()
        self.quick_voice_combo.addItems([
            "선히 (한국어 여성 · 추천)",
            "인준 (한국어 남성)",
            "현수 (한국어 남성 · 다국어)",
            "Jenny (미국 영어 여성)",
            "Guy (미국 영어 남성)",
            "1번 탭 설정 그대로 사용",
        ])
        self.quick_voice_combo.setToolTip("💬 여성/남성/영어 목소리를 바로 고를 수 있습니다.")
        qv_row.addWidget(self.quick_voice_combo, 1)

        qv_row.addWidget(QLabel("속도:"))
        self.quick_speed_slider = QSlider(Qt.Orientation.Horizontal)
        self.quick_speed_slider.setRange(6, 18)  # 0.6x ~ 1.8x
        self.quick_speed_slider.setValue(10)     # 1.0x
        self.quick_speed_slider.setFixedWidth(80)
        self.quick_speed_slider.setToolTip("💬 말하는 빠르기 조절 (0.6x ~ 1.8x)")
        self.quick_speed_lbl = QLabel("1.0x")
        self.quick_speed_lbl.setFixedWidth(34)
        self.quick_speed_slider.valueChanged.connect(
            lambda v: self.quick_speed_lbl.setText(f"{v / 10.0:.1f}x")
        )
        qv_row.addWidget(self.quick_speed_slider)
        qv_row.addWidget(self.quick_speed_lbl)
        gen_layout.addLayout(qv_row)

        self.insert_text = QTextEdit()
        self.insert_text.setPlaceholderText("여기에 멘트를 입력하세요. (예: 자리에 앉아 휴식합니다 / 준비, 시작!)")
        font = self.insert_text.font()
        font.setFamily("Apple SD Gothic Neo" if sys.platform == "darwin" else "Malgun Gothic")
        font.setPointSize(13)
        self.insert_text.setFont(font)

        self.chk_quick_auto_insert = QCheckBox("📍 생성 후 빨간선 위치(트랙 3)에 바로 배치")
        self.chk_quick_auto_insert.setChecked(True)
        self.chk_quick_auto_insert.setToolTip("💬 켜두면 음성을 만든 직후 현재 빨간선 위치에 자동으로 들어갑니다.")

        self.btn_insert = QPushButton("🎙️ TTS 생성 후 타임라인·보관함 넣기")
        self.btn_insert.setStyleSheet("background-color: #f39c12; color: white; font-weight: bold; padding: 10px;")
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
        gen_layout.addWidget(self.chk_quick_auto_insert)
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
        splitter.setSizes([505, 185])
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

    def _setup_shortcuts(self):
        # Ctrl-modified & F1 shortcuts work anywhere inside AudioEditorTab (won't block typing!)
        self._shortcuts = []
        bindings = [
            ("Ctrl+B", self.split_at_playhead),
            ("Ctrl+D", lambda: self.on_clip_delete(None)),
            ("Ctrl+Shift+D", lambda: self.on_clip_ripple_delete(None)),
            ("Ctrl+R", lambda: self.on_clip_duplicate(None)),
            ("F1", self.show_shortcut_guide),
        ]
        for seq, slot in bindings:
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(slot)
            self._shortcuts.append(sc)

    def keyPressEvent(self, event):
        fw = QApplication.focusWidget()
        if isinstance(fw, (QTextEdit, QLineEdit, QAbstractSpinBox)):
            super().keyPressEvent(event)
            return
        # Delegate single-key DAW shortcuts even when focus is on sliders/frames outside timeline_view
        key = event.key()
        mods = event.modifiers()
        ctrl = bool(mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier))
        if ctrl or key in (
            Qt.Key.Key_Space, Qt.Key.Key_S, Qt.Key.Key_V, Qt.Key.Key_C,
            Qt.Key.Key_Delete, Qt.Key.Key_Backspace, Qt.Key.Key_Home,
            Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_BracketLeft, Qt.Key.Key_BracketRight,
            Qt.Key.Key_Plus, Qt.Key.Key_Equal, Qt.Key.Key_Minus, Qt.Key.Key_0, Qt.Key.Key_Escape,
        ):
            self.timeline_view.keyPressEvent(event)
            if event.isAccepted():
                return
        super().keyPressEvent(event)

    @staticmethod
    def _make_vsep() -> QFrame:
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.VLine)
        sep.setStyleSheet("color: #334155;")
        return sep

    # ── 단축키 설명서 & 말풍선 & 툴바 ────────────────────────
    def show_shortcut_guide(self):
        dlg = ShortcutGuideDialog(parent=self)
        dlg.exec()

    def _set_bubble_tip(self, text: str):
        if hasattr(self, "lbl_bubble_text"):
            self.lbl_bubble_text.setText(text)

    def nudge_playhead(self, delta_sec: float):
        new_t = max(0.0, self.timeline_view.playhead_time + float(delta_sec))
        self.on_playhead_seek(new_t, True)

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
        if mode == "razor":
            self._set_bubble_tip("✂️ 가위 모드: 타임라인을 크게 확대하지 않아도 클립 위를 클릭하면 그 자리에서 바로 잘립니다!")
        elif mode == "lock":
            self._set_bubble_tip("🔒 잠금 모드: 클립이 실수로 밀리지 않고, 어디를 클릭해도 빨간선만 이동합니다.")
        else:
            self._set_bubble_tip("💬 말풍선 팁: 재생 중에도 [Ctrl+B]로 즉시 자르고, [Ctrl+D]로 지우며, [ [ / ] ]로 0.1초씩 정밀 조정할 수 있어요!")

    def _on_history_changed(self, can_undo: bool, can_redo: bool):
        self.btn_undo.setEnabled(can_undo)
        self.btn_redo.setEnabled(can_redo)

    def _sync_zoom_slider(self, pps_val: int):
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(max(8, min(400, int(pps_val))))
        self.zoom_slider.blockSignals(False)

    def on_zoom_changed(self, val):
        self._pending_zoom_val = int(val)
        if self.zoom_slider.isSliderDown():
            self._zoom_debounce_timer.start()
        else:
            self._zoom_debounce_timer.stop()
            self.timeline_view._apply_zoom(self._pending_zoom_val)

    def _refresh_inspector(self):
        sel = self.timeline_view.selected_clips()
        if len(sel) == 1:
            clip = sel[0]
            self.lbl_inspector_hint.setVisible(False)
            self.multi_inspector_controls.setVisible(False)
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
            self.lbl_inspector_hint.setVisible(False)
            self.multi_inspector_controls.setVisible(True)
            tracks = sorted({c.track_idx for c in sel})
            if len(tracks) == 1 and tracks[0] < len(TRACK_SHORT_NAMES):
                tr_tag = f" ({TRACK_SHORT_NAMES[tracks[0]]})"
            else:
                tr_tag = f" ({len(tracks)}개 트랙)"
            min_t = min(c.time_sec for c in sel)
            self.lbl_multi_sel.setText(f"선택: {len(sel)}개{tr_tag}")
            self.spin_multi_start.blockSignals(True)
            self.spin_multi_start.setValue(round(min_t, 2))
            self.spin_multi_start.blockSignals(False)
        else:
            self.inspector_controls.setVisible(False)
            self.multi_inspector_controls.setVisible(False)
            self.lbl_inspector_hint.setVisible(True)
            self.lbl_inspector_hint.setText(
                "💡 팁: 트랙 왼쪽 [전체]로 통째 드래그 · [⏱시작]으로 시작 시간 지정 · Ctrl+B 자르기 · Ctrl+D 삭제 · Ctrl+Z 실행취소"
            )

    def _on_multi_start_apply(self):
        sel = self.timeline_view.selected_clips()
        if not sel:
            return
        target = self.spin_multi_start.value()
        delta = self.timeline_view.shift_clips_to_start(sel, target, push_undo=True)
        if abs(delta) >= 1e-4:
            self._set_bubble_tip(f"⏱️ 선택된 {len(sel)}개 클립의 시작 위치를 {target:.2f}초로 이동했습니다! (Ctrl+Z로 되돌리기 가능)")

    def _on_multi_to_playhead(self):
        sel = self.timeline_view.selected_clips()
        if not sel:
            return
        ph = max(0.0, self.timeline_view.playhead_time)
        delta = self.timeline_view.shift_clips_to_start(sel, ph, push_undo=True)
        if abs(delta) >= 1e-4:
            self._set_bubble_tip(f"📍 선택된 {len(sel)}개 클립을 빨간선 위치({ph:.2f}초)로 한 번에 이동했습니다!")

    def _on_multi_nudge(self, delta_sec: float):
        sel = self.timeline_view.selected_clips()
        if not sel:
            return
        self.timeline_view.shift_clips_by_delta(sel, delta_sec, push_undo=True)

    def on_select_track_clips(self, track_idx: int, additive: bool = False):
        clips = self.timeline_view.select_track_clips(track_idx, additive=additive)
        tr_name = TRACK_SHORT_NAMES[track_idx] if track_idx < len(TRACK_SHORT_NAMES) else f"T{track_idx + 1}"
        if not clips:
            self._set_bubble_tip(f"ℹ️ {tr_name} 트랙에 선택할 클립이 없습니다.")
            return
        self._set_bubble_tip(
            f"📌 {tr_name} 클립 {len(clips)}개를 전체 선택했습니다! 아무 클립이나 좌우로 드래그하거나 아래 [시작 위치]·[📍 빨간선으로]로 한 번에 옮기세요."
        )

    def on_move_track_to_playhead(self, track_idx: int):
        clips = self.timeline_view.clips_on_track(track_idx)
        tr_name = TRACK_SHORT_NAMES[track_idx] if track_idx < len(TRACK_SHORT_NAMES) else f"T{track_idx + 1}"
        if not clips:
            self._set_bubble_tip(f"ℹ️ {tr_name} 트랙에 이동할 클립이 없습니다.")
            return
        ph = max(0.0, self.timeline_view.playhead_time)
        self.timeline_view.shift_clips_to_start(clips, ph, push_undo=True)
        self._set_bubble_tip(f"📍 {tr_name} 전체({len(clips)}개)를 빨간선 위치({ph:.2f}초)로 이동했습니다!")

    def open_track_start_dialog(self, track_idx: int):
        clips = self.timeline_view.clips_on_track(track_idx)
        tr_name = TRACK_NAMES[track_idx] if track_idx < len(TRACK_NAMES) else f"트랙 {track_idx + 1}"
        if not clips:
            QMessageBox.information(self, "클립 없음", f"{tr_name}에 배치된 클립이 없습니다.")
            return
        cur_start = min(c.time_sec for c in clips)
        other_guidance = [
            c for c in self.timeline_view.all_clips()
            if c.track_idx != 0 and c.track_idx != track_idx
        ]
        dlg = TrackStartOffsetDialog(
            track_idx=track_idx,
            track_name=tr_name,
            clip_count=len(clips),
            current_start_sec=cur_start,
            playhead_sec=self.timeline_view.playhead_time,
            has_other_guidance_tracks=len(other_guidance) > 0,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            target = dlg.get_target_start_sec()
            if dlg.move_guidance_group():
                delta = target - cur_start
                group_clips = [c for c in self.timeline_view.all_clips() if c.track_idx != 0]
                applied = self.timeline_view.shift_clips_by_delta(group_clips, delta, push_undo=True)
                self._set_bubble_tip(
                    f"🔗 BGM(T1) 제외 구령·안내·비트 {len(group_clips)}개를 {applied:+.2f}초 이동했습니다! ({tr_name} 기준 {target:.2f}초)"
                )
            else:
                self.timeline_view.shift_clips_to_start(clips, target, push_undo=True)
                self._set_bubble_tip(f"⏱️ {tr_name} 전체({len(clips)}개)의 시작 위치를 {target:.2f}초로 이동했습니다!")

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

    # ── BGM 끝까지 8박자 넣기 ──────────────────────────────
    def open_bgm_eight_beat_dialog(self, target_clip=None):
        bgm_clip = target_clip if isinstance(target_clip, AudioClipItem) else None
        if bgm_clip is None:
            sel = self.timeline_view.selected_clips()
            if sel:
                bgm_clip = sel[0]
        if bgm_clip is None:
            t1_clips = sorted(
                [c for c in self.timeline_view.all_clips() if c.track_idx == 0],
                key=lambda c: c.time_sec,
            )
            if t1_clips:
                bgm_clip = t1_clips[0]
        if bgm_clip is None:
            all_c = self.timeline_view.all_clips()
            if all_c:
                bgm_clip = max(all_c, key=lambda c: c.duration_sec)
        if bgm_clip is None or not os.path.exists(bgm_clip.file_path):
            QMessageBox.information(
                self, "배경음악(BGM) 없음",
                "먼저 [🎵 오디오(BGM) 추가]로 타임라인(트랙 1)에 음악을 불러와 주세요.",
            )
            return

        dlg = BgmEightBeatDialog(
            bgm_clip,
            playhead_time=self.timeline_view.playhead_time,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.generated_result:
            res = dlg.generated_result
            new_clips = res.get("clips", [])
            if not new_clips:
                return
            self.timeline_view.push_undo_state()
            self.timeline_view.blockSignals(True)
            try:
                if res.get("clear_t4"):
                    for c in list(self.timeline_view.all_clips()):
                        if c.track_idx == 3:
                            self.timeline_view.scene().removeItem(c)
                if res.get("clear_t5"):
                    for c in list(self.timeline_view.all_clips()):
                        if c.track_idx == 4:
                            self.timeline_view.scene().removeItem(c)
                for c in new_clips:
                    self.timeline_view._add_clip_internal(
                        text=c["text"],
                        file_path=c["file"],
                        time_sec=c["time"],
                        track_idx=c["track"],
                        duration_sec=c["duration"],
                        vol_db=c.get("vol", 0.0),
                    )
            finally:
                self.timeline_view.blockSignals(False)
            self.timeline_view._ensure_duration_for_clips()
            self.timeline_view.timelineChanged.emit()
            self.timeline_view.selectionInfoChanged.emit()
            self._set_bubble_tip(
                f"🥁 {res.get('bpm', 120)} BPM 속도로 곡 끝({res.get('bgm_duration', 0.0):.1f}초)까지 "
                f"8박자 구령 {res.get('count_clips', 0)}개를 배치했습니다!"
            )

    # ── 믹싱 & 재생 ──────────────────────────────────────────
    def _release_mixer_file(self):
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
                audio_dur = self._probe_audio_duration(self.auto_mix_path)
                self.bgm_length = audio_dur if audio_dur > 0 else self.bgm_length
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
        if not file_path or not os.path.exists(file_path):
            return 0.0
        if file_path.lower().endswith(".wav"):
            try:
                import wave
                with wave.open(file_path, "rb") as wf:
                    sr = wf.getframerate()
                    if sr > 0:
                        return float(wf.getnframes()) / float(sr)
            except Exception:
                pass
        try:
            import soundfile as sf
            info = sf.info(file_path)
            if info.samplerate > 0:
                return float(info.frames) / float(info.samplerate)
        except Exception:
            pass
        try:
            from pydub.utils import mediainfo
            info = mediainfo(file_path)
            dur = float(info.get("duration") or 0.0) if isinstance(info, dict) else 0.0
            if dur > 0:
                return dur
        except Exception:
            pass
        from pydub import AudioSegment
        return len(AudioSegment.from_file(file_path)) / 1000.0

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

    # ── 빠른 TTS 생성 (목소리 · 속도 독립 지원 + 바로 배치) ─
    def _resolve_quick_tts_config(self) -> tuple[bool, str, float]:
        """Returns (use_isolated_edge, voice_name, speed_float)."""
        v_txt = self.quick_voice_combo.currentText()
        spd = self.quick_speed_slider.value() / 10.0
        use_tab1 = "1번 탭" in v_txt
        return (not use_tab1), v_txt, spd

    def generate_tts_to_asset(self):
        text = self.insert_text.toPlainText().strip()
        if not text:
            QMessageBox.warning(self, "경고", "생성할 텍스트를 입력하세요.")
            return

        use_isolated_edge, voice_name, speed_val = self._resolve_quick_tts_config()

        tts_eng = self.main_window.tts_engine if self.main_window else None
        if not use_isolated_edge:
            if not self.main_window or not tts_eng:
                QMessageBox.warning(self, "알림", "1번 탭 TTS 엔진을 찾을 수 없습니다. 위 목소리에서 선히/인준/현수를 선택하세요.")
                return
            if tts_eng.is_busy:
                QMessageBox.warning(
                    self, "생성 불가",
                    "현재 다른 탭에서 음성을 생성하는 중입니다.\n잠시 후 다시 시도해 주세요.",
                )
                return
            speed_val = self.main_window.speed_slider.value() / 10.0
            engine_name = self.main_window.engine_combo.currentText()
            voice_name = self.main_window.voice_combo.currentText()
            tts_eng.switch_engine(engine_name)
            tts_eng.set_voice(voice_name)
            tts_eng.use_api = False

        temp_filename = f"{uuid.uuid4().hex[:8]}.wav"
        save_path = os.path.join("projects", "temp_tts", temp_filename)

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.insert_text.clearFocus()
        self.insert_text.setReadOnly(True)
        self.btn_insert.setText("⚙️ 변환 중...")

        self.tts_thread = TTSAssetThread(
            tts_engine=tts_eng,
            text=text,
            speed=speed_val,
            save_path=save_path,
            voice_name=voice_name,
            use_isolated_edge=use_isolated_edge,
        )
        self.tts_thread.finished.connect(self.on_tts_generated)
        self.tts_thread.start()

    def on_tts_generated(self, status, info, text):
        try:
            QApplication.restoreOverrideCursor()
        except Exception:
            pass
        self.insert_text.setReadOnly(False)
        self.btn_insert.setText("🎙️ TTS 생성 후 타임라인·보관함 넣기")

        if status == "success":
            disp = f"[TTS] {text}"
            self.add_asset_item(disp, info)
            self.insert_text.clear()
            if self.chk_quick_auto_insert.isChecked():
                try:
                    dur = self._probe_audio_duration(info)
                    t = max(0.0, self.timeline_view.playhead_time)
                    self.timeline_view.push_undo_state()
                    clip = self.timeline_view.add_clip(disp, info, t, 2, dur)
                    self.timeline_view._scene.clearSelection()
                    clip.setSelected(True)
                    self.timeline_view.selectionInfoChanged.emit()
                    self.bgm_lbl.setText(f"✅ 음성 생성 완료! 빨간선({t:.1f}초) 위치에 바로 들어갔습니다.")
                except Exception:
                    self.bgm_lbl.setText("✅ 음성 변환 완료! 보관함에 추가되었습니다.")
            else:
                self.bgm_lbl.setText("✅ 음성 변환 완료! 보관함에서 더블클릭해 타임라인에 넣으세요.")
        else:
            QMessageBox.warning(self, "오류", info)

    def refresh_engine_status(self):
        if not self.main_window:
            return
        engine = self.main_window.tts_engine
        is_busy = bool(engine.is_busy)
        if self._last_engine_busy == is_busy:
            return
        self._last_engine_busy = is_busy
        if is_busy:
            self.engine_status_lbl.setText("🔴 1번 탭 엔진 사용 중 (위 목소리 선택 시 즉시 생성 가능)")
            self.engine_status_lbl.setStyleSheet("color: #e74c3c; font-size: 11px; font-weight: bold;")
        else:
            self.engine_status_lbl.setText("🟢 음성 생성 준비 완료")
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
        if self.is_playing:
            live_t = max(0.0, self.play_start_offset + (time.time() - self.play_start_time))
            self.current_time = live_t
            self.timeline_view.set_playhead_time(live_t)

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
        self._set_bubble_tip(f"✂️ {ph:.2f}초 위치에서 잘랐습니다! 지울 조각을 선택한 뒤 [Ctrl+D] 또는 [⬅️ 당겨삭제]를 누르세요.")
        return True

    def on_clip_split(self, item_or_items):
        if item_or_items is None or isinstance(item_or_items, list):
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

                probed_len = self._probe_audio_duration(msg)
                self.bgm_length = probed_len if probed_len > 0 else self.bgm_length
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
                    "Ctrl+B(자르기), Ctrl+D(삭제), 양끝 드래그로 바로 손볼 수 있습니다.",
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
                    "Ctrl+B(자르기), Ctrl+D(삭제), 양끝 드래그로 바로 손볼 수 있습니다.",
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
                    "Ctrl+B(자르기), Ctrl+D(삭제), 양끝 드래그로 바로 손볼 수 있습니다.",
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
            "Ctrl+B(자르기), Ctrl+D(삭제), 양끝 드래그로 바로 손볼 수 있습니다.",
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
