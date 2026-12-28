"""
Warmup, Stretching & Conditioning Engine (합기도·음악줄넘기 준비운동·스트레칭 통합 엔진)
Supports:
- 2 Sport Modes: Hapkido (합기도용 - 4-stage dojo routine) & Music Jump Rope (음악줄넘기용 - quick warmup + focused stretching)
- 4 Modular Sections:
  0. Opening / Lineup / Bow (수련시작·정렬·경례)
  1. Basic Warm-up / Joint Mobility (기본 몸풀기)
  2. Standing Basic Conditioning (스탠딩 기초체력)
  3. Basic Stretching (기본/집중 스트레칭)
- 6 Language Tiers:
  - kr   : 🇰🇷 한국어 전용
  - en_1 : ⭐ 최하 (입문·유치부) - 한국어 + 핵심 영단어 1~2개
  - en_2 : ⭐⭐ 하 (초등 저학년) - 한국어 + 짧은 2~3단어 영어
  - en_3 : ⭐⭐⭐ 중 (초등 고학년) - 한국어 + 쉬운 현장 영어 문장
  - en_4 : ⭐⭐⭐⭐ 상 (중고등부) - 100% 쉽고 명쾌한 원어민 영어
  - en_5 : ⭐⭐⭐⭐⭐ 최상 (선수·국제반) - 100% 전문 피트니스/무도 코칭 영어
- Precise non-overlapping event timing (BPM-aware beats, hold wait intervals, cue-only pauses)
- Multi-pattern save/load/delete manager (WarmupPatternManager)
"""

import os
import re
import json
import copy
import hashlib
from typing import List, Dict, Any, Tuple, Optional


SPORT_TYPES: Dict[str, str] = {
    "hapkido": "🥋 합기도용",
    "jump_rope": "🪢 음악줄넘기용",
}

BILINGUAL_LANGS = ("en_1", "en_2", "en_3")
ENGLISH_ONLY_LANGS = ("en_only_1", "en_only_2", "en_4", "en_5", "en_6")

LANGUAGE_LEVELS: Dict[str, Dict[str, str]] = {
    "kr": {
        "label": "🇰🇷 한국어 전용",
        "short": "한국어",
        "desc": "100% 정통 한국어 도장 사범 구령",
        "sample": "양손 허리 짚고 목을 위아래로 부드럽게 움직여 줍니다!",
        "en_rate": "+0%",
    },
    "en_1": {
        "label": "⭐ 최하 (한·영 · 아주 천천히)",
        "short": "영어최하",
        "desc": "한국어 설명 + 미국 현장 실전 영어 (본토 발음 아주 천천히)",
        "sample": "양손 허리 짚고 목 위아래! Put your hands on your hips. Look up, look down.",
        "en_rate": "-25%",
    },
    "en_2": {
        "label": "⭐⭐ 하 (한·영 · 천천히)",
        "short": "영어하",
        "desc": "한국어 설명 + 미국 현장 실전 영어 (본토 발음 천천히)",
        "sample": "양손 허리 대고 목 위아래로! Put your hands on your hips. Move your head up and down.",
        "en_rate": "-15%",
    },
    "en_3": {
        "label": "⭐⭐⭐ 중 (한·영 · 보통 속도)",
        "short": "영어중",
        "desc": "짧은 한국어 힌트 + 미국 현장 실전 영어 (보통 속도)",
        "sample": "목 위아래! Put your hands on your hips, and move your head up and down slowly.",
        "en_rate": "-5%",
    },
    "en_only_1": {
        "label": "🌱 완전초보 (100% 영어 · 아주 천천히)",
        "short": "영어완전초보",
        "desc": "한국어 없이 유치부·입문용 아주 짧은 2~4단어 기초 영어 (아주 천천히 또박또박)",
        "sample": "Hands on hips. Look up, down!",
        "en_rate": "-28%",
    },
    "en_only_2": {
        "label": "🌿 초보 (100% 영어 · 천천히)",
        "short": "영어초보",
        "desc": "한국어 없이 초등 저학년용 쉬운 짧은 문장 영어 (천천히 또박또박)",
        "sample": "Put your hands on your hips. Look up, look down.",
        "en_rate": "-22%",
    },
    "en_4": {
        "label": "⭐⭐⭐⭐ 중상 (100% 영어 · 천천히)",
        "short": "영어중상",
        "desc": "익숙해진 실전 영어를 한글 없이 천천히 또박또박",
        "sample": "Put your hands on your hips. Move your head up and down slowly. Ready, go!",
        "en_rate": "-18%",
    },
    "en_5": {
        "label": "⭐⭐⭐⭐⭐ 상 (100% 영어 · 보통 속도)",
        "short": "영어상",
        "desc": "익숙해진 실전 영어를 한글 없이 자연스러운 보통 속도로",
        "sample": "Put your hands on your hips. Move your head up and down smoothly. Ready, go!",
        "en_rate": "-5%",
    },
    "en_6": {
        "label": "🏆 최상 (100% 영어 · 원어민 속도)",
        "short": "영어최상",
        "desc": "같은 실전 영어를 진짜 미국 도장 현장 속도로!",
        "sample": "Put your hands on your hips! Move your head up and down smoothly. Ready, go!",
        "en_rate": "+5%",
    },
}


def get_english_speech_rate(lang: str) -> str:
    """Returns Edge-TTS speech rate string tuned for the selected English difficulty tier."""
    lg = normalize_lang_code(lang)
    return LANGUAGE_LEVELS.get(lg, {}).get("en_rate", "+0%")


def normalize_lang_code(lang: str) -> str:
    """Maps legacy or shorthand language keys into the canonical tiers."""
    if not lang:
        return "kr"
    val = str(lang).strip().lower()
    legacy_map = {
        "mix_kids": "en_1",
        "mix": "en_1",
        "dual_step": "en_3",
        "dual": "en_3",
        "en": "en_4",
        "en_advanced": "en_4",
        "en_beginner": "en_only_1",
        "en_basic": "en_only_2",
    }
    val = legacy_map.get(val, val)
    return val if val in LANGUAGE_LEVELS else "kr"


WARMUP_SECTIONS: Dict[str, Dict[str, str]] = {
    "sec0_opening": {
        "title": "0. 수련시작·정렬·경례",
        "folder": "0.수련시작_정렬",
    },
    "sec1_warmup": {
        "title": "1. 기본 몸풀기",
        "folder": "1.기본몸풀기",
    },
    "sec2_conditioning": {
        "title": "2. 스탠딩 기초체력",
        "folder": "2.스탠딩기초체력",
    },
    "sec3_stretching": {
        "title": "3. 기본 스트레칭",
        "folder": "3.기본스트레칭",
    },
}

COUNT_TYPE_LABELS: Dict[str, str] = {
    "8count_x2": "8박자 x 2회 (기본 간격)",
    "8count_both": "양쪽 8박자씩 (8+반대쪽 8)",
    "8count_x1": "한쪽 8박자 (8박자 x 1회)",
    "8count_x2_06": "8박자 x 2회 (0.6초)",
    "8count_x2_07": "8박자 x 2회 (0.7초)",
    "8count_x2_08": "8박자 x 2회 (0.8초)",
    "8count_x2_09": "8박자 x 2회 (0.9초)",
    "8count_x2_10": "8박자 x 2회 (1.0초)",
    "8count_x4": "8박자 x 4회 (기본 간격)",
    "forward_back_8count": "등배 8박자 x 2회 (기본 간격)",
    "cadence_10reps": "4박자 반복 (기본 10회)",
    "reps_3x1": "3회 반복 1회 (기본 간격)",
    "reps_3x1_05": "3회 반복 1회 (0.5초)",
    "reps_3x1_06": "3회 반복 1회 (0.6초)",
    "reps_3x1_07": "3회 반복 1회 (0.7초)",
    "reps_3x1_08": "3회 반복 1회 (0.8초)",
    "reps_3x1_10": "3회 반복 1회 (1.0초)",
    "single_rep_10": "단일 반복 (기본 10회)",
    "hold_10s": "10초 정지 유지",
    "hold_15s": "15초 정지 유지",
    "hold_30s": "30초 정지 유지",
    "bridge_pattern": "브릿지 (3초-3초-10초)",
    "breathing": "심호흡",
    "cue_only": "안내 멘트만 (구령 없음)",
}

LEGACY_COUNT_TYPE_MAP: Dict[str, str] = {
    "8count_x2_fast": "8count_x2_06",
    "8count_x2_normal": "8count_x2_07",
    "8count_x2_slow": "8count_x2_09",
    "reps_3x1_04": "reps_3x1_05",
    "reps_3x1_fast": "reps_3x1_06",
    "reps_3x1_slow": "reps_3x1_10",
}

DEFAULT_REPS_COUNT: int = 10

REPS_3X1_TYPES = {
    "reps_3x1",
    "reps_3x1_05",
    "reps_3x1_06",
    "reps_3x1_07",
    "reps_3x1_08",
    "reps_3x1_10",
}

REP_BASED_COUNT_TYPES = REPS_3X1_TYPES | {
    "cadence_10reps",
    "reps_10",
    "single_rep_10",
    "alternate_20reps",
}

FOURTH_BEAT_MODES: Dict[str, str] = {
    "with_bot": "🗣️ 봇 함께 구령 (하나·둘·셋·하나~열)",
    "students_only": "🙋 봇 빼고 아이들만 (하나·둘·셋·[회원 응답])",
}

FOURTH_BEAT_COUNT_TYPES = REPS_3X1_TYPES | {"cadence_10reps", "reps_10"}


def _korean_native_count_word(n: int) -> str:
    """Converts 1..99 into natural Korean native counting callout (e.g., 1->'하나!', 10->'열!')."""
    num = max(1, min(99, int(n)))
    ones = ["", "하나", "둘", "셋", "넷", "다섯", "여섯", "일곱", "여덟", "아홉"]
    tens = ["", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔"]
    t, o = divmod(num, 10)
    return f"{tens[t]}{ones[o]}!"


def _english_count_word(n: int) -> str:
    """Converts 1..99 into natural English counting callout (e.g., 1->'One!', 10->'Ten!')."""
    num = max(1, min(99, int(n)))
    under_20 = [
        "", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten",
        "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen",
    ]
    tens = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]
    if num < 20:
        return f"{under_20[num]}!"
    t, o = divmod(num, 10)
    if o == 0:
        return f"{tens[t]}!"
    return f"{tens[t]}-{under_20[o].lower()}!"


def get_repeat_count_spec(count_type: str, default_reps: int = DEFAULT_REPS_COUNT) -> Dict[str, Any]:
    """Returns customizable count/duration specification for a warmup count_type."""
    ct = LEGACY_COUNT_TYPE_MAP.get(count_type or "", count_type or "")
    try:
        base_reps = max(1, min(50, int(default_reps or DEFAULT_REPS_COUNT)))
    except (TypeError, ValueError):
        base_reps = DEFAULT_REPS_COUNT

    if ct in REPS_3X1_TYPES:
        return {"customizable": True, "default": base_reps, "min": 1, "max": 50, "unit": "회", "family": "reps_3x1"}
    if ct in ("cadence_10reps", "reps_10"):
        return {"customizable": True, "default": base_reps, "min": 1, "max": 50, "unit": "회", "family": "reps_cadence"}
    if ct == "single_rep_10":
        return {"customizable": True, "default": base_reps, "min": 1, "max": 50, "unit": "회", "family": "reps_single"}
    if ct == "alternate_20reps":
        return {"customizable": True, "default": base_reps, "min": 1, "max": 50, "unit": "회", "family": "reps_alt"}
    if ct in ("8count_x2", "8count_x2_06", "8count_x2_07", "8count_x2_08", "8count_x2_09", "8count_x2_10", "forward_back_8count"):
        return {"customizable": True, "default": 2, "min": 1, "max": 20, "unit": "회", "family": "8count_x2"}
    if ct == "8count_x1":
        return {"customizable": True, "default": 1, "min": 1, "max": 20, "unit": "회", "family": "8count_x1"}
    if ct == "8count_x4":
        return {"customizable": True, "default": 4, "min": 1, "max": 20, "unit": "회", "family": "8count_x4"}
    if ct == "8count_both":
        return {"customizable": True, "default": 1, "min": 1, "max": 10, "unit": "회", "family": "8count_both"}
    if ct == "hold_10s":
        return {"customizable": True, "default": 10, "min": 5, "max": 120, "unit": "초", "family": "hold_10s"}
    if ct == "hold_15s":
        return {"customizable": True, "default": 15, "min": 5, "max": 120, "unit": "초", "family": "hold_15s"}
    if ct == "hold_30s":
        return {"customizable": True, "default": 30, "min": 5, "max": 120, "unit": "초", "family": "hold_30s"}
    return {"customizable": False, "default": 0, "min": 0, "max": 0, "unit": "", "family": "fixed"}

BODY_GROUP_LABELS: Dict[str, str] = {
    "opening": "0. 수련시작·정렬·경례",
    "neck": "목 운동 (위아래·좌우·돌리기)",
    "knee": "무릎 운동 (굽혀펴기·돌리기·누르기)",
    "pelvis": "골반 운동",
    "waist": "허리 운동",
    "back_bend": "등배 운동",
    "torso": "몸통 비틀기",
    "shoulder": "어깨·팔 운동",
    "cond_jumping_jack": "기초체력 - 점핑잭",
    "cond_squat_jump": "기초체력 - 쪼그려 점프",
    "cond_burpee": "기초체력 - 버피 테스트",
    "cond_tuck_jump": "기초체력 - 무릎 모아 점프",
    "cond_sargent": "기초체력 - 서전트 점프",
    "cond_run": "기초체력 - 발터치 달리기",
    "cond_lunge": "기초체력 - 런지 스쿼트",
    "stretch_sit": "스트레칭 - 앉아서 숙이기",
    "stretch_ankle": "스트레칭 - 발목 돌리기·누르기",
    "stretch_butterfly": "스트레칭 - 나비 자세",
    "stretch_straddle": "스트레칭 - 다리 벌려 숙이기",
    "stretch_lying_core": "스트레칭 - 누워서 복근·브릿지",
    "stretch_lying_kick": "스트레칭 - 누워서 차기",
    "jr_wrist_ankle": "줄넘기 - 손목·발목 털기",
    "jr_bounce": "줄넘기 - 발목 바운스",
    "jr_calf": "줄넘기 - 종아리·아킬레스",
    "jr_quad": "줄넘기 - 허벅지 앞쪽",
    "jr_ankle_sit": "줄넘기 - 앉아서 발목·발끝",
    "jr_hamstring": "줄넘기 - 햄스트링·종아리",
    "jr_arm": "줄넘기 - 어깨·팔뚝·손목",
    "jr_breathing": "줄넘기 - 심호흡 마무리",
    "general": "기타/일반 동작",
}

CONDITIONING_RECOVERY_MODES: Dict[str, str] = {
    "guide": "🗣️ 호흡·다리털기 유도 (약 4초 · 추천)",
    "delay_short": "⏱ 짧은 숨고르기 딜레이 (2.5초)",
    "delay_mid": "⏱ 여유 숨고르기 딜레이 (4.0초)",
    "none": "⚡ 휴식 없이 바로 이어서",
}

