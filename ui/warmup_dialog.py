"""
Warmup, Stretching & Conditioning Dialog (합기도·음악줄넘기 준비운동·스트레칭 마법사)
- Simple 3-step default view (Sport & Pattern -> Courses & 6-tier English Difficulty -> BGM & Output)
- Collapsible Detail/AI Editor panel (hidden by default, expandable on demand)
- Multi-pattern save/load/delete manager (WarmupPatternManager)
- 3 Export options: Load to DAW Timeline / Export Combined WAV or MP3 / Batch Export Folder MP3s for Scheduler
"""

import os
import sys
import re
import uuid
import copy
import json
import math
import shutil
import asyncio
from typing import Optional, Dict, Any, List

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QRadioButton, QButtonGroup, QSlider, QCheckBox, QFileDialog, QMessageBox,
    QComboBox, QProgressBar, QGroupBox, QScrollArea, QWidget, QLineEdit,
    QTextEdit, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
    QApplication, QInputDialog, QFrame, QSpinBox
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal

import edge_tts
import utils.edge_tts_patch  # Microsoft Edge-TTS 2026 엔드포인트 패치
from pydub import AudioSegment
from pydub.effects import normalize
from pydub.silence import detect_leading_silence

from core.warmup_engine import (
    WarmupEngine,
    WarmupPatternManager,
    SPORT_TYPES,
    LANGUAGE_LEVELS,
    BILINGUAL_LANGS,
    ENGLISH_ONLY_LANGS,
    WARMUP_SECTIONS,
    COUNT_TYPE_LABELS,
    LEGACY_COUNT_TYPE_MAP,
    DEFAULT_REPS_COUNT,
    REP_BASED_COUNT_TYPES,
    FOURTH_BEAT_MODES,
    FOURTH_BEAT_COUNT_TYPES,
    get_repeat_count_spec,
    BODY_GROUP_LABELS,
    CONDITIONING_RECOVERY_MODES,
    MASTER_MOVEMENTS,
    ROUTINE_PRESETS,
    START_CUES,
    END_CUES,
    normalize_lang_code,
    get_default_start_cue,
    get_english_speech_rate,
)
from core.shuttle_run_engine import ShuttleRunEngine
from core.ai_generator import (
    AIGenerator,
    extract_text_from_file,
    fetch_text_from_url,
    load_common_settings,
)
from ui.ai_settings_dialog import GlobalAISettingsDialog
from utils.effects_generator import ensure_default_effects
from utils.hangul_composer import bind_hangul_composer, compose_hangul_jamo


def _is_dark_theme() -> bool:
    try:
        app = QApplication.instance()
        if app is not None:
            return app.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except Exception:
        pass
    return False


def vol_pct_to_db(pct: int) -> float:
    if pct <= 0:
        return -60.0
    return round(20.0 * math.log10(pct / 100.0), 2)


def trim_audio_silence(
    seg: AudioSegment,
    threshold: float = -52.0,
    lead_pad_ms: int = 150,
    trail_pad_ms: int = 250,
) -> AudioSegment:
    try:
        lead = detect_leading_silence(seg, silence_threshold=threshold)
        trail = detect_leading_silence(seg.reverse(), silence_threshold=threshold)
        safe_lead = max(0, lead - lead_pad_ms)
        safe_trail = max(0, trail - trail_pad_ms)
        end_idx = max(safe_lead + 80, len(seg) - safe_trail)
        trimmed = seg[safe_lead:end_idx]
        return trimmed if len(trimmed) >= 80 else seg
    except Exception:
        return seg


def _safe_fs_name(name: str, fallback: str = "item") -> str:
    clean = re.sub(r'[\\/:*?"<>|\r\n]+', "_", (name or "").strip())
    clean = re.sub(r"\s+", "_", clean).strip("._ ")
    return (clean[:36] if clean else fallback)


class _NoWheelSpinBox(QSpinBox):
    """SpinBox that ignores mouse wheel events so scrolling the dialog never changes values accidentally."""

    def wheelEvent(self, event):
        event.ignore()


def _apply_fourth_btn_style(btn: QPushButton, students_only: bool) -> None:
    if students_only:
        btn.setText("🙋회원")
        btn.setToolTip("봇은 하나·둘·셋만 하고 4번째 숫자(하나~열)는 아이들(회원)만 외치기 · 클릭 시 '봇 함께'로 전환")
        btn.setStyleSheet(
            "QPushButton { background-color: #2563eb; color: white; font-weight: bold; "
            "border: 1px solid #1d4ed8; border-radius: 4px; padding: 2px 4px; font-size: 11px; }"
            "QPushButton:hover { background-color: #1d4ed8; }"
        )
    else:
        dark = _is_dark_theme()
        btn.setText("🤖함께")
        btn.setToolTip("봇이 4번째 숫자(하나~열)까지 함께 구령 · 클릭 시 '아이들만'으로 전환")
        btn.setStyleSheet(
            "QPushButton { background-color: #334155; color: #f8fafc; font-weight: bold; "
            "border: 1px solid #64748b; border-radius: 4px; padding: 2px 4px; font-size: 11px; }"
            "QPushButton:hover { background-color: #475569; }"
            if dark
            else "QPushButton { background-color: #f1f5f9; color: #1e293b; font-weight: bold; "
                 "border: 1px solid #cbd5e1; border-radius: 4px; padding: 2px 4px; font-size: 11px; }"
                 "QPushButton:hover { background-color: #e2e8f0; }"
        )


