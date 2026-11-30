import os
import sys
import uuid
import subprocess
import threading
import importlib.util
os.environ["COQUI_TOS_AGREED"] = "1"
os.environ["PYTORCH_ENABLE_MPS_FALLBACK"] = "1"
import tempfile
import traceback
import re
from pydub import AudioSegment
import utils.edge_tts_patch  # Microsoft Edge-TTS 2026 엔드포인트 및 날짜 파싱 전역 패치

class CoquiEngine:
    def __init__(self):
        self.tts = None
        self.device = "cpu"
        self.reference_wav = os.path.join("voice_samples", "instructor.wav")
        self.last_error = ""
        
    def set_voice(self, voice_name):
        if "남자" in voice_name:
            self.reference_wav = os.path.join("voice_samples", "male.wav")
        elif "여자" in voice_name:
            self.reference_wav = os.path.join("voice_samples", "female.wav")
        elif re.search(r"user(\d+)\.wav", voice_name):
            num = re.search(r"user(\d+)\.wav", voice_name).group(1)
            self.reference_wav = os.path.join("voice_samples", "Coqui", f"user{num}.wav")
        else:
            self.reference_wav = os.path.join("voice_samples", "instructor.wav")
        
    def load_model(self):
        if self.tts is None:
            try:
                import torch
                
                # Fix for transformers >= 4.41.0 compatibility with Coqui TTS
                import transformers
                if not hasattr(transformers, "BeamSearchScorer"):
                    transformers.BeamSearchScorer = object
                    
                from TTS.api import TTS
                
                if torch.cuda.is_available():
                    self.device = "cuda"
                else:
                    self.device = "cpu"
                    
                print(f"Loading Coqui XTTS v2 on {self.device}...")
                self.tts = TTS("tts_models/multilingual/multi-dataset/xtts_v2").to(self.device)
                print("Coqui Model loaded successfully!")
                return True
            except ImportError as e:
                self.last_error = (
                    "고성능 로컬 AI 런타임(torch / Coqui TTS)이 현재 배포 버전에 포함되어 있지 않습니다. "
                    f"'Edge-TTS (초고음질 온라인)' 엔진을 사용해 주세요. ({e})"
                )
                print("Coqui TTS 런타임 미포함:", e)
                return False
            except Exception as e:
                self.last_error = f"Coqui TTS 모델 로드 실패: {e}"
                print("Coqui TTS 로드 중 오류 발생:", e)
                return False
        return True

    def _split_text(self, text, max_len=150):
        # 1. $영어$ 태그를 기준으로 먼저 분할
        raw_chunks = re.split(r'(\$[^\$]+\$)', text)
        final_chunks = []
        
        for raw in raw_chunks:
            if not raw.strip():
                continue
                
            is_en = raw.startswith('$') and raw.endswith('$')
            if is_en:
                raw = raw.strip('$').strip()
                
            # 2. 내부 문장 분할 (딜레이 태그 포함)
            sub_chunks = re.split(r'(\[딜레이\s*\d+(?:\.\d+)?\s*초\]|[.?!]+(?:\s+)|\n+)', raw)
            sentences = []
            current = ""
            
            for chunk in sub_chunks:
                if re.match(r'^\[딜레이\s*\d+(?:\.\d+)?\s*초\]$', chunk):
                    if current.strip():
                        sentences.append(current.strip())
                        current = ""
                    sentences.append(chunk.strip())
                else:
                    current += chunk
                    if re.search(r'[.?!]+(?:\s+)|\n+', chunk):
                        if current.strip():
                            sentences.append(current.strip())
                        current = ""
                    
            if current.strip():
                sentences.append(current.strip())
                
            for s in sentences:
                if re.match(r'^\[딜레이\s*\d+(?:\.\d+)?\s*초\]$', s):
                    final_chunks.append(s)
                    continue
                    
                while len(s) > max_len:
                    split_idx = s.rfind(' ', 0, max_len)
                    if split_idx == -1:
                        split_idx = max_len
                    chunk_str = s[:split_idx].strip()
                    if chunk_str:
                        if is_en:
                            final_chunks.append(f"[EN]{chunk_str}[/EN]")
                        else:
                            final_chunks.append(chunk_str)
                    s = s[split_idx:].strip()
                if s:
                    if is_en:
                        final_chunks.append(f"[EN]{s}[/EN]")
                    else:
                        final_chunks.append(s)
                        
        return final_chunks

    def generate_audio(self, text, language="ko", speed=1.0):
        if not text.strip():
            return None
            
        if self.tts:
            try:
                ref_voice = self.reference_wav if os.path.exists(self.reference_wav) else None
                if not ref_voice:
                    self.last_error = f"참조 음성 파일({self.reference_wav})이 없습니다. 음성을 먼저 등록해 주세요."
                    print(f"경고: {self.reference_wav} 파일이 없습니다.")
                    return None

                chunks = self._split_text(text)
                combined_audio = AudioSegment.empty()
                silence = AudioSegment.silent(duration=250)
                
                for i, chunk in enumerate(chunks):
                    if not chunk.strip(): continue
                    
                    # 딜레이 태그 확인
                    delay_match = re.match(r'^\[딜레이\s*(\d+(?:\.\d+)?)\s*초\]$', chunk)
                    if delay_match:
                        delay_sec = float(delay_match.group(1))
                        print(f"[Coqui] 수동 딜레이 적용: {delay_sec}초")
                        combined_audio += AudioSegment.silent(duration=int(delay_sec * 1000))
                        continue
                        
                    chunk_lang_code = language
                    if chunk.startswith("[EN]") and chunk.endswith("[/EN]"):
                        chunk = chunk[4:-5].strip()
                        chunk_lang_code = "en"
                        print(f"[Coqui] 🇺🇸 영문 모드 전환 발동!")
                        
                    print(f"[Coqui] 청크 {i+1}/{len(chunks)} 처리 중 ({chunk_lang_code}): {chunk[:30]}...")
                    
                    temp_file = tempfile.NamedTemporaryFile(delete=False, suffix=".wav")
                    temp_path = temp_file.name
                    temp_file.close()
                    
                    # TTS 모델이 끝음을 잘라먹는 현상 방지
                    tts_text = chunk
                    if not re.search(r'[.?!,;\"\']$', tts_text):
                        tts_text += "."
                        
                    self.tts.tts_to_file(
                        text=tts_text,
                        speaker_wav=ref_voice,
                        language=chunk_lang_code,
                        file_path=temp_path
                    )
                    
                    segment = AudioSegment.from_file(temp_path)
                    
                    # 팝 노이즈 및 끊김 방지를 위해 미세한 페이드아웃 적용
                    if len(segment) > 50:
                        segment = segment.fade_out(30)
                        
                    combined_audio += segment + silence
                    os.remove(temp_path)
                
                if speed != 1.0:
                    combined_audio = combined_audio.speedup(playback_speed=speed)
                
                from pydub.effects import normalize, compress_dynamic_range
                
                # [자동 마스터링] 오디오 톤 및 볼륨 균일화
                print("[Coqui-TTS] 오디오 마스터링(컴프레션 및 노멀라이즈) 적용 중...")
                combined_audio = compress_dynamic_range(combined_audio)
                combined_audio = normalize(combined_audio)
                    
                print(f"[Coqui] 전체 생성 완료 (속도: {speed}x)")
                return combined_audio
            except Exception as e:
                print("오디오 생성 중 오류 발생:", e)
                return None
        return AudioSegment.silent(duration=1000)