CONDITIONING_RECOVERY_CUES: Dict[str, Dict[str, Dict[str, str]]] = {
    "detailed": {
        "cond_jumping_jack": {
            "kr": "좋아요! 숨 크게 들이마시고, 내쉽니다!",
            "en_1": "숨 크게 들이마시고 내쉬어요! Breathe in, out!",
            "en_2": "숨 크게 쉬고 내쉬어요! Deep breath, breathe out!",
            "en_3": "좋아요, 호흡! Breathe in, breathe out!",
            "en_only_1": "Breathe in, breathe out!",
            "en_only_2": "Good job! Breathe in, breathe out!",
            "en_4": "Good job! Deep breath in, breathe out!",
            "en_5": "Nice work! Deep breath in, and out!",
            "en_6": "Strong effort! Deep inhale, slow exhale!",
        },
        "cond_squat_jump": {
            "kr": "좋아요! 숨 쉬며 다리 툭툭 털어줍니다!",
            "en_1": "숨 쉬며 다리 털어요! Shake your legs!",
            "en_2": "숨 쉬며 다리 털어줘요! Breathe, shake legs!",
            "en_3": "호흡하며 다리 풀기! Breathe and shake legs!",
            "en_only_1": "Breathe! Shake your legs!",
            "en_only_2": "Good! Breathe and shake your legs!",
            "en_4": "Great work! Breathe and shake your legs!",
            "en_5": "Nice jumps! Breathe and shake legs loose!",
            "en_6": "Way to work! Breathe, shake those legs out!",
        },
        "cond_burpee": {
            "kr": "수고했어요! 숨 쉬며 팔다리 털어줍니다!",
            "en_1": "수고했어요! 팔다리 털어요! Shake out!",
            "en_2": "숨 쉬며 팔다리 털어요! Deep breath, shake out!",
            "en_3": "잘했어요! Take a breath and shake out!",
            "en_only_1": "Breathe! Shake arms, legs!",
            "en_only_2": "Good job! Breathe and shake out!",
            "en_4": "Awesome! Take a deep breath and shake out!",
            "en_5": "Great burpees! Catch your breath, shake loose!",
            "en_6": "Strong finish! Deep breath, shake everything loose!",
        },
        "cond_tuck_jump": {
            "kr": "잘했어요! 숨 고르며 다리 털어줍니다!",
            "en_1": "잘했어요! 다리 털기! Shake your legs!",
            "en_2": "숨 고르며 다리 털어요! Catch breath, shake legs!",
            "en_3": "숨 쉬며 다리 풀기! Breathe, shake your legs!",
            "en_only_1": "Breathe! Shake your legs!",
            "en_only_2": "Good! Breathe and shake your legs!",
            "en_4": "Nice jumping! Catch breath, shake legs!",
            "en_5": "Good effort! Breathe and shake your legs!",
            "en_6": "High effort! Steady breath, shake legs out!",
        },
        "cond_sargent": {
            "kr": "좋아요! 숨 쉬며 발목과 다리 털어줍니다!",
            "en_1": "숨 쉬며 발목 털기! Shake your ankles!",
            "en_2": "발목과 다리 털어줘요! Breathe, shake legs!",
            "en_3": "좋아요! Breathe and shake ankles and legs!",
            "en_only_1": "Breathe! Shake ankles, legs!",
            "en_only_2": "Good jump! Breathe and shake your legs!",
            "en_4": "Great height! Breathe, shake ankles and legs!",
            "en_5": "Awesome jumps! Catch breath, shake calves out!",
            "en_6": "Explosive! Steady breath, shake legs out!",
        },
        "cond_run": {
            "kr": "잘했어요! 코로 들이마시고 길게 내쉽니다!",
            "en_1": "잘했어요! 코로 숨 쉬기! Inhale, exhale!",
            "en_2": "숨 크게 들이마시고 내쉬어요! Inhale, exhale!",
            "en_3": "호흡 가다듬기! In through nose, blow out!",
            "en_only_1": "Breathe in, blow out!",
            "en_only_2": "Good job! Breathe in, blow out slow!",
            "en_4": "Good speed! Breathe in, blow out slowly!",
            "en_5": "Fast feet! Deep breath in, steady out!",
            "en_6": "Great pace! Slow breath in, smooth exhale!",
        },
        "hk_front_lunge": {
            "kr": "좋아요! 숨 쉬며 허벅지 털어줍니다!",
            "en_1": "숨 쉬며 다리 털기! Shake your legs!",
            "en_2": "숨 고르며 다리 털어요! Breathe, shake legs!",
            "en_3": "호흡하며 다리 풀기! Breathe and shake legs!",
            "en_only_1": "Breathe! Shake your legs!",
            "en_only_2": "Nice! Breathe and shake your legs!",
            "en_4": "Nice lunges! Breathe and shake your legs!",
            "en_5": "Strong steps! Catch breath, shake thighs loose!",
            "en_6": "Clean lunges! Steady breath, shake legs out!",
        },
        "hk_back_lunge": {
            "kr": "잘했어요! 숨 내쉬며 다리 풀어줍니다!",
            "en_1": "숨 쉬고 다리 풀기! Relax your legs!",
            "en_2": "숨 쉬며 다리 풀어요! Breathe, relax legs!",
            "en_3": "잘했어요! Deep breath, loosen your legs!",
            "en_only_1": "Deep breath! Relax legs!",
            "en_only_2": "Good! Deep breath and relax your legs!",
            "en_4": "Good control! Deep breath, loosen your legs!",
            "en_5": "Steady balance! Breathe deep, shake legs!",
            "en_6": "Solid! Inhale deep, shake the legs loose!",
        },
        "hk_jump_lunge": {
            "kr": "수고했어요! 숨 쉬며 두 다리 털어줍니다!",
            "en_1": "수고했어요! 다리 털기! Shake your legs!",
            "en_2": "숨 쉬며 다리 털어요! Deep breath, shake legs!",
            "en_3": "대단해요! Catch breath and shake your legs!",
            "en_only_1": "Deep breath! Shake legs!",
            "en_only_2": "Great job! Deep breath and shake legs!",
            "en_4": "Awesome finish! Catch breath, shake legs!",
            "en_5": "Power lunges! Deep breath, shake legs out!",
            "en_6": "Explosive finish! Breathe deep, shake legs loose!",
        },
        "cond_lunge": {
            "kr": "좋아요! 숨 쉬며 두 다리 털어줍니다!",
            "en_1": "숨 쉬며 다리 털기! Shake your legs!",
            "en_2": "숨 고르며 다리 털어요! Breathe, shake legs!",
            "en_3": "호흡하며 다리 풀기! Catch breath, shake legs!",
            "en_only_1": "Breathe! Shake your legs!",
            "en_only_2": "Good job! Breathe and shake your legs!",
            "en_4": "Good job! Breathe and shake your legs!",
            "en_5": "Nice work! Steady breath, shake legs!",
            "en_6": "Great effort! Catch breath, shake legs loose!",
        },
        "default": {
            "kr": "좋아요! 숨 크게 들이마시고 내쉽니다!",
            "en_1": "숨 크게 쉬어요! Breathe in, breathe out!",
            "en_2": "숨 쉬며 호흡 가다듬어요! Breathe in, out!",
            "en_3": "잠깐 숨 고르기! Catch breath, inhale, exhale!",
            "en_only_1": "Breathe in, breathe out!",
            "en_only_2": "Good job! Breathe in, breathe out!",
            "en_4": "Good work! Deep breath in, let it out!",
            "en_5": "Nice effort! Deep inhale, slow exhale!",
            "en_6": "Strong effort! Steady breath in and out!",
        },
    },
    "quick": {
        "cond_jumping_jack": {
            "kr": "숨 크게 쉬고 내쉽니다!",
            "en_1": "숨 쉬고 내쉬기! Breathe out!",
            "en_2": "호흡 가다듬어요! Deep breath!",
            "en_3": "숨 고르기! Breathe in, out!",
            "en_only_1": "Breathe out!",
            "en_only_2": "Deep breath!",
            "en_4": "Take a deep breath!",
            "en_5": "Deep breath in and out!",
            "en_6": "Catch your breath!",
        },
        "cond_squat_jump": {
            "kr": "숨 쉬며 다리 털어줍니다!",
            "en_1": "다리 털기! Shake legs!",
            "en_2": "다리 가볍게 털어요! Shake legs!",
            "en_3": "다리 풀기! Breathe, shake legs!",
            "en_only_1": "Shake legs!",
            "en_only_2": "Shake your legs!",
            "en_4": "Breathe and shake legs!",
            "en_5": "Shake out your legs!",
            "en_6": "Breathe, shake legs loose!",
        },
        "cond_burpee": {
            "kr": "숨 고르고 팔다리 털기!",
            "en_1": "팔다리 털기! Shake out!",
            "en_2": "팔다리 가볍게 털어요! Shake out!",
            "en_3": "숨 쉬며 풀기! Breathe, shake!",
            "en_only_1": "Shake out!",
            "en_only_2": "Breathe, shake out!",
            "en_4": "Deep breath, shake out!",
            "en_5": "Breathe, shake it out!",
            "en_6": "Quick breath, shake loose!",
        },
        "cond_tuck_jump": {
            "kr": "숨 쉬며 다리 털어줍니다!",
            "en_1": "다리 털기! Shake legs!",
            "en_2": "숨 고르며 다리 털기! Shake legs!",
            "en_3": "다리 풀기! Breathe, shake!",
            "en_only_1": "Shake legs!",
            "en_only_2": "Breathe, shake legs!",
            "en_4": "Catch breath, shake legs!",
            "en_5": "Breathe and shake legs!",
            "en_6": "Quick breath, shake legs!",
        },
        "cond_sargent": {
            "kr": "발목과 다리 털어줍니다!",
            "en_1": "발목 털기! Shake legs!",
            "en_2": "다리 털어요! Shake legs!",
            "en_3": "발목 풀기! Shake ankles!",
            "en_only_1": "Shake ankles!",
            "en_only_2": "Shake your legs!",
            "en_4": "Breathe, shake legs!",
            "en_5": "Shake ankles and legs!",
            "en_6": "Quick breath, shake legs!",
        },
        "cond_run": {
            "kr": "코로 숨 쉬고 내쉽니다!",
            "en_1": "코로 숨 쉬기! Breathe slow!",
            "en_2": "숨 길게 내쉬어요! Breathe out!",
            "en_3": "호흡 정돈! Inhale, exhale!",
            "en_only_1": "Breathe slow!",
            "en_only_2": "Breathe in, out!",
            "en_4": "Deep breath in and out!",
            "en_5": "Inhale deep, exhale slow!",
            "en_6": "Steady breath, relax!",
        },
        "hk_front_lunge": {
            "kr": "숨 쉬며 다리 털어줍니다!",
            "en_1": "다리 털기! Shake legs!",
            "en_2": "다리 털어요! Shake legs!",
            "en_3": "다리 풀기! Breathe, shake!",
            "en_only_1": "Shake legs!",
            "en_only_2": "Shake your legs!",
            "en_4": "Breathe and shake legs!",
            "en_5": "Shake out your legs!",
            "en_6": "Quick breath, shake legs!",
        },
        "hk_back_lunge": {
            "kr": "숨 쉬고 다리 풀어줍니다!",
            "en_1": "다리 풀기! Relax legs!",
            "en_2": "다리 풀어요! Relax legs!",
            "en_3": "다리 풀기! Shake legs!",
            "en_only_1": "Relax legs!",
            "en_only_2": "Relax your legs!",
            "en_4": "Take a breath, relax!",
            "en_5": "Breathe, loosen legs!",
            "en_6": "Deep breath, shake legs!",
        },
        "hk_jump_lunge": {
            "kr": "숨 쉬며 허벅지 털어줍니다!",
            "en_1": "허벅지 털기! Shake legs!",
            "en_2": "다리 털어요! Shake legs!",
            "en_3": "다리 풀기! Catch breath!",
            "en_only_1": "Shake legs!",
            "en_only_2": "Deep breath, shake!",
            "en_4": "Deep breath, shake legs!",
            "en_5": "Breathe, shake thighs!",
            "en_6": "Catch breath, shake loose!",
        },
        "cond_lunge": {
            "kr": "숨 쉬며 다리 털어줍니다!",
            "en_1": "다리 털기! Shake legs!",
            "en_2": "다리 털어요! Shake legs!",
            "en_3": "호흡하며 풀기! Shake legs!",
            "en_only_1": "Shake legs!",
            "en_only_2": "Breathe, shake legs!",
            "en_4": "Breathe and shake legs!",
            "en_5": "Shake out your legs!",
            "en_6": "Breathe, shake legs loose!",
        },
        "default": {
            "kr": "숨 크게 쉬고 내쉽니다!",
            "en_1": "숨 쉬고 내쉬기! Breathe out!",
            "en_2": "호흡 가다듬어요! Deep breath!",
            "en_3": "잠깐 호흡! Catch breath!",
            "en_only_1": "Breathe out!",
            "en_only_2": "Deep breath!",
            "en_4": "Take a deep breath!",
            "en_5": "Catch your breath!",
            "en_6": "Deep breath, reset!",
        },
    },
}


def _extract_english_only(text: str) -> str:
    """Extracts pure English clauses without any Hangul characters, preserving '...' pauses."""
    raw = (text or "").strip()
    if not raw:
        return ""
    if not re.search(r"[\uAC00-\uD7A3]", raw):
        return raw

    def _clean_seg(seg: str) -> str:
        # Remove numeric+Hangul counts (e.g. '10회!') and Hangul words/syllables
        no_kr = re.sub(r"\d+\s*[\uAC00-\uD7A3\u3130-\u318F]+[!,\.\?]*", " ", seg)
        no_kr = re.sub(r"[\uAC00-\uD7A3\u3130-\u318F]+[!,\.\?]*", " ", no_kr)
        no_kr = re.sub(r"^\s*\d+\s+", "", no_kr)
        no_kr = re.sub(r"\s+", " ", no_kr).strip(" ,.-")
        return no_kr

    if re.search(r"\.{2,}|…", raw):
        parts = [p.strip() for p in re.split(r"\s*(?:\.{2,}|…)\s*", raw) if p.strip()]
        cleaned_parts = [_clean_seg(p) for p in parts]
        cleaned_parts = [p for p in cleaned_parts if re.search(r"[A-Za-z]{2,}", p)]
        if cleaned_parts:
            out = " ... ".join(cleaned_parts)
            return out if out[-1] in ".!?" else out + "!"
        return ""

    out = _clean_seg(raw)
    if not re.search(r"[A-Za-z]{2,}", out):
        return ""
    return out if out[-1] in ".!?" else out + "!"


EN_ONLY_BEGINNER_MAP: Dict[str, Dict[str, str]] = {
    "open_start": {"inst_1": "Class starts. Get ready!", "short_1": "Class start!"},
    "open_review_5m": {"inst_1": "Practice five minutes!", "short_1": "Review time!"},
    "open_review_detail": {"inst_1": "Stand tall. Practice carefully!", "short_1": "Good posture!"},
    "open_review_remain": {"inst_1": "Finish up! Get ready!", "short_1": "Finish up!"},
    "open_lineup": {"inst_1": "Line up straight!", "short_1": "Line up!"},
    "open_attention": {"inst_1": "Stand tall. Attention!", "short_1": "Attention!"},
    "open_salute_flag": {
        "inst_1": "Face the flag. Salute! ... Return!",
        "inst_2": "Face the flag. Hand over your heart, salute! ... Return!",
        "short_1": "Salute! ... Return!",
        "short_2": "Salute! ... Return!",
    },
    "open_meditation": {
        "inst_1": "Close your eyes! ... Open!",
        "inst_2": "Close your eyes and breathe slowly! ... Open your eyes!",
        "short_1": "Close eyes! ... Open!",
        "short_2": "Close eyes! ... Open!",
    },
    "open_bow_master": {"inst_1": "Face Master. Bow!", "short_1": "Bow!"},
    "hk_neck_ud": {"inst_1": "Hands on hips. Look up, down!", "short_1": "Look up, down!"},
    "hk_neck_lr": {"inst_1": "Look left and right!", "short_1": "Left, right!"},
    "hk_neck_circle": {"inst_1": "Roll head. Big circle!", "short_1": "Big circle!"},
    "hk_knee_bend": {"inst_1": "Hands on knees. Bend, up!", "short_1": "Bend, up!"},
    "hk_knee_circle": {"inst_1": "Feet together. Circle knees!", "short_1": "Circle knees!"},
    "hk_knee_short_l": {"inst_1": "Step left. Bend left knee!", "short_1": "Left side!"},
    "hk_knee_short_r": {"inst_1": "The other side!", "short_1": "The other side!"},
    "hk_knee_deep_l": {"inst_1": "Legs wide! Bend left low!", "short_1": "Deep left!"},
    "hk_knee_deep_r": {"inst_1": "The other side!", "short_1": "The other side!"},
    "hk_pelvis": {"inst_1": "Hands on legs. Twist shoulders!", "short_1": "Twist!"},
    "hk_waist": {"inst_1": "Hands on hips. Big circles!", "short_1": "Hip circles!"},
    "hk_forward_back": {"inst_1": "Touch down! Bend back!", "short_1": "Touch, back!"},
    "hk_torso_twist": {"inst_1": "Hands up. Twist left, right!", "short_1": "Twist!"},
    "hk_shoulder": {"inst_1": "Big arm circles!", "short_1": "Arm circles!"},
    "hk_jumping_jack": {"inst_1": "Jump wide, hands up!", "short_1": "Jumping jacks!"},
    "hk_jumping_jack_3x1": {"inst_1": "Jump and clap! Three times!", "short_1": "Three jacks!"},
    "hk_squat_jump": {"inst_1": "Squat low, jump high!", "short_1": "Squat jump!"},
    "hk_squat_jump_3x1": {"inst_1": "Squat and jump! Three times!", "short_1": "Three jumps!"},
    "hk_burpee": {"inst_1": "Hands down! Kick back, jump!", "short_1": "Burpees!"},
    "hk_burpee_3x1": {"inst_1": "Burpees! Three times fast!", "short_1": "Three burpees!"},
    "hk_tuck_jump": {"inst_1": "Jump high! Knees up!", "short_1": "Knees up!"},
    "hk_sargent_jump": {"inst_1": "Jump up high! Reach up!", "short_1": "Jump high!"},
    "hk_foot_touch_run": {"inst_1": "Run fast! Tap your feet!", "short_1": "Fast feet!"},
    "hk_front_lunge": {"inst_1": "Big step forward! Bend down!", "short_1": "Front lunge!"},
    "hk_back_lunge": {"inst_1": "Step back! Bend low!", "short_1": "Back lunge!"},
    "hk_jump_lunge": {"inst_1": "Jump! Switch legs!", "short_1": "Switch!"},
    "hk_sit_down": {"inst_1": "Sit down. Legs straight!", "short_1": "Sit down!"},
    "hk_sit_forward": {"inst_1": "Knees straight. Touch your toes!", "short_1": "Touch toes!"},
    "hk_ankle_r_on_l": {"inst_1": "Left foot up. Roll ankle!", "short_1": "Left ankle!"},
    "hk_grab_ankle_fwd": {"inst_1": "Lean forward. Hold ankle!", "short_1": "Grab ankle!"},
    "hk_outer_foot_push": {"inst_1": "Hold foot. Push knee down!", "short_1": "Push knee!"},
    "hk_ankle_l_on_r": {"inst_1": "Right foot up. Roll ankle!", "short_1": "Right ankle!"},
    "hk_butterfly_bounce": {"inst_1": "Feet together. Bounce knees!", "short_1": "Butterfly!"},
    "hk_butterfly_fold": {"inst_1": "Hold toes. Head down!", "short_1": "Head down!"},
    "hk_straddle_center": {"inst_1": "Legs wide! Reach middle!", "short_1": "Middle!"},
    "hk_straddle_left": {"inst_1": "Both hands to left foot!", "short_1": "Left foot!"},
    "hk_straddle_right": {"inst_1": "The other side!", "short_1": "The other side!"},
    "hk_lie_leg_raise": {"inst_1": "Lie down. Legs up and down!", "short_1": "Leg lifts!"},
    "hk_lie_feet_mat": {"inst_1": "Feet up! Hold it!", "short_1": "Hold up!"},
    "hk_lie_leg_open_close": {"inst_1": "Legs up! Open and close!", "short_1": "Open, close!"},
    "hk_lie_bridge": {"inst_1": "Knees bent. Hips up, hold!", "short_1": "Hips up!"},
    "hk_lie_front_kick": {"inst_1": "Lie back. Kick up high!", "short_1": "Front kick!"},
    "hk_lie_outer_kick": {"inst_1": "Turn side. Push kick out!", "short_1": "Push kick!"},
    "jr_wrist_ankle": {"inst_1": "Shake wrists and ankles!", "short_1": "Wrists, ankles!"},
    "jr_neck_quick": {"inst_1": "Hands on hips. Move head!", "short_1": "Neck!"},
    "jr_shoulder_wrist": {"inst_1": "Elbows in. Circle wrists!", "short_1": "Circle arms!"},
    "jr_knee_bounce": {"inst_1": "Hands on knees. Bend lightly!", "short_1": "Knee bend!"},
    "jr_waist_light": {"inst_1": "Hands on hips. Hip circles!", "short_1": "Hip circles!"},
    "jr_ankle_hop": {"inst_1": "Heels up. Light bounce!", "short_1": "Bounce!"},
    "jr_calf_achilles_l": {"inst_1": "Right foot forward. Left heel down!", "short_1": "Left calf!"},
    "jr_calf_achilles_r": {"inst_1": "The other side!", "short_1": "The other side!"},
    "jr_quad_l": {"inst_1": "Stand tall. Hold left foot!", "short_1": "Left foot!"},
    "jr_quad_r": {"inst_1": "The other side!", "short_1": "The other side!"},
    "jr_sit_ankle_roll": {"inst_1": "Sit down. Roll ankles, toes!", "short_1": "Roll ankles!"},
    "jr_hamstring_reach": {"inst_1": "Legs straight. Pull toes back!", "short_1": "Pull toes!"},
    "jr_butterfly_hip": {"inst_1": "Feet together. Knees down!", "short_1": "Butterfly!"},
    "jr_straddle_stretch": {"inst_1": "Legs wide! Left, right, middle!", "short_1": "Left, right!"},
    "jr_arm_forearm": {"inst_1": "Pull arm across. Stretch wrist!", "short_1": "Arm stretch!"},
    "jr_breathing_cool": {"inst_1": "Arms up, breathe in. Breathe out!", "short_1": "Breathe in, out!"},
}


def _mv(
    mov_id: str,
    section: str,
    sports: List[str],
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
    count_type: str = "8count_x2",
    default_duration_sec: float = 16.0,
    wait_after_sec: float = 0.0,
    body_group: str = "general",
    is_other_side: bool = False,
    en6: Optional[str] = None,
    short_en6: Optional[str] = None,
) -> Dict[str, Any]:
    """Builds a canonical movement dictionary with all 9 language tiers (kr, en_1~en_3, en_only_1~2, en_4~6)."""
    if en6 is None:
        inst_4, inst_5, inst_6 = en4, en4, en5
    else:
        inst_4, inst_5, inst_6 = en4, en5, en6

    if short_en6 is None:
        sc_4, sc_5, sc_6 = short_en4, short_en4, short_en5
    else:
        sc_4, sc_5, sc_6 = short_en4, short_en5, short_en6

    beg = EN_ONLY_BEGINNER_MAP.get(mov_id, {})
    eo2_inst = beg.get("inst_2") or _extract_english_only(en1) or _extract_english_only(inst_4) or name_en
    eo2_short = beg.get("short_2") or _extract_english_only(short_en1) or _extract_english_only(sc_4) or name_en
    eo1_inst = beg.get("inst_1") or eo2_short or name_en
    eo1_short = beg.get("short_1") or eo2_short or name_en

    return {
        "id": mov_id,
        "section": section,
        "sports": list(sports),
        "body_group": body_group,
        "is_other_side": bool(is_other_side),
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
        "count_type": count_type,
        "default_duration_sec": float(default_duration_sec),
        "wait_after_sec": float(wait_after_sec),
        "enabled": True,
    }


