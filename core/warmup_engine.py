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

LANGUAGE_LEVELS: Dict[str, Dict[str, str]] = {
    "kr": {
        "label": "🇰🇷 한국어 전용",
        "short": "한국어",
        "desc": "100% 정통 한국어 도장 사범 구령",
        "sample": "목 위아래로 부드럽게 움직여 주세요! 하나, 둘...",
    },
    "en_1": {
        "label": "⭐ 최하 (입문·유치부)",
        "short": "영어최하",
        "desc": "한국어 설명 + 초간단 핵심 영단어 1~2개 (원어민 발음)",
        "sample": "목 위아래로 풀기! Up, down!",
    },
    "en_2": {
        "label": "⭐⭐ 하 (초등 저학년)",
        "short": "영어하",
        "desc": "한국어 설명 + 아주 짧은 2~3단어 영어 구령",
        "sample": "목 위아래로! Look up, look down!",
    },
    "en_3": {
        "label": "⭐⭐⭐ 중 (초등 고학년)",
        "short": "영어중",
        "desc": "한국어 요약 + 쉬운 현장 생활 영어 문장",
        "sample": "목 위아래 스트레칭! Move your neck up and down slowly!",
    },
    "en_4": {
        "label": "⭐⭐⭐⭐ 상 (중고등부)",
        "short": "영어상",
        "desc": "100% 쉽고 명쾌한 원어민 영어 구령",
        "sample": "Neck stretch! Look up and down slowly! Ready, go!",
    },
    "en_5": {
        "label": "⭐⭐⭐⭐⭐ 최상 (선수·국제반)",
        "short": "영어최상",
        "desc": "100% 원어민 전문 피트니스·무도 코칭 영어",
        "sample": "Cervical flexion and extension—chin to chest, lift up tall! Ready, go!",
    },
}