class EdgeTTSEngine:
    """
    Microsoft Edge-TTS 기반 초고음질 온라인 음성 합성 엔진
    별도의 무거운 로컬 가중치 없이 즉시 자연스러운 한국어/다국어 음성 생성
    """
    VOICE_MAP = {
        "선히": "ko-KR-SunHiNeural",
        "인준": "ko-KR-InJoonNeural",
        "현수": "ko-KR-HyunsuMultilingualNeural",
        "jenny": "en-US-JennyNeural",
        "guy": "en-US-GuyNeural",
        "nanami": "ja-JP-NanamiNeural",
        "xiaoxiao": "zh-CN-XiaoxiaoNeural",
    }

    def __init__(self):
        self.current_voice = "ko-KR-SunHiNeural"
        self.last_error = ""

    def set_voice(self, voice_name):
        vn_lower = voice_name.lower()
        for k, v in self.VOICE_MAP.items():
            if k in vn_lower:
                self.current_voice = v
                return
        if "neural" in vn_lower:
            self.current_voice = voice_name
            return
        self.current_voice = "ko-KR-SunHiNeural"

    def load_model(self):
        self.last_error = ""
        return True

    def _split_text(self, text, max_len=150):
        # -1. 분리된 한글 자모 복원 자동 결합 (macOS ㅌㅔㅅㅡㅌㅡ 분리 현상 방어)
        from utils.hangul_composer import compose_hangul_jamo
        text = compose_hangul_jamo(text)

        # 0. 텍스트 사전 정제: 이모지(도복 🥋 등) 및 화살표 특수기호 완벽 제거
        text = re.sub(r'[\U00010000-\U0010ffff]|[\u2600-\u27bf]|[\u2300-\u23ff]|[\u2b50-\u2b55]|[\u203c-\u2049]', '', text)
        text = re.sub(r'->|➔|▶|=>|◀|<-', ' ', text)
        text = re.sub(r'\(\s*[A-Za-z\s]+\s*\)', '', text)
        text = re.sub(r'(\d+)\s*(?:타임스|타임즈|타임)\b', r'\1회', text)
        text = re.sub(r'무한\s*(?:리핏|리피트)\b', '무한 반복', text)
        text = re.sub(r'\b(?:리핏|리피트)\b', '반복', text)
        text = re.sub(r'레스트\s*타임\b', '휴식 시간', text)
        # 가운뎃점(·), 불릿, 슬래시(/) 등은 자연스러운 쉼(공백)으로 처리
        text = re.sub(r'[·•\/\\]', ' ', text)
        # & 기호 변환: 한글 문맥에서는 자연스럽게 '그리고', 영문 문맥에서는 'and'로 명확히 처리
        text = re.sub(r'([가-힣])\s*&\s*([가-힣])', r'\1 그리고 \2', text)
        text = re.sub(r'([가-힣])\s*&', r'\1 그리고 ', text)
        text = re.sub(r'&\s*([가-힣])', r' 그리고 \1', text)
        text = re.sub(r'([A-Za-z])\s*&\s*([A-Za-z])', r'\1 and \2', text)
        text = re.sub(r'\s*&\s*', ' 그리고 ', text)
        # 한글과 영단어 and가 붙어 발음이 꼬이는 현상 완벽 방어 ("점프and" -> "점프 그리고", "and발차기" -> "그리고 발차기")
        text = re.sub(r'([가-힣])\s*and\s*([가-힣])', r'\1 그리고 \2', text, flags=re.IGNORECASE)
        text = re.sub(r'([가-힣])\s*and\b', r'\1 그리고 ', text, flags=re.IGNORECASE)
        text = re.sub(r'\band\s*([가-힣])', r' 그리고 \1', text, flags=re.IGNORECASE)
        # 한국어 문맥에서 '3회'가 '셋'이나 '셋 회'로 어색하게 읽히는 현상 방지 (한자어 수사 '삼 회' 표준화)
        ko_count_map = {
            '1': '일', '2': '이', '3': '삼', '4': '사', '5': '오',
            '6': '육', '7': '칠', '8': '팔', '9': '구', '10': '십'
        }
        text = re.sub(r'(?<!\d)([1-9]|10)\s*회(?=(?:와|과|씩|로|를|는|만|도|에|의|후|\s|$|[.,!?;:\-\)]))', lambda m: f"{ko_count_map.get(m.group(1), m.group(1))} 회", text)
        text = re.sub(r'\s+', ' ', text).strip()

        # 1. $영어$ 태그를 최우선으로 확실하게 분리 (예: "안녕하세요$ hi$" -> ["안녕하세요", "$ hi$"])
        raw_chunks = re.split(r'(\$[^$]+\$)', text)
        tagged_chunks = []
        for raw in raw_chunks:
            if not raw.strip():
                continue
            if raw.startswith('$') and raw.endswith('$'):
                en_val = raw.strip('$').strip()
                if en_val:
                    tagged_chunks.append(f"[EN]{en_val}[/EN]")
            else:
                tagged_chunks.append(raw)

        # 2. 태그가 없는 일반 문장 중 영단어/영문장 스마트 감지 (숫자 접두 영문어구, 하이픈, 어포스트로피 포함)
        final_chunks = []
        pattern = r'(\[딜레이\s*\d+(?:\.\d+)?\s*초\]|(?:\d+\s+)?(?:[A-Za-z][A-Za-z0-9\'\"\?\!\.\-]*\s*)+(?:[A-Za-z\?\!]))'
        for chunk in tagged_chunks:
            if chunk.startswith("[EN]") and chunk.endswith("[/EN]"):
                final_chunks.append(chunk)
                continue

            # 영문 어구(숫자 접두 영문어구 포함, 예: 3 times, 1 round, Push-up, Ready... go!, Let's go!) 분할
            tokens = re.split(pattern, chunk)
            for tok in tokens:
                if not tok.strip():
                    continue
                if re.match(r'^\[딜레이\s*\d+(?:\.\d+)?\s*초\]$', tok):
                    final_chunks.append(tok.strip())
                elif re.search(r'[A-Za-z]{2,}', tok) and not re.search(r'[\uAC00-\uD7A3]', tok):
                    # 순수 영문(한글 미포함)인 경우 100% 미국 원어민 모드로 전환!
                    final_chunks.append(f"[EN]{tok.strip()}[/EN]")
                else:
                    # 한국어 문장 부호 단위 분할
                    sub_sents = re.split(r'([.?!]+(?:\s+)|\n+)', tok)
                    cur_ko = ""
                    for s in sub_sents:
                        cur_ko += s
                        if re.search(r'[.?!]+(?:\s+)|\n+', s):
                            if cur_ko.strip():
                                final_chunks.append(cur_ko.strip())
                                cur_ko = ""
                    if cur_ko.strip():
                        final_chunks.append(cur_ko.strip())

        # 3. 후처리: 발음 가능한 문자(한글/영문/숫자)가 없는 고립 기호 청크 정리 및 연속 [EN] 청크 병합
        cleaned_chunks = []
        for c in final_chunks:
            c_strip = c.strip()
            if not c_strip:
                continue
            if re.match(r'^\[딜레이\s*\d+(?:\.\d+)?\s*초\]$', c_strip):
                cleaned_chunks.append(c_strip)
                continue

            inner = c_strip[4:-5].strip() if (c_strip.startswith("[EN]") and c_strip.endswith("[/EN]")) else c_strip
            if not re.search(r'[A-Za-z0-9\uAC00-\uD7A3]', inner):
                # 발음 가능한 문자가 없는 기호 단독 청크는 앞선 청크에 자연스럽게 병합
                if cleaned_chunks and not cleaned_chunks[-1].startswith("[딜레이"):
                    if cleaned_chunks[-1].endswith("[/EN]"):
                        cleaned_chunks[-1] = cleaned_chunks[-1][:-5] + " " + inner + "[/EN]"
                    else:
                        cleaned_chunks[-1] += " " + inner
                continue

            # 연속된 [EN] 청크는 하나로 깔끔하게 병합하여 원어민 화자가 단숨에 읽도록 처리
            if cleaned_chunks and cleaned_chunks[-1].startswith("[EN]") and cleaned_chunks[-1].endswith("[/EN]") and c_strip.startswith("[EN]") and c_strip.endswith("[/EN]"):
                prev_text = cleaned_chunks[-1][4:-5].strip()
                curr_text = c_strip[4:-5].strip()
                cleaned_chunks[-1] = f"[EN]{prev_text} {curr_text}[/EN]"
            else:
                cleaned_chunks.append(c_strip)

        return cleaned_chunks

    def generate_audio(self, text, language="ko", speed=1.0):
        if not text.strip():
            return None
        self.last_error = ""
        try:
            import asyncio
            import io
            import edge_tts
            from pydub.effects import normalize, compress_dynamic_range

            chunks = self._split_text(text)
            combined_audio = AudioSegment.empty()
            silence = AudioSegment.silent(duration=100)  # 자연스러운 호흡 간격 (100ms)

            rate_percent = int((speed - 1.0) * 100)
            rate_str = f"+{rate_percent}%" if rate_percent >= 0 else f"{rate_percent}%"

            async def _synthesize_chunk(chunk_text, voice):
                # 발음 가능한 글자가 전혀 없으면 API 호출 생략
                if not re.search(r'[A-Za-z0-9\uAC00-\uD7A3]', chunk_text):
                    return AudioSegment.silent(duration=100)
                
                # 1. 대상 화자로 최대 4회 재시도 (429 Rate Limit 및 일시적 연결 지연 자동 극복)
                for attempt in range(4):
                    try:
                        communicate = edge_tts.Communicate(chunk_text, voice, rate=rate_str)
                        tmp_fp = os.path.join(tempfile.gettempdir(), f"tts_c_{uuid.uuid4().hex[:6]}.mp3")
                        await communicate.save(tmp_fp)
                        if os.path.exists(tmp_fp) and os.path.getsize(tmp_fp) > 100:
                            seg = AudioSegment.from_file(tmp_fp)
                            if os.path.exists(tmp_fp):
                                os.remove(tmp_fp)
                            return seg
                    except Exception as inner_e:
                        print(f"[Edge-TTS] 화자 '{voice}' 시도 {attempt+1}/4 실패 ({inner_e})")
                        if attempt < 3:
                            await asyncio.sleep(0.4 * (attempt + 1))

                # 2. 동일 성별 우선 안전 폴백 (남성 화자 실패 시 여성으로 넘어가지 않도록 남성 우선 재시도)
                is_male_voice = any(k in voice.lower() for k in ["injoon", "hyunsu", "guy", "male"])
                if is_male_voice:
                    fallback_voice = "ko-KR-HyunsuMultilingualNeural" if "injoon" in voice.lower() else "ko-KR-InJoonNeural"
                else:
                    fallback_voice = "ko-KR-SunHiNeural"

                if voice != fallback_voice:
                    print(f"[Edge-TTS] 화자 '{voice}' 최종 실패 -> 대체 화자({fallback_voice})로 안전 재시도")
                    for attempt in range(2):
                        try:
                            communicate = edge_tts.Communicate(chunk_text, fallback_voice, rate=rate_str)
                            tmp_fp = os.path.join(tempfile.gettempdir(), f"tts_fb_{uuid.uuid4().hex[:6]}.mp3")
                            await communicate.save(tmp_fp)
                            if os.path.exists(tmp_fp) and os.path.getsize(tmp_fp) > 100:
                                seg = AudioSegment.from_file(tmp_fp)
                                if os.path.exists(tmp_fp):
                                    os.remove(tmp_fp)
                                return seg
                        except Exception as fallback_e:
                            print(f"[Edge-TTS] 대체 화자 시도 {attempt+1}/2 실패 ({fallback_e})")
                            if attempt < 1:
                                await asyncio.sleep(0.4)

                # 3. Windows 로컬 SAPI 오프라인 폴백 (인터넷 단절 시에도 무음 방지)
                if sys.platform == "win32":
                    try:
                        import subprocess
                        tmp_sapi = os.path.join(tempfile.gettempdir(), f"tts_sapi_{uuid.uuid4().hex[:6]}.wav")
                        safe_txt = chunk_text.replace("'", " ").replace('"', ' ')
                        gender_hint = (
                            "try { $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::Male) } catch {}; "
                            if is_male_voice else ""
                        )
                        ps_cmd = (
                            "Add-Type -AssemblyName System.Speech; "
                            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                            f"{gender_hint}"
                            f"$s.SetOutputToWaveFile('{tmp_sapi}'); "
                            f"$s.Speak('{safe_txt}'); "
                            "$s.Dispose()"
                        )
                        subprocess.run(
                            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                            check=False, timeout=10,
                            creationflags=0x08000000 if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                        )
                        if os.path.exists(tmp_sapi) and os.path.getsize(tmp_sapi) > 300:
                            seg = AudioSegment.from_file(tmp_sapi)
                            if os.path.exists(tmp_sapi):
                                os.remove(tmp_sapi)
                            return seg
                    except Exception as sapi_err:
                        print(f"[Edge-TTS] SAPI fallback fail: {sapi_err}")

                return AudioSegment.silent(duration=100)

            for chunk in chunks:
                if not chunk.strip():
                    continue

                delay_match = re.match(r'^\[딜레이\s*(\d+(?:\.\d+)?)\s*초\]$', chunk)
                if delay_match:
                    sec = float(delay_match.group(1))
                    print(f"[Edge-TTS] 수동 딜레이 적용: {sec}초")
                    combined_audio += AudioSegment.silent(duration=int(sec * 1000))
                    continue

                voice = self.current_voice
                if chunk.startswith("[EN]") and chunk.endswith("[/EN]"):
                    chunk = chunk[4:-5].strip()
                    # 콩글리시 원천 차단: 어떤 기본 화자이든 영어는 100% 미국 본토 원어민 화자로 발음!
                    # 기본 화자가 남성이면 미국 남성 원어민(Guy), 여성이면 미국 여성 원어민(Jenny)
                    is_male = any(k in self.current_voice.lower() for k in ["injoon", "hyunsu", "guy", "male"])
                    voice = "en-US-GuyNeural" if is_male else "en-US-JennyNeural"
                    print(f"[Edge-TTS] 🇺🇸 100% 미국 본토 원어민 보이스로 발음: '{chunk}' -> {voice}")

                if not re.search(r'[.?!,;\"\']$', chunk):
                    chunk += "!" if len(chunk) <= 6 else "."

                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    loop = None

                if loop and loop.is_running():
                    import concurrent.futures
                    with concurrent.futures.ThreadPoolExecutor() as pool:
                        seg = pool.submit(asyncio.run, _synthesize_chunk(chunk, voice)).result()
                else:
                    seg = asyncio.run(_synthesize_chunk(chunk, voice))

                if seg and len(seg) > 50:
                    seg = seg.fade_out(20)
                if seg:
                    combined_audio += seg + silence

            if len(combined_audio) > 0:
                try:
                    combined_audio = compress_dynamic_range(combined_audio)
                    combined_audio = normalize(combined_audio)
                except Exception as ne:
                    print(f"[Edge-TTS] 마스터링 경고: {ne}")

            return combined_audio
        except Exception as e:
            self.last_error = f"Edge-TTS 음성 합성 오류: {e}"
            print("[Edge-TTS] 에러 발생:", e)
            traceback.print_exc()
            return None