MASTER_MOVEMENTS: List[Dict[str, Any]] = [
    # =========================================================================
    # 0. 수련시작·정렬·경례 (공용 9동작)
    # =========================================================================
    _mv(
        "open_start", "sec0_opening", ["hapkido", "jump_rope"],
        "수련 시작 안내", "Class Start",
        "지금부터 오늘의 수련을 시작하겠습니다! 모두 힘차게 준비해 주세요.",
        "오늘 수련 시작합니다! Class starts now. Get ready!",
        "지금부터 수련을 시작합니다! Let's start class now. Get ready!",
        "수련 시작! Everyone, let's start today's training. Get ready!",
        "Attention everyone. Let's start today's class. Get ready!",
        "Attention everyone! Let's begin today's class strong. Get ready!",
        "수련 시작합니다!",
        "수련 시작! Class start!",
        "수련 시작! Let's start!",
        "수련 시작! Ready, go!",
        "Let's start class!",
        "Let's start class now!",
        count_type="cue_only", default_duration_sec=5.0, wait_after_sec=1.5,
        body_group="opening",
    ),
    _mv(
        "open_review_5m", "sec0_opening", ["hapkido", "jump_rope"],
        "지난 과정 5분간 복습", "5-Minute Review",
        "먼저 지난 시간에 배운 동작을 5분간 복습하겠습니다.",
        "지난 시간 복습! Let's review last class for five minutes.",
        "지난 시간에 배운 동작을 5분간 복습해요! Let's review what we learned for five minutes.",
        "5분 복습! First, let's practice what we learned last class for five minutes.",
        "First, let's practice what we learned last class for five minutes.",
        "First, let's review and practice what we learned last class for five minutes!",
        "지난 과정 5분 복습!",
        "복습 시간! Review time!",
        "5분 복습! Five minute review!",
        "5분 복습! Five minute practice!",
        "Five minute review, go!",
        "Five minute review, begin!",
        count_type="cue_only", default_duration_sec=6.0, wait_after_sec=2.5,
        body_group="opening",
    ),
    _mv(
        "open_review_detail", "sec0_opening", ["hapkido", "jump_rope"],
        "복습 내용 안내", "Review Check",
        "각자 배운 자세와 기본 동작을 정확하게 점검하며 연습하세요.",
        "배운 동작 연습! Check your stance and practice carefully.",
        "자세와 기본 동작을 정확히 연습해요! Check your posture and practice each move carefully.",
        "자세 점검! Keep good posture and practice your basic moves carefully.",
        "Check your posture and practice your basic moves step by step.",
        "Keep good posture, watch your balance, and practice your basic moves cleanly!",
        "자세 점검하며 연습!",
        "연습 시작! Good posture!",
        "자세 연습! Good form!",
        "기본 동작 연습! Practice carefully!",
        "Check your posture!",
        "Practice with clean form!",
        count_type="cue_only", default_duration_sec=5.0, wait_after_sec=2.0,
        body_group="opening",
    ),
    _mv(
        "open_review_remain", "sec0_opening", ["hapkido", "jump_rope"],
        "남은 시간 복습 마무리", "Wrap Up Review",
        "이제 남은 시간 동안 복습을 마무리하고 정돈해 주세요.",
        "복습 마무리! Finish up your practice and get ready.",
        "이제 복습을 마무리하고 정리해요! Wrap up your practice and get ready to line up.",
        "복습 마무리! Finish your last few moves and get ready to line up.",
        "Finish up your practice now and get ready to line up.",
        "Finish your last few reps and get ready to line up!",
        "복습 마무리!",
        "마무리! Finish up!",
        "복습 끝! Wrap it up!",
        "복습 마무리! Finish up!",
        "Finish your practice!",
        "Wrap it up and get ready!",
        count_type="cue_only", default_duration_sec=5.0, wait_after_sec=2.0,
        body_group="opening",
    ),
    _mv(
        "open_lineup", "sec0_opening", ["hapkido", "jump_rope"],
        "정렬", "Line Up",
        "전체 기준 맞춰 바르게 정렬!",
        "기준 맞춰 정렬! Everyone, line up straight!",
        "줄 맞춰 바르게 정렬해요! Everyone, fall in and line up straight.",
        "전체 정렬! Everyone, check your lines and stand up straight.",
        "Everyone, fall in! Line up straight and stand tall.",
        "Fall in! Check your spacing and line up straight right away!",
        "전체 정렬!",
        "정렬! Line up!",
        "빠르게 정렬! Line up!",
        "바르게 정렬! Line up straight!",
        "Line up everyone!",
        "Fall in and line up!",
        count_type="cue_only", default_duration_sec=6.0, wait_after_sec=3.0,
        body_group="opening",
    ),
    _mv(
        "open_attention", "sec0_opening", ["hapkido", "jump_rope"],
        "모두 차렷", "Attention",
        "모두 차렷!",
        "모두 차렷! Everyone, stand at attention.",
        "바른 자세로 차렷! Feet together, hands at your sides. Attention.",
        "모두 차렷! Heels together, hands by your sides. Stand at attention.",
        "Everyone, attention! Heels together, hands by your sides, stand tall.",
        "Class, attention! Heels together, hands at your sides—stand tall!",
        "모두 차렷!",
        "차렷! Attention!",
        "모두 차렷! Attention!",
        "모두 차렷! Stand at attention!",
        "Attention!",
        "Class, attention!",
        count_type="cue_only", default_duration_sec=4.0, wait_after_sec=1.5,
        body_group="opening",
    ),
    _mv(
        "open_salute_flag", "sec0_opening", ["hapkido", "jump_rope"],
        "국기에 대하여 경례", "Salute to the Flag",
        "국기에 대하여 경례! ... 바로!",
        "국기에 대하여 경례! Face the flag. Hand over your heart, salute! ... 바로!",
        "국기에 대하여 경례! Face the flag, put your hand over your heart, and salute! ... 바로!",
        "국기에 경례! Face the flag, hand over heart, salute! ... 바로!",
        "Face the flag, put your hand over your heart, and salute! ... Return!",
        "Turn and face the flag—hand over your heart, salute! ... Return!",
        "국기에 경례! ... 바로!",
        "국기 경례! Salute! ... 바로!",
        "국기 경례! Salute the flag! ... 바로!",
        "국기 경례! Face the flag! ... 바로!",
        "Salute the flag! ... Return!",
        "Salute the flag! ... Return!",
        count_type="cue_only", default_duration_sec=7.0, wait_after_sec=4.0,
        body_group="opening",
    ),
    _mv(
        "open_meditation", "sec0_opening", ["hapkido", "jump_rope"],
        "묵념 및 호흡", "Meditation",
        "눈을 감고 마음을 가다듬으며 묵념! ... 바로!",
        "눈 감고 묵념! Close your eyes and breathe slowly! ... 바로!",
        "눈을 감고 조용히 묵념해요! Close your eyes and keep your body still! ... 바로!",
        "묵념! Close your eyes, calm your mind, and breathe slowly! ... 바로!",
        "Close your eyes, keep still, and breathe slowly! ... Open your eyes!",
        "Close your eyes, clear your mind, and take steady slow breaths! ... Eyes open!",
        "묵념! ... 바로!",
        "묵념! Close eyes! ... 바로!",
        "묵념! Meditation! ... 바로!",
        "묵념합니다! Quiet focus! ... 바로!",
        "Close your eyes! ... Open eyes!",
        "Silent meditation! ... Open eyes!",
        count_type="cue_only", default_duration_sec=8.0, wait_after_sec=5.0,
        body_group="opening",
    ),
    _mv(
        "open_bow_master", "sec0_opening", ["hapkido", "jump_rope"],
        "관장님·사범님께 경례", "Bow to Master",
        "관장님과 사범님께 대하여 경례!",
        "사범님께 경례! Face the Master, bow!",
        "관장님, 사범님께 경례! Face the Master and instructors, bow!",
        "사범님께 경례! Stand tall, face the instructors, and bow!",
        "Face the Master and instructors! Stand tall and bow!",
        "Face your Master and instructors—show respect, bow!",
        "관장님·사범님께 경례!",
        "경례! Bow!",
        "사범님께 경례! Bow!",
        "경례! Bow to master!",
        "Bow to the Master!",
        "Bow with respect!",
        count_type="cue_only", default_duration_sec=5.0, wait_after_sec=2.5,
        body_group="opening",
    ),

    # =========================================================================
    # 1. 기본 몸풀기 - 합기도용 (14동작, 대표 명령mp3파일 순서 기반)
    # =========================================================================
    _mv(
        "hk_neck_ud", "sec1_warmup", ["hapkido"],
        "목 위아래 운동", "Neck Up & Down",
        "양손 허리 짚고 목을 위아래로 부드럽게 움직여 줍니다! 준비, 시작!",
        "양손 허리 짚고 목 위아래! Put your hands on your hips. Look up, look down.",
        "양손 허리 대고 목 위아래로 움직여요! Put your hands on your hips. Move your head up and down.",
        "목 위아래! Put your hands on your hips, and move your head up and down slowly.",
        "Put your hands on your hips. Move your head up and down slowly. Ready, go!",
        "Put your hands on your hips! Move your head up and down smoothly. Ready, go!",
        "목 위아래, 시작!",
        "목 위아래! Look up, down!",
        "목 위아래! Head up, down!",
        "목 위아래! Neck up and down!",
        "Neck up and down, go!",
        "Neck up and down, begin!",
        count_type="8count_x2", default_duration_sec=10.0,
        body_group="neck",
    ),
    _mv(
        "hk_neck_lr", "sec1_warmup", ["hapkido"],
        "목 좌우 운동", "Neck Side to Side",
        "이번에는 목을 왼쪽, 오른쪽 양옆으로 지긋이 기울여 줍니다! 시작!",
        "목 왼쪽 오른쪽 기울이기! Move your head left and right.",
        "이번엔 목을 왼쪽, 오른쪽으로 기울여요! Tilt your head gently to the left and right.",
        "목 좌우 운동! Keep your shoulders down and tilt your head left and right.",
        "Keep your shoulders relaxed and tilt your head gently left and right. Ready, go!",
        "Relax your shoulders and tilt your head cleanly side to side! Ready, go!",
        "목 양옆으로, 시작!",
        "목 양옆! Left, right!",
        "목 좌우! Side to side!",
        "목 양옆! Tilt left and right!",
        "Neck side to side, go!",
        "Side to side, begin!",
        count_type="8count_x2", default_duration_sec=10.0,
        body_group="neck",
    ),
    _mv(
        "hk_neck_circle", "sec1_warmup", ["hapkido"],
        "목 돌려주기", "Neck Circles",
        "목을 왼쪽부터 천천히 크게 돌려주고, 이어서 반대로 돌립니다! 시작!",
        "목 왼쪽부터 크게 돌리기! Roll your head in a big circle. Left, then right.",
        "목을 왼쪽부터 크게 돌리고 반대로 돌려요! Roll your head in a big circle to the left, then the other way.",
        "목 돌리기! Roll your head slowly in a big circle, then switch sides.",
        "Roll your head slowly in a big circle to the left, then switch the other way. Ready, go!",
        "Roll your neck slowly in a full circle both ways with relaxed shoulders! Go!",
        "목 돌리기, 시작!",
        "목 돌리기! Big circle!",
        "목 돌리기! Roll neck!",
        "목 크게 돌리기! Neck circles!",
        "Neck circles, ready go!",
        "Neck circles, begin!",
        count_type="8count_both", default_duration_sec=12.0,
        body_group="neck",
    ),
    _mv(
        "hk_knee_bend", "sec1_warmup", ["hapkido"],
        "무릎 굽혔다 펴기", "Knee Bends",
        "양손 무릎 위에 올리고, 무릎을 가볍게 굽혔다 펴줍니다! 시작!",
        "양손 무릎 짚고 굽혔다 펴기! Put your hands on your knees. Bend down, stand up.",
        "양손을 무릎에 올리고 가볍게 굽혔다 펴요! Put your hands on your knees. Bend down and stand up.",
        "무릎 굽혔다 펴기! Put both hands on your knees, bend down and stand straight up.",
        "Put your hands on your knees. Bend down smoothly and stand straight back up. Ready, go!",
        "Hands on your knees! Bend down smoothly and stand all the way up! Ready, go!",
        "무릎 굽혀펴기, 시작!",
        "굽혀펴기! Bend, up!",
        "무릎 굽혀펴기! Bend knees!",
        "무릎 굽혀펴기! Bend and stand!",
        "Knee bends, ready go!",
        "Knee bends, begin!",
        count_type="8count_x2", default_duration_sec=10.0,
        body_group="knee",
    ),
    _mv(
        "hk_knee_circle", "sec1_warmup", ["hapkido"],
        "무릎 돌려주기", "Knee Circles",
        "무릎을 모으고 안에서 밖으로, 이어서 밖에서 안으로 크게 돌려줍니다! 시작!",
        "무릎 모아서 돌리기! Feet together, hands on knees. Roll your knees in circles.",
        "발과 무릎을 모으고 안팎으로 돌려요! Keep your feet together and roll your knees in big circles.",
        "무릎 돌려주기! Feet together, hands on your knees, circle both ways.",
        "Bring your feet and knees together with hands on knees. Roll your knees in big circles both ways. Go!",
        "Feet together, hands on your knees—roll both knees smoothly inside out and reverse! Go!",
        "무릎 돌리기, 시작!",
        "무릎 돌리기! Circle knees!",
        "무릎 돌리기! Knee circles!",
        "무릎 돌리기! Roll your knees!",
        "Knee circles, go!",
        "Big knee circles, begin!",
        count_type="8count_both", default_duration_sec=12.0,
        body_group="knee",
    ),
    _mv(
        "hk_knee_short_l", "sec1_warmup", ["hapkido"],
        "짧게 벌려 왼쪽 무릎 눌러주기", "Short Left Side Knee Press",
        "왼발을 옆으로 짧게 벌리고, 왼쪽 무릎을 지긋이 눌러줍니다!",
        "왼발 옆으로 짧게 벌려 누르기! Open to your left side. Bend your left knee and push down gently.",
        "왼발을 옆으로 짧게 벌리고 무릎을 지긋이 눌러요! Open to your left side. Bend your left knee and push down gently.",
        "짧게 왼쪽 무릎 누르기! Open to your left side, bend your left knee and press gently.",
        "Open to your left side. Bend your left knee and push down gently.",
        "Open to your left side, bend your left knee and press gently!",
        "왼쪽 옆으로 벌려 누르기!",
        "왼쪽 벌려 누르기! Open left side!",
        "왼쪽 무릎! Open left side!",
        "왼쪽 짧게 누르기! Open left side!",
        "Open left side!",
        "Open left side, press!",
        count_type="8count_x1", default_duration_sec=8.0,
        body_group="knee",
    ),
    _mv(
        "hk_knee_short_r", "sec1_warmup", ["hapkido"],
        "짧게 벌려 오른쪽 무릎 눌러주기", "Short Right Side Knee Press",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        count_type="8count_x1", default_duration_sec=8.0,
        body_group="knee",
        is_other_side=True,
    ),
    _mv(
        "hk_knee_deep_l", "sec1_warmup", ["hapkido"],
        "넓게 벌려 왼쪽 무릎 깊게 누르기", "Deep Left Lunge Stretch",
        "다리 넓게 벌리고 왼쪽으로 깊숙이 앉아 다리를 길게 늘려줍니다! 시작!",
        "다리 넓게 벌리고 왼쪽 깊게 앉기! Spread your legs wide. Bend your left knee low.",
        "다리 넓게 벌리고 왼쪽으로 깊게 앉아요! Spread your legs wide, bend your left knee low, right leg straight.",
        "넓게 왼쪽 무릎 누르기! Spread your feet wide, sink down on your left leg, keep the right leg straight.",
        "Spread your legs wide! Bend your left knee deep, keep your right leg straight with toes up. Ready, go!",
        "Spread your feet wide! Drop low onto your left leg and stretch the right leg straight! Ready, go!",
        "왼쪽 깊게 누르기, 시작!",
        "깊게 왼쪽! Deep left!",
        "왼쪽 깊게! Bend left low!",
        "왼쪽 길게 늘리기! Deep left stretch!",
        "Deep left stretch, go!",
        "Deep left lunge, begin!",
        count_type="8count_x1", default_duration_sec=8.0,
        body_group="knee",
    ),
    _mv(
        "hk_knee_deep_r", "sec1_warmup", ["hapkido"],
        "넓게 벌려 오른쪽 무릎 깊게 누르기", "Deep Right Lunge Stretch",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        count_type="8count_x1", default_duration_sec=8.0,
        body_group="knee",
        is_other_side=True,
    ),
    _mv(
        "hk_pelvis", "sec1_warmup", ["hapkido"],
        "골반 스트레칭 (어깨 넣기)", "Hip & Shoulder Twist",
        "양손 허벅지 짚고 좌우 어깨를 안으로 깊숙이 밀어 넣으며 골반을 풉니다! 시작!",
        "양손 허벅지 짚고 어깨 넣기! Hands on your thighs. Push one shoulder in and twist.",
        "양손 허벅지 대고 좌우 어깨를 안으로 밀어 넣어요! Put your hands on your thighs, push each shoulder inside and twist.",
        "골반 스트레칭! Spread your legs wide, hands on thighs, push your shoulder in and look back.",
        "Stand in a wide stance with hands on your thighs. Push each shoulder in and look back to stretch your hips. Go!",
        "Wide stance, hands on thighs—push your shoulder in low and twist cleanly side to side! Go!",
        "골반 스트레칭, 시작!",
        "골반 풀기! Shoulder twist!",
        "어깨 넣기! Hip twist!",
        "골반 비틀기! Twist hips!",
        "Hip and shoulder twist, go!",
        "Hip and shoulder twist, begin!",
        count_type="8count_both", default_duration_sec=12.0,
        body_group="pelvis",
    ),
    _mv(
        "hk_waist", "sec1_warmup", ["hapkido"],
        "허리 돌려주기", "Waist & Hip Circles",
        "양손 허리에 얹고 왼쪽부터 허리로 큰 원을 그리며 돌려줍니다! 시작!",
        "양손 허리 대고 크게 돌리기! Put your hands on your hips. Make big circles with your hips.",
        "양손을 허리에 대고 왼쪽부터 크게 돌려요! Put your hands on your hips and make big circles with your waist.",
        "허리 돌려주기! Put your hands on your hips and swing your hips in big circles both ways.",
        "Put both hands on your hips. Make giant circles with your hips to the left, then switch ways. Go!",
        "Hands on your hips! Swing your hips in big smooth circles both directions! Go!",
        "허리 돌리기, 시작!",
        "허리 돌리기! Hip circles!",
        "허리 돌리기! Big hip circles!",
        "허리 크게 돌리기! Circle hips!",
        "Hip circles, ready go!",
        "Big waist circles, begin!",
        count_type="8count_both", default_duration_sec=12.0,
        body_group="waist",
    ),
    _mv(
        "hk_forward_back", "sec1_warmup", ["hapkido"],
        "등배운동", "Forward & Back Bends",
        "등배운동! 앞으로 숙여 손바닥, 팔꿈치 바닥 짚고, 허리 받쳐 뒤로 젖힙니다! 시작!",
        "숙여서 바닥 짚고 뒤로 젖히기! Hands down, elbows down, hands on hips and bend back.",
        "앞으로 숙여 손과 팔꿈치 바닥 짚고 뒤로 젖혀요! Touch the floor with your hands, touch with your elbows, then bend back.",
        "등배운동! Reach down to touch the mat with hands and elbows, then support your back and bend back.",
        "Bend forward to touch the floor with your hands and elbows, then put hands on your hips and bend back gently. Go!",
        "Touch hands to the mat, touch elbows down, then support your hips and bend back cleanly! Go!",
        "등배운동, 시작!",
        "등배운동! Touch, back!",
        "등배운동! Hands, bend back!",
        "등배운동! Forward and back!",
        "Forward and back bends, go!",
        "Forward and back bends, begin!",
        count_type="forward_back_8count", default_duration_sec=11.0,
        body_group="back_bend",
    ),
    _mv(
        "hk_torso_twist", "sec1_warmup", ["hapkido"],
        "몸통 비틀기", "Upper Body Twists",
        "양팔 가슴 높이로 들고 좌우로 상체를 가볍게 비틀어 줍니다! 시작!",
        "양팔 들고 상체 비틀기! Hands up by your chest. Twist left and right.",
        "양팔을 가슴 앞에 들고 상체를 좌우로 돌려요! Hold your arms up at chest height and twist left and right.",
        "몸통 비틀기! Keep your arms at chest height and twist your upper body side to side.",
        "Hold both arms up at chest height, keep your hips steady, and twist your upper body left and right. Go!",
        "Arms up by your chest! Keep hips forward and swing your upper body smoothly left and right! Go!",
        "몸통 비틀기, 시작!",
        "비틀기! Twist!",
        "몸통 비틀기! Twist left right!",
        "상체 비틀기! Upper twist!",
        "Body twists, go!",
        "Upper body twists, begin!",
        count_type="8count_x2", default_duration_sec=10.0,
        body_group="torso",
    ),
    _mv(
        "hk_shoulder", "sec1_warmup", ["hapkido"],
        "어깨 돌려주기", "Shoulder & Arm Circles",
        "양손 어깨 얹고 짧게 돌린 뒤, 양팔을 펴서 앞으로 뒤로 크게 돌립니다! 시작!",
        "양손 어깨 대고 팔 크게 돌리기! Hands on your shoulders, roll them. Now big arm circles.",
        "어깨를 짧게 돌린 뒤 두 팔을 펴서 크게 돌려요! Roll your shoulders first, then swing both arms in big circles.",
        "어깨 돌려주기! Touch your shoulders for small rolls, then swing big arm circles forward and back.",
        "Put your hands on your shoulders to roll them around, then stretch both arms out and make big circles forward and back. Go!",
        "Touch your shoulders and roll them loose, then swing full arm circles forward and backward! Go!",
        "어깨 운동, 시작!",
        "어깨! Arm circles!",
        "어깨 돌리기! Big circles!",
        "어깨 팔 돌리기! Arm circles!",
        "Shoulder and arm circles, go!",
        "Big arm circles, begin!",
        count_type="8count_both", default_duration_sec=12.0,
        body_group="shoulder",
    ),

    # =========================================================================
    # 2. 스탠딩 기초체력 - 합기도용 (12동작, 대표 2.스텐딩기초체력 그대로)
    # =========================================================================
    _mv(
        "hk_jumping_jack", "sec2_conditioning", ["hapkido"],
        "점핑잭 (팔 벌려 뛰기)", "Jumping Jacks",
        "체온 올리기! 팔 벌려 뛰기 점핑잭 10회! 하나, 둘, 셋에 구령 붙입니다! 시작!",
        "팔 벌려 뛰기 점핑잭 10회! Jump your feet wide, hands up over your head.",
        "팔 벌려 뛰기 점핑잭 10회! Jump your feet out wide and clap your hands over your head.",
        "점핑잭 10회! Jump your feet apart and raise your arms high overhead, ten times.",
        "Ten jumping jacks! Jump both feet out wide, clap your hands overhead, and jump back in. Ready, go!",
        "Ten fast jumping jacks! Full arms overhead, clap at the top—keep the rhythm! Ready, go!",
        "점핑잭 10회, 시작!",
        "점핑잭! Jumping jacks!",
        "점핑잭 10회! Jumping jacks!",
        "팔 벌려 뛰기! Ten jumping jacks!",
        "Jumping jacks, ready go!",
        "Ten jumping jacks, begin!",
        count_type="cadence_10reps", default_duration_sec=17.0,
        body_group="cond_jumping_jack",
    ),
    _mv(
        "hk_jumping_jack_3x1", "sec2_conditioning", ["hapkido"],
        "점핑잭 3회 반복 1회", "Jumping Jacks (3-Rep Burst)",
        "리듬 점핑잭 삼회 반복 일회! 세 번 연속 뛰고 구령에 맞춥니다!",
        "점핑잭 삼회 반복 일회! Jump out and clap overhead three times fast.",
        "점핑잭 삼회 반복 일회! 세 번 연속 뛰고 구령! Jump out and clap your hands overhead three times fast.",
        "점핑잭 삼회 반복 일회! Do three quick jumping jacks in a row on each count.",
        "Quick jumping jacks! Jump feet out and hands overhead three times in a row on the count. Ready, go!",
        "Speed jumping jacks! Three crisp reps back to back on every count! Go!",
        "점핑잭 삼회 반복 일회!",
        "점핑잭 삼회 반복 일회! Three jacks!",
        "점핑잭 삼회 반복 일회! Three reps!",
        "점핑잭 삼회 반복 일회! Three quick jacks!",
        "Three-rep jumping jacks, go!",
        "Three-rep jumping jacks, begin!",
        count_type="reps_3x1", default_duration_sec=28.0,
        body_group="cond_jumping_jack",
    ),
    _mv(
        "hk_squat_jump", "sec2_conditioning", ["hapkido"],
        "쪼그려 점프", "Squat Jumps",
        "하체 폭발력! 깊게 쪼그려 앉았다가 힘차게 높이 점프 10회! 시작!",
        "깊게 쪼그려 앉아 점프 10회! Squat down low, then jump up high.",
        "깊게 쪼그려 앉았다가 높이 점프 10회! Bend your knees low, then jump straight up high.",
        "쪼그려 점프 10회! Squat down low with your chest up, then jump straight up high.",
        "Ten squat jumps! Squat down low, keep your chest up, and jump high toward the ceiling. Go!",
        "Ten big squat jumps! Drop low, explode straight up, and land softly! Ten reps, go!",
        "쪼그려 점프 10회, 시작!",
        "쪼그려 점프! Squat jump!",
        "점프 10회! Squat jumps!",
        "쪼그려 점프! Squat and jump!",
        "Ten squat jumps, go!",
        "Big squat jumps, begin!",
        count_type="cadence_10reps", default_duration_sec=18.0,
        body_group="cond_squat_jump",
    ),
    _mv(
        "hk_squat_jump_3x1", "sec2_conditioning", ["hapkido"],
        "쪼그려 뛰기 3회 반복 1회", "Squat Jumps (3-Rep Burst)",
        "쪼그려 뛰기 삼회 반복 일회! 낮게 앉았다가 연속으로 세 번 뜁니다!",
        "쪼그려 뛰기 삼회 반복 일회! Squat low and jump three times in a row.",
        "쪼그려 뛰기 삼회 반복 일회! 낮게 앉았다가 연속 점프! Squat low and do three squat jumps in a row.",
        "쪼그려 뛰기 삼회 반복 일회! Drop down low and bounce into three squat jumps in a row.",
        "Three squat jumps in a row! Squat low and jump straight up three times without stopping. Ready, go!",
        "Three squat jumps back to back—stay low and bounce right back up! Go!",
        "쪼그려 뛰기 삼회 반복 일회!",
        "쪼그려 뛰기 삼회 반복 일회! Three jumps!",
        "쪼그려 삼회 반복 일회! Three squat jumps!",
        "삼회 반복 일회! Three jumps!",
        "Three squat jumps, go!",
        "Triple squat jumps, begin!",
        count_type="reps_3x1", default_duration_sec=28.0,
        body_group="cond_squat_jump",
    ),
    _mv(
        "hk_burpee", "sec2_conditioning", ["hapkido"],
        "버피 테스트", "Burpees",
        "전신 버피 테스트 10회! 엎드려, 뻗쳐, 모아, 높이 점프! 시작!",
        "버피 테스트 10회! Hands on the floor, kick feet back, pull in, jump up.",
        "버피 테스트 10회! Put hands on the floor, kick your feet back, pull in, and jump high.",
        "전신 버피 10회! Squat down, hands on the mat, kick feet back, snap in, and jump up.",
        "Ten burpees! Put both hands on the floor, kick your feet back straight, jump them back in, and jump high. Go!",
        "Ten full burpees! Hands down, kick back, snap feet in, and explode up high! Go!",
        "버피 10회, 시작!",
        "버피! Burpees!",
        "버피 10회! Burpees!",
        "전신 버피! Ten burpees!",
        "Ten burpees, ready go!",
        "Full burpees, begin!",
        count_type="cadence_10reps", default_duration_sec=20.0,
        body_group="cond_burpee",
    ),
    _mv(
        "hk_burpee_3x1", "sec2_conditioning", ["hapkido"],
        "버피 3회 반복 1회", "Burpees (3-Rep Burst)",
        "전신 버피 삼회 반복 일회! 빠르게 엎드렸다 일어나며 세 번 연속 실시합니다!",
        "버피 삼회 반복 일회! Hands down, kick back, jump up three times.",
        "버피 삼회 반복 일회! 세 번 연속 실시! Drop down, kick legs back, and jump up three times.",
        "전신 버피 삼회 반복 일회! Do three full burpees in a row on each count.",
        "Three burpees in a row! Hands down, kick back, snap in and jump three times back to back. Ready, go!",
        "Speed burpees! Drop, kick back, and jump three times back to back cleanly! Go!",
        "버피 삼회 반복 일회!",
        "버피 삼회 반복 일회! Three burpees!",
        "버피 삼회 반복 일회! Three fast burpees!",
        "버피 삼회 반복 일회! Three burpees!",
        "Three fast burpees, go!",
        "Triple speed burpees, begin!",
        count_type="reps_3x1", default_duration_sec=28.0,
        body_group="cond_burpee",
    ),
    _mv(
        "hk_tuck_jump", "sec2_conditioning", ["hapkido"],
        "무릎 모아 점프", "Knee Tuck Jumps",
        "제자리에서 높이 뛰어 공중에서 양 무릎을 가슴까지 끌어당깁니다 10회! 시작!",
        "높이 뛰어 무릎 가슴에 모으기! Jump high and pull both knees to your chest.",
        "높이 뛰어 공중에서 양 무릎을 가슴까지 당겨요! Jump high and pull both knees up to your chest.",
        "무릎 모아 점프 10회! Jump straight up and pull both knees high to your chest.",
        "Ten knee tuck jumps! Jump straight up, pull both knees high to your chest, and land softly. Ready, go!",
        "Ten high knee tuck jumps—pull both knees tight to your chest and land soft on your feet! Go!",
        "무릎 모아 점프, 시작!",
        "무릎 점프! Knees up!",
        "무릎 모아 점프! Tuck jumps!",
        "무릎 당겨 점프! Tuck jumps!",
        "Knee tuck jumps, go!",
        "High tuck jumps, begin!",
        count_type="cadence_10reps", default_duration_sec=18.0,
        body_group="cond_tuck_jump",
    ),
    _mv(
        "hk_sargent_jump", "sec2_conditioning", ["hapkido"],
        "서전트 점프 (수직 높이뛰기)", "Vertical Sargent Jumps",
        "양팔 힘차게 휘두르며 천장을 향해 수직 최고 높이로 뛰어오릅니다 10회! 시작!",
        "양팔 휘둘러 최고 높이 점프! Swing both arms and jump up high to touch the ceiling.",
        "양팔을 크게 휘두르며 수직 최고 높이로 뛰어요! Swing both arms hard and jump straight up as high as you can.",
        "서전트 점프 10회! Swing your arms up and jump straight toward the ceiling as high as you can.",
        "High vertical jumps! Swing both arms from behind and jump straight up to reach as high as you can ten times. Ready, go!",
        "Max vertical jumps! Swing both arms hard and reach straight for the ceiling ten times! Go!",
        "서전트 점프, 시작!",
        "높이 점프! Jump high!",
        "수직 점프! Reach high!",
        "최고 높이 점프! Vertical jump!",
        "Vertical jumps, ready go!",
        "Max vertical jumps, begin!",
        count_type="single_rep_10", default_duration_sec=22.0,
        body_group="cond_sargent",
    ),
    _mv(
        "hk_foot_touch_run", "sec2_conditioning", ["hapkido"],
        "발터치 달리기 (제자리 고속 스텝)", "Fast Feet Touch Run",
        "무릎을 빠르게 들어 올리며 손바닥으로 발을 터치하듯 제자리 전력 달리기! 시작!",
        "제자리에서 손으로 발 터치하며 빠르게 달리기! Run fast in place and tap your feet with your hands.",
        "무릎을 빠르게 들어 손으로 발을 터치하며 달려요! Lift your knees fast and tap your feet with your hands in place.",
        "발터치 달리기! Pump your arms, move your feet fast, and tap each foot quickly.",
        "Fast feet touch run! Run in place driving your knees up fast and tap your feet with your hands. Ready, go!",
        "Fast feet sprint in place—quick footwork, pump your arms, and tap each foot! Go!",
        "발터치 달리기, 시작!",
        "달리기! Fast feet!",
        "빠른 달리기! Run fast!",
        "발터치 달리기! Fast feet sprint!",
        "Fast feet run, go!",
        "Fast feet sprint, begin!",
        count_type="cadence_10reps", default_duration_sec=17.0,
        body_group="cond_run",
    ),
    _mv(
        "hk_front_lunge", "sec2_conditioning", ["hapkido"],
        "앞 런지 스쿼트", "Forward Lunges",
        "앞으로 한 발 크게 내딛고 뒷무릎이 바닥에 닿기 직전까지 깊게 앉았다 돌아옵니다! 시작!",
        "앞으로 크게 딛고 깊게 앉기! Take a big step forward, drop your back knee low, stand back up.",
        "앞으로 크게 한 발 내딛고 뒷무릎 낮추며 앉았다 일어나요! Take a big step forward, bend both knees low, and push back.",
        "앞 런지 스쿼트! Step forward long, bend down until your back knee is near the mat, and push back.",
        "Forward lunges! Take a big step forward, lower your back knee just above the mat with back straight, and push back. Ready, go!",
        "Alternating forward lunges—keep your chest tall, step long, drop low, and drive back! Go!",
        "앞 런지 스쿼트, 시작!",
        "앞 런지! Front lunge!",
        "앞으로 런지! Step forward!",
        "앞 런지! Forward lunges!",
        "Forward lunges, ready go!",
        "Forward lunges, begin!",
        count_type="single_rep_10", default_duration_sec=22.0,
        body_group="cond_lunge",
    ),
    _mv(
        "hk_back_lunge", "sec2_conditioning", ["hapkido"],
        "뒤 런지 스쿼트", "Reverse Lunges",
        "이번에는 뒤로 한 발 길게 뻗어 중심을 잡으며 깊게 앉았다 일어납니다! 시작!",
        "뒤로 크게 뻗어 앉기! Step one foot far back, drop your knee low, stand up.",
        "뒤로 한 발 길게 빼고 중심 잡으며 앉았다 일어나요! Step one leg far back, bend low with balance, and stand up.",
        "뒤 런지 스쿼트! Step back into a deep lunge while keeping your chest tall, then stand back up.",
        "Reverse lunges! Step one foot far back, bend both knees low with steady balance, and stand back up. Ready, go!",
        "Alternating back lunges—step back smoothly, keep your balance strong, and drive up! Go!",
        "뒤 런지 스쿼트, 시작!",
        "뒤 런지! Back lunge!",
        "뒤로 런지! Step back!",
        "뒤 런지! Reverse lunges!",
        "Back lunges, ready go!",
        "Reverse lunges, begin!",
        count_type="single_rep_10", default_duration_sec=22.0,
        body_group="cond_lunge",
    ),
    _mv(
        "hk_jump_lunge", "sec2_conditioning", ["hapkido"],
        "발바꿔 점프 런지 스쿼트", "Jumping Split Lunges",
        "런지 자세에서 힘차게 뛰어 공중에서 앞뒤 발을 교차해 착지합니다 10회! 시작!",
        "점프해서 공중에서 앞뒤 발 바꾸기! Jump up and switch your front and back legs in the air.",
        "런지 자세에서 뛰어 공중에서 앞뒤 발을 바꿔 착지해요! Jump from lunge stance and switch your feet in the air.",
        "발바꿔 점프 런지 10회! Jump up from a lunge, switch your feet in mid-air, and land low.",
        "Jumping split lunges! Jump up from a deep lunge, switch your feet cleanly in mid-air, and land softly. Ready, go!",
        "Explosive jump lunges—maximize air time, switch feet cleanly, and land softly! Go!",
        "점프 런지, 시작!",
        "발바꿔 점프! Switch!",
        "점프 런지! Jump switch!",
        "발바꿔 점프 런지! Jump lunges!",
        "Jumping lunges, go!",
        "Jump lunges, begin!",
        count_type="cadence_10reps", default_duration_sec=18.0,
        body_group="cond_lunge",
    ),

    # =========================================================================
    # 3. 기본 스트레칭 - 합기도용 (17동작, 대표 3.기본스트레칭 순서 그대로)
    # =========================================================================
    _mv(
        "hk_sit_down", "sec3_stretching", ["hapkido"],
        "모두 자리에 앉기", "Sit Down on Mat",
        "이제 매트에 모두 다리 펴고 바르게 자리에 앉아 주세요.",
        "다리 펴고 자리에 앉기! Sit down on the mat. Put both legs straight out.",
        "매트에 다리 펴고 바르게 앉아 주세요! Sit down on the mat and put both legs straight out.",
        "모두 다리를 펴고 자리에 앉습니다! Please sit down on the mat and stretch both legs straight out.",
        "Everyone sit down on the mat, keep your back straight, and put both legs straight out in front.",
        "Sit down on the mat cleanly—back straight, legs straight out in front!",
        "자리에 앉습니다!",
        "앉기! Sit down!",
        "모두 앉기! Sit down!",
        "자리에 앉기! Sit on the mat!",
        "Sit down on the mat!",
        "Sit down, legs straight!",
        count_type="cue_only", default_duration_sec=5.0, wait_after_sec=2.5,
        body_group="stretch_sit",
    ),
    _mv(
        "hk_sit_forward", "sec3_stretching", ["hapkido"],
        "다리 펴고 몸 앞으로 숙이기", "Seated Forward Fold",
        "양 무릎 쭉 펴고 숨을 내쉬며 상체를 앞으로 지긋이 숙여 발끝을 잡습니다!",
        "무릎 펴고 숙여 발끝 잡기! Keep your knees straight. Reach forward and touch your toes.",
        "무릎 펴고 숨 내쉬며 앞으로 숙여 발끝을 잡아요! Keep your knees straight, reach forward and grab your toes.",
        "다리 펴고 앞으로 숙이기! Keep both knees straight, breathe out slowly, reach for your toes and hold.",
        "Keep both knees straight! Breathe out slowly, reach your hands forward to grab your toes, and hold.",
        "Knees locked straight! Breathe out slowly, grab your toes, and pull your chest forward—hold!",
        "앞으로 숙이기, 유지!",
        "앞으로! Reach toes!",
        "앞으로 숙이기! Touch toes!",
        "앞으로 숙이기! Reach and hold!",
        "Reach your toes, hold!",
        "Grab your toes, hold!",
        count_type="hold_10s", default_duration_sec=14.0,
        body_group="stretch_sit",
    ),
    _mv(
        "hk_ankle_r_on_l", "sec3_stretching", ["hapkido"],
        "오른발 위 왼발 올려 발목 돌리기", "Left Ankle Circles",
        "오른발 허벅지 위에 왼발을 올리고 손으로 발목을 크게 돌려줍니다! 시작!",
        "오른쪽 허벅지 위 왼발 올려 돌리기! Put your left foot on your right thigh. Roll your ankle.",
        "오른다리 위에 왼발 올리고 손으로 발목을 크게 돌려요! Put your left foot on your right thigh and roll your ankle around.",
        "왼발 올려 발목 돌리기! Rest your left foot on your right thigh and roll your ankle in big circles.",
        "Put your left foot up on your right thigh, hold your toes with your hand, and roll your ankle in big circles. Go!",
        "Left foot up on your right thigh—grab your toes and roll your ankle in big smooth circles! Go!",
        "왼발 발목 돌리기, 시작!",
        "왼발목! Left ankle!",
        "발목 돌리기! Roll ankle!",
        "왼발목 돌리기! Roll left ankle!",
        "Left ankle circles, go!",
        "Roll left ankle, begin!",
        count_type="8count_both", default_duration_sec=12.0,
        body_group="stretch_ankle",
    ),
    _mv(
        "hk_grab_ankle_fwd", "sec3_stretching", ["hapkido"],
        "몸 앞으로 숙여 발목 잡기", "Grab Ankle Stretch",
        "한쪽 다리를 접어 올린 채 상체를 앞으로 지긋이 숙여 뻗은 발목을 잡습니다!",
        "앞으로 숙여 뻗은 발목 잡기! Lean forward and grab your front ankle.",
        "한 다리 올린 채 숙여서 앞 발목을 잡아요! Keep one leg bent up, lean forward and hold your front ankle.",
        "숙여 발목 잡기! Keep your foot resting up, lean your chest forward, grab your ankle and hold.",
        "Keep your left foot resting on your thigh, lean forward over your straight leg, grab the ankle, and hold.",
        "Lean your chest forward over your straight leg, grab your front ankle, and hold steady!",
        "발목 잡고 유지!",
        "발목 잡기! Grab ankle!",
        "숙여 잡기! Hold ankle!",
        "앞으로 숙이기! Grab and hold!",
        "Grab your ankle and hold!",
        "Lean forward and hold!",
        count_type="hold_10s", default_duration_sec=14.0,
        body_group="stretch_ankle",
    ),
    _mv(
        "hk_outer_foot_push", "sec3_stretching", ["hapkido"],
        "발 바깥쪽 잡고 무릎 밀어주기", "Outer Foot & Knee Press",
        "올린 발의 바깥쪽을 잡고 접힌 무릎을 바닥 쪽으로 지긋이 눌러 줍니다!",
        "발 바깥쪽 잡고 무릎 누르기! Hold the side of your foot. Push your knee down.",
        "올린 발 바깥쪽을 잡고 접힌 무릎을 바닥 쪽으로 눌러요! Hold the outside of your foot and push your knee gently down.",
        "발 바깥쪽 잡고 무릎 밀어주기! Hold the outside of your lifted foot and press your knee toward the floor.",
        "Hold the outside edge of your lifted foot and gently push your bent knee down toward the floor.",
        "Hold the outside of your foot and press your bent knee gently down toward the mat—hold!",
        "무릎 지긋이 누르기!",
        "무릎 누르기! Push knee!",
        "무릎 밀기! Knee down!",
        "무릎 눌러주기! Push knee down!",
        "Push your knee down, hold!",
        "Press knee down, hold!",
        count_type="hold_10s", default_duration_sec=14.0,
        body_group="stretch_ankle",
    ),
    _mv(
        "hk_ankle_l_on_r", "sec3_stretching", ["hapkido"],
        "왼발 위 오른발 올려 발목 돌리기", "Right Ankle Circles",
        "발을 바꿔서 왼발 위에 오른발을 올리고 오른쪽 발목을 크게 돌려줍니다! 시작!",
        "발 바꿔 오른발 올리고 발목 돌리기! Switch feet. Put your right foot up and roll your ankle.",
        "발 바꿔 왼다리 위 오른발 올리고 발목을 크게 돌려요! Switch legs, put your right foot on your left thigh and roll your ankle.",
        "오른발 올려 발목 돌리기! Switch sides, put your right foot on your left thigh and roll big circles.",
        "Switch legs! Put your right foot up on your left thigh, hold your toes, and roll your ankle around. Go!",
        "Switch sides—right foot on your left thigh, grab your toes, and roll big circles! Go!",
        "오른발 발목 돌리기, 시작!",
        "오른발목! Right ankle!",
        "오른발목! Roll right ankle!",
        "오른발목 돌리기! Right ankle circles!",
        "Right ankle circles, go!",
        "Roll right ankle, begin!",
        count_type="8count_both", default_duration_sec=12.0,
        body_group="stretch_ankle",
    ),
    _mv(
        "hk_butterfly_bounce", "sec3_stretching", ["hapkido"],
        "양발 안으로 당겨 무릎 튕기기", "Butterfly Knee Bounce",
        "양 발바닥을 서로 마주 대고 몸 안으로 당긴 뒤 무릎을 가볍게 위아래로 튕겨줍니다! 시작!",
        "발바닥 모으고 나비처럼 무릎 튕기기! Put your feet together. Bounce your knees like butterfly wings.",
        "양 발바닥 맞대고 당긴 뒤 무릎을 위아래로 튕겨요! Put your feet together close and bounce both knees up and down.",
        "나비 자세 무릎 튕기기! Pull both feet in close and bounce your knees gently like a butterfly.",
        "Put the bottoms of your feet together, pull your heels close, and bounce both knees gently up and down. Ready, go!",
        "Soles together, heels pulled in tight—bounce both knees up and down like a butterfly! Go!",
        "나비 자세 튕기기, 시작!",
        "나비 자세! Butterfly!",
        "무릎 튕기기! Bounce knees!",
        "나비 자세! Butterfly bounce!",
        "Butterfly bounce, go!",
        "Butterfly knees, begin!",
        count_type="8count_x2", default_duration_sec=10.0,
        body_group="stretch_butterfly",
    ),
    _mv(
        "hk_butterfly_fold", "sec3_stretching", ["hapkido"],
        "발 당기며 상체 숙이기", "Butterfly Forward Fold",
        "발끝을 꽉 잡고 숨을 길게 내쉬며 이마가 바닥에 닿도록 앞으로 꾹 숙여줍니다!",
        "발끝 잡고 이마 바닥으로 숙이기! Hold your toes and lean your head down toward your feet.",
        "발끝을 잡고 숨 내쉬며 앞으로 꾹 숙여요! Hold your toes, breathe out, and lean your chest down toward your feet.",
        "나비 자세 상체 숙이기! Push your knees down with your elbows and lean your forehead forward.",
        "Hold onto your feet, push your knees down gently with your elbows, lean forward slowly, and hold.",
        "Grab your toes, press knees down with your elbows, and bring your forehead down—hold!",
        "앞으로 숙여 유지!",
        "숙이기! Lean forward!",
        "나비 숙이기! Head down!",
        "나비 자세 숙이기! Fold forward!",
        "Butterfly fold, hold!",
        "Lean forward and hold!",
        count_type="hold_10s", default_duration_sec=14.0,
        body_group="stretch_butterfly",
    ),
    _mv(
        "hk_straddle_center", "sec3_stretching", ["hapkido"],
        "다리 벌려 발목 잡고 숙이기", "Straddle Center Stretch",
        "다리를 V자로 넓게 벌리고 중앙으로 상체를 숙여 양 발목이나 바닥을 짚습니다!",
        "다리 넓게 벌려 가운데로 숙이기! Spread your legs wide. Reach forward to the middle.",
        "다리를 넓게 벌리고 가운데로 상체를 숙여 바닥을 짚어요! Open both legs wide, reach forward to the middle and hold.",
        "다리 벌려 중앙 숙이기! Spread your legs wide, keep toes up, and stretch both hands forward down the middle.",
        "Open both legs wide in a V, keep your knees straight, reach both hands forward down the middle, and hold.",
        "Open wide into a V—knees straight, toes up, reach both hands forward down the center and hold!",
        "가운데로 숙이기!",
        "가운데! Middle!",
        "앞으로 숙이기! Reach middle!",
        "가운데 숙이기! Center stretch!",
        "Reach center and hold!",
        "Center stretch, hold!",
        count_type="hold_10s", default_duration_sec=14.0,
        body_group="stretch_straddle",
    ),
    _mv(
        "hk_straddle_left", "sec3_stretching", ["hapkido"],
        "다리 벌려 왼쪽으로 숙이기", "Straddle Left Stretch",
        "이번엔 왼쪽 발끝을 향해 상체를 깊게 숙여 옆구리와 햄스트링을 늘려줍니다!",
        "왼쪽 발끝으로 깊게 숙이기! Reach both hands to your left foot and hold.",
        "이번엔 왼쪽 발끝을 향해 몸을 깊게 숙여요! Reach both hands to your left foot and bring your chest down.",
        "왼쪽으로 깊게 숙이기! Reach both arms toward your left toes and bring your chest to your knee.",
        "Turn toward your left leg, reach both hands to grab your left foot, bring your chest down, and hold.",
        "Reach both hands to your left foot—pull your chest low over the knee and hold!",
        "왼쪽으로 숙이기!",
        "왼쪽! Reach left!",
        "왼쪽 숙이기! Left foot!",
        "왼쪽으로 숙이기! Stretch left!",
        "Reach left and hold!",
        "Left leg stretch, hold!",
        count_type="hold_10s", default_duration_sec=14.0,
        body_group="stretch_straddle",
    ),
    _mv(
        "hk_straddle_right", "sec3_stretching", ["hapkido"],
        "다리 벌려 오른쪽으로 숙이기", "Straddle Right Stretch",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        count_type="hold_10s", default_duration_sec=14.0,
        body_group="stretch_straddle",
        is_other_side=True,
    ),
    _mv(
        "hk_lie_leg_raise", "sec3_stretching", ["hapkido"],
        "누워서 다리 들기 (레그 레이즈)", "Lying Leg Raises",
        "바닥에 편하게 누워 양손 엉덩이 옆 대고, 두 다리를 곧게 펴서 10회 올렸다 내립니다! 시작!",
        "누워서 다리 곧게 펴고 올렸다 내리기! Lie flat on your back. Lift both straight legs up and down.",
        "누워서 양손 엉덩이 옆 대고 두 다리를 곧게 올려요! Lie flat, hands beside your hips, lift both straight legs ten times.",
        "누워서 다리 들기 10회! Lie on your back, hands by your hips, keep knees straight and lift legs up and down.",
        "Lie flat on your back with both hands beside your hips. Keep your knees straight and lift both legs up and down ten times. Go!",
        "Lie flat on your back, hands by your hips—keep legs straight, raise up and lower slow ten times! Go!",
        "다리 들기 10회, 시작!",
        "다리 들기! Leg lifts!",
        "레그 레이즈! Leg raises!",
        "다리 들기! Lift both legs!",
        "Leg raises, go!",
        "Lying leg raises, begin!",
        count_type="single_rep_10", default_duration_sec=22.0,
        body_group="stretch_lying_core",
    ),
    _mv(
        "hk_lie_feet_mat", "sec3_stretching", ["hapkido"],
        "양발 매트 위 살짝 띄워 버티기", "Hover Hold Above Mat",
        "두 다리를 바닥에서 10cm만 살짝 띄운 채 복근에 힘을 주고 버팁니다!",
        "양발 바닥에서 살짝 띄우고 버티기! Keep both feet just above the mat and hold.",
        "두 다리를 바닥에서 살짝 띄우고 배에 힘줘서 버텨요! Hold both feet just off the mat and tighten your stomach.",
        "양발 매트 위 띄워 버티기! Keep legs straight, hold your heels just above the mat, and hold tight.",
        "Keep both legs straight, lift your heels just above the mat without touching down, tighten your stomach, and hold.",
        "Hold both straight legs a few inches off the mat—keep your stomach tight and hold steady!",
        "발 띄우고 버티기!",
        "버티기! Hold legs up!",
        "복근 버티기! Hold up!",
        "발 띄워 버티기! Hold off mat!",
        "Hold legs off mat!",
        "Hold your feet up!",
        count_type="hold_10s", default_duration_sec=14.0,
        body_group="stretch_lying_core",
    ),
    _mv(
        "hk_lie_leg_open_close", "sec3_stretching", ["hapkido"],
        "누워서 다리 벌렸다 모으기", "Lying Leg Scissors",
        "두 다리를 하늘로 들어 올려 좌우로 크게 벌렸다 모으기를 반복합니다! 시작!",
        "두 다리 위로 들고 크게 벌렸다 모으기! Legs straight up. Open them wide and close.",
        "두 다리를 하늘로 들어 좌우로 크게 벌렸다 모아요! Lift your legs straight up, open them wide, and close together.",
        "누워서 다리 벌렸다 모으기! Raise both legs straight up, open wide into a V, and pull together.",
        "Lift both legs straight up toward the ceiling. Open wide into a big V and squeeze them back together. Ready, go!",
        "Legs straight up to the ceiling—spread wide into a V and squeeze tight back together! Go!",
        "벌렸다 모으기, 시작!",
        "벌리고 모으기! Open, close!",
        "다리 벌리기! Open and close!",
        "벌렸다 모으기! Open and close!",
        "Open and close legs, go!",
        "Open and close legs, begin!",
        count_type="8count_x2", default_duration_sec=10.0,
        body_group="stretch_lying_core",
    ),
    _mv(
        "hk_lie_bridge", "sec3_stretching", ["hapkido"],
        "배 쳐올려주기 (브릿지 3초-3초-10초)", "Glute Bridge Holds",
        "무릎 세우고 엉덩이를 하늘로 들어 올립니다! 하나 3초, 둘 3초, 셋에는 10초 버팁니다! 시작!",
        "무릎 세우고 엉덩이 높이 들기! Bend your knees, feet on mat. Push your hips up high and hold.",
        "무릎 세우고 엉덩이를 하늘로 들어 버텨요! Bend your knees with feet flat, lift your hips up high and hold.",
        "배 쳐올려주기 브릿지! Keep knees bent with feet flat, push through your heels and lift your hips high.",
        "Bend your knees with feet flat on the mat, push your hips up high—hold three seconds, three seconds, and ten seconds. Go!",
        "Knees bent, feet flat—drive your hips all the way up and hold three, three, and ten seconds! Go!",
        "브릿지, 시작!",
        "브릿지! Hips up!",
        "골반 들기! Bridge up!",
        "브릿지 버티기! Bridge hold!",
        "Hip bridge holds, go!",
        "Bridge holds, begin!",
        count_type="bridge_pattern", default_duration_sec=28.0,
        body_group="stretch_lying_core",
    ),
    _mv(
        "hk_lie_front_kick", "sec3_stretching", ["hapkido"],
        "누워서 앞차기", "Lying Front Kicks",
        "누운 상태에서 양 발끝을 교대로 얼굴 높이까지 삼회 반복 일회로 차올립니다!",
        "누워서 앞차기 삼회 반복 일회! Lie back and kick each straight leg high up three times.",
        "누워서 앞차기 삼회 반복 일회! 발을 교대로 높이 차올려요! Keep knees straight and kick each leg up high three times.",
        "누워서 앞차기 삼회 반복 일회! Lie on your back, keep legs straight, and kick high up in three-rep rhythm.",
        "Lying front kicks! Keep your lower back on the mat and your legs straight, kicking high up three times in a row. Ready, go!",
        "Lying front kicks! Snap each straight leg high toward your face cleanly—three reps per count! Go!",
        "누워서 앞차기 삼회 반복 일회!",
        "누워서 앞차기 삼회 반복 일회! Front kick!",
        "누워서 앞차기 삼회 반복 일회! Three front kicks!",
        "누워서 앞차기 삼회 반복 일회! Lying front kicks!",
        "Lying front kicks, go!",
        "Lying front kicks, begin!",
        count_type="reps_3x1", default_duration_sec=28.0,
        body_group="stretch_lying_kick",
    ),
    _mv(
        "hk_lie_outer_kick", "sec3_stretching", ["hapkido"],
        "누워서 바깥 족도 밀어차기", "Lying Outer Foot-Edge Push Kicks",
        "몸을 살짝 틀어 바깥 족도로 다리를 길게 삼회 반복 일회로 밀어찹니다!",
        "바깥 족도 밀어차기 삼회 반복 일회! Turn slightly to the side. Push out with the side of your foot.",
        "바깥 족도 밀어차기 삼회 반복 일회! 옆으로 길게 밀어차요! Turn slightly and push kick out long with the edge of your foot.",
        "누워서 바깥 족도 밀어차기 삼회 반복 일회! Turn slightly onto your hip and push kick out cleanly with your foot edge.",
        "Turn slightly onto your hip and push kick out cleanly with the side edge of your foot. Ready, go!",
        "Turn onto your hip and drive long push kicks out with the outer edge of your foot! Ready, go!",
        "바깥 족도 밀어차기 삼회 반복 일회!",
        "바깥 족도 밀어차기 삼회 반복 일회! Push kick!",
        "바깥 족도 밀어차기 삼회 반복 일회! Side push kick!",
        "바깥 족도 밀어차기 삼회 반복 일회! Foot-edge push!",
        "Outer foot push kicks, go!",
        "Foot-edge push kicks, begin!",
        count_type="reps_3x1", default_duration_sec=28.0,
        body_group="stretch_lying_kick",
    ),

    # =========================================================================
    # 1. 기본 몸풀기 - 음악줄넘기용 (간단 필수 관절 6동작)
    # =========================================================================
    _mv(
        "jr_wrist_ankle", "sec1_warmup", ["jump_rope"],
        "손목·발목 털고 돌리기 (줄넘기 필수)", "Wrist & Ankle Warm-up",
        "줄넘기 핵심 관절! 양손 깍지 끼고 손목과 발목을 가볍게 털고 돌려줍니다! 시작!",
        "손 깍지 끼고 손목 발목 돌리기! Hands together. Shake and roll your wrists and ankles.",
        "양손 깍지 끼고 손목과 발목을 가볍게 털고 돌려요! Put your hands together and roll your wrists and ankles.",
        "손목·발목 풀기! Put your fingers together and roll both wrists and ankles before jumping.",
        "Jump rope warm-up! Put your fingers together, shake loose, and roll your wrists and ankles smoothly. Ready, go!",
        "Roll your wrists and ankles loose both ways before we jump! Ready, go!",
        "손목 발목 돌리기, 시작!",
        "손목 발목! Wrist, ankle!",
        "손목 발목! Roll wrists, ankles!",
        "손목 발목 풀기! Wrists and ankles!",
        "Wrists and ankles, go!",
        "Roll wrists and ankles, begin!",
        count_type="8count_both", default_duration_sec=12.0,
        body_group="jr_wrist_ankle",
    ),
    _mv(
        "jr_neck_quick", "sec1_warmup", ["jump_rope"],
        "목 가볍게 풀기", "Quick Neck Mobility",
        "양손 허리 대고 목을 위아래, 좌우로 가볍게 움직여 긴장을 풉니다! 시작!",
        "양손 허리 대고 목 가볍게 풀기! Put your hands on your hips. Look up, down, left, right.",
        "양손 허리 대고 목을 위아래 좌우로 가볍게 움직여요! Hands on your hips, move your head up, down, left and right.",
        "목 가볍게 풀기! Put your hands on your hips and gently move your head up, down, left and right.",
        "Put your hands on your hips! Move your head gently up, down, left and right to relax your neck. Ready, go!",
        "Hands on hips—move your head cleanly up, down, left and right! Ready, go!",
        "목 풀기, 시작!",
        "목 풀기! Neck!",
        "목 풀기! Move neck!",
        "가벼운 목 풀기! Neck stretch!",
        "Quick neck stretch, go!",
        "Quick neck stretch, begin!",
        count_type="8count_x2", default_duration_sec=10.0,
        body_group="neck",
    ),
    _mv(
        "jr_shoulder_wrist", "sec1_warmup", ["jump_rope"],
        "어깨·팔·손목 돌리기", "Shoulder & Rope Arm Circles",
        "줄 돌리는 리듬으로 팔꿈치와 어깨, 손목을 앞으로 뒤로 가볍게 돌려줍니다! 시작!",
        "줄 돌리듯 어깨와 손목 돌리기! Elbows in. Circle your arms and wrists like turning a rope.",
        "줄 돌리는 리듬으로 어깨와 팔, 손목을 앞뒤로 돌려요! Keep elbows by your sides and roll wrists forward and back.",
        "어깨·팔·손목 돌리기! Keep your elbows relaxed by your sides and circle your shoulders and wrists.",
        "Hold your elbows comfortably by your sides like holding a jump rope, and roll your wrists and shoulders forward and back. Ready, go!",
        "Elbows in by your sides—turn your wrists and roll shoulders smoothly forward and back! Go!",
        "어깨 돌리기, 시작!",
        "어깨! Arm circles!",
        "팔 돌리기! Roll wrists!",
        "어깨 돌리기! Circle arms!",
        "Arm and wrist circles, go!",
        "Shoulder and wrist circles, begin!",
        count_type="8count_both", default_duration_sec=12.0,
        body_group="shoulder",
    ),
    _mv(
        "jr_knee_bounce", "sec1_warmup", ["jump_rope"],
        "무릎 굽혀펴기와 돌리기", "Knee Bends & Circles",
        "양손 무릎 얹고 탄력 있게 가볍게 굽혔다 펴며 무릎 관절을 깨웁니다! 시작!",
        "양손 무릎 대고 가볍게 굽혀펴기! Put your hands on your knees. Bend down lightly and roll.",
        "양손 무릎 위에 얹고 가볍게 굽혔다 펴며 돌려요! Hands on your knees, bend lightly and roll your knees.",
        "무릎 풀기! Put your hands lightly on your knees, bend softly and roll your knees around.",
        "Put both hands on your knees, bend down softly with a light bounce, and roll your knees. Ready, go!",
        "Hands on your knees—soft knee bends and smooth circles to wake up your legs! Go!",
        "무릎 풀기, 시작!",
        "무릎! Knee bend!",
        "무릎 풀기! Bend knees!",
        "무릎 굽혀펴기! Knee bends!",
        "Knee warm-up, go!",
        "Knee bends and circles, begin!",
        count_type="8count_both", default_duration_sec=12.0,
        body_group="knee",
    ),
    _mv(
        "jr_waist_light", "sec1_warmup", ["jump_rope"],
        "허리 가볍게 돌리기", "Light Waist Circles",
        "양손 허리에 대고 상체 중심을 잡으며 허리를 가볍게 돌려줍니다! 시작!",
        "양손 허리 대고 가볍게 돌리기! Put your hands on your hips. Easy hip circles.",
        "양손 허리에 대고 중심 잡으며 허리를 가볍게 돌려요! Hands on your hips, keep balance and make easy circles.",
        "허리 가볍게 돌리기! Put your hands on your hips and make smooth light circles with your hips.",
        "Put your hands on your hips, stand with good balance, and roll your hips smoothly both ways. Go!",
        "Hands on your hips—smooth easy circles with your waist both ways! Go!",
        "허리 돌리기, 시작!",
        "허리! Hip circle!",
        "허리 돌리기! Hip circles!",
        "허리 가볍게! Easy circles!",
        "Waist circles, go!",
        "Light hip circles, begin!",
        count_type="8count_both", default_duration_sec=12.0,
        body_group="waist",
    ),
    _mv(
        "jr_ankle_hop", "sec1_warmup", ["jump_rope"],
        "제자리 가벼운 발목 바운스", "Light Ankle Bounces",
        "발뒤꿈치를 살짝 들고 발 앞꿈치 탄력으로 가볍게 통통 제자리 바운스! 시작!",
        "발끝으로 가볍게 통통 뛰기! Heels slightly up. Bounce lightly on your toes.",
        "뒤꿈치 살짝 들고 발 앞꿈치 탄력으로 통통 뛰어요! Lift your heels slightly and bounce lightly on your toes.",
        "제자리 발목 바운스! Keep your knees soft and bounce lightly up and down on your toes.",
        "Lift your heels slightly off the floor and bounce lightly up and down on the balls of your feet. Ready, go!",
        "Heels up slightly—light bouncy hops on the balls of your feet! Go!",
        "발목 바운스, 시작!",
        "통통 뛰기! Bounce!",
        "가볍게 뛰기! Light bounce!",
        "발목 바운스! Bounce on toes!",
        "Light bounces, go!",
        "Ankle bounces, begin!",
        count_type="8count_x2", default_duration_sec=10.0,
        body_group="jr_bounce",
    ),

    # =========================================================================
    # 3. 집중 스트레칭 - 음악줄넘기용 (종아리·아킬레스·발목·하체 집중 10동작)
    # =========================================================================
    _mv(
        "jr_calf_achilles_l", "sec3_stretching", ["jump_rope"],
        "왼쪽 종아리·아킬레스건 깊게 늘리기", "Left Calf & Achilles Stretch",
        "오른발 앞으로 딛고 뒷발 왼쪽 뒤꿈치를 바닥에 꾹 눌러 종아리와 아킬레스건을 늘립니다!",
        "오른발 앞으로, 왼쪽 뒤꿈치 바닥 꾹 누르기! Step your right foot forward. Press your left heel flat on the floor.",
        "오른발 앞으로 딛고 뒷발 왼쪽 뒤꿈치를 바닥에 꾹 눌러요! Step right foot forward and press your back left heel down flat.",
        "왼쪽 종아리 스트레칭! Bend your front right knee and press your back left heel flat into the floor.",
        "Step your right foot forward with knee bent, keep your back left leg straight, press your left heel flat down, and hold.",
        "Right foot forward, knee bent—press your back left heel flat on the floor and hold the stretch!",
        "왼쪽 종아리 늘리기!",
        "왼쪽 종아리! Left calf!",
        "왼발 뒤꿈치! Left heel down!",
        "왼쪽 종아리! Left calf stretch!",
        "Left calf stretch, hold!",
        "Left calf stretch, hold!",
        count_type="hold_15s", default_duration_sec=19.0,
        body_group="jr_calf",
    ),
    _mv(
        "jr_calf_achilles_r", "sec3_stretching", ["jump_rope"],
        "오른쪽 종아리·아킬레스건 깊게 늘리기", "Right Calf & Achilles Stretch",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        count_type="hold_15s", default_duration_sec=19.0,
        body_group="jr_calf",
        is_other_side=True,
    ),
    _mv(
        "jr_quad_l", "sec3_stretching", ["jump_rope"],
        "왼쪽 허벅지 앞쪽·발등 스트레칭", "Left Quad & Top-Foot Stretch",
        "한 손으로 균형 잡거나 허리 대고, 왼발 발등을 뒤로 잡아 엉덩이 쪽으로 당겨 늘립니다!",
        "왼발 발등 뒤로 잡고 당기기! Stand tall. Grab your left foot behind you and pull.",
        "균형 잡고 왼발 발등을 뒤로 잡아 엉덩이 쪽으로 당겨요! Stand tall, grab your left foot behind you and pull gently.",
        "왼쪽 허벅지 앞쪽 스트레칭! Keep your knees close together, pull your left foot toward your back and hold.",
        "Stand tall and balance, grab your left foot behind you, keep your knees close together, and hold.",
        "Stand tall, grab your left foot behind you, pull gently with knees together—hold!",
        "왼쪽 앞허벅지 늘리기!",
        "왼다리 당기기! Left foot!",
        "왼발 잡기! Pull left foot!",
        "왼쪽 허벅지! Left thigh stretch!",
        "Left thigh stretch, hold!",
        "Left leg stretch, hold!",
        count_type="hold_10s", default_duration_sec=14.0,
        body_group="jr_quad",
    ),
    _mv(
        "jr_quad_r", "sec3_stretching", ["jump_rope"],
        "오른쪽 허벅지 앞쪽·발등 스트레칭", "Right Quad & Top-Foot Stretch",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        "The other side!",
        count_type="hold_10s", default_duration_sec=14.0,
        body_group="jr_quad",
        is_other_side=True,
    ),
    _mv(
        "jr_sit_ankle_roll", "sec3_stretching", ["jump_rope"],
        "앉아서 발목·발등·발가락 집중 풀기", "Seated Ankle & Toe Mobility",
        "자리에 앉아 발목을 천천히 크게 돌리고 발끝을 앞뒤로 쭉 펴며 발 피로를 풉니다! 시작!",
        "앉아서 발목 돌리고 발끝 쭉 펴기! Sit down, roll your ankles and point your toes.",
        "자리에 앉아 발목을 크게 돌리고 발끝을 앞뒤로 쭉 펴요! Sit down, roll both ankles wide, then point and pull your toes.",
        "앉아서 발목·발등 풀기! Sit with legs straight, roll both ankles in big circles and stretch your toes forward and back.",
        "Sit down on the mat, put both legs straight out, roll your ankles wide, and point and pull your toes. Ready, go!",
        "Sit with legs straight out—roll both ankles wide, then point and pull your toes back! Go!",
        "발목 발등 풀기, 시작!",
        "발목 풀기! Roll ankles!",
        "발끝 펴기! Point toes!",
        "발목 발등 풀기! Ankle stretch!",
        "Ankle and toe stretch, go!",
        "Roll ankles and point toes, begin!",
        count_type="8count_both", default_duration_sec=12.0,
        body_group="jr_ankle_sit",
    ),
    _mv(
        "jr_hamstring_reach", "sec3_stretching", ["jump_rope"],
        "다리 펴고 햄스트링·종아리 깊게 숙이기", "Deep Calf & Leg-Back Fold",
        "두 다리를 앞으로 쭉 펴고 발끝을 몸 쪽으로 당긴 채 상체를 숙여 뒤쪽 근육을 깊게 늘립니다!",
        "발끝 몸 쪽으로 당기고 앞으로 숙이기! Legs straight. Pull your toes back and reach forward.",
        "두 다리 펴고 발끝을 당긴 채 상체를 앞으로 깊게 숙여요! Legs straight, pull your toes back toward you and reach forward.",
        "다리 뒤쪽 깊게 숙이기! Keep legs straight, pull both toes back toward you, reach forward and hold.",
        "Put both legs straight out, pull your toes back toward your body, reach forward cleanly, and hold.",
        "Legs straight, pull your toes back hard toward your shins—reach forward and hold deep!",
        "종아리·다리 뒤 숙이기!",
        "숙이기! Pull toes!",
        "발끝 당겨 숙이기! Reach toes!",
        "뒤쪽 늘리기! Leg stretch!",
        "Pull toes back and hold!",
        "Deep calf and leg fold, hold!",
        count_type="hold_15s", default_duration_sec=19.0,
        body_group="jr_hamstring",
    ),
    _mv(
        "jr_butterfly_hip", "sec3_stretching", ["jump_rope"],
        "나비자세 고관절·내전근 이완", "Butterfly Hip Stretch",
        "양 발바닥을 맞대고 무릎을 바닥으로 지긋이 내리며 고관절과 허벅지 안쪽을 이완합니다!",
        "발바닥 맞대고 무릎 바닥으로 내리기! Feet together. Press your knees down and hold.",
        "양 발바닥을 맞대고 무릎을 바닥으로 지긋이 내려요! Put the bottoms of your feet together and let both knees drop low.",
        "나비자세 고관절 이완! Hold your feet together, sit tall, and gently push both knees down.",
        "Put the bottoms of your feet together in butterfly pose, sit tall, and press your knees gently down while breathing slowly. Hold!",
        "Butterfly pose—sit tall, press both knees down gently toward the mat, and breathe steady! Hold!",
        "나비자세 유지!",
        "나비자세! Butterfly!",
        "고관절 풀기! Knees down!",
        "나비자세 이완! Butterfly hold!",
        "Butterfly stretch, hold!",
        "Butterfly hip hold!",
        count_type="hold_15s", default_duration_sec=19.0,
        body_group="stretch_butterfly",
    ),
    _mv(
        "jr_straddle_stretch", "sec3_stretching", ["jump_rope"],
        "다리 벌려 좌·우·중앙 깊게 숙이기", "Straddle Left-Right-Center",
        "다리를 넓게 벌리고 왼쪽, 오른쪽, 중앙 순서로 깊게 숙여 하체 전체를 시원하게 늘립니다! 시작!",
        "다리 벌려 왼쪽 오른쪽 가운데 숙이기! Spread your legs wide. Reach left, right, and middle.",
        "다리를 넓게 벌려 왼쪽, 오른쪽, 중앙 순으로 깊게 숙여요! Open legs wide and reach smoothly left, right, and middle.",
        "다리 벌려 좌·우·중앙 숙이기! Spread your legs wide, keep knees straight, reach left, right, and middle.",
        "Spread both legs wide with knees straight! Reach smoothly to your left foot, right foot, and down the middle. Ready, go!",
        "Legs wide, knees straight—reach left foot, right foot, and down the center cleanly! Ready, go!",
        "다리 벌려 숙이기, 시작!",
        "좌우 숙이기! Left, right!",
        "다리 벌리기! Reach wide!",
        "좌우 중앙 숙이기! Left, right, center!",
        "Reach left, right, center, go!",
        "Straddle stretch, begin!",
        count_type="8count_x4", default_duration_sec=18.0,
        body_group="stretch_straddle",
    ),
    _mv(
        "jr_arm_forearm", "sec3_stretching", ["jump_rope"],
        "어깨·팔뚝·손목 이완 스트레칭", "Shoulder & Arm Stretch",
        "한 팔을 가슴 앞으로 가로질러 당기고, 손목을 꺾어 팔뚝과 손목 피로를 풀어줍니다!",
        "팔 가로질러 당기고 손목 풀기! Pull one arm across your chest, then stretch your wrist.",
        "한 팔을 가슴 앞으로 당기고 손목도 시원하게 풀어요! Pull one arm across your chest and stretch your wrist gently.",
        "어깨·팔뚝·손목 스트레칭! Pull one straight arm across your chest, then stretch your wrist and arm.",
        "Pull one straight arm gently across your chest to stretch your shoulder, then pull your fingers back to stretch your wrist. Hold!",
        "Cross one arm across your chest and stretch the shoulder, then extend and stretch your wrist! Hold!",
        "어깨·손목 이완!",
        "팔 늘리기! Arm stretch!",
        "어깨 풀기! Cross arm!",
        "팔·손목 스트레칭! Arm stretch!",
        "Arm and wrist stretch, hold!",
        "Shoulder and wrist hold!",
        count_type="hold_10s", default_duration_sec=14.0,
        body_group="jr_arm",
    ),
    _mv(
        "jr_breathing_cool", "sec3_stretching", ["jump_rope"],
        "심호흡 및 줄넘기 준비 정렬", "Deep Breathing & Ready",
        "두 팔 크게 들어 숨 깊게 들이마시고... 천천히 내쉬면서 호흡을 정리합니다!",
        "두 팔 들어 숨 들이마시고 내쉬기! Arms up, breathe in. Arms down, breathe out.",
        "두 팔을 크게 들어 숨 깊게 마시고 천천히 내쉬어요! Raise both arms high, breathe in deep, then breathe out slow.",
        "심호흡 정리! Lift both arms wide as you breathe in through your nose, and breathe out slowly.",
        "Stand tall! Raise both arms high over your head as you breathe in deep, and lower gently as you breathe out.",
        "Stand tall—big arms up, deep breath in, and let it all out nice and slow!",
        "심호흡 마무리!",
        "심호흡! Breathe in, out!",
        "숨고르기! Deep breath!",
        "심호흡 정리! Deep breathing!",
        "Deep breathing reset!",
        "Deep breathing, relax!",
        count_type="breathing", default_duration_sec=13.0,
        body_group="jr_breathing",
    ),
]