def normalize_lang_code(lang: str) -> str:
    """Maps legacy or shorthand language keys into the 6 canonical tiers."""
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
    "8count_x2": "8박자 x 2회",
    "8count_x4": "8박자 x 4회",
    "forward_back_8count": "등배 8박자 x 2회",
    "cadence_10reps": "4박자 10회",
    "reps_3x1": "3회 반복 (1세트)",
    "single_rep_10": "단일 10회",
    "hold_10s": "10초 정지 유지",
    "hold_15s": "15초 정지 유지",
    "hold_30s": "30초 정지 유지",
    "bridge_pattern": "브릿지 (3초-3초-10초)",
    "breathing": "심호흡",
    "cue_only": "안내 멘트만 (구령 없음)",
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
) -> Dict[str, Any]:
    """Builds a canonical movement dictionary with all 6 language tiers."""
    return {
        "id": mov_id,
        "section": section,
        "sports": list(sports),
        "name_kr": name_kr,
        "name_en": name_en,
        "instruction_kr": kr,
        "instruction_en_1": en1,
        "instruction_en_2": en2,
        "instruction_en_3": en3,
        "instruction_en_4": en4,
        "instruction_en_5": en5,
        "short_cue_kr": short_kr,
        "short_cue_en_1": short_en1,
        "short_cue_en_2": short_en2,
        "short_cue_en_3": short_en3,
        "short_cue_en_4": short_en4,
        "short_cue_en_5": short_en5,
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
        "오늘 수련 시작합니다! Ready!",
        "지금부터 수련을 시작합니다! Class start!",
        "오늘의 수련을 시작하겠습니다! Let's start training now!",
        "Attention everyone! Let's begin today's training session!",
        "Welcome to the mat! Focus your mind and prepare your body—today's training begins now!",
        "수련 시작합니다!",
        "수련 시작! Start!",
        "수련 시작! Class start!",
        "수련 시작! Let's begin!",
        "Let's start class!",
        "Training session begins now!",
        count_type="cue_only", default_duration_sec=5.0, wait_after_sec=1.5,
    ),
    _mv(
        "open_review_5m", "sec0_opening", ["hapkido", "jump_rope"],
        "지난 과정 5분간 복습", "5-Minute Review",
        "먼저 지난 시간에 배운 동작을 5분간 복습하겠습니다.",
        "지난 시간 복습! Review!",
        "지난 시간에 배운 동작을 복습합니다! Review time!",
        "지난 시간 동작을 5분간 복습합니다! Five minute review!",
        "Let's spend five minutes reviewing what we learned last class!",
        "First, take five focused minutes to drill and refine the skills from our previous session!",
        "지난 과정 5분 복습!",
        "복습 시간! Review!",
        "5분 복습! Review time!",
        "5분 복습 시작! Five minute review!",
        "Five minute review, begin!",
        "Begin your five-minute skill review!",
        count_type="cue_only", default_duration_sec=6.0, wait_after_sec=2.5,
    ),
    _mv(
        "open_review_detail", "sec0_opening", ["hapkido", "jump_rope"],
        "복습 내용 안내", "Review Check",
        "각자 배운 자세와 기본 동작을 정확하게 점검하며 연습하세요.",
        "배운 동작 연습! Practice!",
        "자세를 정확하게 연습하세요! Good posture!",
        "자세와 기본 동작을 정확히 점검하세요! Check your posture!",
        "Check your form and practice your basic techniques carefully!",
        "Pay close attention to alignment, balance, and precision as you drill each technique!",
        "자세 점검하며 연습!",
        "연습 시작! Practice!",
        "자세 연습! Good form!",
        "기본 동작 연습! Practice carefully!",
        "Check your form and practice!",
        "Drill with precision and control!",
        count_type="cue_only", default_duration_sec=5.0, wait_after_sec=2.0,
    ),
    _mv(
        "open_review_remain", "sec0_opening", ["hapkido", "jump_rope"],
        "남은 시간 복습 마무리", "Wrap Up Review",
        "이제 남은 시간 동안 복습을 마무리하고 정돈해 주세요.",
        "복습 마무리! Finish!",
        "남은 복습을 마무리합니다! Finish up!",
        "복습을 마무리하고 정리합니다! Wrap up your review!",
        "Finish up your review and get ready to line up!",
        "Complete your final repetitions and prepare to fall into formation!",
        "복습 마무리!",
        "마무리! Finish!",
        "복습 끝! Finish up!",
        "복습 마무리! Wrap it up!",
        "Finish your review!",
        "Complete final reps and prepare!",
        count_type="cue_only", default_duration_sec=5.0, wait_after_sec=2.0,
    ),
    _mv(
        "open_lineup", "sec0_opening", ["hapkido", "jump_rope"],
        "정렬", "Line Up",
        "전체 기준 맞춰 바르게 정렬!",
        "바르게 정렬! Line up!",
        "줄 맞춰 정렬! Line up fast!",
        "기준 맞춰 바르게 정렬하세요! Line up straight!",
        "Everyone line up quickly and stand tall!",
        "Fall into ranks! Check your spacing and align your lines immediately!",
        "전체 정렬!",
        "정렬! Line up!",
        "빠르게 정렬! Line up!",
        "바르게 정렬! Line up straight!",
        "Line up everyone!",
        "Align your ranks immediately!",
        count_type="cue_only", default_duration_sec=6.0, wait_after_sec=3.0,
    ),
    _mv(
        "open_attention", "sec0_opening", ["hapkido", "jump_rope"],
        "모두 차렷", "Attention",
        "모두 차렷!",
        "모두 차렷! Attention!",
        "전부 바른 자세 차렷! Attention!",
        "모두 바른 자세로 차렷! Stand at attention!",
        "Everyone, attention! Stand still and strong!",
        "Bring your heels together, hands at your sides—command attention!",
        "모두 차렷!",
        "차렷! Attention!",
        "모두 차렷! Attention!",
        "모두 차렷! Stand at attention!",
        "Attention!",
        "Command attention!",
        count_type="cue_only", default_duration_sec=4.0, wait_after_sec=1.5,
    ),
    _mv(
        "open_salute_flag", "sec0_opening", ["hapkido", "jump_rope"],
        "국기에 대하여 경례", "Salute to the Flag",
        "국기에 대하여 경례! ... 바로!",
        "국기에 경례! Salute! ... 바로!",
        "국기에 대하여 경례! Salute the flag! ... 바로!",
        "국기에 대하여 경례! Face the flag and salute! ... 바로!",
        "Face the flag! Salute! ... Return!",
        "Turn and face the national flag—hand over heart, salute! ... At ease!",
        "국기에 경례! 바로!",
        "국기 경례! Salute!",
        "국기 경례! Salute the flag!",
        "국기 경례! Face the flag!",
        "Salute the flag! Return!",
        "Salute the flag! ... Return!",
        count_type="cue_only", default_duration_sec=6.0, wait_after_sec=3.0,
    ),
    _mv(
        "open_meditation", "sec0_opening", ["hapkido", "jump_rope"],
        "묵념 및 호흡", "Meditation",
        "눈을 감고 마음을 가다듬으며 묵념! ... 바로!",
        "눈 감고 묵념! Meditation! ... 바로!",
        "눈을 감고 마음을 모읍니다! Close your eyes! ... 바로!",
        "눈을 감고 묵념합니다! Close your eyes and focus! ... 바로!",
        "Close your eyes for a quiet meditation! ... Open your eyes!",
        "Close your eyes, clear your mind, and breathe steadily in silent reflection! ... Eyes open!",
        "묵념! 바로!",
        "묵념! Close eyes!",
        "묵념! Meditation!",
        "묵념합니다! Quiet focus!",
        "Meditation! ... Open eyes!",
        "Silent meditation! ... Focus!",
        count_type="cue_only", default_duration_sec=8.0, wait_after_sec=5.0,
    ),
    _mv(
        "open_bow_master", "sec0_opening", ["hapkido", "jump_rope"],
        "관장님·사범님께 경례", "Bow to Master",
        "관장님과 사범님께 대하여 경례!",
        "사범님께 경례! Bow!",
        "관장님, 사범님께 경례! Bow to master!",
        "관장님과 사범님께 큰 소리로 경례! Bow to the instructors!",
        "Face the Master and instructors! Bow with respect!",
        "Turn to your Master and coaching staff—show respect and courtesy, bow!",
        "관장님·사범님께 경례!",
        "경례! Bow!",
        "사범님께 경례! Bow!",
        "경례! Bow to master!",
        "Bow to the Master!",
        "Show respect—bow!",
        count_type="cue_only", default_duration_sec=5.0, wait_after_sec=2.5,
    ),

    # =========================================================================
    # 1. 기본 몸풀기 - 합기도용 (14동작, 대표 명령mp3파일 순서 기반)
    # =========================================================================
    _mv(
        "hk_neck_ud", "sec1_warmup", ["hapkido"],
        "목 위아래 풀기", "Neck Up & Down",
        "양손 허리 짚고 목을 위아래로 부드럽게 움직여 줍니다! 준비, 시작!",
        "목 위아래로 움직이기! Up, down!",
        "양손 허리, 목 위아래로! Look up, look down!",
        "양손 허리 짚고 목 위아래 스트레칭! Move your neck up and down slowly!",
        "Hands on your hips! Look up and look down slowly! Ready, go!",
        "Hands on hips—perform controlled cervical flexion and extension, chin to chest and lift tall! Ready, go!",
        "목 위아래, 시작!",
        "목 위아래! Up, down!",
        "목 위아래! Look up, down!",
        "목 위아래! Move up and down!",
        "Neck up and down, go!",
        "Neck flexion and extension, begin!",
        count_type="8count_x2", default_duration_sec=16.0,
    ),
    _mv(
        "hk_neck_lr", "sec1_warmup", ["hapkido"],
        "목 양옆으로 풀기", "Neck Side to Side",
        "이번에는 목을 왼쪽, 오른쪽 양옆으로 지긋이 기울여 줍니다! 시작!",
        "목 양옆으로! Left, right!",
        "목을 좌우로 움직이기! Left and right!",
        "목을 양옆으로 지긋이 늘려줍니다! Tilt your neck left and right!",
        "Tilt your head gently from side to side! Left and right, go!",
        "Lateral neck stretch—draw your ear smoothly toward each shoulder without raising them! Begin!",
        "목 양옆으로, 시작!",
        "목 양옆! Left, right!",
        "목 좌우! Side to side!",
        "목 양옆 스트레칭! Tilt left and right!",
        "Neck side to side, go!",
        "Lateral neck stretch, begin!",
        count_type="8count_x2", default_duration_sec=16.0,
    ),
    _mv(
        "hk_neck_circle", "sec1_warmup", ["hapkido"],
        "목 돌려주기", "Neck Circles",
        "목을 왼쪽부터 천천히 크게 돌려주고, 이어서 반대로 돌립니다! 시작!",
        "목 천천히 돌리기! Circle!",
        "목 크게 돌려주기! Roll your neck!",
        "목을 부드럽게 원 그리며 돌려줍니다! Roll your neck nice and slow!",
        "Roll your neck gently in a big circle, then reverse! Ready, go!",
        "Perform slow, full-range neck rotations clockwise and counter-clockwise with relaxed shoulders! Go!",
        "목 돌리기, 시작!",
        "목 돌리기! Circle!",
        "목 돌리기! Roll neck!",
        "목 크게 돌리기! Big neck circles!",
        "Neck circles, ready go!",
        "Controlled neck rotations, begin!",
        count_type="8count_x2", default_duration_sec=16.0,
    ),
    _mv(
        "hk_knee_bend", "sec1_warmup", ["hapkido"],
        "다리 굽혀펴기", "Knee Bends",
        "양손 무릎 위에 올리고, 무릎을 가볍게 굽혔다 펴줍니다! 시작!",
        "무릎 굽혔다 펴기! Bend, up!",
        "양손 무릎 위에 대고 굽혀펴기! Bend your knees!",
        "손을 무릎에 올리고 가볍게 굽혔다 펴세요! Hands on knees, bend and stretch!",
        "Place hands on your knees! Bend down smoothly and straighten up! Ready, go!",
        "Warm up the knee joints—hands above the patella, squat lightly and extend cleanly! Ready, go!",
        "무릎 굽혀펴기, 시작!",
        "굽혀펴기! Bend, up!",
        "무릎 굽혀펴기! Bend knees!",
        "무릎 굽혀펴기! Bend and stretch!",
        "Knee bends, ready go!",
        "Controlled knee flexion and extension, begin!",
        count_type="8count_x2", default_duration_sec=16.0,
    ),
    _mv(
        "hk_knee_circle", "sec1_warmup", ["hapkido"],
        "무릎 돌려주기", "Knee Circles",
        "무릎을 모으고 안에서 밖으로, 이어서 밖에서 안으로 크게 돌려줍니다! 시작!",
        "무릎 돌리기! Circle!",
        "무릎 안팎으로 돌리기! Circle your knees!",
        "무릎을 모아서 안팎으로 부드럽게 돌려줍니다! Roll your knees in circles!",
        "Feet together, hands on knees! Make big circles inside out and reverse! Go!",
        "Keep feet anchored—rotate both knees together smoothly in wide circles to lubricate the joint! Go!",
        "무릎 돌리기, 시작!",
        "무릎 돌리기! Circle!",
        "무릎 돌리기! Knee circles!",
        "무릎 돌리기! Roll your knees!",
        "Knee circles, go!",
        "Circular knee mobilization, begin!",
        count_type="8count_x2", default_duration_sec=16.0,
    ),
    _mv(
        "hk_knee_short_l", "sec1_warmup", ["hapkido"],
        "짧게 왼쪽 무릎 눌러주기", "Short Left Knee Press",
        "왼발 가볍게 앞으로 내딛고, 왼쪽 무릎을 짧게 지긋이 눌러줍니다! 시작!",
        "왼쪽 무릎 누르기! Left push!",
        "왼쪽 무릎 짧게 누르기! Press left knee!",
        "왼발 내딛고 왼쪽 무릎을 가볍게 눌러줍니다! Press your left knee gently!",
        "Step forward slightly and press your left knee softly! Ready, go!",
        "Short stance lunge—drive your left knee gently over the toes while keeping the rear heel grounded! Go!",
        "왼쪽 무릎 누르기, 시작!",
        "왼쪽 누르기! Left!",
        "왼쪽 무릎! Press left!",
        "왼쪽 짧게 누르기! Left knee press!",
        "Left knee press, go!",
        "Short left knee stretch, begin!",
        count_type="8count_x2", default_duration_sec=15.0,
    ),
    _mv(
        "hk_knee_short_r", "sec1_warmup", ["hapkido"],
        "짧게 오른쪽 무릎 눌러주기", "Short Right Knee Press",
        "발 바꿔서 오른발 앞으로, 오른쪽 무릎을 짧게 지긋이 눌러줍니다! 시작!",
        "오른쪽 무릎 누르기! Right push!",
        "오른쪽 무릎 짧게 누르기! Press right knee!",
        "오른발 내딛고 오른쪽 무릎을 가볍게 눌러줍니다! Switch sides, press right knee!",
        "Switch legs and press your right knee softly! Ready, go!",
        "Switch stance—pulse gently into the right knee to mobilize the ankle and calf! Go!",
        "오른쪽 무릎 누르기, 시작!",
        "오른쪽 누르기! Right!",
        "오른쪽 무릎! Press right!",
        "오른쪽 짧게 누르기! Right knee press!",
        "Right knee press, go!",
        "Short right knee stretch, begin!",
        count_type="8count_x2", default_duration_sec=15.0,
    ),
    _mv(
        "hk_knee_deep_l", "sec1_warmup", ["hapkido"],
        "깊게 왼발 눌러주기", "Deep Left Lunge Stretch",
        "다리 넓게 벌리고 왼쪽으로 깊숙이 앉아 다리를 길게 늘려줍니다! 시작!",
        "왼쪽 깊게 앉기! Deep left!",
        "왼쪽 깊게 앉아 늘리기! Sit low left!",
        "다리를 넓게 벌려 왼쪽으로 깊게 눌러줍니다! Deep lunge to the left, toe up!",
        "Open wide and sink into a deep left side lunge, right toes up! Ready, go!",
        "Wide lateral lunge to the left—drop your hips low and keep the extended leg straight! Go!",
        "왼쪽 깊게 누르기, 시작!",
        "깊게 왼쪽! Deep left!",
        "왼쪽 깊게! Deep left lunge!",
        "왼쪽 길게 늘리기! Deep left stretch!",
        "Deep left lunge, go!",
        "Deep lateral left stretch, begin!",
        count_type="8count_x2", default_duration_sec=16.0,
    ),
    _mv(
        "hk_knee_deep_r", "sec1_warmup", ["hapkido"],
        "깊게 오른발 눌러주기", "Deep Right Lunge Stretch",
        "반대쪽 오른쪽으로 깊숙이 앉아 허벅지 안쪽을 길게 늘려줍니다! 시작!",
        "오른쪽 깊게 앉기! Deep right!",
        "오른쪽 깊게 앉아 늘리기! Sit low right!",
        "반대쪽 오른쪽으로 깊게 눌러줍니다! Switch to the right, deep lunge!",
        "Switch to a deep right side lunge, keep your chest tall! Ready, go!",
        "Shift weight deeply to the right side—lengthen the inner adductor and hamstring! Go!",
        "오른쪽 깊게 누르기, 시작!",
        "깊게 오른쪽! Deep right!",
        "오른쪽 깊게! Deep right lunge!",
        "오른쪽 길게 늘리기! Deep right stretch!",
        "Deep right lunge, go!",
        "Deep lateral right stretch, begin!",
        count_type="8count_x2", default_duration_sec=16.0,
    ),
    _mv(
        "hk_pelvis", "sec1_warmup", ["hapkido"],
        "골반 스트레칭 (어깨 넣기)", "Hip & Shoulder Twist",
        "양손 허벅지 짚고 좌우 어깨를 안으로 깊숙이 밀어 넣으며 골반을 풉니다! 시작!",
        "골반 풀기! Twist!",
        "어깨 넣으며 골반 풀기! Shoulder twist!",
        "허벅지 짚고 어깨를 넣으며 골반과 허리를 비틉니다! Drop shoulder and twist!",
        "Hands on thighs in horse stance! Drop your shoulder inside and look back! Go!",
        "Wide horse stance—press each shoulder inward toward the floor to decompress the spine and hips! Go!",
        "골반 스트레칭, 시작!",
        "골반 풀기! Twist!",
        "어깨 넣기! Hip twist!",
        "골반 비틀기! Shoulder drop twist!",
        "Hip and shoulder twist, go!",
        "Spinal and hip rotation, begin!",
        count_type="8count_x2", default_duration_sec=16.0,
    ),
    _mv(
        "hk_waist", "sec1_warmup", ["hapkido"],
        "허리 돌려주기", "Waist & Hip Circles",
        "양손 허리에 얹고 왼쪽부터 허리로 큰 원을 그리며 돌려줍니다! 시작!",
        "허리 돌리기! Hip circle!",
        "허리 크게 돌리기! Big hip circles!",
        "양손 허리 대고 허리를 크게 돌려줍니다! Hands on hips, make big circles!",
        "Hands on your hips! Make giant circles with your waist, then reverse! Go!",
        "Full hip circumduction—sweep your pelvis through a wide circle in both directions! Go!",
        "허리 돌리기, 시작!",
        "허리 돌리기! Circle!",
        "허리 돌리기! Hip circles!",
        "허리 크게 돌리기! Big hip circles!",
        "Waist circles, ready go!",
        "Pelvic circumduction, begin!",
        count_type="8count_x2", default_duration_sec=16.0,
    ),
    _mv(
        "hk_forward_back", "sec1_warmup", ["hapkido"],
        "등배운동", "Forward & Back Bends",
        "등배운동! 앞으로 숙여 손바닥, 팔꿈치 바닥 짚고, 허리 받쳐 뒤로 젖힙니다! 시작!",
        "등배운동! Touch, up!",
        "바닥 터치하고 뒤로 젖히기! Touch floor, bend back!",
        "손바닥 바닥, 팔꿈치 바닥, 뒤로 시원하게 젖히기! Hands, elbows, bend back!",
        "Touch hands to the floor, touch elbows down, then hands on hips and bend back! Go!",
        "Classic martial arts back-and-forward flexion—hinge deep at the waist, then extend cleanly! Go!",
        "등배운동, 시작!",
        "등배운동! Touch, back!",
        "등배운동! Hands, bend back!",
        "등배운동! Forward and back bend!",
        "Forward and back bends, go!",
        "Dynamic spine flexion and extension, begin!",
        count_type="forward_back_8count", default_duration_sec=18.0,
    ),
    _mv(
        "hk_torso_twist", "sec1_warmup", ["hapkido"],
        "몸통 비틀기", "Upper Body Twists",
        "양팔 가슴 높이로 들고 좌우로 상체를 가볍게 비틀어 줍니다! 시작!",
        "몸통 비틀기! Twist!",
        "상체 좌우로 비틀기! Twist left, right!",
        "양팔 들고 상체를 좌우로 회전시킵니다! Twist your body left and right!",
        "Arms up at chest level! Swing and twist your upper body smoothly! Go!",
        "Thoracic rotation—keep hips stable while pivoting your shoulders cleanly side to side! Go!",
        "몸통 비틀기, 시작!",
        "비틀기! Twist!",
        "몸통 비틀기! Twist left right!",
        "상체 비틀기! Torso twist!",
        "Torso twists, go!",
        "Thoracic rotational swings, begin!",
        count_type="8count_x2", default_duration_sec=16.0,
    ),
    _mv(
        "hk_shoulder", "sec1_warmup", ["hapkido"],
        "어깨 운동", "Shoulder & Arm Circles",
        "양손 어깨 얹고 짧게 돌린 뒤, 양팔을 펴서 앞으로 뒤로 크게 돌립니다! 시작!",
        "어깨 돌리기! Arm circle!",
        "팔 크게 돌리기! Big arm circles!",
        "어깨와 양팔을 앞으로 뒤로 크게 돌려줍니다! Circle your shoulders and arms!",
        "Roll shoulders small, then swing both arms in big circles forward and back! Go!",
        "Scapular and glenohumeral warm-up—small shoulder rolls transitioning into full arm circles! Go!",
        "어깨 운동, 시작!",
        "어깨! Arm circle!",
        "어깨 돌리기! Big circles!",
        "어깨 팔 돌리기! Arm circles!",
        "Shoulder and arm circles, go!",
        "Full shoulder mobilization, begin!",
        count_type="8count_x2", default_duration_sec=16.0,
    ),

    # =========================================================================
    # 2. 스탠딩 기초체력 - 합기도용 (12동작, 대표 2.스텐딩기초체력 그대로)
    # =========================================================================
    _mv(
        "hk_jumping_jack", "sec2_conditioning", ["hapkido"],
        "점핑잭 (팔 벌려 뛰기)", "Jumping Jacks",
        "체온 올리기! 팔 벌려 뛰기 점핑잭 10회! 하나, 둘, 셋에 구령 붙입니다! 시작!",
        "점핑잭 10회! Jumping jacks!",
        "팔 벌려 뛰기 10회! Jumping jacks ten times!",
        "점핑잭 10회 가볍게 뛰어줍니다! Ten jumping jacks, keep the rhythm!",
        "Jumping jacks ten times! Hands clap high over your head! Ready, go!",
        "Full-body cardio ignition—ten crisp cadence jumping jacks with full arm extension! Ready, go!",
        "점핑잭 10회, 시작!",
        "점핑잭! Jumping jacks!",
        "점핑잭 10회! Jumping jacks!",
        "팔 벌려 뛰기! Ten jumping jacks!",
        "Jumping jacks, ready go!",
        "Ten cadence jumping jacks, begin!",
        count_type="cadence_10reps", default_duration_sec=17.0,
    ),
    _mv(
        "hk_jumping_jack_3x1", "sec2_conditioning", ["hapkido"],
        "점핑잭 3회 반복 1회", "Jumping Jacks (3-Rep Burst)",
        "리듬 점핑잭 3회 연속 뛰고 구령에 맞춰 1회 완료! 준비, 시작!",
        "점핑잭 3회! Three jacks!",
        "점핑잭 세 번 연속 뛰기! Three jumping jacks!",
        "점핑잭 3회씩 리듬에 맞춰 반복합니다! Three quick jumping jacks per set!",
        "Quick burst jumping jacks! Three fast reps on the count! Ready, go!",
        "Explosive three-rep jumping jack intervals—light on the balls of your feet! Go!",
        "점핑잭 3회 반복, 시작!",
        "3회 뛰기! Three jacks!",
        "점핑잭 3회! Three reps!",
        "점핑잭 3회! Three quick jacks!",
        "Three-rep jumping jacks, go!",
        "Three-rep cardio burst, begin!",
        count_type="reps_3x1", default_duration_sec=12.0,
    ),
    _mv(
        "hk_squat_jump", "sec2_conditioning", ["hapkido"],
        "쪼그려 점프", "Squat Jumps",
        "하체 폭발력! 깊게 쪼그려 앉았다가 힘차게 높이 점프 10회! 시작!",
        "쪼그려 점프 10회! Squat jump!",
        "앉았다 높이 점프 10회! Squat and jump!",
        "깊게 앉았다가 힘차게 점프 10회! Squat down deep and jump up high!",
        "Ten explosive squat jumps! Drop your hips low and reach for the sky! Go!",
        "Plyometric squat jumps—absorb the landing softly and explode vertically! Ten reps, go!",
        "쪼그려 점프 10회, 시작!",
        "쪼그려 점프! Squat jump!",
        "점프 10회! Squat jumps!",
        "쪼그려 점프! Squat and jump!",
        "Ten squat jumps, go!",
        "Explosive plyometric squat jumps, begin!",
        count_type="cadence_10reps", default_duration_sec=18.0,
    ),
    _mv(
        "hk_squat_jump_3x1", "sec2_conditioning", ["hapkido"],
        "쪼그려 뛰기 3회 반복 1회", "Squat Jumps (3-Rep Burst)",
        "쪼그려 뛰기 3회 연속 점프! 낮게 앉았다가 연속으로 뜁니다! 시작!",
        "쪼그려 뛰기 3회! Three jumps!",
        "쪼그려 점프 세 번 연속! Three squat jumps!",
        "깊게 앉아 쪼그려 점프 3회 연속 실시! Three consecutive squat jumps!",
        "Three continuous squat jumps! Keep rebounding without pausing! Ready, go!",
        "Triple plyometric squat rebound—zero pause between takeoff and landing! Go!",
        "쪼그려 뛰기 3회, 시작!",
        "3회 점프! Three jumps!",
        "쪼그려 3회! Three squat jumps!",
        "3회 연속 점프! Three rebounds!",
        "Three squat jumps, go!",
        "Triple squat rebound, begin!",
        count_type="reps_3x1", default_duration_sec=12.0,
    ),
    _mv(
        "hk_burpee", "sec2_conditioning", ["hapkido"],
        "버피 테스트", "Burpees",
        "전신 버피 테스트 10회! 엎드려, 뻗쳐, 모아, 높이 점프! 시작!",
        "버피 10회! Burpee!",
        "버피 테스트 10회! Down, back, jump!",
        "전신 버피 10회! 엎드려 뻗쳤다 힘차게 점프! Ten burpees, down and jump!",
        "Ten full burpees! Drop down, kick back, snap in, and jump high! Go!",
        "High-intensity conditioning—ten full burpees with chest control and explosive jump! Go!",
        "버피 10회, 시작!",
        "버피! Burpees!",
        "버피 10회! Burpees!",
        "전신 버피! Ten burpees!",
        "Ten burpees, ready go!",
        "Full-body burpees, begin!",
        count_type="cadence_10reps", default_duration_sec=20.0,
    ),
    _mv(
        "hk_burpee_3x1", "sec2_conditioning", ["hapkido"],
        "버피 3회 반복 1회", "Burpees (3-Rep Burst)",
        "버피 3회 연속 실시 후 구령! 빠르게 엎드렸다 일어납니다! 시작!",
        "버피 3회! Three burpees!",
        "버피 세 번 연속! Three fast burpees!",
        "전신 버피 3회 연속 빠르게! Three fast burpees in a row!",
        "Speed burpees! Give me three explosive burpees back to back! Ready, go!",
        "Anaerobic speed burst—execute three rapid burpees with crisp level changes! Go!",
        "버피 3회 반복, 시작!",
        "버피 3회! Three burpees!",
        "버피 3회! Three fast burpees!",
        "버피 3회! Three burpees!",
        "Three fast burpees, go!",
        "Triple speed burpees, begin!",
        count_type="reps_3x1", default_duration_sec=13.0,
    ),
    _mv(
        "hk_tuck_jump", "sec2_conditioning", ["hapkido"],
        "무릎 모아 점프", "Knee Tuck Jumps",
        "제자리에서 높이 뛰어 공중에서 양 무릎을 가슴까지 끌어당깁니다 10회! 시작!",
        "무릎 모아 점프! Knee jump!",
        "무릎 높이 당겨 점프 10회! Knees up!",
        "점프하며 양 무릎을 가슴까지 당겨줍니다! Jump and pull knees to chest!",
        "Ten high knee tuck jumps! Pull both knees tight to your chest! Ready, go!",
        "Explosive hip flexion in mid-air—drive both knees high to chest and land softly! Go!",
        "무릎 모아 점프, 시작!",
        "무릎 점프! Knees up!",
        "무릎 모아 점프! Tuck jumps!",
        "무릎 당겨 점프! Tuck jumps!",
        "Knee tuck jumps, go!",
        "Explosive knee tuck jumps, begin!",
        count_type="cadence_10reps", default_duration_sec=18.0,
    ),
    _mv(
        "hk_sargent_jump", "sec2_conditioning", ["hapkido"],
        "서전트 점프 (수직 높이뛰기)", "Vertical Sargent Jumps",
        "양팔 힘차게 휘두르며 천장을 향해 수직 최고 높이로 뛰어오릅니다 10회! 시작!",
        "서전트 점프! Jump high!",
        "하늘 위로 최고 높이 점프! Reach the sky!",
        "팔 반동을 이용해 최대한 높이 수직 점프! Swing arms and jump as high as you can!",
        "Vertical reach jumps! Swing your arms and touch the sky ten times! Ready, go!",
        "Maximum vertical power test—countermovement arm swing into full peak-height extension! Go!",
        "서전트 점프, 시작!",
        "높이 점프! Jump high!",
        "수직 점프! Reach high!",
        "최고 높이 점프! Vertical jump!",
        "Vertical jumps, ready go!",
        "Max vertical power jumps, begin!",
        count_type="single_rep_10", default_duration_sec=22.0,
    ),
    _mv(
        "hk_foot_touch_run", "sec2_conditioning", ["hapkido"],
        "발터치 달리기 (제자리 고속 스텝)", "Fast Feet Touch Run",
        "무릎을 빠르게 들어 올리며 손바닥으로 발을 터치하듯 제자리 전력 달리기! 시작!",
        "발터치 달리기! Fast feet!",
        "제자리 빠른 발터치 달리기! Run fast!",
        "빠른 발놀림으로 제자리 발터치 달리기! Fast feet sprint in place!",
        "Fast feet touch run! Pump your arms and drive your knees fast! Ready, go!",
        "High-frequency agility sprint—rapid foot turnover with quick hand-to-foot touches! Go!",
        "발터치 달리기, 시작!",
        "달리기! Fast feet!",
        "빠른 달리기! Run fast!",
        "발터치 달리기! Fast feet sprint!",
        "Fast feet run, go!",
        "High-frequency footwork sprint, begin!",
        count_type="cadence_10reps", default_duration_sec=17.0,
    ),
    _mv(
        "hk_front_lunge", "sec2_conditioning", ["hapkido"],
        "앞 런지 스쿼트", "Forward Lunges",
        "앞으로 한 발 크게 내딛고 뒷무릎이 바닥에 닿기 직전까지 깊게 앉았다 돌아옵니다! 시작!",
        "앞 런지! Front lunge!",
        "앞으로 크게 딛고 앉기! Step forward, down!",
        "앞으로 내딛고 깊게 앉아 하체를 단련합니다! Step forward into a deep lunge!",
        "Alternating forward lunges! Step long, drop low, and push back strong! Ready, go!",
        "Forward lunge strength—keep torso upright, front shin vertical, and drive through the heel! Go!",
        "앞 런지 스쿼트, 시작!",
        "앞 런지! Front lunge!",
        "앞으로 런지! Step forward!",
        "앞 런지! Forward lunges!",
        "Forward lunges, ready go!",
        "Alternating forward lunges, begin!",
        count_type="single_rep_10", default_duration_sec=22.0,
    ),
    _mv(
        "hk_back_lunge", "sec2_conditioning", ["hapkido"],
        "뒤 런지 스쿼트", "Reverse Lunges",
        "이번에는 뒤로 한 발 길게 뻗어 중심을 잡으며 깊게 앉았다 일어납니다! 시작!",
        "뒤 런지! Back lunge!",
        "뒤로 크게 딛고 앉기! Step back, down!",
        "뒤로 한 발 빼며 균형 있게 앉았다 일어납니다! Step back into a reverse lunge!",
        "Alternating reverse lunges! Step back with control and drive up! Ready, go!",
        "Reverse lunge balance and glute drive—step back smoothly and power up through the lead leg! Go!",
        "뒤 런지 스쿼트, 시작!",
        "뒤 런지! Back lunge!",
        "뒤로 런지! Step back!",
        "뒤 런지! Reverse lunges!",
        "Reverse lunges, ready go!",
        "Controlled reverse lunges, begin!",
        count_type="single_rep_10", default_duration_sec=22.0,
    ),
    _mv(
        "hk_jump_lunge", "sec2_conditioning", ["hapkido"],
        "발바꿔 점프 런지 스쿼트", "Jumping Split Lunges",
        "런지 자세에서 힘차게 뛰어 공중에서 앞뒤 발을 교차해 착지합니다 10회! 시작!",
        "점프 런지! Switch jump!",
        "발바꿔 점프 런지! Jump and switch!",
        "공중에서 앞뒤 발을 바꿔가며 점프 런지! Jump and switch legs in the air!",
        "Jumping split lunges! Switch feet in mid-air and land with control! Ready, go!",
        "Explosive alternating split-squat jumps—maximize air time and absorb cleanly on landing! Go!",
        "점프 런지, 시작!",
        "발바꿔 점프! Switch!",
        "점프 런지! Jump switch!",
        "발바꿔 점프 런지! Jump lunges!",
        "Jumping lunges, go!",
        "Plyometric split lunges, begin!",
        count_type="cadence_10reps", default_duration_sec=18.0,
    ),

    # =========================================================================
    # 3. 기본 스트레칭 - 합기도용 (17동작, 대표 3.기본스트레칭 순서 그대로)
    # =========================================================================
    _mv(
        "hk_sit_down", "sec3_stretching", ["hapkido"],
        "모두 자리에 앉기", "Sit Down on Mat",
        "이제 매트에 모두 다리 펴고 바르게 자리에 앉아 주세요.",
        "자리에 앉기! Sit down!",
        "다리 펴고 자리에 앉습니다! Sit down!",
        "모두 다리를 펴고 자리에 앉아 주세요! Sit down and stretch your legs!",
        "Everyone sit down on the mat and extend your legs straight forward!",
        "Transition to floor flexibility—sit upright with both legs extended cleanly in front!",
        "자리에 앉습니다!",
        "앉기! Sit down!",
        "모두 앉기! Sit down!",
        "자리에 앉기! Sit on the mat!",
        "Sit down on the mat!",
        "Take a seat with legs extended!",
        count_type="cue_only", default_duration_sec=5.0, wait_after_sec=2.5,
    ),
    _mv(
        "hk_sit_forward", "sec3_stretching", ["hapkido"],
        "다리 펴고 몸 앞으로 숙이기", "Seated Forward Fold",
        "양 무릎 쭉 펴고 숨을 내쉬며 상체를 앞으로 지긋이 숙여 발끝을 잡습니다!",
        "앞으로 숙이기! Bend forward!",
        "다리 펴고 앞으로 숙이기! Reach your toes!",
        "무릎을 펴고 상체를 앞으로 숙여 유지합니다! Reach forward and hold!",
        "Legs straight! Exhale, reach for your toes, and hold the stretch!",
        "Seated pike fold—hinge from the hips with a flat spine and lengthen the hamstrings! Hold!",
        "앞으로 숙이기, 유지!",
        "앞으로! Bend forward!",
        "앞으로 숙이기! Reach toes!",
        "앞으로 숙이기! Reach and hold!",
        "Forward fold, hold!",
        "Seated pike stretch, hold!",
        count_type="hold_10s", default_duration_sec=14.0,
    ),
    _mv(
        "hk_ankle_r_on_l", "sec3_stretching", ["hapkido"],
        "오른발 위 왼발 올려 발목 돌리기", "Left Ankle Circles",
        "오른발 허벅지 위에 왼발을 올리고 손으로 발목을 크게 돌려줍니다! 시작!",
        "왼발 발목 돌리기! Left ankle!",
        "왼발 올리고 발목 돌리기! Roll left ankle!",
        "왼발을 올려 손으로 잡고 발목을 부드럽게 돌립니다! Roll your left ankle!",
        "Place your left foot on your right thigh and roll your ankle in circles! Go!",
        "Cradle your left foot—rotate the ankle smoothly in wide circles to release joint stiffness! Go!",
        "왼발 발목 돌리기, 시작!",
        "왼발목! Left ankle!",
        "발목 돌리기! Roll ankle!",
        "왼발목 돌리기! Roll left ankle!",
        "Left ankle circles, go!",
        "Left ankle mobilization, begin!",
        count_type="8count_x2", default_duration_sec=16.0,
    ),
    _mv(
        "hk_grab_ankle_fwd", "sec3_stretching", ["hapkido"],
        "몸 앞으로 숙여 발목 잡기", "Grab Ankle Stretch",
        "한쪽 다리를 접어 올린 채 상체를 앞으로 지긋이 숙여 뻗은 발목을 잡습니다!",
        "발목 잡기! Grab ankle!",
        "숙여서 발목 잡기! Hold your ankle!",
        "상체를 숙여 앞쪽 발목을 잡고 10초간 유지합니다! Reach forward and grab your ankle!",
        "Fold forward over your straight leg, grab your ankle, and hold!",
        "Deepen the stretch—hinge smoothly forward toward the extended shin and hold steady!",
        "발목 잡고 유지!",
        "발목 잡기! Grab!",
        "숙여 잡기! Grab ankle!",
        "앞으로 숙이기! Grab and hold!",
        "Grab your ankle and hold!",
        "Single-leg forward fold, hold!",
        count_type="hold_10s", default_duration_sec=14.0,
    ),
    _mv(
        "hk_outer_foot_push", "sec3_stretching", ["hapkido"],
        "발 바깥쪽 잡고 무릎 밀어주기", "Outer Foot & Knee Press",
        "올린 발의 바깥쪽을 잡고 접힌 무릎을 바닥 쪽으로 지긋이 눌러 줍니다!",
        "무릎 누르기! Push knee!",
        "무릎 바닥으로 누르기! Push knee down!",
        "발 바깥쪽을 잡고 무릎을 바닥 쪽으로 지긋이 밀어줍니다! Gently push your knee down!",
        "Hold the outer edge of your foot and press your bent knee gently toward the floor!",
        "Seated figure-four hip opener—stabilize the foot and press the knee downward cleanly!",
        "무릎 지긋이 누르기!",
        "무릎 누르기! Push down!",
        "무릎 밀기! Push knee!",
        "무릎 눌러주기! Push knee down!",
        "Press your knee down, hold!",
        "Hip external rotation hold!",
        count_type="hold_10s", default_duration_sec=14.0,
    ),
    _mv(
        "hk_ankle_l_on_r", "sec3_stretching", ["hapkido"],
        "왼발 위 오른발 올려 발목 돌리기", "Right Ankle Circles",
        "발을 바꿔서 왼발 위에 오른발을 올리고 오른쪽 발목을 크게 돌려줍니다! 시작!",
        "오른발목 돌리기! Right ankle!",
        "오른발 올리고 발목 돌리기! Roll right ankle!",
        "오른발을 올리고 발목을 부드럽게 돌려줍니다! Switch feet and roll right ankle!",
        "Switch sides! Place your right foot up and circle your right ankle! Go!",
        "Switch legs—mobilize the right ankle joint through its full circular range of motion! Go!",
        "오른발 발목 돌리기, 시작!",
        "오른발목! Right ankle!",
        "오른발목! Roll right ankle!",
        "오른발목 돌리기! Right ankle circles!",
        "Right ankle circles, go!",
        "Right ankle mobilization, begin!",
        count_type="8count_x2", default_duration_sec=16.0,
    ),
    _mv(
        "hk_butterfly_bounce", "sec3_stretching", ["hapkido"],
        "양발 안으로 당겨 무릎 튕기기", "Butterfly Knee Bounce",
        "양 발바닥을 서로 마주 대고 몸 안으로 당긴 뒤 무릎을 가볍게 위아래로 튕겨줍니다! 시작!",
        "나비 자세! Butterfly!",
        "발 모으고 무릎 튕기기! Bounce knees!",
        "발바닥 맞대고 나비처럼 무릎을 가볍게 튕겨줍니다! Bounce your knees like a butterfly!",
        "Bring your soles together in butterfly pose and gently flutter both knees! Ready, go!",
        "Butterfly adductor mobilization—draw heels close to the pelvis and pulse knees rhythmically! Go!",
        "나비 자세 튕기기, 시작!",
        "나비 자세! Butterfly!",
        "무릎 튕기기! Bounce knees!",
        "나비 자세! Butterfly bounce!",
        "Butterfly bounce, go!",
        "Butterfly adductor pulses, begin!",
        count_type="8count_x2", default_duration_sec=16.0,
    ),
    _mv(
        "hk_butterfly_fold", "sec3_stretching", ["hapkido"],
        "발 당기며 상체 숙이기", "Butterfly Forward Fold",
        "발끝을 꽉 잡고 숨을 길게 내쉬며 이마가 바닥에 닿도록 앞으로 꾹 숙여줍니다!",
        "앞으로 꾹 숙이기! Fold down!",
        "나비 자세로 앞으로 숙이기! Lean forward!",
        "팔꿈치로 무릎을 누르며 상체를 앞으로 지긋이 숙입니다! Fold forward and hold!",
        "Press knees down with your elbows, lean forward smoothly, and hold!",
        "Deep butterfly fold—lengthen the spine forward while opening both hip joints! Hold!",
        "앞으로 숙여 유지!",
        "숙이기! Fold down!",
        "나비 숙이기! Lean forward!",
        "나비 자세 숙이기! Fold forward!",
        "Butterfly fold, hold!",
        "Deep butterfly forward fold, hold!",
        count_type="hold_10s", default_duration_sec=14.0,
    ),
    _mv(
        "hk_straddle_center", "sec3_stretching", ["hapkido"],
        "다리 벌려 발목 잡고 숙이기", "Straddle Center Stretch",
        "다리를 V자로 넓게 벌리고 중앙으로 상체를 숙여 양 발목이나 바닥을 짚습니다!",
        "다리 벌려 숙이기! Center stretch!",
        "다리 벌려 가운데로 숙이기! Reach forward!",
        "다리를 넓게 벌리고 가운데로 지긋이 숙여줍니다! Open wide and fold forward!",
        "Open your legs into a wide straddle, reach forward to the center, and hold!",
        "Wide seated straddle—keep knees facing upward and hinge forward through the center! Hold!",
        "가운데로 숙이기!",
        "가운데! Center!",
        "앞으로 숙이기! Straddle!",
        "가운데 숙이기! Center fold!",
        "Straddle center fold, hold!",
        "Wide straddle center stretch, hold!",
        count_type="hold_10s", default_duration_sec=14.0,
    ),
    _mv(
        "hk_straddle_left", "sec3_stretching", ["hapkido"],
        "다리 벌려 왼쪽으로 숙이기", "Straddle Left Stretch",
        "이번엔 왼쪽 발끝을 향해 상체를 깊게 숙여 옆구리와 햄스트링을 늘려줍니다!",
        "왼쪽으로 숙이기! Left!",
        "왼쪽 발끝으로 숙이기! Reach left!",
        "왼쪽 다리를 향해 깊게 숙이고 유지합니다! Reach over to your left foot!",
        "Reach both hands to your left foot, chest toward your knee, and hold!",
        "Lateral straddle fold left—lengthen the side torso and left hamstring steadily! Hold!",
        "왼쪽으로 숙이기!",
        "왼쪽! Left!",
        "왼쪽 숙이기! Reach left!",
        "왼쪽으로 숙이기! Stretch left!",
        "Reach left and hold!",
        "Straddle left fold, hold!",
        count_type="hold_10s", default_duration_sec=14.0,
    ),
    _mv(
        "hk_straddle_right", "sec3_stretching", ["hapkido"],
        "다리 벌려 오른쪽으로 숙이기", "Straddle Right Stretch",
        "반대쪽 오른쪽 발끝을 향해 상체를 깊게 숙여 호흡하며 유지합니다!",
        "오른쪽으로 숙이기! Right!",
        "오른쪽 발끝으로 숙이기! Reach right!",
        "오른쪽 다리를 향해 깊게 숙이고 유지합니다! Now reach over to your right foot!",
        "Switch sides! Reach both hands to your right foot and hold!",
        "Lateral straddle fold right—keep the opposite hip anchored while extending! Hold!",
        "오른쪽으로 숙이기!",
        "오른쪽! Right!",
        "오른쪽 숙이기! Reach right!",
        "오른쪽으로 숙이기! Stretch right!",
        "Reach right and hold!",
        "Straddle right fold, hold!",
        count_type="hold_10s", default_duration_sec=14.0,
    ),
    _mv(
        "hk_lie_leg_raise", "sec3_stretching", ["hapkido"],
        "누워서 다리 들기 (레그 레이즈)", "Lying Leg Raises",
        "바닥에 편하게 누워 양손 엉덩이 옆 대고, 두 다리를 곧게 펴서 10회 올렸다 내립니다! 시작!",
        "누워서 다리 들기! Leg up!",
        "누워서 두 다리 들기 10회! Lift legs up!",
        "누워서 무릎 펴고 두 다리를 올렸다 내립니다! Lying leg raises ten times!",
        "Lie flat on your back! Raise both straight legs up and lower slowly! Ten reps, go!",
        "Lower abdominal control—keep lower back pressed down as you raise and lower straight legs! Go!",
        "다리 들기 10회, 시작!",
        "다리 들기! Leg up!",
        "레그 레이즈! Leg raises!",
        "다리 들기! Lift both legs!",
        "Lying leg raises, go!",
        "Controlled lying leg raises, begin!",
        count_type="single_rep_10", default_duration_sec=22.0,
    ),
    _mv(
        "hk_lie_feet_mat", "sec3_stretching", ["hapkido"],
        "양발 매트 위 살짝 띄워 버티기", "Hover Hold Above Mat",
        "두 다리를 바닥에서 10cm만 살짝 띄운 채 복근에 힘을 주고 버팁니다!",
        "다리 띄워 버티기! Hold!",
        "발 바닥에서 띄우고 버티기! Hold legs up!",
        "두 발을 매트에서 살짝 띄운 채 복근으로 버팁니다! Hold feet just above the mat!",
        "Hover both heels just above the mat, keep your core tight, and hold!",
        "Isometric hollow-body leg hover—brace your core firmly and resist arching the spine! Hold!",
        "발 띄우고 버티기!",
        "버티기! Hold!",
        "복근 버티기! Hold up!",
        "발 띄워 버티기! Hover hold!",
        "Hover legs and hold!",
        "Isometric core hover hold!",
        count_type="hold_10s", default_duration_sec=14.0,
    ),
    _mv(
        "hk_lie_leg_open_close", "sec3_stretching", ["hapkido"],
        "누워서 다리 벌렸다 모으기", "Lying Leg Scissors",
        "두 다리를 하늘로 들어 올려 좌우로 크게 벌렸다 모으기를 반복합니다! 시작!",
        "다리 벌렸다 모으기! Open, close!",
        "누워서 다리 벌렸다 모으기! Open and close!",
        "다리를 위로 들어 좌우로 크게 벌렸다 모읍니다! Open wide and close your legs!",
        "Legs up straight! Open wide into a V and squeeze back together! Ready, go!",
        "Supine adductor mobility and core work—open legs into a wide split and control back! Go!",
        "벌렸다 모으기, 시작!",
        "벌리고 모으기! Open, close!",
        "다리 벌리기! Open and close!",
        "벌렸다 모으기! Open and close!",
        "Leg open and close, go!",
        "Supine leg open-and-close, begin!",
        count_type="8count_x2", default_duration_sec=16.0,
    ),
    _mv(
        "hk_lie_bridge", "sec3_stretching", ["hapkido"],
        "배 쳐올려주기 (브릿지 3초-3초-10초)", "Glute Bridge Holds",
        "무릎 세우고 엉덩이를 하늘로 들어 올립니다! 하나 3초, 둘 3초, 셋에는 10초 버팁니다! 시작!",
        "엉덩이 들기 브릿지! Hip up!",
        "브릿지 골반 들기! Lift hips up!",
        "누워서 무릎 세우고 엉덩이를 높이 들어 버팁니다! Lift hips up and hold strong!",
        "Glute bridge! Lift your hips high—three seconds, three seconds, then ten seconds! Go!",
        "Glute and posterior chain bridge—drive through heels into full hip extension! Hold sequence, go!",
        "브릿지, 시작!",
        "브릿지! Hip up!",
        "골반 들기! Bridge up!",
        "브릿지 버티기! Bridge hold!",
        "Glute bridge holds, go!",
        "Posterior chain bridge holds, begin!",
        count_type="bridge_pattern", default_duration_sec=28.0,
    ),
    _mv(
        "hk_lie_front_kick", "sec3_stretching", ["hapkido"],
        "누워서 앞차기 차올리기", "Lying Straight Leg Kicks",
        "누운 상태에서 양 발끝을 교대로 얼굴 높이까지 힘차게 차올립니다 10회! 시작!",
        "누워서 앞차기! Kick up!",
        "누워서 발 교대 차기 10회! Kick up high!",
        "누워서 무릎을 펴고 번갈아 높이 차올립니다! Alternate kicking straight up!",
        "Lying front kicks! Keep your legs straight and kick high ten times! Ready, go!",
        "Dynamic supine hamstring kicks—drive each heel briskly upward while keeping pelvis grounded! Go!",
        "누워서 앞차기, 시작!",
        "앞차기! Kick up!",
        "누워 앞차기! Kick high!",
        "교대 앞차기! Lying kicks!",
        "Lying front kicks, go!",
        "Supine dynamic leg kicks, begin!",
        count_type="single_rep_10", default_duration_sec=20.0,
    ),
    _mv(
        "hk_lie_outer_kick", "sec3_stretching", ["hapkido"],
        "바깥쪽도 밀어차기", "Side & Outer Leg Push Kicks",
        "몸을 살짝 틀어 옆과 바깥쪽으로도 다리를 길게 밀어차며 고관절을 풉니다 10회! 시작!",
        "바깥쪽 차기! Side kick!",
        "옆 바깥쪽으로 밀어차기! Push out!",
        "바깥쪽으로도 시원하게 밀어차며 고관절을 풀어줍니다! Push your legs outward cleanly!",
        "Turn slightly and kick outward smoothly to open the outer hips! Ten reps, go!",
        "Lateral hip and IT-band release—extend out to the side with controlled abduction! Go!",
        "바깥쪽 밀어차기, 시작!",
        "옆으로 차기! Side kick!",
        "바깥쪽 차기! Outer kick!",
        "바깥 밀어차기! Outer kicks!",
        "Outer leg kicks, go!",
        "Lateral abduction kicks, begin!",
        count_type="single_rep_10", default_duration_sec=20.0,
    ),

    # =========================================================================
    # 1. 기본 몸풀기 - 음악줄넘기용 (간단 필수 관절 6동작)
    # =========================================================================
    _mv(
        "jr_wrist_ankle", "sec1_warmup", ["jump_rope"],
        "손목·발목 털고 돌리기 (줄넘기 필수)", "Wrist & Ankle Warm-up",
        "줄넘기 핵심 관절! 양손 깍지 끼고 손목과 발목을 가볍게 털고 돌려줍니다! 시작!",
        "손목 발목 돌리기! Wrist, ankle!",
        "손목 발목 가볍게 돌리기! Roll wrists and ankles!",
        "줄넘기 전 손목과 발목을 부드럽게 풀어줍니다! Roll your wrists and ankles!",
        "Essential jump rope prep! Shake and circle your wrists and ankles! Ready, go!",
        "Prime the wrists and ankle joints for high-rep jumping—rotate smoothly both ways! Go!",
        "손목 발목 돌리기, 시작!",
        "손목 발목! Wrist, ankle!",
        "손목 발목! Roll wrists, ankles!",
        "손목 발목 풀기! Wrists and ankles!",
        "Wrists and ankles, go!",
        "Wrist and ankle mobilization, begin!",
        count_type="8count_x2", default_duration_sec=16.0,
    ),
    _mv(
        "jr_neck_quick", "sec1_warmup", ["jump_rope"],
        "목 가볍게 풀기", "Quick Neck Mobility",
        "양손 허리 대고 목을 위아래, 좌우로 가볍게 움직여 긴장을 풉니다! 시작!",
        "목 가볍게 풀기! Neck relax!",
        "목 위아래 좌우 풀기! Move your neck!",
        "목을 가볍게 위아래 좌우로 풀어줍니다! Gently move your neck up, down, left, right!",
        "Quick neck warm-up! Look up, down, and side to side smoothly! Ready, go!",
        "Release upper trapezius tension with easy cervical mobility before jumping! Go!",
        "목 풀기, 시작!",
        "목 풀기! Neck!",
        "목 풀기! Neck relax!",
        "가벼운 목 풀기! Neck mobility!",
        "Quick neck stretch, go!",
        "Cervical release, begin!",
        count_type="8count_x2", default_duration_sec=15.0,
    ),
    _mv(
        "jr_shoulder_wrist", "sec1_warmup", ["jump_rope"],
        "어깨·팔·손목 돌리기", "Shoulder & Rope Arm Circles",
        "줄 돌리는 리듬으로 팔꿈치와 어깨, 손목을 앞으로 뒤로 가볍게 돌려줍니다! 시작!",
        "어깨 팔 돌리기! Shoulder!",
        "줄 돌리듯 팔 돌리기! Circle your arms!",
        "줄넘기 자세처럼 어깨와 팔을 부드럽게 돌려줍니다! Circle your shoulders and arms!",
        "Loosen your shoulders and arms for smooth rope turns! Ready, go!",
        "Rotator cuff and forearm prep—compact arm circles mimicking optimal jump-rope mechanics! Go!",
        "어깨 돌리기, 시작!",
        "어깨! Shoulder!",
        "팔 돌리기! Arm circles!",
        "어깨 돌리기! Circle shoulders!",
        "Arm circles, ready go!",
        "Shoulder and wrist prep, begin!",
        count_type="8count_x2", default_duration_sec=15.0,
    ),
    _mv(
        "jr_knee_bounce", "sec1_warmup", ["jump_rope"],
        "무릎 굽혀펴기와 돌리기", "Knee Bends & Circles",
        "양손 무릎 얹고 탄력 있게 가볍게 굽혔다 펴며 무릎 관절을 깨웁니다! 시작!",
        "무릎 가볍게 풀기! Knee bend!",
        "무릎 가볍게 굽혀펴기! Bend your knees!",
        "무릎에 손 대고 부드럽게 굽혔다 펴줍니다! Bend and circle your knees gently!",
        "Warm up your knees with soft bends and circles! Ready, go!",
        "Lubricate knee cartilage with light rhythmic flexion for shock absorption! Go!",
        "무릎 풀기, 시작!",
        "무릎! Knees!",
        "무릎 풀기! Bend knees!",
        "무릎 굽혀펴기! Knee bends!",
        "Knee warm-up, go!",
        "Shock-absorption knee prep, begin!",
        count_type="8count_x2", default_duration_sec=15.0,
    ),
    _mv(
        "jr_waist_light", "sec1_warmup", ["jump_rope"],
        "허리 가볍게 돌리기", "Light Waist Circles",
        "양손 허리에 대고 상체 중심을 잡으며 허리를 가볍게 돌려줍니다! 시작!",
        "허리 돌리기! Waist circle!",
        "허리 가볍게 돌리기! Circle your hips!",
        "양손 허리 짚고 가볍게 허리를 돌려줍니다! Light circles with your hips!",
        "Hands on hips and make smooth light circles with your waist! Go!",
        "Loosen the lumbar spine and pelvic stabilizers with easy hip circles! Go!",
        "허리 돌리기, 시작!",
        "허리! Waist!",
        "허리 돌리기! Hip circles!",
        "허리 가볍게! Light waist circles!",
        "Waist circles, go!",
        "Lumbar mobility, begin!",
        count_type="8count_x2", default_duration_sec=15.0,
    ),
    _mv(
        "jr_ankle_hop", "sec1_warmup", ["jump_rope"],
        "제자리 가벼운 발목 바운스", "Light Ankle Bounces",
        "발뒤꿈치를 살짝 들고 발 앞꿈치 탄력으로 가볍게 통통 제자리 바운스! 시작!",
        "가볍게 통통 뛰기! Bounce!",
        "발끝으로 가볍게 뛰기! Light bounce!",
        "발 앞꿈치로 가볍게 탄력을 주며 뛰어봅니다! Soft light bounces on your toes!",
        "Light springy bounces on the balls of your feet! Stay relaxed, go!",
        "Achilles tendon plyometric priming—low-amplitude elastic rebounds on the forefeet! Go!",
        "발목 바운스, 시작!",
        "통통 뛰기! Bounce!",
        "가볍게 뛰기! Light bounce!",
        "발목 바운스! Soft bounces!",
        "Light ankle bounces, go!",
        "Elastic forefoot priming, begin!",
        count_type="8count_x2", default_duration_sec=15.0,
    ),

    # =========================================================================
    # 3. 집중 스트레칭 - 음악줄넘기용 (종아리·아킬레스·발목·하체 집중 10동작)
    # =========================================================================
    _mv(
        "jr_calf_achilles_l", "sec3_stretching", ["jump_rope"],
        "왼쪽 종아리·아킬레스건 깊게 늘리기", "Left Calf & Achilles Stretch",
        "오른발 앞으로 딛고 뒷발 왼쪽 뒤꿈치를 바닥에 꾹 눌러 종아리와 아킬레스건을 늘립니다!",
        "왼쪽 종아리 늘리기! Left calf!",
        "왼쪽 뒤꿈치 바닥 누르기! Stretch left calf!",
        "뒤쪽 왼쪽 뒤꿈치를 바닥에 꾹 눌러 종아리를 깊게 늘립니다! Press left heel down and hold!",
        "Step forward and press your back left heel firmly into the floor! Hold the calf stretch!",
        "Deep gastrocnemius and Achilles stretch—anchor your left heel firmly and lean into the front knee! Hold!",
        "왼쪽 종아리 늘리기!",
        "왼쪽 종아리! Left calf!",
        "왼발 뒤꿈치! Left heel down!",
        "왼쪽 종아리! Left calf stretch!",
        "Left calf stretch, hold!",
        "Left calf and Achilles hold!",
        count_type="hold_15s", default_duration_sec=19.0,
    ),
    _mv(
        "jr_calf_achilles_r", "sec3_stretching", ["jump_rope"],
        "오른쪽 종아리·아킬레스건 깊게 늘리기", "Right Calf & Achilles Stretch",
        "발 바꿔서 왼발 앞으로 딛고 뒤쪽 오른쪽 뒤꿈치를 바닥에 꾹 눌러 늘려줍니다!",
        "오른쪽 종아리 늘리기! Right calf!",
        "오른쪽 뒤꿈치 바닥 누르기! Stretch right calf!",
        "발 바꿔서 오른쪽 뒤꿈치를 바닥에 꾹 눌러 종아리를 늘립니다! Switch legs, press right heel down!",
        "Switch sides and press your right heel down firmly! Feel the stretch and hold!",
        "Switch legs—keep the rear right knee straight to maximize gastrocnemius elongation! Hold!",
        "오른쪽 종아리 늘리기!",
        "오른쪽 종아리! Right calf!",
        "오른발 뒤꿈치! Right heel down!",
        "오른쪽 종아리! Right calf stretch!",
        "Right calf stretch, hold!",
        "Right calf and Achilles hold!",
        count_type="hold_15s", default_duration_sec=19.0,
    ),
    _mv(
        "jr_quad_l", "sec3_stretching", ["jump_rope"],
        "왼쪽 허벅지 앞쪽·발등 스트레칭", "Left Quad & Top-Foot Stretch",
        "한 손으로 균형 잡거나 허리 대고, 왼발 발등을 뒤로 잡아 엉덩이 쪽으로 당겨 늘립니다!",
        "왼쪽 허벅지 당기기! Left quad!",
        "왼발 잡고 허벅지 늘리기! Pull left foot!",
        "왼발등을 잡고 엉덩이 쪽으로 당겨 앞 허벅지를 늘립니다! Grab left foot and stretch your quad!",
        "Balance tall, grab your left foot behind you, and pull gently! Hold!",
        "Standing left quadriceps and anterior tibialis stretch—keep knees aligned and hips neutral! Hold!",
        "왼쪽 앞허벅지 늘리기!",
        "왼다리 당기기! Left leg!",
        "왼발 잡기! Left quad!",
        "왼쪽 허벅지! Left quad stretch!",
        "Left quad stretch, hold!",
        "Standing left quad hold!",
        count_type="hold_10s", default_duration_sec=14.0,
    ),
    _mv(
        "jr_quad_r", "sec3_stretching", ["jump_rope"],
        "오른쪽 허벅지 앞쪽·발등 스트레칭", "Right Quad & Top-Foot Stretch",
        "반대쪽 오른발 발등을 뒤로 잡아 무릎을 모으고 허벅지 앞쪽과 발등을 늘려줍니다!",
        "오른쪽 허벅지 당기기! Right quad!",
        "오른발 잡고 허벅지 늘리기! Pull right foot!",
        "오른발등을 잡고 뒤로 당겨 앞 허벅지와 발등을 늘립니다! Switch to your right foot!",
        "Switch sides! Grab your right foot behind you and hold the balance!",
        "Standing right quadriceps stretch—tuck the pelvis slightly for deeper hip flexor release! Hold!",
        "오른쪽 앞허벅지 늘리기!",
        "오른다리 당기기! Right leg!",
        "오른발 잡기! Right quad!",
        "오른쪽 허벅지! Right quad stretch!",
        "Right quad stretch, hold!",
        "Standing right quad hold!",
        count_type="hold_10s", default_duration_sec=14.0,
    ),
    _mv(
        "jr_sit_ankle_roll", "sec3_stretching", ["jump_rope"],
        "앉아서 발목·발등·발가락 집중 풀기", "Seated Ankle & Toe Mobility",
        "자리에 앉아 발목을 천천히 크게 돌리고 발끝을 앞뒤로 쭉 펴며 발 피로를 풉니다! 시작!",
        "발목 발등 풀기! Ankle roll!",
        "앉아서 발목 크게 돌리기! Point and roll!",
        "앉아서 발목을 돌리고 발끝을 앞뒤로 쭉 펴줍니다! Point your toes and roll your ankles!",
        "Sit down, roll both ankles wide, and point and flex your toes! Ready, go!",
        "Seated plantarflexion and dorsiflexion—release foot arch and shin tension after jumping! Go!",
        "발목 발등 풀기, 시작!",
        "발목 풀기! Ankle!",
        "발끝 펴기! Point toes!",
        "발목 발등 풀기! Roll ankles!",
        "Ankle and toe stretch, go!",
        "Seated ankle and arch release, begin!",
        count_type="8count_x2", default_duration_sec=16.0,
    ),
    _mv(
        "jr_hamstring_reach", "sec3_stretching", ["jump_rope"],
        "다리 펴고 햄스트링·종아리 깊게 숙이기", "Deep Hamstring & Calf Fold",
        "두 다리를 앞으로 쭉 펴고 발끝을 몸 쪽으로 당긴 채 상체를 숙여 뒤쪽 근육을 깊게 늘립니다!",
        "다리 뒤쪽 늘리기! Reach toes!",
        "발끝 당기고 앞으로 숙이기! Pull toes, fold!",
        "발끝을 몸 쪽으로 당기고 앞으로 숙여 종아리와 허벅지 뒤쪽을 늘립니다! Pull toes back and hold!",
        "Extend both legs, flex toes toward you, reach forward, and hold deep!",
        "Seated hamstring and calf decompression—dorsiflex both feet to target the entire posterior chain! Hold!",
        "햄스트링·종아리 숙이기!",
        "숙이기! Reach toes!",
        "발끝 당겨 숙이기! Pull toes!",
        "뒤쪽 늘리기! Hamstring fold!",
        "Hamstring and calf fold, hold!",
        "Posterior chain forward fold, hold!",
        count_type="hold_15s", default_duration_sec=19.0,
    ),
    _mv(
        "jr_butterfly_hip", "sec3_stretching", ["jump_rope"],
        "나비자세 고관절·내전근 이완", "Butterfly Hip Stretch",
        "양 발바닥을 맞대고 무릎을 바닥으로 지긋이 내리며 고관절과 허벅지 안쪽을 이완합니다!",
        "나비자세 휴식! Butterfly!",
        "나비자세로 고관절 풀기! Butterfly hold!",
        "발바닥을 모으고 무릎을 지긋이 내려 고관절을 이완합니다! Hold butterfly stretch smoothly!",
        "Soles together in butterfly pose—let your knees sink low and relax!",
        "Static butterfly stretch—allow gravity and steady breathing to release the inner thighs! Hold!",
        "나비자세 유지!",
        "나비자세! Butterfly!",
        "고관절 풀기! Butterfly!",
        "나비자세 이완! Butterfly hold!",
        "Butterfly stretch, hold!",
        "Static butterfly hip release, hold!",
        count_type="hold_15s", default_duration_sec=19.0,
    ),
    _mv(
        "jr_straddle_stretch", "sec3_stretching", ["jump_rope"],
        "다리 벌려 좌·우·중앙 깊게 숙이기", "Straddle Left-Right-Center",
        "다리를 넓게 벌리고 왼쪽, 오른쪽, 중앙 순서로 깊게 숙여 하체 전체를 시원하게 늘립니다! 시작!",
        "다리 벌려 숙이기! Left, right!",
        "다리 벌려 좌우 숙이기! Left, right, center!",
        "다리를 넓게 벌려 왼쪽, 오른쪽, 가운데로 뻗어줍니다! Reach left, right, and center!",
        "Wide straddle! Reach left, reach right, and fold forward to the center! Ready, go!",
        "Full straddle sequence—sweep smoothly from left to right and finish in center flexion! Go!",
        "다리 벌려 숙이기, 시작!",
        "좌우 숙이기! Left, right!",
        "다리 벌리기! Straddle!",
        "좌우 중앙 숙이기! Straddle stretch!",
        "Straddle stretch sequence, go!",
        "Multi-angle straddle stretch, begin!",
        count_type="8count_x4", default_duration_sec=24.0,
    ),
    _mv(
        "jr_arm_forearm", "sec3_stretching", ["jump_rope"],
        "어깨·팔뚝·손목 이완 스트레칭", "Shoulder & Forearm Stretch",
        "한 팔을 가슴 앞으로 가로질러 당기고, 손목을 꺾어 팔뚝과 손목 피로를 풀어줍니다!",
        "팔 어깨 늘리기! Arm stretch!",
        "팔 당기고 손목 풀기! Stretch arms!",
        "팔을 가슴 앞으로 당겨 어깨와 팔뚝 근육을 풀어줍니다! Pull arm across and stretch!",
        "Cross one arm across your chest and stretch your shoulder and wrist! Switch and hold!",
        "Deltoid and forearm flexor release—relieve grip fatigue from continuous rope turning! Hold!",
        "어깨·손목 이완!",
        "팔 늘리기! Arm stretch!",
        "어깨 풀기! Cross arm!",
        "팔·손목 스트레칭! Arm stretch!",
        "Shoulder and wrist stretch, hold!",
        "Deltoid and forearm release, hold!",
        count_type="hold_10s", default_duration_sec=14.0,
    ),
    _mv(
        "jr_breathing_cool", "sec3_stretching", ["jump_rope"],
        "심호흡 및 줄넘기 준비 정렬", "Deep Breathing & Ready",
        "두 팔 크게 들어 숨 깊게 들이마시고... 천천히 내쉬면서 호흡을 정리합니다!",
        "심호흡 마무리! Breathe!",
        "숨 크게 들이마시고 내쉬기! Deep breath!",
        "코로 깊게 들이마시고 입으로 길게 내쉬며 호흡을 정리합니다! Big breath in and out!",
        "Stand tall! Take two deep relaxing breaths in and blow out smoothly!",
        "Parasympathetic recovery—slow nasal inhalation and full exhalation to stabilize heart rate!",
        "심호흡 마무리!",
        "심호흡! Breathe!",
        "숨고르기! Deep breath!",
        "심호흡 정리! Deep breathing!",
        "Deep breathing reset!",
        "Recovery breathing sequence!",
        count_type="breathing", default_duration_sec=13.0,
    ),
]


