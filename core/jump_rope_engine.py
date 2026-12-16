"""
Music Jump Rope Curriculum & Rhythm Sequencer Engine.

Features:
- Reuses 9-tier language difficulty system (kr, en_1~3, en_only_1~2, en_4~6) and
  bilingual order (en_first / kr_first) from core.warmup_engine.
- Built-in 6-stage music jump rope curriculum (setup -> warmup -> basics -> applied -> advanced/speed -> cooldown)
  with 30+ domain-specific jump rope movements.
- BPM-synchronized 8/16/32/64-beat counting, optional "5, 6, 7, 8!" pre-cue,
  4/4 rhythm beat guide synthesis, 30s/60s speed measurement, and post-intense recovery cues.
- Curriculum file text extractor (.xlsx, .docx, .pdf, .csv, .txt, .md, .json) and
  offline stage/level segmentation parser (works even without an AI API key).
- Multi-pattern save/load/delete & autosave manager (JumpRopePatternManager).
"""

from __future__ import annotations

import os
import re
import csv
import json
import copy
import uuid
import hashlib
import zipfile
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from pydub import AudioSegment
from pydub.silence import detect_leading_silence

from core.warmup_engine import (
    LANGUAGE_LEVELS,
    BILINGUAL_LANGS,
    ENGLISH_ONLY_LANGS,
    WarmupEngine,
    normalize_lang_code,
    get_english_speech_rate,
    _extract_english_only,
)


def _trim_silence(
    seg: AudioSegment,
    threshold: float = -52.0,
    lead_pad_ms: int = 120,
    trail_pad_ms: int = 200,
) -> AudioSegment:
    """Trims leading/trailing silence while preserving safety padding."""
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


DEFAULT_JR_STAGES: List[Dict[str, Any]] = [
    {
        "id": "stage_0_setup",
        "title": "0. 줄잡기·정렬",
        "folder": "00_줄잡기_정렬",
        "default_bpm": 110,
    },
    {
        "id": "stage_1_warmup",
        "title": "1. 기본 몸풀기",
        "folder": "01_기본몸풀기",
        "default_bpm": 112,
    },
    {
        "id": "stage_2_basics",
        "title": "2. 기본기 (입문)",
        "folder": "02_기본기_입문",
        "default_bpm": 118,
    },
    {
        "id": "stage_3_applied",
        "title": "3. 응용·연결",
        "folder": "03_응용_연결",
        "default_bpm": 124,
    },
    {
        "id": "stage_4_advanced",
        "title": "4. 고난도·스피드",
        "folder": "04_고난도_스피드",
        "default_bpm": 134,
    },
    {
        "id": "stage_5_cooldown",
        "title": "5. 마무리 스트레칭",
        "folder": "05_마무리스트레칭",
        "default_bpm": 95,
    },
]

JR_CADENCE_LABELS: Dict[str, str] = {
    "beat_2": "2박자 (짧은 전환)",
    "beat_4": "4박자 (1마디 · 짧은 전환)",
    "beat_8": "8박자 (1세트 · 8비트)",
    "beat_8x2": "16박자 (8박자 × 2마디)",
    "beat_8x4": "32박자 (8박자 × 4마디 · 표준)",
    "beat_8x8": "64박자 (8박자 × 8마디)",
    "reps_3": "3회 정확 카운트 (긴줄 입문)",
    "reps_5x2": "앞뒤 전환 양쪽 5바퀴 (5회+전환+5회)",
    "reps_10": "10회 연속 카운트",
    "reps_20": "20회 연속 카운트",
    "reps_30": "30회 연속 카운트",
    "reps_50": "🐣 유치부 급수 심사 (50개 카운트)",
    "reps_100": "🏆 초등부 급수 심사 (100개 카운트)",
    "speed_30s": "30초 스피드 측정",
    "speed_60s": "60초 스피드 측정",
    "practice_60s": "1분 연습 타이머 (휘슬 + 30초·10초 알림)",
    "practice_90s": "1분 30초 연습 타이머 (휘슬 + 45초·30초·10초 알림)",
    "practice_120s": "2분 연습 타이머 (휘슬 + 1분·30초·10초 알림)",
    "rest_30s": "30초 휴식 타이머 (10초 전 준비)",
    "rest_60s": "1분 휴식 타이머 (15초·5초 전 준비)",
    "rest_90s": "1분 30초 휴식 타이머 (15초·5초 전 준비)",
    "hold_15s": "15초 스트레칭 유지",
    "breathing": "심호흡 마무리",
    "cue_only": "안내·자세 멘트만",
}

JR_COUNT_STYLES: Dict[str, str] = {
    "groovy_phrase": "🎵 리듬 그루브 구령 (2박자 묶음 · 추천)",
    "signal_beep": "🔔 신호음 매박자 (띠×7·8박 삐! · 빠른 템포 추천)",
    "signal_bar": "🔔 신호음 마디 포인트 (1박·5박만 · 초고속 추천)",
    "every_beat": "🔢 매 박자 카운트 (1·2·3·4… 정확)",
    "bar_accent": "🥁 마디 포인트만 (시작·마지막만 구령)",
    "beat_only": "🎶 구령 없이 리듬 비트만 (음악 집중)",
}

JR_INTRO_CUE_MODES: Dict[str, str] = {
    "ready": "🗣️ 준비! / Ready! (시작 2박자 전 · 추천)",
    "ready_go": "🗣️ 준비, 시작! / Ready, go! (시작 2박자 전)",
    "count_5678": "🔢 5, 6, 7, 8! (시작 4박자 전 예비구령)",
    "none": "🔇 예비 멘트 없음 (바로 8박자 시작)",
}

JR_RECOVERY_MODES: Dict[str, str] = {
    "guide": "🗣️ 줄 내려놓고 호흡·종아리 털기 유도 (추천)",
    "delay_short": "⏱ 짧은 숨고르기 (3초)",
    "none": "⚡ 휴식 없이 바로 이어서",
}

JR_RECOVERY_CUES: Dict[str, Dict[str, str]] = {
    "kr": {
        "detailed": "좋아요! 줄을 잠시 내려놓고 숨 고르며 종아리와 발목을 가볍게 털어줍니다!",
        "quick": "줄 내려놓고 숨 고르며 다리 털기!",
    },
    "en_1": {
        "detailed": "줄 내려놓고 종아리 털어요! Drop your rope, breathe, and shake your legs!",
        "quick": "다리 털기! Drop rope, shake legs!",
    },
    "en_2": {
        "detailed": "잘했어요! 줄 내려놓고 숨 쉬며 다리 털어요! Drop your rope, deep breath, shake your legs!",
        "quick": "숨 고르고 다리 털기! Breathe and shake your legs!",
    },
    "en_3": {
        "detailed": "수고했어요! 줄 잠시 내려놓고 호흡하며 종아리 풀기! Rest your rope, breathe deep, shake out your calves!",
        "quick": "호흡하며 종아리 풀기! Breathe and shake calves!",
    },
    "en_only_1": {
        "detailed": "Rope down! Breathe and shake your legs!",
        "quick": "Rope down! Shake legs!",
    },
    "en_only_2": {
        "detailed": "Good job! Put your rope down, breathe, and shake your legs!",
        "quick": "Good! Put rope down, shake legs!",
    },
    "en_4": {
        "detailed": "Awesome jumping! Put your rope down, take a deep breath, and shake your calves loose!",
        "quick": "Rope down! Deep breath, shake calves!",
    },
    "en_5": {
        "detailed": "Great effort! Rest your rope, breathe steadily, and shake out your calves and wrists!",
        "quick": "Rest your rope, steady breath, shake loose!",
    },
    "en_6": {
        "detailed": "Strong work! Drop the rope, catch your breath, and shake out your calves and wrists!",
        "quick": "Drop the rope, catch your breath, shake loose!",
    },
}

JR_START_CUES: Dict[str, str] = {
    "kr": "전체 줄 정렬! 지금부터 신나는 음악줄넘기 수업을 시작하겠습니다! 줄 간격 맞추고 준비해 주세요.",
    "en_1": "줄 간격 맞춰 정렬! 음악줄넘기 시작합니다! Line up with your rope. Let's jump!",
    "en_2": "줄 간격 맞춰 바르게 서 주세요! 음악줄넘기 시작합니다! Space out with your rope. Let's get ready!",
    "en_3": "음악줄넘기 시작! 앞뒤 간격 확인하고 준비하세요! Check your rope spacing and get ready to jump!",
    "en_only_1": "Line up with your rope! Jump rope time!",
    "en_only_2": "Space out with your rope! Let's start jump rope class!",
    "en_4": "Attention everyone! Check your rope spacing and get ready for music jump rope!",
    "en_5": "Class, space out cleanly with your ropes! Let's get ready for today's music jump rope session!",
    "en_6": "Everyone, check your spacing and grab your handles! Let's kick off today's music jump rope session!",
}

JR_END_CUES: Dict[str, str] = {
    "kr": "오늘 음악줄넘기 수련 모두 수고하셨습니다! 줄을 바르게 감아 정리하고 물 한 잔 마신 뒤 인사하겠습니다.",
    "en_1": "모두 아주 잘했습니다! 줄 정리하고 물 마시세요! Great jumping today. Wrap your rope!",
    "en_2": "수고했습니다! 줄을 바르게 감고 호흡을 정리해요! Great job today! Wrap up your rope and drink water.",
    "en_3": "수고하셨습니다! 줄 감아 정리하고 다음 수업을 준비하세요! Awesome work today! Wrap your rope neatly.",
    "en_only_1": "Good job! Wrap your rope!",
    "en_only_2": "Great jumping everyone! Wrap your rope and drink water!",
    "en_4": "Awesome work today everyone! Wrap up your jump ropes neatly and grab some water!",
    "en_5": "Great session today! Catch your breath, coil your ropes neatly, and get some water!",
    "en_6": "Fantastic work out there! Coil your ropes cleanly, grab a drink, and line up tall!",
}

_BEAT_CADENCE_BEATS: Dict[str, int] = {
    "beat_2": 2,
    "beat_4": 4,
    "beat_8": 8,
    "beat_8x2": 16,
    "beat_8x4": 32,
    "beat_8x8": 64,
}

_RHYTHMIC_CADENCES = {
    "beat_2",
    "beat_4",
    "beat_8",
    "beat_8x2",
    "beat_8x4",
    "beat_8x8",
    "reps_3",
    "reps_5x2",
    "reps_10",
    "reps_20",
    "reps_30",
    "reps_50",
    "reps_100",
}

_OVERRIDABLE_CADENCES = set(_BEAT_CADENCE_BEATS) | {
    "reps_10",
    "reps_20",
    "reps_30",
    "reps_50",
    "reps_100",
    "practice_60s",
    "practice_90s",
}


def get_default_jr_start_cue(lang: str) -> str:
    """Returns the default opening cue for the requested language tier."""
    lg = normalize_lang_code(lang)
    return JR_START_CUES.get(lg, JR_START_CUES["kr"])


def get_default_jr_end_cue(lang: str) -> str:
    """Returns the default closing cue for the requested language tier."""
    lg = normalize_lang_code(lang)
    return JR_END_CUES.get(lg, JR_END_CUES["kr"])


def _jr_mv(
    mov_id: str,
    stage: str,
    name_kr: str,
    name_en: str,
    kr: str,
    en1: str,
    en2: str,
    en3: str,
    en4: str,
    en5: str,
    short_kr: str,
    short_en1: str,
    short_en2: str,
    short_en3: str,
    short_en4: str,
    short_en5: str,
    cadence_type: str = "beat_8x4",
    default_bpm: int = 120,
    needs_recovery: bool = False,
    wait_after_sec: float = 0.0,
    keywords: Optional[List[str]] = None,
    en6: Optional[str] = None,
    short_en6: Optional[str] = None,
    en_only_1: Optional[str] = None,
    en_only_2: Optional[str] = None,
    short_en_only_1: Optional[str] = None,
    short_en_only_2: Optional[str] = None,
) -> Dict[str, Any]:
    """Builds a canonical music jump rope movement item supporting all 9 language tiers."""
    inst_4 = en4
    inst_5 = en5
    inst_6 = en6 if en6 is not None else en5
    sc_4 = short_en4
    sc_5 = short_en5
    sc_6 = short_en6 if short_en6 is not None else short_en5

    eo2_inst = en_only_2 or _extract_english_only(en1) or _extract_english_only(inst_4) or name_en
    eo2_short = short_en_only_2 or _extract_english_only(short_en1) or _extract_english_only(sc_4) or name_en
    eo1_inst = en_only_1 or eo2_short or name_en
    eo1_short = short_en_only_1 or eo2_short or name_en

    return {
        "id": mov_id,
        "stage": stage,
        "name_kr": name_kr,
        "name_en": name_en,
        "instruction_kr": kr,
        "instruction_en_1": en1,
        "instruction_en_2": en2,
        "instruction_en_3": en3,
        "instruction_en_only_1": eo1_inst,
        "instruction_en_only_2": eo2_inst,
        "instruction_en_4": inst_4,
        "instruction_en_5": inst_5,
        "instruction_en_6": inst_6,
        "short_cue_kr": short_kr,
        "short_cue_en_1": short_en1,
        "short_cue_en_2": short_en2,
        "short_cue_en_3": short_en3,
        "short_cue_en_only_1": eo1_short,
        "short_cue_en_only_2": eo2_short,
        "short_cue_en_4": sc_4,
        "short_cue_en_5": sc_5,
        "short_cue_en_6": sc_6,
        "cadence_type": cadence_type,
        "default_bpm": int(default_bpm),
        "needs_recovery": bool(needs_recovery),
        "wait_after_sec": float(wait_after_sec),
        "keywords": list(keywords or []),
        "enabled": True,
    }