START_CUES: Dict[str, List[str]] = {
    "kr": [
        "전체 차렷! 부상 없이 다치지 않도록 지금부터 준비운동과 스트레칭을 시작하겠습니다.",
        "자, 모두 제자리에 바르게 정렬합니다. 온몸의 관절과 근육을 부드럽게 깨워주겠습니다. 시작!",
        "오늘도 즐겁고 힘차게! 몸풀기부터 구령에 맞춰 정확하게 따라해 주세요.",
    ],
    "en_1": [
        "모두 바르게 서세요! 다치지 않게 몸풀기 시작합니다! Stand tall. Let's warm up.",
        "자, 신나게 몸풀기 시작할게요! Warm up time. Ready, go!",
    ],
    "en_2": [
        "모두 제자리에 바르게 서 주세요. 지금부터 몸풀기를 시작합니다! Stand tall. Let's warm up safely. Ready, go!",
        "부상 없이 즐겁게 몸을 풀어봅시다! Let's stretch together. Ready, go!",
    ],
    "en_3": [
        "모두 정렬! 다치지 않게 몸을 부드럽게 풀어줍니다! Let's warm up our bodies together. Ready, go!",
        "큰 소리로 구령 붙이며 준비운동 시작합니다! Loud voices and follow me. Ready, go!",
    ],
    "en_only_1": [
        "Stand tall. Warm up time! Ready, go!",
        "Line up! Let's warm up. Go!",
    ],
    "en_only_2": [
        "Everyone, stand tall! Let's warm up together. Ready, go!",
        "Line up straight! Time to warm up safely. Ready, go!",
    ],
    "en_4": [
        "Attention everyone! Let's warm up our bodies safely and get ready. Ready, go!",
        "Line up tall! Time to stretch and warm up our muscles. Follow my count!",
    ],
    "en_5": [
        "Attention everyone! Let's warm up our bodies cleanly and follow my count. Ready, go!",
        "Stand tall! Time to warm up and stretch together. Follow my count!",
    ],
    "en_6": [
        "Class, fall in! Let's warm up our joints and muscles safely—follow my count. Begin!",
        "Attention team! Good posture, steady breathing, and full warm-up—let's go!",
    ],
}