START_CUES: Dict[str, List[str]] = {
    "kr": [
        "전체 차렷! 부상 없이 다치지 않도록 지금부터 준비운동과 스트레칭을 시작하겠습니다.",
        "자, 모두 제자리 정렬! 온몸의 관절과 근육을 부드럽게 깨워주겠습니다. 시작!",
        "오늘도 즐겁고 힘차게! 몸풀기부터 구령에 맞춰 정확하게 따라해 주세요.",
    ],
    "en_1": [
        "모두 바르게 서세요! 다치지 않게 몸풀기 시작합니다! Ready, start!",
        "자, 신나게 몸풀기 시작할게요! Warm up! Let's go!",
    ],
    "en_2": [
        "모두 제자리! 지금부터 몸풀기 시작합니다! Warm up time! Ready, go!",
        "부상 없이 즐겁게 몸을 풀어봅시다! Let's stretch! Ready, go!",
    ],
    "en_3": [
        "모두 정렬! 다치지 않게 몸을 부드럽게 풀어줍니다! Let's warm up our bodies together!",
        "큰 소리로 구령 붙이며 준비운동 시작합니다! Loud voices and follow me, ready go!",
    ],
    "en_4": [
        "Attention everyone! Let's warm up our bodies safely and get ready! Ready, go!",
        "Line up tall! Time to stretch and activate our muscles! Follow my count!",
    ],
    "en_5": [
        "Fall in! Let's prime our joints, elevate core temperature, and mobilize safely—begin warm-up!",
        "Attention team! Focus on clean alignment, controlled breathing, and full range of motion!",
    ],
}