MASTER_JR_MOVEMENTS: List[Dict[str, Any]] = [
    # =========================================================================
    # 0. 줄잡기·정렬 (stage_0_setup)
    # =========================================================================
    _jr_mv(
        "jr_setup_length", "stage_0_setup",
        "줄 길이 점검 및 손잡이 잡기", "Check Rope Length & Grip",
        "한 발로 줄 가운데를 밟고 손잡이가 겨드랑이 높이에 오는지 확인한 뒤 손목을 가볍게 잡습니다.",
        "줄 길이 확인! Step on the rope and hold the handles by your chest.",
        "줄 가운데를 밟고 손잡이 높이를 맞춰요! Step on the center, pull handles up to your chest, and hold lightly.",
        "줄 길이 점검! Step on the middle of the rope, bring handles to chest height, and grip lightly.",
        "Step on the middle of your rope, check that the handles reach your chest, and hold them lightly.",
        "Step on the center of your rope, bring the handles to chest height, and keep a relaxed grip.",
        "줄 길이 확인!",
        "줄 길이! Check your rope!",
        "줄 확인! Step on your rope!",
        "줄 길이 점검! Check rope length!",
        "Check your rope length!",
        "Check rope length and grip!",
        cadence_type="cue_only", default_bpm=110, wait_after_sec=3.5,
        keywords=["줄 길이", "줄길이", "손잡이", "그립", "줄잡기", "길이 조절", "정렬"],
        en_only_1="Step on rope. Hold handles!",
        en_only_2="Step on the middle of your rope and hold the handles!",
        short_en_only_1="Check rope!",
    ),
    _jr_mv(
        "jr_setup_posture", "stage_0_setup",
        "기본 준비 자세 및 팔꿈치 고정", "Ready Stance & Elbows In",
        "줄을 발뒤꿈치 뒤에 놓고 팔꿈치는 옆구리에 붙인 채 손목만 돌릴 준비를 합니다.",
        "준비 자세! Rope behind heels, elbows in by your sides!",
        "줄을 뒤꿈치 뒤에 두고 팔꿈치를 붙이세요! Put the rope behind your heels and keep your elbows in.",
        "기본 자세! Rope behind your heels, elbows tucked in, knees soft and ready.",
        "Place the rope behind your heels, tuck your elbows close to your sides, and soften your knees.",
        "Rope behind your heels, tuck those elbows in tight, soften your knees, and get ready to bounce.",
        "기본 준비 자세!",
        "준비 자세! Elbows in!",
        "자세 준비! Rope back, elbows in!",
        "기본 자세! Rope behind heels!",
        "Elbows in, rope behind your heels!",
        "Elbows tucked in, ready stance!",
        cadence_type="cue_only", default_bpm=110, wait_after_sec=2.5,
        keywords=["준비 자세", "준비자세", "팔꿈치", "기본 자세", "기본자세"],
        en_only_1="Rope back. Elbows in!",
        en_only_2="Put the rope behind your heels and keep your elbows in!",
        short_en_only_1="Elbows in!",
    ),

    # =========================================================================
    # 1. 기본 몸풀기 (stage_1_warmup)
    # =========================================================================
    _jr_mv(
        "jr_wu_wrist_ankle", "stage_1_warmup",
        "손목·발목 가볍게 털고 돌리기", "Wrist & Ankle Warm-Up",
        "줄을 한 손에 모으고 손목과 발목을 가볍게 털며 관절을 깨워줍니다!",
        "손목 발목 풀기! Roll your wrists and ankles!",
        "손목과 발목을 가볍게 돌려요! Roll your wrists and ankles smoothly to warm up.",
        "손목·발목 풀기! Rotate your wrists and ankles gently on the beat.",
        "Keep your shoulders relaxed and rotate both your wrists and ankles smoothly to the beat.",
        "Loosen up your wrists and ankles cleanly—smooth circles right on the beat.",
        "손목 발목 풀기!",
        "손목 발목! Wrists and ankles!",
        "관절 풀기! Roll wrists and ankles!",
        "손목 발목! Rotate wrists and ankles!",
        "Roll your wrists and ankles!",
        "Warm up wrists and ankles!",
        cadence_type="beat_8x2", default_bpm=110,
        keywords=["손목", "발목", "관절", "털기", "준비운동", "몸풀기"],
        en_only_1="Roll wrists and ankles!",
        en_only_2="Roll your wrists and ankles nicely to warm up!",
        short_en_only_1="Wrists, ankles!",
    ),
    _jr_mv(
        "jr_wu_no_rope_bounce", "stage_1_warmup",
        "줄 없이 제자리 리듬 바운스", "No-Rope Rhythm Bounce",
        "줄 없이 무릎에 힘을 빼고 발끝으로 톡톡 리듬에 맞춰 가볍게 뜁니다!",
        "줄 없이 가볍게 점프! Light bounce on your toes!",
        "발끝으로 톡톡 리듬 바운스해요! Bounce lightly on the balls of your feet.",
        "리듬 바운스! Stay light on your toes and bounce small with soft knees.",
        "No rope yet—stay light on the balls of your feet and bounce small right on the rhythm.",
        "Stay springy on the balls of your feet, keep your jumps low, and lock into the beat.",
        "리듬 바운스!",
        "가볍게 바운스! Light bounce!",
        "제자리 바운스! Bounce on toes!",
        "리듬 바운스! Light toe bounce!",
        "Light bounce on your toes!",
        "Springy toe bounce on the beat!",
        cadence_type="beat_8x4", default_bpm=115,
        keywords=["바운스", "리듬 바운스", "줄 없이", "발끝", "제자리 뛰기", "리듬감"],
        en_only_1="Bounce light on toes!",
        en_only_2="Bounce lightly on your toes right on the beat!",
        short_en_only_1="Light bounce!",
    ),
    _jr_mv(
        "jr_wu_side_swing_l", "stage_1_warmup",
        "한 손 줄 돌리기 리듬 (왼손)", "One-Hand Swing Rhythm (Left)",
        "줄을 반으로 접어 왼손으로 잡고 몸 옆에서 박자에 맞춰 부드럽게 돌립니다!",
        "왼손 줄 돌리기! Hold the rope in your left hand and swing!",
        "왼손으로 줄을 잡고 옆에서 돌려요! Swing the rope on your left side with your wrist.",
        "왼손 줄 돌리기! Use your left wrist to spin the rope smoothly on your side.",
        "Fold your rope in your left hand, spin it with your wrist on your left side, and keep the beat.",
        "Use a snappy left wrist to spin the rope on your left side right in time with the music.",
        "왼손 줄 돌리기!",
        "왼손 돌리기! Left hand spin!",
        "왼손 스윙! Swing left side!",
        "왼손 줄 돌리기! Spin left side!",
        "Spin with your left wrist!",
        "Left-hand side swing on beat!",
        cadence_type="beat_8x2", default_bpm=114,
        keywords=["한손", "한 손", "왼손", "옆돌리기", "줄 돌리기"],
        en_only_1="Left hand! Spin rope!",
        en_only_2="Hold the rope in your left hand and spin it on the beat!",
        short_en_only_1="Left spin!",
    ),
    _jr_mv(
        "jr_wu_side_swing_r", "stage_1_warmup",
        "한 손 줄 돌리기 리듬 (오른손)", "One-Hand Swing Rhythm (Right)",
        "이번엔 오른손으로 줄을 바꿔 잡고 박자에 맞춰 가볍게 돌립니다!",
        "반대쪽 오른손! Switch to your right hand and swing!",
        "오른손으로 바꿔 잡고 똑같이 돌려요! Switch to your right hand and keep the same rhythm.",
        "오른손 줄 돌리기! Switch to your right wrist and match the beat smoothly.",
        "Switch the rope to your right hand and keep spinning smoothly from the wrist on the beat.",
        "Switch hands smoothly—drive the rope with your right wrist right on the rhythm.",
        "오른손 줄 돌리기!",
        "오른손! Right hand spin!",
        "오른손 스윙! Switch right side!",
        "오른손 줄 돌리기! Spin right side!",
        "Switch to your right wrist!",
        "Right-hand side swing on beat!",
        cadence_type="beat_8x2", default_bpm=114,
        keywords=["오른손", "반대쪽 줄 돌리기"],
        en_only_1="Right hand! Spin rope!",
        en_only_2="Switch to your right hand and spin the rope on the beat!",
        short_en_only_1="Right spin!",
    ),
    _jr_mv(
        "jr_wu_knee_bounce", "stage_1_warmup",
        "무릎·어깨 가볍게 풀어주기", "Knee & Shoulder Loosen",
        "손을 무릎에 올리고 가볍게 굽혀 펴며 하체 탄력과 어깨 긴장을 풀어줍니다!",
        "무릎 굽혀펴기! Bend your knees lightly!",
        "무릎을 부드럽게 굽혀 펴며 힘을 빼요! Bend and straighten your knees lightly.",
        "무릎·어깨 풀기! Soften your knees and loosen your shoulders for jumping.",
        "Keep your feet together, bend your knees gently, and shake tension out of your shoulders.",
        "Soften your knees and roll your shoulders loose so your body stays relaxed for jumping.",
        "무릎·어깨 풀기!",
        "무릎 풀기! Bend knees!",
        "무릎 굽혀펴기! Soft knees!",
        "무릎·어깨! Loosen knees and shoulders!",
        "Bend your knees lightly!",
        "Soft knees, relaxed shoulders!",
        cadence_type="beat_8x2", default_bpm=108,
        keywords=["무릎", "어깨", "굽혀펴기"],
        en_only_1="Bend knees lightly!",
        en_only_2="Bend your knees lightly and relax your shoulders!",
        short_en_only_1="Soft knees!",
    ),

    # =========================================================================
    # 2. 기본기 (입문) (stage_2_basics)
    # =========================================================================
    _jr_mv(
        "jr_basic_two_foot", "stage_2_basics",
        "모아 뛰기 (양발 기본 뛰기)", "Two-Foot Basic Bounce",
        "양발을 모으고 팔꿈치는 옆구리에 고정한 채 리듬에 맞춰 낮고 가볍게 뜁니다!",
        "양발 모아 뛰기! Feet together, small jumps!",
        "두 발을 모으고 낮고 가볍게 뛰어요! Keep both feet together and jump low.",
        "양발 모아 뛰기! Feet together, wrists turning, low clean bounces on the beat.",
        "Keep your feet together, tuck your elbows in, and jump just high enough to clear the rope.",
        "Lock in your two-foot bounce—feet glued together, low hops, fast wrists right on the beat.",
        "양발 모아 뛰기!",
        "모아 뛰기! Feet together!",
        "기본 모아뛰기! Two-foot jump!",
        "모아 뛰기! Basic two-foot bounce!",
        "Two-foot bounce, low and light!",
        "Clean two-foot bounce on beat!",
        cadence_type="beat_8x4", default_bpm=118,
        keywords=["모아뛰기", "모아 뛰기", "양발뛰기", "양발 뛰기", "기본 뛰기", "기본뛰기", "앞돌려 뛰기", "앞돌려뛰기", "1단계"],
        en_only_1="Feet together! Jump!",
        en_only_2="Keep both feet together and jump low!",
        short_en_only_1="Two-foot jump!",
    ),
    _jr_mv(
        "jr_basic_jogging", "stage_2_basics",
        "번갈아 뛰기 (구보 뛰기)", "Alternating Jogging Step",
        "가볍게 달리듯 오른발 왼발을 번갈아 넘으며 편안한 리듬으로 뜁니다!",
        "번갈아 뛰기! Jog in place, left and right!",
        "달리듯 한 발씩 번갈아 뛰어요! Jog lightly over the rope, switching feet each beat.",
        "번갈아 뛰기! Easy jogging step—alternate left and right feet smoothly.",
        "Run in place over the rope—alternate your left and right foot lightly on every beat.",
        "Smooth jogging step—stay tall, alternate feet cleanly, and keep your wrists relaxed.",
        "번갈아 뛰기!",
        "구보 뛰기! Jog step!",
        "번갈아 뛰기! Alternate feet!",
        "구보 뛰기! Jogging step!",
        "Alternate feet, jogging step!",
        "Smooth jogging step on beat!",
        cadence_type="beat_8x4", default_bpm=120,
        keywords=["번갈아", "구보", "달리기 뛰기", "조깅", "교차 뛰기", "한발씩"],
        en_only_1="Jog step! Left, right!",
        en_only_2="Jog in place and switch feet on every beat!",
        short_en_only_1="Jog step!",
    ),
    _jr_mv(
        "jr_basic_scissor", "stage_2_basics",
        "앞뒤 벌려 뛰기 (가위 뛰기)", "Forward-Back Scissor Step",
        "가위처럼 왼발과 오른발을 앞뒤로 번갈아 벌리며 리듬감 있게 뜁니다!",
        "앞뒤 벌려 뛰기! Front and back, switch!",
        "발을 앞뒤로 번갈아 벌리며 뛰어요! Step forward and back like scissors on every jump.",
        "앞뒤 벌려 뛰기! Quick scissor steps—switch front and back cleanly.",
        "Use crisp scissor steps—split your feet front and back on each jump without leaning.",
        "Sharp scissor steps—keep your chest tall and switch front and back right on the beat.",
        "앞뒤 벌려 뛰기!",
        "앞뒤 뛰기! Front and back!",
        "가위 뛰기! Scissor step!",
        "앞뒤 벌리기! Scissor jumps!",
        "Front and back scissor step!",
        "Crisp scissor step on beat!",
        cadence_type="beat_8x4", default_bpm=120,
        keywords=["앞뒤", "앞뒤 벌려", "가위뛰기", "가위 뛰기", "시저"],
        en_only_1="Feet front and back!",
        en_only_2="Split your feet front and back on every jump!",
        short_en_only_1="Front, back!",
    ),
    _jr_mv(
        "jr_basic_straddle", "stage_2_basics",
        "좌우 벌려 뛰기 (벌려모아 뛰기)", "Side Straddle (Open & Close)",
        "두 발을 좌우로 벌렸다 모았다 반복하며 박자에 맞춰 경쾌하게 뜁니다!",
        "좌우 벌려 뛰기! Open wide, close together!",
        "다리를 옆으로 벌렸다 모았다 뛰어요! Jump your feet out wide and back together.",
        "좌우 벌려 뛰기! Open wide, snap together—stay right on the rhythm.",
        "Open your feet shoulder-width apart and snap them back together cleanly on every beat.",
        "Clean side straddle—open wide, snap together, and keep those elbows tucked tight.",
        "좌우 벌려 뛰기!",
        "벌려 모아! Open, close!",
        "좌우 뛰기! Out and in!",
        "벌려모아 뛰기! Side straddle!",
        "Side straddle, open and close!",
        "Sharp side straddle on beat!",
        cadence_type="beat_8x4", default_bpm=120,
        keywords=["좌우", "벌려모아", "벌려 모아", "좌우 벌려", "옆으로 벌려", "스트래들"],
        en_only_1="Open wide, close!",
        en_only_2="Jump your feet out wide and back together!",
        short_en_only_1="Open, close!",
    ),
    _jr_mv(
        "jr_basic_four_dir", "stage_2_basics",
        "앞뒤좌우 스텝 뛰기", "Four-Way Straddle Cross",
        "벌리고 모으고 앞뒤로 교차하는 4박자 스텝을 정확하게 연결해 뜁니다!",
        "앞뒤좌우 스텝! Out, in, front, back!",
        "옆으로 벌리고 모으고 앞뒤로 번갈아 뛰어요! Jump out, in, front, and back smoothly.",
        "앞뒤좌우 스텝! Hit out, together, front, and together in a crisp four-beat pattern.",
        "Combine your basics—open wide, jump together, split front-back, and switch smoothly.",
        "Flow through the four-way step—out, in, split, and switch with clean posture.",
        "앞뒤좌우 스텝!",
        "사방 스텝! Out, in, split!",
        "앞뒤좌우! Four-way step!",
        "사방 스텝! Straddle cross!",
        "Four-way straddle cross!",
        "Clean four-way step on beat!",
        cadence_type="beat_8x4", default_bpm=120,
        keywords=["앞뒤좌우", "사방", "십자", "벌리고 모으고 앞뒤"],
        en_only_1="Out, in, front, back!",
        en_only_2="Jump out, together, front, and back on the beat!",
        short_en_only_1="Four-way step!",
    ),
    _jr_mv(
        "jr_basic_skier", "stage_2_basics",
        "스키 점프 (좌우 모아 뛰기)", "Skier Side-to-Side Jump",
        "양발을 붙인 채 스키를 타듯 왼쪽 오른쪽으로 번갈아 이동하며 뜁니다!",
        "스키 점프! Feet together, jump left and right!",
        "두 발을 붙인 채 좌우로 톡톡 뛰어요! Hop side to side with both feet together like skiing.",
        "스키 점프! Keep knees glued together and hop left and right smoothly.",
        "Keep both feet together like a skier and hop cleanly side to side on every beat.",
        "Lock your ankles together and ski side to side with light, quick hops.",
        "좌우 스키 점프!",
        "스키 점프! Left, right hop!",
        "스키 뛰기! Skier jump!",
        "스키 점프! Side-to-side hops!",
        "Skier jumps, side to side!",
        "Quick skier hops on beat!",
        cadence_type="beat_8x4", default_bpm=122,
        keywords=["스키", "좌우 모아", "좌우이동", "옆으로 모아"],
        en_only_1="Hop left and right!",
        en_only_2="Keep feet together and hop left and right!",
        short_en_only_1="Skier hop!",
    ),
    _jr_mv(
        "jr_basic_twist", "stage_2_basics",
        "트위스트 뛰기 (허리 비틀기)", "Bell & Twist Jump",
        "상체는 정면을 보고 골반과 발끝만 좌우로 톡톡 비틀며 경쾌하게 뜁니다!",
        "트위스트 뛰기! Twist your hips left and right!",
        "시선은 앞을 보고 발끝만 좌우로 비틀어 뛰어요! Keep shoulders straight and twist your hips.",
        "트위스트 뛰기! Keep your chest facing front and twist your knees side to side.",
        "Keep your upper body steady facing forward while twisting your hips and toes left and right.",
        "Chest tall to the front—snap those hips left and right cleanly on every beat.",
        "트위스트 뛰기!",
        "트위스트! Twist left, right!",
        "허리 비틀기! Hip twist jump!",
        "트위스트! Twist jump!",
        "Twist your hips left and right!",
        "Crisp hip twist on beat!",
        cadence_type="beat_8x4", default_bpm=122,
        keywords=["트위스트", "비틀기", "허리 비틀", "좌우 비틀"],
        en_only_1="Twist left and right!",
        en_only_2="Keep shoulders front and twist your feet left and right!",
        short_en_only_1="Twist jump!",
    ),
    _jr_mv(
        "jr_basic_one_foot_r", "stage_2_basics",
        "오른발 한 발 뛰기 (외발 뛰기)", "Right-Foot Single Hop",
        "왼발을 살짝 들고 오른발 하나로 균형을 잡으며 가볍게 뜁니다!",
        "오른발 한 발 뛰기! Hop on your right foot!",
        "오른발 하나로 중심 잡고 가볍게 뛰어요! Lift your left foot and hop on your right.",
        "오른발 뛰기! Keep your body upright and bounce lightly on your right foot.",
        "Lift your left foot slightly behind you and balance smoothly with light hops on your right foot.",
        "Steady balance—hop cleanly on your right foot alone without dropping your chest.",
        "오른발 한 발 뛰기!",
        "오른발! Right foot only!",
        "오른발 점프! Right foot hop!",
        "오른발 한 발! Hop on right!",
        "Right-foot single hop!",
        "Balanced right-foot hop!",
        cadence_type="beat_8x2", default_bpm=116,
        keywords=["오른발", "외발", "한발", "한 발"],
        en_only_1="Right foot only! Hop!",
        en_only_2="Lift your left foot and hop lightly on your right foot!",
        short_en_only_1="Right foot!",
    ),
    _jr_mv(
        "jr_basic_one_foot_l", "stage_2_basics",
        "왼발 한 발 뛰기 (외발 뛰기)", "Left-Foot Single Hop",
        "이번엔 발을 바꿔 왼발 하나로 박자에 맞춰 가볍게 뜁니다!",
        "반대쪽 왼발! Switch and hop on your left foot!",
        "왼발로 바꿔서 똑같이 뛰어요! Switch feet and hop lightly on your left foot.",
        "왼발 뛰기! Switch cleanly to your left foot and stay light on your toes.",
        "Switch smoothly to your left foot and maintain the same upright balance and rhythm.",
        "Clean switch—keep your posture tall and bounce lightly on your left foot.",
        "왼발 한 발 뛰기!",
        "왼발! Left foot only!",
        "왼발 점프! Left foot hop!",
        "왼발 한 발! Hop on left!",
        "Left-foot single hop!",
        "Balanced left-foot hop!",
        cadence_type="beat_8x2", default_bpm=116,
        keywords=["왼발", "반대쪽 외발"],
        en_only_1="Left foot only! Hop!",
        en_only_2="Switch feet and hop lightly on your left foot!",
        short_en_only_1="Left foot!",
    ),

    # =========================================================================
    # 3. 응용·연결 (stage_3_applied)
    # =========================================================================
    _jr_mv(
        "jr_app_side_swing_jump", "stage_3_applied",
        "옆으로 흔들어 뛰기 (사이드 스윙)", "Side Swing & Jump",
        "양손을 모아 왼쪽 오른쪽으로 줄을 휘두른 뒤 크게 펼쳐 가볍게 뛰어넘습니다!",
        "옆으로 흔들어 뛰기! Swing left, swing right, jump!",
        "양옆으로 줄을 흔들고 펼쳐서 넘어요! Swing to the side, then open and jump through.",
        "사이드 스윙 점프! Swing left, swing right, open wide and clear the rope.",
        "Swing both hands together to your left and right sides, then open your arms cleanly to jump.",
        "Smooth side swings—cross both wrists left and right, then open wide and jump clean.",
        "사이드 스윙 점프!",
        "흔들어 뛰기! Swing and jump!",
        "사이드 스윙! Side swing jump!",
        "옆으로 흔들어 뛰기! Side swing!",
        "Side swing and jump cleanly!",
        "Crisp side swing and jump!",
        cadence_type="beat_8x4", default_bpm=122,
        keywords=["흔들어 뛰기", "사이드 스윙", "옆으로 흔들", "휘두르기"],
        en_only_1="Swing side, then jump!",
        en_only_2="Swing the rope to your side, then open and jump!",
        short_en_only_1="Side swing!",
    ),
    _jr_mv(
        "jr_app_criss_cross", "stage_3_applied",
        "엇갈려 뛰기 (X자 크로스)", "Criss-Cross Jump",
        "팔을 배 앞에서 크게 X자로 교차하며 줄을 넘고, 다음 박자에 다시 활짝 펴서 뜁니다!",
        "엇갈려 뛰기! Cross your arms like an X, then open!",
        "팔을 X자로 교차했다 펴면서 뛰어요! Cross your arms in front and open back out.",
        "엇갈려 뛰기! Cross your elbows deep across your waist, jump through, and open wide.",
        "Cross your arms deep in front of your waist on the beat, clear the loop, and uncross smoothly.",
        "Snap those elbows deep into an X-cross, clear the rope cleanly, and open right back up.",
        "X자 엇갈려 뛰기!",
        "엇갈려 뛰기! Criss-cross!",
        "크로스 뛰기! Cross and open!",
        "X자 크로스! Criss-cross jump!",
        "Criss-cross, cross and open!",
        "Sharp criss-cross on beat!",
        cadence_type="beat_8x4", default_bpm=124,
        keywords=["엇갈려", "크로스", "x자", "엑스자", "교차 뛰기", "교차"],
        en_only_1="Cross arms, then open!",
        en_only_2="Cross your arms like an X, jump, and open!",
        short_en_only_1="Criss-cross!",
    ),
    _jr_mv(
        "jr_app_backward", "stage_3_applied",
        "뒤로 돌려 뛰기", "Backward Basic Jump",
        "손목을 뒤로 돌리며 줄이 앞에서 뒤로 넘어가게 리듬을 맞춰 뜁니다!",
        "뒤로 돌려 뛰기! Spin the rope backward!",
        "줄을 뒤로 돌리며 차분히 뛰어요! Turn your wrists backward and jump when you see the rope.",
        "뒤로 돌려 뛰기! Spin the rope backward and keep your elbows tucked in.",
        "Reverse your wrist circles to spin the rope backward while keeping steady, low bounces.",
        "Keep your chest tall and drive steady backward wrist circles on every beat.",
        "뒤로 돌려 뛰기!",
        "뒤로 뛰기! Backward jump!",
        "뒤돌려 뛰기! Spin backward!",
        "뒤로 돌려 뛰기! Backward bounce!",
        "Spin backward, keep it steady!",
        "Clean backward bounce on beat!",
        cadence_type="beat_8x4", default_bpm=118,
        keywords=["뒤로", "뒤돌려", "뒤로 돌", "백워드"],
        en_only_1="Spin rope backward!",
        en_only_2="Spin the rope backward and jump steady!",
        short_en_only_1="Backward jump!",
    ),
    _jr_mv(
        "jr_app_high_knee", "stage_3_applied",
        "무릎 올려 뛰기 (하이니)", "High Knee Jump",
        "무릎을 배꼽 높이까지 번갈아 힘차게 들어 올리며 경쾌하게 뜁니다!",
        "무릎 올려 뛰기! Knees up high!",
        "무릎을 배꼽까지 높게 올려 뛰어요! Drive your knees up high as you jump.",
        "무릎 올려 뛰기! High knees—lift each knee up to waist height on the beat.",
        "Drive your knees up cleanly toward waist height on each step while keeping fast wrists.",
        "Explosive high knees—keep your torso tall and pump each knee up on the rhythm.",
        "무릎 올려 뛰기!",
        "무릎 높게! Knees up!",
        "하이니 뛰기! High knees!",
        "무릎 올려 뛰기! High knee jump!",
        "High knees, drive them up!",
        "Fast high knees on beat!",
        cadence_type="beat_8x4", default_bpm=126,
        needs_recovery=True,
        keywords=["무릎 올려", "하이니", "높이 들어", "무릎들기"],
        en_only_1="Knees up high! Jump!",
        en_only_2="Lift your knees up high as you jump on the beat!",
        short_en_only_1="High knees!",
    ),
    _jr_mv(
        "jr_app_heel_toe", "stage_3_applied",
        "발뒤꿈치 찍기 (힐토 스텝)", "Heel-Toe Step",
        "한 발씩 앞으로 발뒤꿈치와 발끝을 번갈아 톡톡 찍으며 스텝 리듬을 살려 뜁니다!",
        "힐토 스텝! Heel forward, tap your toe!",
        "발뒤꿈치를 앞으로 톡 찍으며 리듬을 타요! Tap your heel forward, then switch feet.",
        "힐토 스텝! Alternate heel taps forward cleanly while keeping the rope steady.",
        "Tap your heel lightly in front on every beat and switch smoothly from left to right.",
        "Sharp heel-toe footwork—stay light on the standing foot and tap cleanly on the beat.",
        "힐토 스텝!",
        "힐토! Tap your heel!",
        "뒤꿈치 찍기! Heel-toe step!",
        "힐토 스텝! Heel-toe footwork!",
        "Heel-toe step on the beat!",
        "Crisp heel-toe footwork!",
        cadence_type="beat_8x4", default_bpm=122,
        keywords=["힐토", "뒤꿈치", "발뒤꿈치", "발끝 찍기"],
        en_only_1="Tap heel left, right!",
        en_only_2="Tap your heel forward on every jump!",
        short_en_only_1="Heel-toe!",
    ),
    _jr_mv(
        "jr_app_combo_32", "stage_3_applied",
        "32박자 기본 연결 작품 루틴", "32-Beat Routine Flow",
        "모아 뛰기, 구보 뛰기, 좌우 벌려 뛰기, 앞뒤 뛰기를 각각 8박자씩 끊어지지 않게 연결합니다!",
        "32박자 연결! Two-foot, jog, wide, and split!",
        "모아뛰기, 구보, 좌우, 앞뒤를 8박자씩 이어서 뛰어요! Link four basic steps for 32 beats.",
        "32박자 연결 루틴! Two-foot, jog, straddle, and scissor—8 beats each without stopping.",
        "Link all four patterns smoothly—two-foot, jogging, straddle, and scissor—eight counts each!",
        "Full 32-count flow—transition cleanly between two-foot, jog, straddle, and scissor every eight!",
        "32박자 연결 루틴!",
        "32박자! Four steps in a row!",
        "연결 루틴! 32-beat flow!",
        "32박자 연결! Link four steps!",
        "32-beat routine flow, smooth!",
        "32-beat choreography flow!",
        cadence_type="beat_8x4", default_bpm=124,
        keywords=["작품", "연결", "콤비", "32박자", "루틴", "안무", "음악작품"],
        en_only_1="Four steps! Keep jumping!",
        en_only_2="Link four steps together for thirty-two beats!",
        short_en_only_1="Routine flow!",
    ),

    # =========================================================================
    # 4. 고난도·스피드 (stage_4_advanced)
    # =========================================================================
    _jr_mv(
        "jr_adv_double_under", "stage_4_advanced",
        "2단 뛰기 (쌩쌩이 · 10회)", "Double Unders (10 Reps)",
        "점프를 평소보다 높게 뜨고 손목을 두 번 빠르게 돌려 2단 뛰기 10회를 힘차게 성공시킵니다!",
        "2단 뛰기 10회! Jump higher, spin twice fast!",
        "높이 뛰어 손목을 빠르게 두 번 돌려요! Jump high and whip your wrists twice per jump!",
        "2단 뛰기 10회! Tall jump, fast double wrist snap—let's hit ten clean reps!",
        "Jump tall with straight legs, whip your wrists twice on every jump, and hit ten double unders!",
        "Explosive double unders—stay tall in the air, snap fast wrists twice, and power through ten!",
        "2단 뛰기 10회!",
        "2단 뛰기! Double unders!",
        "쌩쌩이 10회! Ten double unders!",
        "2단 뛰기 10회! Ten double unders!",
        "Ten double unders, fast wrists!",
        "Ten crisp double unders!",
        cadence_type="reps_10", default_bpm=134,
        needs_recovery=True,
        keywords=["2단", "이중뛰기", "이중 뛰기", "쌩쌩이", "더블언더", "더블 언더"],
        en_only_1="Jump high! Spin twice!",
        en_only_2="Jump higher and spin your wrists twice fast!",
        short_en_only_1="Double unders!",
    ),
    _jr_mv(
        "jr_adv_cross_double", "stage_4_advanced",
        "2단 엇갈려 뛰기 (10회)", "Criss-Cross Double Under",
        "첫 회전은 11자로, 두 번째 회전은 팔을 X자로 교차하는 2단 엇갈려 뛰기 10회에 도전합니다!",
        "2단 엇갈려 뛰기! Open then cross in the air!",
        "공중에서 펴고 엇갈려 넘어요! Spin once open, cross your arms on the second spin!",
        "2단 엇갈려 뛰기! Jump high, open first and snap into an X-cross before landing!",
        "Power up tall, clear the first pass open, and snap your arms into a crisp cross before landing!",
        "High jump, open first, then snap deep into an X-cross on the second pass—ten strong reps!",
        "2단 엇갈려 뛰기!",
        "2단 크로스! Cross double!",
        "2단 엇갈리기! Cross double under!",
        "2단 크로스! Criss-cross double!",
        "Criss-cross double unders!",
        "Explosive cross double unders!",
        cadence_type="reps_10", default_bpm=134,
        needs_recovery=True,
        keywords=["2단 엇갈려", "이중엇갈려", "2단 크로스", "엇갈려 2단"],
        en_only_1="Jump high! Open and cross!",
        en_only_2="Jump high, open first, then cross your arms!",
        short_en_only_1="Cross double!",
    ),
    _jr_mv(
        "jr_adv_speed_30s", "stage_4_advanced",
        "30초 스피드 측정 (급수·기록전)", "30-Second Speed Test",
        "지금부터 30초 스피드 줄넘기 측정을 시작합니다! 휘슬 소리에 맞춰 최고 속도로 뛰어 개수를 세어 보세요!",
        "30초 스피드 측정! Jump as fast as you can for 30 seconds!",
        "30초 동안 최고 스피드로 뛰어요! Count every jump for thirty seconds—watch the whistle!",
        "30초 스피드 측정! Fast feet, tight elbows—count every jump on the whistle!",
        "Thirty-second speed test! Keep your jumps ultra low, spin fast from your wrists, and count every step!",
        "Thirty-second speed sprint! Stay low, pump rapid wrists, and push your pace until the final whistle!",
        "30초 스피드 측정!",
        "30초 스피드! 30-second speed!",
        "30초 측정! 30-second speed test!",
        "30초 스피드! 30-second sprint!",
        "30-second speed test!",
        "30-second all-out speed test!",
        cadence_type="speed_30s", default_bpm=142,
        needs_recovery=True,
        keywords=["30초", "스피드", "기록", "측정", "급수", "빨리뛰기", "속도"],
        en_only_1="Fast feet! Thirty seconds!",
        en_only_2="Jump as fast as you can for thirty seconds!",
        short_en_only_1="30s speed!",
    ),
    _jr_mv(
        "jr_adv_speed_60s", "stage_4_advanced",
        "60초 지구력 스피드 측정", "60-Second Endurance Sprint",
        "1분(60초) 동안 지치지 않고 일정한 고속 페이스를 유지하며 끝까지 도전합니다!",
        "60초 스피드 도전! Keep a fast, steady pace for one full minute!",
        "60초 동안 포기하지 말고 끝까지 뛰어요! Hold a fast rhythm for sixty full seconds!",
        "60초 지구력 측정! Stay relaxed, breathe evenly, and hold your speed for one minute!",
        "Sixty-second endurance sprint! Keep your breathing steady and hold a strong cadence until the whistle!",
        "Full sixty-second endurance challenge! Relax your shoulders, breathe steadily, and finish strong!",
        "60초 스피드 측정!",
        "60초 도전! 60-second sprint!",
        "1분 측정! One-minute speed test!",
        "60초 지구력! 60-second sprint!",
        "60-second endurance test!",
        "60-second endurance sprint!",
        cadence_type="speed_60s", default_bpm=138,
        needs_recovery=True,
        keywords=["60초", "1분", "지구력", "오래뛰기"],
        en_only_1="Fast and steady! One minute!",
        en_only_2="Keep a fast steady pace for sixty seconds!",
        short_en_only_1="60s sprint!",
    ),

    # =========================================================================
    # 5. 마무리 스트레칭 (stage_5_cooldown)
    # =========================================================================
    _jr_mv(
        "jr_cool_calf_l", "stage_5_cooldown",
        "왼쪽 종아리·아킬레스 늘리기", "Left Calf & Achilles Stretch",
        "줄을 내려놓고 오른발을 앞으로 내딛은 뒤 왼쪽 뒤꿈치를 바닥에 꼭 눌러 종아리를 늘립니다!",
        "왼쪽 종아리 늘리기! Step right foot forward, press left heel down!",
        "오른발 앞으로 내딛고 왼발 뒤꿈치를 바닥에 붙여요! Step forward and press your left heel down.",
        "왼쪽 종아리 스트레칭! Right foot forward, keep your back leg straight and press left heel down.",
        "Step your right foot forward, bend your front knee, and press your left heel firmly into the floor.",
        "Lunge forward onto your right leg and anchor your left heel flat to stretch the calf deeply.",
        "왼쪽 종아리 늘리기!",
        "왼다리 늘리기! Left calf stretch!",
        "왼쪽 종아리! Press left heel down!",
        "왼쪽 종아리! Left calf stretch!",
        "Left calf stretch, hold!",
        "Deep left calf stretch, hold!",
        cadence_type="hold_15s", default_bpm=95,
        keywords=["종아리", "아킬레스", "왼쪽 종아리", "쿨다운"],
        en_only_1="Left heel down! Hold!",
        en_only_2="Step forward and press your left heel down!",
        short_en_only_1="Left calf!",
    ),
    _jr_mv(
        "jr_cool_calf_r", "stage_5_cooldown",
        "오른쪽 종아리·아킬레스 늘리기", "Right Calf & Achilles Stretch",
        "반대쪽 발을 바꿔 왼발을 앞으로 두고 오른쪽 뒤꿈치를 바닥에 꼭 눌러줍니다!",
        "반대쪽 오른쪽! Switch legs, press right heel down!",
        "발을 바꿔서 오른쪽 종아리를 늘려요! Switch legs and press your right heel down.",
        "오른쪽 종아리 스트레칭! Left foot forward, press your right heel flat and hold.",
        "Switch sides smoothly—left knee bent forward, right heel pressed firmly into the floor.",
        "Switch legs and drive your right heel flat into the floor while keeping steady breathing.",
        "오른쪽 종아리 늘리기!",
        "반대쪽! The other side!",
        "오른쪽 종아리! Press right heel!",
        "오른쪽 종아리! Right calf stretch!",
        "Right calf stretch, hold!",
        "Deep right calf stretch, hold!",
        cadence_type="hold_15s", default_bpm=95,
        keywords=["오른쪽 종아리", "반대쪽 종아리"],
        en_only_1="Other side! Right heel down!",
        en_only_2="Switch legs and press your right heel down!",
        short_en_only_1="Right calf!",
    ),
    _jr_mv(
        "jr_cool_ankle_sit", "stage_5_cooldown",
        "앉아서 발목·발등 풀기", "Seated Ankle & Toe Stretch",
        "매트에 앉아 두 다리를 앞으로 펴고 발목을 크게 돌린 뒤 발끝을 몸 쪽으로 당깁니다!",
        "앉아서 발목 풀기! Sit down, roll ankles and pull toes back!",
        "앉아서 발목을 돌리고 발끝을 몸 쪽으로 당겨요! Sit down, roll your ankles and pull toes back.",
        "앉아서 발목·발등 풀기! Sit with legs straight, roll both ankles and pull toes toward you.",
        "Sit down with both legs extended, circle your ankles smoothly, then flex your toes back toward you.",
        "Take a seat, extend both legs, roll your ankles wide, and pull your toes back to release tension.",
        "앉아서 발목 풀기!",
        "앉아서 발목! Roll ankles!",
        "발끝 당기기! Pull toes back!",
        "발목 풀기! Ankle and toe stretch!",
        "Seated ankle and toe stretch!",
        "Seated ankle release!",
        cadence_type="beat_8x2", default_bpm=95,
        keywords=["앉아서 발목", "발등", "발끝", "앉아 발목"],
        en_only_1="Sit down. Roll ankles!",
        en_only_2="Sit down, roll your ankles, and pull your toes back!",
        short_en_only_1="Roll ankles!",
    ),
    _jr_mv(
        "jr_cool_hamstring", "stage_5_cooldown",
        "햄스트링·다리 뒤쪽 깊게 숙이기", "Seated Hamstring Fold",
        "무릎을 쭉 편 상태에서 상체를 앞으로 천천히 숙여 종아리와 허벅지 뒤쪽을 시원하게 이완합니다!",
        "앞으로 숙이기! Keep knees straight and reach for your toes!",
        "무릎을 펴고 상체를 앞으로 천천히 숙여요! Keep knees straight and reach forward gently.",
        "다리 뒤쪽 숙이기! Keep knees flat, breathe out, and reach toward your toes.",
        "Keep both knees straight, exhale slowly, and reach smoothly toward your toes to lengthen your hamstrings.",
        "Exhale gently and fold forward over straight legs, feeling a clean stretch down the calves and hamstrings.",
        "다리 뒤쪽 스트레칭!",
        "앞으로 숙이기! Touch toes!",
        "다리 숙이기! Reach forward!",
        "햄스트링 늘리기! Reach toes!",
        "Seated hamstring fold, hold!",
        "Deep hamstring release, hold!",
        cadence_type="hold_15s", default_bpm=92,
        keywords=["햄스트링", "숙이기", "다리 뒤", "유연성"],
        en_only_1="Knees straight! Touch toes!",
        en_only_2="Keep your knees straight and reach for your toes!",
        short_en_only_1="Touch toes!",
    ),
    _jr_mv(
        "jr_cool_arm_wrist", "stage_5_cooldown",
        "어깨·팔뚝·손목 이완 스트레칭", "Arm & Wrist Cool-Down",
        "한 팔을 가슴 앞으로 당겨 어깨를 풀고, 손가락을 몸 쪽으로 당겨 손목 피로를 풀어줍니다!",
        "팔과 손목 풀기! Pull arm across chest and stretch your wrist!",
        "팔을 가슴 앞으로 당기고 손목도 시원하게 풀어요! Cross one arm over and stretch your wrist.",
        "팔·손목 이완! Pull one arm across your chest, then stretch your wrist fingers back.",
        "Bring one arm gently across your chest to release the shoulder, then stretch your wrist and forearm.",
        "Release shoulder and wrist tension—cross one arm across your chest, then extend the wrist gently.",
        "팔·손목 이완!",
        "팔·손목 풀기! Arm and wrist!",
        "어깨·손목! Cross arm, stretch wrist!",
        "팔·손목 이완! Shoulder and wrist!",
        "Arm and wrist stretch, hold!",
        "Shoulder and wrist release!",
        cadence_type="hold_15s", default_bpm=92,
        keywords=["팔뚝", "어깨 이완", "손목 이완", "팔 스트레칭"],
        en_only_1="Pull arm! Stretch wrist!",
        en_only_2="Pull one arm across your chest and stretch your wrist!",
        short_en_only_1="Arm, wrist!",
    ),
    _jr_mv(
        "jr_cool_breathing", "stage_5_cooldown",
        "심호흡 정리 및 마무리", "Deep Breathing & Cool-Down",
        "두 팔을 크게 들어 코로 깊게 들이마시고... 입으로 천천히 내쉬며 호흡을 가다듬습니다!",
        "심호흡 정리! Arms up, breathe in! Arms down, breathe out!",
        "크게 숨 들이마시고 천천히 내쉬어요! Big breath in as arms go up, breathe out slow.",
        "심호흡 마무리! Raise both arms wide, inhale deep, and exhale slowly to cool down.",
        "Stand tall, sweep both arms overhead with a deep breath in, and lower gently as you exhale.",
        "Finish strong and calm—big arms overhead, deep inhale through the nose, long slow exhale.",
        "심호흡 마무리!",
        "심호흡! Breathe in, out!",
        "숨고르기! Deep breath!",
        "심호흡 정리! Deep breathing!",
        "Deep breathing cool-down!",
        "Deep breathing finish!",
        cadence_type="breathing", default_bpm=90,
        keywords=["심호흡", "호흡 정리", "마무리 호흡", "숨고르기"],
        en_only_1="Arms up, breathe in, out!",
        en_only_2="Raise your arms, breathe in deep, and breathe out slow!",
        short_en_only_1="Breathe in, out!",
    ),
    # =========================================================================
    # 6. 급수줄넘기 연습 루틴 (화요일 도장 현장 실전 대본)
    # =========================================================================
    _jr_mv(
        "jr_tue_grade_1", "stage_tue_1",
        "급수 1번 연습 (1분 30초)", "Grade Practice #1 (1m 30s)",
        "급수 1번 시작!",
        "급수 1번 시작! Grade one, start!",
        "급수 1번 시작! First grade target, begin!",
        "급수 1번 연습 시작! Focus on your first target, go!",
        "Grade one practice! Begin!",
        "First grade practice target! Focus and begin!",
        "급수 1번 시작!",
        "급수 1번! Grade one!",
        "급수 1번! Start!",
        "급수 1번 시작! Grade one go!",
        "Grade one, start!",
        "First target, begin!",
        cadence_type="practice_90s", default_bpm=118,
        keywords=["급수 1번", "급수1번"],
        en_only_1="Grade one, start!",
        en_only_2="First grade target! Start jumping!",
        short_en_only_1="Grade one!",
    ),
    _jr_mv(
        "jr_tue_rest_1", "stage_tue_1",
        "1차 휴식 (1분)", "Rest Break #1 (1m)",
        "바로! 휴식입니다. 자기 자리에 앉아서 휴식해 주세요.",
        "바로! 휴식! Sit in your spot and rest!",
        "바로 휴식입니다! 자기 자리에 앉아서 쉬어요! Have a seat and rest!",
        "바로! 휴식입니다! 자기 자리에 앉아서 숨을 고르세요! Sit at your spot and rest.",
        "Stop and rest! Have a seat in your spot and relax.",
        "Time! Rest break now—sit comfortably in your own spot.",
        "바로! 휴식!",
        "바로 휴식! Sit and rest!",
        "휴식! Sit in your spot!",
        "휴식 시간! Sit and rest!",
        "Sit down and rest!",
        "Rest break! Sit in your spot!",
        cadence_type="rest_60s", default_bpm=100,
        keywords=["휴식 1", "자리에 앉아서 휴식"],
        en_only_1="Stop! Sit and rest!",
        en_only_2="Rest break! Sit in your spot and rest!",
        short_en_only_1="Rest!",
    ),
    _jr_mv(
        "jr_tue_grade_2", "stage_tue_1",
        "급수 2번 연습 (1분 30초)", "Grade Practice #2 (1m 30s)",
        "급수 2번 시작!",
        "급수 2번 시작! Grade two, start!",
        "급수 2번 시작! Second grade target, begin!",
        "급수 2번 연습 시작! Steady pace for target two, go!",
        "Grade two practice! Begin!",
        "Second grade practice target! Stay steady and begin!",
        "급수 2번 시작!",
        "급수 2번! Grade two!",
        "급수 2번! Start!",
        "급수 2번 시작! Grade two go!",
        "Grade two, start!",
        "Second target, begin!",
        cadence_type="practice_90s", default_bpm=118,
        keywords=["급수 2번", "급수2번"],
        en_only_1="Grade two, start!",
        en_only_2="Second grade target! Start jumping!",
        short_en_only_1="Grade two!",
    ),
    _jr_mv(
        "jr_tue_rest_2", "stage_tue_1",
        "2차 휴식 (1분)", "Rest Break #2 (1m)",
        "바로! 휴식입니다. 자기 자리에 앉아서 휴식해 주세요.",
        "바로! 휴식! Sit in your spot and rest!",
        "바로 휴식입니다! 자기 자리에 앉아서 쉬어요! Have a seat and rest!",
        "바로! 휴식입니다! 자기 자리에 앉아서 숨을 고르세요! Sit at your spot and rest.",
        "Stop and rest! Have a seat in your spot and catch your breath.",
        "Time! Second rest break—sit calmly in your spot and breathe.",
        "바로! 휴식!",
        "바로 휴식! Sit and rest!",
        "휴식! Sit in your spot!",
        "휴식 시간! Sit and rest!",
        "Sit down and rest!",
        "Rest break! Sit in your spot!",
        cadence_type="rest_60s", default_bpm=100,
        keywords=["휴식 2"],
        en_only_1="Stop! Sit and rest!",
        en_only_2="Rest break! Sit in your spot and catch your breath!",
        short_en_only_1="Rest!",
    ),
    _jr_mv(
        "jr_tue_grade_3", "stage_tue_1",
        "급수 3번 연습 (1분 30초)", "Grade Practice #3 (1m 30s)",
        "급수 3번 시작!",
        "급수 3번 시작! Grade three, start!",
        "급수 3번 시작! Third grade target, begin!",
        "급수 3번 연습 시작! Give your best on target three, go!",
        "Grade three practice! Begin!",
        "Third grade practice target! Focus up and begin!",
        "급수 3번 시작!",
        "급수 3번! Grade three!",
        "급수 3번! Start!",
        "급수 3번 시작! Grade three go!",
        "Grade three, start!",
        "Third target, begin!",
        cadence_type="practice_90s", default_bpm=118,
        keywords=["급수 3번", "급수3번"],
        en_only_1="Grade three, start!",
        en_only_2="Third grade target! Start jumping!",
        short_en_only_1="Grade three!",
    ),
    _jr_mv(
        "jr_tue_rest_3", "stage_tue_1",
        "3차 휴식 (1분)", "Rest Break #3 (1m)",
        "바로! 휴식입니다. 자기 자리에 앉아서 휴식해 주세요.",
        "바로! 휴식! Sit in your spot and rest!",
        "바로 휴식입니다! 자기 자리에 앉아서 쉬어요! Have a seat and rest!",
        "바로! 휴식입니다! 자기 자리에 앉아서 숨을 고르세요! Sit at your spot and rest.",
        "Stop and rest! Have a seat in your spot and recover.",
        "Time! Take your third rest—sit comfortably in your spot.",
        "바로! 휴식!",
        "바로 휴식! Sit and rest!",
        "휴식! Sit in your spot!",
        "휴식 시간! Sit and rest!",
        "Sit down and rest!",
        "Rest break! Sit in your spot!",
        cadence_type="rest_60s", default_bpm=100,
        keywords=["휴식 3"],
        en_only_1="Stop! Sit and rest!",
        en_only_2="Rest break! Sit in your spot and recover!",
        short_en_only_1="Rest!",
    ),
    _jr_mv(
        "jr_tue_save_goal", "stage_tue_2",
        "다음 주 목표 저장 안내", "Save Next Week's Goal",
        "목표를 이룬 친구들은 다음 주의 목표를 머릿속에 저장해 주세요.",
        "목표 이룬 친구들, 다음 주 목표 저장! Remember your goal for next week!",
        "목표를 이뤘다면 다음 주 목표를 머릿속에 꼭 저장해 주세요! Lock next week's goal in your mind!",
        "목표 달성 친구들은 다음 주 목표를 기억해 주세요! Keep your next week goal in mind!",
        "If you met your goal, lock your goal for next week in your mind!",
        "If you achieved today's target, save your new goal for next week right in your mind!",
        "다음 주 목표 머릿속에 저장!",
        "목표 저장! Save your next goal!",
        "목표 기억! Lock your goal!",
        "다음 주 목표 저장! Save next goal!",
        "Remember your goal for next week!",
        "Lock in next week's goal!",
        cadence_type="cue_only", default_bpm=100, wait_after_sec=2.0,
        keywords=["목표를 이룬", "머릿속에 저장", "다음주의 목표"],
        en_only_1="Remember your next goal!",
        en_only_2="If you hit your goal, remember your new goal for next week!",
        short_en_only_1="Save your goal!",
    ),
    _jr_mv(
        "jr_tue_free_practice", "stage_tue_2",
        "부족한 부분 집중 자유연습 (1분 30초)", "Focused Free Practice (1m 30s)",
        "자유연습 시간을 드리겠습니다. 자신의 급수줄넘기 중 안 되는 부분을 집중 연습해 주세요. 시작!",
        "자유연습 시작! Practice your hardest skill right now!",
        "자유연습 시간입니다! 안 되는 부분을 집중해서 연습하세요! Focus on the part you need most. Begin!",
        "자유연습 시작! 부족한 동작을 집중 연습하세요! Free practice—work on your tricky skill now!",
        "Free practice time! Focus on the skill you want to improve most. Begin!",
        "Time for focused free practice! Drill the exact grade skill you find trickiest—ready, begin!",
        "자유연습 시작!",
        "자유연습! Free practice!",
        "집중 자유연습! Drill your weak spot!",
        "자유연습 시작! Free practice go!",
        "Free practice time! Begin!",
        "Drill your tricky skill!",
        cadence_type="practice_90s", default_bpm=118,
        keywords=["자유연습", "안되는 부분", "집중 연습"],
        en_only_1="Free practice time! Go!",
        en_only_2="Free practice! Work on your hardest jump rope skill!",
        short_en_only_1="Free practice!",
    ),
    _jr_mv(
        "jr_tue_rest_4", "stage_tue_2",
        "4차 휴식 (1분)", "Rest Break #4 (1m)",
        "바로! 휴식입니다. 자기 자리에 앉아서 휴식해 주세요.",
        "바로! 휴식! Sit in your spot and rest!",
        "바로 휴식입니다! 자기 자리에 앉아서 쉬어요! Have a seat and rest!",
        "바로! 휴식입니다! 자기 자리에 앉아서 숨을 고르세요! Sit at your spot and rest.",
        "Stop and rest! Sit in your spot and get ready for the final round.",
        "Time! Final rest before our last practice round—sit in your spot and breathe.",
        "바로! 휴식!",
        "바로 휴식! Sit and rest!",
        "휴식! Sit in your spot!",
        "휴식 시간! Sit and rest!",
        "Sit and rest for the last round!",
        "Rest break before final round!",
        cadence_type="rest_60s", default_bpm=100,
        keywords=["휴식 4"],
        en_only_1="Stop! Sit and rest!",
        en_only_2="Rest break! Sit in your spot before the final round!",
        short_en_only_1="Rest!",
    ),
    _jr_mv(
        "jr_tue_final_practice", "stage_tue_3",
        "마지막 자율 선택 연습 (1분 30초)", "Final Choice Practice (1m 30s)",
        "마지막 연습 시간입니다. 방금과 같은 줄넘기를 연습해도 되며 다른 번호의 급수줄넘기를 연습하는 시간을 드리겠습니다. 준비, 시작!",
        "마지막 연습 시작! Same skill or a new grade skill—begin!",
        "마지막 연습 시간입니다! 같은 동작이나 다른 급수 동작을 자유롭게 연습하세요! Final practice—same skill or another grade! Ready, go!",
        "마지막 연습! 방금 동작 또는 다른 급수 줄넘기를 연습하세요! Last practice round—choose your grade skill and begin!",
        "Final practice time! Practice the same skill or try another grade skill—ready, begin!",
        "This is your final practice round! Stick with the same skill or challenge another grade level—ready, begin!",
        "마지막 연습 시작!",
        "마지막 연습! Final practice!",
        "마지막 연습! Pick your skill!",
        "마지막 연습 시작! Final round go!",
        "Final practice! Ready, begin!",
        "Choose your skill and go!",
        cadence_type="practice_90s", default_bpm=118,
        keywords=["마지막 연습", "다른 번호", "방금과 같은"],
        en_only_1="Final practice! Ready, go!",
        en_only_2="Final practice round! Same skill or another grade—begin!",
        short_en_only_1="Final practice!",
    ),
]