END_CUES: Dict[str, List[str]] = {
    "kr": [
        "수고하셨습니다! 호흡 가다듬고 물 한 잔 마신 뒤 다음 훈련을 대기하세요.",
        "몸풀기 완료! 바른 자세로 정렬해서 본 수련을 준비합니다.",
    ],
    "en_1": [
        "모두 아주 잘했습니다! 물 한 잔 마시고 대기하세요! Good job. Get some water.",
        "몸풀기 끝! 바르게 앉아 대기합니다! Very good.",
    ],
    "en_2": [
        "수고했습니다! 물 마시고 바르게 대기하세요! Good job everyone. Grab some water.",
        "몸풀기 완료! 이제 본 수련 준비하세요! Well done.",
    ],
    "en_3": [
        "수고하셨습니다! 호흡 가다듬고 다음 훈련을 준비하세요! Awesome job. Get ready.",
        "몸풀기 완료! 바른 자세로 정리하고 대기합니다! Great work everyone.",
    ],
    "en_only_1": [
        "Good job! Get some water!",
        "All done! Very good!",
    ],
    "en_only_2": [
        "Good job everyone! Get some water and get ready!",
        "Warm-up done! Stand tall and get ready!",
    ],
    "en_4": [
        "Awesome job everyone! Catch your breath, get some water, and get ready for class!",
        "Warm-up is done! Line up tall and get ready for the main training!",
    ],
    "en_5": [
        "Great job everyone! Catch your breath, grab some water, and get ready for main training!",
        "Warm-up complete! Line up tall and get ready for class!",
    ],
    "en_6": [
        "Great work everyone! Grab a quick drink of water and get ready for main training!",
        "Warm-up complete! Stay sharp and line up tall for the main session!",
    ],
}