END_CUES: Dict[str, List[str]] = {
    "kr": [
        "수고하셨습니다! 호흡 가다듬고 물 한 잔 마신 뒤 다음 훈련을 대기하세요.",
        "몸풀기 완료! 바른 자세로 정렬해서 본 수련을 준비합니다.",
    ],
    "en_1": [
        "모두 아주 잘했습니다! 물 한 잔 마시고 대기하세요! Good job!",
        "몸풀기 끝! 바르게 앉아 대기합니다! Very good!",
    ],
    "en_2": [
        "수고했습니다! 물 마시고 바르게 대기하세요! Good job everyone!",
        "몸풀기 완료! 이제 본 수련 준비하세요! Well done!",
    ],
    "en_3": [
        "수고하셨습니다! 호흡 가다듬고 다음 훈련을 준비하세요! Awesome job, get ready!",
        "몸풀기 완료! 바른 자세로 정리하고 대기합니다! Great work everyone!",
    ],
    "en_4": [
        "Awesome job everyone! Catch your breath, grab some water, and get ready for the main session!",
        "Warm-up complete! Line up tall and stay focused for the next training!",
    ],
    "en_5": [
        "Excellent preparation! Heart rate primed and joints mobilized—hydrate briefly and transition to main training!",
        "Warm-up sequence complete! Maintain your focus and sharp posture for the main workout!",
    ],
}