JR_PRESETS: Dict[str, Dict[str, Any]] = {
    "jr_full_standard": {
        "name_kr": "🪢 [표준 풀코스] 줄잡기 ➔ 몸풀기 ➔ 기본기 ➔ 응용 ➔ 마무리 (120 BPM)",
        "description_kr": "줄 길이 점검·손목/발목 몸풀기·기본기 7종·응용 스텝·종아리 스트레칭까지 표준 수업 전체",
        "stages": [
            "stage_0_setup",
            "stage_1_warmup",
            "stage_2_basics",
            "stage_3_applied",
            "stage_5_cooldown",
        ],
        "movement_ids": [
            "jr_setup_length", "jr_setup_posture",
            "jr_wu_wrist_ankle", "jr_wu_no_rope_bounce", "jr_wu_side_swing_l", "jr_wu_side_swing_r",
            "jr_basic_two_foot", "jr_basic_jogging", "jr_basic_scissor", "jr_basic_straddle",
            "jr_basic_skier", "jr_basic_twist", "jr_basic_one_foot_r", "jr_basic_one_foot_l",
            "jr_app_side_swing_jump", "jr_app_criss_cross", "jr_app_combo_32",
            "jr_cool_calf_l", "jr_cool_calf_r", "jr_cool_breathing",
        ],
        "default_bpm": 120,
    },
    "jr_beginner": {
        "name_kr": "🌱 [입문·유치부] 줄잡기 + 몸풀기 + 기본기 입문 (108 BPM)",
        "description_kr": "초보·유치부 눈높이에 맞춰 여유로운 108 BPM으로 줄잡기부터 기본 스텝만 차근차근 진행",
        "stages": ["stage_0_setup", "stage_1_warmup", "stage_2_basics", "stage_5_cooldown"],
        "movement_ids": [
            "jr_setup_length", "jr_setup_posture",
            "jr_wu_wrist_ankle", "jr_wu_no_rope_bounce", "jr_wu_knee_bounce",
            "jr_basic_two_foot", "jr_basic_jogging", "jr_basic_scissor", "jr_basic_straddle",
            "jr_cool_calf_l", "jr_cool_calf_r", "jr_cool_breathing",
        ],
        "default_bpm": 108,
    },
    "jr_music_flow": {
        "name_kr": "🎵 [음악줄넘기 작품] 8박자 32비트 리듬 연결 루틴 (124 BPM)",
        "description_kr": "신나는 124 BPM 리듬에 맞춰 기본기 ➔ 사이드스윙·크로스 ➔ 32박자 작품까지 논스톱 연결",
        "stages": ["stage_1_warmup", "stage_2_basics", "stage_3_applied", "stage_5_cooldown"],
        "movement_ids": [
            "jr_wu_no_rope_bounce", "jr_wu_side_swing_l", "jr_wu_side_swing_r",
            "jr_basic_two_foot", "jr_basic_jogging", "jr_basic_four_dir", "jr_basic_skier", "jr_basic_twist",
            "jr_app_side_swing_jump", "jr_app_criss_cross", "jr_app_heel_toe", "jr_app_combo_32",
            "jr_cool_calf_l", "jr_cool_calf_r", "jr_cool_arm_wrist", "jr_cool_breathing",
        ],
        "default_bpm": 124,
    },
    "jr_speed_grade": {
        "name_kr": "🔥 [급수·스피드 측정] 2단뛰기 + 30초·60초 측정 (134 BPM)",
        "description_kr": "2단 뛰기·2단 엇갈리기·30초/60초 휘슬 스피드 측정과 고강도 후 종아리 풀기 집중",
        "stages": ["stage_1_warmup", "stage_3_applied", "stage_4_advanced", "stage_5_cooldown"],
        "movement_ids": [
            "jr_wu_wrist_ankle", "jr_wu_no_rope_bounce",
            "jr_app_high_knee",
            "jr_adv_double_under", "jr_adv_cross_double", "jr_adv_speed_30s", "jr_adv_speed_60s",
            "jr_cool_calf_l", "jr_cool_calf_r", "jr_cool_ankle_sit", "jr_cool_hamstring", "jr_cool_breathing",
        ],
        "default_bpm": 134,
    },
    "jr_quick_5min": {
        "name_kr": "⚡ [5분 쾌속 수업] 몸풀기 + 핵심 기본기 + 마무리 (118 BPM)",
        "description_kr": "수업 전후 5분 내외로 손목·발목 몸풀기와 핵심 기본기 4종, 종아리 스트레칭만 빠르게 진행",
        "stages": ["stage_1_warmup", "stage_2_basics", "stage_5_cooldown"],
        "movement_ids": [
            "jr_wu_wrist_ankle", "jr_wu_no_rope_bounce",
            "jr_basic_two_foot", "jr_basic_jogging", "jr_basic_scissor", "jr_basic_straddle",
            "jr_cool_calf_l", "jr_cool_calf_r", "jr_cool_breathing",
        ],
        "default_bpm": 118,
    },
    "jr_tuesday_grade_practice": {
        "name_kr": "🏆 [급수줄넘기 연습 · 화요일] 목표 1~3번 + 자유연습 + 마무리 (1분30초·휴식1분)",
        "description_kr": "화요일 급수줄넘기 실전 대본 (1분30초 연습 × 5 + 1분 휴식 × 4 + 시작/목표저장/마무리 안내 자동 타이머)",
        "custom_stages": [
            {"id": "stage_tue_1", "title": "1. 급수 목표 이루기 (1~3번)", "folder": "01_급수목표연습", "default_bpm": 118},
            {"id": "stage_tue_2", "title": "2. 목표 저장 · 집중 자유연습", "folder": "02_자유연습", "default_bpm": 118},
            {"id": "stage_tue_3", "title": "3. 마지막 선택 연습 · 마무리", "folder": "03_마지막연습", "default_bpm": 118},
        ],
        "stages": ["stage_tue_1", "stage_tue_2", "stage_tue_3"],
        "movement_ids": [
            "jr_tue_grade_1", "jr_tue_rest_1",
            "jr_tue_grade_2", "jr_tue_rest_2",
            "jr_tue_grade_3", "jr_tue_rest_3",
            "jr_tue_save_goal", "jr_tue_free_practice", "jr_tue_rest_4",
            "jr_tue_final_practice",
        ],
        "start_cue": (
            "급수줄넘기 연습을 시작하겠습니다. 자신의 급수를 맞추어 연습하면 됩니다. "
            "첫 번째 연습은 저번 주 목표 이루기입니다. 목표를 이뤘을 시 앉아 주시면 됩니다. "
            "목표가 없거나 까먹었을 때는 최대한 많이 해주시면 됩니다. 최대 개수는 100개입니다."
        ),
        "end_cue": (
            "바로! 급수줄넘기 연습이 끝났습니다. "
            "사범님께 자신의 급수줄넘기 목표를 한 번씩 말씀해 주시길 바랍니다."
        ),
        "signal_type": "none",
        "use_beat_guide": False,
        "default_bpm": 118,
    },
    "jr_bgm_full_8beat": {
        "name_kr": "🎵 [BGM 풀곡 8박자] 넣은 브금 속도에 맞춰 곡 끝까지 8박자 구령",
        "description_kr": "배경음악(BGM)을 넣으면 속도(BPM)와 첫 박자를 자동 감지해 곡이 끝날 때까지 8박자 구령과 리듬을 이어갑니다.",
        "stages": ["stage_2_basics"],
        "movement_ids": ["jr_basic_two_foot"],
        "bgm_full_8beat_mode": True,
        "bgm_fill_to_end": True,
        "include_start_end": False,
        "use_beat_guide": True,
        "default_bpm": 120,
    },
}