def get_default_start_cue(sport_type: str, lang: str) -> str:
    lg = normalize_lang_code(lang)
    if sport_type == "jump_rope":
        jr_defaults = {
            "kr": "줄넘기 전 손목과 발목, 종아리를 다치지 않게 충분히 풀어주겠습니다! 음악줄넘기 준비운동 시작!",
            "en_1": "줄넘기 전 손목 발목 풀기 시작합니다! Jump rope warm up. Ready, go!",
            "en_2": "줄넘기 전에 손목, 발목, 종아리를 풀어줍니다! Let's warm up your wrists, ankles, and calves. Ready, go!",
            "en_3": "음악줄넘기 준비운동 시작! 손목, 발목, 다리를 충분히 풀어줍니다! Let's warm up for jump rope!",
            "en_only_1": "Jump rope warm-up! Wrists and ankles! Ready, go!",
            "en_only_2": "Jump rope warm-up! Warm up your wrists and ankles. Ready, go!",
            "en_4": "Jump rope warm-up starts now! Let's warm up our wrists, ankles, and calves. Ready, go!",
            "en_5": "Jump rope warm-up starts now! Loosen your wrists, ankles, and calves together. Ready, go!",
            "en_6": "Music jump rope warm-up starts now! Shake loose your wrists, ankles, and calves—ready, go!",
        }
        return jr_defaults.get(lg, jr_defaults["kr"])
    return START_CUES.get(lg, START_CUES["kr"])[0]


_DUP_3X1_IDS = {"hk_jumping_jack_3x1", "hk_squat_jump_3x1", "hk_burpee_3x1"}

ROUTINE_PRESETS: Dict[str, Dict[str, Any]] = {
    # ── 합기도용 프리셋 ──
    "hk_standard": {
        "sport": "hapkido",
        "name_kr": "🥋 [기본 표준] 1.몸풀기 + 2.기초체력 + 3.스트레칭 (전체)",
        "description_kr": "대표 기본 코스: 기본몸풀기 14동작 + 스탠딩기초체력 9동작(중복제외) + 기본스트레칭 17동작",
        "sections": ["sec1_warmup", "sec2_conditioning", "sec3_stretching"],
        "movement_ids": [
            m["id"] for m in MASTER_MOVEMENTS
            if "hapkido" in m["sports"]
            and m["section"] in ("sec1_warmup", "sec2_conditioning", "sec3_stretching")
            and m["id"] not in _DUP_3X1_IDS
        ],
        "default_tempo_bpm": 85,
    },
    "hk_full_opening": {
        "sport": "hapkido",
        "name_kr": "🫡 [정규 전체] 0.수련시작·경례 + 1~3 전 과정",
        "description_kr": "수련시작·복습·정렬·국기경례·묵념부터 몸풀기·기초체력·스트레칭까지 풀코스",
        "sections": ["sec0_opening", "sec1_warmup", "sec2_conditioning", "sec3_stretching"],
        "movement_ids": [
            m["id"] for m in MASTER_MOVEMENTS
            if "hapkido" in m["sports"] and m["id"] not in _DUP_3X1_IDS
        ],
        "default_tempo_bpm": 85,
    },
    "hk_warmup_cond": {
        "sport": "hapkido",
        "name_kr": "💥 [체력 집중] 1.기본 몸풀기 + 2.스탠딩 기초체력",
        "description_kr": "관절 몸풀기 후 점핑잭·버피·점프·런지까지 바로 이어지는 활기찬 코스",
        "sections": ["sec1_warmup", "sec2_conditioning"],
        "movement_ids": [
            m["id"] for m in MASTER_MOVEMENTS
            if "hapkido" in m["sports"]
            and m["section"] in ("sec1_warmup", "sec2_conditioning")
            and m["id"] not in _DUP_3X1_IDS
        ],
        "default_tempo_bpm": 95,
    },
    "hk_warmup_stretch": {
        "sport": "hapkido",
        "name_kr": "🧘 [유연성 집중] 1.기본 몸풀기 + 3.기본 스트레칭",
        "description_kr": "기초체력 없이 관절 풀기와 앉아서/누워서 스트레칭만 집중 진행",
        "sections": ["sec1_warmup", "sec3_stretching"],
        "movement_ids": [
            m["id"] for m in MASTER_MOVEMENTS
            if "hapkido" in m["sports"] and m["section"] in ("sec1_warmup", "sec3_stretching")
        ],
        "default_tempo_bpm": 78,
    },
    "hk_quick": {
        "sport": "hapkido",
        "name_kr": "⚡ [쾌속 몸풀기] 1.기본 몸풀기 14동작만",
        "description_kr": "수업 시간이 짧을 때 목·무릎·골반·허리·등배·어깨 관절체조만 빠르게 실행",
        "sections": ["sec1_warmup"],
        "movement_ids": [
            m["id"] for m in MASTER_MOVEMENTS
            if "hapkido" in m["sports"] and m["section"] == "sec1_warmup"
        ],
        "default_tempo_bpm": 90,
    },

    # ── 음악줄넘기용 프리셋 (간단 몸풀기 + 집중 스트레칭, 기초체력 기본 제외) ──
    "jr_standard": {
        "sport": "jump_rope",
        "name_kr": "🪢 [줄넘기 표준] 1.간단 몸풀기 + 3.종아리·하체 집중 스트레칭",
        "description_kr": "기초체력 없이 손목·발목·무릎 간단 몸풀기 후 종아리·아킬레스·하체 집중 스트레칭",
        "sections": ["sec1_warmup", "sec3_stretching"],
        "movement_ids": [
            m["id"] for m in MASTER_MOVEMENTS
            if "jump_rope" in m["sports"] and m["section"] in ("sec1_warmup", "sec3_stretching")
        ],
        "default_tempo_bpm": 88,
    },
    "jr_with_opening": {
        "sport": "jump_rope",
        "name_kr": "🫡 [정규 줄넘기] 0.수련시작·경례 + 간단 몸풀기 + 집중 스트레칭",
        "description_kr": "정렬·경례부터 손목·발목 몸풀기, 종아리·하체 집중 스트레칭까지 풀코스",
        "sections": ["sec0_opening", "sec1_warmup", "sec3_stretching"],
        "movement_ids": [
            m["id"] for m in MASTER_MOVEMENTS
            if "jump_rope" in m["sports"] and m["section"] in ("sec0_opening", "sec1_warmup", "sec3_stretching")
        ],
        "default_tempo_bpm": 88,
    },
    "jr_quick_warmup": {
        "sport": "jump_rope",
        "name_kr": "⚡ [3분 쾌속 준비] 손목·발목·무릎·바운스 + 종아리",
        "description_kr": "본 음악줄넘기 직전에 3분 내외로 관절과 종아리만 빠르게 풀어주는 코스",
        "sections": ["sec1_warmup", "sec3_stretching"],
        "movement_ids": [
            "jr_wrist_ankle", "jr_shoulder_wrist", "jr_knee_bounce",
            "jr_ankle_hop", "jr_calf_achilles_l", "jr_calf_achilles_r",
        ],
        "default_tempo_bpm": 92,
    },
    "jr_stretch_focus": {
        "sport": "jump_rope",
        "name_kr": "🦵 [하체 집중 풀기/쿨다운] 종아리·발목·햄스트링·팔 스트레칭만",
        "description_kr": "줄넘기 전후 종아리·아킬레스·발목·허벅지 피로를 집중적으로 풀어주는 스트레칭 코스",
        "sections": ["sec3_stretching"],
        "movement_ids": [
            m["id"] for m in MASTER_MOVEMENTS
            if "jump_rope" in m["sports"] and m["section"] == "sec3_stretching"
        ],
        "default_tempo_bpm": 72,
    },
}
# 하위 호환성 별칭
ROUTINE_PRESETS["standard_full"] = ROUTINE_PRESETS["hk_standard"]


