"""
Music Jump Rope Dedicated Editor Tab (`🪢 음악줄넘기 마법사`).

Design goals:
- Clean 3-card automation layout (Progress Stages & Preset -> 9-Tier Language/Difficulty ->
  BPM/Rhythm/BGM) with a collapsible Detail & AI Editor drawer (collapsed by default).
- Drag & drop or one-click upload of lesson plans (.xlsx, .docx, .pdf, .csv, .txt, .md)
  or Google Drive links to segment routines by progress stage automatically (AI + offline fallback).
- BPM-synced audio synthesis, "5, 6, 7, 8!" pre-cues, 4/4 rhythm beat guide,
  30s/60s speed measurement whistles, and 3 export targets:
  1) Load into Audio Editor 5-track DAW Timeline
  2) Export combined WAV/MP3
  3) Batch export stage-grouped MP3s for Scheduler
"""

from __future__ import annotations

import os
import sys
import re
import uuid
import copy
import json
import math
import shutil
import asyncio
from typing import Any, Dict, List, Optional

import pygame
import edge_tts
import utils.edge_tts_patch
from pydub import AudioSegment

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QRadioButton, QButtonGroup, QSlider, QCheckBox, QFileDialog, QMessageBox,
    QComboBox, QProgressBar, QGroupBox, QScrollArea, QLineEdit, QTextEdit,
    QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
    QApplication, QInputDialog, QFrame, QDialog, QDoubleSpinBox,
)
from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal

from core.jump_rope_engine import (
    JumpRopeEngine,
    JumpRopePatternManager,
    DEFAULT_JR_STAGES,
    JR_CADENCE_LABELS,
    JR_COUNT_STYLES,
    JR_INTRO_CUE_MODES,
    JR_RECOVERY_MODES,
    JR_PRESETS,
    MASTER_JR_MOVEMENTS,
    extract_curriculum_text,
    get_default_jr_start_cue,
    get_default_jr_end_cue,
    _trim_silence,
)
from core.warmup_engine import (
    LANGUAGE_LEVELS,
    ENGLISH_ONLY_LANGS,
    normalize_lang_code,
    get_english_speech_rate,
)
from core.shuttle_run_engine import ShuttleRunEngine
from core.ai_generator import (
    AIGenerator,
    fetch_text_from_url,
    load_common_settings,
    load_gemini_env,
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


def _vol_pct_to_db(pct: int) -> float:
    if pct <= 0:
        return -60.0
    return round(20.0 * math.log10(pct / 100.0), 2)


def _safe_fs_name(name: str, fallback: str = "item") -> str:
    clean = re.sub(r'[\\/:*?"<>|\r\n]+', "_", (name or "").strip())
    clean = re.sub(r"\s+", "_", clean).strip("._ ")
    return clean[:36] if clean else fallback


class JumpRopeSynthThread(QThread):
    """Synthesizes bilingual jump rope voice cues, 4/4 rhythm guide, BGM ducking, and exports."""

    progress = pyqtSignal(int, str)
    finished = pyqtSignal(bool, str, dict)

    _EN_SPLIT_RE = re.compile(
        r"((?:\d+-)?[A-Za-z][A-Za-z0-9'\-\.,!\?\s]*[A-Za-z!\?]|[A-Za-z]{2,})"
    )

    def __init__(self, params: Dict[str, Any], bgm_paths: List[str]):
        super().__init__()
        self.params = params
        self.bgm_paths = list(bgm_paths or [])

    async def _synth_single_edge(
        self,
        text: str,
        voice: str,
        out_wav: str,
        rate: str = "+0%",
        tight_trim: bool = False,
    ) -> bool:
        tts_text = re.sub(r"\.{2,}", ", ", (text or "").strip())
        if not tts_text:
            return False
        tmp_mp3 = out_wav.replace(".wav", f"_{uuid.uuid4().hex[:5]}.mp3")
        trim_thresh = -40.0 if tight_trim else -52.0
        lead_pad = 10 if tight_trim else 110
        trail_pad = 20 if tight_trim else 180
        for attempt in range(3):
            try:
                comm = edge_tts.Communicate(tts_text, voice, rate=rate)
                await comm.save(tmp_mp3)
                if os.path.exists(tmp_mp3) and os.path.getsize(tmp_mp3) > 100:
                    seg = AudioSegment.from_file(tmp_mp3)
                    trimmed = _trim_silence(seg, threshold=trim_thresh, lead_pad_ms=lead_pad, trail_pad_ms=trail_pad)
                    trimmed.export(out_wav, format="wav")
                    return True
            except Exception as exc:
                print(f"[JumpRope] Edge-TTS attempt {attempt + 1}/3 fail for '{tts_text}': {exc}")
                if attempt < 2:
                    await asyncio.sleep(0.35 * (attempt + 1))
            finally:
                if os.path.exists(tmp_mp3):
                    try:
                        os.remove(tmp_mp3)
                    except Exception:
                        pass

        # Windows offline SAPI fallback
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
            except Exception:
                pass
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
        if lang == "kr" or not re.search(r"[A-Za-z]{2,}", clean_txt):
            return await self._synth_single_edge(
                clean_txt, ko_voice, out_wav, rate=rate, tight_trim=tight_trim
            )
        if lang in ENGLISH_ONLY_LANGS or not re.search(r"[\uAC00-\uD7A3]", clean_txt):
            return await self._synth_single_edge(
                clean_txt, en_voice, out_wav, rate=eff_en_rate, tight_trim=tight_trim
            )

        parts = self._EN_SPLIT_RE.split(clean_txt)
        segments: List[AudioSegment] = []
        gap = AudioSegment.silent(duration=50)
        for part in parts:
            p_str = part.strip()
            if not p_str or not re.search(r"[A-Za-z0-9\uAC00-\uD7A3]", p_str):
                continue
            is_en_chunk = bool(re.search(r"[A-Za-z]{2,}", p_str)) and not bool(re.search(r"[\uAC00-\uD7A3]", p_str))
            target_voice = en_voice if is_en_chunk else ko_voice
            target_rate = eff_en_rate if is_en_chunk else rate
            tmp_part = os.path.join("projects", "temp_tts", f"jr_part_{uuid.uuid4().hex[:8]}.wav")
            try:
                ok = await self._synth_single_edge(
                    p_str, target_voice, tmp_part, rate=target_rate, tight_trim=tight_trim
                )
                if ok and os.path.exists(tmp_part):
                    seg = AudioSegment.from_file(tmp_part)
                    segments.append(seg.set_frame_rate(24000).set_channels(1).set_sample_width(2))
            finally:
                if os.path.exists(tmp_part):
                    try:
                        os.remove(tmp_part)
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

            self.progress.emit(5, "음악줄넘기 타임테이블 및 박자 계산 중...")
            ensure_default_effects()

            lang = normalize_lang_code(self.params.get("language", "kr"))
            export_mode = self.params.get("export_mode", "combined")
            speaker = self.params.get("voice_speaker", "선히 (한국어 여성, 기본)")

            ko_voice = "ko-KR-SunHiNeural"
            is_male = False
            if "인준" in speaker:
                ko_voice = "ko-KR-InJoonNeural"
                is_male = True
            elif "현수" in speaker:
                ko_voice = "ko-KR-HyunsuMultilingualNeural"
                is_male = True
            en_voice = "en-US-GuyNeural" if is_male else "en-US-JennyNeural"

            valid_bgm = [p for p in self.bgm_paths if os.path.exists(p)]
            bgm_total_sec = 0.0
            for bp in valid_bgm:
                bgm_total_sec += JumpRopeEngine._probe_audio_duration_sec(bp)
            if bgm_total_sec > 0.0 and not self.params.get("bgm_total_duration_sec"):
                self.params["bgm_total_duration_sec"] = round(bgm_total_sec, 2)

            sched = JumpRopeEngine.build_timeline_events(self.params)
            events = sched.get("events", [])
            if not events:
                self.finished.emit(False, "선택된 줄넘기 동작이 없습니다.", {})
                return

            os.makedirs(os.path.join("projects", "temp_tts"), exist_ok=True)
            voice_cache: Dict[str, str] = {}
            dur_cache: Dict[str, float] = {}
            voice_events = [
                ev
                for ev in events
                if ev["type"] in ("voice", "count", "pre_cue", "next_voice") and (ev.get("text") or "").strip()
            ]
            total_v = len(voice_events)
            tier_en_rate = get_english_speech_rate(lang)
            bpm = int(self.params.get("tempo_bpm", 120) or 120)

            self.progress.emit(10, f"음성 구령 병렬 합성 중... (총 {total_v}개 구간)")

            unique_tasks: List[Dict[str, Any]] = []
            seen_keys = set()
            for idx, ev in enumerate(voice_events):
                raw_text = ev["text"].strip()
                if not raw_text:
                    continue
                ev_type = ev.get("type", "voice")
                ev_bpm = int(ev.get("bpm", bpm) or bpm)
                force_en = bool(ev.get("force_en", False))

                if ev_type == "next_voice":
                    ko_rate, ev_en_rate, tight_trim, force_en = "+8%", "+8%", True, True
                elif ev_type in ("count", "pre_cue"):
                    cnt_rate = (
                        "+34%" if ev_bpm >= 146
                        else ("+26%" if ev_bpm >= 130 else ("+18%" if ev_bpm >= 114 else "+10%"))
                    )
                    ko_rate, ev_en_rate, tight_trim = cnt_rate, cnt_rate, True
                else:
                    ko_rate, ev_en_rate, tight_trim = "+0%", tier_en_rate, False

                grid_slot_ms = (
                    int(round(float(ev.get("grid_slot_sec", 0.0) or 0.0) * 1000.0 * 0.94))
                    if (ev.get("grid_locked") and ev_type in ("count", "pre_cue"))
                    else 0
                )
                cache_key = (
                    f"jr_{lang}_{ko_voice}_{en_voice}_{ko_rate}_{ev_en_rate}_"
                    f"{tight_trim}_{force_en}_{grid_slot_ms}_{raw_text}"
                )
                ev["_cache_key"] = cache_key
                if cache_key not in seen_keys:
                    seen_keys.add(cache_key)
                    v_path = os.path.join(
                        "projects", "temp_tts", f"jr_{abs(hash(cache_key))}_{idx}_{uuid.uuid4().hex[:4]}.wav"
                    )
                    unique_tasks.append({
                        "key": cache_key,
                        "text": raw_text,
                        "ko_rate": ko_rate,
                        "en_rate": ev_en_rate,
                        "tight_trim": tight_trim,
                        "force_en": force_en,
                        "grid_slot_ms": grid_slot_ms,
                        "path": v_path,
                    })

            async def _batch_synth():
                sem = asyncio.Semaphore(4)
                done_cnt = 0
                total_u = max(1, len(unique_tasks))

                async def _run_one(item: Dict[str, Any]):
                    nonlocal done_cnt
                    v_path = item["path"]
                    try:
                        async with sem:
                            ok = await self._synth_bilingual_text(
                                item["text"],
                                v_path,
                                lang,
                                ko_voice,
                                en_voice,
                                rate=item["ko_rate"],
                                tight_trim=item["tight_trim"],
                                force_en=item["force_en"],
                                en_rate=item["en_rate"],
                            )
                    except Exception:
                        ok = False

                    if ok and item["grid_slot_ms"] >= 140 and os.path.exists(v_path):
                        try:
                            seg = AudioSegment.from_file(v_path)
                            g_ms = item["grid_slot_ms"]
                            if len(seg) > g_ms:
                                ratio = min(1.22, len(seg) / float(g_ms))
                                if ratio > 1.01:
                                    orig_sr = seg.frame_rate
                                    seg = seg._spawn(
                                        seg.raw_data,
                                        overrides={"frame_rate": int(round(orig_sr * ratio))},
                                    ).set_frame_rate(orig_sr)
                                if len(seg) > g_ms:
                                    seg = seg[:g_ms].fade_out(min(25, len(seg) // 4))
                                seg.export(v_path, format="wav")
                            dur_cache[v_path] = round(len(seg) / 1000.0, 2)
                        except Exception:
                            pass

                    if os.path.exists(v_path):
                        voice_cache[item["key"]] = v_path
                    done_cnt += 1
                    pct = 10 + int(45 * done_cnt / total_u)
                    self.progress.emit(pct, f"구령 합성 중... ({done_cnt}/{total_u})")

                if unique_tasks:
                    await asyncio.gather(*[_run_one(it) for it in unique_tasks])

            asyncio.run(_batch_synth())

            for ev in voice_events:
                ck = ev.get("_cache_key", "")
                sf_p = voice_cache.get(ck, "")
                if sf_p and os.path.exists(sf_p):
                    ev["sound_file"] = sf_p
                    if sf_p in dur_cache:
                        ev["duration"] = dur_cache[sf_p]
                    else:
                        try:
                            d_sec = round(len(AudioSegment.from_file(sf_p)) / 1000.0, 2)
                            dur_cache[sf_p] = d_sec
                            ev["duration"] = d_sec
                        except Exception:
                            pass

            for ev in events:
                if ev["type"] in ("bell", "beep", "whistle"):
                    s_file = ev.get("sound_file", "stage_bell.wav")
                    full_p = os.path.join("effects", s_file)
                    if os.path.exists(full_p):
                        ev["sound_file"] = full_p
                        if full_p in dur_cache:
                            ev["duration"] = dur_cache[full_p]
                        else:
                            try:
                                d_sec = round(len(AudioSegment.from_file(full_p)) / 1000.0, 2)
                                dur_cache[full_p] = d_sec
                                ev["duration"] = d_sec
                            except Exception:
                                pass

            if any(ev.get("type") == "signal_beat" for ev in events):
                sig_wavs = JumpRopeEngine.ensure_beat_signal_wavs(os.path.join("projects", "temp_tts"))
                for ev in events:
                    if ev.get("type") == "signal_beat":
                        tone = ev.get("signal_tone", "tick")
                        fp = sig_wavs.get(tone) or sig_wavs.get("tick", "")
                        if fp and os.path.exists(fp):
                            ev["sound_file"] = fp
                            if fp not in dur_cache:
                                try:
                                    dur_cache[fp] = round(len(AudioSegment.from_file(fp)) / 1000.0, 3)
                                except Exception:
                                    dur_cache[fp] = 0.06
                            ev["duration"] = dur_cache[fp]

            bgm_vol_pct = self.params.get("bgm_vol_pct", 60)
            voice_vol_pct = self.params.get("voice_vol_pct", 105)
            beat_vol_pct = self.params.get("beat_vol_pct", 55)
            sig_vol_pct = self.params.get("signal_vol_pct", 95)
            duck_db_val = self.params.get("duck_db", -12.0)
            auto_ducking = bool(self.params.get("auto_ducking", True))
            use_beat_guide = bool(self.params.get("use_beat_guide", True))

            bgm_vol_db = _vol_pct_to_db(bgm_vol_pct)
            voice_vol_db = _vol_pct_to_db(voice_vol_pct)
            beat_vol_db = _vol_pct_to_db(beat_vol_pct)
            sig_vol_db = _vol_pct_to_db(sig_vol_pct)

            if export_mode == "folder_mp3":
                self._export_stage_folder_mp3s(
                    events=events,
                    lang=lang,
                    bpm=bpm,
                    valid_bgm=valid_bgm,
                    bgm_vol_pct=bgm_vol_pct,
                    bgm_vol_db=bgm_vol_db,
                    voice_vol_db=voice_vol_db,
                    beat_vol_db=beat_vol_db,
                    sig_vol_db=sig_vol_db,
                    auto_ducking=auto_ducking,
                    duck_db_val=duck_db_val,
                    use_beat_guide=use_beat_guide,
                )
                return

            raw_start_off = sched.get("start_offset_sec")
            start_off = 1.0 if raw_start_off is None else max(0.0, float(raw_start_off))
            events, duck_segments, beat_windows, total_duration_sec = JumpRopeEngine.cascade_realign_events(
                events,
                trans_gap_sec=0.45,
                start_offset_sec=start_off,
            )
            if (self.params.get("bgm_fill_to_end") or self.params.get("bgm_full_8beat_mode")) and bgm_total_sec > total_duration_sec:
                total_duration_sec = round(bgm_total_sec, 2)
            total_duration_ms = int(total_duration_sec * 1000)

            self.progress.emit(60, "배경음악(BGM) · 리듬 비트 가이드 믹싱 중...")
            bgm_clip_path = None
            bgm_warnings: List[str] = []
            master_canvas = AudioSegment.silent(duration=total_duration_ms)

            if valid_bgm and bgm_vol_pct > 0:
                bgm_raw = ShuttleRunEngine.build_seamless_bgm(
                    valid_bgm, target_duration_ms=total_duration_ms, crossfade_ms=2000
                )
                bgm_warnings = list(ShuttleRunEngine.last_bgm_errors)
                if bgm_vol_db != 0.0:
                    bgm_raw = bgm_raw + bgm_vol_db
                if auto_ducking and duck_segments:
                    bgm_raw = ShuttleRunEngine.apply_auto_ducking(
                        bgm_raw, duck_segments, duck_db=duck_db_val
                    )
                bgm_track = bgm_raw[:total_duration_ms]
                bgm_clip_path = os.path.join("projects", "temp_tts", f"jr_bgm_{uuid.uuid4().hex[:6]}.wav")
                bgm_track.export(bgm_clip_path, format="wav")
                master_canvas = master_canvas.overlay(bgm_track, position=0)

            beat_clip_path = None
            beat_clip_time_sec = 0.0
            beat_clip_dur_sec = total_duration_sec
            if use_beat_guide and beat_windows and beat_vol_pct > 0:
                beat_seg = JumpRopeEngine.synthesize_beat_guide(
                    total_duration_ms=total_duration_ms,
                    beat_windows=beat_windows,
                    default_bpm=bpm,
                    gain_db=beat_vol_db,
                )
                beat_clip_path = os.path.join("projects", "temp_tts", f"jr_beat_{uuid.uuid4().hex[:6]}.wav")
                first_beat_ms = min(w[0] for w in beat_windows)
                if 50 < first_beat_ms < (len(beat_seg) - 100):
                    trimmed_beat = beat_seg[first_beat_ms:]
                    trimmed_beat.export(beat_clip_path, format="wav")
                    beat_clip_time_sec = round(first_beat_ms / 1000.0, 3)
                    beat_clip_dur_sec = round(len(trimmed_beat) / 1000.0, 2)
                else:
                    beat_seg.export(beat_clip_path, format="wav")
                master_canvas = master_canvas.overlay(beat_seg, position=0)

            self.progress.emit(75, "최종 음원 통합 마스터링 중...")
            seg_cache: Dict[str, AudioSegment] = {}
            for idx, ev in enumerate(events):
                f_path = ev.get("sound_file", "")
                if not f_path or not os.path.exists(f_path):
                    continue
                try:
                    clip_seg = seg_cache.get(f_path)
                    if clip_seg is None:
                        clip_seg = AudioSegment.from_file(f_path)
                        seg_cache[f_path] = clip_seg
                    target_db = (
                        voice_vol_db
                        if ev["type"] in ("voice", "count", "pre_cue", "next_voice")
                        else sig_vol_db
                    )
                    seg_to_mix = clip_seg + target_db if target_db != 0 else clip_seg
                    ins_ms = int(round(ev["time"] * 1000))
                    if ins_ms + len(seg_to_mix) > len(master_canvas):
                        master_canvas = master_canvas + AudioSegment.silent(
                            duration=(ins_ms + len(seg_to_mix)) - len(master_canvas)
                        )
                    master_canvas = master_canvas.overlay(seg_to_mix, position=ins_ms)
                except Exception:
                    pass
                p = 75 + int(20 * (idx + 1) / max(1, len(events)))
                self.progress.emit(p, f"마스터 사운드 합성 중... ({idx + 1}/{len(events)})")

            if master_canvas.max_dBFS > -0.5:
                master_canvas = master_canvas - (master_canvas.max_dBFS - (-0.5))

            output_master_path = os.path.join("projects", "temp_tts", f"jr_master_{uuid.uuid4().hex[:6]}.wav")
            master_canvas.export(output_master_path, format="wav")

            timeline_clips: List[Dict[str, Any]] = []
            if bgm_clip_path and os.path.exists(bgm_clip_path):
                timeline_clips.append({
                    "text": "🎵 [BGM] 음악줄넘기 배경음악",
                    "file": bgm_clip_path,
                    "time": 0.0,
                    "track": 0,
                    "duration": total_duration_sec,
                })
            if beat_clip_path and os.path.exists(beat_clip_path):
                timeline_clips.append({
                    "text": f"🥁 [리듬 비트 가이드 {bpm} BPM]",
                    "file": beat_clip_path,
                    "time": beat_clip_time_sec,
                    "track": 4,
                    "duration": beat_clip_dur_sec,
                })

            for ev in events:
                f_path = ev.get("sound_file", "")
                if not f_path or not os.path.exists(f_path):
                    continue
                if ev["type"] in ("bell", "beep", "whistle", "next_voice"):
                    t_idx = 1
                elif ev["type"] == "pre_cue":
                    t_idx = int(ev.get("track", 3))
                elif ev["type"] in ("count", "signal_beat"):
                    t_idx = 3
                elif ev.get("is_recovery"):
                    t_idx = 4
                else:
                    t_idx = 2
                timeline_clips.append({
                    "text": ev.get("timeline_label") or ev["text"],
                    "file": f_path,
                    "time": ev["time"],
                    "track": t_idx,
                    "duration": ev.get("duration", 1.0),
                })

            self.progress.emit(100, "음악줄넘기 오디오 생성이 완료되었습니다!")
            result_data = {
                "export_mode": "combined",
                "total_duration_sec": total_duration_sec,
                "timeline_clips": timeline_clips,
                "master_audio_path": output_master_path,
                "routine_name": self.params.get("routine_name", "음악줄넘기"),
                "language": lang,
                "bgm_warnings": bgm_warnings,
            }
            self.finished.emit(True, "완료", result_data)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            self.finished.emit(False, str(exc), {})

    def _export_stage_folder_mp3s(
        self,
        events: List[Dict[str, Any]],
        lang: str,
        bpm: int,
        valid_bgm: List[str],
        bgm_vol_pct: int,
        bgm_vol_db: float,
        voice_vol_db: float,
        beat_vol_db: float,
        sig_vol_db: float,
        auto_ducking: bool,
        duck_db_val: float,
        use_beat_guide: bool,
    ) -> None:
        out_root = self.params.get("output_folder", "")
        if not out_root:
            self.finished.emit(False, "저장할 폴더 경로가 지정되지 않았습니다.", {})
            return
        os.makedirs(out_root, exist_ok=True)

        groups: List[Dict[str, Any]] = []
        group_map: Dict[str, Dict[str, Any]] = {}
        for ev in events:
            if ev.get("type") == "next_voice":
                continue
            mid = ev.get("movement_id", "")
            if not mid or mid in ("__start__", "__end__", "__bgm_fill__"):
                continue
            if mid not in group_map:
                grp = {
                    "id": mid,
                    "folder": ev.get("stage_folder", "02_기본기"),
                    "name": ev.get("movement_name", mid),
                    "events": [],
                }
                group_map[mid] = grp
                groups.append(grp)
            group_map[mid]["events"].append(copy.deepcopy(ev))

        if not groups:
            self.finished.emit(False, "내보낼 줄넘기 동작이 없습니다.", {})
            return

        bgm_on_split = bool(self.params.get("bgm_on_split_mp3", True))
        bgm_pool: Optional[AudioSegment] = None
        bgm_warnings: List[str] = []
        if bgm_on_split and valid_bgm and bgm_vol_pct > 0:
            self.progress.emit(62, "진도별 개별 MP3용 배경음악 준비 중...")
            bgm_pool = ShuttleRunEngine.build_seamless_bgm(
                valid_bgm, target_duration_ms=120_000, crossfade_ms=2000
            )
            bgm_warnings = list(ShuttleRunEngine.last_bgm_errors)
            if bgm_vol_db != 0.0:
                bgm_pool = bgm_pool + bgm_vol_db

        lang_tag = LANGUAGE_LEVELS.get(lang, {}).get("short", lang)
        exported_files: List[str] = []
        folder_counters: Dict[str, int] = {}
        bgm_cursor_ms = 0

        for g_idx, grp in enumerate(groups):
            f_name = grp["folder"]
            folder_counters[f_name] = folder_counters.get(f_name, 0) + 1
            seq_num = folder_counters[f_name]
            stage_dir = os.path.join(out_root, f_name)
            os.makedirs(stage_dir, exist_ok=True)

            realigned_evs, duck_segs, beat_wins, clip_dur_sec = JumpRopeEngine.cascade_realign_events(
                grp["events"], trans_gap_sec=0.45
            )
            for ev in realigned_evs:
                ev["time"] = max(0.0, round(ev["time"] - 0.7, 2))
            duck_shifted = [(max(0, s - 700), max(0, e - 700)) for s, e in duck_segs]
            beat_shifted = [(max(0, s - 700), max(0, e - 700), b) for s, e, b in beat_wins]
            clip_dur_ms = max(800, int((clip_dur_sec - 0.7) * 1000))

            if bgm_pool is not None and len(bgm_pool) > 0:
                if clip_dur_ms >= len(bgm_pool):
                    reps = (clip_dur_ms // len(bgm_pool)) + 1
                    slice_bgm = (bgm_pool * reps)[:clip_dur_ms]
                else:
                    if bgm_cursor_ms + clip_dur_ms > len(bgm_pool):
                        bgm_cursor_ms = 0
                    slice_bgm = bgm_pool[bgm_cursor_ms : bgm_cursor_ms + clip_dur_ms]
                    bgm_cursor_ms = (bgm_cursor_ms + clip_dur_ms) % len(bgm_pool)

                if auto_ducking and duck_shifted:
                    slice_bgm = ShuttleRunEngine.apply_auto_ducking(
                        slice_bgm, duck_shifted, duck_db=duck_db_val, fade_down_ms=400, fade_up_ms=700
                    )
                canvas = slice_bgm.fade_in(350).fade_out(500)
            else:
                canvas = AudioSegment.silent(duration=clip_dur_ms)

            if use_beat_guide and beat_shifted:
                beat_seg = JumpRopeEngine.synthesize_beat_guide(
                    total_duration_ms=clip_dur_ms,
                    beat_windows=beat_shifted,
                    default_bpm=bpm,
                    gain_db=beat_vol_db,
                )
                canvas = canvas.overlay(beat_seg, position=0)

            for ev in realigned_evs:
                fp = ev.get("sound_file", "")
                if not fp or not os.path.exists(fp):
                    continue
                try:
                    seg = AudioSegment.from_file(fp)
                    t_db = voice_vol_db if ev["type"] in ("voice", "count", "pre_cue", "next_voice") else sig_vol_db
                    if t_db != 0:
                        seg = seg + t_db
                    ins_ms = int(round(ev["time"] * 1000))
                    if ins_ms + len(seg) > len(canvas):
                        canvas = canvas + AudioSegment.silent(duration=(ins_ms + len(seg)) - len(canvas))
                    canvas = canvas.overlay(seg, position=ins_ms)
                except Exception:
                    pass

            if canvas.max_dBFS > -0.5:
                canvas = canvas - (canvas.max_dBFS - (-0.5))

            safe_title = _safe_fs_name(grp["name"], f"jr_{seq_num}")
            out_mp3 = os.path.join(stage_dir, f"{seq_num:02d}_{safe_title}_{lang_tag}.mp3")
            canvas.export(out_mp3, format="mp3", bitrate="192k")
            exported_files.append(out_mp3)

            pct = 65 + int(35 * (g_idx + 1) / max(1, len(groups)))
            self.progress.emit(pct, f"진도별 MP3 생성 중... ({g_idx + 1}/{len(groups)}: {grp['name']})")

        self.progress.emit(100, f"총 {len(exported_files)}개 진도별 MP3 생성 완료!")
        self.finished.emit(
            True,
            "진도별 MP3 생성 완료",
            {
                "export_mode": "folder_mp3",
                "output_folder": out_root,
                "exported_mp3_files": exported_files,
                "bgm_warnings": bgm_warnings,
            },
        )


class JumpRopeCurriculumAIWorker(QThread):
    """Parses curriculum files or prompts into progressive stages (AI first, offline parser fallback)."""

    finished_ok = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(
        self,
        doc_text: str = "",
        prompt: str = "",
        lang_mode: str = "en_2",
        refine_mode: bool = False,
        existing_stages: Optional[List[Dict[str, Any]]] = None,
        existing_movements: Optional[List[Dict[str, Any]]] = None,
        source_name: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self.doc_text = doc_text
        self.prompt = prompt
        self.lang_mode = lang_mode
        self.refine_mode = refine_mode
        self.existing_stages = existing_stages or []
        self.existing_movements = existing_movements or []
        self.source_name = source_name

    def run(self):
        try:
            env = load_gemini_env()
            has_key = bool((env.get("GEMINI_API_KEY") or "").strip())
            if has_key:
                try:
                    gen = AIGenerator()
                    res = gen.parse_jump_rope_curriculum(
                        document_text=self.doc_text,
                        user_prompt=self.prompt,
                        lang_mode=self.lang_mode,
                        refine_mode=self.refine_mode,
                        existing_stages=self.existing_stages,
                        existing_movements=self.existing_movements,
                    )
                    if res.get("movements"):
                        res["used_offline"] = False
                        self.finished_ok.emit(res)
                        return
                except Exception as ai_exc:
                    print(f"[JumpRope] AI parse failed, falling back to offline parser: {ai_exc}")
                    if self.refine_mode:
                        self.failed.emit(str(ai_exc))
                        return

            # Offline fallback (works without Gemini API key)
            offline_src = self.doc_text.strip() or self.prompt.strip()
            res = JumpRopeEngine.parse_curriculum_offline(offline_src, source_name=self.source_name)
            res["used_offline"] = True
            self.finished_ok.emit(res)
        except Exception as exc:
            self.failed.emit(str(exc))


class JumpRopeSingleTranslateWorker(QThread):
    """Translates a single edited jump rope movement into the selected English difficulty tier."""

    finished_ok = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, name_kr: str, instruction_kr: str, short_cue_kr: str, lang_mode: str, parent=None):
        super().__init__(parent)
        self.name_kr = name_kr
        self.instruction_kr = instruction_kr
        self.short_cue_kr = short_cue_kr
        self.lang_mode = lang_mode

    def run(self):
        try:
            gen = AIGenerator()
            res = gen.translate_single_jump_rope_movement(
                name_kr=self.name_kr,
                instruction_kr=self.instruction_kr,
                short_cue_kr=self.short_cue_kr,
                lang_mode=self.lang_mode,
            )
            self.finished_ok.emit(res)
        except Exception as exc:
            self.failed.emit(str(exc))


class BGMDetectBPMThread(QThread):
    """Detects BGM BPM, first beat, and duration in the background without blocking UI."""

    detected = pyqtSignal(dict)

    def __init__(self, file_path: str, parent=None):
        super().__init__(parent)
        self.file_path = file_path

    def run(self):
        info = JumpRopeEngine.detect_bgm_beat_grid(self.file_path)
        self.detected.emit(info)


class JumpRopeMoveEditDialog(QDialog):
    """Detailed editor dialog for a single jump rope movement across Korean & 8 English tiers."""

    def __init__(
        self,
        mov: Dict[str, Any],
        stages: List[Dict[str, Any]],
        current_lang: str = "en_2",
        parent=None,
    ):
        super().__init__(parent)
        self._mov = copy.deepcopy(mov)
        self._stages = list(stages or DEFAULT_JR_STAGES)
        self._en_tiers = ["en_1", "en_2", "en_3", "en_only_1", "en_only_2", "en_4", "en_5", "en_6"]
        norm_lang = normalize_lang_code(current_lang)
        self._active_tier = norm_lang if norm_lang in self._en_tiers else "en_2"

        self.setWindowTitle("✏️ 줄넘기 동작 상세 편집 (한글 · 영어 · 박자)")
        self.resize(620, 560)
        self._init_ui()
        self._load_tier_fields(self._active_tier)

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        grp_meta = QGroupBox("1. 동작 명칭 및 진도·박자 설정")
        grid = QGridLayout(grp_meta)

        grid.addWidget(QLabel("<b>동작 명칭 (한글):</b>"), 0, 0)
        self.ed_name_kr = QLineEdit(self._mov.get("name_kr", ""))
        bind_hangul_composer(self.ed_name_kr)
        grid.addWidget(self.ed_name_kr, 0, 1)

        grid.addWidget(QLabel("<b>동작 명칭 (영문):</b>"), 1, 0)
        self.ed_name_en = QLineEdit(self._mov.get("name_en", ""))
        grid.addWidget(self.ed_name_en, 1, 1)

        grid.addWidget(QLabel("<b>진도 단계:</b>"), 2, 0)
        self.combo_stage = QComboBox()
        for st in self._stages:
            self.combo_stage.addItem(st.get("title", st["id"]), st["id"])
        st_idx = self.combo_stage.findData(self._mov.get("stage", ""))
        if st_idx >= 0:
            self.combo_stage.setCurrentIndex(st_idx)
        grid.addWidget(self.combo_stage, 2, 1)

        grid.addWidget(QLabel("<b>박자·측정 방식:</b>"), 3, 0)
        self.combo_cadence = QComboBox()
        for ck, clabel in JR_CADENCE_LABELS.items():
            self.combo_cadence.addItem(clabel, ck)
        c_idx = self.combo_cadence.findData(self._mov.get("cadence_type", "beat_8x4"))
        if c_idx >= 0:
            self.combo_cadence.setCurrentIndex(c_idx)
        grid.addWidget(self.combo_cadence, 3, 1)

        self.chk_recovery = QCheckBox("😮‍💨 고강도 동작 (완료 후 호흡·종아리 풀기 삽입)")
        self.chk_recovery.setChecked(bool(self._mov.get("needs_recovery", False)))
        grid.addWidget(self.chk_recovery, 4, 0, 1, 2)
        layout.addWidget(grp_meta)

        grp_kr = QGroupBox("2. 🇰🇷 한국어 지도 멘트 · 짧은 구령")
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

        grp_en = QGroupBox("3. 🇺🇸 영어 난이도별 멘트 (선택한 난이도에 맞춰 저장)")
        l_en = QVBoxLayout(grp_en)
        row_tier = QHBoxLayout()
        row_tier.addWidget(QLabel("<b>편집 난이도:</b>"))
        self.combo_tier = QComboBox()
        for tk in self._en_tiers:
            self.combo_tier.addItem(LANGUAGE_LEVELS[tk]["label"], tk)
        self.combo_tier.setCurrentIndex(self._en_tiers.index(self._active_tier))
        self.combo_tier.currentIndexChanged.connect(self._on_tier_changed)
        row_tier.addWidget(self.combo_tier, 1)

        self.btn_ai_fit = QPushButton("🤖 수정한 한글로 영어 맞추기")
        self.btn_ai_fit.setStyleSheet(
            "background-color: #0284c7; color: white; font-weight: bold; padding: 5px 10px; border-radius: 5px;"
        )
        self.btn_ai_fit.clicked.connect(self._on_ai_fit)
        row_tier.addWidget(self.btn_ai_fit)
        l_en.addLayout(row_tier)

        grid_en = QGridLayout()
        grid_en.addWidget(QLabel("자세 설명 멘트:"), 0, 0)
        self.ed_inst_en = QLineEdit()
        bind_hangul_composer(self.ed_inst_en)
        grid_en.addWidget(self.ed_inst_en, 0, 1)
        grid_en.addWidget(QLabel("짧은 구령:"), 1, 0)
        self.ed_short_en = QLineEdit()
        bind_hangul_composer(self.ed_short_en)
        grid_en.addWidget(self.ed_short_en, 1, 1)
        l_en.addLayout(grid_en)
        layout.addWidget(grp_en)

        row_btn = QHBoxLayout()
        row_btn.addStretch()
        btn_ok = QPushButton("✅ 저장 후 적용")
        btn_ok.setStyleSheet(
            "background-color: #16a34a; color: white; font-weight: bold; padding: 8px 16px; border-radius: 5px;"
        )
        btn_ok.clicked.connect(self._on_accept)
        btn_cancel = QPushButton("취소")
        btn_cancel.setStyleSheet("padding: 8px 14px;")
        btn_cancel.clicked.connect(self.reject)
        row_btn.addWidget(btn_ok)
        row_btn.addWidget(btn_cancel)
        layout.addLayout(row_btn)

    def _save_tier_fields(self, tier_key: str):
        self._mov[f"instruction_{tier_key}"] = self.ed_inst_en.text().strip()
        self._mov[f"short_cue_{tier_key}"] = self.ed_short_en.text().strip()

    def _load_tier_fields(self, tier_key: str):
        self.ed_inst_en.setText(self._mov.get(f"instruction_{tier_key}", ""))
        self.ed_short_en.setText(self._mov.get(f"short_cue_{tier_key}", ""))

    def _on_tier_changed(self):
        self._save_tier_fields(self._active_tier)
        self._active_tier = self.combo_tier.currentData()
        self._load_tier_fields(self._active_tier)

    def _on_ai_fit(self):
        n_kr = compose_hangul_jamo(self.ed_name_kr.text().strip())
        i_kr = compose_hangul_jamo(self.ed_inst_kr.text().strip())
        s_kr = compose_hangul_jamo(self.ed_short_kr.text().strip())
        if not n_kr and not i_kr:
            QMessageBox.information(self, "안내", "한글 동작 명칭이나 지도 멘트를 먼저 입력해 주세요.")
            return
        self.btn_ai_fit.setEnabled(False)
        self.btn_ai_fit.setText("⏳ AI 변환 중...")
        self._tr_worker = JumpRopeSingleTranslateWorker(
            name_kr=n_kr,
            instruction_kr=i_kr or n_kr,
            short_cue_kr=s_kr or n_kr,
            lang_mode=self._active_tier,
            parent=self,
        )
        self._tr_worker.finished_ok.connect(self._on_ai_fit_ok)
        self._tr_worker.failed.connect(self._on_ai_fit_fail)
        self._tr_worker.finished.connect(self._tr_worker.deleteLater)
        self._tr_worker.start()

    def _on_ai_fit_ok(self, res: dict):
        self.btn_ai_fit.setEnabled(True)
        self.btn_ai_fit.setText("🤖 수정한 한글로 영어 맞추기")
        if res.get("name_en"):
            self.ed_name_en.setText(res["name_en"])
        if res.get("instruction"):
            self.ed_inst_en.setText(res["instruction"])
        if res.get("short_cue"):
            self.ed_short_en.setText(res["short_cue"])

    def _on_ai_fit_fail(self, err: str):
        self.btn_ai_fit.setEnabled(True)
        self.btn_ai_fit.setText("🤖 수정한 한글로 영어 맞추기")
        QMessageBox.warning(self, "AI 변환 오류", f"영어 구령 생성 중 오류가 발생했습니다:\n{err}")

    def _on_accept(self):
        self._save_tier_fields(self._active_tier)
        self._mov["name_kr"] = compose_hangul_jamo(self.ed_name_kr.text().strip()) or self._mov.get("name_kr", "")
        self._mov["name_en"] = self.ed_name_en.text().strip() or self._mov.get("name_en", "")
        self._mov["stage"] = self.combo_stage.currentData()
        self._mov["cadence_type"] = self.combo_cadence.currentData()
        self._mov["needs_recovery"] = self.chk_recovery.isChecked()
        self._mov["instruction_kr"] = compose_hangul_jamo(self.ed_inst_kr.text().strip())
        self._mov["short_cue_kr"] = compose_hangul_jamo(self.ed_short_kr.text().strip())
        self.accept()

    def get_updated_movement(self) -> Dict[str, Any]:
        return copy.deepcopy(self._mov)


_JR_CATALOG_CATEGORIES: List[tuple[str, str]] = [
    ("all", "📋 전체 종목 보기"),
    ("stage_0_setup", "0. 줄잡기·정렬"),
    ("stage_1_warmup", "1. 기본 몸풀기"),
    ("stage_2_basics", "2. 기본기 (입문)"),
    ("stage_3_applied", "3. 응용·연결"),
    ("stage_4_advanced", "4. 고난도·스피드"),
    ("stage_5_cooldown", "5. 마무리 스트레칭"),
    ("grade_personal", "🏆 개인 급수 (1~28번)"),
    ("grade_long_rope", "🪢 긴줄·쌍줄 (1~22번)"),
    ("tuesday_timer", "⏱️ 급수 연습·휴식 타이머"),
]


def _catalog_category_for_movement(mov: Dict[str, Any]) -> str:
    st = str(mov.get("stage") or "")
    if st.startswith("grade_p"):
        return "grade_personal"
    if st.startswith("grade_lr"):
        return "grade_long_rope"
    if st.startswith("stage_tue_"):
        return "tuesday_timer"
    return st or "stage_2_basics"


def _catalog_category_label(cat_key: str) -> str:
    for k, lbl in _JR_CATALOG_CATEGORIES:
        if k == cat_key:
            return lbl
    return cat_key


class JumpRopeCatalogDialog(QDialog):
    """Searchable built-in jump rope movement catalog for 1-click swap or multi-add without typing."""

    def __init__(
        self,
        single_select: bool = False,
        current_lang: str = "en_2",
        parent=None,
    ):
        super().__init__(parent)
        self.single_select = bool(single_select)
        self.current_lang = normalize_lang_code(current_lang)
        self._selected_ids: List[str] = []
        self._all_moves: List[Dict[str, Any]] = list(MASTER_JR_MOVEMENTS)
        self._move_map: Dict[str, Dict[str, Any]] = {m["id"]: m for m in self._all_moves}
        self._updating_tbl = False

        self.setWindowTitle(
            "🔄 줄넘기 종목 교체 선택 (클릭으로 바로 선택)"
            if self.single_select
            else "📋 줄넘기 종목 도감 — 원하는 종목 골라 넣기"
        )
        self.resize(900, 540)

        root = QVBoxLayout(self)
        root.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(QLabel("<b>분류:</b>"))
        self.combo_cat = QComboBox()
        for ck, clbl in _JR_CATALOG_CATEGORIES:
            self.combo_cat.addItem(clbl, ck)
        self.combo_cat.currentIndexChanged.connect(self._refresh_list)
        top.addWidget(self.combo_cat)

        top.addWidget(QLabel("<b>검색:</b>"))
        self.ed_search = QLineEdit()
        bind_hangul_composer(self.ed_search)
        self.ed_search.setPlaceholderText("종목명·번호 검색 (예: 구보, 2단, 7번, 긴줄, 스트레칭)")
        self.ed_search.textChanged.connect(self._refresh_list)
        top.addWidget(self.ed_search, 1)
        root.addLayout(top)

        self.tbl = QTableWidget()
        if self.single_select:
            self.tbl.setColumnCount(5)
            self.tbl.setHorizontalHeaderLabels(["분류", "종목 명칭", "기본 박자", "BPM", "지도 멘트 미리보기"])
            self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
            self.tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
            self.tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
            self.tbl.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
            self.tbl.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
            self.tbl.setColumnWidth(0, 125)
            self.tbl.setColumnWidth(1, 210)
            self.tbl.setColumnWidth(2, 130)
            self.tbl.cellDoubleClicked.connect(self._on_single_double_click)
        else:
            self.tbl.setColumnCount(6)
            self.tbl.setHorizontalHeaderLabels(["선택", "분류", "종목 명칭", "기본 박자", "BPM", "지도 멘트 미리보기"])
            self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            self.tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
            self.tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
            self.tbl.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
            self.tbl.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
            self.tbl.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
            self.tbl.setColumnWidth(1, 125)
            self.tbl.setColumnWidth(2, 200)
            self.tbl.setColumnWidth(3, 130)
            self.tbl.itemChanged.connect(self._on_multi_item_changed)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        root.addWidget(self.tbl, 1)

        bot = QHBoxLayout()
        self.lbl_count = QLabel("")
        self.lbl_count.setStyleSheet("font-weight: bold; color: #2563eb;")
        bot.addWidget(self.lbl_count)
        if not self.single_select:
            btn_clr = QPushButton("선택 해제")
            btn_clr.clicked.connect(self._clear_multi_selection)
            bot.addWidget(btn_clr)
        bot.addStretch(1)
        btn_cancel = QPushButton("취소")
        btn_cancel.clicked.connect(self.reject)
        self.btn_ok = QPushButton("✅ 이 종목으로 교체" if self.single_select else "➕ 선택한 종목 추가")
        self.btn_ok.setStyleSheet(
            "background-color: #16a34a; color: white; font-weight: bold; padding: 7px 14px; border-radius: 5px;"
        )
        self.btn_ok.clicked.connect(self._on_accept)
        bot.addWidget(btn_cancel)
        bot.addWidget(self.btn_ok)
        root.addLayout(bot)

        self._refresh_list()

    def _filtered_moves(self) -> List[Dict[str, Any]]:
        cat = self.combo_cat.currentData() or "all"
        q = compose_hangul_jamo(self.ed_search.text().strip()).lower()
        out: List[Dict[str, Any]] = []
        for m in self._all_moves:
            m_cat = _catalog_category_for_movement(m)
            if cat != "all" and m_cat != cat:
                continue
            if q:
                hay = " ".join([
                    str(m.get("name_kr", "")),
                    str(m.get("name_en", "")),
                    " ".join(m.get("keywords", [])),
                    str(m.get("instruction_kr", "")),
                ]).lower()
                if q not in hay:
                    continue
            out.append(m)
        return out

    def _refresh_list(self):
        self._updating_tbl = True
        self.tbl.setUpdatesEnabled(False)
        try:
            self.tbl.blockSignals(True)
            self.tbl.setRowCount(0)
            moves = self._filtered_moves()
            for r, m in enumerate(moves):
                self.tbl.insertRow(r)
                cat_lbl = _catalog_category_label(_catalog_category_for_movement(m))
                cad_lbl = JR_CADENCE_LABELS.get(m.get("cadence_type", "beat_8x4"), m.get("cadence_type", ""))
                bpm_txt = f"{int(m.get('default_bpm', 120))} BPM"
                _, cue_txt = JumpRopeEngine.get_movement_text(m, self.current_lang, "detailed")
                col_off = 0
                if not self.single_select:
                    chk = QTableWidgetItem()
                    chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                    chk.setCheckState(Qt.CheckState.Checked if m["id"] in self._selected_ids else Qt.CheckState.Unchecked)
                    chk.setData(Qt.ItemDataRole.UserRole, m["id"])
                    self.tbl.setItem(r, 0, chk)
                    col_off = 1

                it_cat = QTableWidgetItem(cat_lbl)
                it_cat.setData(Qt.ItemDataRole.UserRole, m["id"])
                self.tbl.setItem(r, col_off, it_cat)
                self.tbl.setItem(r, col_off + 1, QTableWidgetItem(m.get("name_kr", "")))
                self.tbl.setItem(r, col_off + 2, QTableWidgetItem(cad_lbl))
                self.tbl.setItem(r, col_off + 3, QTableWidgetItem(bpm_txt))
                self.tbl.setItem(r, col_off + 4, QTableWidgetItem(cue_txt))
            self.tbl.blockSignals(False)
        finally:
            self.tbl.setUpdatesEnabled(True)
            self._updating_tbl = False
        self._update_count_label()

    def _update_count_label(self):
        if self.single_select:
            self.lbl_count.setText(f"검색 결과: {self.tbl.rowCount()}종목 (더블클릭으로 바로 교체)")
        else:
            n = len(self._selected_ids)
            self.lbl_count.setText(f"검색 결과: {self.tbl.rowCount()}종목 · 선택됨: {n}종목")
            self.btn_ok.setText(f"➕ 선택한 {n}종목 추가" if n > 0 else "➕ 선택한 종목 추가")

    def _on_multi_item_changed(self, item: QTableWidgetItem):
        if self._updating_tbl or item.column() != 0:
            return
        mid = item.data(Qt.ItemDataRole.UserRole)
        if not mid:
            return
        if item.checkState() == Qt.CheckState.Checked:
            if mid not in self._selected_ids:
                self._selected_ids.append(mid)
        else:
            if mid in self._selected_ids:
                self._selected_ids.remove(mid)
        self._update_count_label()

    def _clear_multi_selection(self):
        self._selected_ids.clear()
        self._refresh_list()

    def _on_single_double_click(self, row: int, _col: int):
        it = self.tbl.item(row, 0)
        if it:
            mid = it.data(Qt.ItemDataRole.UserRole)
            if mid:
                self._selected_ids = [mid]
                self.accept()

    def _on_accept(self):
        if self.single_select:
            row = self.tbl.currentRow()
            if row < 0:
                QMessageBox.information(self, "안내", "교체할 종목을 먼저 클릭해 선택해 주세요.")
                return
            it = self.tbl.item(row, 0)
            mid = it.data(Qt.ItemDataRole.UserRole) if it else None
            if not mid:
                return
            self._selected_ids = [mid]
            self.accept()
        else:
            if not self._selected_ids:
                QMessageBox.information(self, "안내", "추가할 종목을 1개 이상 체크해 주세요.")
                return
            self.accept()

    def get_selected_movements(self) -> List[Dict[str, Any]]:
        return [copy.deepcopy(self._move_map[mid]) for mid in self._selected_ids if mid in self._move_map]


class JumpRopeTab(QWidget):
    """Dedicated Music Jump Rope editing tab with 3-card automation UI and collapsible editor."""

    def __init__(self, main_window=None):
        super().__init__()
        self.main_window = main_window
        self.pattern_manager = JumpRopePatternManager()
        self.bgm_paths: List[str] = []
        self.current_stages: List[Dict[str, Any]] = copy.deepcopy(DEFAULT_JR_STAGES)
        self.current_movements: List[Dict[str, Any]] = []
        self.stage_checks: Dict[str, QCheckBox] = {}
        self._active_pattern_name: str = ""
        self._curriculum_source_name: str = ""
        self._loaded_doc_text: str = ""
        self._detected_bgm_bpm: Optional[int] = None
        self._bgm_first_beat_sec: float = 0.0
        self._bgm_total_duration_sec: float = 0.0
        self._preset_full_bgm_mode: bool = False
        self._updating_ui: bool = False
        self._initializing: bool = True
        self._preview_wav_path: str = ""
        self._synth_thread: Optional[JumpRopeSynthThread] = None
        self._preview_thread: Optional[JumpRopeSynthThread] = None
        self._ai_worker: Optional[JumpRopeCurriculumAIWorker] = None
        self._bpm_worker: Optional[BGMDetectBPMThread] = None

        self._summary_timer = QTimer(self)
        self._summary_timer.setSingleShot(True)
        self._summary_timer.setInterval(150)
        self._summary_timer.timeout.connect(self._update_summary_label)

        self.setAcceptDrops(True)
        self.init_ui()
        self._apply_preset_internal("jr_full_standard")
        self.refresh_patterns_combo()

        saved_auto = self.pattern_manager.load_autosave()
        if saved_auto:
            self._apply_loaded_pattern_dict(saved_auto, is_autosave=True)
            self.lbl_status.setText("💾 마지막 음악줄넘기 설정이 자동 복원되었습니다.")
        else:
            self.refresh_table_display()
        self._initializing = False

    # ------------------------------------------------------------------
    # Drag & Drop (Document -> Progress Split, Audio -> BGM & BPM detect)
    # ------------------------------------------------------------------
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if not urls:
            return
        doc_exts = {".hwpx", ".xlsx", ".docx", ".pdf", ".csv", ".txt", ".md", ".json"}
        audio_exts = {".mp3", ".wav", ".ogg", ".m4a", ".flac"}
        audio_files: List[str] = []
        doc_file: Optional[str] = None
        for u in urls:
            fp = u.toLocalFile()
            if not fp or not os.path.exists(fp):
                continue
            ext = os.path.splitext(fp)[1].lower()
            if ext in doc_exts and doc_file is None:
                doc_file = fp
            elif ext in audio_exts:
                audio_files.append(fp)

        if audio_files:
            self._add_bgm_files(audio_files)
        if doc_file:
            self.load_curriculum_file_path(doc_file)
        event.acceptProposedAction()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def init_ui(self):
        root_layout = QVBoxLayout(self)
        root_layout.setSpacing(8)
        dark = _is_dark_theme()

        # ── Top Bar: File Import, Google Link, Routine Presets ──
        top_frame = QFrame()
        top_frame.setStyleSheet(
            "QFrame { background-color: #2b3138; border: 1px solid #495057; border-radius: 8px; }"
            if dark
            else "QFrame { background-color: #f8fafc; border: 1px solid #cbd5e1; border-radius: 8px; }"
        )
        top_layout = QHBoxLayout(top_frame)
        top_layout.setContentsMargins(10, 8, 10, 8)

        self.btn_load_curriculum = QPushButton("📂 지도표 파일 넣기 (진도 자동 세분화)")
        self.btn_load_curriculum.setToolTip(
            "한글(.hwpx), 엑셀(.xlsx), 워드(.docx), PDF, CSV, TXT 지도표 파일을 넣으면 진도별 단계로 자동 세분화합니다.\n"
            "(창으로 파일을 바로 끌어다 놓아도 됩니다)"
        )
        self.btn_load_curriculum.setStyleSheet(
            "background-color: #0284c7; color: white; font-weight: bold; padding: 6px 12px; border-radius: 5px;"
        )
        self.btn_load_curriculum.clicked.connect(self.on_load_curriculum_file)

        self.btn_load_gdrive = QPushButton("🔗 구글링크")
        self.btn_load_gdrive.setToolTip("구글 드라이브/문서/시트 링크에서 줄넘기 지도표를 불러옵니다.")
        self.btn_load_gdrive.clicked.connect(self.on_load_curriculum_gdrive)

        lbl_pat_color = "#f8fafc" if dark else "#0f172a"
        lbl_pat = QLabel("<b>📂 내 루틴:</b>")
        lbl_pat.setStyleSheet(f"background-color: transparent; border: none; color: {lbl_pat_color};")

        self.combo_patterns = QComboBox()
        self.combo_patterns.setMinimumWidth(180)
        self.combo_patterns.currentIndexChanged.connect(self._on_pattern_selected)

        self.btn_save_pattern = QPushButton("💾 저장")
        self.btn_save_pattern.setStyleSheet(
            "background-color: #2563eb; color: white; font-weight: bold; padding: 5px 10px; border-radius: 5px;"
        )
        self.btn_save_pattern.clicked.connect(self._on_save_pattern)

        self.btn_delete_pattern = QPushButton("🗑️")
        self.btn_delete_pattern.setToolTip("선택한 저장 루틴 삭제")
        self.btn_delete_pattern.clicked.connect(self._on_delete_pattern)

        self.btn_reset_default = QPushButton("🔄 기본 초기화")
        self.btn_reset_default.setToolTip("기본 음악줄넘기 표준 루틴으로 초기화합니다.")
        self.btn_reset_default.clicked.connect(self._on_reset_to_default)

        top_layout.addWidget(self.btn_load_curriculum)
        top_layout.addWidget(self.btn_load_gdrive)
        top_layout.addSpacing(8)
        top_layout.addWidget(lbl_pat)
        top_layout.addWidget(self.combo_patterns, 1)
        top_layout.addWidget(self.btn_save_pattern)
        top_layout.addWidget(self.btn_delete_pattern)
        top_layout.addWidget(self.btn_reset_default)
        root_layout.addWidget(top_frame)

        # ── Scrollable 3-Card Automation Body ──
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: none; }")
        body_widget = QWidget()
        body_layout = QVBoxLayout(body_widget)
        body_layout.setSpacing(10)

        # Card 1: Progress Stages & Course Presets (with 1-click Quick Templates)
        grp_stage = QGroupBox("1. 🪢 기본 템플릿 · 진도별 단계 선택 (클릭 한 번으로 구성 후 아래에서 종목 조정)")
        grp_stage.setStyleSheet("QGroupBox { font-weight: bold; }")
        l_stage = QVBoxLayout(grp_stage)

        quick_tpl_row = QHBoxLayout()
        quick_tpl_row.setSpacing(5)
        quick_tpl_row.addWidget(QLabel("<b>빠른 템플릿:</b>"))
        self._quick_tpl_buttons: Dict[str, QPushButton] = {}
        self._quick_tpl_specs = [
            ("jr_full_standard", "🪢 표준 풀코스"),
            ("jr_music_flow", "🎵 음악작품 8박자"),
            ("jr_bgm_full_8beat", "🥁 브금 풀곡 8박자"),
            ("jr_quick_5min", "⚡ 5분 쾌속"),
            ("jr_grade_all_28", "🏆 개인 급수(1~28)"),
            ("jr_long_rope_all_22", "🪢 긴줄·쌍줄(1~22)"),
        ]
        tpl_css = (
            "QPushButton { padding: 4px 8px; border-radius: 5px; border: 1px solid #94a3b8; font-size: 11px; font-weight: bold; }"
            "QPushButton:checked { background-color: #2563eb; color: white; border-color: #1d4ed8; }"
        )
        for pk, plbl in self._quick_tpl_specs:
            if pk not in JR_PRESETS:
                continue
            tb = QPushButton(plbl)
            tb.setCheckable(True)
            tb.setStyleSheet(tpl_css)
            tb.clicked.connect(lambda _=False, key=pk: self._on_quick_template_clicked(key))
            self._quick_tpl_buttons[pk] = tb
            quick_tpl_row.addWidget(tb)
        quick_tpl_row.addStretch(1)
        l_stage.addLayout(quick_tpl_row)

        self.lbl_curriculum_badge = QLabel("📌 현재 구성: 기본 음악줄넘기 진도 (0.줄잡기 ➔ 1.몸풀기 ➔ 2.기본기 ➔ 3.응용 ➔ 4.고난도 ➔ 5.마무리)")
        self.lbl_curriculum_badge.setStyleSheet(
            "background-color: #172554; color: #bae6fd; border: 1px solid #1d4ed8; border-radius: 5px; padding: 4px 8px; font-size: 12px;"
            if dark
            else "background-color: #eff6ff; color: #1e40af; border: 1px solid #bfdbfe; border-radius: 5px; padding: 4px 8px; font-size: 12px;"
        )
        l_stage.addWidget(self.lbl_curriculum_badge)

        self.stage_grid_widget = QWidget()
        self.stage_grid_layout = QGridLayout(self.stage_grid_widget)
        self.stage_grid_layout.setContentsMargins(0, 2, 0, 2)
        self.stage_grid_layout.setHorizontalSpacing(14)
        self.stage_grid_layout.setVerticalSpacing(4)
        l_stage.addWidget(self.stage_grid_widget)

        row_pre = QHBoxLayout()
        row_pre.addWidget(QLabel("<b>전체 추천 코스:</b>"))
        self.combo_preset = QComboBox()
        for pk, pdata in JR_PRESETS.items():
            self.combo_preset.addItem(pdata["name_kr"], pk)
        self.combo_preset.addItem("✏️ [사용자 정의 / 지도표] 직접 구성", "custom")
        self.combo_preset.currentIndexChanged.connect(self.on_preset_changed)
        row_pre.addWidget(self.combo_preset, 1)
        l_stage.addLayout(row_pre)

        self.lbl_preset_desc = QLabel("")
        self.lbl_preset_desc.setStyleSheet(
            f"color: {'#cbd5e1' if dark else '#475569'}; font-size: 12px;"
        )
        l_stage.addWidget(self.lbl_preset_desc)
        body_layout.addWidget(grp_stage)

        # Card 2: Always-Visible Applied Movements Builder (Zero-Typing Select, Swap, Reorder & Fine-Tune)
        grp_tbl = QGroupBox("2. 🎯 적용 종목 구성 (클릭으로 선택 추가 · 🔄교체 · ▲▼순서변경 · 미세조정)")
        grp_tbl.setStyleSheet("QGroupBox { font-weight: bold; }")
        l_tbl = QVBoxLayout(grp_tbl)
        l_tbl.setSpacing(6)

        row_qadd = QHBoxLayout()
        row_qadd.setSpacing(6)
        row_qadd.addWidget(QLabel("<b>종목 바로 추가:</b>"))
        self.combo_quick_cat = QComboBox()
        for ck, clbl in _JR_CATALOG_CATEGORIES:
            self.combo_quick_cat.addItem(clbl, ck)
        self.combo_quick_cat.currentIndexChanged.connect(self._refresh_quick_add_moves)
        row_qadd.addWidget(self.combo_quick_cat)

        self.combo_quick_move = QComboBox()
        self.combo_quick_move.setMinimumWidth(220)
        row_qadd.addWidget(self.combo_quick_move, 1)

        btn_quick_add = QPushButton("➕ 선택 종목 추가")
        btn_quick_add.setStyleSheet(
            "background-color: #16a34a; color: white; font-weight: bold; padding: 5px 10px; border-radius: 5px;"
        )
        btn_quick_add.setToolTip("선택한 기본 종목을 타이핑 없이 지도 멘트·박자 포함 바로 목록에 추가합니다.")
        btn_quick_add.clicked.connect(self.quick_add_selected_movement)
        row_qadd.addWidget(btn_quick_add)

        btn_catalog = QPushButton("📋 종목 도감 (다중 추가)")
        btn_catalog.setStyleSheet(
            "background-color: #2563eb; color: white; font-weight: bold; padding: 5px 10px; border-radius: 5px;"
        )
        btn_catalog.setToolTip("전체 80+개 줄넘기 종목을 검색하고 여러 개를 체크해 한 번에 추가합니다.")
        btn_catalog.clicked.connect(self.open_catalog_multi_add)
        row_qadd.addWidget(btn_catalog)

        btn_add_manual = QPushButton("✍️ 직접 입력")
        btn_add_manual.setToolTip("도감에 없는 나만의 종목 이름을 직접 입력해 추가합니다.")
        btn_add_manual.clicked.connect(self.add_custom_movement)
        row_qadd.addWidget(btn_add_manual)
        l_tbl.addLayout(row_qadd)

        row_filter = QHBoxLayout()
        self.chk_only_enabled = QCheckBox("☑️ 실제 적용 종목만 보기")
        self.chk_only_enabled.setChecked(True)
        self.chk_only_enabled.setStyleSheet("font-weight: bold;")
        self.chk_only_enabled.setToolTip("체크하면 실제로 음원에 들어가는 적용 종목만 순서대로 깔끔하게 보여줍니다.")
        self.chk_only_enabled.toggled.connect(self.refresh_table_display)
        row_filter.addWidget(self.chk_only_enabled)

        row_filter.addSpacing(8)
        row_filter.addWidget(QLabel("<b>진도 단계 보기:</b>"))
        self.combo_stage_filter = QComboBox()
        self.combo_stage_filter.currentIndexChanged.connect(self.refresh_table_display)
        row_filter.addWidget(self.combo_stage_filter, 1)

        self.lbl_active_count = QLabel("적용 0종목")
        self.lbl_active_count.setStyleSheet(
            "background-color: #1e3a8a; color: #dbeafe; border-radius: 4px; padding: 2px 8px; font-weight: bold; font-size: 11px;"
            if dark
            else "background-color: #dbeafe; color: #1e40af; border-radius: 4px; padding: 2px 8px; font-weight: bold; font-size: 11px;"
        )
        row_filter.addWidget(self.lbl_active_count)
        l_tbl.addLayout(row_filter)

        self.table_moves = QTableWidget()
        self.table_moves.setColumnCount(6)
        self.table_moves.setHorizontalHeaderLabels(
            ["적용", "순서 · 단계", "종목 명칭 (더블클릭/🔄 교체)", "사범 지도 멘트 (미세조정)", "박자 · 횟수", "순서 · 편집"]
        )
        self.table_moves.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table_moves.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table_moves.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table_moves.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table_moves.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table_moves.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.table_moves.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_moves.setMinimumHeight(230)
        self.table_moves.itemChanged.connect(self._on_table_item_changed)
        self.table_moves.cellDoubleClicked.connect(self._on_table_cell_double_clicked)
        l_tbl.addWidget(self.table_moves)

        h_tbl_btn = QHBoxLayout()
        btn_del = QPushButton("➖ 선택 삭제")
        btn_del.clicked.connect(self.delete_selected_movement)
        btn_up = QPushButton("▲ 위로")
        btn_up.clicked.connect(self.move_item_up)
        btn_down = QPushButton("▼ 아래로")
        btn_down.clicked.connect(self.move_item_down)
        btn_chk_all = QPushButton("전체 선택")
        btn_chk_all.clicked.connect(lambda: self.toggle_all_checks(True))
        btn_unchk_all = QPushButton("전체 해제")
        btn_unchk_all.clicked.connect(lambda: self.toggle_all_checks(False))

        h_tbl_btn.addWidget(btn_del)
        h_tbl_btn.addWidget(btn_up)
        h_tbl_btn.addWidget(btn_down)
        h_tbl_btn.addStretch()
        h_tbl_btn.addWidget(btn_chk_all)
        h_tbl_btn.addWidget(btn_unchk_all)
        l_tbl.addLayout(h_tbl_btn)
        body_layout.addWidget(grp_tbl)
        self._refresh_quick_add_moves()

        # Card 3: 9-Tier Language & English Difficulty
        grp_lang = QGroupBox("3. 🌍 구령 언어 · 영어 난이도 (한·영 3단계 · 100% 영어 5단계)")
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

        row_order = QHBoxLayout()
        row_order.addWidget(QLabel("<b>🔄 지시어 순서 (한·영 모드):</b>"))
        self.combo_lang_order = QComboBox()
        self.combo_lang_order.addItem("🇺🇸 영어 먼저 ➔ 🇰🇷 한국어 지시 (추천)", "en_first")
        self.combo_lang_order.addItem("🇰🇷 한국어 먼저 ➔ 🇺🇸 영어", "kr_first")
        self.combo_lang_order.currentIndexChanged.connect(self._on_lang_order_changed)
        row_order.addWidget(self.combo_lang_order, 1)

        self.btn_preview_sample = QPushButton("▶ 현재 설정 1동작 미리듣기")
        self.btn_preview_sample.setStyleSheet(
            "background-color: #eff6ff; color: #1d4ed8; font-weight: bold; padding: 5px 10px; border: 1px solid #93c5fd; border-radius: 5px;"
        )
        self.btn_preview_sample.clicked.connect(self.preview_current_sample)

        self.btn_preview_stop = QPushButton("⏹ 정지")
        self.btn_preview_stop.setStyleSheet(
            "background-color: #fee2e2; color: #b91c1c; font-weight: bold; padding: 5px 10px; border: 1px solid #fca5a5; border-radius: 5px;"
        )
        self.btn_preview_stop.clicked.connect(self.stop_preview)

        row_order.addWidget(self.btn_preview_sample)
        row_order.addWidget(self.btn_preview_stop)
        l_lang.addLayout(row_order)

        self.lbl_lang_sample = QLabel("")
        self.lbl_lang_sample.setStyleSheet(
            "background-color: #172554; color: #bae6fd; border: 1px solid #1d4ed8; border-radius: 5px; padding: 5px 8px; font-size: 12px;"
            if dark
            else "background-color: #f0f9ff; color: #0369a1; border: 1px solid #bae6fd; border-radius: 5px; padding: 5px 8px; font-size: 12px;"
        )
        l_lang.addWidget(self.lbl_lang_sample)
        body_layout.addWidget(grp_lang)

        # Card 4: BPM, Start Position, Rhythm Guide, Speaker & BGM
        grp_opt = QGroupBox("4. 🎵 음악(BPM) · 8박자 시작 위치 · 리듬 가이드 · 목소리")
        grp_opt.setStyleSheet("QGroupBox { font-weight: bold; }")
        l_opt = QVBoxLayout(grp_opt)

        row_bpm = QHBoxLayout()
        row_bpm.addWidget(QLabel("<b>줄넘기 템포:</b>"))
        self.btn_bpm_95 = QPushButton("95 느림")
        self.btn_bpm_105 = QPushButton("108 입문")
        self.btn_bpm_120 = QPushButton("120 표준")
        self.btn_bpm_130 = QPushButton("132 경쾌")
        self.btn_bpm_140 = QPushButton("148 고속")
        self.bpm_btn_group = QButtonGroup(self)
        for b_btn, b_val in (
            (self.btn_bpm_95, 95),
            (self.btn_bpm_105, 108),
            (self.btn_bpm_120, 120),
            (self.btn_bpm_130, 132),
            (self.btn_bpm_140, 148),
        ):
            b_btn.setCheckable(True)
            b_btn.setStyleSheet(
                "QPushButton { padding: 4px 8px; border-radius: 4px; border: 1px solid #cbd5e1; }"
                "QPushButton:checked { background-color: #2563eb; color: white; font-weight: bold; border-color: #1d4ed8; }"
            )
            self.bpm_btn_group.addButton(b_btn, b_val)
            row_bpm.addWidget(b_btn)
        self.btn_bpm_120.setChecked(True)
        self.bpm_btn_group.idClicked.connect(self._on_quick_bpm_clicked)

        self.lbl_bpm_now = QLabel("120 BPM")
        self.lbl_bpm_now.setStyleSheet("font-weight: bold; color: #16a34a; margin-left: 6px;")
        row_bpm.addWidget(self.lbl_bpm_now)

        self.btn_apply_bgm_bpm = QPushButton("⚡ 감지 BPM 맞춤")
        self.btn_apply_bgm_bpm.setVisible(False)
        self.btn_apply_bgm_bpm.setStyleSheet(
            "background-color: #f59e0b; color: #0f172a; font-weight: bold; padding: 4px 8px; border-radius: 4px;"
        )
        self.btn_apply_bgm_bpm.clicked.connect(self._on_apply_detected_bpm)
        row_bpm.addWidget(self.btn_apply_bgm_bpm)

        row_bpm.addSpacing(8)
        row_bpm.addWidget(QLabel("<b>박자·심사:</b>"))
        self.combo_beat_override = QComboBox()
        for ov_lbl, ov_val in (
            ("동작별 기본 유지 (난이도 맞춤)", ""),
            ("🐣 유치부 급수 심사 (50개 카운트)", "reps_50"),
            ("🏆 초등부 급수 심사 (100개 카운트)", "reps_100"),
            ("⏱️ 급수 1분 30초 연습 (휘슬)", "practice_90s"),
            ("🔢 기본 30개 카운트", "reps_30"),
            ("전체 2박자 (짧은 전환)", "beat_2"),
            ("전체 4박자 (1마디)", "beat_4"),
            ("전체 8박자 (8비트)", "beat_8"),
            ("전체 16박자 (8×2)", "beat_8x2"),
            ("전체 32박자 (8×4 · 표준)", "beat_8x4"),
            ("전체 64박자 (8×8)", "beat_8x8"),
        ):
            self.combo_beat_override.addItem(ov_lbl, ov_val)
        self.combo_beat_override.currentIndexChanged.connect(lambda: self._autosave_and_refresh_summary())
        row_bpm.addWidget(self.combo_beat_override)
        row_bpm.addStretch()
        l_opt.addLayout(row_bpm)

        row_rhythm = QHBoxLayout()
        self.chk_pre_cue = QCheckBox("예비구령 (5,6,7,8!)")
        self.chk_pre_cue.setChecked(True)
        self.chk_pre_cue.toggled.connect(lambda: self._autosave_and_refresh_summary())

        self.chk_beat_guide = QCheckBox("4/4 리듬 비트 가이드")
        self.chk_beat_guide.setChecked(True)
        self.chk_beat_guide.toggled.connect(lambda: self._autosave_state())

        self.chk_movement_bpm = QCheckBox("🎯 난이도별 맞춤 BPM")
        self.chk_movement_bpm.setChecked(False)
        self.chk_movement_bpm.setToolTip("켜면 각 급수·긴줄 동작의 난이도에 맞춘 전용 BPM 템포를 자동 적용합니다.")
        self.chk_movement_bpm.toggled.connect(lambda: self._autosave_and_refresh_summary())

        row_rhythm.addWidget(self.chk_pre_cue)
        row_rhythm.addWidget(self.chk_beat_guide)
        row_rhythm.addWidget(self.chk_movement_bpm)
        row_rhythm.addSpacing(8)
        row_rhythm.addWidget(QLabel("<b>구령 스타일:</b>"))
        self.combo_count_style = QComboBox()
        for cs_key, cs_lbl in JR_COUNT_STYLES.items():
            self.combo_count_style.addItem(cs_lbl, cs_key)
        self.combo_count_style.currentIndexChanged.connect(lambda: self._autosave_and_refresh_summary())
        row_rhythm.addWidget(self.combo_count_style)

        row_rhythm.addSpacing(8)
        row_rhythm.addWidget(QLabel("<b>숨고르기:</b>"))
        self.combo_recovery = QComboBox()
        for rk, rlbl in JR_RECOVERY_MODES.items():
            self.combo_recovery.addItem(rlbl, rk)
        self.combo_recovery.currentIndexChanged.connect(lambda: self._autosave_and_refresh_summary())
        row_rhythm.addWidget(self.combo_recovery)
        row_rhythm.addStretch()
        l_opt.addLayout(row_rhythm)

        row_voice = QHBoxLayout()
        row_voice.addWidget(QLabel("<b>화자:</b>"))
        self.combo_speaker = QComboBox()
        self.combo_speaker.addItems([
            "선히 (한국어 여성, 기본)",
            "인준 (한국어 남성)",
            "현수 (한국어 남성·다국어)",
        ])
        self.combo_speaker.currentIndexChanged.connect(lambda: self._autosave_state())
        row_voice.addWidget(self.combo_speaker)

        row_voice.addSpacing(8)
        row_voice.addWidget(QLabel("<b>진행:</b>"))
        self.combo_coaching_mode = QComboBox()
        self.combo_coaching_mode.addItem("자세 설명 포함", "detailed")
        self.combo_coaching_mode.addItem("명칭만 빠르게", "quick")
        self.combo_coaching_mode.currentIndexChanged.connect(self._on_coaching_mode_changed)
        row_voice.addWidget(self.combo_coaching_mode)
        row_voice.addStretch()
        l_opt.addLayout(row_voice)

        row_bgm = QHBoxLayout()
        btn_add_bgm = QPushButton("📂 배경음악(BGM) 추가")
        btn_add_bgm.setStyleSheet(
            "background-color: #0d9488; color: white; font-weight: bold; padding: 5px 10px; border-radius: 5px;"
        )
        btn_add_bgm.clicked.connect(self.choose_bgm)
        btn_clr_bgm = QPushButton("초기화")
        btn_clr_bgm.clicked.connect(self.clear_bgm)

        self.lbl_bgm = QLabel("배경음악: 미지정 (리듬 비트·구령만 출력)")
        self.lbl_bgm.setStyleSheet(
            f"color: {'#cbd5e1' if dark else '#475569'}; font-size: 12px;"
        )
        self.chk_ducking = QCheckBox("멘트 시 음악 자동 줄임")
        self.chk_ducking.setChecked(True)
        self.chk_ducking.toggled.connect(lambda: self._autosave_state())

        self.chk_bgm_fill_end = QCheckBox("🔁 브금 끝까지 8박자 채우기")
        self.chk_bgm_fill_end.setChecked(True)
        self.chk_bgm_fill_end.setToolTip(
            "배경음악(BGM) 길이가 루틴보다 길면, 곡이 끝날 때까지 감지된 BPM 속도에 맞춰 8박자 구령을 계속 이어줍니다."
        )
        self.chk_bgm_fill_end.toggled.connect(lambda: self._autosave_and_refresh_summary())

        self.chk_bgm_split_mp3 = QCheckBox("진도별 MP3에도 BGM 입히기")
        self.chk_bgm_split_mp3.setChecked(True)
        self.chk_bgm_split_mp3.toggled.connect(lambda: self._autosave_state())

        row_bgm.addWidget(btn_add_bgm)
        row_bgm.addWidget(btn_clr_bgm)
        row_bgm.addWidget(self.lbl_bgm, 1)
        row_bgm.addWidget(self.chk_bgm_fill_end)
        row_bgm.addWidget(self.chk_ducking)
        row_bgm.addWidget(self.chk_bgm_split_mp3)
        l_opt.addLayout(row_bgm)

        row_start = QHBoxLayout()
        row_start.setSpacing(8)
        row_start.addWidget(QLabel("<b>⏱️ 8박자·구령 시작 위치:</b>"))
        self.spin_start_offset = QDoubleSpinBox()
        self.spin_start_offset.setRange(0.0, 600.0)
        self.spin_start_offset.setDecimals(2)
        self.spin_start_offset.setSingleStep(0.50)
        self.spin_start_offset.setValue(1.0)
        self.spin_start_offset.setSuffix(" 초")
        self.spin_start_offset.setToolTip(
            "처음엔 BGM 리듬만 타다가 몇 초부터 구령/8박자를 시작할지 정합니다. (예: 8.0초, 16.0초)"
        )
        self.spin_start_offset.valueChanged.connect(lambda: self._autosave_and_refresh_summary())
        row_start.addWidget(self.spin_start_offset)

        row_start.addWidget(QLabel("<b>🗣️ 시작 전 준비 멘트:</b>"))
        self.combo_intro_cue = QComboBox()
        for ik, ilbl in JR_INTRO_CUE_MODES.items():
            self.combo_intro_cue.addItem(ilbl, ik)
        self.combo_intro_cue.currentIndexChanged.connect(lambda: self._autosave_and_refresh_summary())
        row_start.addWidget(self.combo_intro_cue)

        lbl_start_hint = QLabel("💡 인트로 리듬 후 [준비! ➔ 띠…] 자동 정렬")
        lbl_start_hint.setStyleSheet(f"color: {'#94a3b8' if dark else '#64748b'}; font-size: 11px;")
        row_start.addWidget(lbl_start_hint)
        row_start.addStretch(1)
        l_opt.addLayout(row_start)
        body_layout.addWidget(grp_opt)

        # ── Collapsible AI & Fine-Tuning Drawer (Collapsed by default) ──
        self.btn_toggle_detail = QPushButton("🔧 AI 맞춤 구성 · 볼륨·신호음·멘트 세부 튜닝 열기 ▼")
        self.btn_toggle_detail.setCheckable(True)
        self.btn_toggle_detail.setChecked(False)
        self.btn_toggle_detail.setStyleSheet(
            "QPushButton { background-color: #e2e8f0; color: #1e293b; font-weight: bold; "
            "padding: 7px 12px; border-radius: 6px; border: 1px solid #cbd5e1; text-align: left; }"
            "QPushButton:checked { background-color: #dbeafe; color: #1e3a8a; border-color: #93c5fd; }"
        )
        self.btn_toggle_detail.toggled.connect(self._on_toggle_detail)
        body_layout.addWidget(self.btn_toggle_detail)

        self.detail_panel = QWidget()
        self.detail_panel.setVisible(False)
        detail_layout = QVBoxLayout(self.detail_panel)
        detail_layout.setContentsMargins(0, 4, 0, 4)
        detail_layout.setSpacing(10)

        # (D-1) AI Curriculum Builder & Refiner
        grp_ai = QGroupBox("🤖 AI 진도별 자동 구성 · 수정한 한글로 영어 맞추기")
        l_ai = QVBoxLayout(grp_ai)
        ai_row = QHBoxLayout()
        self.txt_ai_prompt = QTextEdit()
        bind_hangul_composer(self.txt_ai_prompt)
        self.txt_ai_prompt.setPlaceholderText(
            "예) 초등 저학년 4주차 진도: 1주차 모아뛰기, 2주차 구보·앞뒤, 3주차 좌우·스키, 4주차 30초 스피드 측정"
        )
        self.txt_ai_prompt.setMinimumHeight(46)
        self.txt_ai_prompt.setMaximumHeight(64)

        self.btn_ai_gen = QPushButton("✨ AI 진도·루틴 생성")
        self.btn_ai_gen.setStyleSheet(
            "background-color: #16a34a; color: white; font-weight: bold; padding: 8px 10px; border-radius: 5px;"
        )
        self.btn_ai_gen.clicked.connect(self._on_ai_generate)

        self.btn_ai_refine = QPushButton("🔄 수정한 한글로 영어 맞추기")
        self.btn_ai_refine.setStyleSheet(
            "background-color: #0284c7; color: white; font-weight: bold; padding: 8px 10px; border-radius: 5px;"
        )
        self.btn_ai_refine.clicked.connect(self._on_ai_refine)

        btn_ai_cfg = QPushButton("⚙️ AI 설정")
        btn_ai_cfg.clicked.connect(self._on_open_ai_settings)

        ai_row.addWidget(self.txt_ai_prompt, 1)
        ai_row.addWidget(self.btn_ai_gen)
        ai_row.addWidget(self.btn_ai_refine)
        ai_row.addWidget(btn_ai_cfg)
        l_ai.addLayout(ai_row)
        detail_layout.addWidget(grp_ai)

        # (D-2) Fine Tuning
        grp_tune = QGroupBox("🎛️ 세부 튜닝 (정밀 BPM · 볼륨 · 전환 신호음 · 시작/종료 멘트 · JSON)")
        l_tune = QVBoxLayout(grp_tune)

        r_bpm = QHBoxLayout()
        r_bpm.addWidget(QLabel("<b>정밀 BPM:</b>"))
        self.slider_tempo = QSlider(Qt.Orientation.Horizontal)
        self.slider_tempo.setRange(70, 180)
        self.slider_tempo.setValue(120)
        self.slider_tempo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.slider_tempo.valueChanged.connect(self.on_tempo_changed)
        self.slider_tempo.sliderReleased.connect(self._autosave_state)
        self.lbl_tempo = QLabel("120 BPM")
        r_bpm.addWidget(self.slider_tempo, 1)
        r_bpm.addWidget(self.lbl_tempo)
        r_bpm.addSpacing(12)

        r_bpm.addWidget(QLabel("<b>단계 전환 신호음:</b>"))
        self.combo_signal = QComboBox()
        self.combo_signal.addItem("🗣️ 'Next!' 단계 전환 (추천)", "next_voice")
        self.combo_signal.addItem("🎵 맑은 차임벨", "bell")
        self.combo_signal.addItem("🔔 전자 비프음", "beep")
        self.combo_signal.addItem("📢 심판 호각", "whistle")
        self.combo_signal.addItem("🔇 효과음 없음", "none")
        self.combo_signal.currentIndexChanged.connect(lambda: self._autosave_state())
        r_bpm.addWidget(self.combo_signal)
        l_tune.addLayout(r_bpm)

        r_vol = QHBoxLayout()
        r_vol.addWidget(QLabel("BGM:"))
        self.slider_bgm = QSlider(Qt.Orientation.Horizontal)
        self.slider_bgm.setRange(0, 100)
        self.slider_bgm.setValue(60)
        self.lbl_bgm_vol = QLabel("60%")
        self.slider_bgm.valueChanged.connect(self._on_vol_changed)
        self.slider_bgm.sliderReleased.connect(self._autosave_state)
        r_vol.addWidget(self.slider_bgm, 1)
        r_vol.addWidget(self.lbl_bgm_vol)

        r_vol.addWidget(QLabel("음성:"))
        self.slider_voice = QSlider(Qt.Orientation.Horizontal)
        self.slider_voice.setRange(50, 150)
        self.slider_voice.setValue(105)
        self.lbl_voice_vol = QLabel("105%")
        self.slider_voice.valueChanged.connect(self._on_vol_changed)
        self.slider_voice.sliderReleased.connect(self._autosave_state)
        r_vol.addWidget(self.slider_voice, 1)
        r_vol.addWidget(self.lbl_voice_vol)

        r_vol.addWidget(QLabel("리듬비트:"))
        self.slider_beat = QSlider(Qt.Orientation.Horizontal)
        self.slider_beat.setRange(0, 100)
        self.slider_beat.setValue(55)
        self.lbl_beat_vol = QLabel("55%")
        self.slider_beat.valueChanged.connect(self._on_vol_changed)
        self.slider_beat.sliderReleased.connect(self._autosave_state)
        r_vol.addWidget(self.slider_beat, 1)
        r_vol.addWidget(self.lbl_beat_vol)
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
        body_layout.addWidget(self.detail_panel)

        scroll.setWidget(body_widget)
        root_layout.addWidget(scroll, 1)

        # ── Bottom Status & 3 Export Actions ──
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        root_layout.addWidget(self.progress_bar)

        info_row = QHBoxLayout()
        self.lbl_summary = QLabel("선택 동작 0개 | 예상 약 0분 0초")
        self.lbl_summary.setStyleSheet(
            f"font-weight: bold; color: {'#f8fafc' if dark else '#0f172a'};"
        )
        self.lbl_status = QLabel("지도표 파일을 넣거나 진도 단계·영어 난이도를 고른 뒤 생성 버튼을 누르세요.")
        self.lbl_status.setStyleSheet(
            f"color: {'#60a5fa' if dark else '#2563eb'}; font-weight: bold;"
        )
        info_row.addWidget(self.lbl_summary)
        info_row.addStretch()
        info_row.addWidget(self.lbl_status)
        root_layout.addLayout(info_row)

        h_bottom = QHBoxLayout()
        self.btn_generate_timeline = QPushButton("🚀 음악 편집기 타임라인으로 로드")
        self.btn_generate_timeline.setStyleSheet(
            "background-color: #16a34a; color: white; font-weight: bold; padding: 10px; font-size: 13px; border-radius: 6px;"
        )
        self.btn_generate_timeline.clicked.connect(lambda: self.start_generation(target="timeline"))

        self.btn_generate_file = QPushButton("💾 완성 파일 저장 (WAV/MP3)")
        self.btn_generate_file.setStyleSheet(
            "background-color: #2563eb; color: white; font-weight: bold; padding: 10px; font-size: 13px; border-radius: 6px;"
        )
        self.btn_generate_file.clicked.connect(lambda: self.start_generation(target="file"))

        self.btn_generate_folder_mp3 = QPushButton("📂 진도별 폴더 MP3 일괄 생성 (스케줄러용)")
        self.btn_generate_folder_mp3.setStyleSheet(
            "background-color: #7c3aed; color: white; font-weight: bold; padding: 10px; font-size: 13px; border-radius: 6px;"
        )
        self.btn_generate_folder_mp3.clicked.connect(lambda: self.start_generation(target="folder_mp3"))

        h_bottom.addWidget(self.btn_generate_timeline, 2)
        h_bottom.addWidget(self.btn_generate_file, 2)
        h_bottom.addWidget(self.btn_generate_folder_mp3, 2)
        root_layout.addLayout(h_bottom)

        self._update_lang_sample_label()

    # ------------------------------------------------------------------
    # State Getters & Dynamic Stage Checkboxes
    # ------------------------------------------------------------------
    def get_current_lang(self) -> str:
        for lk, rb in self.lang_radios.items():
            if rb.isChecked():
                return lk
        return "kr"

    def get_current_lang_order(self) -> str:
        return self.combo_lang_order.currentData() or "en_first"

    def get_checked_stages(self) -> List[str]:
        return [sid for sid, chk in self.stage_checks.items() if chk.isChecked()]

    def _rebuild_stage_checkboxes(self, checked_ids: Optional[List[str]] = None):
        while self.stage_grid_layout.count():
            item = self.stage_grid_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self.stage_checks.clear()

        if checked_ids is None:
            checked_set = {m.get("stage", "") for m in self.current_movements if m.get("enabled", True)}
        else:
            checked_set = set(checked_ids)

        cols = 3
        for idx, st in enumerate(self.current_stages):
            sid = st["id"]
            chk = QCheckBox(st.get("title", sid))
            chk.setStyleSheet("font-weight: bold; font-size: 12px;")
            chk.setChecked(sid in checked_set if checked_set else True)
            chk.toggled.connect(lambda checked, s_id=sid: self._on_stage_toggled(s_id, checked))
            self.stage_checks[sid] = chk
            self.stage_grid_layout.addWidget(chk, idx // cols, idx % cols)

        # Refresh stage filter combo in detail drawer
        prev_filter = self.combo_stage_filter.currentData() if hasattr(self, "combo_stage_filter") else "all"
        self.combo_stage_filter.blockSignals(True)
        self.combo_stage_filter.clear()
        self.combo_stage_filter.addItem("📋 전체 진도 단계 보기", "all")
        for st in self.current_stages:
            self.combo_stage_filter.addItem(f"📌 {st.get('title', st['id'])}", st["id"])
        f_idx = self.combo_stage_filter.findData(prev_filter)
        self.combo_stage_filter.setCurrentIndex(f_idx if f_idx >= 0 else 0)
        self.combo_stage_filter.blockSignals(False)

    def _on_stage_toggled(self, stage_id: str, checked: bool):
        if self._updating_ui:
            return
        for m in self.current_movements:
            if m.get("stage") == stage_id:
                m["enabled"] = checked
        self._set_preset_custom()
        self.refresh_table_display()
        self._autosave_state()

    def _set_preset_custom(self):
        idx = self.combo_preset.findData("custom")
        if idx >= 0 and self.combo_preset.currentIndex() != idx:
            self.combo_preset.blockSignals(True)
            self.combo_preset.setCurrentIndex(idx)
            self.combo_preset.blockSignals(False)
        self._sync_quick_template_buttons("")

    def _sync_quick_template_buttons(self, active_pkey: str):
        for pk, btn in getattr(self, "_quick_tpl_buttons", {}).items():
            btn.blockSignals(True)
            btn.setChecked(pk == active_pkey)
            btn.blockSignals(False)

    def _on_quick_template_clicked(self, pkey: str):
        idx = self.combo_preset.findData(pkey)
        if idx >= 0:
            if self.combo_preset.currentIndex() == idx:
                self._sync_quick_template_buttons(pkey)
            else:
                self.combo_preset.setCurrentIndex(idx)

    def _refresh_quick_add_moves(self):
        if not hasattr(self, "combo_quick_move"):
            return
        cat = self.combo_quick_cat.currentData() or "all"
        self.combo_quick_move.blockSignals(True)
        self.combo_quick_move.clear()
        for m in MASTER_JR_MOVEMENTS:
            if cat != "all" and _catalog_category_for_movement(m) != cat:
                continue
            cad_short = JR_CADENCE_LABELS.get(m.get("cadence_type", "beat_8x4"), "").split("(")[0].strip()
            lbl = f"{m.get('name_kr', m['id'])} [{cad_short}]" if cad_short else m.get("name_kr", m["id"])
            self.combo_quick_move.addItem(lbl, m["id"])
        self.combo_quick_move.blockSignals(False)

    def _clone_catalog_movement(self, src_mov: Dict[str, Any], target_stage: Optional[str] = None) -> Dict[str, Any]:
        mc = copy.deepcopy(src_mov)
        mc["enabled"] = True
        existing_ids = {m.get("id", "") for m in self.current_movements}
        base_id = mc.get("id") or "jr_item"
        if base_id in existing_ids:
            mc["id"] = f"{base_id}_{uuid.uuid4().hex[:4]}"
        valid_stage_ids = {s["id"] for s in self.current_stages}
        if target_stage and target_stage in valid_stage_ids:
            mc["stage"] = target_stage
        elif mc.get("stage") not in valid_stage_ids:
            cur_filter = self.combo_stage_filter.currentData() if hasattr(self, "combo_stage_filter") else "all"
            if cur_filter and cur_filter != "all" and cur_filter in valid_stage_ids:
                mc["stage"] = cur_filter
            elif self.current_stages:
                mc["stage"] = self.current_stages[min(2, len(self.current_stages) - 1)]["id"]
        return mc

    def quick_add_selected_movement(self):
        mid = self.combo_quick_move.currentData()
        if not mid:
            return
        m_dict = JumpRopeEngine.get_movement_dict()
        src = m_dict.get(mid)
        if not src:
            return
        self.save_table_changes_to_memory()
        cloned = self._clone_catalog_movement(src)
        self.current_movements.append(cloned)
        self._set_preset_custom()
        self.refresh_table_display()
        self._autosave_state()
        self.lbl_status.setText(f"➕ '{cloned.get('name_kr', '')}' 종목이 적용 목록에 추가되었습니다.")

    def open_catalog_multi_add(self):
        self.save_table_changes_to_memory()
        dlg = JumpRopeCatalogDialog(
            single_select=False,
            current_lang=self.get_current_lang(),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            chosen = dlg.get_selected_movements()
            if not chosen:
                return
            for src in chosen:
                self.current_movements.append(self._clone_catalog_movement(src))
            self._set_preset_custom()
            self.refresh_table_display()
            self._autosave_state()
            self.lbl_status.setText(f"📋 종목 도감에서 {len(chosen)}개 종목을 추가했습니다!")

    def swap_movement_at_index(self, mov_idx: int):
        if not (0 <= mov_idx < len(self.current_movements)):
            return
        self.save_table_changes_to_memory()
        dlg = JumpRopeCatalogDialog(
            single_select=True,
            current_lang=self.get_current_lang(),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            chosen = dlg.get_selected_movements()
            if not chosen:
                return
            orig_stage = self.current_movements[mov_idx].get("stage")
            swapped = self._clone_catalog_movement(chosen[0], target_stage=orig_stage)
            self.current_movements[mov_idx] = swapped
            self._set_preset_custom()
            self.refresh_table_display()
            self._autosave_state()
            self.lbl_status.setText(f"🔄 '{swapped.get('name_kr', '')}' 종목으로 바로 교체했습니다!")

    # ------------------------------------------------------------------
    # Preset & Language Handlers
    # ------------------------------------------------------------------
    def on_preset_changed(self):
        if self._updating_ui:
            return
        pkey = self.combo_preset.currentData()
        if not pkey or pkey == "custom" or pkey not in JR_PRESETS:
            return
        self._active_pattern_name = ""
        self._curriculum_source_name = ""
        self._updating_ui = True
        try:
            self._apply_preset_internal(pkey)
        finally:
            self._updating_ui = False
        self.refresh_table_display()
        self._autosave_state()

    def _apply_preset_internal(self, pkey: str):
        pdata = JR_PRESETS[pkey]
        if pdata.get("custom_stages"):
            self.current_stages = copy.deepcopy(pdata["custom_stages"])
        else:
            self.current_stages = copy.deepcopy(DEFAULT_JR_STAGES)
        self._preset_full_bgm_mode = bool(pdata.get("bgm_full_8beat_mode", False))

        m_dict = JumpRopeEngine.get_movement_dict()
        target_ids = list(pdata.get("movement_ids", []))
        target_set = set(target_ids)

        new_moves: List[Dict[str, Any]] = []
        for mid in target_ids:
            if mid in m_dict:
                m = copy.deepcopy(m_dict[mid])
                m["enabled"] = True
                new_moves.append(m)
        if not pdata.get("custom_stages"):
            for m in MASTER_JR_MOVEMENTS:
                if m["id"] not in target_set and not m["id"].startswith(("jr_tue_", "jr_g", "jr_lr")):
                    mc = copy.deepcopy(m)
                    mc["enabled"] = False
                    new_moves.append(mc)

        self.current_movements = new_moves
        self._rebuild_stage_checkboxes(pdata.get("stages", []))
        self.lbl_preset_desc.setText(pdata.get("description_kr", ""))
        if pkey == "jr_tuesday_grade_practice":
            self.lbl_curriculum_badge.setText(
                "📌 현재 구성: <급수줄넘기 연습> 화요일 실전 루틴 (1분30초 연습 × 5 · 1분 휴식 × 4)"
            )
        elif pkey == "jr_bgm_full_8beat":
            self.lbl_curriculum_badge.setText(
                "📌 현재 구성: BGM 풀곡 8박자 자동 생성 (곡 속도 자동 맞춤 · 끝까지 8박자)"
            )
        elif pkey.startswith("jr_grade_"):
            self.lbl_curriculum_badge.setText(
                f"📌 현재 구성: 개인 급수줄넘기 ({len(self.current_stages)}단계 · {len(target_ids)}종목) — 심사땐 위 [박자·심사]에서 유치부 50 / 초등부 100 선택 또는 [폴더별 MP3] 일괄 생성!"
            )
        elif pkey.startswith("jr_long_rope_"):
            self.lbl_curriculum_badge.setText(
                f"📌 현재 구성: 긴줄넘기·쌍줄넘기 ({len(self.current_stages)}단계 · {len(target_ids)}종목) — 들어가기·빠져나오기 구령 자동 포함!"
            )
        else:
            self.lbl_curriculum_badge.setText(
                "📌 현재 구성: 기본 음악줄넘기 진도 (0.줄잡기 ➔ 1.몸풀기 ➔ 2.기본기 ➔ 3.응용 ➔ 4.고난도 ➔ 5.마무리)"
            )

        self.chk_movement_bpm.setChecked(bool(pdata.get("use_movement_bpm", False)))

        if "signal_type" in pdata:
            s_idx = self.combo_signal.findData(pdata["signal_type"])
            if s_idx >= 0:
                self.combo_signal.setCurrentIndex(s_idx)
        else:
            s_idx = self.combo_signal.findData("next_voice")
            if s_idx >= 0:
                self.combo_signal.setCurrentIndex(s_idx)

        if "use_beat_guide" in pdata:
            self.chk_beat_guide.setChecked(bool(pdata["use_beat_guide"]))
        if "bgm_fill_to_end" in pdata:
            self.chk_bgm_fill_end.setChecked(bool(pdata["bgm_fill_to_end"]))

        bpm = int(pdata.get("default_bpm", 120))
        self.slider_tempo.setValue(bpm)
        self._sync_quick_bpm_buttons(bpm)
        self.update_cue_defaults()

        if "start_cue" in pdata:
            self.txt_start_cue.setText(pdata["start_cue"])
        if "end_cue" in pdata:
            self.txt_end_cue.setText(pdata["end_cue"])
        if hasattr(self, "spin_start_offset"):
            self.spin_start_offset.blockSignals(True)
            self.spin_start_offset.setValue(0.0 if self._preset_full_bgm_mode else 1.0)
            self.spin_start_offset.blockSignals(False)
        self._sync_quick_template_buttons(pkey)

    def on_language_changed(self):
        self._update_lang_sample_label()
        self.update_cue_defaults()
        self.refresh_table_display()
        self._autosave_state()

    def _on_lang_order_changed(self):
        self._update_lang_sample_label()
        self.refresh_table_display()
        self._autosave_state()

    def _on_coaching_mode_changed(self):
        self._update_lang_sample_label()
        self.refresh_table_display()
        self._autosave_state()

    def _update_lang_sample_label(self):
        lg = self.get_current_lang()
        mode = self.combo_coaching_mode.currentData() or "detailed"
        sample_mov = next((m for m in MASTER_JR_MOVEMENTS if m["id"] == "jr_basic_two_foot"), None)
        if sample_mov:
            _, sample_txt = JumpRopeEngine.get_movement_text(
                sample_mov, lg, mode, lang_order=self.get_current_lang_order()
            )
        else:
            sample_txt = LANGUAGE_LEVELS.get(lg, {}).get("sample", "")
        is_bilingual = lg in ("en_1", "en_2", "en_3")
        if hasattr(self, "combo_lang_order"):
            self.combo_lang_order.setEnabled(is_bilingual)
        self.lbl_lang_sample.setText(f"💬 구령 예시 (모아 뛰기): {sample_txt}")

    def update_cue_defaults(self):
        lg = self.get_current_lang()
        self.txt_start_cue.setText(get_default_jr_start_cue(lg))
        self.txt_end_cue.setText(get_default_jr_end_cue(lg))

    # ------------------------------------------------------------------
    # Tempo & Volume Controls
    # ------------------------------------------------------------------
    def _on_quick_bpm_clicked(self, bpm: int):
        self.slider_tempo.setValue(bpm)

    def _sync_quick_bpm_buttons(self, bpm: int):
        self.bpm_btn_group.setExclusive(False)
        for btn in (self.btn_bpm_95, self.btn_bpm_105, self.btn_bpm_120, self.btn_bpm_130, self.btn_bpm_140):
            btn.setChecked(False)
        self.bpm_btn_group.setExclusive(True)
        if bpm <= 101:
            self.btn_bpm_95.setChecked(True)
        elif bpm <= 114:
            self.btn_bpm_105.setChecked(True)
        elif bpm <= 126:
            self.btn_bpm_120.setChecked(True)
        elif bpm <= 140:
            self.btn_bpm_130.setChecked(True)
        else:
            self.btn_bpm_140.setChecked(True)

    def on_tempo_changed(self, val: int):
        desc = (
            "아주 느림/유치부"
            if val <= 101
            else (
                "입문/여유"
                if val <= 114
                else ("초고속/스피드" if val >= 141 else ("경쾌한 작품" if val >= 127 else "표준 리듬"))
            )
        )
        self.lbl_tempo.setText(f"{val} BPM ({desc})")
        self.lbl_bpm_now.setText(f"{val} BPM ({desc})")
        self._sync_quick_bpm_buttons(val)
        if not self._updating_ui and self.slider_tempo.isSliderDown():
            self._summary_timer.start()
        else:
            self._summary_timer.stop()
            self._update_summary_label()
        if not self._updating_ui and not self.slider_tempo.isSliderDown():
            self._autosave_state()

    def _on_vol_changed(self, _v: int):
        self.lbl_bgm_vol.setText(f"{self.slider_bgm.value()}%")
        self.lbl_voice_vol.setText(f"{self.slider_voice.value()}%")
        self.lbl_beat_vol.setText(f"{self.slider_beat.value()}%")
        if (
            not self._updating_ui
            and not self.slider_bgm.isSliderDown()
            and not self.slider_voice.isSliderDown()
            and not self.slider_beat.isSliderDown()
        ):
            self._autosave_state()

    def _on_toggle_detail(self, checked: bool):
        self.detail_panel.setVisible(checked)
        self.btn_toggle_detail.setText(
            "🔧 AI 맞춤 구성 · 볼륨·신호음·멘트 세부 튜닝 접기 ▲"
            if checked
            else "🔧 AI 맞춤 구성 · 볼륨·신호음·멘트 세부 튜닝 열기 ▼"
        )

    # ------------------------------------------------------------------
    # Curriculum File & Google Link Upload -> Stage Segmentation
    # ------------------------------------------------------------------
    def on_load_curriculum_file(self):
        fp, _ = QFileDialog.getOpenFileName(
            self,
            "음악줄넘기 지도표 / 수련계획표 파일 선택",
            "",
            "지도표 파일 (*.hwpx *.xlsx *.docx *.pdf *.csv *.txt *.md *.json);;모든 파일 (*)",
        )
        if fp:
            self.load_curriculum_file_path(fp)

    def load_curriculum_file_path(self, file_path: str):
        text = extract_curriculum_text(file_path)
        if not text or text.startswith("[파일 읽기 오류") or text.startswith("[오류"):
            QMessageBox.warning(self, "파일 읽기 실패", f"지도표 파일을 읽을 수 없습니다.\n{text}")
            return
        self._loaded_doc_text = text
        self._curriculum_source_name = os.path.basename(file_path)
        if not self.txt_ai_prompt.toPlainText().strip():
            self.txt_ai_prompt.setPlainText(f"[{self._curriculum_source_name}] 진도별 음악줄넘기 루틴")
        self._run_curriculum_parser(doc_text=text, prompt=self.txt_ai_prompt.toPlainText().strip(), refine_mode=False)

    def on_load_curriculum_gdrive(self):
        common = load_common_settings()
        default_url = common.get("gdrive_url", "")
        url, ok = QInputDialog.getText(
            self,
            "🔗 구글 드라이브 / 시트 / 문서 지도표 불러오기",
            "구글 문서(Docs), 스프레드시트(Sheets), 드라이브 파일 공유 링크를 붙여넣으세요:",
            QLineEdit.EchoMode.Normal,
            default_url,
        )
        if not ok or not url.strip():
            return
        self.lbl_status.setText("⏳ 구글 링크에서 지도표를 불러오는 중...")
        QApplication.processEvents()
        txt = fetch_text_from_url(url.strip())
        if not txt or txt.startswith("[링크 불러오기 오류"):
            QMessageBox.warning(self, "링크 불러오기 실패", txt or "내용을 가져올 수 없습니다.")
            return
        self._loaded_doc_text = txt
        self._curriculum_source_name = "구글 드라이브 지도표"
        if not self.txt_ai_prompt.toPlainText().strip():
            self.txt_ai_prompt.setPlainText("[구글 링크] 진도별 음악줄넘기 루틴")
        self._run_curriculum_parser(doc_text=txt, prompt=self.txt_ai_prompt.toPlainText().strip(), refine_mode=False)

    def _on_open_ai_settings(self):
        dlg = GlobalAISettingsDialog(self)
        if dlg.exec():
            self.lbl_status.setText("✅ AI 키 및 공통 설정이 반영되었습니다.")

    def _on_ai_generate(self):
        prompt = compose_hangul_jamo(self.txt_ai_prompt.toPlainText().strip())
        doc = self._loaded_doc_text
        if not prompt and not doc:
            QMessageBox.information(
                self,
                "입력 안내",
                "진도 요구사항을 입력하거나 상단 [📂 지도표 파일 넣기] 버튼을 눌러 주세요.",
            )
            self.txt_ai_prompt.setFocus()
            return
        self._run_curriculum_parser(doc_text=doc, prompt=prompt, refine_mode=False)

    def _on_ai_refine(self):
        self.save_table_changes_to_memory()
        active = [m for m in self.current_movements if m.get("enabled", True)]
        if not active:
            QMessageBox.information(self, "선택된 동작 없음", "최소 1개 이상의 동작을 체크해 주세요.")
            return
        env = load_gemini_env()
        if not (env.get("GEMINI_API_KEY") or "").strip():
            QMessageBox.information(
                self,
                "Gemini API 키 필요",
                "한글 수정본에 맞춰 영어 구령을 AI로 재작성하려면 상단 [⚙️ AI·수련자료 통합 설정]에서 Gemini API 키를 입력해 주세요.",
            )
            return
        prompt = compose_hangul_jamo(self.txt_ai_prompt.toPlainText().strip())
        self._run_curriculum_parser(doc_text="", prompt=prompt, refine_mode=True)

    def _run_curriculum_parser(self, doc_text: str, prompt: str, refine_mode: bool):
        self._set_ai_busy(True)
        self.lbl_status.setText(
            "🔄 수정한 한글에 맞춰 영어 구령을 다시 작성 중..."
            if refine_mode
            else "🧠 지도표를 분석해 진도별 단계로 세분화하는 중..."
        )
        self._ai_worker = JumpRopeCurriculumAIWorker(
            doc_text=doc_text,
            prompt=prompt,
            lang_mode=self.get_current_lang(),
            refine_mode=refine_mode,
            existing_stages=self.current_stages,
            existing_movements=[m for m in self.current_movements if m.get("enabled", True)],
            source_name=self._curriculum_source_name,
            parent=self,
        )
        self._ai_worker.finished_ok.connect(self._on_curriculum_parsed_ok)
        self._ai_worker.failed.connect(self._on_curriculum_parsed_fail)
        self._ai_worker.finished.connect(self._ai_worker.deleteLater)
        self._ai_worker.start()

    def _set_ai_busy(self, busy: bool):
        self.btn_load_curriculum.setEnabled(not busy)
        self.btn_ai_gen.setEnabled(not busy)
        self.btn_ai_refine.setEnabled(not busy)
        self.btn_ai_gen.setText("⏳ 분석 중..." if busy else "✨ AI 진도·루틴 생성")

    def _on_curriculum_parsed_ok(self, res: dict):
        self._set_ai_busy(False)
        stages = res.get("stages") or DEFAULT_JR_STAGES
        movements = res.get("movements") or []
        if not movements:
            self.lbl_status.setText("⚠️ 분석된 동작이 없어 기존 구성을 유지합니다.")
            return

        self._updating_ui = True
        try:
            self.current_stages = copy.deepcopy(stages)
            self.current_movements = copy.deepcopy(movements)
            enabled_stage_ids = [s["id"] for s in self.current_stages]
            self._rebuild_stage_checkboxes(enabled_stage_ids)
            self._set_preset_custom()
            if res.get("start_cue"):
                self.txt_start_cue.setText(res["start_cue"])
            if res.get("end_cue"):
                self.txt_end_cue.setText(res["end_cue"])

            title = res.get("curriculum_title") or self._curriculum_source_name or "진도별 맞춤 루틴"
            mode_tag = "자동 규칙 분석" if res.get("used_offline") else "AI 진도 세분화"
            self.lbl_curriculum_badge.setText(
                f"📌 [{mode_tag}] {title} — {len(self.current_stages)}개 진도 단계 · {len(self.current_movements)}개 동작"
            )
            self.lbl_preset_desc.setText(f"불러온 진도표: {title}")
        finally:
            self._updating_ui = False

        self.refresh_table_display()
        self._autosave_state()
        self.lbl_status.setText(
            f"✅ {len(self.current_stages)}개 진도 단계, {len(self.current_movements)}개 동작으로 세분화 완료!"
        )

    def _on_curriculum_parsed_fail(self, err: str):
        self._set_ai_busy(False)
        self.lbl_status.setText(f"⚠️ 진도 분석 오류: {err}")
        QMessageBox.warning(self, "진도 분석 오류", f"지도표 분석 중 오류가 발생했습니다:\n{err}")

    def receive_external_request(self, prompt: str = "", doc_text: str = ""):
        """Called by MainWindow tab 1 routing when jump_rope requirements/docs are sent."""
        clean_p = (prompt or "").strip()
        clean_d = (doc_text or "").strip()
        if clean_p:
            self.txt_ai_prompt.setPlainText(clean_p)
        if clean_d:
            self._loaded_doc_text = clean_d
            self._curriculum_source_name = "1번 탭 전달 수련자료"
        if clean_p or clean_d:
            self._run_curriculum_parser(doc_text=clean_d, prompt=clean_p, refine_mode=False)

    # ------------------------------------------------------------------
    # Table Rendering & Editing
    # ------------------------------------------------------------------
    def _visible_movement_indices(self) -> List[int]:
        f_stage = self.combo_stage_filter.currentData() if hasattr(self, "combo_stage_filter") else "all"
        only_en = bool(getattr(self, "chk_only_enabled", None) and self.chk_only_enabled.isChecked())
        out: List[int] = []
        for i, m in enumerate(self.current_movements):
            if only_en and not m.get("enabled", True):
                continue
            if f_stage and f_stage != "all" and m.get("stage") != f_stage:
                continue
            out.append(i)
        return out

    def _on_table_cell_double_clicked(self, row: int, col: int):
        if col != 2:
            return
        chk = self.table_moves.item(row, 0)
        if not chk:
            return
        mov_idx = chk.data(Qt.ItemDataRole.UserRole)
        if mov_idx is not None:
            self.swap_movement_at_index(mov_idx)

    def refresh_table_display(self):
        self._updating_ui = True
        self.table_moves.setUpdatesEnabled(False)
        try:
            self.table_moves.blockSignals(True)
            self.table_moves.setRowCount(0)

            lang = self.get_current_lang()
            mode = self.combo_coaching_mode.currentData() or "detailed"
            stage_title_map = {s["id"]: s.get("title", s["id"]) for s in self.current_stages}
            visible_indices = self._visible_movement_indices()
            enabled_total = sum(1 for m in self.current_movements if m.get("enabled", True))
            if hasattr(self, "lbl_active_count"):
                self.lbl_active_count.setText(f"적용 {enabled_total}종목")

            for row_idx, mov_idx in enumerate(visible_indices):
                mov = self.current_movements[mov_idx]
                self.table_moves.insertRow(row_idx)

                chk_item = QTableWidgetItem()
                chk_item.setFlags(
                    Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                )
                chk_item.setCheckState(Qt.CheckState.Checked if mov.get("enabled", True) else Qt.CheckState.Unchecked)
                chk_item.setData(Qt.ItemDataRole.UserRole, mov_idx)
                self.table_moves.setItem(row_idx, 0, chk_item)

                st_title = stage_title_map.get(mov.get("stage", ""), mov.get("stage", ""))
                st_item = QTableWidgetItem(f"{row_idx + 1}. {st_title}")
                st_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                self.table_moves.setItem(row_idx, 1, st_item)

                name_txt, cue_txt = JumpRopeEngine.get_movement_text(
                    mov, lang, mode, lang_order=self.get_current_lang_order()
                )
                name_item = QTableWidgetItem(name_txt)
                name_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                name_item.setToolTip("더블클릭하거나 오른쪽 [🔄] 버튼으로 다른 줄넘기 종목으로 바로 교체합니다.")
                nf = name_item.font()
                nf.setBold(True)
                name_item.setFont(nf)
                self.table_moves.setItem(row_idx, 2, name_item)
                self.table_moves.setItem(row_idx, 3, QTableWidgetItem(cue_txt))

                cad_combo = QComboBox()
                for ck, clbl in JR_CADENCE_LABELS.items():
                    cad_combo.addItem(clbl, ck)
                c_idx = cad_combo.findData(mov.get("cadence_type", "beat_8x4"))
                cad_combo.setCurrentIndex(c_idx if c_idx >= 0 else 0)
                cad_combo.currentIndexChanged.connect(
                    lambda _, m_i=mov_idx, cb=cad_combo: self._on_row_cadence_changed(m_i, cb)
                )
                self.table_moves.setCellWidget(row_idx, 4, cad_combo)

                act_widget = QWidget()
                act_layout = QHBoxLayout(act_widget)
                act_layout.setContentsMargins(2, 0, 2, 0)
                act_layout.setSpacing(2)

                btn_up_r = QPushButton("▲")
                btn_up_r.setFixedWidth(22)
                btn_up_r.setToolTip("순서 한 칸 위로")
                btn_up_r.clicked.connect(lambda _, r=row_idx: self.move_row_up(r))

                btn_dn_r = QPushButton("▼")
                btn_dn_r.setFixedWidth(22)
                btn_dn_r.setToolTip("순서 한 칸 아래로")
                btn_dn_r.clicked.connect(lambda _, r=row_idx: self.move_row_down(r))

                btn_swap = QPushButton("🔄")
                btn_swap.setFixedWidth(26)
                btn_swap.setToolTip("종목 도감에서 다른 종목으로 바로 교체")
                btn_swap.setStyleSheet(
                    "padding: 2px 3px; border-radius: 4px; background-color: #ecfdf5; "
                    "color: #047857; border: 1px solid #6ee7b7; font-weight: bold;"
                )
                btn_swap.clicked.connect(lambda _, m_i=mov_idx: self.swap_movement_at_index(m_i))

                btn_play = QPushButton("▶")
                btn_play.setFixedWidth(24)
                btn_play.setToolTip("이 동작만 미리듣기")
                btn_play.setStyleSheet(
                    "padding: 2px 3px; border-radius: 4px; background-color: #eff6ff; "
                    "color: #1d4ed8; border: 1px solid #93c5fd; font-weight: bold;"
                )
                btn_play.clicked.connect(lambda _, m_i=mov_idx: self.preview_single_movement(m_i))

                btn_edit = QPushButton("✏️")
                btn_edit.setFixedWidth(26)
                btn_edit.setToolTip("이 동작의 한글·영어 멘트 상세 미세조정")
                btn_edit.setStyleSheet(
                    "padding: 2px 3px; border-radius: 4px; background-color: #334155; color: #f8fafc; border: 1px solid #64748b;"
                    if _is_dark_theme()
                    else "padding: 2px 3px; border-radius: 4px; background-color: #f1f5f9; color: #0f172a; border: 1px solid #cbd5e1;"
                )
                btn_edit.clicked.connect(lambda _, m_i=mov_idx: self.edit_movement_at_index(m_i))

                act_layout.addWidget(btn_up_r)
                act_layout.addWidget(btn_dn_r)
                act_layout.addWidget(btn_swap)
                act_layout.addWidget(btn_play)
                act_layout.addWidget(btn_edit)
                self.table_moves.setCellWidget(row_idx, 5, act_widget)

            self.table_moves.blockSignals(False)
        finally:
            self.table_moves.setUpdatesEnabled(True)
            self._updating_ui = False
        self._update_summary_label()

    def _on_table_item_changed(self, item: QTableWidgetItem):
        if self._updating_ui:
            return
        self.save_table_changes_to_memory()
        self._set_preset_custom()
        if item.column() == 0 and getattr(self, "chk_only_enabled", None) and self.chk_only_enabled.isChecked():
            self.refresh_table_display()
        else:
            self._update_summary_label()
        self._autosave_state()

    def _on_row_cadence_changed(self, mov_idx: int, combo: QComboBox):
        if self._updating_ui or not (0 <= mov_idx < len(self.current_movements)):
            return
        self.current_movements[mov_idx]["cadence_type"] = combo.currentData()
        self._set_preset_custom()
        self._update_summary_label()
        self._autosave_state()

    def save_table_changes_to_memory(self):
        lang = self.get_current_lang()
        mode = self.combo_coaching_mode.currentData() or "detailed"
        for row in range(self.table_moves.rowCount()):
            chk_item = self.table_moves.item(row, 0)
            if not chk_item:
                continue
            mov_idx = chk_item.data(Qt.ItemDataRole.UserRole)
            if mov_idx is None or not (0 <= mov_idx < len(self.current_movements)):
                continue
            mov = self.current_movements[mov_idx]
            mov["enabled"] = chk_item.checkState() == Qt.CheckState.Checked
            cue_item = self.table_moves.item(row, 3)
            if cue_item:
                key_prefix = "instruction" if mode == "detailed" else "short_cue"
                mov[f"{key_prefix}_{lang}"] = cue_item.text().strip()

    def edit_movement_at_index(self, mov_idx: int):
        if not (0 <= mov_idx < len(self.current_movements)):
            return
        self.save_table_changes_to_memory()
        dlg = JumpRopeMoveEditDialog(
            self.current_movements[mov_idx],
            stages=self.current_stages,
            current_lang=self.get_current_lang(),
            parent=self,
        )
        if dlg.exec():
            self.current_movements[mov_idx] = dlg.get_updated_movement()
            self._set_preset_custom()
            self.refresh_table_display()
            self._autosave_state()

    def add_custom_movement(self):
        self.save_table_changes_to_memory()
        name, ok = QInputDialog.getText(self, "동작 추가", "추가할 줄넘기 동작 이름을 입력하세요:")
        if not ok or not name.strip():
            return
        n = compose_hangul_jamo(name.strip())
        cur_filter = self.combo_stage_filter.currentData()
        stage_id = (
            cur_filter
            if (cur_filter and cur_filter != "all")
            else (self.current_stages[0]["id"] if self.current_stages else "stage_2_basics")
        )
        new_mov = {
            "id": f"jr_custom_{uuid.uuid4().hex[:6]}",
            "stage": stage_id,
            "name_kr": n,
            "name_en": n,
            "instruction_kr": f"{n} 동작을 박자에 맞춰 진행합니다!",
            "instruction_en_1": f"{n}! Ready, jump!",
            "instruction_en_2": f"{n} 시작해요! Ready, jump on the beat!",
            "instruction_en_3": f"{n}! Follow the beat cleanly!",
            "instruction_en_only_1": f"{n}! Jump!",
            "instruction_en_only_2": f"{n}! Ready, jump!",
            "instruction_en_4": f"{n}! Keep steady rhythm on the beat!",
            "instruction_en_5": f"{n}! Clean posture and rhythm!",
            "instruction_en_6": f"{n}! Lock into the rhythm!",
            "short_cue_kr": f"{n}!",
            "short_cue_en_1": f"{n}! Go!",
            "short_cue_en_2": f"{n}! Ready, go!",
            "short_cue_en_3": f"{n}! Follow the beat!",
            "short_cue_en_only_1": f"{n}!",
            "short_cue_en_only_2": f"{n}! Go!",
            "short_cue_en_4": f"{n}, go!",
            "short_cue_en_5": f"{n}, go!",
            "short_cue_en_6": f"{n}, begin!",
            "cadence_type": "beat_8x4",
            "default_bpm": self.slider_tempo.value(),
            "needs_recovery": False,
            "wait_after_sec": 0.0,
            "keywords": [],
            "enabled": True,
        }
        self.current_movements.append(new_mov)
        self._set_preset_custom()
        self.refresh_table_display()
        self._autosave_state()

    def _selected_movement_index(self) -> Optional[int]:
        row = self.table_moves.currentRow()
        if row < 0:
            return None
        chk = self.table_moves.item(row, 0)
        return chk.data(Qt.ItemDataRole.UserRole) if chk else None

    def delete_selected_movement(self):
        idx = self._selected_movement_index()
        if idx is None or not (0 <= idx < len(self.current_movements)):
            return
        self.save_table_changes_to_memory()
        self.current_movements.pop(idx)
        self._set_preset_custom()
        self.refresh_table_display()
        self._autosave_state()

    def move_row_up(self, row: int):
        if row <= 0 or row >= self.table_moves.rowCount():
            return
        idx_a = self.table_moves.item(row - 1, 0).data(Qt.ItemDataRole.UserRole)
        idx_b = self.table_moves.item(row, 0).data(Qt.ItemDataRole.UserRole)
        self.save_table_changes_to_memory()
        self.current_movements[idx_a], self.current_movements[idx_b] = (
            self.current_movements[idx_b],
            self.current_movements[idx_a],
        )
        self._set_preset_custom()
        self.refresh_table_display()
        self.table_moves.selectRow(row - 1)
        self._autosave_state()

    def move_row_down(self, row: int):
        if row < 0 or row >= self.table_moves.rowCount() - 1:
            return
        idx_a = self.table_moves.item(row, 0).data(Qt.ItemDataRole.UserRole)
        idx_b = self.table_moves.item(row + 1, 0).data(Qt.ItemDataRole.UserRole)
        self.save_table_changes_to_memory()
        self.current_movements[idx_a], self.current_movements[idx_b] = (
            self.current_movements[idx_b],
            self.current_movements[idx_a],
        )
        self._set_preset_custom()
        self.refresh_table_display()
        self.table_moves.selectRow(row + 1)
        self._autosave_state()

    def move_item_up(self):
        self.move_row_up(self.table_moves.currentRow())

    def move_item_down(self):
        self.move_row_down(self.table_moves.currentRow())

    def toggle_all_checks(self, checked: bool):
        self._updating_ui = True
        try:
            self.table_moves.blockSignals(True)
            for row in range(self.table_moves.rowCount()):
                item = self.table_moves.item(row, 0)
                if item:
                    item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                    idx = item.data(Qt.ItemDataRole.UserRole)
                    if idx is not None and 0 <= idx < len(self.current_movements):
                        self.current_movements[idx]["enabled"] = checked
            self.table_moves.blockSignals(False)
        finally:
            self._updating_ui = False
        self._update_summary_label()
        self._autosave_state()

    def _autosave_and_refresh_summary(self):
        self._update_summary_label()
        self._autosave_state()

    def _update_summary_label(self):
        enabled = [m for m in self.current_movements if m.get("enabled", True)]
        bpm = max(70, min(180, self.slider_tempo.value()))
        est_sec = 0.0
        if enabled or self._preset_full_bgm_mode:
            sched = JumpRopeEngine.build_timeline_events({
                "language": self.get_current_lang(),
                "lang_order": self.get_current_lang_order(),
                "coaching_mode": self.combo_coaching_mode.currentData() or "detailed",
                "tempo_bpm": bpm,
                "use_movement_bpm": self.chk_movement_bpm.isChecked(),
                "count_style": self.combo_count_style.currentData() or "groovy_phrase",
                "beat_override": self.combo_beat_override.currentData() or "",
                "use_pre_cue": self.chk_pre_cue.isChecked(),
                "recovery_mode": self.combo_recovery.currentData() or "guide",
                "signal_type": self.combo_signal.currentData() or "next_voice",
                "include_start_end": not self._preset_full_bgm_mode,
                "bgm_full_8beat_mode": self._preset_full_bgm_mode,
                "bgm_fill_to_end": self.chk_bgm_fill_end.isChecked() and bool(self.bgm_paths),
                "bgm_total_duration_sec": self._bgm_total_duration_sec,
                "bgm_first_beat_sec": self._bgm_first_beat_sec,
                "start_offset_sec": self.spin_start_offset.value() if hasattr(self, "spin_start_offset") else 1.0,
                "intro_cue_mode": (self.combo_intro_cue.currentData() or "ready") if hasattr(self, "combo_intro_cue") else "ready",
                "start_cue": compose_hangul_jamo(self.txt_start_cue.text().strip()),
                "end_cue": compose_hangul_jamo(self.txt_end_cue.text().strip()),
                "stages": self.current_stages,
                "movements": enabled,
            })
            est_sec = float(sched.get("total_duration_sec", 0.0) or 0.0)

        mm, ss = divmod(int(round(est_sec)), 60)
        bgm_txt = f"BGM {len(self.bgm_paths)}곡" if self.bgm_paths else "BGM 없음"
        self.lbl_summary.setText(
            f"선택 동작 {len(enabled)}개 | {bpm} BPM | 예상 약 {mm}분 {ss}초 | {bgm_txt}"
        )

    # ------------------------------------------------------------------
    # BGM & BPM Detection
    # ------------------------------------------------------------------
    def choose_bgm(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "배경음악(BGM) 선택 (여러 곡 가능)", "", "Audio Files (*.mp3 *.wav *.ogg *.m4a)"
        )
        if files:
            self._add_bgm_files(files)

    def _add_bgm_files(self, files: List[str]):
        added_first = None
        for fp in files:
            if fp not in self.bgm_paths:
                self.bgm_paths.append(fp)
                if added_first is None:
                    added_first = fp
        self._bgm_total_duration_sec = round(
            sum(JumpRopeEngine._probe_audio_duration_sec(p) for p in self.bgm_paths if os.path.exists(p)),
            2,
        )
        self._update_bgm_label()
        self._autosave_state()
        if added_first:
            self._bpm_worker = BGMDetectBPMThread(added_first, parent=self)
            self._bpm_worker.detected.connect(self._on_bgm_bpm_detected)
            self._bpm_worker.finished.connect(self._bpm_worker.deleteLater)
            self._bpm_worker.start()

    def _on_bgm_bpm_detected(self, info: dict):
        if not isinstance(info, dict):
            return
        bpm_val = info.get("bpm")
        first_beat = float(info.get("first_beat_sec", 0.0) or 0.0)
        dur_val = float(info.get("duration_sec", 0.0) or 0.0)
        self._bgm_first_beat_sec = first_beat
        if (
            self._preset_full_bgm_mode
            and hasattr(self, "spin_start_offset")
            and self.spin_start_offset.value() < 0.05
            and first_beat > 0.0
        ):
            self.spin_start_offset.blockSignals(True)
            self.spin_start_offset.setValue(round(first_beat, 2))
            self.spin_start_offset.blockSignals(False)
        if dur_val > 0.0 and self._bgm_total_duration_sec <= 0.0:
            self._bgm_total_duration_sec = round(dur_val, 2)
        if bpm_val is not None:
            self._detected_bgm_bpm = max(70, min(180, int(bpm_val)))
            self.btn_apply_bgm_bpm.setText(f"⚡ 음악 {self._detected_bgm_bpm} BPM 맞추기")
            self.btn_apply_bgm_bpm.setVisible(True)
            self.slider_tempo.setValue(self._detected_bgm_bpm)
            mm, ss = divmod(int(round(self._bgm_total_duration_sec)), 60)
            self.lbl_status.setText(
                f"🎵 배경음악 {self._detected_bgm_bpm} BPM 자동 맞춤 · 곡 길이 {mm}분 {ss}초 (끝까지 8박자 준비됨)"
            )
            self._update_summary_label()
            self._autosave_state()

    def _on_apply_detected_bpm(self):
        if self._detected_bgm_bpm:
            self.slider_tempo.setValue(max(70, min(180, self._detected_bgm_bpm)))
            self._autosave_state()

    def _update_bgm_label(self):
        if not self.bgm_paths:
            self.lbl_bgm.setText("배경음악: 미지정 (리듬 비트·구령만 출력)")
            self.btn_apply_bgm_bpm.setVisible(False)
            self._detected_bgm_bpm = None
            self._bgm_first_beat_sec = 0.0
            self._bgm_total_duration_sec = 0.0
        else:
            names = ", ".join(os.path.basename(f) for f in self.bgm_paths[:2])
            if len(self.bgm_paths) > 2:
                names += f" 외 {len(self.bgm_paths) - 2}곡"
            dur_note = ""
            if self._bgm_total_duration_sec > 0:
                mm, ss = divmod(int(round(self._bgm_total_duration_sec)), 60)
                dur_note = f" ({mm}:{ss:02d})"
            self.lbl_bgm.setText(f"🎶 BGM {len(self.bgm_paths)}곡{dur_note}: {names}")
        self._update_summary_label()

    def clear_bgm(self):
        self.bgm_paths = []
        self._update_bgm_label()
        self._autosave_state()

    # ------------------------------------------------------------------
    # Save / Load / Reset Routines
    # ------------------------------------------------------------------
    def _build_current_state_payload(self, pattern_name: str = "") -> Dict[str, Any]:
        return {
            "pattern_name": pattern_name or self._active_pattern_name or "",
            "curriculum_source_name": self._curriculum_source_name,
            "language": self.get_current_lang(),
            "lang_order": self.get_current_lang_order(),
            "coaching_mode": self.combo_coaching_mode.currentData() or "detailed",
            "tempo_bpm": self.slider_tempo.value(),
            "use_movement_bpm": self.chk_movement_bpm.isChecked(),
            "count_style": self.combo_count_style.currentData() or "groovy_phrase",
            "beat_override": self.combo_beat_override.currentData() or "",
            "use_pre_cue": self.chk_pre_cue.isChecked(),
            "use_beat_guide": self.chk_beat_guide.isChecked(),
            "recovery_mode": self.combo_recovery.currentData() or "guide",
            "signal_type": self.combo_signal.currentData() or "next_voice",
            "voice_speaker": self.combo_speaker.currentText(),
            "bgm_paths": list(self.bgm_paths),
            "bgm_vol_pct": self.slider_bgm.value(),
            "voice_vol_pct": self.slider_voice.value(),
            "beat_vol_pct": self.slider_beat.value(),
            "auto_ducking": self.chk_ducking.isChecked(),
            "bgm_fill_to_end": self.chk_bgm_fill_end.isChecked(),
            "bgm_full_8beat_mode": self._preset_full_bgm_mode,
            "bgm_on_split_mp3": self.chk_bgm_split_mp3.isChecked(),
            "start_offset_sec": self.spin_start_offset.value() if hasattr(self, "spin_start_offset") else 1.0,
            "intro_cue_mode": (self.combo_intro_cue.currentData() or "ready") if hasattr(self, "combo_intro_cue") else "ready",
            "start_cue": self.txt_start_cue.text().strip(),
            "end_cue": self.txt_end_cue.text().strip(),
            "stages": copy.deepcopy(self.current_stages),
            "movements": copy.deepcopy(self.current_movements),
        }

    def _autosave_state(self):
        if self._updating_ui or getattr(self, "_initializing", False):
            return
        try:
            self.pattern_manager.save_autosave(self._build_current_state_payload())
        except Exception:
            pass

    def save_state(self):
        """Public hook called by MainWindow.auto_save_state()."""
        if not getattr(self, "_initializing", False):
            self.save_table_changes_to_memory()
            self._autosave_state()

    def refresh_patterns_combo(self, select_path: str = ""):
        self.combo_patterns.blockSignals(True)
        self.combo_patterns.clear()
        self.combo_patterns.addItem("-- 저장된 줄넘기 루틴 --", "")
        for p in self.pattern_manager.list_patterns():
            lg_short = LANGUAGE_LEVELS.get(p["language"], {}).get("short", p["language"])
            self.combo_patterns.addItem(f"🪢 {p['name']} ({lg_short}, {p['move_count']}동작)", p["file_path"])
        if select_path:
            idx = self.combo_patterns.findData(select_path)
            if idx >= 0:
                self.combo_patterns.setCurrentIndex(idx)
        self.combo_patterns.blockSignals(False)

    def _on_save_pattern(self):
        self.save_table_changes_to_memory()
        default_title = self._active_pattern_name or self._curriculum_source_name or "음악줄넘기 루틴"
        name, ok = QInputDialog.getText(
            self,
            "💾 줄넘기 루틴 저장",
            "저장할 루틴 이름을 입력하세요 (반별·급수별 여러 개 저장 가능):",
            QLineEdit.EchoMode.Normal,
            default_title,
        )
        if not ok or not name.strip():
            return
        clean_name = compose_hangul_jamo(name.strip())
        self._active_pattern_name = clean_name
        saved_path = self.pattern_manager.save_pattern(clean_name, self._build_current_state_payload(clean_name))
        self.refresh_patterns_combo(select_path=saved_path)
        self._autosave_state()
        self.lbl_status.setText(f"✅ '{clean_name}' 루틴이 저장되었습니다.")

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
            self.lbl_status.setText(f"📂 '{data.get('pattern_name', '')}' 루틴을 불러왔습니다.")
        except Exception as exc:
            QMessageBox.warning(self, "불러오기 오류", f"루틴을 불러올 수 없습니다:\n{exc}")

    def _on_delete_pattern(self):
        fp = self.combo_patterns.currentData()
        if not fp:
            QMessageBox.information(self, "알림", "삭제할 저장 루틴을 먼저 선택해 주세요.")
            return
        if QMessageBox.question(
            self, "루틴 삭제", f"선택한 루틴('{self.combo_patterns.currentText()}')을 삭제하시겠습니까?"
        ) == QMessageBox.StandardButton.Yes:
            self.pattern_manager.delete_pattern(fp)
            self._active_pattern_name = ""
            self.refresh_patterns_combo()
            self._autosave_state()
            self.lbl_status.setText("🗑️ 선택한 루틴이 삭제되었습니다.")

    def _on_reset_to_default(self):
        if QMessageBox.question(
            self, "기본 초기화", "자동 저장된 수정을 비우고 표준 음악줄넘기 풀코스로 되돌릴까요?"
        ) != QMessageBox.StandardButton.Yes:
            return
        self.pattern_manager.clear_autosave()
        self._active_pattern_name = ""
        self._curriculum_source_name = ""
        self._loaded_doc_text = ""
        self._updating_ui = True
        try:
            self.combo_preset.blockSignals(True)
            self.combo_preset.setCurrentIndex(0)
            self.combo_preset.blockSignals(False)
            self.combo_count_style.blockSignals(True)
            self.combo_count_style.setCurrentIndex(0)
            self.combo_count_style.blockSignals(False)
            self.combo_beat_override.blockSignals(True)
            self.combo_beat_override.setCurrentIndex(0)
            self.combo_beat_override.blockSignals(False)
            self._apply_preset_internal("jr_full_standard")
        finally:
            self._updating_ui = False
        self.refresh_table_display()
        self.refresh_patterns_combo()
        self.lbl_status.setText("🔄 기본 표준 음악줄넘기 루틴으로 초기화되었습니다.")

    def _apply_loaded_pattern_dict(self, data: Dict[str, Any], is_autosave: bool = False):
        self._updating_ui = True
        try:
            if data.get("stages"):
                self.current_stages = copy.deepcopy(data["stages"])
            else:
                self.current_stages = copy.deepcopy(DEFAULT_JR_STAGES)
            if data.get("movements"):
                self.current_movements = copy.deepcopy(data["movements"])

            enabled_stages = [
                s["id"]
                for s in self.current_stages
                if any(m.get("stage") == s["id"] and m.get("enabled", True) for m in self.current_movements)
            ]
            self._rebuild_stage_checkboxes(enabled_stages or [s["id"] for s in self.current_stages])
            self._set_preset_custom()

            lg = normalize_lang_code(data.get("language", "en_2"))
            if lg in self.lang_radios:
                self.lang_radios[lg].setChecked(True)
            lo_idx = self.combo_lang_order.findData(data.get("lang_order", "en_first"))
            if lo_idx >= 0:
                self.combo_lang_order.setCurrentIndex(lo_idx)
            cm_idx = self.combo_coaching_mode.findData(data.get("coaching_mode", "detailed"))
            if cm_idx >= 0:
                self.combo_coaching_mode.setCurrentIndex(cm_idx)
            self._update_lang_sample_label()

            bpm = int(data.get("tempo_bpm", 120) or 120)
            self.slider_tempo.setValue(max(70, min(180, bpm)))
            self._sync_quick_bpm_buttons(self.slider_tempo.value())
            cs_idx = self.combo_count_style.findData(data.get("count_style", "groovy_phrase"))
            if cs_idx >= 0:
                self.combo_count_style.setCurrentIndex(cs_idx)
            bo_idx = self.combo_beat_override.findData(data.get("beat_override", ""))
            if bo_idx >= 0:
                self.combo_beat_override.setCurrentIndex(bo_idx)
            self.chk_pre_cue.setChecked(bool(data.get("use_pre_cue", True)))
            self.chk_beat_guide.setChecked(bool(data.get("use_beat_guide", True)))
            self.chk_movement_bpm.setChecked(bool(data.get("use_movement_bpm", False)))

            rec_idx = self.combo_recovery.findData(data.get("recovery_mode", "guide"))
            if rec_idx >= 0:
                self.combo_recovery.setCurrentIndex(rec_idx)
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
                self._bgm_total_duration_sec = round(
                    sum(JumpRopeEngine._probe_audio_duration_sec(p) for p in self.bgm_paths if os.path.exists(p)),
                    2,
                )
                self._update_bgm_label()
            if "bgm_vol_pct" in data:
                self.slider_bgm.setValue(int(data["bgm_vol_pct"]))
            if "voice_vol_pct" in data:
                self.slider_voice.setValue(int(data["voice_vol_pct"]))
            if "beat_vol_pct" in data:
                self.slider_beat.setValue(int(data["beat_vol_pct"]))
            if "auto_ducking" in data:
                self.chk_ducking.setChecked(bool(data["auto_ducking"]))
            if "bgm_fill_to_end" in data:
                self.chk_bgm_fill_end.setChecked(bool(data["bgm_fill_to_end"]))
            self._preset_full_bgm_mode = bool(data.get("bgm_full_8beat_mode", False))
            if "bgm_on_split_mp3" in data:
                self.chk_bgm_split_mp3.setChecked(bool(data["bgm_on_split_mp3"]))
            if "start_offset_sec" in data and hasattr(self, "spin_start_offset"):
                self.spin_start_offset.blockSignals(True)
                self.spin_start_offset.setValue(max(0.0, float(data["start_offset_sec"])))
                self.spin_start_offset.blockSignals(False)
            if "intro_cue_mode" in data and hasattr(self, "combo_intro_cue"):
                ic_idx = self.combo_intro_cue.findData(data["intro_cue_mode"])
                if ic_idx >= 0:
                    self.combo_intro_cue.setCurrentIndex(ic_idx)
            if "start_cue" in data:
                self.txt_start_cue.setText(data["start_cue"])
            if "end_cue" in data:
                self.txt_end_cue.setText(data["end_cue"])

            self._active_pattern_name = (data.get("pattern_name") or "").strip()
            self._curriculum_source_name = (data.get("curriculum_source_name") or "").strip()
            if self._curriculum_source_name:
                self.lbl_curriculum_badge.setText(
                    f"📌 [{self._curriculum_source_name}] {len(self.current_stages)}개 진도 단계 · {len(self.current_movements)}개 동작"
                )
            self.lbl_preset_desc.setText(
                f"{'자동 복원됨' if is_autosave else '불러온 루틴'}: {self._active_pattern_name or '사용자 정의'}"
            )
        finally:
            self._updating_ui = False
        self.refresh_table_display()

    def save_custom_template(self):
        self.save_table_changes_to_memory()
        save_path, _ = QFileDialog.getSaveFileName(
            self, "음악줄넘기 루틴 저장", "음악줄넘기_진도루틴.json", "JSON Files (*.json)"
        )
        if not save_path:
            return
        if not save_path.endswith(".json"):
            save_path += ".json"
        payload = self._build_current_state_payload(os.path.splitext(os.path.basename(save_path))[0])
        with open(save_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        QMessageBox.information(self, "저장 완료", f"루틴이 저장되었습니다:\n{os.path.basename(save_path)}")

    def load_custom_template(self):
        fp, _ = QFileDialog.getOpenFileName(self, "음악줄넘기 루틴 불러오기", "", "JSON Files (*.json)")
        if not fp or not os.path.exists(fp):
            return
        try:
            with open(fp, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not data.get("movements"):
                QMessageBox.warning(self, "형식 오류", "동작(movements) 데이터가 없습니다.")
                return
            self._apply_loaded_pattern_dict(data)
            self._autosave_state()
        except Exception as exc:
            QMessageBox.critical(self, "불러오기 오류", f"파일을 읽을 수 없습니다:\n{exc}")

    # ------------------------------------------------------------------
    # Preview & Export Generation
    # ------------------------------------------------------------------
    def _build_synth_params(self, movements: List[Dict[str, Any]], export_mode: str, include_start_end: bool = True) -> Dict[str, Any]:
        return {
            "routine_name": self._active_pattern_name or self._curriculum_source_name or "음악줄넘기",
            "language": self.get_current_lang(),
            "lang_order": self.get_current_lang_order(),
            "coaching_mode": self.combo_coaching_mode.currentData() or "detailed",
            "tempo_bpm": self.slider_tempo.value(),
            "use_movement_bpm": self.chk_movement_bpm.isChecked(),
            "count_style": self.combo_count_style.currentData() or "groovy_phrase",
            "beat_override": self.combo_beat_override.currentData() or "",
            "use_pre_cue": self.chk_pre_cue.isChecked(),
            "use_beat_guide": self.chk_beat_guide.isChecked(),
            "recovery_mode": self.combo_recovery.currentData() or "guide",
            "signal_type": self.combo_signal.currentData() or "next_voice",
            "voice_speaker": self.combo_speaker.currentText(),
            "bgm_vol_pct": self.slider_bgm.value(),
            "voice_vol_pct": self.slider_voice.value(),
            "beat_vol_pct": self.slider_beat.value(),
            "signal_vol_pct": 95,
            "auto_ducking": self.chk_ducking.isChecked(),
            "bgm_fill_to_end": self.chk_bgm_fill_end.isChecked() and bool(self.bgm_paths),
            "bgm_full_8beat_mode": self._preset_full_bgm_mode,
            "bgm_total_duration_sec": self._bgm_total_duration_sec,
            "bgm_first_beat_sec": self._bgm_first_beat_sec,
            "start_offset_sec": self.spin_start_offset.value() if hasattr(self, "spin_start_offset") else 1.0,
            "intro_cue_mode": (self.combo_intro_cue.currentData() or "ready") if hasattr(self, "combo_intro_cue") else "ready",
            "bgm_on_split_mp3": self.chk_bgm_split_mp3.isChecked(),
            "duck_db": -12.0,
            "include_start_end": include_start_end,
            "start_cue": compose_hangul_jamo(self.txt_start_cue.text().strip()),
            "end_cue": compose_hangul_jamo(self.txt_end_cue.text().strip()),
            "stages": copy.deepcopy(self.current_stages),
            "movements": copy.deepcopy(movements),
            "export_mode": export_mode,
        }

    def preview_current_sample(self):
        self.save_table_changes_to_memory()
        enabled = [m for m in self.current_movements if m.get("enabled", True)]
        target = next((m for m in enabled if m.get("cadence_type") != "cue_only"), enabled[0] if enabled else None)
        if not target:
            QMessageBox.information(self, "알림", "미리듣기할 동작이 없습니다.")
            return
        self._start_preview_for_movement(target)

    def preview_single_movement(self, mov_idx: int):
        if not (0 <= mov_idx < len(self.current_movements)):
            return
        self.save_table_changes_to_memory()
        self._start_preview_for_movement(self.current_movements[mov_idx])

    def _start_preview_for_movement(self, mov: Dict[str, Any]):
        self.stop_preview()
        m_copy = copy.deepcopy(mov)
        m_copy["enabled"] = True
        # Keep preview brisk (shorten 8x4/8x8/60s to 8x2 or 30s only if >20s? No, use exact 8x2 for 8-beat previews)
        if m_copy.get("cadence_type") in ("beat_8x4", "beat_8x8"):
            m_copy["cadence_type"] = "beat_8x2"
        params = self._build_synth_params([m_copy], export_mode="combined", include_start_end=False)
        self.lbl_status.setText(f"🔊 '{m_copy.get('name_kr', '')}' 미리듣기 합성 중...")
        self._set_export_buttons_enabled(False)
        self._preview_thread = JumpRopeSynthThread(params, bgm_paths=self.bgm_paths)
        self._preview_thread.finished.connect(self._on_preview_finished)
        self._preview_thread.start()

    def _on_preview_finished(self, ok: bool, msg: str, result: dict):
        self._set_export_buttons_enabled(True)
        if not ok:
            self.lbl_status.setText(f"⚠️ 미리듣기 실패: {msg}")
            return
        wav_path = result.get("master_audio_path", "")
        if wav_path and os.path.exists(wav_path):
            self._preview_wav_path = wav_path
            try:
                if not pygame.mixer.get_init():
                    pygame.mixer.init()
                if pygame.mixer.get_num_channels() < 12:
                    pygame.mixer.set_num_channels(12)
                ch7 = pygame.mixer.Channel(7)
                ch7.stop()
                ch7.play(pygame.mixer.Sound(wav_path))
                self.lbl_status.setText("🔊 미리듣기 재생 중... ([⏹ 정지]로 언제든 중지)")
            except Exception as exc:
                self.lbl_status.setText(f"⚠️ 재생 오류: {exc}")

    def stop_preview(self):
        try:
            if pygame.mixer.get_init() and pygame.mixer.get_num_channels() > 7:
                pygame.mixer.Channel(7).stop()
        except Exception:
            pass

    def _set_export_buttons_enabled(self, enabled: bool):
        self.btn_generate_timeline.setEnabled(enabled)
        self.btn_generate_file.setEnabled(enabled)
        self.btn_generate_folder_mp3.setEnabled(enabled)
        self.btn_preview_sample.setEnabled(enabled)

    def start_generation(self, target: str = "timeline"):
        self.save_table_changes_to_memory()
        enabled = [m for m in self.current_movements if m.get("enabled", True)]
        if not enabled:
            QMessageBox.warning(self, "동작 없음", "최소 1개 이상의 줄넘기 동작을 선택해 주세요.")
            return

        self._export_target = target
        self._export_file_dest = ""
        self._export_folder_dest = ""
        export_mode = "combined"

        if target == "file":
            default_name = f"{_safe_fs_name(self._active_pattern_name or '음악줄넘기_음원')}.mp3"
            save_path, _ = QFileDialog.getSaveFileName(
                self, "음악줄넘기 음원 저장", default_name, "MP3 Files (*.mp3);;WAV Files (*.wav)"
            )
            if not save_path:
                return
            self._export_file_dest = save_path
        elif target == "folder_mp3":
            out_dir = QFileDialog.getExistingDirectory(self, "진도별 MP3 파일을 저장할 폴더 선택")
            if not out_dir:
                return
            self._export_folder_dest = out_dir
            export_mode = "folder_mp3"

        params = self._build_synth_params(
            enabled,
            export_mode=export_mode,
            include_start_end=(not self._preset_full_bgm_mode),
        )
        if export_mode == "folder_mp3":
            params["output_folder"] = self._export_folder_dest

        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self._set_export_buttons_enabled(False)
        self.lbl_status.setText("⚙️ 음악줄넘기 오디오를 합성하고 있습니다...")

        self._synth_thread = JumpRopeSynthThread(params, bgm_paths=self.bgm_paths)
        self._synth_thread.progress.connect(self._on_synth_progress)
        self._synth_thread.finished.connect(self._on_synth_finished)
        self._synth_thread.start()

    def _on_synth_progress(self, pct: int, msg: str):
        self.progress_bar.setValue(pct)
        self.lbl_status.setText(msg)

    def _on_synth_finished(self, ok: bool, msg: str, result: dict):
        self._set_export_buttons_enabled(True)
        self.progress_bar.setVisible(False)
        if not ok:
            self.lbl_status.setText(f"❌ 생성 실패: {msg}")
            QMessageBox.critical(self, "생성 오류", f"오디오 생성 중 오류가 발생했습니다:\n{msg}")
            return

        if result.get("bgm_warnings"):
            QMessageBox.warning(
                self,
                "배경음악 일부 경고",
                "일부 배경음악 파일을 읽는 중 경고가 있었습니다:\n" + "\n".join(result["bgm_warnings"][:3]),
            )

        if self._export_target == "timeline":
            if self.main_window and hasattr(self.main_window, "audio_editor_tab"):
                self.main_window.audio_editor_tab.load_wizard_timeline(result, title="음악줄넘기")
                self.lbl_status.setText("🚀 음악 편집기 5트랙 타임라인에 로드되었습니다!")
            else:
                QMessageBox.information(self, "완료", "음원 생성이 완료되었습니다.")
        elif self._export_target == "file":
            master_wav = result.get("master_audio_path", "")
            dest = self._export_file_dest
            if master_wav and os.path.exists(master_wav) and dest:
                ext = os.path.splitext(dest)[1].lower().lstrip(".") or "mp3"
                if ext == "wav":
                    shutil.copy2(master_wav, dest)
                else:
                    AudioSegment.from_file(master_wav).export(dest, format=ext, bitrate="192k")
                self.lbl_status.setText(f"✅ 저장 완료: {os.path.basename(dest)}")
                QMessageBox.information(self, "저장 완료", f"음악줄넘기 완성 음원이 저장되었습니다:\n{dest}")
        elif self._export_target == "folder_mp3":
            files = result.get("exported_mp3_files", [])
            out_dir = result.get("output_folder", "")
            self.lbl_status.setText(f"✅ 진도별 폴더에 {len(files)}개 MP3 생성 완료!")
            QMessageBox.information(
                self,
                "진도별 MP3 생성 완료",
                f"진도 단계별 하위 폴더에 총 {len(files)}개의 MP3 파일이 생성되었습니다!\n\n저장 경로:\n{out_dir}",
            )