class TTSEngine:
    """
    팩토리/프록시 클래스: UI에서 호출할 때 단일 인터페이스 유지 (지연 로딩 적용)
    시작 시에는 초경량 Edge-TTS만 즉시 로드하여 0.5초 이내에 쾌속 실행(Fast Launch)을 보장합니다.
    """
    def __init__(self):
        self.current_engine_name = "Edge-TTS (초고음질 온라인)"
        self._current_voice = ""
        self._saved_use_api = False
        self._saved_api_key = None
        self._saved_api_voice_selection = ""
        self._saved_custom_api_voice_id = None

        self._engine_factories = {
            "Edge-TTS (초고음질 온라인)": lambda: EdgeTTSEngine(),
            "Qwen3-TTS (0.6B)": lambda: self._create_qwen3("0.6B"),
            "Qwen3-TTS (1.7B)": lambda: self._create_qwen3("1.7B"),
            "Coqui XTTS v2": lambda: self._create_coqui(),
        }
        self._engine_instances = {}
        # 시작 시에는 기본 Edge-TTS만 즉시 인스턴스화
        self._engine_instances[self.current_engine_name] = EdgeTTSEngine()
        self.active_engine = self._engine_instances[self.current_engine_name]

        self._lock = threading.Lock()   # 동시 호출 방지 잠금장치
        self.is_busy = False             # 현재 생성 중인지 상태 플래그
        self.last_error = ""

    @staticmethod
    def check_engine_availability(engine_name: str) -> tuple[bool, str]:
        """Checks whether required runtime packages are installed for the selected engine."""
        if not engine_name or "Edge-TTS" in engine_name:
            return True, ""
        if "Qwen3" in engine_name:
            has_torch = importlib.util.find_spec("torch") is not None
            has_qwen = importlib.util.find_spec("qwen_tts") is not None
            if not (has_torch and has_qwen):
                return (
                    False,
                    "현재 배포 버전에는 고성능 PC 업그레이드용 로컬 AI 엔진(PyTorch / Qwen3-TTS)이 포함되어 있지 않습니다.\n"
                    "별도 설치 없이 즉시 사용 가능한 'Edge-TTS (초고음질 온라인)' 엔진을 사용해 주세요.",
                )
            return True, ""
        if "Coqui" in engine_name:
            has_torch = importlib.util.find_spec("torch") is not None
            has_tts = importlib.util.find_spec("TTS") is not None
            if not (has_torch and has_tts):
                return (
                    False,
                    "현재 배포 버전에는 고성능 PC 업그레이드용 로컬 AI 엔진(PyTorch / Coqui XTTS)이 포함되어 있지 않습니다.\n"
                    "별도 설치 없이 즉시 사용 가능한 'Edge-TTS (초고음질 온라인)' 엔진을 사용해 주세요.",
                )
            return True, ""
        return True, ""

    @staticmethod
    def is_dashscope_available() -> bool:
        """Checks whether Alibaba DashScope SDK is available."""
        return importlib.util.find_spec("dashscope") is not None

    def _create_qwen3(self, model_size):
        from core.qwen3_engine import Qwen3Engine
        engine = Qwen3Engine(model_size)
        if self._current_voice:
            engine.set_voice(self._current_voice)
        if hasattr(engine, 'use_api'):
            engine.use_api = self._saved_use_api
        if hasattr(engine, 'api_key'):
            engine.api_key = self._saved_api_key
        if hasattr(engine, 'api_voice_selection'):
            engine.api_voice_selection = self._saved_api_voice_selection
        if hasattr(engine, 'custom_api_voice_id'):
            engine.custom_api_voice_id = self._saved_custom_api_voice_id
        return engine

    def _create_coqui(self):
        engine = CoquiEngine()
        if self._current_voice:
            engine.set_voice(self._current_voice)
        return engine

    @property
    def engines(self):
        """호환성을 위한 프로퍼티"""
        return self._engine_instances

    def switch_engine(self, engine_name):
        if engine_name in self._engine_factories:
            self.current_engine_name = engine_name
            if engine_name not in self._engine_instances:
                print(f"[TTSEngine] 지연 로딩 초기화: {engine_name}")
                self._engine_instances[engine_name] = self._engine_factories[engine_name]()
            self.active_engine = self._engine_instances[engine_name]
            if self._current_voice:
                self.active_engine.set_voice(self._current_voice)
            return True
        return False
        
    def set_voice(self, voice_name):
        self._current_voice = voice_name
        for engine in self._engine_instances.values():
            engine.set_voice(voice_name)

    @property
    def use_api(self):
        return getattr(self.active_engine, 'use_api', False)

    @use_api.setter
    def use_api(self, val):
        self._saved_use_api = val
        for engine in self._engine_instances.values():
            if hasattr(engine, 'use_api'):
                engine.use_api = val

    @property
    def api_key(self):
        return getattr(self.active_engine, 'api_key', None)

    @api_key.setter
    def api_key(self, val):
        self._saved_api_key = val
        for engine in self._engine_instances.values():
            if hasattr(engine, 'api_key'):
                engine.api_key = val

    @property
    def api_voice_selection(self):
        return getattr(self.active_engine, 'api_voice_selection', "")

    @api_voice_selection.setter
    def api_voice_selection(self, val):
        self._saved_api_voice_selection = val
        for engine in self._engine_instances.values():
            if hasattr(engine, 'api_voice_selection'):
                engine.api_voice_selection = val

    @property
    def custom_api_voice_id(self):
        return getattr(self.active_engine, 'custom_api_voice_id', None)

    @custom_api_voice_id.setter
    def custom_api_voice_id(self, val):
        self._saved_custom_api_voice_id = val
        for engine in self._engine_instances.values():
            if hasattr(engine, 'custom_api_voice_id'):
                engine.custom_api_voice_id = val
            
    def load_model(self):
        res = self.active_engine.load_model()
        if not res:
            self.last_error = getattr(self.active_engine, 'last_error', '모델 로드에 실패했습니다.')
        return res
        
    def generate_audio(self, text, language="ko", speed=1.0):
        if self.is_busy:
            print("[TTSEngine] 경고: 이미 음성 생성 중입니다. 요청 무시됨.")
            self.last_error = "현재 다른 음성을 생성하고 있습니다. 잠시 후 다시 시도해 주세요."
            return None
        with self._lock:
            self.is_busy = True
            try:
                audio = self.active_engine.generate_audio(text, language, speed)
                if not audio:
                    self.last_error = getattr(self.active_engine, 'last_error', '오디오 생성에 실패했습니다.')
                return audio
            finally:
                self.is_busy = False
