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
    QApplication, QInputDialog, QFrame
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
    WARMUP_SECTIONS,
    COUNT_TYPE_LABELS,
    MASTER_MOVEMENTS,
    ROUTINE_PRESETS,
    START_CUES,
    END_CUES,
    normalize_lang_code,
    get_default_start_cue,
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


def vol_pct_to_db(pct: int) -> float:
    if pct <= 0:
        return -60.0
    return round(20.0 * math.log10(pct / 100.0), 2)


def trim_audio_silence(seg: AudioSegment, threshold: float = -52.0) -> AudioSegment:
    try:
        lead = detect_leading_silence(seg, silence_threshold=threshold)
        trail = detect_leading_silence(seg.reverse(), silence_threshold=threshold)
        safe_lead = max(0, lead - 150)
        safe_trail = max(0, trail - 250)
        end_idx = max(safe_lead + 80, len(seg) - safe_trail)
        trimmed = seg[safe_lead:end_idx]
        return trimmed if len(trimmed) >= 80 else seg
    except Exception:
        return seg


def _safe_fs_name(name: str, fallback: str = "item") -> str:
    clean = re.sub(r'[\\/:*?"<>|\r\n]+', "_", (name or "").strip())
    clean = re.sub(r"\s+", "_", clean).strip("._ ")
    return (clean[:36] if clean else fallback)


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

    async def _synth_single_edge(self, text: str, voice: str, out_wav: str, rate: str = "+5%") -> bool:
        tmp_mp3 = out_wav.replace(".wav", f"_{uuid.uuid4().hex[:5]}.mp3")
        for attempt in range(3):
            try:
                comm = edge_tts.Communicate(text, voice, rate=rate)
                await comm.save(tmp_mp3)
                if os.path.exists(tmp_mp3) and os.path.getsize(tmp_mp3) > 100:
                    seg = AudioSegment.from_file(tmp_mp3)
                    trimmed = trim_audio_silence(seg)
                    trimmed.export(out_wav, format="wav")
                    return True
            except Exception as e_wtts:
                print(f"[Warmup] Edge-TTS attempt {attempt + 1}/3 fail for '{text}': {e_wtts}")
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
                safe_txt = text.replace("'", " ").replace('"', " ")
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
    ) -> bool:
        clean_txt = (text or "").strip()
        if not clean_txt:
            return False

        # 한국어 전용이거나 영어 전용(상/최상)이면 단일 화자로 합성
        if lang == "kr" or not re.search(r"[A-Za-z]{2,}", clean_txt):
            return await self._synth_single_edge(clean_txt, ko_voice, out_wav)
        if lang in ("en_4", "en_5") or not re.search(r"[\uAC00-\uD7A3]", clean_txt):
            return await self._synth_single_edge(clean_txt, en_voice, out_wav)

        # 한/영 혼합(최하/하/중): 한국어 구간과 영문 구간을 분리하여 각각 네이티브 화자로 합성
        parts = self._EN_SPLIT_RE.split(clean_txt)
        segments: List[AudioSegment] = []
        gap = AudioSegment.silent(duration=65)

        for part in parts:
            p_str = part.strip()
            if not p_str:
                continue
            if not re.search(r"[A-Za-z0-9\uAC00-\uD7A3]", p_str):
                continue
            is_en_chunk = bool(re.search(r"[A-Za-z]{2,}", p_str)) and not bool(re.search(r"[\uAC00-\uD7A3]", p_str))
            target_voice = en_voice if is_en_chunk else ko_voice
            tmp_part_wav = os.path.join("projects", "temp_tts", f"wp_part_{uuid.uuid4().hex[:8]}.wav")
            try:
                ok = await self._synth_single_edge(p_str, target_voice, tmp_part_wav)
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
            return await self._synth_single_edge(clean_txt, ko_voice, out_wav)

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
            voice_events = [ev for ev in events if ev["type"] in ("voice", "count")]
            total_voice_count = len(voice_events)

            self.progress.emit(10, f"음성 멘트 및 구령 합성 중... (총 {total_voice_count}개 구간)")

            for idx, ev in enumerate(voice_events):
                raw_text = ev["text"].strip()
                if not raw_text:
                    continue

                cache_key = f"{lang}_{ko_voice}_{en_voice}_{raw_text}"
                if cache_key in voice_cache and os.path.exists(voice_cache[cache_key]):
                    ev["sound_file"] = voice_cache[cache_key]
                else:
                    v_path = os.path.join(
                        "projects", "temp_tts", f"warmup_{abs(hash(cache_key))}_{idx}_{uuid.uuid4().hex[:4]}.wav"
                    )
                    asyncio.run(self._synth_bilingual_text(raw_text, v_path, lang, ko_voice, en_voice))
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
                        "text": ev["text"],
                        "file": f_path,
                        "time": ev["time"],
                        "track": 1 if ev["type"] in ("bell", "beep", "whistle") else 2,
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
                    t_db = voice_vol_db if ev["type"] in ("voice", "count") else sig_vol_db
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
        self.resize(940, 740)

        self.pattern_manager = WarmupPatternManager()
        self.bgm_paths: List[str] = []
        self.generated_result: Optional[Dict[str, Any]] = None
        self.current_movements: List[Dict[str, Any]] = []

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

    # ------------------------------------------------------------------
    # UI 구성
    # ------------------------------------------------------------------
    def init_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(8)

        # ── 상단 바: 종목 구분 + 저장된 패턴 관리 ──
        top_frame = QFrame()
        top_frame.setStyleSheet(
            "QFrame { background-color: #f8fafc; border: 1px solid #cbd5e1; border-radius: 8px; }"
        )
        top_layout = QHBoxLayout(top_frame)
        top_layout.setContentsMargins(10, 8, 10, 8)

        lbl_sport = QLabel("<b>종목 선택:</b>")
        lbl_sport.setStyleSheet("border: none; color: #0f172a;")
        self.rb_sport_hapkido = QRadioButton("🥋 합기도용")
        self.rb_sport_jumprope = QRadioButton("🪢 음악줄넘기용")
        self.rb_sport_hapkido.setChecked(True)
        for rb in (self.rb_sport_hapkido, self.rb_sport_jumprope):
            rb.setStyleSheet("font-weight: bold; font-size: 13px; color: #0f172a; border: none;")

        self.sport_group = QButtonGroup(self)
        self.sport_group.addButton(self.rb_sport_hapkido, 0)
        self.sport_group.addButton(self.rb_sport_jumprope, 1)
        self.rb_sport_hapkido.toggled.connect(self._on_sport_toggled)

        top_layout.addWidget(lbl_sport)
        top_layout.addWidget(self.rb_sport_hapkido)
        top_layout.addWidget(self.rb_sport_jumprope)
        top_layout.addSpacing(16)

        lbl_pat = QLabel("<b>📂 내 패턴:</b>")
        lbl_pat.setStyleSheet("border: none; color: #0f172a;")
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

        top_layout.addWidget(lbl_pat)
        top_layout.addWidget(self.combo_patterns, 1)
        top_layout.addWidget(self.btn_save_pattern)
        top_layout.addWidget(self.btn_delete_pattern)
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
        self.lbl_preset_desc.setStyleSheet("color: #475569; font-size: 12px;")
        l_course.addWidget(self.lbl_preset_desc)
        content_layout.addWidget(grp_course)

        # ================================================================
        # [기본 간단 설정 2] 영어 난이도 5단계 + 한국어 전용 (총 6단계)
        # ================================================================
        grp_lang = QGroupBox("2. 🌍 구령 언어 & 영어 난이도 (최하 ~ 최상)")
        grp_lang.setStyleSheet("QGroupBox { font-weight: bold; }")
        l_lang = QVBoxLayout(grp_lang)

        grid_lang = QGridLayout()
        self.lang_radios: Dict[str, QRadioButton] = {}
        self.lang_group = QButtonGroup(self)

        lang_keys = ["kr", "en_1", "en_2", "en_3", "en_4", "en_5"]
        for idx, lk in enumerate(lang_keys):
            info = LANGUAGE_LEVELS[lk]
            rb = QRadioButton(info["label"])
            rb.setStyleSheet("font-size: 12px; font-weight: bold;")
            rb.setToolTip(info["desc"])
            self.lang_radios[lk] = rb
            self.lang_group.addButton(rb, idx)
            grid_lang.addWidget(rb, idx // 3, idx % 3)

        self.lang_radios["en_2"].setChecked(True)
        self.lang_group.buttonClicked.connect(self.on_language_changed)
        l_lang.addLayout(grid_lang)

        self.lbl_lang_sample = QLabel("")
        self.lbl_lang_sample.setStyleSheet(
            "background-color: #f0f9ff; color: #0369a1; border: 1px solid #bae6fd; "
            "border-radius: 5px; padding: 5px 8px; font-size: 12px;"
        )
        l_lang.addWidget(self.lbl_lang_sample)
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
        row_quick.addWidget(self.combo_speaker)
        row_quick.addSpacing(12)

        row_quick.addWidget(QLabel("<b>진행:</b>"))
        self.combo_coaching_mode = QComboBox()
        self.combo_coaching_mode.addItem("자세 설명 포함", "detailed")
        self.combo_coaching_mode.addItem("명칭만 빠르게", "quick")
        self.combo_coaching_mode.currentIndexChanged.connect(self.refresh_table_display)
        row_quick.addWidget(self.combo_coaching_mode)
        row_quick.addStretch()
        l_opt.addLayout(row_quick)

        row_bgm = QHBoxLayout()
        btn_add_bgm = QPushButton("📂 배경음악(BGM) 추가")
        btn_add_bgm.setStyleSheet(
            "background-color: #0d9488; color: white; font-weight: bold; padding: 5px 10px; border-radius: 5px;"
        )
        btn_add_bgm.clicked.connect(self.choose_bgm)

        btn_clr_bgm = QPushButton("초기화")
        btn_clr_bgm.clicked.connect(self.clear_bgm)

        self.lbl_bgm = QLabel("배경음악: 미지정 (음성·효과음만 출력)")
        self.lbl_bgm.setStyleSheet("color: #475569; font-size: 12px;")

        self.chk_ducking = QCheckBox("멘트 시 음악 자동 줄임")
        self.chk_ducking.setChecked(True)

        self.chk_bgm_split_mp3 = QCheckBox("개별 MP3에도 BGM 입히기")
        self.chk_bgm_split_mp3.setChecked(True)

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
        grp_tbl = QGroupBox("📝 동작 순서·멘트·구령 상세 편집 (더블클릭으로 수정)")
        l_tbl = QVBoxLayout(grp_tbl)

        self.table_moves = QTableWidget()
        self.table_moves.setColumnCount(5)
        self.table_moves.setHorizontalHeaderLabels(["선택", "코스", "동작 명칭", "사범 지도 멘트", "구령 방식"])
        self.table_moves.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table_moves.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table_moves.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table_moves.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table_moves.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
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
        self.slider_tempo.valueChanged.connect(self.on_tempo_changed)
        self.lbl_tempo = QLabel("85 BPM")
        r_bpm.addWidget(self.slider_tempo, 1)
        r_bpm.addWidget(self.lbl_tempo)

        r_bpm.addSpacing(12)
        r_bpm.addWidget(QLabel("<b>전환 효과음:</b>"))
        self.combo_signal = QComboBox()
        self.combo_signal.addItem("🎵 맑은 차임벨 (추천)", "bell")
        self.combo_signal.addItem("🔔 전자 비프음", "beep")
        self.combo_signal.addItem("📢 심판 호각", "whistle")
        self.combo_signal.addItem("🔇 효과음 없음", "none")
        r_bpm.addWidget(self.combo_signal)
        l_tune.addLayout(r_bpm)

        r_vol = QHBoxLayout()
        r_vol.addWidget(QLabel("BGM 볼륨:"))
        self.slider_bgm = QSlider(Qt.Orientation.Horizontal)
        self.slider_bgm.setRange(0, 100)
        self.slider_bgm.setValue(60)
        self.lbl_bgm_vol = QLabel("60%")
        self.slider_bgm.valueChanged.connect(lambda v: self.lbl_bgm_vol.setText(f"{v}%"))
        r_vol.addWidget(self.slider_bgm, 1)
        r_vol.addWidget(self.lbl_bgm_vol)

        r_vol.addSpacing(12)
        r_vol.addWidget(QLabel("음성 볼륨:"))
        self.slider_voice = QSlider(Qt.Orientation.Horizontal)
        self.slider_voice.setRange(50, 150)
        self.slider_voice.setValue(105)
        self.lbl_voice_vol = QLabel("105%")
        self.slider_voice.valueChanged.connect(lambda v: self.lbl_voice_vol.setText(f"{v}%"))
        r_vol.addWidget(self.slider_voice, 1)
        r_vol.addWidget(self.lbl_voice_vol)
        l_tune.addLayout(r_vol)

        r_cues = QHBoxLayout()
        r_cues.addWidget(QLabel("시작 멘트:"))
        self.txt_start_cue = QLineEdit()
        bind_hangul_composer(self.txt_start_cue)
        r_cues.addWidget(self.txt_start_cue, 1)
        r_cues.addWidget(QLabel("종료 멘트:"))
        self.txt_end_cue = QLineEdit()
        bind_hangul_composer(self.txt_end_cue)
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
        self.lbl_summary.setStyleSheet("font-weight: bold; color: #0f172a;")
        self.lbl_status = QLabel("원하는 코스와 영어 난이도를 고른 뒤 아래 버튼을 누르세요.")
        self.lbl_status.setStyleSheet("color: #2563eb; font-weight: bold;")
        info_row.addWidget(self.lbl_summary)
        info_row.addStretch()
        info_row.addWidget(self.lbl_status)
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
        self.apply_sport_mode(sport, load_default_preset=True)
        self.refresh_patterns_combo()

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
        self._updating_ui = True
        try:
            self._apply_preset_internal(pkey, self.get_current_sport())
        finally:
            self._updating_ui = False
        self.refresh_table_display()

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
        sport = self.get_current_sport()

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

    def _set_preset_custom(self):
        idx = self.combo_preset.findData("custom")
        if idx >= 0:
            self.combo_preset.blockSignals(True)
            self.combo_preset.setCurrentIndex(idx)
            self.combo_preset.blockSignals(False)

    # ------------------------------------------------------------------
    # 언어 / 템포 / 상세 패널 토글
    # ------------------------------------------------------------------
    def _update_lang_sample_label(self):
        lg = self.get_current_lang()
        info = LANGUAGE_LEVELS.get(lg, LANGUAGE_LEVELS["kr"])
        self.lbl_lang_sample.setText(f"💬 미리보기 ({info['desc']}): \"{info['sample']}\"")

    def on_language_changed(self):
        self._update_lang_sample_label()
        self.update_cue_defaults()
        self.refresh_table_display()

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

    def _on_toggle_detail(self, checked: bool):
        self.detail_panel.setVisible(checked)
        self.btn_toggle_detail.setText(
            "🔧 상세 수정 / AI 맞춤 편집 접기 ▲" if checked else "🔧 상세 수정 / AI 맞춤 편집 열기 ▼"
        )
        if checked and self.height() < 860:
            self.resize(self.width(), 880)

    # ------------------------------------------------------------------
    # 다중 패턴 저장 / 불러오기 / 삭제
    # ------------------------------------------------------------------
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
        default_title = "음악줄넘기 루틴" if self.get_current_sport() == "jump_rope" else "합기도 루틴"
        name, ok = QInputDialog.getText(
            self,
            "💾 패턴 저장",
            "저장할 패턴 이름을 입력하세요 (요일·반별 여러 개 저장 가능):\n예) 월수금 합기도 / 초등부 음악줄넘기 / 유치부 영어 최하",
            QLineEdit.EchoMode.Normal,
            default_title,
        )
        if not ok or not name.strip():
            return

        payload = {
            "sport_type": self.get_current_sport(),
            "language": self.get_current_lang(),
            "coaching_mode": self.combo_coaching_mode.currentData() or "detailed",
            "tempo_bpm": self.slider_tempo.value(),
            "signal_type": self.combo_signal.currentData() or "bell",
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
        saved_path = self.pattern_manager.save_pattern(name.strip(), payload)
        self.refresh_patterns_combo(select_path=saved_path)
        self.lbl_status.setText(f"✅ '{name.strip()}' 패턴이 저장되었습니다.")

    def _on_pattern_selected(self):
        if self._updating_ui:
            return
        fp = self.combo_patterns.currentData()
        if not fp or not os.path.exists(fp):
            return
        try:
            data = self.pattern_manager.load_pattern(fp)
            self._apply_loaded_pattern_dict(data)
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
            self.refresh_patterns_combo()
            self.lbl_status.setText("🗑️ 선택한 패턴이 삭제되었습니다.")

    def _apply_loaded_pattern_dict(self, data: Dict[str, Any]):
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
            self._update_lang_sample_label()

            cm_idx = self.combo_coaching_mode.findData(data.get("coaching_mode", "detailed"))
            if cm_idx >= 0:
                self.combo_coaching_mode.setCurrentIndex(cm_idx)

            bpm = int(data.get("tempo_bpm", 85))
            self.slider_tempo.setValue(bpm)
            self._sync_quick_tempo_buttons(bpm)

            sig_idx = self.combo_signal.findData(data.get("signal_type", "bell"))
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
            self.lbl_preset_desc.setText(f"불러온 패턴: {data.get('pattern_name', '사용자 정의')}")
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

                name_text, cue_text = WarmupEngine.get_movement_text(mov, lang, mode)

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
                cur_ct = mov.get("count_type", "8count_x2")
                c_idx = ct_combo.findData(cur_ct)
                ct_combo.setCurrentIndex(c_idx if c_idx >= 0 else 0)
                ct_combo.currentIndexChanged.connect(lambda _, r=row_idx, cb=ct_combo: self._on_row_count_changed(r, cb))
                self.table_moves.setCellWidget(row_idx, 4, ct_combo)

            self.table_moves.blockSignals(False)
        finally:
            self._updating_ui = False
        self._update_summary_label()

    def _on_table_item_changed(self, item: QTableWidgetItem):
        if self._updating_ui:
            return
        self.save_table_changes_to_memory()
        self._update_summary_label()

    def _on_row_count_changed(self, row: int, combo: QComboBox):
        if self._updating_ui or not (0 <= row < len(self.current_movements)):
            return
        self.current_movements[row]["count_type"] = combo.currentData()
        self._update_summary_label()

    def save_table_changes_to_memory(self):
        lang = self.get_current_lang()
        mode = self.combo_coaching_mode.currentData() or "detailed"
        for row in range(self.table_moves.rowCount()):
            if row >= len(self.current_movements):
                break
            chk_item = self.table_moves.item(row, 0)
            name_item = self.table_moves.item(row, 2)
            cue_item = self.table_moves.item(row, 3)
            ct_widget = self.table_moves.cellWidget(row, 4)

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

    def _update_summary_label(self):
        enabled = [m for m in self.current_movements if m.get("enabled", True)]
        est_sec = 0.0
        bpm = max(45, self.slider_tempo.value())
        beat = 60.0 / bpm
        for m in enabled:
            ct = m.get("count_type", "8count_x2")
            if ct == "cue_only":
                est_sec += 4.5 + float(m.get("wait_after_sec", 0.0) or 0.0)
            elif ct == "8count_x2":
                est_sec += 4.0 + beat * 16
            elif ct == "8count_x4":
                est_sec += 4.0 + beat * 32
            elif ct == "forward_back_8count":
                est_sec += 4.5 + beat * 16
            elif ct.startswith("hold_"):
                h = 30.0 if "30s" in ct else (15.0 if "15s" in ct else 10.0)
                est_sec += 4.0 + h
            elif ct == "bridge_pattern":
                est_sec += 24.0
            else:
                est_sec += float(m.get("default_duration_sec", 16.0) or 16.0)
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
            "enabled": True,
            "name_kr": n,
            "name_en": n,
            "instruction_kr": f"{n} 시작합니다! 준비, 시작!",
            "instruction_en_1": f"{n}! Ready!",
            "instruction_en_2": f"{n}! Ready, go!",
            "instruction_en_3": f"{n}! Let's go!",
            "instruction_en_4": f"{n}! Ready, go!",
            "instruction_en_5": f"{n}! Controlled form, begin!",
            "short_cue_kr": f"{n}, 시작!",
            "short_cue_en_1": f"{n}! Go!",
            "short_cue_en_2": f"{n}! Go!",
            "short_cue_en_3": f"{n}! Let's go!",
            "short_cue_en_4": f"{n}, go!",
            "short_cue_en_5": f"{n}, begin!",
            "count_type": "8count_x2",
            "default_duration_sec": 16.0,
            "wait_after_sec": 0.0,
        }
        self.current_movements.append(new_mov)
        self._set_preset_custom()
        self.refresh_table_display()

    def delete_selected_movement(self):
        row = self.table_moves.currentRow()
        if not (0 <= row < len(self.current_movements)):
            return
        self.save_table_changes_to_memory()
        self.current_movements.pop(row)
        self._set_preset_custom()
        self.refresh_table_display()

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

        data = {
            "pattern_name": os.path.splitext(os.path.basename(save_path))[0],
            "sport_type": self.get_current_sport(),
            "language": self.get_current_lang(),
            "coaching_mode": self.combo_coaching_mode.currentData() or "detailed",
            "tempo_bpm": self.slider_tempo.value(),
            "signal_type": self.combo_signal.currentData() or "bell",
            "voice_speaker": self.combo_speaker.currentText(),
            "sections": self.get_checked_sections(),
            "bgm_paths": list(self.bgm_paths),
            "start_cue": self.txt_start_cue.text().strip(),
            "end_cue": self.txt_end_cue.text().strip(),
            "movements": self.current_movements,
        }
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

    # ------------------------------------------------------------------
    # 음원 생성 실행 & 결과 처리
    # ------------------------------------------------------------------
    def _set_export_buttons_enabled(self, enabled: bool):
        self.btn_generate_timeline.setEnabled(enabled)
        self.btn_generate_file.setEnabled(enabled)
        self.btn_generate_folder_mp3.setEnabled(enabled)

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
            "coaching_mode": self.combo_coaching_mode.currentData() or "detailed",
            "tempo_bpm": self.slider_tempo.value(),
            "signal_type": self.combo_signal.currentData() or "bell",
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