from core.jump_rope_grades import GRADE_JR_MOVEMENTS, JR_GRADE_PRESETS  # noqa: E402

MASTER_JR_MOVEMENTS.extend(GRADE_JR_MOVEMENTS)
JR_PRESETS.update(JR_GRADE_PRESETS)


def extract_curriculum_text(file_path: str) -> str:
    """
    Extracts structured plain text from curriculum/lesson-plan files
    (.hwpx, .xlsx, .docx, .pdf, .csv, .txt, .md, .json).
    Includes stdlib zipfile/XML parsers for .hwpx, .xlsx and .docx tables so it works
    reliably even in packaged app environments.
    """
    if not file_path or not os.path.exists(file_path):
        return ""
    ext = os.path.splitext(file_path)[1].lower()
    try:
        if ext == ".hwpx":
            return _extract_hwpx_with_tables(file_path)

        if ext == ".xlsx":
            try:
                import openpyxl
                wb = openpyxl.load_workbook(file_path, data_only=True)
                lines: List[str] = []
                for sheet in wb.worksheets:
                    lines.append(f"[Sheet: {sheet.title}]")
                    for row in sheet.iter_rows(values_only=True):
                        cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
                        if cells:
                            lines.append(" | ".join(cells))
                return "\n".join(lines).strip()
            except ImportError:
                return _extract_xlsx_stdlib(file_path)

        if ext == ".docx":
            return _extract_docx_with_tables(file_path)

        if ext == ".pdf":
            try:
                import pypdf
                reader = pypdf.PdfReader(file_path)
                pages = []
                for p in reader.pages:
                    t = (p.extract_text() or "").strip()
                    if t:
                        pages.append(t)
                return "\n".join(pages).strip()
            except ImportError:
                return "[오류: PDF 파일 읽기에 필요한 pypdf 모듈이 없습니다.]"

        if ext == ".csv":
            for enc in ("utf-8-sig", "utf-8", "cp949", "euc-kr"):
                try:
                    with open(file_path, "r", encoding=enc, newline="") as f:
                        reader = csv.reader(f)
                        rows = [" | ".join(c.strip() for c in row if c and c.strip()) for row in reader]
                    return "\n".join(r for r in rows if r).strip()
                except UnicodeDecodeError:
                    continue

        for enc in ("utf-8-sig", "utf-8", "cp949", "euc-kr"):
            try:
                with open(file_path, "r", encoding=enc) as f:
                    return f.read().strip()
            except UnicodeDecodeError:
                continue
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read().strip()
    except Exception as e:
        return f"[파일 읽기 오류: {str(e)}]"