class WarmupEngine:
    """
    준비운동·스트레칭 오디오 시퀀서 엔진 (합기도·음악줄넘기 + 6단계 언어 난이도 지원)
    """

    @classmethod
    def get_movement_dict(cls) -> Dict[str, Dict[str, Any]]:
        return {m["id"]: m for m in MASTER_MOVEMENTS}

    @classmethod
    def get_section_movements(
        cls,
        sport_type: str = "hapkido",
        enabled_sections: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """종목과 체크된 섹션 목록에 맞는 동작 리스트를 섹션 순서대로 반환."""
        if enabled_sections is None:
            enabled_sections = (
                ["sec1_warmup", "sec3_stretching"]
                if sport_type == "jump_rope"
                else ["sec1_warmup", "sec2_conditioning", "sec3_stretching"]
            )
        sec_order = ["sec0_opening", "sec1_warmup", "sec2_conditioning", "sec3_stretching"]
        result: List[Dict[str, Any]] = []
        for sec in sec_order:
            if sec not in enabled_sections:
                continue
            for m in MASTER_MOVEMENTS:
                if m["section"] != sec:
                    continue
                # 음악줄넘기에서 2번 기초체력을 명시 체크한 경우 합기도 기초체력 동작을 함께 허용
                if sport_type in m["sports"] or (sport_type == "jump_rope" and sec == "sec2_conditioning"):
                    result.append(copy.deepcopy(m))
        return result

    _BILINGUAL_EN_RE = re.compile(
        r"((?:\d+-)?[A-Za-z][A-Za-z0-9'\-\.,!\?\s]*[A-Za-z!\?]|[A-Za-z]{2,})"
    )

    _RHYTHMIC_COUNT_TYPES = {
        "8count_x2", "8count_both", "8count_x1",
        "8count_x2_06", "8count_x2_07", "8count_x2_08", "8count_x2_09", "8count_x2_10",
        "8count_x2_fast", "8count_x2_normal", "8count_x2_slow",
        "8count_x4", "forward_back_8count", "cadence_10reps", "reps_10",
        "reps_3x1",
        "reps_3x1_04", "reps_3x1_05", "reps_3x1_06", "reps_3x1_07", "reps_3x1_08", "reps_3x1_10",
        "reps_3x1_fast", "reps_3x1_slow",
        "single_rep_10", "alternate_20reps",
    }

    @classmethod
    def reorder_bilingual_text(cls, text: str, lang_order: str = "en_first") -> str:
        """한·영 혼합 문장에서 영어 지시를 먼저, 한국어 지시를 나중에 나오도록 재배치."""
        raw = (text or "").strip()
        if not raw or lang_order != "en_first":
            return raw
        has_kr = bool(re.search(r"[\uAC00-\uD7A3]", raw))
        has_en = bool(re.search(r"[A-Za-z]{2,}", raw))
        if not (has_kr and has_en):
            return raw

        parts = cls._BILINGUAL_EN_RE.split(raw)
        kr_chunks: List[str] = []
        en_chunks: List[str] = []
        for part in parts:
            p = part.strip()
            if not p or not re.search(r"[A-Za-z0-9\uAC00-\uD7A3]", p):
                continue
            if re.search(r"[A-Za-z]{2,}", p) and not re.search(r"[\uAC00-\uD7A3]", p):
                en_chunks.append(p)
            else:
                kr_chunks.append(p)
        if en_chunks and kr_chunks:
            return f"{' '.join(en_chunks)} {' '.join(kr_chunks)}"
        return raw

    @staticmethod
    def _strip_trailing_start_cue(text: str) -> str:
        """뒤에 별도 'Let's go!' / '준비, 시작!' 신호가 이어질 때 중복되는 끝 시작어만 깔끔히 제거."""
        s = (text or "").strip()
        if not s:
            return s
        # 반복 적용으로 "준비, 시작! Ready, go!" 둘 다 깔끔히 제거
        pattern = re.compile(
            r"(?:[\s,]+|\s+)(?:준비[\s,]*시작!?|시작!?|Ready,?\s*go!?|Let's\s+go!?|Go!?|Begin!?)\s*$",
            flags=re.IGNORECASE,
        )
        cur = s
        for _ in range(2):
            nxt = pattern.sub("", cur).strip()
            if not nxt or nxt == cur:
                break
            cur = nxt
        cur = cur.rstrip(" ,")
        if cur and cur[-1] not in ".!?":
            cur += "!"
        return cur or s

    @classmethod
    def get_movement_text(
        cls,
        mov: Dict[str, Any],
        lang: str,
        mode: str = "detailed",
        lang_order: str = "en_first",
    ) -> Tuple[str, str]:
        """언어 코드(kr, en_1~en_3, en_only_1~2, en_4~6) 및 언어 순서에 따라 동작 명칭과 사범 멘트를 추출."""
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
            raw_direct = (mov.get(f"{key_prefix}_{lg}") or "").strip()
            raw_master = (master_mov.get(f"{key_prefix}_{lg}") or "").strip()
            cue = (
                raw_direct
                or raw_master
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
                or mov.get("instruction_mix" if lg == "en_1" else "")
                or mov.get("instruction_dual" if lg in ("en_2", "en_3") else "")
                or mov.get("instruction_en" if lg.startswith("en_") else "")
                or mov.get("desc_en" if lg in ENGLISH_ONLY_LANGS else "")
                or mov.get("desc_kr")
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
            if re.search(r"\.{2,}|…", cue_str):
                segs = [p.strip() for p in re.split(r"\s*(?:\.{2,}|…)\s*", cue_str) if p.strip()]
                cue_str = " ... ".join(cls.reorder_bilingual_text(seg, "en_first") for seg in segs)
            else:
                cue_str = cls.reorder_bilingual_text(cue_str, "en_first")

        return str(name).strip(), cue_str

    @classmethod
    def get_conditioning_recovery_cue(
        cls,
        mov: Dict[str, Any],
        lang: str,
        mode: str = "detailed",
        lang_order: str = "en_first",
    ) -> str:
        """기초체력 동작 완료 후 호흡·다리털기 유도 멘트를 난이도 및 지시어 순서에 맞게 반환."""
        lg = normalize_lang_code(lang)
        override = (mov.get(f"recovery_cue_{lg}") or mov.get("recovery_cue") or "").strip()
        if override:
            cue_str = override
        else:
            tier_table = CONDITIONING_RECOVERY_CUES["quick" if mode == "quick" else "detailed"]
            mov_id = mov.get("id", "")
            body_group = mov.get("body_group", "")
            cue_map = tier_table.get(mov_id) or tier_table.get(body_group) or tier_table["default"]
            cue_str = (cue_map.get(lg) or cue_map.get("en_3") or cue_map.get("kr") or "").strip()

        if lg in ("en_1", "en_2", "en_3") and lang_order == "en_first" and cue_str:
            cue_str = cls.reorder_bilingual_text(cue_str, "en_first")
        return cue_str

    @classmethod
    def set_movement_text(
        cls,
        mov: Dict[str, Any],
        lang: str,
        mode: str,
        new_name: Optional[str] = None,
        new_cue: Optional[str] = None,
    ) -> None:
        """표에서 수정한 이름/멘트를 현재 언어/진행모드 키에 안전하게 반영."""
        lg = normalize_lang_code(lang)
        if new_name is not None:
            clean_name = new_name.strip()
            if clean_name:
                if lg in ENGLISH_ONLY_LANGS:
                    mov["name_en"] = clean_name
                else:
                    # "한글명 (영문명)" 형태면 한글명과 영문명 모두 분리 저장
                    m_pair = re.match(r"^(.*?)\s*\(([^)]+)\)\s*$", clean_name)
                    if m_pair:
                        base_kr = m_pair.group(1).strip()
                        base_en = m_pair.group(2).strip()
                        if base_kr:
                            mov["name_kr"] = base_kr
                        if base_en:
                            mov["name_en"] = base_en
                    else:
                        mov["name_kr"] = clean_name
        if new_cue is not None:
            clean_cue = new_cue.strip()
            key_prefix = "instruction" if mode == "detailed" else "short_cue"
            mov[f"{key_prefix}_{lg}"] = clean_cue

    @classmethod
    def build_timeline_events(cls, params: Dict[str, Any]) -> Dict[str, Any]:
        """초기 이벤트 시퀀스 및 메타데이터(section, movement_id, min_step_sec, wait_after_sec) 생성."""
        lg = normalize_lang_code(params.get("language", "kr"))
        mode = params.get("coaching_mode", "detailed")
        lang_order = params.get("lang_order", "en_first")
        bpm = int(params.get("tempo_bpm", 85) or 85)
        beat_8count_sec = max(0.4, min(1.2, float(params.get("beat_8count_sec", 0.7) or 0.7)))
        beat_3x1_sec = max(0.5, min(1.3, float(params.get("beat_3x1_sec", 0.6) or 0.6)))
        try:
            default_reps = max(1, min(50, int(params.get("default_reps_count", DEFAULT_REPS_COUNT) or DEFAULT_REPS_COUNT)))
        except (TypeError, ValueError):
            default_reps = DEFAULT_REPS_COUNT
        global_fourth_mode = str(params.get("fourth_beat_mode", "with_bot") or "with_bot").strip()
        if global_fourth_mode not in FOURTH_BEAT_MODES:
            global_fourth_mode = "with_bot"
        signal_type = params.get("signal_type", "next_voice")
        trans_gap = float(params.get("transition_gap_sec", 0.8))
        sport_type = params.get("sport_type", "hapkido")
        include_start_end = bool(params.get("include_start_end", True))
        cond_recovery_mode = params.get("conditioning_recovery_mode", "guide")
        if cond_recovery_mode not in CONDITIONING_RECOVERY_MODES:
            cond_recovery_mode = "guide"

        beat_interval = 60.0 / max(45, min(140, bpm))
        events: List[Dict[str, Any]] = []
        curr_time = 1.0

        # 1. 시작 멘트
        if include_start_end:
            start_cue = params.get("start_cue", "").strip() or get_default_start_cue(sport_type, lg)
            if start_cue:
                start_dur = max(2.5, len(start_cue) * (0.12 if lg == "kr" else 0.08))
                events.append({
                    "time": round(curr_time, 2),
                    "type": "voice",
                    "text": start_cue,
                    "sound_file": "",
                    "track": 3,
                    "duration": round(start_dur, 2),
                    "section": "sec0_opening",
                    "movement_id": "__start__",
                    "movement_name": "시작 안내",
                })
                curr_time += start_dur + trans_gap

        # 2. 동작 시퀀스
        movement_list = params.get("movements", [])
        if not movement_list:
            routine_key = params.get("routine_key", "hk_standard")
            p_data = ROUTINE_PRESETS.get(routine_key, ROUTINE_PRESETS["hk_standard"])
            m_dict = cls.get_movement_dict()
            movement_list = [copy.deepcopy(m_dict[mid]) for mid in p_data["movement_ids"] if mid in m_dict]

        prev_body_group: Optional[str] = None

        for m_idx, mov in enumerate(movement_list):
            if not mov.get("enabled", True):
                continue

            mov_id = mov.get("id", f"custom_{m_idx}")
            mov_sec = mov.get("section", "sec1_warmup")
            curr_group = mov.get("body_group") or mov_sec
            count_type = mov.get("count_type", "8count_x2")
            has_rhythmic_count = count_type in cls._RHYTHMIC_COUNT_TYPES
            mov_name, coach_text = cls.get_movement_text(mov, lg, mode, lang_order=lang_order)
            if has_rhythmic_count and coach_text:
                stripped = cls._strip_trailing_start_cue(coach_text)
                if stripped:
                    coach_text = stripped
            wait_sec = float(mov.get("wait_after_sec", 0.0) or 0.0)

            # (1) 전환 신호 (대분류 변경 시 'Next!' 음성 또는 기존 효과음)
            if mov_sec != "sec0_opening" and signal_type != "none":
                if signal_type == "next_voice":
                    if prev_body_group is not None and curr_group != prev_body_group:
                        events.append({
                            "time": round(curr_time, 2),
                            "type": "next_voice",
                            "text": "Next!",
                            "force_en": True,
                            "count_speed": "normal",
                            "sound_file": "",
                            "track": 2,
                            "duration": 0.55,
                            "section": mov_sec,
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
                        "type": "bell" if signal_type == "bell" else signal_type,
                        "text": f"[{mov_name}]",
                        "sound_file": sig_file,
                        "track": 2,
                        "duration": 0.7,
                        "section": mov_sec,
                        "movement_id": mov_id,
                        "movement_name": mov_name,
                    })
                    curr_time += 0.7

            if mov_sec != "sec0_opening":
                prev_body_group = curr_group

            # (2) 사범 지도/안내 멘트
            if coach_text:
                pause_parts = (
                    [p.strip() for p in re.split(r"\s*(?:\.{2,}|…)\s*", coach_text) if p.strip()]
                    if count_type == "cue_only" and re.search(r"\.{2,}|…", coach_text)
                    else []
                )
                if len(pause_parts) >= 2:
                    mid_wait = wait_sec if wait_sec > 0 else 3.0
                    for p_idx, part_txt in enumerate(pause_parts):
                        part_dur = max(0.7, len(part_txt) * (0.11 if lg == "kr" else 0.075))
                        part_wait = mid_wait if p_idx < len(pause_parts) - 1 else 0.5
                        ev_part: Dict[str, Any] = {
                            "time": round(curr_time, 2),
                            "type": "voice",
                            "text": part_txt,
                            "sound_file": "",
                            "track": 3,
                            "duration": round(part_dur, 2),
                            "section": mov_sec,
                            "movement_id": mov_id,
                            "movement_name": mov_name,
                            "wait_after_sec": part_wait,
                        }
                        if mov.get("is_other_side") and not re.search(r"[\uAC00-\uD7A3]", part_txt):
                            ev_part["force_en"] = True
                        events.append(ev_part)
                        curr_time += part_dur + part_wait
                else:
                    is_other_rhythmic = bool(mov.get("is_other_side")) and has_rhythmic_count
                    coach_dur = max(1.0 if is_other_rhythmic else 1.8, len(coach_text) * (0.11 if lg == "kr" else 0.075))
                    ev_coach: Dict[str, Any] = {
                        "time": round(curr_time, 2),
                        "type": "voice",
                        "text": coach_text,
                        "sound_file": "",
                        "track": 3,
                        "duration": round(coach_dur, 2),
                        "section": mov_sec,
                        "movement_id": mov_id,
                        "movement_name": mov_name,
                    }
                    if mov.get("is_other_side") and not re.search(r"[\uAC00-\uD7A3]", coach_text):
                        ev_coach["force_en"] = True
                    if count_type == "cue_only" and wait_sec > 0:
                        ev_coach["wait_after_sec"] = wait_sec
                    elif is_other_rhythmic:
                        ev_coach["wait_after_sec"] = 0.30
                    elif has_rhythmic_count:
                        ev_coach["wait_after_sec"] = 0.28
                    events.append(ev_coach)
                    curr_time += coach_dur + (
                        wait_sec if (count_type == "cue_only" and wait_sec > 0)
                        else (0.30 if is_other_rhythmic else (0.28 if has_rhythmic_count else 0.4))
                    )

            # (3) 시작 신호('Let's go!' / '준비, 시작!') + 구령 생성 (반대쪽 전환은 생략하고 바로 구령)
            if count_type != "cue_only":
                if has_rhythmic_count and not mov.get("is_other_side"):
                    go_txt = "준비, 시작!" if lg == "kr" else "Let's go!"
                    go_dur = 0.85 if lg == "kr" else 0.65
                    events.append({
                        "time": round(curr_time, 2),
                        "type": "go_cue",
                        "text": go_txt,
                        "force_en": lg != "kr",
                        "sound_file": "",
                        "track": 3,
                        "duration": go_dur,
                        "section": mov_sec,
                        "movement_id": mov_id,
                        "movement_name": mov_name,
                    })
                    curr_time += go_dur + 0.30

                mov_fourth = str(mov.get("fourth_beat_mode") or "").strip()
                eff_fourth = mov_fourth if mov_fourth in FOURTH_BEAT_MODES else global_fourth_mode
                count_events, count_dur = cls._generate_count_events(
                    count_type=count_type,
                    lang=lg,
                    start_time=curr_time,
                    beat_interval=beat_interval,
                    section=mov_sec,
                    movement_id=mov_id,
                    movement_name=mov_name,
                    beat_8count_sec=beat_8count_sec,
                    beat_3x1_sec=beat_3x1_sec,
                    repeat_count=mov.get("repeat_count"),
                    default_reps=default_reps,
                    fourth_beat_mode=eff_fourth,
                )
                events.extend(count_events)
                curr_time += count_dur

                # (4) 기초체력(sec2_conditioning) 종료 직후 짧은 호흡·다리털기 또는 숨고르기 딜레이
                if mov_sec == "sec2_conditioning" and cond_recovery_mode != "none":
                    silent_tail = float(events[-1].get("silent_tail_sec", 0.0) or 0.0) if events else 0.0
                    if cond_recovery_mode == "guide":
                        if events:
                            events[-1]["wait_after_sec"] = max(
                                float(events[-1].get("wait_after_sec", 0.0) or 0.0), round(0.60 + silent_tail, 3)
                            )
                        curr_time += 0.45 + silent_tail
                        rec_text = cls.get_conditioning_recovery_cue(
                            mov, lg, mode, lang_order=lang_order
                        )
                        if rec_text:
                            post_pause = (
                                0.65 if mode == "quick"
                                else (0.75 if lg in ("en_1", "en_2", "en_3") else 0.85)
                            )
                            rec_dur = max(1.4, len(rec_text) * (0.09 if lg == "kr" else 0.065))
                            events.append({
                                "time": round(curr_time, 2),
                                "type": "voice",
                                "is_recovery": True,
                                "text": rec_text,
                                "timeline_label": f"[호흡·풀기] {rec_text}",
                                "sound_file": "",
                                "track": 4,
                                "duration": round(rec_dur, 2),
                                "section": mov_sec,
                                "movement_id": mov_id,
                                "movement_name": mov_name,
                                "wait_after_sec": post_pause,
                            })
                            curr_time += rec_dur + post_pause
                    elif cond_recovery_mode in ("delay_short", "delay_mid"):
                        delay_sec = 2.5 if cond_recovery_mode == "delay_short" else 4.0
                        if events:
                            events[-1]["wait_after_sec"] = max(
                                float(events[-1].get("wait_after_sec", 0.0) or 0.0), round(delay_sec + silent_tail, 3)
                            )
                        curr_time += delay_sec + silent_tail

            if not (events and events[-1].get("wait_after_sec", 0.0) > 0 and (count_type == "cue_only" or mov_sec == "sec2_conditioning")):
                curr_time += trans_gap

        # 3. 종료 멘트
        if include_start_end:
            end_cues_list = END_CUES.get(lg, END_CUES["kr"])
            end_cue = params.get("end_cue", "").strip() or end_cues_list[0]
            if end_cue:
                end_dur = max(2.5, len(end_cue) * (0.12 if lg == "kr" else 0.08))
                events.append({
                    "time": round(curr_time, 2),
                    "type": "voice",
                    "text": end_cue,
                    "sound_file": "",
                    "track": 3,
                    "duration": round(end_dur, 2),
                    "section": "sec3_stretching",
                    "movement_id": "__end__",
                    "movement_name": "마무리 안내",
                })
                curr_time += end_dur + 1.0

        return {
            "total_duration_sec": round(curr_time, 2),
            "events": events,
            "duck_segments": [],
            "tempo_bpm": bpm,
            "beat_8count_sec": beat_8count_sec,
            "beat_3x1_sec": beat_3x1_sec,
            "default_reps_count": default_reps,
            "fourth_beat_mode": global_fourth_mode,
            "language": lg,
            "coaching_mode": mode,
            "lang_order": lang_order,
            "conditioning_recovery_mode": cond_recovery_mode,
        }

    @classmethod
    def cascade_realign_events(
        cls,
        events: List[Dict[str, Any]],
        trans_gap_sec: float = 0.5,
    ) -> Tuple[List[Dict[str, Any]], List[Tuple[int, int]], float]:
        """
        실제 합성된 오디오의 물리적 길이를 바탕으로 앞선 음성이 100% 끝난 뒤 다음 음성이 나오도록 순차 재배치하되,
        BPM 박자(min_step_sec)와 정지 스트레칭 대기시간(wait_after_sec)을 정확히 반영한다.
        """
        realigned: List[Dict[str, Any]] = []
        duck_segments: List[Tuple[int, int]] = []
        curr_t = 1.0

        for ev in events:
            dur = max(0.22, float(ev.get("duration", 0.8) or 0.8))
            ev_type = ev.get("type", "voice")
            wait_after = float(ev.get("wait_after_sec", 0.0) or 0.0)
            min_step = float(ev.get("min_step_sec", 0.0) or 0.0)

            ev["time"] = round(curr_t, 2)
            realigned.append(ev)

            if ev_type in ("voice", "count", "next_voice", "go_cue"):
                silent_tail = float(ev.get("silent_tail_sec", 0.0) or 0.0)
                start_ms = int(curr_t * 1000)
                end_ms = int((curr_t + dur + silent_tail + 0.25) * 1000)
                duck_segments.append((start_ms, end_ms))

            if ev_type == "count":
                pad = 0.01 if ev.get("count_speed") == "ultra_fast" else 0.02
                step = max(dur + pad, min_step)
                if wait_after > 0:
                    step = max(step, dur + wait_after)
                curr_t += step
            elif ev_type == "go_cue":
                curr_t += dur + 0.30
            elif ev_type == "next_voice":
                curr_t += dur + 0.25
            elif ev_type in ("bell", "beep", "whistle"):
                curr_t += dur + 0.25
            else:
                if wait_after > 0:
                    curr_t += dur + wait_after
                else:
                    curr_t += max(dur + trans_gap_sec, min_step)

        total_dur = round(curr_t + 1.0, 2)
        return realigned, duck_segments, total_dur

    @classmethod
    def _generate_count_events(
        cls,
        count_type: str,
        lang: str,
        start_time: float,
        beat_interval: float,
        section: str = "sec1_warmup",
        movement_id: str = "",
        movement_name: str = "",
        beat_8count_sec: float = 0.7,
        beat_3x1_sec: float = 0.7,
        repeat_count: Optional[int] = None,
        default_reps: int = DEFAULT_REPS_COUNT,
        fourth_beat_mode: str = "with_bot",
    ) -> Tuple[List[Dict[str, Any]], float]:
        """언어 난이도, 사용자 선택 간격(0.4~1.0초) 및 반복 횟수/유지 시간에 맞춘 리듬 구령 이벤트 생성."""
        lg = normalize_lang_code(lang)
        ct = LEGACY_COUNT_TYPE_MAP.get(count_type, count_type)
        students_only = (fourth_beat_mode == "students_only")
        spec = get_repeat_count_spec(ct, default_reps=default_reps)
        if spec["customizable"]:
            try:
                rc_val = int(repeat_count) if repeat_count is not None else 0
            except (TypeError, ValueError):
                rc_val = 0
            eff_cnt = max(spec["min"], min(spec["max"], rc_val if rc_val > 0 else spec["default"]))
        else:
            eff_cnt = 0
        use_en_count = lg in ("en_2", "en_3") or lg in ENGLISH_ONLY_LANGS
        c_events: List[Dict[str, Any]] = []
        t = start_time

        def _speed_tag_for_step(step_sec: float) -> str:
            if step_sec <= 0.45:
                return "ultra_fast"
            if step_sec <= 0.62:
                return "fast"
            if step_sec <= 0.85:
                return "normal"
            return "slow"

        def _make_ev(
            ev_type: str,
            text: str,
            dur: float,
            min_step: float = 0.0,
            wait_after: float = 0.0,
            count_speed: str = "normal",
            force_en: bool = False,
        ) -> Dict[str, Any]:
            d: Dict[str, Any] = {
                "time": round(t, 2),
                "type": ev_type,
                "text": text,
                "sound_file": "",
                "track": 3,
                "duration": round(dur, 2),
                "section": section,
                "movement_id": movement_id,
                "movement_name": movement_name,
                "count_speed": count_speed,
            }
            if force_en:
                d["force_en"] = True
            if min_step > 0:
                d["min_step_sec"] = round(min_step, 3)
            if wait_after > 0:
                d["wait_after_sec"] = round(wait_after, 3)
            return d

        kr_8 = [
            ["하나!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
            ["둘!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
            ["셋!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
            ["넷!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"],
        ]
        en_8 = [
            ["One!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
            ["Two!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
            ["Three!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
            ["Four!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"],
        ]

        def _build_8count_sets(num_sets: int, use_en: bool) -> List[List[str]]:
            tail_en = ["Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!"]
            tail_kr = ["둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!"]
            rows: List[List[str]] = []
            for s_num in range(1, max(1, num_sets) + 1):
                head = _english_count_word(s_num) if use_en else _korean_native_count_word(s_num)
                rows.append([head] + (list(tail_en) if use_en else list(tail_kr)))
            return rows

        def _emit_8count_sets(sets: List[List[str]], step_sec: float, speed_tag: str, est_dur: float) -> None:
            nonlocal t
            for s_idx, s in enumerate(sets):
                for w_idx, w in enumerate(s):
                    beat_step = step_sec + (0.10 if (w_idx == 7 and s_idx < len(sets) - 1) else 0.0)
                    c_events.append(_make_ev("count", w, est_dur, min_step=beat_step, count_speed=speed_tag))
                    t += beat_step

        fixed_8count_steps = {
            "8count_x2_06": 0.60,
            "8count_x2_07": 0.70,
            "8count_x2_08": 0.80,
            "8count_x2_09": 0.90,
            "8count_x2_10": 1.00,
        }
        fixed_3x1_steps = {
            "reps_3x1_05": 0.50,
            "reps_3x1_06": 0.60,
            "reps_3x1_07": 0.70,
            "reps_3x1_08": 0.80,
            "reps_3x1_10": 1.00,
        }

        if ct == "8count_x2" or ct in fixed_8count_steps:
            step = beat_8count_sec if ct == "8count_x2" else fixed_8count_steps[ct]
            sets = _build_8count_sets(eff_cnt, use_en_count)
            _emit_8count_sets(sets, step, _speed_tag_for_step(step), min(0.46, step * 0.68))

        elif ct == "8count_x1":
            step = beat_8count_sec
            sets = _build_8count_sets(eff_cnt, use_en_count)
            _emit_8count_sets(sets, step, _speed_tag_for_step(step), min(0.46, step * 0.68))

        elif ct == "8count_both":
            step = beat_8count_sec
            spd = _speed_tag_for_step(step)
            est = min(0.46, step * 0.68)
            sets_side = _build_8count_sets(eff_cnt, use_en_count)
            _emit_8count_sets(sets_side, step, spd, est)
            is_rot = (
                "돌려" in movement_name
                or "돌리" in movement_name
                or "circle" in movement_name.lower()
                or "roll" in movement_name.lower()
            )
            sw_txt = "The other way!" if is_rot else "The other side!"
            c_events.append(_make_ev("go_cue", sw_txt, 0.65, force_en=True))
            t += 0.65 + 0.30
            _emit_8count_sets(sets_side, step, spd, est)

        elif ct == "8count_x4":
            step = beat_8count_sec
            sets = _build_8count_sets(eff_cnt, use_en_count)
            _emit_8count_sets(sets, step, _speed_tag_for_step(step), min(0.46, step * 0.68))

        elif ct == "forward_back_8count":
            step = beat_8count_sec
            if lg == "kr":
                w_list = ["손바닥!", "둘!", "팔꿈치!", "넷!", "뒤로!", "여섯!", "일곱!", "여덟!"]
            elif lg == "en_1":
                w_list = ["손바닥!", "둘!", "팔꿈치!", "넷!", "Back!", "여섯!", "일곱!", "여덟!"]
            else:
                w_list = ["Hands!", "Two!", "Elbows!", "Four!", "Bend back!", "Six!", "Seven!", "Eight!"]
            _emit_8count_sets([list(w_list) for _ in range(eff_cnt)], step, _speed_tag_for_step(step), min(0.46, step * 0.68))

        elif ct in ("cadence_10reps", "reps_10"):
            cadence_step = max(0.42, min(0.62, beat_interval * 0.68))
            base = ["One!", "Two!", "Three!"] if use_en_count else ["하나!", "둘!", "셋!"]
            if students_only:
                for idx_r in range(1, eff_cnt + 1):
                    c_events.append(_make_ev("count", base[0], 0.34, min_step=cadence_step, count_speed="fast"))
                    t += cadence_step
                    c_events.append(_make_ev("count", base[1], 0.34, min_step=cadence_step, count_speed="fast"))
                    t += cadence_step
                    ev3 = _make_ev("count", base[2], 0.34, min_step=cadence_step * 2.0, count_speed="fast")
                    ev3["silent_tail_sec"] = round(cadence_step, 3)
                    c_events.append(ev3)
                    t += cadence_step * 2.0
            else:
                for idx_r in range(1, eff_cnt + 1):
                    final_w = _english_count_word(idx_r) if use_en_count else _korean_native_count_word(idx_r)
                    for w in (base[0], base[1], base[2], final_w):
                        c_events.append(_make_ev("count", w, 0.34, min_step=cadence_step, count_speed="fast"))
                        t += cadence_step

        elif ct == "reps_3x1" or ct in fixed_3x1_steps:
            step = beat_3x1_sec if ct == "reps_3x1" else fixed_3x1_steps[ct]
            spd = _speed_tag_for_step(step)
            est = min(0.48, step * 0.75)
            base = ["One!", "Two!", "Three!"] if use_en_count else ["하나!", "둘!", "셋!"]
            if students_only:
                for idx_r in range(1, eff_cnt + 1):
                    c_events.append(_make_ev("count", base[0], est, min_step=step, count_speed=spd))
                    t += step
                    c_events.append(_make_ev("count", base[1], est, min_step=step, count_speed=spd))
                    t += step
                    beat3_step = step * 2.0 + (0.08 if idx_r < eff_cnt else 0.0)
                    ev3 = _make_ev("count", base[2], est, min_step=beat3_step, count_speed=spd)
                    ev3["silent_tail_sec"] = round(step, 3)
                    c_events.append(ev3)
                    t += beat3_step
            else:
                for idx_r in range(1, eff_cnt + 1):
                    final_w = _english_count_word(idx_r) if use_en_count else _korean_native_count_word(idx_r)
                    for w_idx, w in enumerate((base[0], base[1], base[2], final_w)):
                        beat_step = step + (0.08 if (w_idx == 3 and idx_r < eff_cnt) else 0.0)
                        c_events.append(_make_ev("count", w, est, min_step=beat_step, count_speed=spd))
                        t += beat_step

        elif count_type == "single_rep_10":
            rep_step = max(1.5, beat_interval * 2.5)
            for idx_r in range(1, eff_cnt + 1):
                w = _english_count_word(idx_r) if use_en_count else _korean_native_count_word(idx_r)
                c_events.append(_make_ev("count", w, 0.7, min_step=rep_step))
                t += rep_step

        elif count_type == "alternate_20reps":
            alt_list = (["Left", "Right"] * eff_cnt) if use_en_count else (["왼발", "오른발"] * eff_cnt)
            alt_step = max(0.45, beat_interval * 0.85)
            for w in alt_list:
                c_events.append(_make_ev("count", w, 0.35, min_step=alt_step, count_speed="fast"))
                t += alt_step

        elif count_type == "bridge_pattern":
            if lg == "kr":
                h1, down, h2, h3, warn5, done = (
                    "하나, 들고 버팁니다!", "바로!", "둘, 높이 듭니다!",
                    "셋! 10초간 힘차게 유지!", "5초 전...", "바로! 수고했습니다."
                )
            elif lg in ("en_1", "en_2", "en_3"):
                h1, down, h2, h3, warn5, done = (
                    "하나! Hip up!", "바로!", "둘! Hold high!",
                    "셋! 10초 유지! Ten seconds!", "5초 전!", "바로! Good job!"
                )
            elif lg == "en_only_1":
                h1, down, h2, h3, warn5, done = (
                    "One! Hips up!", "Down!", "Two! Up high!",
                    "Three! Hold ten seconds!", "Five seconds!", "Down! Good job!"
                )
            else:
                h1, down, h2, h3, warn5, done = (
                    "One, lift and hold!", "Down!", "Two, hold high!",
                    "Three! Hold for ten seconds!", "5 seconds...", "Down! Good job."
                )
            c_events.append(_make_ev("count", h1, 1.4, wait_after=3.0))
            t += 4.4
            c_events.append(_make_ev("voice", down, 0.7, wait_after=1.0))
            t += 1.7
            c_events.append(_make_ev("count", h2, 1.4, wait_after=3.0))
            t += 4.4
            c_events.append(_make_ev("voice", down, 0.7, wait_after=1.0))
            t += 1.7
            c_events.append(_make_ev("count", h3, 1.8, wait_after=4.5))
            t += 6.3
            c_events.append(_make_ev("voice", warn5, 0.9, min_step=1.0))
            t += 1.0
            for cn in ("4", "3", "2", "1"):
                c_events.append(_make_ev("count", cn, 0.5, min_step=1.0))
                t += 1.0
            c_events.append(_make_ev("voice", done, 1.1))
            t += 1.5

        elif count_type.startswith("hold_"):
            hold_sec = float(eff_cnt) if eff_cnt > 0 else (30.0 if "30s" in count_type else (15.0 if "15s" in count_type else 10.0))
            if hold_sec <= 5.0:
                pre_wait = 1.0
                countdown_nums = tuple(str(n) for n in range(max(1, int(hold_sec) - 1), 0, -1))
            else:
                pre_wait = max(1.0, hold_sec - 5.0)
                countdown_nums = ("4", "3", "2", "1")
            if lg == "kr":
                pre_cue = "호흡하며 천천히 유지합니다! 5초 전..." if hold_sec > 5.0 else "호흡하며 천천히 유지합니다!"
                relax_cue = "바로!"
            elif lg in ("en_1", "en_2", "en_3"):
                pre_cue = "깊게 호흡하며 유지! Five seconds!" if hold_sec > 5.0 else "깊게 호흡하며 유지!"
                relax_cue = "바로! Relax!"
            elif lg == "en_only_1":
                pre_cue = "Hold it! Five seconds!" if hold_sec > 5.0 else "Hold it!"
                relax_cue = "Relax!"
            else:
                pre_cue = "Keep breathing steadily... five seconds left!" if hold_sec > 5.0 else "Keep breathing steadily!"
                relax_cue = "Relax!"
            c_events.append(_make_ev("voice", pre_cue, 1.6, wait_after=pre_wait))
            t += 1.6 + pre_wait
            for cn in countdown_nums:
                c_events.append(_make_ev("count", cn, 0.5, min_step=1.0))
                t += 1.0
            c_events.append(_make_ev("voice", relax_cue, 0.8))
            t += 1.2

        elif count_type in ("breathing", "breathing_cycle"):
            if lg == "kr":
                steps = [
                    ("숨을 깊게 들이마시고...", 1.8, 2.0),
                    ("천천히 길게 내쉽니다...", 1.8, 2.2),
                    ("한 번 더 깊게 들이마시고...", 1.8, 2.0),
                    ("편안하게 내쉽니다.", 1.8, 1.5),
                ]
            elif lg in ("en_1", "en_2", "en_3"):
                steps = [
                    ("숨을 깊게 들이마시고... Breathe in!", 2.0, 2.0),
                    ("길게 내쉽니다... Breathe out!", 2.0, 2.2),
                    ("한 번 더 들이마시고... Deep breath in!", 2.0, 2.0),
                    ("편안하게 내쉽니다... Relax!", 2.0, 1.5),
                ]
            elif lg == "en_only_1":
                steps = [
                    ("Breathe in...", 1.6, 2.0),
                    ("Breathe out...", 1.6, 2.2),
                    ("Breathe in...", 1.6, 2.0),
                    ("Relax.", 1.5, 1.5),
                ]
            else:
                steps = [
                    ("Breathe in slowly through your nose...", 2.0, 2.0),
                    ("Breathe out gently and relax...", 2.0, 2.2),
                    ("One more deep breath in...", 2.0, 2.0),
                    ("And blow it all out smoothly.", 2.0, 1.5),
                ]
            for st_txt, d_est, wait_s in steps:
                c_events.append(_make_ev("voice", st_txt, d_est, wait_after=wait_s))
                t += d_est + wait_s

        return c_events, max(0.0, t - start_time)


class WarmupPatternManager:
    """여러 준비운동 패턴(종목, 코스, 동작 목록, 난이도, 템포, BGM 포함) 저장/불러오기/삭제 및 자동복원 관리자."""

    def __init__(self, patterns_dir: Optional[str] = None):
        self.patterns_dir = patterns_dir or os.path.join("projects", "warmup_patterns")
        os.makedirs(self.patterns_dir, exist_ok=True)
        self.autosave_path = os.path.join(self.patterns_dir, "_autosave_last_state.json")

    def _safe_filename(self, name: str) -> str:
        clean = re.sub(r'[\\/:*?"<>|\r\n]+', "_", (name or "").strip()).strip(". _")
        if not clean:
            clean = "pattern"
        short_hash = hashlib.md5(name.encode("utf-8", errors="ignore")).hexdigest()[:6]
        return f"{clean[:40]}_{short_hash}.json"

    def save_pattern(self, name: str, data: Dict[str, Any]) -> str:
        os.makedirs(self.patterns_dir, exist_ok=True)
        clean_name = (name or "").strip() or "이름 없는 패턴"
        payload = dict(data)
        payload["pattern_name"] = clean_name
        file_path = os.path.join(self.patterns_dir, self._safe_filename(clean_name))
        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return file_path

    def list_patterns(self, sport_type: Optional[str] = None) -> List[Dict[str, Any]]:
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
                sp = data.get("sport_type", "hapkido")
                if sport_type and sp != sport_type:
                    continue
                moves = data.get("movements", [])
                enabled_cnt = sum(1 for m in moves if m.get("enabled", True))
                items.append({
                    "name": data.get("pattern_name") or os.path.splitext(fname)[0],
                    "sport_type": sp,
                    "language": normalize_lang_code(data.get("language", "kr")),
                    "move_count": enabled_cnt,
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