class WarmupSynthThread(QThread):
    """
    준비운동 음성 합성 & BGM 믹싱 워커 스레드.
    - 한/영 혼합 문장 자동 분할 합성 (한국어 화자 + 미국 원어민 영어 화자 교차 합성)
    - export_mode='combined': 통음원 WAV + 타임라인 클립 생성
    - export_mode='folder_mp3': 섹션별 하위 폴더에 동작별 개별 MP3(BGM 믹싱 옵션 포함) 일괄 생성
    """

    progress = pyqtSignal(int, str)
    finished = pyqtSignal(bool, str, dict)

    _EN_SPLIT_RE = re.compile(
        r"([A-Za-z][A-Za-z0-9'\-\.,!\?\s]*[A-Za-z!\?]|[A-Za-z]{2,})"
    )

    def __init__(self, params: Dict[str, Any], bgm_paths: List[str], tts_engine=None):
        super().__init__()
        self.params = params
        self.bgm_paths = list(bgm_paths or [])
        self.tts_engine = tts_engine

    async def _synth_single_edge(
        self,
        text: str,
        voice: str,
        out_wav: str,
        rate: str = "+0%",
        tight_trim: bool = False,
    ) -> bool:
        tts_text = re.sub(r"\.{2,}", ", ", (text or "").strip())
        tmp_mp3 = out_wav.replace(".wav", f"_{uuid.uuid4().hex[:5]}.mp3")
        lead_pad = 20 if tight_trim else 120
        trail_pad = 35 if tight_trim else 200
        for attempt in range(3):
            try:
                comm = edge_tts.Communicate(tts_text, voice, rate=rate)
                await comm.save(tmp_mp3)
                if os.path.exists(tmp_mp3) and os.path.getsize(tmp_mp3) > 100:
                    seg = AudioSegment.from_file(tmp_mp3)
                    trimmed = trim_audio_silence(seg, lead_pad_ms=lead_pad, trail_pad_ms=trail_pad)
                    trimmed.export(out_wav, format="wav")
                    return True
            except Exception as e_wtts:
                print(f"[Warmup] Edge-TTS attempt {attempt + 1}/3 fail for '{tts_text}': {e_wtts}")
                if attempt < 2:
                    await asyncio.sleep(0.35 * (attempt + 1))
            finally:
                if os.path.exists(tmp_mp3):
                    try:
                        os.remove(tmp_mp3)
                    except Exception:
                        pass

        # Windows SAPI 오프라인 폴백
        if sys.platform == "win32":
            try:
                import subprocess
                safe_txt = tts_text.replace("'", " ").replace('"', " ")
                ps_cmd = (
                    "Add-Type -AssemblyName System.Speech; "
                    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                    f"$s.SetOutputToWaveFile('{out_wav}'); "
                    f"$s.Speak('{safe_txt}'); "
                    "$s.Dispose()"
                )
                subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                    check=False,
                    timeout=15,
                    creationflags=0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
                )
                if os.path.exists(out_wav) and os.path.getsize(out_wav) > 300:
                    return True
            except Exception as e_sapi:
                print(f"[Warmup] SAPI fallback fail: {e_sapi}")
        return False

    async def _synth_bilingual_text(
        self,
        text: str,
        out_wav: str,
        lang: str,
        ko_voice: str,
        en_voice: str,
        rate: str = "+0%",
        tight_trim: bool = False,
        force_en: bool = False,
        en_rate: Optional[str] = None,
    ) -> bool:
        clean_txt = (text or "").strip()
        if not clean_txt:
            return False

        eff_en_rate = en_rate if en_rate is not None else rate

        if force_en:
            return await self._synth_single_edge(
                clean_txt, en_voice, out_wav, rate=eff_en_rate, tight_trim=tight_trim
            )

        # 한국어 전용이거나 영어 전용(상/최상)이면 단일 화자로 합성
        if lang == "kr" or not re.search(r"[A-Za-z]{2,}", clean_txt):
            return await self._synth_single_edge(
                clean_txt, ko_voice, out_wav, rate=rate, tight_trim=tight_trim
            )
        if lang in ENGLISH_ONLY_LANGS or not re.search(r"[\uAC00-\uD7A3]", clean_txt):
            return await self._synth_single_edge(
                clean_txt, en_voice, out_wav, rate=eff_en_rate, tight_trim=tight_trim
            )

        # 한/영 혼합(최하/하/중): 한국어는 정속, 영어는 난이도별 본토 발음 속도(en_rate)로 분리 합성
        parts = self._EN_SPLIT_RE.split(clean_txt)
        segments: List[AudioSegment] = []
        gap = AudioSegment.silent(duration=55)

        for part in parts:
            p_str = part.strip()
            if not p_str:
                continue
            if not re.search(r"[A-Za-z0-9\uAC00-\uD7A3]", p_str):
                continue
            is_en_chunk = bool(re.search(r"[A-Za-z]{2,}", p_str)) and not bool(re.search(r"[\uAC00-\uD7A3]", p_str))
            target_voice = en_voice if is_en_chunk else ko_voice
            target_rate = eff_en_rate if is_en_chunk else rate
            tmp_part_wav = os.path.join("projects", "temp_tts", f"wp_part_{uuid.uuid4().hex[:8]}.wav")
            try:
                ok = await self._synth_single_edge(
                    p_str, target_voice, tmp_part_wav, rate=target_rate, tight_trim=tight_trim
                )
                if ok and os.path.exists(tmp_part_wav):
                    seg = AudioSegment.from_file(tmp_part_wav)
                    segments.append(seg.set_frame_rate(24000).set_channels(1).set_sample_width(2))
            finally:
                if os.path.exists(tmp_part_wav):
                    try:
                        os.remove(tmp_part_wav)
                    except Exception:
                        pass

        if not segments:
            return await self._synth_single_edge(
                clean_txt, ko_voice, out_wav, rate=rate, tight_trim=tight_trim
            )

        combined = segments[0]
        for s in segments[1:]:
            combined = combined + gap + s
        combined.export(out_wav, format="wav")
        return True

    def run(self):
        try:
            if sys.platform == "win32":
                try:
                    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
                except Exception:
                    pass

            self.progress.emit(5, "준비운동 타임테이블 계산 및 신호음 점검 중...")
            ensure_default_effects()

            lang = normalize_lang_code(self.params.get("language", "kr"))
            export_mode = self.params.get("export_mode", "combined")
            speaker = self.params.get("voice_speaker", "선히 (한국어 여성)")

            ko_voice = "ko-KR-SunHiNeural"
            is_male = False
            if "인준" in speaker:
                ko_voice = "ko-KR-InJoonNeural"
                is_male = True
            elif "현수" in speaker:
                ko_voice = "ko-KR-HyunsuMultilingualNeural"
                is_male = True
            en_voice = "en-US-GuyNeural" if is_male else "en-US-JennyNeural"

            schedule_data = WarmupEngine.build_timeline_events(self.params)
            events = schedule_data.get("events", [])
            if not events:
                self.finished.emit(False, "선택된 동작이 없습니다. 최소 1개 이상의 동작을 선택해 주세요.", {})
                return

            os.makedirs(os.path.join("projects", "temp_tts"), exist_ok=True)
            voice_cache: Dict[str, str] = {}
            voice_events = [ev for ev in events if ev["type"] in ("voice", "count", "next_voice", "go_cue")]
            total_voice_count = len(voice_events)
            tier_en_rate = get_english_speech_rate(lang)

            self.progress.emit(10, f"음성 멘트 및 구령 합성 중... (총 {total_voice_count}개 구간)")

            for idx, ev in enumerate(voice_events):
                raw_text = ev["text"].strip()
                if not raw_text:
                    continue

                ev_type = ev.get("type", "voice")
                force_en = bool(ev.get("force_en", False))
                if ev_type == "next_voice":
                    ko_rate = "+5%"
                    ev_en_rate = "+5%"
                    tight_trim = True
                    force_en = True
                elif ev_type == "go_cue":
                    ko_rate = "+5%"
                    ev_en_rate = "+5%"
                    tight_trim = True
                elif ev_type == "count":
                    spd = ev.get("count_speed", "normal")
                    if spd == "ultra_fast":
                        cnt_rate = "+32%"
                    elif spd == "fast":
                        cnt_rate = "+20%"
                    elif spd == "normal":
                        cnt_rate = "+10%"
                    else:
                        cnt_rate = "+0%"
                    ko_rate = cnt_rate
                    ev_en_rate = cnt_rate
                    tight_trim = True
                else:
                    ko_rate = "+0%"
                    ev_en_rate = tier_en_rate
                    tight_trim = False

                cache_key = f"{lang}_{ko_voice}_{en_voice}_{ko_rate}_{ev_en_rate}_{tight_trim}_{force_en}_{raw_text}"
                if cache_key in voice_cache and os.path.exists(voice_cache[cache_key]):
                    ev["sound_file"] = voice_cache[cache_key]
                else:
                    v_path = os.path.join(
                        "projects", "temp_tts", f"warmup_{abs(hash(cache_key))}_{idx}_{uuid.uuid4().hex[:4]}.wav"
                    )
                    asyncio.run(
                        self._synth_bilingual_text(
                            raw_text,
                            v_path,
                            lang,
                            ko_voice,
                            en_voice,
                            rate=ko_rate,
                            tight_trim=tight_trim,
                            force_en=force_en,
                            en_rate=ev_en_rate,
                        )
                    )
                    voice_cache[cache_key] = v_path
                    ev["sound_file"] = v_path

                if ev.get("sound_file") and os.path.exists(ev["sound_file"]):
                    try:
                        ev["duration"] = round(len(AudioSegment.from_file(ev["sound_file"])) / 1000.0, 2)
                    except Exception:
                        pass

                pct = 10 + int(45 * (idx + 1) / max(1, total_voice_count))
                self.progress.emit(pct, f"사범 구령 및 안내 음성 합성 중... ({idx + 1}/{total_voice_count})")

            # 효과음 경로 매핑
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

            bgm_vol_pct = self.params.get("bgm_vol_pct", 60)
            voice_vol_pct = self.params.get("voice_vol_pct", 100)
            sig_vol_pct = self.params.get("signal_vol_pct", 95)
            duck_db_val = self.params.get("duck_db", -12.0)
            auto_ducking = self.params.get("auto_ducking", True)

            bgm_vol_db = vol_pct_to_db(bgm_vol_pct)
            voice_vol_db = vol_pct_to_db(voice_vol_pct)
            sig_vol_db = vol_pct_to_db(sig_vol_pct)
            valid_bgm = [p for p in self.bgm_paths if os.path.exists(p)]

            # ─────────────────────────────────────────────────────────────
            # 분기 1: 폴더별 개별 MP3 생성 (2번 스케줄러 탭용)
            # ─────────────────────────────────────────────────────────────
            if export_mode == "folder_mp3":
                self._export_folder_mp3s(
                    events=events,
                    lang=lang,
                    valid_bgm=valid_bgm,
                    bgm_vol_pct=bgm_vol_pct,
                    bgm_vol_db=bgm_vol_db,
                    voice_vol_db=voice_vol_db,
                    sig_vol_db=sig_vol_db,
                    auto_ducking=auto_ducking,
                    duck_db_val=duck_db_val,
                )
                return

            # ─────────────────────────────────────────────────────────────
            # 분기 2: 통음원 믹싱 (타임라인 로드 / WAV·MP3 저장)
            # ─────────────────────────────────────────────────────────────
            trans_gap = self.params.get("trans_gap_sec", 0.5)
            events, duck_segments, total_duration_sec = WarmupEngine.cascade_realign_events(
                events, trans_gap_sec=trans_gap
            )
            total_duration_ms = int(total_duration_sec * 1000)

            self.progress.emit(60, "배경음악(BGM) 믹싱 및 오토 더킹 적용 중...")
            bgm_clip_path = None
            bgm_warnings: List[str] = []
            bgm_track_audio = AudioSegment.silent(duration=total_duration_ms)

            if valid_bgm and bgm_vol_pct > 0:
                bgm_raw = ShuttleRunEngine.build_seamless_bgm(
                    valid_bgm,
                    target_duration_ms=total_duration_ms,
                    crossfade_ms=2000,
                )
                bgm_warnings = list(ShuttleRunEngine.last_bgm_errors)
                if bgm_vol_db != 0.0:
                    bgm_raw = bgm_raw + bgm_vol_db
                if auto_ducking and duck_segments:
                    bgm_raw = ShuttleRunEngine.apply_auto_ducking(
                        bgm_raw, duck_segments, duck_db=duck_db_val
                    )
                bgm_track_audio = bgm_raw[:total_duration_ms]
                bgm_clip_path = os.path.join("projects", "temp_tts", f"warmup_bgm_{uuid.uuid4().hex[:6]}.wav")
                bgm_track_audio.export(bgm_clip_path, format="wav")

            self.progress.emit(75, "최종 음원 통합 마스터링 중...")
            master_canvas = bgm_track_audio

            for idx, ev in enumerate(events):
                f_path = ev.get("sound_file", "")
                if not f_path or not os.path.exists(f_path):
                    continue
                try:
                    clip_seg = AudioSegment.from_file(f_path)
                    target_db = (
                        voice_vol_db
                        if ev["type"] in ("voice", "count", "next_voice", "go_cue")
                        else sig_vol_db
                    )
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
                self.progress.emit(p, f"마스터 사운드 합성 중... ({idx + 1}/{len(events)})")

            if master_canvas.max_dBFS > -0.5:
                master_canvas = master_canvas - (master_canvas.max_dBFS - (-0.5))

            output_master_path = os.path.join("projects", "temp_tts", f"warmup_master_{uuid.uuid4().hex[:6]}.wav")
            master_canvas.export(output_master_path, format="wav")

            timeline_clips = []
            if bgm_clip_path and os.path.exists(bgm_clip_path):
                timeline_clips.append({
                    "text": "🎵 [배경음악] 준비운동 BGM (오토더킹 적용)",
                    "file": bgm_clip_path,
                    "time": 0.0,
                    "track": 0,
                    "duration": total_duration_sec,
                })

            for ev in events:
                f_path = ev.get("sound_file", "")
                if f_path and os.path.exists(f_path):
                    timeline_clips.append({
                        "text": ev.get("timeline_label") or ev["text"],
                        "file": f_path,
                        "time": ev["time"],
                        "track": (
                            1 if ev["type"] in ("bell", "beep", "whistle", "next_voice")
                            else (4 if ev.get("is_recovery") else 2)
                        ),
                        "duration": ev.get("duration", 1.0),
                    })

            self.progress.emit(100, "준비운동 오디오 생성이 완료되었습니다!")
            result_data = {
                "export_mode": "combined",
                "total_duration_sec": total_duration_sec,
                "timeline_clips": timeline_clips,
                "master_audio_path": output_master_path,
                "routine_name": self.params.get("routine_name", "준비운동"),
                "language": lang,
                "bgm_warnings": bgm_warnings,
            }
            self.finished.emit(True, "완료", result_data)

        except Exception as e:
            import traceback
            traceback.print_exc()
            self.finished.emit(False, str(e), {})

    def _export_folder_mp3s(
        self,
        events: List[Dict[str, Any]],
        lang: str,
        valid_bgm: List[str],
        bgm_vol_pct: int,
        bgm_vol_db: float,
        voice_vol_db: float,
        sig_vol_db: float,
        auto_ducking: bool,
        duck_db_val: float,
    ) -> None:
        """동작별 개별 MP3 파일 생성 (섹션별 폴더 분류 + 선택적 BGM 입히기)."""
        out_root = self.params.get("output_folder", "")
        if not out_root:
            self.finished.emit(False, "저장할 폴더 경로가 지정되지 않았습니다.", {})
            return
        os.makedirs(out_root, exist_ok=True)

        # movement_id 순서대로 그룹핑 (__start__, __end__는 제외하고 실제 동작만 개별 파일화)
        groups: List[Dict[str, Any]] = []
        group_map: Dict[str, Dict[str, Any]] = {}
        for ev in events:
            if ev.get("type") == "next_voice":
                continue
            mid = ev.get("movement_id", "")
            if not mid or mid in ("__start__", "__end__"):
                continue
            if mid not in group_map:
                grp = {
                    "id": mid,
                    "section": ev.get("section", "sec1_warmup"),
                    "name": ev.get("movement_name", mid),
                    "events": [],
                }
                group_map[mid] = grp
                groups.append(grp)
            group_map[mid]["events"].append(copy.deepcopy(ev))

        if not groups:
            self.finished.emit(False, "내보낼 동작 항목이 없습니다.", {})
            return

        bgm_on_split = bool(self.params.get("bgm_on_split_mp3", True))
        bgm_pool: Optional[AudioSegment] = None
        bgm_warnings: List[str] = []

        if bgm_on_split and valid_bgm and bgm_vol_pct > 0:
            self.progress.emit(62, "개별 MP3용 배경음악(BGM) 준비 중...")
            bgm_pool = ShuttleRunEngine.build_seamless_bgm(
                valid_bgm,
                target_duration_ms=120_000,
                crossfade_ms=2000,
            )
            bgm_warnings = list(ShuttleRunEngine.last_bgm_errors)
            if bgm_vol_db != 0.0:
                bgm_pool = bgm_pool + bgm_vol_db

        lang_tag = LANGUAGE_LEVELS.get(lang, {}).get("short", lang)
        trans_gap = self.params.get("trans_gap_sec", 0.5)
        exported_files: List[str] = []
        sec_counters: Dict[str, int] = {}
        bgm_cursor_ms = 0

        for g_idx, grp in enumerate(groups):
            sec_key = grp["section"]
            sec_counters[sec_key] = sec_counters.get(sec_key, 0) + 1
            seq_num = sec_counters[sec_key]

            folder_name = WARMUP_SECTIONS.get(sec_key, {}).get("folder", "기타")
            sec_dir = os.path.join(out_root, folder_name)
            os.makedirs(sec_dir, exist_ok=True)

            realigned_evs, duck_segs, clip_dur_sec = WarmupEngine.cascade_realign_events(
                grp["events"], trans_gap_sec=trans_gap
            )
            # 앞부분 1초 무음을 줄여 개별 파일 재생 시 즉시 반응하도록 -0.7초 시프트
            for ev in realigned_evs:
                ev["time"] = max(0.0, round(ev["time"] - 0.7, 2))
            duck_segs_shifted = [(max(0, s - 700), max(0, e - 700)) for s, e in duck_segs]
            clip_dur_ms = max(800, int((clip_dur_sec - 0.7) * 1000))

            if bgm_pool is not None and len(bgm_pool) > 0:
                # BGM 풀에서 순환 슬라이스 추출
                if clip_dur_ms >= len(bgm_pool):
                    reps = (clip_dur_ms // len(bgm_pool)) + 1
                    slice_bgm = (bgm_pool * reps)[:clip_dur_ms]
                else:
                    if bgm_cursor_ms + clip_dur_ms > len(bgm_pool):
                        bgm_cursor_ms = 0
                    slice_bgm = bgm_pool[bgm_cursor_ms : bgm_cursor_ms + clip_dur_ms]
                    bgm_cursor_ms = (bgm_cursor_ms + clip_dur_ms) % len(bgm_pool)

                if auto_ducking and duck_segs_shifted:
                    slice_bgm = ShuttleRunEngine.apply_auto_ducking(
                        slice_bgm, duck_segs_shifted, duck_db=duck_db_val,
                        fade_down_ms=500, fade_up_ms=800
                    )
                slice_bgm = slice_bgm.fade_in(400).fade_out(600)
                canvas = slice_bgm
            else:
                canvas = AudioSegment.silent(duration=clip_dur_ms)

            for ev in realigned_evs:
                fp = ev.get("sound_file", "")
                if not fp or not os.path.exists(fp):
                    continue
                try:
                    seg = AudioSegment.from_file(fp)
                    t_db = voice_vol_db if ev["type"] in ("voice", "count", "next_voice", "go_cue") else sig_vol_db
                    if t_db != 0:
                        seg = seg + t_db
                    ins_ms = int(ev["time"] * 1000)
                    if ins_ms + len(seg) > len(canvas):
                        canvas = canvas + AudioSegment.silent(duration=(ins_ms + len(seg)) - len(canvas))
                    canvas = canvas.overlay(seg, position=ins_ms)
                except Exception:
                    pass

            if canvas.max_dBFS > -0.5:
                canvas = canvas - (canvas.max_dBFS - (-0.5))

            safe_title = _safe_fs_name(grp["name"], f"move_{seq_num}")
            out_mp3 = os.path.join(sec_dir, f"{seq_num:02d}_{safe_title}_{lang_tag}.mp3")
            canvas.export(out_mp3, format="mp3", bitrate="192k")
            exported_files.append(out_mp3)

            pct = 65 + int(35 * (g_idx + 1) / max(1, len(groups)))
            self.progress.emit(pct, f"개별 MP3 생성 중... ({g_idx + 1}/{len(groups)}: {grp['name']})")

        self.progress.emit(100, f"총 {len(exported_files)}개 개별 MP3 생성 완료!")
        self.finished.emit(
            True,
            "개별 MP3 생성 완료",
            {
                "export_mode": "folder_mp3",
                "output_folder": out_root,
                "exported_mp3_files": exported_files,
                "bgm_warnings": bgm_warnings,
            },
        )


class AIWarmupWorker(QThread):
    """백그라운드에서 AI 준비운동/스트레칭 즉석 템플릿 생성 및 한글 수정본 재작성 수행."""

    finished_ok = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(
        self,
        prompt: str,
        lang_mode: str,
        doc_text: str = "",
        refine_mode: bool = False,
        current_movements: Optional[List[Dict[str, Any]]] = None,
        sport_type: str = "hapkido",
        parent=None,
    ):
        super().__init__(parent)
        self.prompt = prompt
        self.lang_mode = lang_mode
        self.doc_text = doc_text
        self.refine_mode = refine_mode
        self.current_movements = current_movements or []
        self.sport_type = sport_type

    def run(self):
        try:
            gen = AIGenerator()
            res = gen.generate_or_refine_warmup_routine(
                user_prompt=self.prompt,
                lang_mode=self.lang_mode,
                document_text=self.doc_text,
                refine_mode=self.refine_mode,
                existing_movements=self.current_movements,
                sport_type=self.sport_type,
            )
            self.finished_ok.emit(res)
        except Exception as e:
            self.failed.emit(str(e))


class SingleMoveTranslateWorker(QThread):
    """단일 동작의 수정된 한글 명칭/멘트를 선택된 영어 난이도(en_1~en_6)에 맞춰 AI 변환."""

    finished_ok = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(
        self,
        name_kr: str,
        instruction_kr: str,
        short_cue_kr: str,
        lang_mode: str,
        sport_type: str = "hapkido",
        parent=None,
    ):
        super().__init__(parent)
        self.name_kr = name_kr
        self.instruction_kr = instruction_kr
        self.short_cue_kr = short_cue_kr
        self.lang_mode = lang_mode
        self.sport_type = sport_type

    def run(self):
        try:
            gen = AIGenerator()
            res = gen.translate_single_warmup_movement(
                name_kr=self.name_kr,
                instruction_kr=self.instruction_kr,
                short_cue_kr=self.short_cue_kr,
                lang_mode=self.lang_mode,
                sport_type=self.sport_type,
            )
            self.finished_ok.emit(res)
        except Exception as e:
            self.failed.emit(str(e))


class MovementEditDialog(QDialog):
    """개별 동작의 한글·영어 명칭, 지도 멘트, 짧은 구령, 대분류, 구령 박자를 한 번에 편집하는 창."""

    def __init__(
        self,
        mov: Dict[str, Any],
        current_lang: str = "en_2",
        sport_type: str = "hapkido",
        default_reps: int = DEFAULT_REPS_COUNT,
        default_fourth_beat: str = "with_bot",
        parent=None,
    ):
        super().__init__(parent)
        self._mov = copy.deepcopy(mov)
        self._sport_type = sport_type
        self._default_reps = max(1, min(50, int(default_reps or DEFAULT_REPS_COUNT)))
        self._default_fourth_beat = (
            default_fourth_beat if default_fourth_beat in FOURTH_BEAT_MODES else "with_bot"
        )
        self._en_tiers = ["en_1", "en_2", "en_3", "en_only_1", "en_only_2", "en_4", "en_5", "en_6"]
        norm_lang = normalize_lang_code(current_lang)
        self._active_tier = norm_lang if norm_lang in self._en_tiers else "en_2"
        raw_ct = self._mov.get("count_type", "8count_x2")
        norm_ct = LEGACY_COUNT_TYPE_MAP.get(raw_ct, raw_ct)
        self._last_count_family = get_repeat_count_spec(norm_ct, default_reps=self._default_reps)["family"]

        self.setWindowTitle("✏️ 동작 상세 편집 (한글 · 영어 · 구령 박자)")
        self.resize(620, 580)
        self._init_ui()
        self._load_tier_fields(self._active_tier)

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        # ── 기본 정보 (명칭, 섹션, 대분류, 구령 방식) ──
        grp_meta = QGroupBox("1. 동작 명칭 및 분류·구령 방식")
        grid = QGridLayout(grp_meta)

        grid.addWidget(QLabel("<b>동작 명칭 (한글):</b>"), 0, 0)
        self.ed_name_kr = QLineEdit(self._mov.get("name_kr", ""))
        bind_hangul_composer(self.ed_name_kr)
        grid.addWidget(self.ed_name_kr, 0, 1)

        grid.addWidget(QLabel("<b>동작 명칭 (영문):</b>"), 1, 0)
        self.ed_name_en = QLineEdit(self._mov.get("name_en", ""))
        grid.addWidget(self.ed_name_en, 1, 1)

        grid.addWidget(QLabel("<b>코스(단계):</b>"), 2, 0)
        self.combo_sec = QComboBox()
        for sk in ("sec0_opening", "sec1_warmup", "sec2_conditioning", "sec3_stretching"):
            self.combo_sec.addItem(WARMUP_SECTIONS[sk]["title"], sk)
        sec_idx = self.combo_sec.findData(self._mov.get("section", "sec1_warmup"))
        if sec_idx >= 0:
            self.combo_sec.setCurrentIndex(sec_idx)
        grid.addWidget(self.combo_sec, 2, 1)

        grid.addWidget(QLabel("<b>동작 대분류 (Next 기준):</b>"), 3, 0)
        self.combo_body_group = QComboBox()
        for gk, glabel in BODY_GROUP_LABELS.items():
            self.combo_body_group.addItem(glabel, gk)
        bg_idx = self.combo_body_group.findData(self._mov.get("body_group", "general"))
        if bg_idx >= 0:
            self.combo_body_group.setCurrentIndex(bg_idx)
        grid.addWidget(self.combo_body_group, 3, 1)

        grid.addWidget(QLabel("<b>구령 박자:</b>"), 4, 0)
        self.combo_count = QComboBox()
        for ck, clabel in COUNT_TYPE_LABELS.items():
            self.combo_count.addItem(clabel, ck)
        raw_ct = self._mov.get("count_type", "8count_x2")
        norm_ct = LEGACY_COUNT_TYPE_MAP.get(raw_ct, raw_ct)
        ct_idx = self.combo_count.findData(norm_ct)
        self.combo_count.setCurrentIndex(ct_idx if ct_idx >= 0 else 0)
        self.combo_count.currentIndexChanged.connect(self._on_edit_count_type_changed)
        grid.addWidget(self.combo_count, 4, 1)

        grid.addWidget(QLabel("<b>반복 횟수 / 유지초:</b>"), 5, 0)
        row_rep = QHBoxLayout()
        self.spin_repeat = _NoWheelSpinBox()
        self.spin_repeat.setMinimumWidth(90)
        self.lbl_repeat_hint = QLabel("")
        self.lbl_repeat_hint.setStyleSheet(
            f"color: {'#cbd5e1' if _is_dark_theme() else '#475569'}; font-size: 12px;"
        )
        row_rep.addWidget(self.spin_repeat)
        row_rep.addWidget(self.lbl_repeat_hint, 1)
        grid.addLayout(row_rep, 5, 1)

        grid.addWidget(QLabel("<b>4번째 구령 방식:</b>"), 6, 0)
        self.combo_fourth_beat = QComboBox()
        for fk, flabel in FOURTH_BEAT_MODES.items():
            self.combo_fourth_beat.addItem(flabel, fk)
        cur_fb = self._mov.get("fourth_beat_mode") or self._default_fourth_beat
        fb_idx = self.combo_fourth_beat.findData(cur_fb if cur_fb in FOURTH_BEAT_MODES else "with_bot")
        if fb_idx >= 0:
            self.combo_fourth_beat.setCurrentIndex(fb_idx)
        grid.addWidget(self.combo_fourth_beat, 6, 1)
        self._sync_repeat_spinbox(preserve_value=True)

        layout.addWidget(grp_meta)

        # ── 한국어 멘트 ──
        grp_kr = QGroupBox("2. 🇰🇷 한국어 지시어 (지도 멘트 · 짧은 구령)")
        l_kr = QGridLayout(grp_kr)
        l_kr.addWidget(QLabel("자세 설명 멘트:"), 0, 0)
        self.ed_inst_kr = QLineEdit(self._mov.get("instruction_kr", ""))
        bind_hangul_composer(self.ed_inst_kr)
        l_kr.addWidget(self.ed_inst_kr, 0, 1)

        l_kr.addWidget(QLabel("명칭만 짧은 구령:"), 1, 0)
        self.ed_short_kr = QLineEdit(self._mov.get("short_cue_kr", ""))
        bind_hangul_composer(self.ed_short_kr)
        l_kr.addWidget(self.ed_short_kr, 1, 1)
        layout.addWidget(grp_kr)

        # ── 영어 난이도별 멘트 + 단일 AI 맞추기 버튼 ──
        grp_en = QGroupBox("3. 🌍 영어 난이도별 지시어 수정 & AI 자동 맞추기")
        l_en = QVBoxLayout(grp_en)

        row_tier = QHBoxLayout()
        row_tier.addWidget(QLabel("<b>편집할 영어 단계:</b>"))
        self.combo_tier = QComboBox()
        for tk in self._en_tiers:
            self.combo_tier.addItem(LANGUAGE_LEVELS[tk]["label"], tk)
        t_idx = self.combo_tier.findData(self._active_tier)
        if t_idx >= 0:
            self.combo_tier.setCurrentIndex(t_idx)
        self.combo_tier.currentIndexChanged.connect(self._on_tier_changed)
        row_tier.addWidget(self.combo_tier, 1)

        self.btn_ai_single = QPushButton("🤖 수정한 한글로 영어 맞추기 (이 동작만)")
        self.btn_ai_single.setStyleSheet(
            "background-color: #0284c7; color: white; font-weight: bold; padding: 6px 10px; border-radius: 5px;"
        )
        self.btn_ai_single.clicked.connect(self._on_ai_match_single)
        row_tier.addWidget(self.btn_ai_single)
        l_en.addLayout(row_tier)

        grid_en = QGridLayout()
        grid_en.addWidget(QLabel("자세 설명 멘트:"), 0, 0)
        self.ed_inst_en = QLineEdit()
        bind_hangul_composer(self.ed_inst_en)
        grid_en.addWidget(self.ed_inst_en, 0, 1)

        grid_en.addWidget(QLabel("명칭만 짧은 구령:"), 1, 0)
        self.ed_short_en = QLineEdit()
        bind_hangul_composer(self.ed_short_en)
        grid_en.addWidget(self.ed_short_en, 1, 1)
        l_en.addLayout(grid_en)

        layout.addWidget(grp_en)

        self.lbl_edit_status = QLabel("수정 후 [적용]을 누르면 표와 자동저장 설정에 바로 반영됩니다.")
        self.lbl_edit_status.setStyleSheet(
            f"color: {'#cbd5e1' if _is_dark_theme() else '#475569'}; font-size: 12px;"
        )
        layout.addWidget(self.lbl_edit_status)

        # ── 확인 / 취소 버튼 ──
        row_btn = QHBoxLayout()
        row_btn.addStretch()
        btn_ok = QPushButton("✅ 적용")
        btn_ok.setStyleSheet(
            "background-color: #16a34a; color: white; font-weight: bold; padding: 8px 18px; border-radius: 6px;"
        )
        btn_ok.clicked.connect(self._on_accept)
        btn_cancel = QPushButton("취소")
        btn_cancel.setStyleSheet("padding: 8px 16px;")
        btn_cancel.clicked.connect(self.reject)
        row_btn.addWidget(btn_ok)
        row_btn.addWidget(btn_cancel)
        layout.addLayout(row_btn)

    def _save_active_tier_to_buffer(self):
        self._mov[f"instruction_{self._active_tier}"] = self.ed_inst_en.text().strip()
        self._mov[f"short_cue_{self._active_tier}"] = self.ed_short_en.text().strip()

    def _load_tier_fields(self, tier_key: str):
        self._active_tier = tier_key
        self.ed_inst_en.setText(self._mov.get(f"instruction_{tier_key}", ""))
        self.ed_short_en.setText(self._mov.get(f"short_cue_{tier_key}", ""))

    def _on_tier_changed(self):
        self._save_active_tier_to_buffer()
        new_tier = self.combo_tier.currentData() or "en_2"
        self._load_tier_fields(new_tier)

    def _on_ai_match_single(self):
        name_kr = self.ed_name_kr.text().strip()
        inst_kr = self.ed_inst_kr.text().strip()
        short_kr = self.ed_short_kr.text().strip()
        if not name_kr and not inst_kr:
            QMessageBox.information(self, "안내", "먼저 동작 명칭(한글)이나 한글 멘트를 입력해 주세요.")
            return

        tier = self.combo_tier.currentData() or self._active_tier
        self.btn_ai_single.setEnabled(False)
        self.btn_ai_single.setText("⏳ AI 변환 중...")
        self.lbl_edit_status.setText(f"🤖 '{name_kr}' 한글 내용을 {LANGUAGE_LEVELS[tier]['label']} 영어 지시어로 변환 중...")

        self._worker = SingleMoveTranslateWorker(
            name_kr=name_kr,
            instruction_kr=inst_kr or name_kr,
            short_cue_kr=short_kr or name_kr,
            lang_mode=tier,
            sport_type=self._sport_type,
            parent=self,
        )
        self._worker.finished_ok.connect(self._on_ai_single_ok)
        self._worker.failed.connect(self._on_ai_single_fail)
        self._worker.finished.connect(self._worker.deleteLater)
        self._worker.start()

    def _on_ai_single_ok(self, res: dict):
        self.btn_ai_single.setEnabled(True)
        self.btn_ai_single.setText("🤖 수정한 한글로 영어 맞추기 (이 동작만)")
        if res.get("name_en"):
            self.ed_name_en.setText(res["name_en"])
        if res.get("instruction"):
            self.ed_inst_en.setText(res["instruction"])
        if res.get("short_cue"):
            self.ed_short_en.setText(res["short_cue"])
        self._save_active_tier_to_buffer()
        self.lbl_edit_status.setText("✅ 수정된 한글에 맞춰 영문 명칭·구령이 자동 갱신되었습니다.")

    def _on_ai_single_fail(self, err: str):
        self.btn_ai_single.setEnabled(True)
        self.btn_ai_single.setText("🤖 수정한 한글로 영어 맞추기 (이 동작만)")
        self.lbl_edit_status.setText(f"⚠️ AI 변환 실패: {err}")
        QMessageBox.warning(self, "AI 변환 오류", f"영어 지시어 변환 중 오류가 발생했습니다:\n{err}")

    def _sync_repeat_spinbox(self, preserve_value: bool = False):
        ct = self.combo_count.currentData() or "8count_x2"
        norm_ct = LEGACY_COUNT_TYPE_MAP.get(ct, ct)
        if hasattr(self, "combo_fourth_beat") and self.combo_fourth_beat is not None:
            is_fb = norm_ct in FOURTH_BEAT_COUNT_TYPES
            self.combo_fourth_beat.setEnabled(is_fb)
            if not is_fb:
                self.combo_fourth_beat.setToolTip("3회 반복 1회 · 4박자 반복에서만 사용합니다.")
            else:
                self.combo_fourth_beat.setToolTip("하나·둘·셋 뒤 4번째 숫자(하나~열)를 봇이 같이 할지 비워둘지 선택합니다.")
        spec = get_repeat_count_spec(ct, default_reps=self._default_reps)
        self._last_count_family = spec["family"]
        if not spec["customizable"]:
            self.spin_repeat.setEnabled(False)
            self.spin_repeat.setRange(0, 0)
            self.spin_repeat.setValue(0)
            self.spin_repeat.setSuffix("")
            self.lbl_repeat_hint.setText("이 구령 방식은 고정 패턴입니다.")
            return

        self.spin_repeat.setEnabled(True)
        self.spin_repeat.setRange(spec["min"], spec["max"])
        self.spin_repeat.setSuffix(spec["unit"])
        raw_val = self._mov.get("repeat_count") if preserve_value else None
        try:
            init_val = int(raw_val) if raw_val is not None else 0
        except (TypeError, ValueError):
            init_val = 0
        target_val = init_val if init_val > 0 else spec["default"]
        target_val = max(spec["min"], min(spec["max"], target_val))
        self.spin_repeat.setValue(target_val)
        unit_desc = "초 유지" if spec["unit"] == "초" else f"회 반복 (기본 {spec['default']}{spec['unit']})"
        self.lbl_repeat_hint.setText(f"{spec['min']}~{spec['max']}{spec['unit']} 커스텀 · {unit_desc}")

    def _on_edit_count_type_changed(self):
        ct = self.combo_count.currentData() or "8count_x2"
        spec = get_repeat_count_spec(ct, default_reps=self._default_reps)
        if spec["customizable"] and spec["family"] == self._last_count_family and self.spin_repeat.isEnabled():
            cur_val = self.spin_repeat.value()
            self.spin_repeat.setRange(spec["min"], spec["max"])
            self.spin_repeat.setSuffix(spec["unit"])
            self.spin_repeat.setValue(max(spec["min"], min(spec["max"], cur_val)))
            self._last_count_family = spec["family"]
            return
        self._sync_repeat_spinbox(preserve_value=False)

    def _on_accept(self):
        self._save_active_tier_to_buffer()
        self._mov["name_kr"] = self.ed_name_kr.text().strip() or self._mov.get("name_kr", "")
        self._mov["name_en"] = self.ed_name_en.text().strip() or self._mov.get("name_en", "")
        self._mov["section"] = self.combo_sec.currentData() or self._mov.get("section", "sec1_warmup")
        self._mov["body_group"] = self.combo_body_group.currentData() or self._mov.get("body_group", "general")
        ct = self.combo_count.currentData() or self._mov.get("count_type", "8count_x2")
        self._mov["count_type"] = ct
        spec = get_repeat_count_spec(ct, default_reps=self._default_reps)
        if spec["customizable"]:
            self._mov["repeat_count"] = max(spec["min"], min(spec["max"], int(self.spin_repeat.value())))
        else:
            self._mov.pop("repeat_count", None)
        norm_ct = LEGACY_COUNT_TYPE_MAP.get(ct, ct)
        if norm_ct in FOURTH_BEAT_COUNT_TYPES and hasattr(self, "combo_fourth_beat"):
            fb_val = self.combo_fourth_beat.currentData()
            self._mov["fourth_beat_mode"] = fb_val if fb_val in FOURTH_BEAT_MODES else "with_bot"
        else:
            self._mov.pop("fourth_beat_mode", None)
        self._mov["instruction_kr"] = self.ed_inst_kr.text().strip()
        self._mov["short_cue_kr"] = self.ed_short_kr.text().strip()
        self.accept()

    def get_updated_movement(self) -> Dict[str, Any]:
        return copy.deepcopy(self._mov)


class WarmupDialog(QDialog):
    """
    준비운동·스트레칭 통합 마법사
    - 기본 간단 설정 화면 (종목/패턴 -> 코스/6단계 영어 난이도 -> 빠르기/화자/BGM)
    - 접이식 상세 수정 / AI 맞춤 편집 패널
    """

    def __init__(
        self,
        parent=None,
        tts_engine=None,
        initial_prompt: str = "",
        initial_doc_text: str = "",
    ):
        super().__init__(parent)
        self.tts_engine = tts_engine
        self._initial_prompt = initial_prompt or ""
        self._ai_loaded_doc_text = initial_doc_text or ""
        self._updating_ui = False

        self.setWindowTitle("🧘‍♂️ 준비운동·스트레칭 음원 마법사 (합기도 · 음악줄넘기)")
        self.resize(940, 700)
        self._clamp_height_to_screen(740)

        self.pattern_manager = WarmupPatternManager()
        self.bgm_paths: List[str] = []
        self.generated_result: Optional[Dict[str, Any]] = None
        self.current_movements: List[Dict[str, Any]] = []
        self._active_pattern_name: str = ""
        self._initializing: bool = True
        self._preview_wav_path: str = ""
        self._preview_thread: Optional[WarmupSynthThread] = None

        self.init_ui()
        self.apply_sport_mode("hapkido", load_default_preset=True)
        self.refresh_patterns_combo()

        if self._initial_prompt.strip():
            # 입력된 요구사항에 줄넘기 키워드가 있으면 자동으로 음악줄넘기 전환
            if any(k in self._initial_prompt for k in ("줄넘기", "음악줄넘기", "jump rope")):
                self.rb_sport_jumprope.setChecked(True)
                self.apply_sport_mode("jump_rope", load_default_preset=True)
            self.btn_toggle_detail.setChecked(True)
            self._on_toggle_detail(True)
            self.txt_ai_warmup_prompt.setPlainText(self._initial_prompt.strip())
        else:
            saved_auto = self.pattern_manager.load_autosave()
            if saved_auto:
                self._apply_loaded_pattern_dict(saved_auto, is_autosave=True)
                self.lbl_status.setText("💾 마지막 수정 설정이 자동 복원되었습니다.")
        self._initializing = False

    # ------------------------------------------------------------------
    # UI 구성
    # ------------------------------------------------------------------
    def init_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(8)
        dark = _is_dark_theme()

        # ── 상단 바: 종목 구분 + 저장된 패턴 관리 ──
        top_frame = QFrame()
        top_frame.setStyleSheet(
            "QFrame { background-color: #2b3138; border: 1px solid #495057; border-radius: 8px; }"
            if dark
            else "QFrame { background-color: #f8fafc; border: 1px solid #cbd5e1; border-radius: 8px; }"
        )
        top_layout = QHBoxLayout(top_frame)
        top_layout.setContentsMargins(10, 8, 10, 8)

        lbl_sport_color = "#f8fafc" if dark else "#0f172a"
        lbl_sport = QLabel("<b>종목 선택:</b>")
        lbl_sport.setStyleSheet(f"background-color: transparent; border: none; color: {lbl_sport_color};")
        self.rb_sport_hapkido = QRadioButton("🥋 합기도용")
        self.rb_sport_jumprope = QRadioButton("🪢 음악줄넘기용")
        self.rb_sport_hapkido.setChecked(True)
        for rb in (self.rb_sport_hapkido, self.rb_sport_jumprope):
            rb.setStyleSheet(
                f"background-color: transparent; font-weight: bold; font-size: 13px; color: {lbl_sport_color}; border: none;"
            )

        self.sport_group = QButtonGroup(self)
        self.sport_group.addButton(self.rb_sport_hapkido, 0)
        self.sport_group.addButton(self.rb_sport_jumprope, 1)
        self.rb_sport_hapkido.toggled.connect(self._on_sport_toggled)

        top_layout.addWidget(lbl_sport)
        top_layout.addWidget(self.rb_sport_hapkido)
        top_layout.addWidget(self.rb_sport_jumprope)
        top_layout.addSpacing(16)

        lbl_pat = QLabel("<b>📂 내 패턴:</b>")
        lbl_pat.setStyleSheet(f"background-color: transparent; border: none; color: {lbl_sport_color};")
        self.combo_patterns = QComboBox()
        self.combo_patterns.setMinimumWidth(190)
        self.combo_patterns.currentIndexChanged.connect(self._on_pattern_selected)

        self.btn_save_pattern = QPushButton("💾 현재 패턴 저장")
        self.btn_save_pattern.setStyleSheet(
            "background-color: #0284c7; color: white; font-weight: bold; padding: 5px 10px; border-radius: 5px;"
        )
        self.btn_save_pattern.clicked.connect(self._on_save_pattern)

        self.btn_delete_pattern = QPushButton("🗑️ 삭제")
        self.btn_delete_pattern.setStyleSheet(
            "background-color: #64748b; color: white; font-weight: bold; padding: 5px 8px; border-radius: 5px;"
        )
        self.btn_delete_pattern.clicked.connect(self._on_delete_pattern)

        self.btn_reset_default = QPushButton("🔄 기본 초기화")
        self.btn_reset_default.setToolTip("자동 저장된 수정을 비우고 기본 권장 코스로 되돌립니다.")
        self.btn_reset_default.setStyleSheet(
            "background-color: #475569; color: white; font-weight: bold; padding: 5px 8px; border-radius: 5px;"
        )
        self.btn_reset_default.clicked.connect(self._on_reset_to_default)

        top_layout.addWidget(lbl_pat)
        top_layout.addWidget(self.combo_patterns, 1)
        top_layout.addWidget(self.btn_save_pattern)
        top_layout.addWidget(self.btn_delete_pattern)
        top_layout.addWidget(self.btn_reset_default)
        main_layout.addWidget(top_frame)

        # ── 메인 스크롤 영역 ──
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: none; }")
        content_widget = QWidget()
        content_layout = QVBoxLayout(content_widget)
        content_layout.setSpacing(10)

        # ================================================================
        # [기본 간단 설정 1] 코스 선택 & 추천 프리셋
        # ================================================================
        grp_course = QGroupBox("1. 📋 코스 선택 (원하는 단계만 체크)")
        grp_course.setStyleSheet("QGroupBox { font-weight: bold; }")
        l_course = QVBoxLayout(grp_course)

        row_sec = QHBoxLayout()
        self.chk_sections: Dict[str, QCheckBox] = {}
        for sec_key in ("sec0_opening", "sec1_warmup", "sec2_conditioning", "sec3_stretching"):
            chk = QCheckBox(WARMUP_SECTIONS[sec_key]["title"])
            chk.setStyleSheet("font-weight: bold; font-size: 12px;")
            chk.toggled.connect(self._on_section_toggled)
            self.chk_sections[sec_key] = chk
            row_sec.addWidget(chk)
        row_sec.addStretch()
        l_course.addLayout(row_sec)

        row_pre = QHBoxLayout()
        row_pre.addWidget(QLabel("<b>추천 코스:</b>"))
        self.combo_preset = QComboBox()
        self.combo_preset.currentIndexChanged.connect(self.on_preset_changed)
        row_pre.addWidget(self.combo_preset, 1)
        l_course.addLayout(row_pre)

        self.lbl_preset_desc = QLabel("")
        self.lbl_preset_desc.setStyleSheet(
            f"color: {'#cbd5e1' if dark else '#475569'}; font-size: 12px;"
        )
        l_course.addWidget(self.lbl_preset_desc)
        content_layout.addWidget(grp_course)

        # ================================================================
        # [기본 간단 설정 2] 구령 언어 & 영어 난이도 (한·영 3단계 · 100% 영어 5단계)
        # ================================================================
        grp_lang = QGroupBox("2. 🌍 구령 언어 & 영어 난이도 (한·영 3단계 · 100% 영어 5단계)")
        grp_lang.setStyleSheet("QGroupBox { font-weight: bold; }")
        l_lang = QVBoxLayout(grp_lang)

        grid_lang = QGridLayout()
        self.lang_radios: Dict[str, QRadioButton] = {}
        self.lang_group = QButtonGroup(self)

        row_groups = [
            ["kr", "en_1", "en_2", "en_3"],
            ["en_only_1", "en_only_2", "en_4"],
            ["en_5", "en_6"],
        ]
        btn_id = 0
        for r_idx, keys in enumerate(row_groups):
            for c_idx, lk in enumerate(keys):
                info = LANGUAGE_LEVELS[lk]
                rb = QRadioButton(info["label"])
                rb.setStyleSheet("font-size: 12px; font-weight: bold;")
                rb.setToolTip(info["desc"])
                self.lang_radios[lk] = rb
                self.lang_group.addButton(rb, btn_id)
                grid_lang.addWidget(rb, r_idx, c_idx)
                btn_id += 1

        self.lang_radios["en_2"].setChecked(True)
        self.lang_group.buttonClicked.connect(self.on_language_changed)
        l_lang.addLayout(grid_lang)

        row_lang_order = QHBoxLayout()
        row_lang_order.addWidget(QLabel("<b>🔄 지시어 순서 (영어+한글 모드):</b>"))
        self.combo_lang_order = QComboBox()
        self.combo_lang_order.addItem("🇺🇸 영어 먼저 ➔ 🇰🇷 한국어 지시 (영어 듣고 한글에 동작 · 추천)", "en_first")
        self.combo_lang_order.addItem("🇰🇷 한국어 먼저 ➔ 🇺🇸 영어", "kr_first")
        self.combo_lang_order.currentIndexChanged.connect(self._on_lang_order_changed)
        row_lang_order.addWidget(self.combo_lang_order, 1)
        l_lang.addLayout(row_lang_order)

        self.lbl_lang_sample = QLabel("")
        self.lbl_lang_sample.setStyleSheet(
            "background-color: #172554; color: #bae6fd; border: 1px solid #1d4ed8; "
            "border-radius: 5px; padding: 5px 8px; font-size: 12px;"
            if dark
            else "background-color: #f0f9ff; color: #0369a1; border: 1px solid #bae6fd; "
                 "border-radius: 5px; padding: 5px 8px; font-size: 12px;"
        )
        l_lang.addWidget(self.lbl_lang_sample)

        row_preview = QHBoxLayout()
        row_preview.addWidget(QLabel("<b>🔊 미리듣기:</b>"))
        self.btn_preview_warmup = QPushButton("▶ 준비운동 8박자")
        self.btn_preview_3x1 = QPushButton("▶ 3회 반복 1회 구령")
        self.btn_preview_cond = QPushButton("▶ 기초체력+호흡")
        self.btn_preview_template = QPushButton("▶ 기본 템플릿 예시")
        self.btn_preview_stop = QPushButton("⏹ 정지")
        for pb in (self.btn_preview_warmup, self.btn_preview_3x1, self.btn_preview_cond, self.btn_preview_template):
            pb.setStyleSheet(
                "QPushButton { background-color: #eff6ff; color: #1d4ed8; font-weight: bold; "
                "padding: 4px 10px; border: 1px solid #93c5fd; border-radius: 5px; }"
                "QPushButton:hover { background-color: #dbeafe; }"
            )
        self.btn_preview_stop.setStyleSheet(
            "QPushButton { background-color: #fee2e2; color: #b91c1c; font-weight: bold; "
            "padding: 4px 10px; border: 1px solid #fca5a5; border-radius: 5px; }"
            "QPushButton:hover { background-color: #fecaca; }"
        )
        self.btn_preview_warmup.setToolTip("준비운동 8박자 구령 1개 동작만 미리듣기")
        self.btn_preview_3x1.setToolTip("3회 반복 1회 구령만 짧게 미리듣기 (최대 3회 샘플)")
        self.btn_preview_cond.setToolTip("기초체력 1개 동작 + 호흡·다리털기만 미리듣기")
        self.btn_preview_template.setToolTip("시작·종료 멘트 + 대표 2개 동작 짧은 예시 미리듣기")
        self.btn_preview_warmup.clicked.connect(lambda: self.preview_sample("warmup"))
        self.btn_preview_3x1.clicked.connect(lambda: self.preview_sample("reps_3x1"))
        self.btn_preview_cond.clicked.connect(lambda: self.preview_sample("conditioning"))
        self.btn_preview_template.clicked.connect(lambda: self.preview_sample("template"))
        self.btn_preview_stop.clicked.connect(self.stop_preview)

        row_preview.addWidget(self.btn_preview_warmup)
        row_preview.addWidget(self.btn_preview_3x1)
        row_preview.addWidget(self.btn_preview_cond)
        row_preview.addWidget(self.btn_preview_template)
        row_preview.addWidget(self.btn_preview_stop)
        row_preview.addStretch()
        l_lang.addLayout(row_preview)
        content_layout.addWidget(grp_lang)

        # ================================================================
        # [기본 간단 설정 3] 빠르기 · 화자 · 배경음악(BGM)
        # ================================================================
        grp_opt = QGroupBox("3. 🎚️ 빠르기 · 목소리 · 배경음악(BGM)")
        grp_opt.setStyleSheet("QGroupBox { font-weight: bold; }")
        l_opt = QVBoxLayout(grp_opt)

        row_quick = QHBoxLayout()
        row_quick.addWidget(QLabel("<b>빠르기:</b>"))
        self.btn_speed_slow = QPushButton("느리게")
        self.btn_speed_mid = QPushButton("보통(표준)")
        self.btn_speed_fast = QPushButton("빠르게")
        for b in (self.btn_speed_slow, self.btn_speed_mid, self.btn_speed_fast):
            b.setCheckable(True)
            b.setStyleSheet(
                "QPushButton { padding: 4px 10px; border-radius: 4px; border: 1px solid #cbd5e1; }"
                "QPushButton:checked { background-color: #2563eb; color: white; font-weight: bold; border-color: #1d4ed8; }"
            )
        self.btn_speed_mid.setChecked(True)
        self.speed_btn_group = QButtonGroup(self)
        self.speed_btn_group.addButton(self.btn_speed_slow, 70)
        self.speed_btn_group.addButton(self.btn_speed_mid, 85)
        self.speed_btn_group.addButton(self.btn_speed_fast, 102)
        self.speed_btn_group.idClicked.connect(self._on_quick_tempo_clicked)

        row_quick.addWidget(self.btn_speed_slow)
        row_quick.addWidget(self.btn_speed_mid)
        row_quick.addWidget(self.btn_speed_fast)
        row_quick.addSpacing(12)

        row_quick.addWidget(QLabel("<b>화자:</b>"))
        self.combo_speaker = QComboBox()
        self.combo_speaker.addItems([
            "선히 (한국어 여성, 기본)",
            "인준 (한국어 남성)",
            "현수 (한국어 남성·다국어)",
        ])
        self.combo_speaker.currentIndexChanged.connect(lambda: self._autosave_state())
        row_quick.addWidget(self.combo_speaker)
        row_quick.addSpacing(12)

        row_quick.addWidget(QLabel("<b>진행:</b>"))
        self.combo_coaching_mode = QComboBox()
        self.combo_coaching_mode.addItem("자세 설명 포함", "detailed")
        self.combo_coaching_mode.addItem("명칭만 빠르게", "quick")
        self.combo_coaching_mode.currentIndexChanged.connect(self._on_coaching_mode_changed)
        row_quick.addWidget(self.combo_coaching_mode)
        row_quick.addStretch()
        l_opt.addLayout(row_quick)

        row_beat_sec = QHBoxLayout()
        row_beat_sec.addWidget(QLabel("<b>⏱ 8박자 구령 간격:</b>"))
        self.combo_8count_sec = QComboBox()
        for lbl_b8, val_b8 in (
            ("0.6초 (경쾌)", 0.6),
            ("0.7초 (표준 · 추천)", 0.7),
            ("0.8초", 0.8),
            ("0.9초", 0.9),
            ("1.0초 (천천히)", 1.0),
        ):
            self.combo_8count_sec.addItem(lbl_b8, val_b8)
        self.combo_8count_sec.setCurrentIndex(1)
        self.combo_8count_sec.currentIndexChanged.connect(self._on_beat_sec_changed)
        row_beat_sec.addWidget(self.combo_8count_sec)
        row_beat_sec.addSpacing(12)

        row_beat_sec.addWidget(QLabel("<b>⏱ 3회반복1회 간격:</b>"))
        self.combo_3x1_sec = QComboBox()
        for lbl_b3, val_b3 in (
            ("0.5초 (빠름 · 추천)", 0.5),
            ("0.6초 (경쾌 · 추천)", 0.6),
            ("0.7초 (표준)", 0.7),
            ("0.8초 (일반)", 0.8),
            ("1.0초 (천천히)", 1.0),
        ):
            self.combo_3x1_sec.addItem(lbl_b3, val_b3)
        self.combo_3x1_sec.setCurrentIndex(1)
        self.combo_3x1_sec.currentIndexChanged.connect(self._on_beat_sec_changed)
        row_beat_sec.addWidget(self.combo_3x1_sec)
        row_beat_sec.addSpacing(12)

        row_beat_sec.addWidget(QLabel("<b>🔁 기본 횟수:</b>"))
        self.spin_default_reps = _NoWheelSpinBox()
        self.spin_default_reps.setRange(1, 50)
        self.spin_default_reps.setValue(DEFAULT_REPS_COUNT)
        self.spin_default_reps.setSuffix("회")
        self.spin_default_reps.setFixedWidth(74)
        self.spin_default_reps.setToolTip(
            "3회 반복 1회 및 횟수형 기초체력 동작의 기본 반복 횟수입니다.\n"
            "개별 동작마다 다른 횟수를 주려면 아래 [상세 수정] 표의 '횟수/초' 칸에서 커스텀하세요."
        )
        self.spin_default_reps.valueChanged.connect(self._on_default_reps_changed)
        row_beat_sec.addWidget(self.spin_default_reps)
        row_beat_sec.addStretch()
        l_opt.addLayout(row_beat_sec)

        row_fourth_beat = QHBoxLayout()
        row_fourth_beat.addWidget(QLabel("<b>🙋 4번째 구령(하나~열):</b>"))
        self.combo_fourth_beat = QComboBox()
        for fk, flabel in FOURTH_BEAT_MODES.items():
            self.combo_fourth_beat.addItem(flabel, fk)
        self.combo_fourth_beat.currentIndexChanged.connect(self._on_fourth_beat_mode_changed)
        row_fourth_beat.addWidget(self.combo_fourth_beat)
        lbl_fb_hint = QLabel("(3회반복1회·4박자 반복 적용 · 상세 수정에서 동작별 개별 설정 가능)")
        lbl_fb_hint.setStyleSheet(
            f"color: {'#cbd5e1' if dark else '#475569'}; font-size: 12px;"
        )
        row_fourth_beat.addWidget(lbl_fb_hint, 1)
        l_opt.addLayout(row_fourth_beat)

        row_cond_rec = QHBoxLayout()
        row_cond_rec.addWidget(QLabel("<b>😮‍💨 기초체력 숨돌리기:</b>"))
        self.combo_cond_recovery = QComboBox()
        for rkey, rlabel in CONDITIONING_RECOVERY_MODES.items():
            self.combo_cond_recovery.addItem(rlabel, rkey)
        self.combo_cond_recovery.setCurrentIndex(0)
        self.combo_cond_recovery.currentIndexChanged.connect(self._on_cond_recovery_changed)
        row_cond_rec.addWidget(self.combo_cond_recovery)
        lbl_cond_hint = QLabel("(몸풀기·스트레칭 제외, 2.기초체력 동작 뒤에만 자연스럽게 숨돌릴 시간 확보)")
        lbl_cond_hint.setStyleSheet(
            f"color: {'#cbd5e1' if dark else '#475569'}; font-size: 12px;"
        )
        row_cond_rec.addWidget(lbl_cond_hint, 1)
        l_opt.addLayout(row_cond_rec)

        row_bgm = QHBoxLayout()
        btn_add_bgm = QPushButton("📂 배경음악(BGM) 추가")
        btn_add_bgm.setStyleSheet(
            "background-color: #0d9488; color: white; font-weight: bold; padding: 5px 10px; border-radius: 5px;"
        )
        btn_add_bgm.clicked.connect(self.choose_bgm)

        btn_clr_bgm = QPushButton("초기화")
        btn_clr_bgm.clicked.connect(self.clear_bgm)

        self.lbl_bgm = QLabel("배경음악: 미지정 (음성·효과음만 출력)")
        self.lbl_bgm.setStyleSheet(
            f"color: {'#cbd5e1' if dark else '#475569'}; font-size: 12px;"
        )

        self.chk_ducking = QCheckBox("멘트 시 음악 자동 줄임")
        self.chk_ducking.setChecked(True)
        self.chk_ducking.toggled.connect(lambda: self._autosave_state())

        self.chk_bgm_split_mp3 = QCheckBox("개별 MP3에도 BGM 입히기")
        self.chk_bgm_split_mp3.setChecked(True)
        self.chk_bgm_split_mp3.toggled.connect(lambda: self._autosave_state())

        row_bgm.addWidget(btn_add_bgm)
        row_bgm.addWidget(btn_clr_bgm)
        row_bgm.addWidget(self.lbl_bgm, 1)
        row_bgm.addWidget(self.chk_ducking)
        row_bgm.addWidget(self.chk_bgm_split_mp3)
        l_opt.addLayout(row_bgm)
        content_layout.addWidget(grp_opt)

        # ================================================================
        # 접이식 상세 수정 / AI 맞춤 편집 토글 버튼 + 패널 (기본 닫힘)
        # ================================================================
        self.btn_toggle_detail = QPushButton("🔧 상세 수정 / AI 맞춤 편집 열기 ▼")
        self.btn_toggle_detail.setCheckable(True)
        self.btn_toggle_detail.setChecked(False)
        self.btn_toggle_detail.setStyleSheet(
            "QPushButton { background-color: #e2e8f0; color: #1e293b; font-weight: bold; "
            "padding: 7px 12px; border-radius: 6px; border: 1px solid #cbd5e1; text-align: left; }"
            "QPushButton:checked { background-color: #dbeafe; color: #1e3a8a; border-color: #93c5fd; }"
        )
        self.btn_toggle_detail.toggled.connect(self._on_toggle_detail)
        content_layout.addWidget(self.btn_toggle_detail)

        self.detail_panel = QWidget()
        self.detail_panel.setVisible(False)
        detail_layout = QVBoxLayout(self.detail_panel)
        detail_layout.setContentsMargins(0, 4, 0, 4)
        detail_layout.setSpacing(10)

        # (D-1) AI 즉석 생성 & 한글 수정 재작성
        grp_ai = QGroupBox("🤖 AI 맞춤 루틴 생성 & 수정한 한글로 영어 맞추기")
        l_ai = QVBoxLayout(grp_ai)

        ai_row = QHBoxLayout()
        self.txt_ai_warmup_prompt = QTextEdit()
        bind_hangul_composer(self.txt_ai_warmup_prompt)
        self.txt_ai_warmup_prompt.setPlaceholderText(
            "예) 음악줄넘기용 종아리·발목 중심 5분 루틴 / 합기도 발차기 전 고관절 집중 스트레칭"
        )
        self.txt_ai_warmup_prompt.setMinimumHeight(46)
        self.txt_ai_warmup_prompt.setMaximumHeight(64)

        self.btn_ai_warmup_gen = QPushButton("✨ AI 템플릿 생성")
        self.btn_ai_warmup_gen.setStyleSheet(
            "background-color: #16a34a; color: white; font-weight: bold; padding: 8px 10px; border-radius: 5px;"
        )
        self.btn_ai_warmup_gen.clicked.connect(self._on_ai_generate_warmup)

        self.btn_ai_warmup_refine = QPushButton("🔄 수정한 한글로 영어 맞추기")
        self.btn_ai_warmup_refine.setStyleSheet(
            "background-color: #0284c7; color: white; font-weight: bold; padding: 8px 10px; border-radius: 5px;"
        )
        self.btn_ai_warmup_refine.clicked.connect(self._on_ai_refine_warmup)

        btn_gdrive = QPushButton("🔗 구글링크")
        btn_gdrive.clicked.connect(self._on_ai_load_gdrive_warmup)
        btn_file = QPushButton("📂 파일")
        btn_file.clicked.connect(self._on_ai_load_file_warmup)
        btn_settings = QPushButton("⚙️ AI 설정")
        btn_settings.clicked.connect(self._on_open_ai_settings_warmup)

        ai_row.addWidget(self.txt_ai_warmup_prompt, 1)
        ai_row.addWidget(self.btn_ai_warmup_gen)
        ai_row.addWidget(self.btn_ai_warmup_refine)
        ai_row.addWidget(btn_gdrive)
        ai_row.addWidget(btn_file)
        ai_row.addWidget(btn_settings)
        l_ai.addLayout(ai_row)
        detail_layout.addWidget(grp_ai)

        # (D-2) 동작 편집 표
        grp_tbl = QGroupBox("📝 동작 순서·멘트·구령 상세 편집 (더블클릭 또는 [✏️ 수정] 클릭 · 자동 저장됨)")
        l_tbl = QVBoxLayout(grp_tbl)

        self.table_moves = QTableWidget()
        self.table_moves.setColumnCount(7)
        self.table_moves.setHorizontalHeaderLabels(["선택", "코스", "동작 명칭", "사범 지도 멘트", "구령 방식", "횟수/응답", "편집"])
        self.table_moves.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table_moves.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table_moves.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table_moves.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table_moves.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table_moves.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.table_moves.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        self.table_moves.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_moves.setMinimumHeight(230)
        self.table_moves.itemChanged.connect(self._on_table_item_changed)
        l_tbl.addWidget(self.table_moves)

        h_tbl_btn = QHBoxLayout()
        btn_add_row = QPushButton("➕ 동작 추가")
        btn_add_row.clicked.connect(self.add_custom_movement)
        btn_del_row = QPushButton("➖ 삭제")
        btn_del_row.clicked.connect(self.delete_selected_movement)
        btn_up = QPushButton("▲ 위로")
        btn_up.clicked.connect(self.move_item_up)
        btn_down = QPushButton("▼ 아래로")
        btn_down.clicked.connect(self.move_item_down)
        btn_check_all = QPushButton("전체 선택")
        btn_check_all.clicked.connect(lambda: self.toggle_all_checks(True))
        btn_uncheck_all = QPushButton("전체 해제")
        btn_uncheck_all.clicked.connect(lambda: self.toggle_all_checks(False))

        h_tbl_btn.addWidget(btn_add_row)
        h_tbl_btn.addWidget(btn_del_row)
        h_tbl_btn.addWidget(btn_up)
        h_tbl_btn.addWidget(btn_down)
        h_tbl_btn.addStretch()
        h_tbl_btn.addWidget(btn_check_all)
        h_tbl_btn.addWidget(btn_uncheck_all)
        l_tbl.addLayout(h_tbl_btn)
        detail_layout.addWidget(grp_tbl)

        # (D-3) 세부 튜닝 (BPM, 효과음, 볼륨, 시작/종료 멘트, JSON 파일)
        grp_tune = QGroupBox("🎛️ 세부 튜닝 (정밀 BPM · 볼륨 · 시작/종료 멘트 · JSON)")
        l_tune = QVBoxLayout(grp_tune)

        r_bpm = QHBoxLayout()
        r_bpm.addWidget(QLabel("<b>정밀 BPM:</b>"))
        self.slider_tempo = QSlider(Qt.Orientation.Horizontal)
        self.slider_tempo.setRange(50, 115)
        self.slider_tempo.setValue(85)
        self.slider_tempo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.slider_tempo.valueChanged.connect(self.on_tempo_changed)
        self.slider_tempo.sliderReleased.connect(self._autosave_state)
        self.lbl_tempo = QLabel("85 BPM")
        r_bpm.addWidget(self.slider_tempo, 1)
        r_bpm.addWidget(self.lbl_tempo)

        r_bpm.addSpacing(12)
        r_bpm.addWidget(QLabel("<b>전환 효과음:</b>"))
        self.combo_signal = QComboBox()
        self.combo_signal.addItem("🗣️ 'Next!' 대분류 전환 (추천)", "next_voice")
        self.combo_signal.addItem("🎵 맑은 차임벨 (띵동)", "bell")
        self.combo_signal.addItem("🔔 전자 비프음", "beep")
        self.combo_signal.addItem("📢 심판 호각", "whistle")
        self.combo_signal.addItem("🔇 효과음 없음", "none")
        self.combo_signal.currentIndexChanged.connect(lambda: self._autosave_state())
        r_bpm.addWidget(self.combo_signal)
        l_tune.addLayout(r_bpm)

        r_vol = QHBoxLayout()
        r_vol.addWidget(QLabel("BGM 볼륨:"))
        self.slider_bgm = QSlider(Qt.Orientation.Horizontal)
        self.slider_bgm.setRange(0, 100)
        self.slider_bgm.setValue(60)
        self.slider_bgm.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lbl_bgm_vol = QLabel("60%")
        self.slider_bgm.valueChanged.connect(self._on_bgm_vol_changed)
        self.slider_bgm.sliderReleased.connect(self._autosave_state)
        r_vol.addWidget(self.slider_bgm, 1)
        r_vol.addWidget(self.lbl_bgm_vol)

        r_vol.addSpacing(12)
        r_vol.addWidget(QLabel("음성 볼륨:"))
        self.slider_voice = QSlider(Qt.Orientation.Horizontal)
        self.slider_voice.setRange(50, 150)
        self.slider_voice.setValue(105)
        self.slider_voice.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lbl_voice_vol = QLabel("105%")
        self.slider_voice.valueChanged.connect(self._on_voice_vol_changed)
        self.slider_voice.sliderReleased.connect(self._autosave_state)
        r_vol.addWidget(self.slider_voice, 1)
        r_vol.addWidget(self.lbl_voice_vol)
        l_tune.addLayout(r_vol)

        r_cues = QHBoxLayout()
        r_cues.addWidget(QLabel("시작 멘트:"))
        self.txt_start_cue = QLineEdit()
        bind_hangul_composer(self.txt_start_cue)
        self.txt_start_cue.editingFinished.connect(lambda: self._autosave_state())
        r_cues.addWidget(self.txt_start_cue, 1)
        r_cues.addWidget(QLabel("종료 멘트:"))
        self.txt_end_cue = QLineEdit()
        bind_hangul_composer(self.txt_end_cue)
        self.txt_end_cue.editingFinished.connect(lambda: self._autosave_state())
        r_cues.addWidget(self.txt_end_cue, 1)
        l_tune.addLayout(r_cues)

        r_json = QHBoxLayout()
        btn_save_tpl = QPushButton("💾 파일로 내보내기 (.json)")
        btn_save_tpl.clicked.connect(self.save_custom_template)
        btn_load_tpl = QPushButton("📂 파일에서 불러오기 (.json)")
        btn_load_tpl.clicked.connect(self.load_custom_template)
        r_json.addWidget(btn_save_tpl)
        r_json.addWidget(btn_load_tpl)
        r_json.addStretch()
        l_tune.addLayout(r_json)

        detail_layout.addWidget(grp_tune)
        content_layout.addWidget(self.detail_panel)

        scroll.setWidget(content_widget)
        main_layout.addWidget(scroll, 1)

        # ── 하단 요약 & 출력 버튼 3종 ──
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        main_layout.addWidget(self.progress_bar)

        info_row = QHBoxLayout()
        self.lbl_summary = QLabel("선택 동작 0개 | 예상 약 0분 0초")
        self.lbl_summary.setStyleSheet(
            f"font-weight: bold; color: {'#f8fafc' if dark else '#0f172a'};"
        )
        self.lbl_status = QLabel("원하는 코스와 영어 난이도를 고른 뒤 아래 버튼을 누르세요.")
        self.lbl_status.setStyleSheet(
            f"color: {'#60a5fa' if dark else '#2563eb'}; font-weight: bold;"
        )
        self.btn_bottom_stop_preview = QPushButton("⏹ 미리듣기 정지")
        self.btn_bottom_stop_preview.setStyleSheet(
            "background-color: #dc2626; color: white; font-weight: bold; padding: 4px 10px; border-radius: 5px;"
        )
        self.btn_bottom_stop_preview.setVisible(False)
        self.btn_bottom_stop_preview.clicked.connect(self.stop_preview)
        info_row.addWidget(self.lbl_summary)
        info_row.addStretch()
        info_row.addWidget(self.lbl_status)
        info_row.addWidget(self.btn_bottom_stop_preview)
        main_layout.addLayout(info_row)

        h_bottom = QHBoxLayout()
        self.btn_generate_timeline = QPushButton("🚀 타임라인으로 로드")
        self.btn_generate_timeline.setStyleSheet(
            "background-color: #16a34a; color: white; font-weight: bold; padding: 10px; font-size: 13px; border-radius: 6px;"
        )
        self.btn_generate_timeline.clicked.connect(lambda: self.start_generation(target="timeline"))

        self.btn_generate_file = QPushButton("💾 완성 파일 저장 (WAV/MP3)")
        self.btn_generate_file.setStyleSheet(
            "background-color: #2563eb; color: white; font-weight: bold; padding: 10px; font-size: 13px; border-radius: 6px;"
        )
        self.btn_generate_file.clicked.connect(lambda: self.start_generation(target="file"))

        self.btn_generate_folder_mp3 = QPushButton("📂 폴더별 개별 MP3 생성 (스케줄러용)")
        self.btn_generate_folder_mp3.setStyleSheet(
            "background-color: #7c3aed; color: white; font-weight: bold; padding: 10px; font-size: 13px; border-radius: 6px;"
        )
        self.btn_generate_folder_mp3.clicked.connect(lambda: self.start_generation(target="folder_mp3"))

        btn_close = QPushButton("닫기")
        btn_close.setStyleSheet("padding: 10px 16px;")
        btn_close.clicked.connect(self.reject)

        h_bottom.addWidget(self.btn_generate_timeline, 2)
        h_bottom.addWidget(self.btn_generate_file, 2)
        h_bottom.addWidget(self.btn_generate_folder_mp3, 2)
        h_bottom.addWidget(btn_close, 1)
        main_layout.addLayout(h_bottom)

        self._update_lang_sample_label()

    # ------------------------------------------------------------------
    # 상태 조회 헬퍼
    # ------------------------------------------------------------------
    def get_current_sport(self) -> str:
        return "jump_rope" if self.rb_sport_jumprope.isChecked() else "hapkido"

    def get_current_lang(self) -> str:
        for lk, rb in self.lang_radios.items():
            if rb.isChecked():
                return lk
        return "kr"

    def get_checked_sections(self) -> List[str]:
        return [sk for sk, chk in self.chk_sections.items() if chk.isChecked()]

    # ------------------------------------------------------------------
    # 종목 / 프리셋 / 섹션 전환
    # ------------------------------------------------------------------
    def _on_sport_toggled(self, checked: bool):
        if self._updating_ui:
            return
        sport = "hapkido" if checked else "jump_rope"
        self._active_pattern_name = ""
        self.apply_sport_mode(sport, load_default_preset=True)
        self.refresh_patterns_combo()
        self._autosave_state()

    def apply_sport_mode(self, sport: str, load_default_preset: bool = True):
        self._updating_ui = True
        try:
            self.combo_preset.blockSignals(True)
            self.combo_preset.clear()
            for k, p in ROUTINE_PRESETS.items():
                if k == "standard_full":
                    continue
                if p.get("sport") == sport:
                    self.combo_preset.addItem(p["name_kr"], k)
            self.combo_preset.addItem("✏️ [사용자 정의] 직접 구성 (Custom)", "custom")
            self.combo_preset.blockSignals(False)

            if load_default_preset:
                default_key = "jr_standard" if sport == "jump_rope" else "hk_standard"
                idx = self.combo_preset.findData(default_key)
                if idx >= 0:
                    self.combo_preset.setCurrentIndex(idx)
                self._apply_preset_internal(default_key, sport)
        finally:
            self._updating_ui = False
        self.refresh_table_display()
        self.update_cue_defaults()

    def on_preset_changed(self):
        if self._updating_ui:
            return
        pkey = self.combo_preset.currentData()
        if not pkey or pkey == "custom" or pkey not in ROUTINE_PRESETS:
            return
        self._active_pattern_name = ""
        self._updating_ui = True
        try:
            self._apply_preset_internal(pkey, self.get_current_sport())
        finally:
            self._updating_ui = False
        self.refresh_table_display()
        self._autosave_state()

    def _apply_preset_internal(self, pkey: str, sport: str):
        pdata = ROUTINE_PRESETS[pkey]
        secs = set(pdata.get("sections", []))
        for sk, chk in self.chk_sections.items():
            chk.blockSignals(True)
            chk.setChecked(sk in secs)
            chk.blockSignals(False)

        m_dict = WarmupEngine.get_movement_dict()
        target_ids = list(pdata.get("movement_ids", []))
        target_set = set(target_ids)

        # 선택된 프리셋 동작 + 현재 종목의 나머지 동작(체크 해제 상태) 모두 로드
        new_moves: List[Dict[str, Any]] = []
        for mid in target_ids:
            if mid in m_dict:
                m = copy.deepcopy(m_dict[mid])
                m["enabled"] = True
                new_moves.append(m)
        for m in MASTER_MOVEMENTS:
            if m["id"] not in target_set and (sport in m["sports"] or (sport == "jump_rope" and m["section"] == "sec2_conditioning")):
                mc = copy.deepcopy(m)
                mc["enabled"] = False
                new_moves.append(mc)

        self.current_movements = new_moves
        self.lbl_preset_desc.setText(pdata.get("description_kr", ""))
        bpm = int(pdata.get("default_tempo_bpm", 85))
        self.slider_tempo.setValue(bpm)
        self._sync_quick_tempo_buttons(bpm)

    def _on_section_toggled(self):
        if self._updating_ui:
            return
        self.save_table_changes_to_memory()
        checked_secs = set(self.get_checked_sections())

        # 음악줄넘기에서 2.기초체력을 체크했는데 목록에 아직 기초체력 동작이 없으면 자동 추가
        existing_ids = {m["id"] for m in self.current_movements}
        if "sec2_conditioning" in checked_secs:
            for m in MASTER_MOVEMENTS:
                if m["section"] == "sec2_conditioning" and m["id"] not in existing_ids:
                    mc = copy.deepcopy(m)
                    mc["enabled"] = True
                    self.current_movements.append(mc)

        for m in self.current_movements:
            sec = m.get("section", "sec1_warmup")
            m["enabled"] = sec in checked_secs

        # 섹션 순서대로 보기 좋게 정렬
        sec_rank = {"sec0_opening": 0, "sec1_warmup": 1, "sec2_conditioning": 2, "sec3_stretching": 3}
        self.current_movements.sort(key=lambda m: sec_rank.get(m.get("section", "sec1_warmup"), 1))

        self._set_preset_custom()
        self.refresh_table_display()
        self._autosave_state()

    def _set_preset_custom(self):
        idx = self.combo_preset.findData("custom")
        if idx >= 0:
            self.combo_preset.blockSignals(True)
            self.combo_preset.setCurrentIndex(idx)
            self.combo_preset.blockSignals(False)

    # ------------------------------------------------------------------
    # 언어 / 템포 / 진행 / 볼륨 / 상세 패널 토글
    # ------------------------------------------------------------------
    def get_current_lang_order(self) -> str:
        if hasattr(self, "combo_lang_order") and self.combo_lang_order is not None:
            return self.combo_lang_order.currentData() or "en_first"
        return "en_first"

    def _update_lang_sample_label(self):
        lg = self.get_current_lang()
        info = LANGUAGE_LEVELS.get(lg, LANGUAGE_LEVELS["kr"])
        sample = info["sample"]
        if lg in BILINGUAL_LANGS:
            sample = WarmupEngine.reorder_bilingual_text(sample, self.get_current_lang_order())
        self.lbl_lang_sample.setText(f"💬 미리보기 ({info['desc']}): \"{sample}\"")

    def on_language_changed(self):
        if self._updating_ui:
            return
        self._update_lang_sample_label()
        self.update_cue_defaults()
        self.refresh_table_display()
        self._autosave_state()

    def _on_lang_order_changed(self):
        if self._updating_ui:
            return
        self._update_lang_sample_label()
        self.refresh_table_display()
        self._autosave_state()

    def _on_coaching_mode_changed(self):
        if self._updating_ui:
            return
        self.refresh_table_display()
        self._autosave_state()

    def get_beat_8count_sec(self) -> float:
        if hasattr(self, "combo_8count_sec") and self.combo_8count_sec is not None:
            val = self.combo_8count_sec.currentData()
            return float(val) if val is not None else 0.7
        return 0.7

    def get_beat_3x1_sec(self) -> float:
        if hasattr(self, "combo_3x1_sec") and self.combo_3x1_sec is not None:
            val = self.combo_3x1_sec.currentData()
            return float(val) if val is not None else 0.6
        return 0.6

    def get_default_reps_count(self) -> int:
        if hasattr(self, "spin_default_reps") and self.spin_default_reps is not None:
            return max(1, min(50, int(self.spin_default_reps.value())))
        return DEFAULT_REPS_COUNT

    def _on_default_reps_changed(self, val: int):
        if self._updating_ui:
            return
        new_reps = max(1, min(50, int(val)))
        self._updating_ui = True
        try:
            for r_idx, mov in enumerate(self.current_movements):
                raw_ct = mov.get("count_type", "8count_x2")
                norm_ct = LEGACY_COUNT_TYPE_MAP.get(raw_ct, raw_ct)
                if norm_ct in REP_BASED_COUNT_TYPES:
                    mov["repeat_count"] = new_reps
                    w = self.table_moves.cellWidget(r_idx, 5)
                    sp = w if isinstance(w, QSpinBox) else getattr(w, "_spin", None)
                    if isinstance(sp, QSpinBox):
                        sp.blockSignals(True)
                        sp.setValue(max(sp.minimum(), min(sp.maximum(), new_reps)))
                        sp.blockSignals(False)
        finally:
            self._updating_ui = False
        self._update_summary_label()
        self._autosave_state()

    def get_fourth_beat_mode(self) -> str:
        if hasattr(self, "combo_fourth_beat") and self.combo_fourth_beat is not None:
            val = self.combo_fourth_beat.currentData()
            if val in FOURTH_BEAT_MODES:
                return val
        return "with_bot"

    def _on_fourth_beat_mode_changed(self):
        if self._updating_ui:
            return
        mode = self.get_fourth_beat_mode()
        is_students = (mode == "students_only")
        self._updating_ui = True
        try:
            for r_idx, mov in enumerate(self.current_movements):
                raw_ct = mov.get("count_type", "8count_x2")
                norm_ct = LEGACY_COUNT_TYPE_MAP.get(raw_ct, raw_ct)
                if norm_ct in FOURTH_BEAT_COUNT_TYPES:
                    mov["fourth_beat_mode"] = mode
                    w = self.table_moves.cellWidget(r_idx, 5)
                    btn = getattr(w, "_btn_fourth", None)
                    if isinstance(btn, QPushButton):
                        btn.blockSignals(True)
                        btn.setChecked(is_students)
                        _apply_fourth_btn_style(btn, is_students)
                        btn.blockSignals(False)
        finally:
            self._updating_ui = False
        self._autosave_state()

    def _on_beat_sec_changed(self):
        if self._updating_ui:
            return
        self._update_summary_label()
        self._autosave_state()

    def get_conditioning_recovery_mode(self) -> str:
        if hasattr(self, "combo_cond_recovery") and self.combo_cond_recovery is not None:
            val = self.combo_cond_recovery.currentData()
            if val in CONDITIONING_RECOVERY_MODES:
                return val
        return "guide"

    def _on_cond_recovery_changed(self):
        if self._updating_ui:
            return
        self._update_summary_label()
        self._autosave_state()

    def _on_bgm_vol_changed(self, v: int):
        self.lbl_bgm_vol.setText(f"{v}%")
        if not self._updating_ui and not self.slider_bgm.isSliderDown():
            self._autosave_state()

    def _on_voice_vol_changed(self, v: int):
        self.lbl_voice_vol.setText(f"{v}%")
        if not self._updating_ui and not self.slider_voice.isSliderDown():
            self._autosave_state()

    def update_cue_defaults(self):
        lg = self.get_current_lang()
        sport = self.get_current_sport()
        self.txt_start_cue.setText(get_default_start_cue(sport, lg))
        self.txt_end_cue.setText(END_CUES.get(lg, END_CUES["kr"])[0])

    def _on_quick_tempo_clicked(self, bpm: int):
        self.slider_tempo.setValue(bpm)

    def _sync_quick_tempo_buttons(self, bpm: int):
        if bpm <= 76:
            self.btn_speed_slow.setChecked(True)
        elif bpm >= 96:
            self.btn_speed_fast.setChecked(True)
        else:
            self.btn_speed_mid.setChecked(True)

    def on_tempo_changed(self, val: int):
        desc = "느림/스트레칭" if val <= 76 else ("빠름/활기찬" if val >= 96 else "도장 표준")
        self.lbl_tempo.setText(f"{val} BPM ({desc})")
        self._sync_quick_tempo_buttons(val)
        self._update_summary_label()
        if not self._updating_ui and not self.slider_tempo.isSliderDown():
            self._autosave_state()

    def _clamp_height_to_screen(self, desired_h: int):
        try:
            screen = self.screen() or QApplication.primaryScreen()
            if screen is not None:
                avail = screen.availableGeometry()
                max_h = max(560, avail.height() - 50)
                target_h = min(desired_h, max_h)
                self.resize(self.width(), target_h)
                if self.y() + target_h > avail.bottom() - 10:
                    self.move(self.x(), max(avail.top() + 10, avail.bottom() - target_h - 10))
                return
        except Exception:
            pass
        self.resize(self.width(), desired_h)

    def _on_toggle_detail(self, checked: bool):
        self.detail_panel.setVisible(checked)
        self.btn_toggle_detail.setText(
            "🔧 상세 수정 / AI 맞춤 편집 접기 ▲" if checked else "🔧 상세 수정 / AI 맞춤 편집 열기 ▼"
        )
        if checked and self.height() < 840:
            self._clamp_height_to_screen(840)

    # ------------------------------------------------------------------
    # 자동 저장 · 다중 패턴 저장 / 불러오기 / 삭제 / 초기화
    # ------------------------------------------------------------------
    def _build_current_state_payload(self, pattern_name: str = "") -> Dict[str, Any]:
        return {
            "pattern_name": pattern_name or self._active_pattern_name or "",
            "sport_type": self.get_current_sport(),
            "language": self.get_current_lang(),
            "lang_order": self.get_current_lang_order(),
            "coaching_mode": self.combo_coaching_mode.currentData() or "detailed",
            "tempo_bpm": self.slider_tempo.value(),
            "beat_8count_sec": self.get_beat_8count_sec(),
            "beat_3x1_sec": self.get_beat_3x1_sec(),
            "default_reps_count": self.get_default_reps_count(),
            "fourth_beat_mode": self.get_fourth_beat_mode(),
            "conditioning_recovery_mode": self.get_conditioning_recovery_mode(),
            "signal_type": self.combo_signal.currentData() or "next_voice",
            "voice_speaker": self.combo_speaker.currentText(),
            "sections": self.get_checked_sections(),
            "bgm_paths": list(self.bgm_paths),
            "bgm_vol_pct": self.slider_bgm.value(),
            "voice_vol_pct": self.slider_voice.value(),
            "auto_ducking": self.chk_ducking.isChecked(),
            "bgm_on_split_mp3": self.chk_bgm_split_mp3.isChecked(),
            "start_cue": self.txt_start_cue.text().strip(),
            "end_cue": self.txt_end_cue.text().strip(),
            "movements": self.current_movements,
        }

    def _autosave_state(self):
        if self._updating_ui or getattr(self, "_initializing", False):
            return
        try:
            payload = self._build_current_state_payload()
            self.pattern_manager.save_autosave(payload)
        except Exception:
            pass

    def _on_reset_to_default(self):
        reply = QMessageBox.question(
            self,
            "기본 초기화",
            "자동 저장된 수정 내용을 비우고 현재 종목의 기본 권장 코스로 초기화할까요?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.pattern_manager.clear_autosave()
        self._active_pattern_name = ""
        if hasattr(self, "spin_default_reps") and self.spin_default_reps is not None:
            self._updating_ui = True
            self.spin_default_reps.setValue(DEFAULT_REPS_COUNT)
            if hasattr(self, "combo_fourth_beat") and self.combo_fourth_beat is not None:
                fb_idx = self.combo_fourth_beat.findData("with_bot")
                if fb_idx >= 0:
                    self.combo_fourth_beat.setCurrentIndex(fb_idx)
            self._updating_ui = False
        self.apply_sport_mode(self.get_current_sport(), load_default_preset=True)
        self.refresh_patterns_combo()
        self.lbl_status.setText("🔄 기본 권장 코스로 초기화되었습니다.")

    def refresh_patterns_combo(self, select_path: str = ""):
        self.combo_patterns.blockSignals(True)
        self.combo_patterns.clear()
        self.combo_patterns.addItem("-- 저장된 패턴 선택 --", "")
        patterns = self.pattern_manager.list_patterns()
        for p in patterns:
            sp_icon = "🪢" if p["sport_type"] == "jump_rope" else "🥋"
            lg_short = LANGUAGE_LEVELS.get(p["language"], {}).get("short", p["language"])
            label = f"{sp_icon} {p['name']} ({lg_short}, {p['move_count']}동작)"
            self.combo_patterns.addItem(label, p["file_path"])
        if select_path:
            idx = self.combo_patterns.findData(select_path)
            if idx >= 0:
                self.combo_patterns.setCurrentIndex(idx)
        self.combo_patterns.blockSignals(False)

    def _on_save_pattern(self):
        self.save_table_changes_to_memory()
        default_title = self._active_pattern_name or (
            "음악줄넘기 루틴" if self.get_current_sport() == "jump_rope" else "합기도 루틴"
        )
        name, ok = QInputDialog.getText(
            self,
            "💾 패턴 저장",
            "저장할 패턴 이름을 입력하세요 (요일·반별 여러 개 저장 가능):\n예) 월수금 합기도 / 초등부 음악줄넘기 / 유치부 영어 최하",
            QLineEdit.EchoMode.Normal,
            default_title,
        )
        if not ok or not name.strip():
            return

        clean_name = name.strip()
        self._active_pattern_name = clean_name
        payload = self._build_current_state_payload(pattern_name=clean_name)
        saved_path = self.pattern_manager.save_pattern(clean_name, payload)
        self.refresh_patterns_combo(select_path=saved_path)
        self._autosave_state()
        self.lbl_status.setText(f"✅ '{clean_name}' 패턴이 저장되었습니다.")

    def _on_pattern_selected(self):
        if self._updating_ui:
            return
        fp = self.combo_patterns.currentData()
        if not fp or not os.path.exists(fp):
            return
        try:
            data = self.pattern_manager.load_pattern(fp)
            self._apply_loaded_pattern_dict(data, is_autosave=False)
            self._autosave_state()
            self.lbl_status.setText(f"📂 '{data.get('pattern_name', '')}' 패턴을 불러왔습니다.")
        except Exception as e:
            QMessageBox.warning(self, "패턴 불러오기 오류", f"패턴을 불러올 수 없습니다:\n{e}")

    def _on_delete_pattern(self):
        fp = self.combo_patterns.currentData()
        if not fp:
            QMessageBox.information(self, "알림", "삭제할 저장 패턴을 먼저 선택해 주세요.")
            return
        reply = QMessageBox.question(
            self,
            "패턴 삭제",
            f"선택한 패턴('{self.combo_patterns.currentText()}')을 삭제하시겠습니까?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.pattern_manager.delete_pattern(fp)
            self._active_pattern_name = ""
            self.refresh_patterns_combo()
            self._autosave_state()
            self.lbl_status.setText("🗑️ 선택한 패턴이 삭제되었습니다.")

    def _apply_loaded_pattern_dict(self, data: Dict[str, Any], is_autosave: bool = False):
        self._updating_ui = True
        try:
            sport = data.get("sport_type", "hapkido")
            if sport == "jump_rope":
                self.rb_sport_jumprope.setChecked(True)
            else:
                self.rb_sport_hapkido.setChecked(True)

            self.combo_preset.blockSignals(True)
            self.combo_preset.clear()
            for k, p in ROUTINE_PRESETS.items():
                if k != "standard_full" and p.get("sport") == sport:
                    self.combo_preset.addItem(p["name_kr"], k)
            self.combo_preset.addItem("✏️ [사용자 정의] 직접 구성 (Custom)", "custom")
            self.combo_preset.setCurrentIndex(self.combo_preset.count() - 1)
            self.combo_preset.blockSignals(False)

            secs = set(data.get("sections", []))
            if not secs and data.get("movements"):
                secs = {m.get("section", "sec1_warmup") for m in data["movements"] if m.get("enabled", True)}
            for sk, chk in self.chk_sections.items():
                chk.blockSignals(True)
                chk.setChecked(sk in secs)
                chk.blockSignals(False)

            lg = normalize_lang_code(data.get("language", "kr"))
            if lg in self.lang_radios:
                self.lang_radios[lg].setChecked(True)
            lo_idx = self.combo_lang_order.findData(data.get("lang_order", "en_first"))
            if lo_idx >= 0:
                self.combo_lang_order.setCurrentIndex(lo_idx)
            self._update_lang_sample_label()

            cm_idx = self.combo_coaching_mode.findData(data.get("coaching_mode", "detailed"))
            if cm_idx >= 0:
                self.combo_coaching_mode.setCurrentIndex(cm_idx)

            bpm = int(data.get("tempo_bpm", 85))
            self.slider_tempo.setValue(bpm)
            self._sync_quick_tempo_buttons(bpm)

            b8_target = float(data.get("beat_8count_sec", 0.7) or 0.7)
            for i in range(self.combo_8count_sec.count()):
                if abs(float(self.combo_8count_sec.itemData(i)) - b8_target) < 0.02:
                    self.combo_8count_sec.setCurrentIndex(i)
                    break

            b3_target = max(0.5, float(data.get("beat_3x1_sec", 0.6) or 0.6))
            for i in range(self.combo_3x1_sec.count()):
                if abs(float(self.combo_3x1_sec.itemData(i)) - b3_target) < 0.02:
                    self.combo_3x1_sec.setCurrentIndex(i)
                    break

            if hasattr(self, "spin_default_reps") and self.spin_default_reps is not None:
                try:
                    def_reps = int(data.get("default_reps_count", DEFAULT_REPS_COUNT) or DEFAULT_REPS_COUNT)
                except (TypeError, ValueError):
                    def_reps = DEFAULT_REPS_COUNT
                self.spin_default_reps.setValue(max(1, min(50, def_reps)))

            if hasattr(self, "combo_fourth_beat") and self.combo_fourth_beat is not None:
                fb_mode = data.get("fourth_beat_mode", "with_bot")
                fb_idx = self.combo_fourth_beat.findData(fb_mode if fb_mode in FOURTH_BEAT_MODES else "with_bot")
                self.combo_fourth_beat.setCurrentIndex(fb_idx if fb_idx >= 0 else 0)

            if hasattr(self, "combo_cond_recovery"):
                rec_mode = data.get("conditioning_recovery_mode", "guide")
                r_idx = self.combo_cond_recovery.findData(rec_mode)
                self.combo_cond_recovery.setCurrentIndex(r_idx if r_idx >= 0 else 0)

            sig_idx = self.combo_signal.findData(data.get("signal_type", "next_voice"))
            if sig_idx >= 0:
                self.combo_signal.setCurrentIndex(sig_idx)

            sp_txt = data.get("voice_speaker", "")
            if sp_txt:
                sp_idx = self.combo_speaker.findText(sp_txt)
                if sp_idx >= 0:
                    self.combo_speaker.setCurrentIndex(sp_idx)

            if "bgm_paths" in data:
                self.bgm_paths = [p for p in data["bgm_paths"] if p]
                self._update_bgm_label()
            if "bgm_vol_pct" in data:
                self.slider_bgm.setValue(int(data["bgm_vol_pct"]))
            if "voice_vol_pct" in data:
                self.slider_voice.setValue(int(data["voice_vol_pct"]))
            if "auto_ducking" in data:
                self.chk_ducking.setChecked(bool(data["auto_ducking"]))
            if "bgm_on_split_mp3" in data:
                self.chk_bgm_split_mp3.setChecked(bool(data["bgm_on_split_mp3"]))

            if data.get("movements"):
                self.current_movements = copy.deepcopy(data["movements"])
            if "start_cue" in data:
                self.txt_start_cue.setText(data["start_cue"])
            if "end_cue" in data:
                self.txt_end_cue.setText(data["end_cue"])

            p_name = (data.get("pattern_name") or "").strip()
            if not is_autosave:
                self._active_pattern_name = p_name
                self.lbl_preset_desc.setText(f"불러온 패턴: {p_name or '사용자 정의'}")
            else:
                self._active_pattern_name = p_name
                self.lbl_preset_desc.setText(
                    f"자동 복원됨: {p_name}" if p_name else "자동 복원된 마지막 편집 설정"
                )
        finally:
            self._updating_ui = False
        self.refresh_table_display()

    # ------------------------------------------------------------------
    # 표(Table) 렌더링 및 편집
    # ------------------------------------------------------------------
    def refresh_table_display(self):
        self._updating_ui = True
        try:
            self.table_moves.blockSignals(True)
            self.table_moves.setRowCount(0)

            lang = self.get_current_lang()
            mode = self.combo_coaching_mode.currentData() or "detailed"

            for row_idx, mov in enumerate(self.current_movements):
                self.table_moves.insertRow(row_idx)

                # Col 0: 체크박스
                chk_item = QTableWidgetItem()
                chk_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                chk_item.setCheckState(Qt.CheckState.Checked if mov.get("enabled", True) else Qt.CheckState.Unchecked)
                self.table_moves.setItem(row_idx, 0, chk_item)

                # Col 1: 코스 구분 (읽기 전용)
                sec_key = mov.get("section", "sec1_warmup")
                sec_short = WARMUP_SECTIONS.get(sec_key, {}).get("title", sec_key).split(" ")[0]
                sec_item = QTableWidgetItem(sec_short)
                sec_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                self.table_moves.setItem(row_idx, 1, sec_item)

                name_text, cue_text = WarmupEngine.get_movement_text(
                    mov, lang, mode, lang_order=self.get_current_lang_order()
                )

                # Col 2: 동작 명칭
                name_item = QTableWidgetItem(name_text)
                self.table_moves.setItem(row_idx, 2, name_item)

                # Col 3: 사범 멘트
                cue_item = QTableWidgetItem(cue_text)
                self.table_moves.setItem(row_idx, 3, cue_item)

                # Col 4: 구령 방식 콤보
                ct_combo = QComboBox()
                for ck, clabel in COUNT_TYPE_LABELS.items():
                    ct_combo.addItem(clabel, ck)
                raw_ct = mov.get("count_type", "8count_x2")
                cur_ct = LEGACY_COUNT_TYPE_MAP.get(raw_ct, raw_ct)
                c_idx = ct_combo.findData(cur_ct)
                ct_combo.setCurrentIndex(c_idx if c_idx >= 0 else 0)
                ct_combo.currentIndexChanged.connect(lambda _, r=row_idx, cb=ct_combo: self._on_row_count_changed(r, cb))
                self.table_moves.setCellWidget(row_idx, 4, ct_combo)

                # Col 5: 횟수/초 커스텀 스핀박스
                self._set_row_repeat_widget(row_idx)

                # Col 6: 개별 미리듣기(▶) + 한글·영어 수정(✏️) 버튼
                act_widget = QWidget()
                act_layout = QHBoxLayout(act_widget)
                act_layout.setContentsMargins(2, 0, 2, 0)
                act_layout.setSpacing(4)

                btn_play = QPushButton("▶")
                btn_play.setFixedWidth(28)
                btn_play.setToolTip("이 동작만 미리듣기")
                btn_play.setStyleSheet(
                    "padding: 3px 4px; border-radius: 4px; background-color: #eff6ff; "
                    "color: #1d4ed8; border: 1px solid #93c5fd; font-weight: bold;"
                )
                btn_play.clicked.connect(lambda _, r=row_idx: self.preview_single_row(r))

                btn_edit = QPushButton("✏️ 수정")
                btn_edit.setToolTip("이 동작의 한글/영어 명칭·지시어 및 AI 영어 맞추기 편집")
                btn_edit.setStyleSheet(
                    "padding: 3px 8px; border-radius: 4px; background-color: #334155; color: #f8fafc; border: 1px solid #64748b;"
                    if _is_dark_theme()
                    else "padding: 3px 8px; border-radius: 4px; background-color: #f1f5f9; color: #0f172a; border: 1px solid #cbd5e1;"
                )
                btn_edit.clicked.connect(lambda _, r=row_idx: self.edit_movement_at_row(r))

                act_layout.addWidget(btn_play)
                act_layout.addWidget(btn_edit)
                self.table_moves.setCellWidget(row_idx, 6, act_widget)

            self.table_moves.blockSignals(False)
        finally:
            self._updating_ui = False
        self._update_summary_label()

    def _set_row_repeat_widget(self, row: int):
        if not (0 <= row < len(self.current_movements)):
            return
        mov = self.current_movements[row]
        raw_ct = mov.get("count_type", "8count_x2")
        norm_ct = LEGACY_COUNT_TYPE_MAP.get(raw_ct, raw_ct)
        spec = get_repeat_count_spec(raw_ct, default_reps=self.get_default_reps_count())
        if not spec["customizable"]:
            lbl = QLabel("-")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet(
                f"color: {'#94a3b8' if _is_dark_theme() else '#64748b'}; background-color: transparent;"
            )
            self.table_moves.setCellWidget(row, 5, lbl)
            return

        sp = _NoWheelSpinBox()
        sp.setRange(spec["min"], spec["max"])
        sp.setSuffix(spec["unit"])
        sp.setAlignment(Qt.AlignmentFlag.AlignCenter)
        try:
            cur_val = int(mov.get("repeat_count")) if mov.get("repeat_count") is not None else 0
        except (TypeError, ValueError):
            cur_val = 0
        target_val = max(spec["min"], min(spec["max"], cur_val if cur_val > 0 else spec["default"]))
        sp.blockSignals(True)
        sp.setValue(target_val)
        sp.blockSignals(False)
        sp.setToolTip(f"{spec['min']}~{spec['max']}{spec['unit']} 커스텀 (기본 {spec['default']}{spec['unit']})")
        sp.valueChanged.connect(lambda val, r=row: self._on_row_repeat_changed(r, val))

        if norm_ct in FOURTH_BEAT_COUNT_TYPES:
            sp.setFixedWidth(64)
            eff_fb = mov.get("fourth_beat_mode") or self.get_fourth_beat_mode()
            is_students = (eff_fb == "students_only")
            btn_mode = QPushButton()
            btn_mode.setCheckable(True)
            btn_mode.setFixedWidth(50)
            btn_mode.setChecked(is_students)
            _apply_fourth_btn_style(btn_mode, is_students)
            btn_mode.toggled.connect(
                lambda checked, r=row, b=btn_mode: self._on_row_fourth_beat_toggled(r, checked, b)
            )
            container = QWidget()
            container.setStyleSheet("background-color: transparent;")
            lay = QHBoxLayout(container)
            lay.setContentsMargins(2, 0, 2, 0)
            lay.setSpacing(3)
            lay.addWidget(sp)
            lay.addWidget(btn_mode)
            container._spin = sp
            container._btn_fourth = btn_mode
            self.table_moves.setCellWidget(row, 5, container)
        else:
            sp.setFixedWidth(72)
            self.table_moves.setCellWidget(row, 5, sp)

    def _on_row_fourth_beat_toggled(self, row: int, checked: bool, btn: QPushButton):
        _apply_fourth_btn_style(btn, checked)
        if self._updating_ui or not (0 <= row < len(self.current_movements)):
            return
        self.current_movements[row]["fourth_beat_mode"] = "students_only" if checked else "with_bot"
        self._set_preset_custom()
        self._autosave_state()

    def _on_row_repeat_changed(self, row: int, val: int):
        if self._updating_ui or not (0 <= row < len(self.current_movements)):
            return
        self.current_movements[row]["repeat_count"] = int(val)
        self._set_preset_custom()
        self._update_summary_label()
        self._autosave_state()

    def edit_movement_at_row(self, row: int):
        if not (0 <= row < len(self.current_movements)):
            return
        self.save_table_changes_to_memory()
        dlg = MovementEditDialog(
            self.current_movements[row],
            current_lang=self.get_current_lang(),
            sport_type=self.get_current_sport(),
            default_reps=self.get_default_reps_count(),
            default_fourth_beat=self.get_fourth_beat_mode(),
            parent=self,
        )
        if dlg.exec():
            updated = dlg.get_updated_movement()
            self.current_movements[row] = updated
            self._set_preset_custom()
            self.refresh_table_display()
            self.table_moves.selectRow(row)
            self._autosave_state()
            self.lbl_status.setText(f"✅ '{updated.get('name_kr', '')}' 수정 내용이 반영 및 자동 저장되었습니다.")

    def _on_table_item_changed(self, item: QTableWidgetItem):
        if self._updating_ui:
            return
        self.save_table_changes_to_memory()
        self._set_preset_custom()
        self._update_summary_label()
        self._autosave_state()

    def _on_row_count_changed(self, row: int, combo: QComboBox):
        if self._updating_ui or not (0 <= row < len(self.current_movements)):
            return
        mov = self.current_movements[row]
        old_ct = mov.get("count_type", "8count_x2")
        new_ct = combo.currentData() or "8count_x2"
        def_reps = self.get_default_reps_count()
        old_spec = get_repeat_count_spec(old_ct, default_reps=def_reps)
        new_spec = get_repeat_count_spec(new_ct, default_reps=def_reps)
        mov["count_type"] = new_ct

        if not new_spec["customizable"]:
            mov.pop("repeat_count", None)
        else:
            try:
                cur_rc = int(mov.get("repeat_count")) if mov.get("repeat_count") is not None else 0
            except (TypeError, ValueError):
                cur_rc = 0
            if old_spec["family"] != new_spec["family"] or cur_rc <= 0:
                mov["repeat_count"] = new_spec["default"]
            else:
                mov["repeat_count"] = max(new_spec["min"], min(new_spec["max"], cur_rc))

        norm_new_ct = LEGACY_COUNT_TYPE_MAP.get(new_ct, new_ct)
        if norm_new_ct not in FOURTH_BEAT_COUNT_TYPES:
            mov.pop("fourth_beat_mode", None)

        self._updating_ui = True
        try:
            self._set_row_repeat_widget(row)
        finally:
            self._updating_ui = False

        self._set_preset_custom()
        self._update_summary_label()
        self._autosave_state()

    def save_table_changes_to_memory(self):
        lang = self.get_current_lang()
        mode = self.combo_coaching_mode.currentData() or "detailed"
        def_reps = self.get_default_reps_count()
        for row in range(self.table_moves.rowCount()):
            if row >= len(self.current_movements):
                break
            chk_item = self.table_moves.item(row, 0)
            name_item = self.table_moves.item(row, 2)
            cue_item = self.table_moves.item(row, 3)
            ct_widget = self.table_moves.cellWidget(row, 4)
            rep_widget = self.table_moves.cellWidget(row, 5)

            if chk_item:
                self.current_movements[row]["enabled"] = chk_item.checkState() == Qt.CheckState.Checked
            WarmupEngine.set_movement_text(
                self.current_movements[row],
                lang,
                mode,
                new_name=name_item.text() if name_item else None,
                new_cue=cue_item.text() if cue_item else None,
            )
            if isinstance(ct_widget, QComboBox):
                self.current_movements[row]["count_type"] = ct_widget.currentData()
            ct_val = self.current_movements[row].get("count_type", "8count_x2")
            norm_ct_val = LEGACY_COUNT_TYPE_MAP.get(ct_val, ct_val)
            spec = get_repeat_count_spec(ct_val, default_reps=def_reps)
            sp = rep_widget if isinstance(rep_widget, QSpinBox) else getattr(rep_widget, "_spin", None)
            if isinstance(sp, QSpinBox) and spec["customizable"]:
                self.current_movements[row]["repeat_count"] = max(
                    spec["min"], min(spec["max"], int(sp.value()))
                )
            elif not spec["customizable"]:
                self.current_movements[row].pop("repeat_count", None)
            btn_f = getattr(rep_widget, "_btn_fourth", None)
            if norm_ct_val in FOURTH_BEAT_COUNT_TYPES and isinstance(btn_f, QPushButton):
                self.current_movements[row]["fourth_beat_mode"] = (
                    "students_only" if btn_f.isChecked() else "with_bot"
                )
            elif norm_ct_val not in FOURTH_BEAT_COUNT_TYPES:
                self.current_movements[row].pop("fourth_beat_mode", None)

    def _update_summary_label(self):
        enabled = [m for m in self.current_movements if m.get("enabled", True)]
        est_sec = 0.0
        b8 = self.get_beat_8count_sec()
        b3 = self.get_beat_3x1_sec()
        def_reps = self.get_default_reps_count()
        bpm = max(45, min(140, self.slider_tempo.value()))
        beat_interval = 60.0 / bpm
        fixed_8 = {
            "8count_x2_06": 0.60, "8count_x2_07": 0.70, "8count_x2_08": 0.80,
            "8count_x2_09": 0.90, "8count_x2_10": 1.00,
        }
        fixed_3 = {
            "reps_3x1_05": 0.50, "reps_3x1_06": 0.60,
            "reps_3x1_07": 0.70, "reps_3x1_08": 0.80, "reps_3x1_10": 1.00,
        }
        rec_mode = self.get_conditioning_recovery_mode()
        rec_extra = {"guide": 4.2, "delay_short": 2.5, "delay_mid": 4.0}.get(rec_mode, 0.0)
        for m in enabled:
            raw_ct = m.get("count_type", "8count_x2")
            ct = LEGACY_COUNT_TYPE_MAP.get(raw_ct, raw_ct)
            spec = get_repeat_count_spec(ct, default_reps=def_reps)
            try:
                rc_raw = int(m.get("repeat_count")) if m.get("repeat_count") is not None else 0
            except (TypeError, ValueError):
                rc_raw = 0
            eff_cnt = (
                max(spec["min"], min(spec["max"], rc_raw if rc_raw > 0 else spec["default"]))
                if spec["customizable"]
                else 0
            )
            if ct == "cue_only":
                est_sec += 4.5 + float(m.get("wait_after_sec", 0.0) or 0.0)
            elif ct in ("8count_x2", "8count_x1", "8count_x4", "forward_back_8count"):
                est_sec += 5.0 + b8 * 8 * eff_cnt
            elif ct == "8count_both":
                est_sec += 5.0 + b8 * 16 * eff_cnt + 1.2
            elif ct in fixed_8:
                est_sec += 5.0 + fixed_8[ct] * 8 * eff_cnt
            elif ct == "reps_3x1":
                est_sec += 5.0 + b3 * 4 * eff_cnt
            elif ct in fixed_3:
                est_sec += 5.0 + fixed_3[ct] * 4 * eff_cnt
            elif ct in ("cadence_10reps", "reps_10"):
                cad_step = max(0.42, min(0.62, beat_interval * 0.68))
                est_sec += 5.0 + cad_step * 4 * eff_cnt
            elif ct == "single_rep_10":
                rep_step = max(1.5, beat_interval * 2.5)
                est_sec += 5.0 + rep_step * eff_cnt
            elif ct == "alternate_20reps":
                alt_step = max(0.45, beat_interval * 0.85)
                est_sec += 5.0 + alt_step * 2 * eff_cnt
            elif ct.startswith("hold_"):
                est_sec += 4.0 + float(eff_cnt)
            elif ct == "bridge_pattern":
                est_sec += 24.0
            else:
                est_sec += float(m.get("default_duration_sec", 16.0) or 16.0)
            if m.get("section") == "sec2_conditioning" and ct != "cue_only":
                est_sec += rec_extra
        mm, ss = divmod(int(est_sec), 60)
        bgm_txt = f"BGM {len(self.bgm_paths)}곡" if self.bgm_paths else "BGM 없음"
        self.lbl_summary.setText(f"선택 동작 {len(enabled)}개 | 예상 약 {mm}분 {ss}초 | {bgm_txt}")

    def add_custom_movement(self):
        self.save_table_changes_to_memory()
        name, ok = QInputDialog.getText(self, "동작 추가", "추가할 동작 이름을 입력하세요:")
        if not ok or not name.strip():
            return
        n = name.strip()
        new_mov = {
            "id": f"custom_{uuid.uuid4().hex[:6]}",
            "section": "sec1_warmup",
            "sports": [self.get_current_sport()],
            "body_group": f"custom_{uuid.uuid4().hex[:4]}",
            "is_other_side": False,
            "enabled": True,
            "name_kr": n,
            "name_en": n,
            "instruction_kr": f"{n} 시작합니다! 준비, 시작!",
            "instruction_en_1": f"{n}! Ready!",
            "instruction_en_2": f"{n}! Ready, go!",
            "instruction_en_3": f"{n}! Let's go!",
            "instruction_en_only_1": f"{n}! Go!",
            "instruction_en_only_2": f"{n}! Ready, go!",
            "instruction_en_4": f"{n}! Ready, go!",
            "instruction_en_5": f"{n}! Ready, go!",
            "instruction_en_6": f"{n}! Ready, go!",
            "short_cue_kr": f"{n}, 시작!",
            "short_cue_en_1": f"{n}! Go!",
            "short_cue_en_2": f"{n}! Go!",
            "short_cue_en_3": f"{n}! Let's go!",
            "short_cue_en_only_1": f"{n}!",
            "short_cue_en_only_2": f"{n}! Go!",
            "short_cue_en_4": f"{n}, go!",
            "short_cue_en_5": f"{n}, go!",
            "short_cue_en_6": f"{n}, begin!",
            "count_type": "8count_x2",
            "default_duration_sec": 10.0,
            "wait_after_sec": 0.0,
        }
        self.current_movements.append(new_mov)
        self._set_preset_custom()
        self.refresh_table_display()
        self._autosave_state()

    def delete_selected_movement(self):
        row = self.table_moves.currentRow()
        if not (0 <= row < len(self.current_movements)):
            return
        self.save_table_changes_to_memory()
        self.current_movements.pop(row)
        self._set_preset_custom()
        self.refresh_table_display()
        self._autosave_state()

    def move_item_up(self):
        row = self.table_moves.currentRow()
        if row <= 0:
            return
        self.save_table_changes_to_memory()
        self.current_movements[row - 1], self.current_movements[row] = (
            self.current_movements[row],
            self.current_movements[row - 1],
        )
        self._set_preset_custom()
        self.refresh_table_display()
        self.table_moves.selectRow(row - 1)
        self._autosave_state()

    def move_item_down(self):
        row = self.table_moves.currentRow()
        if row < 0 or row >= len(self.current_movements) - 1:
            return
        self.save_table_changes_to_memory()
        self.current_movements[row + 1], self.current_movements[row] = (
            self.current_movements[row],
            self.current_movements[row + 1],
        )
        self._set_preset_custom()
        self.refresh_table_display()
        self.table_moves.selectRow(row + 1)
        self._autosave_state()

    def toggle_all_checks(self, checked: bool):
        self._updating_ui = True
        try:
            self.table_moves.blockSignals(True)
            for row in range(self.table_moves.rowCount()):
                item = self.table_moves.item(row, 0)
                if item:
                    item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                if row < len(self.current_movements):
                    self.current_movements[row]["enabled"] = checked
            self.table_moves.blockSignals(False)
        finally:
            self._updating_ui = False
        self._update_summary_label()
        self._autosave_state()

    # ------------------------------------------------------------------
    # AI 자동완성 & 한글 수정 후 재작성 (스샷 2번 버그 완전 수정)
    # ------------------------------------------------------------------
    def _set_warmup_ai_buttons_state(self, enabled: bool, busy_text: str = ""):
        self.btn_ai_warmup_gen.setEnabled(enabled)
        self.btn_ai_warmup_refine.setEnabled(enabled)
        self.btn_ai_warmup_gen.setText(busy_text if (not enabled and busy_text) else "✨ AI 템플릿 생성")
        self.btn_ai_warmup_refine.setText("⏳ 재작성 중..." if not enabled else "🔄 수정한 한글로 영어 맞추기")

    def _on_open_ai_settings_warmup(self):
        dlg = GlobalAISettingsDialog(self)
        if dlg.exec():
            common = load_common_settings()
            common_doc = (common.get("common_info", "") or common.get("common_doc_text", "")).strip()
            if common_doc and not getattr(self, "_ai_loaded_doc_text", ""):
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
            default_url,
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
            self.txt_ai_warmup_prompt.setPlainText("[구글 드라이브 링크] 수련계획표 기반 준비운동")
        self._on_ai_generate_warmup()

    def _on_ai_load_file_warmup(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "수련계획표 / 준비운동 메모 파일 불러오기",
            "",
            "문서 파일 (*.txt *.md *.docx *.csv *.json);;모든 파일 (*)",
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
            self.txt_ai_warmup_prompt.setPlainText(f"[{base_name}] 파일 기반 준비운동")
        self._on_ai_generate_warmup()

    def _on_ai_generate_warmup(self):
        user_prompt = compose_hangul_jamo(self.txt_ai_warmup_prompt.toPlainText().strip())
        doc_text = getattr(self, "_ai_loaded_doc_text", "")
        if not doc_text:
            common = load_common_settings()
            doc_text = (common.get("common_info", "") or common.get("common_doc_text", "")).strip()

        if not user_prompt and not doc_text:
            QMessageBox.information(
                self,
                "준비운동 요구사항 입력 안내",
                "요구사항을 입력하거나 [🔗 구글링크] / [📂 파일]을 선택해 주세요.",
            )
            self.txt_ai_warmup_prompt.setFocus()
            return

        lang_mode = self.get_current_lang()
        self._set_warmup_ai_buttons_state(False, "⏳ 생성 중...")
        self.lbl_status.setText("🤖 요구사항에 맞는 준비운동·스트레칭 템플릿을 생성 중입니다...")

        self._ai_warmup_worker = AIWarmupWorker(
            prompt=user_prompt,
            lang_mode=lang_mode,
            doc_text=doc_text,
            refine_mode=False,
            sport_type=self.get_current_sport(),
            parent=self,
        )
        self._ai_warmup_worker.finished_ok.connect(self._on_ai_warmup_finished)
        self._ai_warmup_worker.failed.connect(self._on_ai_warmup_failed)
        self._ai_warmup_worker.finished.connect(self._ai_warmup_worker.deleteLater)
        self._ai_warmup_worker.start()

    def _on_ai_refine_warmup(self):
        self.save_table_changes_to_memory()
        active_moves = [m for m in self.current_movements if m.get("enabled", True)]
        if not active_moves:
            QMessageBox.information(self, "선택된 동작 없음", "표에서 최소 1개 이상의 동작을 선택해 주세요.")
            return

        user_prompt = compose_hangul_jamo(self.txt_ai_warmup_prompt.toPlainText().strip())
        lang_mode = self.get_current_lang()
        self._set_warmup_ai_buttons_state(False, "⏳ 재작성 중...")
        self.lbl_status.setText("🔄 표에서 수정한 한글 동작에 맞춰 영어 구령을 다시 생성 중입니다...")

        self._ai_warmup_worker = AIWarmupWorker(
            prompt=user_prompt,
            lang_mode=lang_mode,
            refine_mode=True,
            current_movements=active_moves,
            sport_type=self.get_current_sport(),
            parent=self,
        )
        self._ai_warmup_worker.finished_ok.connect(self._on_ai_warmup_finished)
        self._ai_warmup_worker.failed.connect(self._on_ai_warmup_failed)
        self._ai_warmup_worker.finished.connect(self._ai_warmup_worker.deleteLater)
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
            self._set_preset_custom()
            self.lbl_preset_desc.setText("✨ AI 맞춤형 즉석 준비운동·스트레칭 루틴이 적용되었습니다.")
            self.refresh_table_display()
            if not self.detail_panel.isVisible():
                self.btn_toggle_detail.setChecked(True)
        self._autosave_state()

        self.lbl_status.setText("✨ AI 템플릿 생성 완료! 바로 음원을 생성하거나 표에서 수정하세요.")

    def _on_ai_warmup_failed(self, err_msg: str):
        self._set_warmup_ai_buttons_state(True)
        self.lbl_status.setText(f"⚠️ AI 생성 오류: {err_msg}")
        QMessageBox.warning(self, "AI 자동완성 오류", f"준비운동 템플릿 생성 중 오류가 발생했습니다:\n{err_msg}")

    # ------------------------------------------------------------------
    # JSON 파일 내보내기 / 불러오기 & BGM 선택
    # ------------------------------------------------------------------
    def save_custom_template(self):
        self.save_table_changes_to_memory()
        save_path, _ = QFileDialog.getSaveFileName(
            self, "나만의 준비운동 템플릿 저장", "나만의_준비운동_루틴.json", "JSON Files (*.json)"
        )
        if not save_path:
            return
        if not save_path.endswith(".json"):
            save_path += ".json"

        data = self._build_current_state_payload(
            pattern_name=os.path.splitext(os.path.basename(save_path))[0]
        )
        try:
            with open(save_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            QMessageBox.information(self, "저장 완료", f"템플릿이 저장되었습니다:\n{os.path.basename(save_path)}")
        except Exception as e:
            QMessageBox.critical(self, "저장 오류", f"템플릿 저장 중 오류:\n{e}")

    def load_custom_template(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self, "준비운동 템플릿 불러오기", "", "JSON Files (*.json)"
        )
        if not file_path or not os.path.exists(file_path):
            return
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not data.get("movements"):
                QMessageBox.warning(self, "형식 오류", "템플릿 파일 내에 동작(movements) 데이터가 없습니다.")
                return
            self._apply_loaded_pattern_dict(data)
            self._autosave_state()
            self.lbl_status.setText(f"📂 템플릿 '{os.path.basename(file_path)}' 불러오기 완료.")
        except Exception as e:
            QMessageBox.critical(self, "불러오기 오류", f"템플릿을 읽을 수 없습니다:\n{e}")

    def choose_bgm(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "배경음악(BGM) 선택 (여러 곡 가능)", "", "Audio Files (*.mp3 *.wav *.ogg *.m4a)"
        )
        if files:
            for fp in files:
                if fp not in self.bgm_paths:
                    self.bgm_paths.append(fp)
            self._update_bgm_label()
            self._autosave_state()

    def _update_bgm_label(self):
        if not self.bgm_paths:
            self.lbl_bgm.setText("배경음악: 미지정 (음성·효과음만 출력)")
        else:
            names = ", ".join([os.path.basename(f) for f in self.bgm_paths[:2]])
            if len(self.bgm_paths) > 2:
                names += f" 외 {len(self.bgm_paths) - 2}곡"
            self.lbl_bgm.setText(f"🎶 BGM {len(self.bgm_paths)}곡: {names}")
        self._update_summary_label()

    def clear_bgm(self):
        self.bgm_paths = []
        self._update_bgm_label()
        self._autosave_state()

    # ------------------------------------------------------------------
    # 음원 생성 실행 & 결과 처리
    # ------------------------------------------------------------------
    def _set_export_buttons_enabled(self, enabled: bool):
        self.btn_generate_timeline.setEnabled(enabled)
        self.btn_generate_file.setEnabled(enabled)
        self.btn_generate_folder_mp3.setEnabled(enabled)
        for pb in (self.btn_preview_warmup, self.btn_preview_3x1, self.btn_preview_cond, self.btn_preview_template):
            pb.setEnabled(enabled)

    def preview_sample(self, kind: str):
        self.save_table_changes_to_memory()
        m_dict = WarmupEngine.get_movement_dict()
        sport = self.get_current_sport()
        def_reps = self.get_default_reps_count()

        def _pick_one(mid: str, count_type: Optional[str] = None, repeat_count: Optional[int] = None) -> List[Dict[str, Any]]:
            if mid not in m_dict:
                return []
            mv = copy.deepcopy(m_dict[mid])
            mv["enabled"] = True
            if count_type is not None:
                mv["count_type"] = count_type
            if repeat_count is not None:
                mv["repeat_count"] = repeat_count
            return [mv]

        if kind == "warmup":
            mid = "jr_wrist_ankle" if sport == "jump_rope" else "hk_neck_ud"
            self._start_preview(
                _pick_one(mid, count_type="8count_x2", repeat_count=2),
                "준비운동 8박자 미리듣기",
                include_start_end=False,
                use_bgm=False,
                recovery_override="none",
            )
        elif kind == "reps_3x1":
            sample_reps = min(3, def_reps)
            fb_lbl = "아이들 응답" if self.get_fourth_beat_mode() == "students_only" else "봇 함께"
            self._start_preview(
                _pick_one("hk_jumping_jack_3x1", count_type="reps_3x1", repeat_count=sample_reps),
                f"3회 반복 1회 구령 미리듣기 ({fb_lbl} · {sample_reps}회 샘플)",
                include_start_end=False,
                use_bgm=False,
                recovery_override="none",
            )
        elif kind == "conditioning":
            sample_reps = min(2, def_reps)
            self._start_preview(
                _pick_one("hk_squat_jump_3x1", count_type="reps_3x1", repeat_count=sample_reps),
                "기초체력+호흡 미리듣기",
                include_start_end=False,
                use_bgm=False,
            )
        else:
            if sport == "jump_rope":
                moves = (
                    _pick_one("jr_wrist_ankle", count_type="8count_x1", repeat_count=1)
                    + _pick_one("jr_breathing_cool")
                )
            else:
                moves = (
                    _pick_one("hk_neck_ud", count_type="8count_x1", repeat_count=1)
                    + _pick_one("hk_jumping_jack_3x1", count_type="reps_3x1", repeat_count=min(2, def_reps))
                )
            self._start_preview(
                moves,
                "기본 템플릿 예시 미리듣기",
                include_start_end=True,
                use_bgm=True,
            )

    def preview_single_row(self, row: int):
        if not (0 <= row < len(self.current_movements)):
            return
        self.save_table_changes_to_memory()
        mv = copy.deepcopy(self.current_movements[row])
        mv["enabled"] = True
        self._start_preview(
            [mv],
            label=mv.get("name_kr") or "선택 동작",
            include_start_end=False,
            use_bgm=False,
        )

    def _start_preview(
        self,
        movements: List[Dict[str, Any]],
        label: str,
        include_start_end: bool = False,
        use_bgm: bool = False,
        recovery_override: Optional[str] = None,
    ):
        if not movements:
            QMessageBox.information(self, "미리듣기 안내", "재생할 동작이 없습니다.")
            return
        if self._preview_thread is not None and self._preview_thread.isRunning():
            self.lbl_status.setText("⏳ 이전 미리듣기를 생성 중입니다. 잠시만 기다려 주세요.")
            return
        self.stop_preview()

        eff_recovery = (
            recovery_override if recovery_override is not None else self.get_conditioning_recovery_mode()
        )
        params = {
            "sport_type": self.get_current_sport(),
            "language": self.get_current_lang(),
            "lang_order": self.get_current_lang_order(),
            "coaching_mode": self.combo_coaching_mode.currentData() or "detailed",
            "tempo_bpm": self.slider_tempo.value(),
            "beat_8count_sec": self.get_beat_8count_sec(),
            "beat_3x1_sec": self.get_beat_3x1_sec(),
            "default_reps_count": self.get_default_reps_count(),
            "fourth_beat_mode": self.get_fourth_beat_mode(),
            "conditioning_recovery_mode": eff_recovery,
            "signal_type": self.combo_signal.currentData() or "next_voice",
            "voice_speaker": self.combo_speaker.currentText(),
            "start_cue": self.txt_start_cue.text().strip(),
            "end_cue": self.txt_end_cue.text().strip(),
            "movements": movements,
            "bgm_vol_pct": self.slider_bgm.value(),
            "voice_vol_pct": self.slider_voice.value(),
            "signal_vol_pct": 95,
            "auto_ducking": self.chk_ducking.isChecked(),
            "bgm_on_split_mp3": False,
            "duck_db": -12.0,
            "routine_name": label,
            "include_start_end": include_start_end,
            "export_mode": "combined",
            "output_folder": "",
        }
        bgm_list = self.bgm_paths if use_bgm else []

        self._set_export_buttons_enabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.lbl_status.setText(f"⏳ '{label}' 미리듣기 음성 생성 중...")

        self._preview_thread = WarmupSynthThread(params, bgm_list, self.tts_engine)
        self._preview_thread.progress.connect(self.on_synth_progress)
        self._preview_thread.finished.connect(
            lambda ok, msg, data, lbl=label: self._on_preview_finished(ok, msg, data, lbl)
        )
        self._preview_thread.start()

    def _on_preview_finished(self, ok: bool, msg: str, data: Dict[str, Any], label: str):
        self._set_export_buttons_enabled(True)
        self.progress_bar.setVisible(False)
        if not ok:
            self.lbl_status.setText(f"⚠️ 미리듣기 실패: {msg}")
            QMessageBox.warning(self, "미리듣기 오류", f"미리듣기 생성 중 오류가 발생했습니다:\n{msg}")
            return

        wav_path = data.get("master_audio_path", "")
        if not wav_path or not os.path.exists(wav_path):
            self.lbl_status.setText("⚠️ 미리듣기 오디오 파일을 찾을 수 없습니다.")
            return

        self._preview_wav_path = wav_path
        try:
            import pygame
            if not pygame.mixer.get_init():
                pygame.mixer.init()
            pygame.mixer.music.stop()
            if hasattr(pygame.mixer.music, "unload"):
                try:
                    pygame.mixer.music.unload()
                except Exception:
                    pass
            pygame.mixer.music.load(wav_path)
            pygame.mixer.music.play()
            self.lbl_status.setText(f"🔊 미리듣기 재생 중: {label}")
            if getattr(self, "btn_bottom_stop_preview", None) is not None:
                self.btn_bottom_stop_preview.setVisible(True)
        except Exception as e:
            self.lbl_status.setText(f"⚠️ 재생 오류: {e}")
            QMessageBox.warning(self, "재생 오류", f"오디오 재생 중 오류가 발생했습니다:\n{e}")

    def stop_preview(self):
        try:
            import pygame
            if pygame.mixer.get_init():
                pygame.mixer.music.stop()
                if hasattr(pygame.mixer.music, "unload"):
                    try:
                        pygame.mixer.music.unload()
                    except Exception:
                        pass
            if getattr(self, "btn_bottom_stop_preview", None) is not None:
                self.btn_bottom_stop_preview.setVisible(False)
            if getattr(self, "lbl_status", None) and "미리듣기 재생 중" in self.lbl_status.text():
                self.lbl_status.setText("⏹ 미리듣기를 정지했습니다.")
        except Exception:
            pass

    def reject(self):
        self.stop_preview()
        super().reject()

    def accept(self):
        self.stop_preview()
        super().accept()

    def closeEvent(self, event):
        self.stop_preview()
        super().closeEvent(event)

    def start_generation(self, target: str = "timeline"):
        self.save_table_changes_to_memory()
        enabled_moves = [m for m in self.current_movements if m.get("enabled", True)]
        if not enabled_moves:
            QMessageBox.warning(self, "경고", "최소 1개 이상의 동작을 선택해 주세요.")
            return

        output_folder = ""
        if target == "folder_mp3":
            output_folder = QFileDialog.getExistingDirectory(
                self,
                "동작별 개별 MP3를 저장할 폴더 선택",
                os.path.join(os.getcwd(), "projects"),
            )
            if not output_folder:
                return

        sport_type = self.get_current_sport()
        lang = self.get_current_lang()
        params = {
            "sport_type": sport_type,
            "language": lang,
            "lang_order": self.get_current_lang_order(),
            "coaching_mode": self.combo_coaching_mode.currentData() or "detailed",
            "tempo_bpm": self.slider_tempo.value(),
            "beat_8count_sec": self.get_beat_8count_sec(),
            "beat_3x1_sec": self.get_beat_3x1_sec(),
            "default_reps_count": self.get_default_reps_count(),
            "fourth_beat_mode": self.get_fourth_beat_mode(),
            "conditioning_recovery_mode": self.get_conditioning_recovery_mode(),
            "signal_type": self.combo_signal.currentData() or "next_voice",
            "voice_speaker": self.combo_speaker.currentText(),
            "start_cue": self.txt_start_cue.text().strip(),
            "end_cue": self.txt_end_cue.text().strip(),
            "movements": enabled_moves,
            "bgm_vol_pct": self.slider_bgm.value(),
            "voice_vol_pct": self.slider_voice.value(),
            "signal_vol_pct": 95,
            "auto_ducking": self.chk_ducking.isChecked(),
            "bgm_on_split_mp3": self.chk_bgm_split_mp3.isChecked(),
            "duck_db": -12.0,
            "routine_name": self.combo_preset.currentText(),
            "include_start_end": target != "folder_mp3",
            "export_mode": "folder_mp3" if target == "folder_mp3" else "combined",
            "output_folder": output_folder,
        }

        self._set_export_buttons_enabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.lbl_status.setText("오디오 합성 및 BGM 믹싱을 시작합니다...")

        self.synth_thread = WarmupSynthThread(params, self.bgm_paths, self.tts_engine)
        self.synth_thread.progress.connect(self.on_synth_progress)
        self.synth_thread.finished.connect(lambda ok, msg, data: self.on_synth_finished(ok, msg, data, target))
        self.synth_thread.start()

    def on_synth_progress(self, pct: int, msg: str):
        self.progress_bar.setValue(pct)
        self.lbl_status.setText(msg)

    def on_synth_finished(self, ok: bool, msg: str, data: Dict[str, Any], target: str):
        self._set_export_buttons_enabled(True)
        self.progress_bar.setVisible(False)

        if not ok:
            self.lbl_status.setText(f"❌ 생성 실패: {msg}")
            QMessageBox.critical(self, "생성 오류", f"음원 생성 중 오류가 발생했습니다:\n{msg}")
            return

        bgm_warnings = data.get("bgm_warnings") or []
        if bgm_warnings:
            QMessageBox.warning(
                self,
                "배경음악(BGM) 로드 경고",
                "일부 배경음악 파일을 불러오지 못해 무음으로 처리되었습니다:\n\n• "
                + "\n• ".join(bgm_warnings),
            )

        if target == "folder_mp3":
            files = data.get("exported_mp3_files", [])
            out_dir = data.get("output_folder", "")
            self.lbl_status.setText(f"✅ 개별 MP3 {len(files)}개 생성 완료!")

            # 2번 스케줄러 탭에 바로 담기 연동 지원
            scheduler_tab = None
            parent_obj = self.parent()
            if parent_obj is not None and hasattr(parent_obj, "main_window") and parent_obj.main_window:
                scheduler_tab = getattr(parent_obj.main_window, "scheduler_tab", None)

            if scheduler_tab and files:
                reply = QMessageBox.question(
                    self,
                    "개별 MP3 생성 완료",
                    f"🎉 총 {len(files)}개의 동작별 MP3 파일이 폴더에 생성되었습니다!\n"
                    f"저장 위치: {out_dir}\n\n"
                    "지금 바로 [2번 AI 마스터(자동 스케줄)] 탭의 플레이리스트에도 자동으로 담으시겠습니까?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    sessions = getattr(scheduler_tab, "sessions", ["수련1", "수련2", "수련3", "수련4", "수련5", "수련6"])
                    target_sess, ok_sel = QInputDialog.getItem(
                        self, "수련 칸 선택", "어느 수련 플레이리스트에 담을까요?", sessions, 0, False
                    )
                    if ok_sel and target_sess in scheduler_tab.playlists:
                        pl = scheduler_tab.playlists[target_sess]
                        for fp in files:
                            pl.add_audio_file(fp, 0.0)
                        QMessageBox.information(
                            self,
                            "스케줄러 적재 완료",
                            f"[{target_sess}] 플레이리스트에 {len(files)}개 MP3가 모두 추가되었습니다!",
                        )
            else:
                QMessageBox.information(
                    self,
                    "개별 MP3 생성 완료",
                    f"🎉 총 {len(files)}개의 동작별 MP3 파일이 생성되었습니다!\n위치: {out_dir}",
                )
            return

        self.generated_result = data
        dur_sec = data.get("total_duration_sec", 0.0)
        m, s = divmod(int(dur_sec), 60)

        if target == "timeline":
            QMessageBox.information(
                self,
                "생성 완료",
                f"🎉 총 {m}분 {s}초 분량의 준비운동 음원이 완성되었습니다!\n"
                "[확인]을 누르면 음악 편집기 타임라인으로 바로 로드됩니다.",
            )
            self.accept()
        else:
            sport_tag = "음악줄넘기" if self.get_current_sport() == "jump_rope" else "합기도"
            lang_tag = LANGUAGE_LEVELS.get(data.get("language", "kr"), {}).get("short", "표준")
            default_name = f"{sport_tag}_준비운동_{lang_tag}_{m}분{s}초.mp3"
            save_path, _ = QFileDialog.getSaveFileName(
                self,
                "완성 음원 파일 저장",
                default_name,
                "MP3 Files (*.mp3);;WAV Files (*.wav)",
            )
            if save_path:
                ext = os.path.splitext(save_path)[1].lower()
                if not ext:
                    save_path += ".mp3"
                    ext = ".mp3"
                master_wav = data["master_audio_path"]
                if ext == ".mp3":
                    AudioSegment.from_file(master_wav).export(save_path, format="mp3", bitrate="192k")
                else:
                    shutil.copy2(master_wav, save_path)
                QMessageBox.information(self, "저장 완료", f"파일이 성공적으로 저장되었습니다:\n{save_path}")
            self.accept()