def _extract_xlsx_stdlib(file_path: str) -> str:
    """Minimal stdlib XLSX reader preserving sheet headers and '|' delimited rows."""
    lines: List[str] = []
    with zipfile.ZipFile(file_path, "r") as zf:
        shared_strings: List[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sst = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sst.iter():
                if si.tag.endswith("}si"):
                    parts = [t.text for t in si.iter() if t.tag.endswith("}t") and t.text]
                    shared_strings.append("".join(parts))

        sheet_names: Dict[str, str] = {}
        if "xl/workbook.xml" in zf.namelist():
            wb_xml = ET.fromstring(zf.read("xl/workbook.xml"))
            idx = 1
            for el in wb_xml.iter():
                if el.tag.endswith("}sheet"):
                    name = el.attrib.get("name", f"Sheet{idx}")
                    sheet_names[f"xl/worksheets/sheet{idx}.xml"] = name
                    idx += 1

        sheet_files = sorted(
            n for n in zf.namelist()
            if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
        )
        for sf in sheet_files:
            lines.append(f"[Sheet: {sheet_names.get(sf, os.path.basename(sf))}]")
            s_xml = ET.fromstring(zf.read(sf))
            for row in s_xml.iter():
                if not row.tag.endswith("}row"):
                    continue
                row_vals: List[str] = []
                for cell in row:
                    if not cell.tag.endswith("}c"):
                        continue
                    c_type = cell.attrib.get("t", "")
                    val = ""
                    if c_type == "inlineStr":
                        val = "".join(t.text for t in cell.iter() if t.tag.endswith("}t") and t.text)
                    else:
                        v_el = next((ch for ch in cell if ch.tag.endswith("}v")), None)
                        if v_el is not None and v_el.text is not None:
                            if c_type == "s":
                                try:
                                    val = shared_strings[int(v_el.text)]
                                except Exception:
                                    val = v_el.text
                            else:
                                val = v_el.text
                    if val and val.strip():
                        row_vals.append(val.strip())
                if row_vals:
                    lines.append(" | ".join(row_vals))
    return "\n".join(lines).strip()


def _extract_docx_with_tables(file_path: str) -> str:
    """Extracts both paragraphs and table rows from a DOCX document."""
    with zipfile.ZipFile(file_path, "r") as zf:
        xml_content = zf.read("word/document.xml")
    tree = ET.fromstring(xml_content)
    body = next((el for el in tree.iter() if el.tag.endswith("}body")), tree)
    lines: List[str] = []
    for child in body:
        if child.tag.endswith("}p"):
            txt = "".join(t.text for t in child.iter() if t.tag.endswith("}t") and t.text).strip()
            if txt:
                lines.append(txt)
        elif child.tag.endswith("}tbl"):
            for tr in child.iter():
                if not tr.tag.endswith("}tr"):
                    continue
                row_cells: List[str] = []
                for tc in tr:
                    if not tc.tag.endswith("}tc"):
                        continue
                    p_texts = []
                    for p in tc.iter():
                        if p.tag.endswith("}p"):
                            pt = "".join(t.text for t in p.iter() if t.tag.endswith("}t") and t.text).strip()
                            if pt:
                                p_texts.append(pt)
                    cell_txt = " ".join(p_texts).strip()
                    if cell_txt:
                        row_cells.append(cell_txt)
                if row_cells:
                    lines.append(" | ".join(row_cells))
    return "\n".join(lines).strip()


def _extract_hwpx_with_tables(file_path: str) -> str:
    """Extracts paragraphs and table rows from Hangul HWPX files using stdlib zipfile + XML."""
    def _text_of(el: ET.Element) -> str:
        parts = [t.text for t in el.iter() if t.tag.split("}")[-1] == "t" and t.text]
        return " ".join("".join(parts).split())

    lines: List[str] = []
    with zipfile.ZipFile(file_path, "r") as zf:
        names = zf.namelist()
        sections = sorted(n for n in names if n.startswith("Contents/section") and n.endswith(".xml"))
        for sec in sections:
            root = ET.fromstring(zf.read(sec))
            for child in root:
                tables = [e for e in child.iter() if e.tag.split("}")[-1] == "tbl"]
                if tables:
                    for tbl in tables:
                        for tr in tbl:
                            if tr.tag.split("}")[-1] != "tr":
                                continue
                            cells: List[str] = []
                            for tc in tr:
                                if tc.tag.split("}")[-1] != "tc":
                                    continue
                                p_texts = []
                                for p in tc.iter():
                                    if p.tag.split("}")[-1] == "p":
                                        pt = _text_of(p)
                                        if pt:
                                            p_texts.append(pt)
                                cell_txt = " ".join(p_texts).strip()
                                if cell_txt:
                                    cells.append(cell_txt)
                            if cells:
                                lines.append(" | ".join(cells))
                else:
                    txt = _text_of(child)
                    if txt:
                        lines.append(txt)

        if not lines and "Preview/PrvText.txt" in names:
            prv = zf.read("Preview/PrvText.txt").decode("utf-8", errors="replace").strip()
            if prv:
                return prv

    return "\n".join(lines).strip()


class JumpRopeEngine:
    """Core sequencer, offline curriculum parser, and beat-guide synthesizer for music jump rope."""

    @classmethod
    def get_movement_dict(cls) -> Dict[str, Dict[str, Any]]:
        return {m["id"]: m for m in MASTER_JR_MOVEMENTS}

    @classmethod
    def get_stage_movements(
        cls,
        enabled_stages: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Returns master movements filtered and ordered by DEFAULT_JR_STAGES."""
        if enabled_stages is None:
            enabled_stages = [s["id"] for s in DEFAULT_JR_STAGES if s["id"] != "stage_4_advanced"]
        stage_order = [s["id"] for s in DEFAULT_JR_STAGES]
        result: List[Dict[str, Any]] = []
        for sid in stage_order:
            if sid not in enabled_stages:
                continue
            for m in MASTER_JR_MOVEMENTS:
                if m["stage"] == sid:
                    result.append(copy.deepcopy(m))
        return result

    @classmethod
    def get_movement_text(
        cls,
        mov: Dict[str, Any],
        lang: str,
        mode: str = "detailed",
        lang_order: str = "en_first",
    ) -> Tuple[str, str]:
        """Extracts display name and coaching cue respecting all 9 language tiers and bilingual order."""
        lg = normalize_lang_code(lang)

        if lg == "kr":
            name = mov.get("name_kr") or mov.get("name_en") or ""
        elif lg in ENGLISH_ONLY_LANGS:
            name = mov.get("name_en") or mov.get("name_kr") or ""
        else:
            n_kr = mov.get("name_kr", "")
            n_en = mov.get("name_en", "")
            name = f"{n_kr} ({n_en})" if (n_kr and n_en) else (n_kr or n_en)

        key_prefix = "instruction" if mode == "detailed" else "short_cue"
        if lg in ("en_only_1", "en_only_2"):
            master_mov = cls.get_movement_dict().get(mov.get("id", ""), {})
            cue = (
                (mov.get(f"{key_prefix}_{lg}") or "").strip()
                or (master_mov.get(f"{key_prefix}_{lg}") or "").strip()
                or _extract_english_only(mov.get(f"{key_prefix}_en_1") or "")
                or _extract_english_only(mov.get(f"{key_prefix}_en_4") or "")
                or _extract_english_only(mov.get(f"instruction_{lg}") or "")
                or _extract_english_only(mov.get("instruction_en_1") or "")
                or mov.get("name_en")
                or ""
            )
            if re.search(r"[\uAC00-\uD7A3]", str(cue)):
                cue = _extract_english_only(str(cue)) or (mov.get("name_en") or "")
        elif mode == "detailed":
            cue = (
                mov.get(f"instruction_{lg}")
                or (mov.get("instruction_en_5") or mov.get("instruction_en_4") if lg == "en_6" else None)
                or mov.get("instruction_en_3" if lg.startswith("en_") else "instruction_kr")
                or mov.get("instruction_en" if lg.startswith("en_") else "")
                or mov.get("instruction_kr")
                or ""
            )
        else:
            cue = (
                mov.get(f"short_cue_{lg}")
                or (mov.get("short_cue_en_5") or mov.get("short_cue_en_4") if lg == "en_6" else None)
                or mov.get("short_cue_en_3" if lg.startswith("en_") else "short_cue_kr")
                or mov.get("short_cue_kr")
                or mov.get(f"instruction_{lg}")
                or mov.get("instruction_kr")
                or ""
            )

        cue_str = str(cue).strip()
        if lg in BILINGUAL_LANGS and lang_order == "en_first" and cue_str:
            cue_str = WarmupEngine.reorder_bilingual_text(cue_str, "en_first")
        return str(name).strip(), cue_str

    @classmethod
    def get_recovery_cue(cls, lang: str, mode: str = "detailed", lang_order: str = "en_first") -> str:
        lg = normalize_lang_code(lang)
        table = JR_RECOVERY_CUES.get(lg, JR_RECOVERY_CUES["kr"])
        cue_str = table.get("quick" if mode == "quick" else "detailed", "")
        if lg in BILINGUAL_LANGS and lang_order == "en_first" and cue_str:
            cue_str = WarmupEngine.reorder_bilingual_text(cue_str, "en_first")
        return cue_str

    @staticmethod
    def _safe_folder_name(title: str, idx: int) -> str:
        clean = re.sub(r'[\\/:*?"<>|\r\n]+', "_", (title or "").strip())
        clean = re.sub(r"\s+", "_", clean).strip("._ ")
        if not clean:
            clean = f"단계_{idx + 1}"
        if re.match(r"^\d", clean):
            return clean[:32]
        return f"{idx:02d}_{clean[:28]}"

    @classmethod
    def _match_master_movement(cls, text: str) -> Optional[Dict[str, Any]]:
        """Matches a curriculum item line against built-in jump rope movements by keyword."""
        low = re.sub(r"\s+", "", (text or "").lower())
        if not low:
            return None

        best_mov = None
        best_score = 0
        for mov in MASTER_JR_MOVEMENTS:
            score = 0
            for kw in mov.get("keywords", []):
                kw_n = re.sub(r"\s+", "", kw.lower())
                if kw_n and kw_n in low:
                    score = max(score, len(kw_n) + 2)
            name_n = re.sub(r"\s+", "", mov["name_kr"].split("(")[0].lower())
            if name_n and name_n in low:
                score = max(score, len(name_n) + 4)
            if score > best_score:
                best_score = score
                best_mov = mov
        return copy.deepcopy(best_mov) if best_mov and best_score >= 3 else None

    @staticmethod
    def _infer_cadence_from_line(line: str, default_cadence: str = "beat_8x4") -> str:
        low = (line or "").lower()

        # Check explicit minute/second durations first (e.g. "1분 30초", "1분30초", "1분", "90초")
        m_min_sec = re.search(r"(\d+)\s*분\s*(\d+)\s*초", low)
        m_min = re.search(r"(\d+)\s*분", low)
        m_sec = re.search(r"(\d+)\s*초", low)
        total_sec = 0
        if m_min_sec:
            total_sec = int(m_min_sec.group(1)) * 60 + int(m_min_sec.group(2))
        elif m_min:
            total_sec = int(m_min.group(1)) * 60
        elif m_sec:
            total_sec = int(m_sec.group(1))

        if "휴식" in low or "쉬기" in low:
            if total_sec > 0:
                if total_sec <= 40:
                    return "rest_30s"
                if total_sec <= 75:
                    return "rest_60s"
                return "rest_90s"
            return "rest_60s"

        if total_sec >= 105:
            return "practice_120s"
        if total_sec >= 75:
            return "practice_90s"
        if total_sec >= 50:
            if any(k in low for k in ("스피드", "측정", "기록")):
                return "speed_60s"
            return "practice_60s"
        if "30초" in low or "스피드" in low or "기록" in low:
            return "speed_30s"

        if "64박" in low or "8x8" in low or "8×8" in low:
            return "beat_8x8"
        if "32박" in low or "8x4" in low or "8×4" in low:
            return "beat_8x4"
        if "16박" in low or "8x2" in low or "8×2" in low:
            return "beat_8x2"
        if re.search(r"(?<![0-9])8\s*박", low) or "8x1" in low or "8×1" in low or "1마디(8" in low:
            return "beat_8"
        if re.search(r"(?<![0-9])4\s*박", low):
            return "beat_4"
        if re.search(r"(?<![0-9])2\s*박", low):
            return "beat_2"
        if "30회" in low or "30개" in low:
            return "reps_30"
        if "20회" in low or "20개" in low:
            return "reps_20"
        if "10회" in low or "10개" in low:
            return "reps_10"
        if "스트레칭" in low or "늘리기" in low or "유지" in low:
            return "hold_15s"
        if "심호흡" in low:
            return "breathing"

        if re.search(r"(?:습니다|주세요|됩니다|바랍니다|하세요|해요)[.!]?\s*$", low) or any(
            k in low for k in ("시작하겠습니다", "끝났습니다", "말씀해", "저장해", "안내")
        ):
            return "cue_only"
        return default_cadence

    @staticmethod
    def _infer_stage_key_from_heading(heading: str) -> str:
        t = (heading or "").strip()
        if any(k in t for k in ("줄잡기", "줄 길이", "줄길이", "정렬", "오프닝", "0단계")):
            return "stage_0_setup"
        if any(k in t for k in ("몸풀기", "준비운동", "워밍업", "스트레칭 전", "관절")):
            return "stage_1_warmup"
        if any(k in t for k in ("고난도", "스피드", "2단", "이중", "쌩쌩이", "급수 측정", "기록", "1급", "2급", "3급")):
            return "stage_4_advanced"
        if any(k in t for k in ("응용", "작품", "연결", "콤비", "안무", "크로스", "엇갈려", "사이드")):
            return "stage_3_applied"
        if any(k in t for k in ("마무리", "정리", "쿨다운", "스트레칭", "심호흡", "이완")):
            return "stage_5_cooldown"
        return "stage_2_basics"

    @classmethod
    def parse_curriculum_offline(cls, raw_text: str, source_name: str = "") -> Dict[str, Any]:
        """
        Rule-based offline curriculum parser that splits an uploaded lesson plan
        into progressive stages and matches/builds movements with 9-tier cues.
        Works cleanly even when no Gemini API key is configured.
        """
        lines = [ln.strip() for ln in (raw_text or "").splitlines() if ln.strip()]
        if not lines:
            return {
                "curriculum_title": source_name or "기본 음악줄넘기 루틴",
                "start_cue": "",
                "end_cue": "",
                "stages": copy.deepcopy(DEFAULT_JR_STAGES),
                "movements": cls.get_stage_movements(),
            }

        heading_re = re.compile(
            r"^(?:"
            r"\[(?:Sheet:\s*)?([^\]]+)\]"
            r"|#+\s*(.+)"
            r"|((?:제\s*)?\d+\s*(?:주차|차시|단계|급|장|파트|교시)\b[^|]*)"
            r"|((?:0\.|1\.|2\.|3\.|4\.|5\.|6\.)\s*[가-힣A-Za-z].*)"
            r"|((?:준비운동|몸풀기|기본기|입문|응용|연결|작품|고난도|스피드|마무리|정리운동|쿨다운)[^|]{0,24})"
            r")$"
        )

        parsed_stages: List[Dict[str, Any]] = []
        stage_lookup: Dict[str, str] = {}
        movements: List[Dict[str, Any]] = []
        current_stage_id: Optional[str] = None
        current_stage_title: str = ""

        def _ensure_stage(title: str, explicit_bpm: Optional[int] = None) -> str:
            nonlocal current_stage_id, current_stage_title
            clean_t = re.sub(r"^[#\[\]\-\*\s]+|[#\[\]\s]+$", "", title).strip()
            if not clean_t:
                clean_t = "진도 1단계"
            if clean_t in stage_lookup:
                current_stage_id = stage_lookup[clean_t]
                current_stage_title = clean_t
                return current_stage_id
            sid = f"custom_stage_{len(parsed_stages) + 1}"
            inferred_key = cls._infer_stage_key_from_heading(clean_t)
            default_bpm = explicit_bpm or next(
                (s["default_bpm"] for s in DEFAULT_JR_STAGES if s["id"] == inferred_key), 120
            )
            st_obj = {
                "id": sid,
                "title": clean_t[:34],
                "folder": cls._safe_folder_name(clean_t, len(parsed_stages)),
                "default_bpm": int(default_bpm),
            }
            parsed_stages.append(st_obj)
            stage_lookup[clean_t] = sid
            current_stage_id = sid
            current_stage_title = clean_t
            return sid

        parsed_title = ""
        if lines and re.match(r"^<[^>]+>", lines[0]):
            parsed_title = lines[0].strip("<> ").strip()
            lines = lines[1:]

        skip_header_words = {"주차", "차시", "단계", "급수", "동작명", "구분", "박자", "비고", "시간", "bpm"}

        for raw_ln in lines:
            # Skip table header rows like "단계 | 동작명 | 박자 | BPM"
            cells = [c.strip() for c in raw_ln.split("|") if c.strip()] if "|" in raw_ln else [raw_ln]
            if len(cells) >= 2 and all(c.lower() in skip_header_words for c in cells[:2]):
                continue

            # Explicit stage/sheet heading
            m_head = heading_re.match(raw_ln)
            if m_head and "|" not in raw_ln:
                heading_txt = next((g for g in m_head.groups() if g), raw_ln).strip()
                m_bpm = re.search(r"(\d{2,3})\s*bpm", heading_txt, re.IGNORECASE)
                bpm_val = int(m_bpm.group(1)) if m_bpm else None
                _ensure_stage(heading_txt, explicit_bpm=bpm_val)
                continue

            # Table row: "1단계(또는 1주차/10급) | 동작명 | 설명/박자 | BPM"
            stage_cell = ""
            item_text = raw_ln
            extra_note = ""
            row_bpm: Optional[int] = None

            m_row_bpm = re.search(r"\b(\d{2,3})\s*bpm\b", raw_ln, re.IGNORECASE)
            if m_row_bpm:
                b_cand = int(m_row_bpm.group(1))
                if 70 <= b_cand <= 175:
                    row_bpm = b_cand

            if len(cells) >= 2:
                first = cells[0]
                if re.search(r"(?:주차|차시|단계|급|몸풀기|기본|응용|작품|고난도|스피드|마무리|정리)", first):
                    stage_cell = first
                    item_text = cells[1]
                    extra_note = " ".join(cells[2:]) if len(cells) > 2 else ""
                else:
                    item_text = cells[0]
                    extra_note = " ".join(cells[1:])
            else:
                # Bullet list cleanup
                item_text = re.sub(r"^(?:[-*•·]+|\d+[.)])\s*", "", raw_ln).strip()

            if not item_text or len(item_text) < 2:
                continue

            # Split comma-separated movements only when they look like short move lists without stage prefix
            sub_items = (
                [s.strip() for s in re.split(r"\s*,\s*", item_text) if s.strip()]
                if ("," in item_text and len(item_text) <= 90 and not extra_note and not re.search(r"(?:습니다|주세요|됩니다)", item_text))
                else [item_text]
            )

            for sub in sub_items:
                matched = cls._match_master_movement(f"{sub} {extra_note}")
                # Avoid forcing a mismatch on long freeform coaching sentences
                if matched and len(sub) > 36 and not matched["id"].startswith("jr_tue_"):
                    matched = None

                inferred_cad = cls._infer_cadence_from_line(
                    f"{sub} {extra_note}",
                    default_cadence=(matched["cadence_type"] if matched else "beat_8x4"),
                )

                if stage_cell:
                    st_id = _ensure_stage(stage_cell, explicit_bpm=row_bpm)
                elif current_stage_id:
                    st_id = current_stage_id
                else:
                    if matched:
                        std_id = matched["stage"]
                    elif inferred_cad.startswith(("practice_", "rest_")) or inferred_cad == "cue_only":
                        std_id = "stage_tue_1"
                    else:
                        std_id = cls._infer_stage_key_from_heading(f"{sub} {extra_note}")
                    std_title = next(
                        (s["title"] for s in DEFAULT_JR_STAGES if s["id"] == std_id),
                        parsed_title or "1. 급수 연습 진행",
                    )
                    st_id = _ensure_stage(std_title)

                # Strip parenthetical timer markers like "(1분 30초)" from spoken TTS text while preserving sentence
                spoken_sub = re.sub(
                    r"\(\s*\d+\s*분(?:\s*\d+\s*초)?\s*\)|\(\s*\d+\s*초\s*\)",
                    "",
                    sub,
                )
                spoken_sub = re.sub(r"\b\d{2,3}\s*bpm\b", "", spoken_sub, flags=re.IGNORECASE)
                spoken_sub = re.sub(r"\s+", " ", spoken_sub).strip(" -|")

                if matched:
                    mov = matched
                    mov["id"] = f"jr_file_{len(movements) + 1}_{mov['id']}"
                    mov["stage"] = st_id
                    mov["cadence_type"] = inferred_cad
                    if row_bpm:
                        mov["default_bpm"] = row_bpm
                    if extra_note and len(extra_note) >= 4 and "bpm" not in extra_note.lower():
                        mov["name_kr"] = f"{sub.strip()}" if len(sub.strip()) <= 26 else mov["name_kr"]
                    if inferred_cad in ("cue_only", "practice_60s", "practice_90s", "practice_120s", "rest_30s", "rest_60s", "rest_90s") and len(spoken_sub) >= 10:
                        mov["instruction_kr"] = spoken_sub
                else:
                    clean_name = re.sub(r"\b\d{2,3}\s*bpm\b", "", sub, flags=re.IGNORECASE).strip(" -|")
                    clean_name = clean_name[:36] or f"동작 {len(movements) + 1}"
                    if inferred_cad == "cue_only" or inferred_cad.startswith(("practice_", "rest_")):
                        kr_cue = f"{spoken_sub} {extra_note}".strip() if extra_note else (spoken_sub or clean_name)
                    else:
                        kr_cue = (
                            f"{clean_name} 동작을 바른 자세로 이어서 진행합니다! {extra_note}".strip()
                            if extra_note
                            else f"리듬에 맞춰 {clean_name} 동작을 정확하게 진행합니다!"
                        )
                    mov = _jr_mv(
                        f"jr_custom_{len(movements) + 1}",
                        st_id,
                        clean_name,
                        clean_name,
                        kr_cue,
                        f"{clean_name}! Get ready and jump!",
                        f"{clean_name} 시작해요! Get ready and follow the beat!",
                        f"{clean_name}! Keep good form and follow the beat!",
                        f"{clean_name}! Keep your elbows in and stay right on the beat!",
                        f"{clean_name}! Clean posture and steady rhythm right on the beat!",
                        spoken_sub[:26] if spoken_sub else clean_name,
                        f"{clean_name}! Go!",
                        f"{clean_name}! Ready, go!",
                        f"{clean_name}! Follow the beat!",
                        f"{clean_name}, steady rhythm!",
                        f"{clean_name}, lock it in!",
                        cadence_type=inferred_cad,
                        default_bpm=row_bpm or 120,
                        needs_recovery=("2단" in clean_name or "스피드" in clean_name or inferred_cad.startswith("speed_")),
                        wait_after_sec=(1.5 if inferred_cad == "cue_only" else 0.0),
                    )
                mov["enabled"] = True
                movements.append(mov)

        if not movements:
            return {
                "curriculum_title": source_name or parsed_title or "기본 음악줄넘기 루틴",
                "start_cue": "",
                "end_cue": "",
                "stages": copy.deepcopy(DEFAULT_JR_STAGES),
                "movements": cls.get_stage_movements(),
            }

        return {
            "curriculum_title": parsed_title or source_name or "불러온 지도표 진도 루틴",
            "start_cue": "",
            "end_cue": "",
            "stages": parsed_stages,
            "movements": movements,
        }

    @classmethod
    def build_full_bgm_8beat_events(
        cls,
        total_duration_sec: float,
        bpm: int,
        first_beat_sec: float = 0.0,
        lang: str = "kr",
        count_style: str = "groovy_phrase",
        use_pre_cue: bool = True,
        stage: str = "stage_bgm_8beat",
        stage_folder: str = "01_BGM_8박자",
        movement_id: str = "jr_bgm_full",
        movement_name: str = "BGM 8박자 카운트",
        intro_cue_mode: str = "auto",
    ) -> Tuple[List[Dict[str, Any]], float]:
        """Generates continuous BPM-locked 8-beat counting events from first_beat_sec to the very end of total_duration_sec."""
        lg = normalize_lang_code(lang)
        use_en = lg in ("en_2", "en_3") or lg in ENGLISH_ONLY_LANGS
        bpm_eff = max(70, min(180, int(bpm or 120)))
        beat_sec = 60.0 / bpm_eff
        beat1_start = max(0.0, float(first_beat_sec or 0.0))
        t = beat1_start
        end_limit = max(beat1_start + 4.0 * beat_sec, float(total_duration_sec or 60.0) - 0.15)
        evs: List[Dict[str, Any]] = []

        if intro_cue_mode == "auto":
            eff_intro = (
                "none"
                if (not use_pre_cue or count_style in ("signal_beep", "signal_bar"))
                else "count_5678"
            )
        elif intro_cue_mode in JR_INTRO_CUE_MODES:
            eff_intro = intro_cue_mode
        else:
            eff_intro = "none"

        def _push(
            ev_type: str,
            text: str,
            n_beats: int,
            signal_tone: str = "",
            track: int = 3,
            beat_active: bool = True,
        ):
            nonlocal t
            slot = round(n_beats * beat_sec, 4)
            if ev_type == "beat_hold":
                dur = slot
            elif ev_type == "signal_beat":
                dur = 0.08
            else:
                dur = round(min(slot * 0.86, 0.72 if n_beats >= 2 else 0.36), 2)
            ev_d: Dict[str, Any] = {
                "time": round(t, 3),
                "type": ev_type,
                "text": text,
                "sound_file": "",
                "track": track,
                "duration": dur,
                "min_step_sec": slot,
                "grid_locked": True,
                "grid_slot_sec": slot,
                "beat_active": beat_active,
                "force_en": use_en,
                "bpm": bpm_eff,
                "stage": stage,
                "stage_folder": stage_folder,
                "movement_id": movement_id,
                "movement_name": movement_name,
            }
            if signal_tone:
                ev_d["signal_tone"] = signal_tone
            evs.append(ev_d)
            t += slot

        if eff_intro in ("ready", "ready_go"):
            pre_slot = 2.0 * beat_sec
            cue_txt = (
                ("준비!" if not use_en else "Ready!")
                if eff_intro == "ready"
                else ("준비, 시작!" if not use_en else "Ready, go!")
            )
            if beat1_start >= pre_slot:
                t = round(beat1_start - pre_slot, 4)
                _push("pre_cue", cue_txt, 2, track=2, beat_active=False)
                t = beat1_start
            else:
                t = beat1_start
                _push("pre_cue", cue_txt, 2, track=2, beat_active=False)
        elif eff_intro == "count_5678":
            pre_slot = 4.0 * beat_sec
            is_sig_style = count_style in ("signal_beep", "signal_bar")
            pre_track = 2 if is_sig_style else 3
            pre_beat_active = not is_sig_style
            if beat1_start >= pre_slot and (beat1_start + 4.0 * beat_sec) <= end_limit + 0.05:
                t = round(beat1_start - pre_slot, 4)
                if count_style == "every_beat":
                    pre_w = ["다섯!", "여섯!", "일곱!", "여덟!"] if not use_en else ["Five!", "Six!", "Seven!", "Eight!"]
                    for w in pre_w:
                        _push("pre_cue", w, 1, track=pre_track, beat_active=pre_beat_active)
                else:
                    pre_p = ["다섯, 여섯!", "일곱, 여덟!"] if not use_en else ["Five, six!", "Seven, eight!"]
                    for p in pre_p:
                        _push("pre_cue", p, 2, track=pre_track, beat_active=pre_beat_active)
                t = beat1_start
            elif (beat1_start + 12.0 * beat_sec) <= end_limit + 0.05:
                t = beat1_start
                if count_style == "every_beat":
                    pre_w = ["다섯!", "여섯!", "일곱!", "여덟!"] if not use_en else ["Five!", "Six!", "Seven!", "Eight!"]
                    for w in pre_w:
                        _push("pre_cue", w, 1, track=pre_track, beat_active=pre_beat_active)
                else:
                    pre_p = ["다섯, 여섯!", "일곱, 여덟!"] if not use_en else ["Five, six!", "Seven, eight!"]
                    for p in pre_p:
                        _push("pre_cue", p, 2, track=pre_track, beat_active=pre_beat_active)
        else:
            t = beat1_start

        kr_openers = ["하나, 둘!", "둘, 둘!", "셋, 둘!", "넷, 둘!", "다섯, 둘!", "여섯, 둘!", "일곱, 둘!", "여덟, 둘!"]
        en_openers = ["One, two!", "Two, two!", "Three, two!", "Four, two!", "Five, two!", "Six, two!", "Seven, two!", "Eight, two!"]
        p34 = "Three, four!" if use_en else "셋, 넷!"
        p56 = "Five, six!" if use_en else "다섯, 여섯!"
        p78 = "Seven, eight!" if use_en else "일곱, 여덟!"
        groove_kr = ["좋아, 리듬 타!", "가볍게 톡톡!", "리듬 맞춰요!", "파이팅, 리듬!"]
        groove_en = ["Keep the beat!", "Nice and light!", "Stay on beat!", "Keep it flowing!"]

        kr_bar_beats = [
            ["하나!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
            ["둘!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
            ["셋!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
            ["넷!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
            ["다섯!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
            ["여섯!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
            ["일곱!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
            ["여덟!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
        ]
        en_bar_beats = [
            ["One!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
            ["Two!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
            ["Three!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
            ["Four!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
            ["Five!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
            ["Six!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
            ["Seven!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
            ["Eight!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
        ]

        bar_idx = 0
        while t + 2.0 * beat_sec <= end_limit + 0.05:
            b8 = bar_idx % 8
            if count_style == "signal_beep":
                for i in range(8):
                    if t + beat_sec > end_limit + 0.05:
                        break
                    if i == 7:
                        _push("signal_beat", f"🔔 {b8 + 1}-8박", 1, signal_tone="accent1")
                    else:
                        _push("signal_beat", f"· {i + 1}", 1, signal_tone="tick")
            elif count_style == "signal_bar":
                if t + beat_sec <= end_limit + 0.05:
                    _push("signal_beat", f"🔔 {b8 + 1}마디-1박", 1, signal_tone="accent1")
                rem_b = min(3, int((end_limit - t + 0.05) // beat_sec))
                if rem_b > 0:
                    _push("beat_hold", "", rem_b)
                if t + beat_sec <= end_limit + 0.05:
                    _push("signal_beat", f"🔔 {b8 + 1}마디-5박", 1, signal_tone="accent5")
                rem_b2 = min(3, int((end_limit - t + 0.05) // beat_sec))
                if rem_b2 > 0:
                    _push("beat_hold", "", rem_b2)
            elif count_style == "every_beat":
                words = (en_bar_beats if use_en else kr_bar_beats)[b8]
                for w in words:
                    if t + beat_sec > end_limit + 0.05:
                        break
                    _push("count", w, 1)
            elif count_style == "beat_only":
                rem_beats = int((end_limit - t + 0.05) // beat_sec)
                chunk = min(8, max(2, rem_beats))
                _push("beat_hold", "", chunk)
            elif count_style == "bar_accent":
                opener = (en_openers if use_en else kr_openers)[b8]
                if t + 2.0 * beat_sec <= end_limit + 0.05:
                    _push("count", opener, 2)
                rem_beats = int((end_limit - t + 0.05) // beat_sec)
                hold_beats = min(6, max(0, rem_beats))
                if hold_beats >= 2:
                    _push("beat_hold", "", hold_beats)
                elif hold_beats == 1:
                    _push("beat_hold", "", 1)
            else:
                # groovy_phrase: full 8-beat phrase every 4 bars & alternating upbeat bar openers
                opener = (en_openers if use_en else kr_openers)[b8]
                cues = groove_en if use_en else groove_kr
                chunks = (
                    [(opener, 2), (p34, 2), (p56, 2), (p78, 2)]
                    if (b8 % 2 == 0)
                    else [(opener, 2), ("", 2), (cues[bar_idx % len(cues)], 2), ("", 2)]
                )
                for txt_c, nb in chunks:
                    if t + nb * beat_sec > end_limit + 0.05:
                        break
                    _push("count" if txt_c else "beat_hold", txt_c, nb)
            bar_idx += 1

        first_ev_time = evs[0]["time"] if evs else beat1_start
        return evs, max(0.0, t - first_ev_time)

    @classmethod
    def build_timeline_events(cls, params: Dict[str, Any]) -> Dict[str, Any]:
        """Builds strictly non-overlapping voice, signal, pre-cue, and BPM count events."""
        lg = normalize_lang_code(params.get("language", "kr"))
        mode = params.get("coaching_mode", "detailed")
        lang_order = params.get("lang_order", "en_first")
        bpm = max(70, min(180, int(params.get("tempo_bpm", 120) or 120)))
        use_movement_bpm = bool(params.get("use_movement_bpm", False))
        count_style = params.get("count_style", "groovy_phrase")
        if count_style not in JR_COUNT_STYLES:
            count_style = "groovy_phrase"
        beat_override = (params.get("beat_override") or "").strip()
        if beat_override not in _OVERRIDABLE_CADENCES:
            beat_override = ""
        signal_type = params.get("signal_type", "next_voice")
        trans_gap = float(params.get("transition_gap_sec", 0.55))
        include_start_end = bool(params.get("include_start_end", True))
        use_pre_cue = bool(params.get("use_pre_cue", True))
        intro_cue_mode = (params.get("intro_cue_mode") or "auto").strip()
        recovery_mode = params.get("recovery_mode", "guide")
        if recovery_mode not in JR_RECOVERY_MODES:
            recovery_mode = "guide"

        stages_list = params.get("stages") or DEFAULT_JR_STAGES
        stage_title_map = {s["id"]: s.get("title", s["id"]) for s in stages_list}
        stage_folder_map = {
            s["id"]: s.get("folder") or cls._safe_folder_name(s.get("title", s["id"]), idx)
            for idx, s in enumerate(stages_list)
        }

        beat_sec = 60.0 / bpm
        events: List[Dict[str, Any]] = []
        raw_start = params.get("start_offset_sec")
        start_offset = max(0.0, float(raw_start)) if raw_start is not None else 1.0
        curr_time = start_offset

        # Mode A: Full BGM 8-beat continuous counting locked to BGM tempo & first beat
        if params.get("bgm_full_8beat_mode"):
            target_dur_sec = max(30.0, float(params.get("bgm_total_duration_sec") or 180.0))
            first_beat_sec = max(
                0.0,
                float(raw_start if raw_start is not None else (params.get("bgm_first_beat_sec") or 0.0)),
            )
            full_evs, span_dur = cls.build_full_bgm_8beat_events(
                total_duration_sec=target_dur_sec,
                bpm=bpm,
                first_beat_sec=first_beat_sec,
                lang=lg,
                count_style=count_style,
                use_pre_cue=use_pre_cue,
                stage=stages_list[0]["id"] if stages_list else "stage_bgm_8beat",
                stage_folder="01_BGM_8박자",
                intro_cue_mode=intro_cue_mode,
            )
            actual_start_offset = float(full_evs[0]["time"]) if full_evs else first_beat_sec
            return {
                "total_duration_sec": round(max(target_dur_sec, actual_start_offset + span_dur), 2),
                "events": full_evs,
                "tempo_bpm": bpm,
                "count_style": count_style,
                "beat_override": beat_override,
                "language": lg,
                "coaching_mode": mode,
                "lang_order": lang_order,
                "start_offset_sec": round(actual_start_offset, 4),
                "beat1_start_sec": round(first_beat_sec, 4),
                "intro_cue_mode": intro_cue_mode,
            }

        # 1. Start cue
        if include_start_end:
            start_cue = (params.get("start_cue") or "").strip() or get_default_jr_start_cue(lg)
            if start_cue:
                start_dur = max(2.2, len(start_cue) * (0.11 if lg == "kr" else 0.075))
                events.append({
                    "time": round(curr_time, 2),
                    "type": "voice",
                    "text": start_cue,
                    "sound_file": "",
                    "track": 2,
                    "duration": round(start_dur, 2),
                    "stage": stages_list[0]["id"] if stages_list else "stage_0_setup",
                    "stage_folder": "00_안내",
                    "movement_id": "__start__",
                    "movement_name": "수업 시작 안내",
                })
                curr_time += start_dur + trans_gap

        movement_list = params.get("movements", [])
        if not movement_list:
            preset_key = params.get("preset_key", "jr_full_standard")
            p_data = JR_PRESETS.get(preset_key, JR_PRESETS["jr_full_standard"])
            m_dict = cls.get_movement_dict()
            movement_list = [copy.deepcopy(m_dict[mid]) for mid in p_data["movement_ids"] if mid in m_dict]

        prev_stage: Optional[str] = None

        for m_idx, mov in enumerate(movement_list):
            if not mov.get("enabled", True):
                continue

            mov_id = mov.get("id", f"jr_{m_idx}")
            mov_stage = mov.get("stage", "stage_2_basics")
            cadence = mov.get("cadence_type", "beat_8x4")
            entry_style = (mov.get("entry_style") or "").strip()
            mov_bpm = max(70, min(180, int(mov.get("default_bpm", bpm) or bpm))) if use_movement_bpm else bpm
            mov_beat_sec = 60.0 / mov_bpm
            if beat_override and cadence in _RHYTHMIC_CADENCES:
                if not (beat_override in ("reps_50", "reps_100") and entry_style):
                    cadence = beat_override
            mov_name, coach_text = cls.get_movement_text(mov, lg, mode, lang_order=lang_order)
            wait_sec = float(mov.get("wait_after_sec", 0.0) or 0.0)
            is_rhythmic = cadence in _RHYTHMIC_CADENCES
            s_folder = stage_folder_map.get(mov_stage, "02_기본기")

            # (1) Stage transition signal
            if prev_stage is not None and mov_stage != prev_stage and signal_type != "none":
                if signal_type == "next_voice":
                    events.append({
                        "time": round(curr_time, 2),
                        "type": "next_voice",
                        "text": "Next!",
                        "force_en": True,
                        "sound_file": "",
                        "track": 1,
                        "duration": 0.55,
                        "stage": mov_stage,
                        "stage_title": stage_title_map.get(mov_stage, mov_stage),
                        "stage_folder": s_folder,
                        "movement_id": mov_id,
                        "movement_name": mov_name,
                    })
                    curr_time += 0.75
                else:
                    sig_file = (
                        "stage_bell.wav" if signal_type == "bell"
                        else ("whistle.wav" if signal_type == "whistle" else "beep.wav")
                    )
                    events.append({
                        "time": round(curr_time, 2),
                        "type": signal_type,
                        "text": f"[{stage_title_map.get(mov_stage, mov_name)}]",
                        "sound_file": sig_file,
                        "track": 1,
                        "duration": 0.65,
                        "stage": mov_stage,
                        "stage_folder": s_folder,
                        "movement_id": mov_id,
                        "movement_name": mov_name,
                    })
                    curr_time += 0.65
            prev_stage = mov_stage

            # (2) Coaching cue
            if coach_text:
                coach_dur = max(1.5, len(coach_text) * (0.105 if lg == "kr" else 0.072))
                ev_coach: Dict[str, Any] = {
                    "time": round(curr_time, 2),
                    "type": "voice",
                    "text": coach_text,
                    "sound_file": "",
                    "track": 2,
                    "duration": round(coach_dur, 2),
                    "stage": mov_stage,
                    "stage_folder": s_folder,
                    "movement_id": mov_id,
                    "movement_name": mov_name,
                }
                if cadence == "cue_only" and wait_sec > 0:
                    ev_coach["wait_after_sec"] = wait_sec
                elif is_rhythmic:
                    ev_coach["wait_after_sec"] = 0.25
                events.append(ev_coach)
                curr_time += coach_dur + (
                    wait_sec if (cadence == "cue_only" and wait_sec > 0) else 0.25
                )

            # (3) Pre-cue ("5, 6! 7, 8!" or "준비! / Ready!" or Long-Rope/Double-Dutch entry) locked to movement BPM
            if is_rhythmic and use_pre_cue and intro_cue_mode != "none":
                if entry_style in ("long_rope", "double_dutch"):
                    if lg == "kr":
                        watch_txt = "쌍줄 박자 보고!" if entry_style == "double_dutch" else "박자 보고!"
                        entry_steps = [(watch_txt, 2), ("하나!", 1), ("둘!", 1), ("셋!", 1), ("들어가!", 1)]
                    else:
                        watch_txt = "Double Dutch, watch!" if entry_style == "double_dutch" else "Watch the rope!"
                        entry_steps = [(watch_txt, 2), ("One!", 1), ("Two!", 1), ("Three!", 1), ("Jump in!", 1)]
                    for txt_step, n_beats in entry_steps:
                        pre_slot = round(n_beats * mov_beat_sec, 4)
                        events.append({
                            "time": round(curr_time, 2),
                            "type": "pre_cue",
                            "text": txt_step,
                            "force_en": lg != "kr",
                            "sound_file": "",
                            "track": 3,
                            "duration": round(min(pre_slot * 0.86, 0.72 if n_beats >= 2 else 0.38), 2),
                            "min_step_sec": pre_slot,
                            "grid_locked": True,
                            "grid_slot_sec": pre_slot,
                            "beat_active": True,
                            "bpm": mov_bpm,
                            "stage": mov_stage,
                            "stage_folder": s_folder,
                            "movement_id": mov_id,
                            "movement_name": mov_name,
                        })
                        curr_time += pre_slot
                elif intro_cue_mode in ("ready", "ready_go"):
                    pre_slot = round(2 * mov_beat_sec, 4)
                    cue_txt = (
                        ("준비!" if lg == "kr" else "Ready!")
                        if intro_cue_mode == "ready"
                        else ("준비, 시작!" if lg == "kr" else "Ready, go!")
                    )
                    events.append({
                        "time": round(curr_time, 2),
                        "type": "pre_cue",
                        "text": cue_txt,
                        "force_en": lg != "kr",
                        "sound_file": "",
                        "track": 2,
                        "duration": round(min(pre_slot * 0.85, 0.72), 2),
                        "min_step_sec": pre_slot,
                        "grid_locked": True,
                        "grid_slot_sec": pre_slot,
                        "beat_active": False,
                        "bpm": mov_bpm,
                        "stage": mov_stage,
                        "stage_folder": s_folder,
                        "movement_id": mov_id,
                        "movement_name": mov_name,
                    })
                    curr_time += pre_slot
                elif cadence in ("beat_2", "beat_4"):
                    pre_slot = round(2 * mov_beat_sec, 4)
                    events.append({
                        "time": round(curr_time, 2),
                        "type": "pre_cue",
                        "text": "준비, 고!" if lg == "kr" else "Ready, go!",
                        "force_en": lg != "kr",
                        "sound_file": "",
                        "track": 3,
                        "duration": round(min(pre_slot * 0.85, 0.72), 2),
                        "min_step_sec": pre_slot,
                        "grid_locked": True,
                        "grid_slot_sec": pre_slot,
                        "beat_active": True,
                        "bpm": mov_bpm,
                        "stage": mov_stage,
                        "stage_folder": s_folder,
                        "movement_id": mov_id,
                        "movement_name": mov_name,
                    })
                    curr_time += pre_slot
                elif count_style == "every_beat":
                    pre_words = (
                        ["다섯!", "여섯!", "일곱!", "여덟!"]
                        if lg == "kr"
                        else ["Five!", "Six!", "Seven!", "Eight!"]
                    )
                    pre_slot = round(mov_beat_sec, 4)
                    for pw in pre_words:
                        events.append({
                            "time": round(curr_time, 2),
                            "type": "pre_cue",
                            "text": pw,
                            "force_en": lg != "kr",
                            "sound_file": "",
                            "track": 3,
                            "duration": round(min(0.40, pre_slot * 0.82), 2),
                            "min_step_sec": pre_slot,
                            "grid_locked": True,
                            "grid_slot_sec": pre_slot,
                            "beat_active": True,
                            "bpm": mov_bpm,
                            "stage": mov_stage,
                            "stage_folder": s_folder,
                            "movement_id": mov_id,
                            "movement_name": mov_name,
                        })
                        curr_time += pre_slot
                else:
                    pre_pairs = (
                        ["다섯, 여섯!", "일곱, 여덟!"]
                        if lg == "kr"
                        else ["Five, six!", "Seven, eight!"]
                    )
                    pre_slot = round(2 * mov_beat_sec, 4)
                    for pw in pre_pairs:
                        events.append({
                            "time": round(curr_time, 2),
                            "type": "pre_cue",
                            "text": pw,
                            "force_en": lg != "kr",
                            "sound_file": "",
                            "track": 3,
                            "duration": round(min(0.75, pre_slot * 0.85), 2),
                            "min_step_sec": pre_slot,
                            "grid_locked": True,
                            "grid_slot_sec": pre_slot,
                            "beat_active": True,
                            "bpm": mov_bpm,
                            "stage": mov_stage,
                            "stage_folder": s_folder,
                            "movement_id": mov_id,
                            "movement_name": mov_name,
                        })
                        curr_time += pre_slot

            # (4) Cadence / speed / stretching / breathing events
            if cadence != "cue_only":
                cad_events, cad_dur = cls._generate_cadence_events(
                    cadence=cadence,
                    lang=lg,
                    start_time=curr_time,
                    bpm=mov_bpm,
                    stage=mov_stage,
                    stage_folder=s_folder,
                    movement_id=mov_id,
                    movement_name=mov_name,
                    count_style=count_style,
                )
                events.extend(cad_events)
                curr_time += cad_dur

                if entry_style in ("long_rope", "double_dutch"):
                    events.append({
                        "time": round(curr_time, 2),
                        "type": "bell",
                        "text": "[긴줄 통과 완료]",
                        "sound_file": "stage_bell.wav",
                        "track": 1,
                        "duration": 0.65,
                        "wait_after_sec": 0.15,
                        "bpm": mov_bpm,
                        "stage": mov_stage,
                        "stage_folder": s_folder,
                        "movement_id": mov_id,
                        "movement_name": mov_name,
                    })
                    curr_time += 0.80
                    if entry_style == "double_dutch":
                        exit_txt = (
                            "성공! 쌍줄 밖으로 안전하게 빠져나옵니다!"
                            if lg == "kr"
                            else ("Nice! Exit the twin ropes safely!" if lg in ENGLISH_ONLY_LANGS else "성공! Exit the twin ropes cleanly!")
                        )
                    else:
                        exit_txt = (
                            "통과! 안전하게 빠져나옵니다!"
                            if lg == "kr"
                            else ("Great! Exit the rope safely!" if lg in ENGLISH_ONLY_LANGS else "통과! Exit safely!")
                        )
                    exit_dur = max(1.4, len(exit_txt) * (0.095 if lg == "kr" else 0.068))
                    events.append({
                        "time": round(curr_time, 2),
                        "type": "voice",
                        "text": exit_txt,
                        "sound_file": "",
                        "track": 2,
                        "duration": round(exit_dur, 2),
                        "wait_after_sec": 0.30,
                        "stage": mov_stage,
                        "stage_folder": s_folder,
                        "movement_id": mov_id,
                        "movement_name": mov_name,
                    })
                    curr_time += exit_dur + 0.30

            # (5) Post-intense recovery (2단뛰기, 하이니, 스피드 측정 등)
            if mov.get("needs_recovery") and recovery_mode != "none":
                if recovery_mode == "guide":
                    rec_txt = cls.get_recovery_cue(lg, mode=mode, lang_order=lang_order)
                    if rec_txt:
                        rec_dur = max(1.6, len(rec_txt) * (0.095 if lg == "kr" else 0.068))
                        events.append({
                            "time": round(curr_time, 2),
                            "type": "voice",
                            "is_recovery": True,
                            "text": rec_txt,
                            "timeline_label": f"[호흡·종아리풀기] {rec_txt}",
                            "sound_file": "",
                            "track": 4,
                            "duration": round(rec_dur, 2),
                            "stage": mov_stage,
                            "stage_folder": s_folder,
                            "movement_id": mov_id,
                            "movement_name": mov_name,
                            "wait_after_sec": 1.4,
                        })
                        curr_time += rec_dur + 1.4
                elif recovery_mode == "delay_short":
                    if events:
                        events[-1]["wait_after_sec"] = max(
                            float(events[-1].get("wait_after_sec", 0.0) or 0.0), 3.0
                        )
                    curr_time += 3.0
            else:
                if not (events and events[-1].get("wait_after_sec", 0.0) > 0 and cadence == "cue_only"):
                    curr_time += trans_gap

        # 1.5 Optional BGM fill-to-end 8-beat freestyle continuation
        bgm_total_dur = float(params.get("bgm_total_duration_sec") or 0.0)
        end_cue_reserve = 4.0 if include_start_end else 0.0
        if params.get("bgm_fill_to_end") and bgm_total_dur > (curr_time + 8.0 + end_cue_reserve):
            fill_dur = bgm_total_dur - curr_time - end_cue_reserve
            if fill_dur >= max(4.0, 4.0 * beat_sec):
                fill_cue = (
                    "계속 음악 리듬에 맞춰 끝까지 이어서 뛰어요!"
                    if lg == "kr"
                    else ("Keep jumping right on the beat until the music ends!" if lg in ENGLISH_ONLY_LANGS else "음악 끝까지 이어서 뛰어요! Keep jumping on the beat!")
                )
                fc_dur = max(1.6, len(fill_cue) * (0.10 if lg == "kr" else 0.07))
                events.append({
                    "time": round(curr_time, 2),
                    "type": "voice",
                    "text": fill_cue,
                    "sound_file": "",
                    "track": 2,
                    "duration": round(fc_dur, 2),
                    "stage": stages_list[-1]["id"] if stages_list else "stage_bgm_fill",
                    "stage_folder": "98_끝까지8박자",
                    "movement_id": "__bgm_fill__",
                    "movement_name": "BGM 끝까지 8박자",
                    "wait_after_sec": 0.25,
                })
                curr_time += fc_dur + 0.25
                rem_sec = bgm_total_dur - curr_time - end_cue_reserve
                if rem_sec >= 4.0 * beat_sec:
                    cont_evs, cont_span = cls.build_full_bgm_8beat_events(
                        total_duration_sec=rem_sec,
                        bpm=bpm,
                        first_beat_sec=0.0,
                        lang=lg,
                        count_style=count_style,
                        use_pre_cue=use_pre_cue,
                        stage=stages_list[-1]["id"] if stages_list else "stage_bgm_fill",
                        stage_folder="98_끝까지8박자",
                        movement_id="__bgm_fill__",
                        movement_name="BGM 끝까지 8박자",
                    )
                    for ce in cont_evs:
                        ce["time"] = round(curr_time + ce["time"], 2)
                    events.extend(cont_evs)
                    curr_time += cont_span

        # 2. End cue
        if include_start_end:
            end_cue = (params.get("end_cue") or "").strip() or get_default_jr_end_cue(lg)
            if end_cue:
                end_dur = max(2.2, len(end_cue) * (0.11 if lg == "kr" else 0.075))
                events.append({
                    "time": round(curr_time, 2),
                    "type": "voice",
                    "text": end_cue,
                    "sound_file": "",
                    "track": 2,
                    "duration": round(end_dur, 2),
                    "stage": stages_list[-1]["id"] if stages_list else "stage_5_cooldown",
                    "stage_folder": "99_마무리",
                    "movement_id": "__end__",
                    "movement_name": "수업 마무리 안내",
                })
                curr_time += end_dur + 1.0

        return {
            "total_duration_sec": round(curr_time, 2),
            "events": events,
            "tempo_bpm": bpm,
            "count_style": count_style,
            "beat_override": beat_override,
            "language": lg,
            "coaching_mode": mode,
            "lang_order": lang_order,
            "start_offset_sec": round(start_offset, 4),
            "intro_cue_mode": intro_cue_mode,
        }

    @classmethod
    def _generate_cadence_events(
        cls,
        cadence: str,
        lang: str,
        start_time: float,
        bpm: int,
        stage: str,
        stage_folder: str,
        movement_id: str,
        movement_name: str,
        count_style: str = "groovy_phrase",
    ) -> Tuple[List[Dict[str, Any]], float]:
        lg = normalize_lang_code(lang)
        use_en = lg in ("en_2", "en_3") or lg in ENGLISH_ONLY_LANGS
        bpm_eff = max(70, min(180, int(bpm or 120)))
        beat_sec = 60.0 / bpm_eff
        evs: List[Dict[str, Any]] = []
        t = start_time

        def _mk(
            ev_type: str,
            text: str,
            dur: float,
            min_step: float = 0.0,
            wait_after: float = 0.0,
            track: int = 3,
            beat_active: bool = False,
            force_en: bool = False,
            sound_file: str = "",
            grid_locked: bool = False,
            grid_slot_sec: float = 0.0,
        ) -> Dict[str, Any]:
            d: Dict[str, Any] = {
                "time": round(t, 2),
                "type": ev_type,
                "text": text,
                "sound_file": sound_file,
                "track": track,
                "duration": round(dur, 2),
                "stage": stage,
                "stage_folder": stage_folder,
                "movement_id": movement_id,
                "movement_name": movement_name,
                "bpm": bpm_eff,
            }
            if min_step > 0:
                d["min_step_sec"] = round(min_step, 4)
            if wait_after > 0:
                d["wait_after_sec"] = round(wait_after, 4)
            if beat_active:
                d["beat_active"] = True
            if force_en:
                d["force_en"] = True
            if grid_locked:
                d["grid_locked"] = True
            if grid_slot_sec > 0:
                d["grid_slot_sec"] = round(grid_slot_sec, 4)
            return d

        kr_bars = [
            ["하나!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
            ["둘!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
            ["셋!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
            ["넷!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
            ["다섯!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
            ["여섯!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
            ["일곱!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
            ["여덟!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
        ]
        en_bars = [
            ["One!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
            ["Two!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
            ["Three!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
            ["Four!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
            ["Five!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
            ["Six!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
            ["Seven!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
            ["Eight!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
        ]

        def _append_hold(n_beats: int) -> None:
            nonlocal t
            if n_beats <= 0:
                return
            slot = round(n_beats * beat_sec, 4)
            evs.append(
                _mk(
                    "beat_hold",
                    "",
                    slot,
                    min_step=slot,
                    beat_active=True,
                    grid_locked=True,
                    grid_slot_sec=slot,
                )
            )
            t += slot

        def _append_phrase(txt: str, n_beats: int = 2) -> None:
            nonlocal t
            slot = round(n_beats * beat_sec, 4)
            est = round(min(slot * 0.85, 0.72 if n_beats >= 2 else 0.36), 2)
            evs.append(
                _mk(
                    "count",
                    txt,
                    est,
                    min_step=slot,
                    beat_active=True,
                    force_en=use_en,
                    grid_locked=True,
                    grid_slot_sec=slot,
                )
            )
            t += slot

        def _append_signal(
            tone: str,
            label: str,
            n_beats: int = 1,
            step_sec: Optional[float] = None,
        ) -> None:
            nonlocal t
            slot = round(step_sec if step_sec is not None else (n_beats * beat_sec), 4)
            ev = _mk(
                "signal_beat",
                label,
                0.08,
                min_step=slot,
                beat_active=True,
                grid_locked=True,
                grid_slot_sec=slot,
            )
            ev["signal_tone"] = tone
            ev["time"] = round(t, 3)
            evs.append(ev)
            t += slot

        def _append_hold_sec(slot_sec: float) -> None:
            nonlocal t
            if slot_sec <= 0:
                return
            slot = round(slot_sec, 4)
            evs.append(
                _mk(
                    "beat_hold",
                    "",
                    slot,
                    min_step=slot,
                    beat_active=True,
                    grid_locked=True,
                    grid_slot_sec=slot,
                )
            )
            t += slot

        if cadence in _BEAT_CADENCE_BEATS:
            total_beats = _BEAT_CADENCE_BEATS[cadence]
            bar_openers_kr = ["둘, 둘!", "셋, 둘!", "넷, 둘!", "다섯, 둘!", "여섯, 둘!", "일곱, 둘!"]
            bar_openers_en = ["Two, two!", "Three, two!", "Four, two!", "Five, two!", "Six, two!", "Seven, two!"]
            groove_cues_kr = ["좋아, 리듬 타!", "가볍게 톡톡!", "리듬 맞춰요!"]
            groove_cues_en = ["Keep the beat!", "Nice and light!", "Stay on beat!"]
            p56 = "Five, six!" if use_en else "다섯, 여섯!"
            p78 = "Seven, eight!" if use_en else "일곱, 여덟!"
            p12 = "One, two!" if use_en else "하나, 둘!"
            p34 = "Three, four!" if use_en else "셋, 넷!"
            last_lbl = "Last eight!" if use_en else "마지막!"

            if count_style == "signal_beep":
                for b in range(total_beats):
                    pos8 = b % 8
                    bar_no = (b // 8) + 1
                    is_bar_end = (pos8 == 7) or (total_beats < 8 and b == total_beats - 1)
                    if is_bar_end:
                        tone = "milestone" if (total_beats >= 16 and b == total_beats - 1) else "accent1"
                        lbl = f"🔔 {bar_no}-{pos8 + 1}박"
                    else:
                        tone = "tick"
                        lbl = f"· {pos8 + 1}"
                    _append_signal(tone, lbl, n_beats=1)
            elif count_style == "signal_bar":
                if total_beats == 2:
                    _append_signal("accent1", "🔔 1-1박", n_beats=1)
                    _append_hold(1)
                elif total_beats == 4:
                    _append_signal("accent1", "🔔 1-1박", n_beats=1)
                    _append_hold(3)
                else:
                    n_bars = max(1, total_beats // 8)
                    for b_idx in range(n_bars):
                        t1 = "milestone" if (n_bars >= 2 and b_idx == n_bars - 1) else "accent1"
                        _append_signal(t1, f"🔔 {b_idx + 1}마디-1박", n_beats=1)
                        _append_hold(3)
                        _append_signal("accent5", f"🔔 {b_idx + 1}마디-5박", n_beats=1)
                        _append_hold(3)
            elif count_style == "every_beat":
                bars_src = en_bars if use_en else kr_bars
                flat_words: List[str] = []
                for b in bars_src:
                    flat_words.extend(b)
                for w in flat_words[:total_beats]:
                    _append_phrase(w, n_beats=1)
            elif count_style == "beat_only":
                if total_beats <= 16:
                    _append_hold(total_beats)
                else:
                    _append_hold(total_beats - 4)
                    _append_phrase(p56, 2)
                    _append_phrase(p78, 2)
            elif count_style == "bar_accent":
                if total_beats == 2:
                    _append_phrase(p12, 2)
                elif total_beats == 4:
                    _append_phrase(p12, 2)
                    _append_hold(2)
                else:
                    n_bars = max(1, total_beats // 8)
                    for b_idx in range(n_bars):
                        if b_idx == 0:
                            opener = p12
                        elif b_idx == n_bars - 1:
                            opener = last_lbl
                        else:
                            openers = bar_openers_en if use_en else bar_openers_kr
                            opener = openers[min(b_idx - 1, len(openers) - 1)]
                        _append_phrase(opener, 2)
                        if n_bars >= 2 and b_idx == n_bars - 1:
                            _append_hold(2)
                            _append_phrase(p56, 2)
                            _append_phrase(p78, 2)
                        else:
                            _append_hold(6)
            else:
                # Default: groovy_phrase (natural 2-beat rhythmic chunks)
                if total_beats == 2:
                    _append_phrase(p12, 2)
                elif total_beats == 4:
                    _append_phrase(p12, 2)
                    _append_phrase(p34, 2)
                else:
                    n_bars = max(1, total_beats // 8)
                    for b_idx in range(n_bars):
                        if b_idx == 0:
                            for pair in (p12, p34, p56, p78):
                                _append_phrase(pair, 2)
                        elif b_idx == n_bars - 1:
                            _append_phrase(last_lbl, 2)
                            _append_hold(2)
                            _append_phrase(p56, 2)
                            _append_phrase(p78, 2)
                        else:
                            openers = bar_openers_en if use_en else bar_openers_kr
                            cues = groove_cues_en if use_en else groove_cues_kr
                            _append_phrase(openers[min(b_idx - 1, len(openers) - 1)], 2)
                            _append_hold(2)
                            _append_phrase(cues[(b_idx - 1) % len(cues)], 2)
                            _append_hold(2)

        elif cadence == "reps_3":
            is_sig = count_style in ("signal_beep", "signal_bar")
            rep_step = round(max(0.33 if is_sig else 0.45, min(0.72, beat_sec)), 4)
            if is_sig:
                for i, tone in enumerate(("accent1", "tick", "milestone"), 1):
                    _append_signal(tone, f"🔔 {i}회", step_sec=rep_step)
            else:
                words = ["One!", "Two!", "Three!"] if use_en else ["하나!", "둘!", "셋!"]
                for w in words:
                    evs.append(
                        _mk(
                            "count",
                            w,
                            round(min(0.40, rep_step * 0.85), 2),
                            min_step=rep_step,
                            beat_active=True,
                            force_en=use_en,
                            grid_locked=True,
                            grid_slot_sec=rep_step,
                        )
                    )
                    t += rep_step

        elif cadence == "reps_5x2":
            is_sig = count_style in ("signal_beep", "signal_bar")
            rep_step = round(max(0.33 if is_sig else 0.45, min(0.72, beat_sec)), 4)
            turn_slot = round(max(0.85, 2.0 * rep_step), 4)
            front_lbl = "Front!" if use_en else "앞으로!"
            turn_lbl = "Turn around!" if use_en else "바로 돌아서!"
            five_words = ["One!", "Two!", "Three!", "Four!", "Five!"] if use_en else ["하나!", "둘!", "셋!", "넷!", "다섯!"]

            evs.append(
                _mk(
                    "pre_cue",
                    front_lbl,
                    round(min(0.45, rep_step * 0.88), 2),
                    min_step=rep_step,
                    beat_active=True,
                    force_en=use_en,
                    grid_locked=True,
                    grid_slot_sec=rep_step,
                )
            )
            t += rep_step
            if is_sig:
                for i, tone in enumerate(("accent1", "tick", "tick", "tick", "milestone"), 1):
                    _append_signal(tone, f"🔔 앞 {i}회", step_sec=rep_step)
            else:
                for w in five_words:
                    evs.append(
                        _mk(
                            "count",
                            w,
                            round(min(0.40, rep_step * 0.85), 2),
                            min_step=rep_step,
                            beat_active=True,
                            force_en=use_en,
                            grid_locked=True,
                            grid_slot_sec=rep_step,
                        )
                    )
                    t += rep_step
            evs.append(
                _mk(
                    "pre_cue",
                    turn_lbl,
                    round(min(0.80, turn_slot * 0.86), 2),
                    min_step=turn_slot,
                    beat_active=True,
                    force_en=use_en,
                    grid_locked=True,
                    grid_slot_sec=turn_slot,
                )
            )
            t += turn_slot
            if is_sig:
                for i, tone in enumerate(("accent1", "tick", "tick", "tick", "milestone"), 1):
                    _append_signal(tone, f"🔔 뒤 {i}회", step_sec=rep_step)
            else:
                for w in five_words:
                    evs.append(
                        _mk(
                            "count",
                            w,
                            round(min(0.40, rep_step * 0.85), 2),
                            min_step=rep_step,
                            beat_active=True,
                            force_en=use_en,
                            grid_locked=True,
                            grid_slot_sec=rep_step,
                        )
                    )
                    t += rep_step

        elif cadence in ("reps_50", "reps_100"):
            cycles = 5 if cadence == "reps_50" else 10
            is_sig = count_style in ("signal_beep", "signal_bar")
            slot_step = round(max(0.33 if is_sig else 0.42, min(0.68, beat_sec)), 4)
            if is_sig:
                total_reps = cycles * 10
                for i in range(1, total_reps + 1):
                    m10 = i % 10
                    if m10 == 0:
                        _append_signal("milestone", f"🔔 {i}개!", step_sec=slot_step)
                    elif m10 == 1:
                        _append_signal("accent1", f"🔔 {i}", step_sec=slot_step)
                    elif m10 == 5:
                        _append_signal("accent5", f"🔔 {i}", step_sec=slot_step)
                    elif count_style == "signal_beep":
                        _append_signal("tick", f"· {i}", step_sec=slot_step)
                    else:
                        _append_hold_sec(slot_step)
            else:
                kr_units = ["하나", "둘", "셋", "넷", "다섯", "여섯", "일곱", "여덟", "아홉"]
                kr_tens = ["열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔", "백"]
                en_units = ["One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine"]
                en_tens = ["Ten", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety", "One hundred"]
                units = en_units if use_en else kr_units
                tens = en_tens if use_en else kr_tens

                for c_idx in range(cycles):
                    for u in units:
                        evs.append(
                            _mk(
                                "count",
                                f"{u}!",
                                round(min(0.38, slot_step * 0.84), 2),
                                min_step=slot_step,
                                beat_active=True,
                                force_en=use_en,
                                grid_locked=True,
                                grid_slot_sec=slot_step,
                            )
                        )
                        t += slot_step
                    evs.append(
                        _mk(
                            "count",
                            f"{tens[c_idx]}!",
                            round(min(0.42, slot_step * 0.90), 2),
                            min_step=slot_step,
                            beat_active=True,
                            force_en=use_en,
                            grid_locked=True,
                            grid_slot_sec=slot_step,
                        )
                    )
                    t += slot_step

            evs.append(_mk("bell", "[급수 목표 달성]", 0.65, wait_after=0.15, track=1, sound_file="stage_bell.wav"))
            t += 0.80
            if cadence == "reps_50":
                done_txt = (
                    "50개 완료! 유치부 급수 통과입니다!"
                    if lg == "kr"
                    else ("Fifty jumps complete! Kindergarten grade passed!" if lg in ENGLISH_ONLY_LANGS else "50개 완료! Fifty jumps complete!")
                )
            else:
                done_txt = (
                    "100개 완료! 초등부 급수 통과! 아주 잘했습니다!"
                    if lg == "kr"
                    else ("One hundred complete! Elementary grade passed!" if lg in ENGLISH_ONLY_LANGS else "100개 완료! One hundred complete!")
                )
            done_dur = max(1.6, len(done_txt) * (0.095 if lg == "kr" else 0.068))
            evs.append(_mk("voice", done_txt, round(done_dur, 2), wait_after=0.5, track=2))
            t += done_dur + 0.5

        elif cadence in ("reps_10", "reps_20", "reps_30"):
            total_reps = 10 if cadence == "reps_10" else (20 if cadence == "reps_20" else 30)
            is_sig = count_style in ("signal_beep", "signal_bar")
            rep_step = round(max(0.33 if is_sig else 0.40, min(0.68, beat_sec)), 4)
            if is_sig:
                for i in range(1, total_reps + 1):
                    m10 = i % 10
                    if m10 == 0:
                        _append_signal("milestone", f"🔔 {i}회!", step_sec=rep_step)
                    elif m10 == 1:
                        _append_signal("accent1", f"🔔 {i}", step_sec=rep_step)
                    elif m10 == 5:
                        _append_signal("accent5", f"🔔 {i}", step_sec=rep_step)
                    elif count_style == "signal_beep":
                        _append_signal("tick", f"· {i}", step_sec=rep_step)
                    else:
                        _append_hold_sec(rep_step)
            else:
                kr_nums = [
                    "하나", "둘", "셋", "넷", "다섯", "여섯", "일곱", "여덟", "아홉", "열",
                    "열하나", "열둘", "열셋", "열넷", "열다섯", "열여섯", "열일곱", "열여덟", "열아홉", "스물",
                    "스물하나", "스물둘", "스물셋", "스물넷", "스물다섯", "스물여섯", "스물일곱", "스물여덟", "스물아홉", "서른",
                ]
                en_nums = [
                    "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten",
                    "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen", "Twenty",
                    "21", "22", "23", "24", "25", "26", "27", "28", "29", "Thirty",
                ]
                words = (en_nums if use_en else kr_nums)[:total_reps]
                for w in words:
                    evs.append(
                        _mk(
                            "count",
                            f"{w}!",
                            0.34,
                            min_step=rep_step,
                            beat_active=True,
                            force_en=use_en,
                            grid_locked=True,
                            grid_slot_sec=rep_step,
                        )
                    )
                    t += rep_step

        elif cadence in ("speed_30s", "speed_60s"):
            total_s = 30.0 if cadence == "speed_30s" else 60.0
            prep_txt = (
                "준비! 3, 2, 1!"
                if lg == "kr"
                else ("Ready! Three, two, one!" if lg in ENGLISH_ONLY_LANGS else "준비! Three, two, one!")
            )
            evs.append(_mk("voice", prep_txt, 1.5, wait_after=0.35, track=2))
            t += 1.85
            evs.append(_mk("whistle", "[시작 휘슬]", 0.65, wait_after=0.2, track=1, sound_file="whistle.wav"))
            t += 0.85

            if total_s == 30.0:
                mid_txt = "15초 통과! 끝까지 빠르게!" if lg == "kr" else ("Halfway! Keep pushing!" if lg in ENGLISH_ONLY_LANGS else "15초 통과! Keep pushing!")
                w1, w2 = 13.5, 9.0
                evs.append(_mk("voice", mid_txt, 1.3, wait_after=w1, track=2, beat_active=True))
                # Pre-wait before halfway cue
                evs[-1]["wait_after_sec"] = w2
                # Insert silent spacer via previous whistle wait_after
                evs[-2]["wait_after_sec"] = w1
                t += w1 + 1.3 + w2
            else:
                c20 = "20초 통과!" if lg == "kr" else "Twenty seconds!"
                c40 = "40초 통과! 마지막 스퍼트!" if lg == "kr" else ("Forty seconds! Final push!" if lg in ENGLISH_ONLY_LANGS else "40초 통과! Final push!")
                evs[-1]["wait_after_sec"] = 18.5
                t += 18.5
                evs.append(_mk("voice", c20, 1.1, wait_after=18.5, track=2, beat_active=True))
                t += 19.6
                evs.append(_mk("voice", c40, 1.3, wait_after=13.5, track=2, beat_active=True))
                t += 14.8

            cd_nums = ["Five!", "Four!", "Three!", "Two!", "One!"] if use_en else ["5!", "4!", "3!", "2!", "1!"]
            for cn in cd_nums:
                evs.append(_mk("count", cn, 0.45, min_step=1.0, track=3, beat_active=True, force_en=use_en))
                t += 1.0
            evs.append(_mk("whistle", "[종료 휘슬]", 0.65, wait_after=0.15, track=1, sound_file="whistle.wav"))
            t += 0.80
            stop_txt = "그만! 개수를 확인하세요!" if lg == "kr" else ("Stop! Count your jumps!" if lg in ENGLISH_ONLY_LANGS else "그만! Stop and count!")
            evs.append(_mk("voice", stop_txt, 1.3, wait_after=0.5, track=2))
            t += 1.8

        elif cadence == "hold_15s":
            pre_txt = (
                "호흡하며 깊게 늘려줍니다! 5초 전..."
                if lg == "kr"
                else ("Keep breathing steadily... five seconds left!" if lg in ENGLISH_ONLY_LANGS else "호흡하며 유지! Five seconds!")
            )
            relax_txt = "바로!" if lg == "kr" else ("Relax!" if lg in ENGLISH_ONLY_LANGS else "바로! Relax!")
            evs.append(_mk("voice", pre_txt, 1.6, wait_after=9.0, track=2))
            t += 10.6
            for cn in ("4", "3", "2", "1"):
                evs.append(_mk("count", cn, 0.48, min_step=1.0, track=3, force_en=use_en))
                t += 1.0
            evs.append(_mk("voice", relax_txt, 0.8, track=2))
            t += 1.1

        elif cadence == "breathing":
            if lg == "kr":
                steps = [
                    ("숨을 깊게 들이마시고...", 1.7, 2.0),
                    ("천천히 길게 내쉽니다...", 1.7, 2.2),
                    ("한 번 더 깊게 들이마시고...", 1.7, 2.0),
                    ("편안하게 내쉽니다.", 1.6, 1.2),
                ]
            elif lg in ENGLISH_ONLY_LANGS:
                steps = [
                    ("Breathe in deeply through your nose...", 1.8, 2.0),
                    ("Breathe out slowly and relax...", 1.8, 2.2),
                    ("One more deep breath in...", 1.8, 2.0),
                    ("And let it all out gently.", 1.7, 1.2),
                ]
            else:
                steps = [
                    ("숨을 깊게 들이마시고... Breathe in!", 1.9, 2.0),
                    ("천천히 내쉽니다... Breathe out!", 1.9, 2.2),
                    ("한 번 더 들이마시고... Deep breath in!", 1.9, 2.0),
                    ("편안하게 내쉽니다... Relax!", 1.8, 1.2),
                ]
            for s_txt, d_est, wait_s in steps:
                evs.append(_mk("voice", s_txt, d_est, wait_after=wait_s, track=2))
                t += d_est + wait_s

        elif cadence in ("practice_60s", "practice_90s", "practice_120s"):
            total_s = 60.0 if cadence == "practice_60s" else (90.0 if cadence == "practice_90s" else 120.0)
            evs.append(_mk("whistle", "[연습 시작 휘슬]", 0.65, track=1, sound_file="whistle.wav", beat_active=True, grid_locked=True, grid_slot_sec=1.0))
            t += 1.0

            if total_s == 60.0:
                evs.append(_mk("beat_hold", "", 29.0, min_step=29.0, track=3, beat_active=True, grid_locked=True, grid_slot_sec=29.0))
                t += 29.0
                c30 = "30초 남았습니다! 끝까지 힘내세요!" if lg == "kr" else ("Thirty seconds left! Keep going!" if lg in ENGLISH_ONLY_LANGS else "30초 남았습니다! Thirty seconds left!")
                evs.append(_mk("voice", c30, 1.8, track=2, beat_active=True, grid_locked=True, grid_slot_sec=20.0))
                t += 20.0
            elif total_s == 90.0:
                evs.append(_mk("beat_hold", "", 44.0, min_step=44.0, track=3, beat_active=True, grid_locked=True, grid_slot_sec=44.0))
                t += 44.0
                c45 = "절반 지났습니다! 끝까지 집중하세요!" if lg == "kr" else ("Halfway there! Stay focused!" if lg in ENGLISH_ONLY_LANGS else "절반 지났습니다! Halfway there!")
                evs.append(_mk("voice", c45, 1.8, track=2, beat_active=True, grid_locked=True, grid_slot_sec=15.0))
                t += 15.0
                c30 = "30초 남았습니다!" if lg == "kr" else ("Thirty seconds left!" if lg in ENGLISH_ONLY_LANGS else "30초 남았습니다! Thirty seconds!")
                evs.append(_mk("voice", c30, 1.3, track=2, beat_active=True, grid_locked=True, grid_slot_sec=20.0))
                t += 20.0
            else:
                evs.append(_mk("beat_hold", "", 59.0, min_step=59.0, track=3, beat_active=True, grid_locked=True, grid_slot_sec=59.0))
                t += 59.0
                c60 = "1분 지났습니다! 절반 남았습니다!" if lg == "kr" else ("One minute done! Halfway there!" if lg in ENGLISH_ONLY_LANGS else "1분 지났습니다! Halfway there!")
                evs.append(_mk("voice", c60, 1.8, track=2, beat_active=True, grid_locked=True, grid_slot_sec=30.0))
                t += 30.0
                c30 = "30초 남았습니다!" if lg == "kr" else ("Thirty seconds left!" if lg in ENGLISH_ONLY_LANGS else "30초 남았습니다! Thirty seconds!")
                evs.append(_mk("voice", c30, 1.3, track=2, beat_active=True, grid_locked=True, grid_slot_sec=20.0))
                t += 20.0

            c10 = "10초 남았습니다!" if lg == "kr" else ("Ten seconds left!" if lg in ENGLISH_ONLY_LANGS else "10초 남았습니다! Ten seconds!")
            evs.append(_mk("voice", c10, 1.2, track=2, beat_active=True, grid_locked=True, grid_slot_sec=5.0))
            t += 5.0

            cd_nums = ["Five!", "Four!", "Three!", "Two!", "One!"] if use_en else ["5!", "4!", "3!", "2!", "1!"]
            for cn in cd_nums:
                evs.append(_mk("count", cn, 0.45, min_step=1.0, track=3, beat_active=True, force_en=use_en, grid_locked=True, grid_slot_sec=1.0))
                t += 1.0
            evs.append(_mk("whistle", "[연습 종료 휘슬]", 0.65, track=1, sound_file="whistle.wav", grid_locked=True, grid_slot_sec=0.85))
            t += 0.85

        elif cadence in ("rest_30s", "rest_60s", "rest_90s"):
            total_s = 30.0 if cadence == "rest_30s" else (60.0 if cadence == "rest_60s" else 90.0)
            evs.append(_mk("bell", "[휴식 시작 차임]", 0.65, track=1, sound_file="stage_bell.wav", beat_active=False, grid_locked=True, grid_slot_sec=1.0))
            t += 1.0

            if total_s == 30.0:
                evs.append(_mk("beat_hold", "", 19.0, min_step=19.0, track=3, beat_active=False, grid_locked=True, grid_slot_sec=19.0))
                t += 19.0
                r_prep = "10초 뒤 다음 연습을 시작합니다! 준비하세요!" if lg == "kr" else ("Ten seconds! Get ready for next round!" if lg in ENGLISH_ONLY_LANGS else "10초 전! Get ready!")
                evs.append(_mk("voice", r_prep, 1.8, track=2, beat_active=False, grid_locked=True, grid_slot_sec=5.0))
                t += 5.0
            elif total_s == 60.0:
                evs.append(_mk("beat_hold", "", 44.0, min_step=44.0, track=3, beat_active=False, grid_locked=True, grid_slot_sec=44.0))
                t += 44.0
                r_prep = "15초 뒤 다음 연습을 시작합니다! 줄을 잡고 자리에서 준비해 주세요!" if lg == "kr" else ("Fifteen seconds left! Grab your rope and get ready!" if lg in ENGLISH_ONLY_LANGS else "15초 뒤 시작! Grab your rope and get ready!")
                evs.append(_mk("voice", r_prep, 2.2, track=2, beat_active=False, grid_locked=True, grid_slot_sec=10.0))
                t += 10.0
            else:
                evs.append(_mk("beat_hold", "", 74.0, min_step=74.0, track=3, beat_active=False, grid_locked=True, grid_slot_sec=74.0))
                t += 74.0
                r_prep = "15초 뒤 다음 연습을 시작합니다! 줄을 잡고 자리에서 준비해 주세요!" if lg == "kr" else ("Fifteen seconds left! Grab your rope and get ready!" if lg in ENGLISH_ONLY_LANGS else "15초 뒤 시작! Grab your rope and get ready!")
                evs.append(_mk("voice", r_prep, 2.2, track=2, beat_active=False, grid_locked=True, grid_slot_sec=10.0))
                t += 10.0

            cd_nums = ["Five!", "Four!", "Three!", "Two!", "One!"] if use_en else ["5!", "4!", "3!", "2!", "1!"]
            for cn in cd_nums:
                evs.append(_mk("count", cn, 0.45, min_step=1.0, track=3, beat_active=False, force_en=use_en, grid_locked=True, grid_slot_sec=1.0))
                t += 1.0

        return evs, max(0.0, t - start_time)

    @classmethod
    def cascade_realign_events(
        cls,
        events: List[Dict[str, Any]],
        trans_gap_sec: float = 0.45,
        start_offset_sec: float = 1.0,
    ) -> Tuple[List[Dict[str, Any]], List[Tuple[int, int]], List[Tuple[int, int, int]], float]:
        """
        Realigns all events sequentially using actual synthesized audio durations,
        and computes duck_segments + beat_windows [(start_ms, end_ms, bpm)].
        """
        realigned: List[Dict[str, Any]] = []
        duck_segments: List[Tuple[int, int]] = []
        beat_windows: List[Tuple[int, int, int]] = []
        curr_t = max(0.0, float(start_offset_sec))

        active_win_start_ms: Optional[int] = None
        active_win_bpm: int = 120

        for ev in events:
            dur = max(0.20, float(ev.get("duration", 0.8) or 0.8))
            ev_type = ev.get("type", "voice")
            wait_after = float(ev.get("wait_after_sec", 0.0) or 0.0)
            min_step = float(ev.get("min_step_sec", 0.0) or 0.0)

            ev["time"] = round(curr_t, 3 if ev.get("grid_locked") else 2)
            realigned.append(ev)

            if ev_type == "voice":
                start_ms = int(curr_t * 1000)
                end_ms = int((curr_t + dur + 0.22) * 1000)
                duck_segments.append((start_ms, end_ms))

            if ev.get("grid_locked") and float(ev.get("grid_slot_sec", 0.0) or 0.0) > 0:
                slot = float(ev["grid_slot_sec"])
                step = max(slot, dur + 0.15) if ev_type == "voice" else slot
            elif ev_type in ("count", "pre_cue", "beat_hold"):
                step = max(dur + 0.015, min_step)
                if wait_after > 0:
                    step = max(step, dur + wait_after)
            elif ev_type in ("next_voice", "whistle", "bell", "beep"):
                step = dur + max(0.20, wait_after)
            else:
                step = (dur + wait_after) if wait_after > 0 else max(dur + trans_gap_sec, min_step)

            if ev.get("beat_active"):
                ev_bpm = int(ev.get("bpm", 120) or 120)
                if active_win_start_ms is None:
                    active_win_start_ms = int(curr_t * 1000)
                    active_win_bpm = ev_bpm
                elif ev_bpm != active_win_bpm:
                    beat_windows.append((active_win_start_ms, int(curr_t * 1000), active_win_bpm))
                    active_win_start_ms = int(curr_t * 1000)
                    active_win_bpm = ev_bpm
            else:
                if active_win_start_ms is not None:
                    beat_windows.append((active_win_start_ms, int(curr_t * 1000), active_win_bpm))
                    active_win_start_ms = None

            curr_t += step

        if active_win_start_ms is not None:
            beat_windows.append((active_win_start_ms, int(curr_t * 1000), active_win_bpm))

        total_dur = round(curr_t + 1.0, 2)
        return realigned, duck_segments, beat_windows, total_dur

    @staticmethod
    def synthesize_beat_guide(
        total_duration_ms: int,
        beat_windows: List[Tuple[int, int, int]],
        default_bpm: int = 120,
        gain_db: float = -8.0,
    ) -> AudioSegment:
        """
        Synthesizes a groovy 4/4 jump-rope drum guide (kick on 1/3, hand-clap/rim on 2/4,
        plus airy off-beat 8th-note closed hi-hat) aligned strictly to beat_windows.
        """
        sr = 44100
        total_samples = max(1, int(total_duration_ms * sr / 1000))
        buf = np.zeros(total_samples, dtype=np.float32)
        rng = np.random.default_rng(42)

        def _make_kick(bar_downbeat: bool) -> np.ndarray:
            dur_s = 0.085
            t = np.linspace(0.0, dur_s, int(sr * dur_s), endpoint=False)
            f_start = 155.0 if bar_downbeat else 135.0
            f_end = 44.0
            inst_freq = f_end + (f_start - f_end) * np.exp(-34.0 * t)
            phase = 2.0 * np.pi * np.cumsum(inst_freq) / sr
            body = np.sin(phase) * np.exp(-28.0 * t)
            attack = np.sin(2.0 * np.pi * 1150.0 * t) * np.exp(-95.0 * t) * (0.35 if bar_downbeat else 0.18)
            amp = 0.85 if bar_downbeat else 0.68
            return (amp * (0.78 * body + attack)).astype(np.float32)

        def _make_clap() -> np.ndarray:
            dur_s = 0.065
            n = int(sr * dur_s)
            t = np.linspace(0.0, dur_s, n, endpoint=False)
            noise = rng.normal(0.0, 1.0, n).astype(np.float32)
            # Simple first-order high-pass to keep clap crisp and bright
            hp = np.concatenate([[noise[0]], noise[1:] - 0.72 * noise[:-1]])
            clap_env = (
                np.exp(-75.0 * t)
                + 0.65 * np.exp(-75.0 * np.maximum(0.0, t - 0.008)) * (t >= 0.008)
                + 0.40 * np.exp(-65.0 * np.maximum(0.0, t - 0.016)) * (t >= 0.016)
            )
            wood = 0.35 * np.sin(2.0 * np.pi * 760.0 * t) * np.exp(-68.0 * t)
            return (0.42 * hp * clap_env + wood).astype(np.float32)

        def _make_hihat() -> np.ndarray:
            dur_s = 0.020
            n = int(sr * dur_s)
            t = np.linspace(0.0, dur_s, n, endpoint=False)
            noise = rng.normal(0.0, 1.0, n).astype(np.float32)
            hp = np.concatenate([[noise[0]], noise[1:] - 0.88 * noise[:-1]])
            return (0.16 * hp * np.exp(-160.0 * t)).astype(np.float32)

        kick_bar1 = _make_kick(True)
        kick_norm = _make_kick(False)
        clap_hit = _make_clap()
        hihat_hit = _make_hihat()

        def _mix(pos_ms: float, clip: np.ndarray) -> None:
            pos = int(pos_ms * sr / 1000.0)
            end_pos = min(total_samples, pos + len(clip))
            if end_pos > pos >= 0:
                buf[pos:end_pos] += clip[: end_pos - pos]

        for w_start_ms, w_end_ms, w_bpm in beat_windows:
            bpm_eff = max(70, min(180, int(w_bpm or default_bpm)))
            step_ms = 60000.0 / bpm_eff
            cur_ms = float(max(0, w_start_ms))
            beat_idx = 0
            while cur_ms < w_end_ms:
                mod4 = beat_idx % 4
                if mod4 == 0:
                    _mix(cur_ms, kick_bar1 if (beat_idx % 8 == 0) else kick_norm)
                elif mod4 in (1, 3):
                    _mix(cur_ms, clap_hit)
                else:
                    _mix(cur_ms, kick_norm)
                off_ms = cur_ms + 0.5 * step_ms
                if off_ms < w_end_ms:
                    _mix(off_ms, hihat_hit)
                cur_ms += step_ms
                beat_idx += 1

        peak = float(np.max(np.abs(buf))) if len(buf) else 0.0
        if peak > 0.95:
            buf = buf * (0.95 / peak)

        pcm = (np.clip(buf, -1.0, 1.0) * 32767.0).astype(np.int16)
        seg = AudioSegment(
            pcm.tobytes(),
            frame_rate=sr,
            sample_width=2,
            channels=1,
        )
        if gain_db != 0.0:
            seg = seg + gain_db
        return seg

    @staticmethod
    def ensure_beat_signal_wavs(cache_dir: str) -> Dict[str, str]:
        """Generates & caches crisp studio signal-tone beat cue WAVs (44.1 kHz mono)."""
        os.makedirs(cache_dir, exist_ok=True)
        sr = 44100
        specs = {
            "accent1": (0.058, 1318.5, 2637.0, 0.22, 0.0025, 52.0, 0.004, 0.88),
            "accent5": (0.048, 1046.5, 2093.0, 0.18, 0.0025, 62.0, 0.004, 0.72),
            "tick": (0.036, 880.0, 1760.0, 0.12, 0.0020, 88.0, 0.003, 0.52),
            "milestone": (0.095, 1568.0, 2349.3, 0.30, 0.0025, 32.0, 0.005, 0.90),
        }
        out: Dict[str, str] = {}
        for tone, (dur_s, f1, f2, h2_amp, atk_s, decay, tail_s, peak) in specs.items():
            wav_path = os.path.join(cache_dir, f"jr_sig_v1_{tone}.wav")
            out[tone] = wav_path
            if os.path.exists(wav_path) and os.path.getsize(wav_path) >= 100:
                continue
            n = int(round(sr * dur_s))
            t = np.linspace(0.0, dur_s, n, endpoint=False)
            sig = np.sin(2.0 * np.pi * f1 * t) + h2_amp * np.sin(2.0 * np.pi * f2 * t)
            env = np.exp(-decay * t)
            atk_n = max(1, int(round(sr * atk_s)))
            if atk_n < n:
                env[:atk_n] *= np.linspace(0.0, 1.0, atk_n, endpoint=False)
            tail_n = max(1, int(round(sr * tail_s)))
            if tail_n < n:
                env[-tail_n:] *= np.linspace(1.0, 0.0, tail_n, endpoint=False)
            wave = sig * env
            max_abs = float(np.max(np.abs(wave))) if len(wave) else 0.0
            if max_abs > 0.0:
                wave = wave * (peak / max_abs)
            pcm = (np.clip(wave, -1.0, 1.0) * 32767.0).astype(np.int16)
            seg = AudioSegment(pcm.tobytes(), frame_rate=sr, sample_width=2, channels=1)
            tmp_path = f"{wav_path}.{uuid.uuid4().hex[:6]}.tmp.wav"
            seg.export(tmp_path, format="wav")
            os.replace(tmp_path, wav_path)
        return out

    @staticmethod
    def _probe_audio_duration_sec(file_path: str) -> float:
        if not file_path or not os.path.exists(file_path):
            return 0.0
        try:
            import soundfile as sf
            info = sf.info(file_path)
            if info.frames > 0 and info.samplerate > 0:
                return float(info.frames) / float(info.samplerate)
        except Exception:
            pass
        if file_path.lower().endswith(".wav"):
            try:
                import wave
                with wave.open(file_path, "rb") as wf:
                    return float(wf.getnframes()) / float(max(wf.getframerate(), 1))
            except Exception:
                pass
        try:
            seg = AudioSegment.from_file(file_path)
            return len(seg) / 1000.0
        except Exception:
            return 0.0

    @staticmethod
    def _detect_bgm_beat_grid_numpy(file_path: str) -> Tuple[Optional[int], float]:
        """Pure-numpy beat-grid detector fallback when librosa is unavailable."""
        y: Optional[np.ndarray] = None
        sr = 0
        try:
            import soundfile as sf
            info = sf.info(file_path)
            sr_read = int(info.samplerate or 0)
            if sr_read > 0:
                max_samples = max(1, int(sr_read * 45.0))
                data, sr_actual = sf.read(
                    file_path, frames=max_samples, dtype="float32", always_2d=False
                )
                y = np.mean(data, axis=1) if data.ndim > 1 else data
                sr = int(sr_actual)
        except Exception:
            y = None

        if y is None:
            try:
                import subprocess
                ffmpeg_bin = getattr(AudioSegment, "converter", None) or "ffmpeg"
                cmd = [
                    ffmpeg_bin, "-v", "error", "-t", "45", "-i", file_path,
                    "-ac", "1", "-ar", "11025", "-f", "s16le", "pipe:1",
                ]
                run_kw = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "timeout": 15}
                if os.name == "nt":
                    run_kw["creationflags"] = 0x08000000
                res = subprocess.run(cmd, **run_kw)
                if res.returncode == 0 and res.stdout:
                    samples = np.frombuffer(res.stdout, dtype=np.int16)
                    if samples.size > 0:
                        y = samples.astype(np.float32) / 32768.0
                        sr = 11025
            except Exception:
                y = None

        if y is None:
            try:
                seg = AudioSegment.from_file(file_path)[:45000]
                seg = seg.set_channels(1).set_frame_rate(11025)
                y = np.array(seg.get_array_of_samples(), dtype=np.float32) / 32768.0
                sr = 11025
            except Exception:
                return None, 0.0

        if y is None or sr <= 0 or len(y) < sr * 2:
            return None, 0.0

        # Downsample cleanly to ~11025 Hz if higher for fast O(N) onset computation
        if sr > 16000:
            decim = max(1, sr // 11025)
            y = y[::decim]
            sr = sr // decim

        env_sr = 200.0
        hop = max(1, int(round(sr / env_sr)))
        env_sr = sr / float(hop)
        usable = (len(y) // hop) * hop
        if usable < hop * 40:
            return None, 0.0

        frames = np.abs(y[:usable].reshape(-1, hop))
        energy = np.sqrt(np.mean(frames * frames, axis=1))
        flux = np.maximum(0.0, np.diff(energy, prepend=energy[0]))
        win_len = max(5, int(round(0.30 * env_sr)))
        kernel = np.ones(win_len, dtype=np.float32) / float(win_len)
        local_mean = np.convolve(flux, kernel, mode="same")
        onset = np.maximum(0.0, flux - local_mean)
        if float(np.max(onset)) <= 1e-8:
            return None, 0.0

        n_frames = len(onset)
        best_bpm = 120
        best_score = -1.0
        for cand_bpm in range(90, 161):
            period = (60.0 * env_sr) / float(cand_bpm)
            score = 0.0
            for mult in (1, 2, 4):
                lag = int(round(mult * period))
                if lag < n_frames:
                    score += float(np.dot(onset[:-lag], onset[lag:])) / float(n_frames - lag)
            # Mild prior toward jump-rope range (~120 BPM) to break exact 2x octave ties
            prior = 1.0 + 0.05 * np.exp(-0.5 * ((cand_bpm - 122.0) / 22.0) ** 2)
            score *= prior
            if score > best_score:
                best_score = score
                best_bpm = cand_bpm

        period_f = (60.0 * env_sr) / float(best_bpm)
        n_bins = max(4, int(round(period_f)))
        idx_arr = np.arange(n_frames, dtype=np.float32)
        bins = np.mod(np.round(np.mod(idx_arr, period_f)), n_bins).astype(np.int32)
        phase_energy = np.bincount(bins, weights=onset, minlength=n_bins)
        best_phase = int(np.argmax(phase_energy))
        first_beat_sec = float(best_phase) / env_sr
        beat_sec = 60.0 / float(best_bpm)
        first_beat_sec = first_beat_sec % beat_sec
        return best_bpm, round(first_beat_sec, 3)

    @classmethod
    def detect_bgm_beat_grid(cls, file_path: str) -> Dict[str, Any]:
        """Estimates BGM BPM, first beat offset (sec), and total duration (sec)."""
        if not file_path or not os.path.exists(file_path):
            return {"bpm": None, "first_beat_sec": 0.0, "duration_sec": 0.0}

        duration_sec = cls._probe_audio_duration_sec(file_path)

        # 1. Primary detector via librosa
        try:
            import librosa
            y, sr = librosa.load(file_path, sr=22050, mono=True, duration=45.0)
            if y is not None and len(y) >= sr * 2:
                tempo, beat_frames = librosa.beat.beat_track(y=y, sr=sr)
                tempo_val = float(np.asarray(tempo).flat[0]) if isinstance(tempo, (list, tuple, np.ndarray)) else float(tempo)
                if tempo_val > 0:
                    while tempo_val < 95.0:
                        tempo_val *= 2.0
                    while tempo_val > 155.0:
                        tempo_val /= 2.0
                    bpm_int = int(round(tempo_val))
                    beat_sec = 60.0 / max(bpm_int, 70)
                    first_beat = 0.0
                    if beat_frames is not None and len(beat_frames) > 0:
                        times = librosa.frames_to_time(beat_frames, sr=sr)
                        if len(times) > 0:
                            first_beat = float(times[0]) % beat_sec
                    return {
                        "bpm": bpm_int,
                        "first_beat_sec": round(first_beat, 3),
                        "duration_sec": round(duration_sec, 3),
                    }
        except Exception:
            pass

        # 2. Pure-numpy fallback
        bpm_np, first_np = cls._detect_bgm_beat_grid_numpy(file_path)
        return {
            "bpm": bpm_np,
            "first_beat_sec": round(first_np, 3),
            "duration_sec": round(duration_sec, 3),
        }

    @classmethod
    def detect_bgm_bpm(cls, file_path: str) -> Optional[int]:
        """Estimates music BPM from the first 45s (normalized to 95~155 BPM)."""
        return cls.detect_bgm_beat_grid(file_path).get("bpm")


class JumpRopePatternManager:
    """Manages saving, listing, loading, deleting, and autosaving music jump rope routines."""

    def __init__(self, patterns_dir: Optional[str] = None):
        self.patterns_dir = patterns_dir or os.path.join("projects", "jump_rope_patterns")
        os.makedirs(self.patterns_dir, exist_ok=True)
        self.autosave_path = os.path.join(self.patterns_dir, "_autosave_last_state.json")

    def _safe_filename(self, name: str) -> str:
        clean = re.sub(r'[\\/:*?"<>|\r\n]+', "_", (name or "").strip()).strip(". _")
        if not clean:
            clean = "jr_routine"
        short_hash = hashlib.md5(name.encode("utf-8", errors="ignore")).hexdigest()[:6]
        return f"{clean[:40]}_{short_hash}.json"

    def save_pattern(self, name: str, data: Dict[str, Any]) -> str:
        os.makedirs(self.patterns_dir, exist_ok=True)
        clean_name = (name or "").strip() or "이름 없는 줄넘기 루틴"
        payload = dict(data)
        payload["pattern_name"] = clean_name
        file_path = os.path.join(self.patterns_dir, self._safe_filename(clean_name))
        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return file_path

    def list_patterns(self) -> List[Dict[str, Any]]:
        if not os.path.isdir(self.patterns_dir):
            return []
        items: List[Dict[str, Any]] = []
        for fname in sorted(os.listdir(self.patterns_dir)):
            if not fname.lower().endswith(".json") or fname.startswith("_"):
                continue
            fp = os.path.join(self.patterns_dir, fname)
            try:
                with open(fp, "r", encoding="utf-8") as f:
                    data = json.load(f)
                moves = data.get("movements", [])
                enabled_cnt = sum(1 for m in moves if m.get("enabled", True))
                items.append({
                    "name": data.get("pattern_name") or os.path.splitext(fname)[0],
                    "language": normalize_lang_code(data.get("language", "kr")),
                    "move_count": enabled_cnt,
                    "stage_count": len(data.get("stages", [])),
                    "file_path": fp,
                })
            except Exception:
                continue
        return items

    def load_pattern(self, file_path: str) -> Dict[str, Any]:
        with open(file_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def delete_pattern(self, file_path: str) -> bool:
        try:
            if file_path and os.path.exists(file_path):
                os.remove(file_path)
                return True
        except Exception:
            pass
        return False

    def save_autosave(self, data: Dict[str, Any]) -> str:
        os.makedirs(self.patterns_dir, exist_ok=True)
        with open(self.autosave_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return self.autosave_path

    def load_autosave(self) -> Optional[Dict[str, Any]]:
        if not os.path.exists(self.autosave_path):
            return None
        try:
            with open(self.autosave_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) and data.get("movements") else None
        except Exception:
            return None

    def clear_autosave(self) -> bool:
        return self.delete_pattern(self.autosave_path)