def get_default_start_cue(sport_type: str, lang: str) -> str:
    lg = normalize_lang_code(lang)
    if sport_type == "jump_rope":
        jr_defaults = {
            "kr": "줄넘기 전 손목과 발목, 종아리를 다치지 않게 충분히 풀어주겠습니다! 음악줄넘기 준비운동 시작!",
            "en_1": "줄넘기 전 손목 발목 풀기 시작합니다! Jump rope warm up!",
            "en_2": "줄넘기 전에 손목, 발목, 종아리를 풀어줍니다! Jump rope warm up, ready go!",
            "en_3": "음악줄넘기 준비운동 시작! 손목, 발목, 다리를 충분히 풀어줍니다! Let's warm up for jump rope!",
            "en_4": "Jump rope warm-up starts now! Let's loosen our wrists, ankles, and calves! Ready, go!",
            "en_5": "Music jump rope preparation begins! Mobilize wrists, ankles, and calves for optimal elasticity!",
        }
        return jr_defaults.get(lg, jr_defaults["kr"])
    return START_CUES.get(lg, START_CUES["kr"])[0]


ROUTINE_PRESETS: Dict[str, Dict[str, Any]] = {
    # ── 합기도용 프리셋 ──
    "hk_standard": {
        "sport": "hapkido",
        "name_kr": "🥋 [기본 표준] 1.몸풀기 + 2.기초체력 + 3.스트레칭 (전체)",
        "description_kr": "대표 기본 코스: 기본몸풀기 14동작 + 스탠딩기초체력 12동작 + 기본스트레칭 17동작",
        "sections": ["sec1_warmup", "sec2_conditioning", "sec3_stretching"],
        "movement_ids": [
            m["id"] for m in MASTER_MOVEMENTS
            if "hapkido" in m["sports"] and m["section"] in ("sec1_warmup", "sec2_conditioning", "sec3_stretching")
        ],
        "default_tempo_bpm": 85,
    },
    "hk_full_opening": {
        "sport": "hapkido",
        "name_kr": "🫡 [정규 전체] 0.수련시작·경례 + 1~3 전 과정",
        "description_kr": "수련시작·복습·정렬·국기경례·묵념부터 몸풀기·기초체력·스트레칭까지 풀코스",
        "sections": ["sec0_opening", "sec1_warmup", "sec2_conditioning", "sec3_stretching"],
        "movement_ids": [
            m["id"] for m in MASTER_MOVEMENTS if "hapkido" in m["sports"]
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
            if "hapkido" in m["sports"] and m["section"] in ("sec1_warmup", "sec2_conditioning")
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

    @classmethod
    def get_movement_text(
        cls,
        mov: Dict[str, Any],
        lang: str,
        mode: str = "detailed",
    ) -> Tuple[str, str]:
        """6단계 언어 코드(kr, en_1~en_5)에 따라 동작 명칭과 사범 멘트를 추출."""
        lg = normalize_lang_code(lang)

        if lg == "kr":
            name = mov.get("name_kr") or mov.get("name_en") or ""
        elif lg in ("en_4", "en_5"):
            name = mov.get("name_en") or mov.get("name_kr") or ""
        else:
            n_kr = mov.get("name_kr", "")
            n_en = mov.get("name_en", "")
            name = f"{n_kr} ({n_en})" if (n_kr and n_en) else (n_kr or n_en)

        if mode == "detailed":
            cue = (
                mov.get(f"instruction_{lg}")
                or mov.get("instruction_en_3" if lg.startswith("en_") else "instruction_kr")
                or mov.get("instruction_mix" if lg == "en_1" else "")
                or mov.get("instruction_dual" if lg in ("en_2", "en_3") else "")
                or mov.get("instruction_en" if lg.startswith("en_") else "")
                or mov.get("desc_en" if lg in ("en_4", "en_5") else "")
                or mov.get("desc_kr")
                or mov.get("instruction_kr")
                or ""
            )
        else:
            cue = (
                mov.get(f"short_cue_{lg}")
                or mov.get("short_cue_en_3" if lg.startswith("en_") else "short_cue_kr")
                or mov.get("short_cue_kr")
                or mov.get(f"instruction_{lg}")
                or mov.get("instruction_kr")
                or ""
            )

        return str(name).strip(), str(cue).strip()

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
                if lg in ("en_4", "en_5"):
                    mov["name_en"] = clean_name
                else:
                    # "한글명 (영문명)" 형태면 한글명만 깔끔히 분리 저장
                    base_kr = re.sub(r"\s*\([^)]*\)\s*$", "", clean_name).strip()
                    mov["name_kr"] = base_kr or clean_name
        if new_cue is not None:
            clean_cue = new_cue.strip()
            key_prefix = "instruction" if mode == "detailed" else "short_cue"
            mov[f"{key_prefix}_{lg}"] = clean_cue

    @classmethod
    def build_timeline_events(cls, params: Dict[str, Any]) -> Dict[str, Any]:
        """초기 이벤트 시퀀스 및 메타데이터(section, movement_id, min_step_sec, wait_after_sec) 생성."""
        lg = normalize_lang_code(params.get("language", "kr"))
        mode = params.get("coaching_mode", "detailed")
        bpm = int(params.get("tempo_bpm", 85) or 85)
        signal_type = params.get("signal_type", "bell")
        trans_gap = float(params.get("transition_gap_sec", 0.8))
        sport_type = params.get("sport_type", "hapkido")
        include_start_end = bool(params.get("include_start_end", True))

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

        for m_idx, mov in enumerate(movement_list):
            if not mov.get("enabled", True):
                continue

            mov_id = mov.get("id", f"custom_{m_idx}")
            mov_sec = mov.get("section", "sec1_warmup")
            mov_name, coach_text = cls.get_movement_text(mov, lg, mode)
            count_type = mov.get("count_type", "8count_x2")
            wait_sec = float(mov.get("wait_after_sec", 0.0) or 0.0)

            # (1) 전환 신호음 (cue_only 시작/경례 구간은 신호음 생략 가능하나 일관성 위해 0번 섹션 제외)
            if mov_sec != "sec0_opening" and signal_type != "none":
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

            # (2) 사범 지도/안내 멘트
            if coach_text:
                coach_dur = max(1.8, len(coach_text) * (0.11 if lg == "kr" else 0.075))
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
                if count_type == "cue_only" and wait_sec > 0:
                    ev_coach["wait_after_sec"] = wait_sec
                events.append(ev_coach)
                curr_time += coach_dur + (wait_sec if count_type == "cue_only" else 0.4)

            # (3) 구령 생성
            if count_type != "cue_only":
                count_events, count_dur = cls._generate_count_events(
                    count_type=count_type,
                    lang=lg,
                    start_time=curr_time,
                    beat_interval=beat_interval,
                    section=mov_sec,
                    movement_id=mov_id,
                    movement_name=mov_name,
                )
                events.extend(count_events)
                curr_time += count_dur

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
            "language": lg,
            "coaching_mode": mode,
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
            dur = max(0.25, float(ev.get("duration", 0.8) or 0.8))
            ev_type = ev.get("type", "voice")
            wait_after = float(ev.get("wait_after_sec", 0.0) or 0.0)
            min_step = float(ev.get("min_step_sec", 0.0) or 0.0)

            ev["time"] = round(curr_t, 2)
            realigned.append(ev)

            if ev_type in ("voice", "count"):
                start_ms = int(curr_t * 1000)
                end_ms = int((curr_t + dur + 0.25) * 1000)
                duck_segments.append((start_ms, end_ms))

            if ev_type == "count":
                step = max(dur + 0.12, min_step)
                if wait_after > 0:
                    step = max(step, dur + wait_after)
                curr_t += step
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
    ) -> Tuple[List[Dict[str, Any]], float]:
        """6단계 언어 난이도 및 BPM에 맞춘 구령 이벤트 생성."""
        lg = normalize_lang_code(lang)
        use_en_count = lg in ("en_2", "en_3", "en_4", "en_5")
        c_events: List[Dict[str, Any]] = []
        t = start_time

        def _make_ev(
            ev_type: str,
            text: str,
            dur: float,
            min_step: float = 0.0,
            wait_after: float = 0.0,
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
            }
            if min_step > 0:
                d["min_step_sec"] = round(min_step, 3)
            if wait_after > 0:
                d["wait_after_sec"] = round(wait_after, 3)
            return d

        kr_8 = [
            ["하나", "둘", "셋", "넷", "다섯", "여섯", "일곱", "여덟"],
            ["둘", "둘", "셋", "넷", "다섯", "여섯", "일곱", "여덟"],
            ["셋", "둘", "셋", "넷", "다섯", "여섯", "일곱", "여덟"],
            ["넷", "둘", "셋", "넷", "다섯", "여섯", "일곱", "여덟"],
        ]
        en_8 = [
            ["One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight"],
            ["Two", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight"],
            ["Three", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight"],
            ["Four", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight"],
        ]

        if count_type == "8count_x2":
            sets = en_8[:2] if use_en_count else kr_8[:2]
            for s in sets:
                for w in s:
                    c_events.append(_make_ev("count", w, min(0.45, beat_interval * 0.75), min_step=beat_interval))
                    t += beat_interval

        elif count_type == "8count_x4":
            sets = en_8 if use_en_count else kr_8
            for s in sets:
                for w in s:
                    c_events.append(_make_ev("count", w, min(0.45, beat_interval * 0.75), min_step=beat_interval))
                    t += beat_interval

        elif count_type == "forward_back_8count":
            if lg == "kr":
                w_list = ["손바닥", "둘", "팔꿈치", "넷", "뒤로", "여섯", "일곱", "여덟"]
            elif lg == "en_1":
                w_list = ["손바닥", "둘", "팔꿈치", "넷", "Back", "여섯", "일곱", "여덟"]
            else:
                w_list = ["Hands", "Two", "Elbows", "Four", "Bend back", "Six", "Seven", "Eight"]
            for _ in range(2):
                for w in w_list:
                    c_events.append(_make_ev("count", w, min(0.5, beat_interval * 0.8), min_step=beat_interval))
                    t += beat_interval

        elif count_type in ("cadence_10reps", "reps_10"):
            cadence_step = max(0.32, min(0.55, beat_interval * 0.56))
            if use_en_count:
                base = ["One", "Two", "Three"]
                finals = ["One!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!", "Nine!", "Ten!"]
            else:
                base = ["하나", "둘", "셋"]
                finals = ["하나!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!", "아홉!", "열!"]
            for idx_r in range(10):
                for w in (base[0], base[1], base[2], finals[idx_r]):
                    c_events.append(_make_ev("count", w, 0.30, min_step=cadence_step))
                    t += cadence_step

        elif count_type == "reps_3x1":
            if use_en_count:
                words = ["One!", "Two!", "Three!", "One more!"]
            else:
                words = ["하나!", "둘!", "셋!", "한 번 완료!"]
            step = max(1.1, beat_interval * 1.6)
            for w in words:
                c_events.append(_make_ev("count", w, 0.7, min_step=step))
                t += step

        elif count_type == "single_rep_10":
            s_list = (
                ["One!", "Two!", "Three!", "Four!", "Five!", "Six!", "Seven!", "Eight!", "Nine!", "Ten!"]
                if use_en_count
                else ["하나!", "둘!", "셋!", "넷!", "다섯!", "여섯!", "일곱!", "여덟!", "아홉!", "열!"]
            )
            rep_step = max(1.5, beat_interval * 2.5)
            for w in s_list:
                c_events.append(_make_ev("count", w, 0.7, min_step=rep_step))
                t += rep_step

        elif count_type == "alternate_20reps":
            alt_list = (["Left", "Right"] * 10) if use_en_count else (["왼발", "오른발"] * 10)
            alt_step = max(0.45, beat_interval * 0.85)
            for w in alt_list:
                c_events.append(_make_ev("count", w, 0.35, min_step=alt_step))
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
            hold_sec = 30.0 if "30s" in count_type else (15.0 if "15s" in count_type else 10.0)
            pre_wait = max(3.0, hold_sec - 5.0)
            if lg == "kr":
                pre_cue = "호흡하며 천천히 유지합니다! 5초 전..."
                relax_cue = "바로!"
            elif lg in ("en_1", "en_2", "en_3"):
                pre_cue = "깊게 호흡하며 유지! Five seconds!"
                relax_cue = "바로! Relax!"
            else:
                pre_cue = "Keep breathing steadily... five seconds left!"
                relax_cue = "Relax!"
            c_events.append(_make_ev("voice", pre_cue, 1.6, wait_after=pre_wait))
            t += 1.6 + pre_wait
            for cn in ("4", "3", "2", "1"):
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
    """여러 준비운동 패턴(종목, 코스, 동작 목록, 난이도, 템포, BGM 포함) 저장/불러오기/삭제 관리자."""

    def __init__(self, patterns_dir: Optional[str] = None):
        self.patterns_dir = patterns_dir or os.path.join("projects", "warmup_patterns")
        os.makedirs(self.patterns_dir, exist_ok=True)

    def _safe_filename(self, name: str) -> str:
        clean = re.sub(r'[\\/:*?"<>|\r\n]+', "_", (name or "").strip()).strip(". ")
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
            if not fname.lower().endswith(".json"):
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
