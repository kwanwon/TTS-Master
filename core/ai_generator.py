import os
import re
import json
import copy
import zipfile
import urllib.request
import urllib.parse
import ssl
import tempfile
import xml.etree.ElementTree as ET
import traceback
from typing import Optional, Dict, List, Any
from openai import OpenAI


def _get_user_config_dir() -> str:
    user_dir = os.path.join(os.path.expanduser("~"), ".aimaster_tts")
    os.makedirs(user_dir, exist_ok=True)
    return user_dir


DEFAULT_AI_CONFIG: Dict[str, str] = {
    "AI_PROVIDER": "auto",  # "auto" (OpenAI if key exists, else Gemini) | "openai" | "gemini"
    "OPENAI_API_KEY": "",
    "OPENAI_BASE_URL": "https://api.openai.com/v1",
    "OPENAI_MODEL_FAST": "gpt-6-luna",
    "OPENAI_MODEL_MAIN": "gpt-6-luna",
    "OPENAI_MODEL_COMPLEX": "gpt-6.1-terra",
    "GEMINI_API_KEY": "",
    "GEMINI_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai/",
    "GEMINI_MODEL": "gemini-3.5-flash-lite",
    "GEMINI_MODEL_FAST": "gemini-3.5-flash-lite",
    "GEMINI_MODEL_MAIN": "gemini-3.5-flash-lite",
    "GEMINI_MODEL_COMPLEX": "gemini-helium",
    "GEMINI_MODEL_FALLBACK": "gemini-4-hydrogen",
}

_DEPRECATED_GEMINI_MODELS = {
    "gemini-3.1-flash-lite",
    "gemini-3.1-flash-lite-preview",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
}


def detect_key_provider(api_key: str) -> str:
    """Detects AI provider from API key prefix ('sk-' -> openai, else gemini)."""
    key = (api_key or "").strip()
    if key.startswith("sk-"):
        return "openai"
    return "gemini"


def has_any_ai_key(env_cfg: Optional[dict] = None) -> bool:
    """Returns True if either OPENAI_API_KEY or GEMINI_API_KEY is configured."""
    cfg = env_cfg if env_cfg is not None else load_ai_env()
    return bool(
        (cfg.get("OPENAI_API_KEY") or "").strip()
        or (cfg.get("GEMINI_API_KEY") or "").strip()
    )


def _compress_document_text(text: str, max_chars: int) -> str:
    """
    Compresses whitespace and decorative separator lines in reference documents
    while preserving 100% of substantive text to reduce input token usage.
    """
    if not text:
        return ""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    compact_lines: List[str] = []
    for raw_line in normalized.split("\n"):
        line = re.sub(r"[ \t]+", " ", raw_line).strip()
        if not line:
            continue
        if re.fullmatch(r"[-=_*~•·]{3,}", line):
            continue
        compact_lines.append(line)
    compact = "\n".join(compact_lines).strip()
    if max_chars > 0 and len(compact) > max_chars:
        return compact[:max_chars]
    return compact


def load_ai_env() -> dict:
    """
    Loads multi-provider AI configuration (OpenAI + Gemini + model tiers)
    from environment variables and .env files without hardcoding secrets.
    Priority: os.environ > ~/.aimaster_tts/.env > cwd/.env > base_dir/.env.
    """
    config: Dict[str, str] = {}
    for k in DEFAULT_AI_CONFIG:
        env_val = (os.environ.get(k) or "").strip()
        config[k] = env_val

    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates = [
        os.path.join(_get_user_config_dir(), ".env"),
        os.path.join(os.getcwd(), ".env"),
        os.path.join(base_dir, ".env"),
    ]
    seen_paths = set()

    for env_path in candidates:
        norm_path = os.path.abspath(env_path)
        if norm_path in seen_paths or not os.path.exists(norm_path):
            continue
        seen_paths.add(norm_path)
        try:
            with open(norm_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    if k in DEFAULT_AI_CONFIG and v and not config.get(k):
                        config[k] = v
        except Exception:
            continue

    explicit_gemini_model = config.get("GEMINI_MODEL", "")
    explicit_gemini_main = config.get("GEMINI_MODEL_MAIN", "")

    for k, default_val in DEFAULT_AI_CONFIG.items():
        if not config.get(k):
            config[k] = default_val

    # Auto-migrate deprecated/retired Gemini model IDs from legacy .env files
    for mk in ("GEMINI_MODEL", "GEMINI_MODEL_FAST", "GEMINI_MODEL_MAIN"):
        if config.get(mk, "") in _DEPRECATED_GEMINI_MODELS:
            config[mk] = DEFAULT_AI_CONFIG["GEMINI_MODEL"]

    # Mirror custom non-deprecated GEMINI_MODEL into GEMINI_MODEL_MAIN if not set separately
    if (
        explicit_gemini_model
        and explicit_gemini_model not in _DEPRECATED_GEMINI_MODELS
        and not explicit_gemini_main
    ):
        config["GEMINI_MODEL_MAIN"] = explicit_gemini_model

    return config


def load_gemini_env() -> dict:
    """Backward-compatible alias returning the full multi-provider AI env config."""
    return load_ai_env()


def _upsert_env_file(env_path: str, updates: Dict[str, Optional[str]]) -> None:
    """Updates key=value entries in a .env file in-place while preserving other lines."""
    clean_updates = {k: v for k, v in (updates or {}).items() if v is not None}
    if not clean_updates:
        return

    existing_lines: List[str] = []
    if os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                existing_lines = f.read().splitlines()
        except Exception:
            existing_lines = []

    new_lines: List[str] = []
    handled = set()
    for raw_line in existing_lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            new_lines.append(raw_line)
            continue
        k, _ = stripped.split("=", 1)
        k = k.strip()
        if k in clean_updates:
            handled.add(k)
            val = (clean_updates[k] or "").strip()
            if val:
                new_lines.append(f"{k}={val}")
            # If val == "", omit the line to clear the key cleanly
        else:
            new_lines.append(raw_line)

    for k, v in clean_updates.items():
        if k not in handled:
            val = (v or "").strip()
            if val:
                new_lines.append(f"{k}={val}")

    content = "\n".join(new_lines).rstrip("\n") + "\n"
    with open(env_path, "w", encoding="utf-8") as f:
        f.write(content)
    try:
        os.chmod(env_path, 0o600)
    except Exception:
        pass


def save_ai_env_keys(
    openai_api_key: Optional[str] = None,
    gemini_api_key: Optional[str] = None,
    extra_vars: Optional[Dict[str, str]] = None,
) -> None:
    """
    Safely upserts OpenAI / Gemini API keys and model env vars into
    ~/.aimaster_tts/.env and local workspace .env without wiping other entries.
    """
    updates: Dict[str, Optional[str]] = {}
    if openai_api_key is not None:
        updates["OPENAI_API_KEY"] = openai_api_key.strip()
    if gemini_api_key is not None:
        updates["GEMINI_API_KEY"] = gemini_api_key.strip()
    if extra_vars:
        for k, v in extra_vars.items():
            if k and v is not None:
                updates[k.strip()] = str(v).strip()

    if not updates:
        return

    user_env = os.path.join(_get_user_config_dir(), ".env")
    try:
        _upsert_env_file(user_env, updates)
    except Exception:
        pass

    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    local_env = os.path.join(base_dir, ".env")
    try:
        if os.access(base_dir, os.W_OK):
            _upsert_env_file(local_env, updates)
    except Exception:
        pass

    for k, v in updates.items():
        if v:
            os.environ[k] = v
        elif k in os.environ:
            os.environ.pop(k, None)


def save_gemini_api_key(api_key: str, model: Optional[str] = None):
    """Saves the Gemini API key safely without overwriting OpenAI keys or other .env entries."""
    api_key = (api_key or "").strip()
    if not api_key:
        return
    effective_model = (model or "").strip()
    if not effective_model or effective_model in _DEPRECATED_GEMINI_MODELS:
        effective_model = DEFAULT_AI_CONFIG["GEMINI_MODEL"]
    save_ai_env_keys(
        gemini_api_key=api_key,
        extra_vars={
            "GEMINI_MODEL": effective_model,
            "GEMINI_BASE_URL": DEFAULT_AI_CONFIG["GEMINI_BASE_URL"],
        },
    )


def load_common_settings() -> dict:
    """
    Loads shared program-wide settings (API key status, Google Drive link,
    reference file path, common dojo/training notes).
    """
    default_data = {
        "gdrive_url": "",
        "plan_file_path": "",
        "common_info": "",
        "dashscope_api_key": "",
    }
    settings_path = os.path.join(_get_user_config_dir(), "common_ai_settings.json")
    if os.path.exists(settings_path):
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    default_data.update(loaded)
        except Exception:
            pass
    return default_data


def save_common_settings(data: dict):
    """Saves shared program-wide settings to ~/.aimaster_tts/common_ai_settings.json."""
    settings_path = os.path.join(_get_user_config_dir(), "common_ai_settings.json")
    try:
        current = load_common_settings()
        current.update(data or {})
        with open(settings_path, "w", encoding="utf-8") as f:
            json.dump(current, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def extract_requested_circuit_combo_count(text: str) -> Optional[int]:
    """
    Extracts explicitly requested combo count from user prompt.
    E.g.:
      - "1콤보에서 3콤보까지만" -> 3
      - "1번부터 3번 콤보까지" -> 3
      - "1부터 3번까지", "1에서 3까지" -> 3
      - "1~3번 콤보", "1-3번", "1번 ~ 3번" -> 3
      - "1번 콤보, 2번 콤보, 3번 콤보" -> 3
      - "3개 콤보", "3콤보", "3개 세트", "3세트", "총 3개 콤보" -> 3
      - "콤보 1부터 3까지", "콤보 1에서 3까지" -> 3
    Returns integer between 1 and 10, or None if not explicitly specified.
    """
    if not text:
        return None
    cleaned = text.strip()

    # 1. 범위 표현:
    # "1콤보에서 3콤보까지만", "1번부터 3번 콤보까지", "1부터 3번까지", "1~3번", "1 - 3번 콤보", "1번 ~ 3번 콤보", "1번 내지 3번"
    m = re.search(r"(?:1\s*(?:번)?\s*(?:콤보|세트)?\s*(?:부터|에서|내지|~|-)\s*(\d+)\s*(?:번)?\s*(?:콤보|세트)?(?:\s*까지만|\s*까지)?)", cleaned)
    if m:
        val = int(m.group(1))
        if 1 <= val <= 10:
            return val

    # 2. "콤보 1부터 3까지", "콤보 1에서 3까지", "세트 1~3", "콤보 1~3"
    m = re.search(r"(?:콤보|세트)\s*1\s*(?:부터|에서|내지|~|-)\s*(\d+)", cleaned)
    if m:
        val = int(m.group(1))
        if 1 <= val <= 10:
            return val

    # 3. 나열형: "1번, 2번, 3번", "1번 콤보, 2번 콤보, 3번 콤보"
    numbered_matches = re.findall(r"(\d+)\s*번\s*(?:콤보|세트)?", cleaned)
    if len(numbered_matches) >= 2:
        nums = [int(n) for n in numbered_matches]
        if nums == list(range(1, max(nums) + 1)) and 1 <= max(nums) <= 10:
            return max(nums)

    # 4. 단독 개수: "3개 콤보", "3콤보", "3개 세트", "3세트", "총 3개 콤보", "3콤보만", "3개만"
    # 단, "1콤보에서" 처럼 "에서", "부터", "~", "-"가 뒤따르는 경우는 단독 개수로 오인하지 않도록 방어
    m = re.search(r"(\d+)\s*(?:개\s*콤보|콤보|개\s*세트|세트)(?!\s*(?:에서|부터|내지|~|-))", cleaned)
    if m:
        val = int(m.group(1))
        if 1 <= val <= 10:
            return val

    return None


def count_combos_in_edited_text(text: str) -> int:
    """
    Counts the number of combos present in user's edited moves text.
    """
    if not text:
        return 4
    matches = re.findall(r"(?:^|\n)\s*(?:\[?\d+\s*세트\]?|\d+\s*번\s*(?:콤보|세트)?|콤보\s*\d+)", text)
    count = len(matches)
    if 1 <= count <= 10:
        return count
    return 4


def extract_text_from_file(file_path: str) -> str:
    """
    Extracts plain text from .txt, .md, .csv, .json, or .docx files
    using standard libraries so it works reliably inside frozen app bundles.
    """
    if not file_path or not os.path.exists(file_path):
        return ""

    ext = os.path.splitext(file_path)[1].lower()
    try:
        if ext == ".docx":
            with zipfile.ZipFile(file_path) as zf:
                xml_content = zf.read("word/document.xml")
            tree = ET.fromstring(xml_content)
            paragraphs = []
            for p in tree.iter():
                if p.tag.endswith("}p"):
                    texts = [t.text for t in p.iter() if t.tag.endswith("}t") and t.text]
                    if texts:
                        paragraphs.append("".join(texts))
            return "\n".join(paragraphs).strip()
        else:
            for enc in ("utf-8", "utf-8-sig", "cp949", "euc-kr"):
                try:
                    with open(file_path, "r", encoding=enc) as f:
                        return f.read().strip()
                except UnicodeDecodeError:
                    continue
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                return f.read().strip()
    except Exception as e:
        return f"[파일 읽기 오류: {str(e)}]"


def fetch_text_from_url(url: str) -> str:
    """
    Fetches text content from a Google Docs link, Google Sheets link,
    Google Drive shared file link, or general web URL.
    """
    url = (url or "").strip()
    if not url:
        return ""

    download_url = url
    is_binary_doc = False

    # 1. Google Docs: https://docs.google.com/document/d/{ID}/...
    doc_match = re.search(r"docs\.google\.com/document/d/([a-zA-Z0-9_-]+)", url)
    if doc_match:
        doc_id = doc_match.group(1)
        download_url = f"https://docs.google.com/document/d/{doc_id}/export?format=txt"

    # 2. Google Sheets: https://docs.google.com/spreadsheets/d/{ID}/...
    sheet_match = re.search(r"docs\.google\.com/spreadsheets/d/([a-zA-Z0-9_-]+)", url)
    if sheet_match:
        sheet_id = sheet_match.group(1)
        download_url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv"

    # 3. Google Drive file: https://drive.google.com/file/d/{ID}/... or ?id={ID}
    drive_match = re.search(r"drive\.google\.com/file/d/([a-zA-Z0-9_-]+)", url)
    if not drive_match:
        drive_match = re.search(r"drive\.google\.com/open\?id=([a-zA-Z0-9_-]+)", url)
    if drive_match:
        file_id = drive_match.group(1)
        download_url = f"https://drive.google.com/uc?export=download&id={file_id}"
        is_binary_doc = True

    try:
        ctx = ssl.create_default_context()
        try:
            import certifi
            ctx.load_verify_locations(certifi.where())
        except Exception:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE

        req = urllib.request.Request(
            download_url,
            headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
            }
        )
        with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:
            max_fetch_bytes = 2 * 1024 * 1024
            raw_bytes = resp.read(max_fetch_bytes + 1)
            if len(raw_bytes) > max_fetch_bytes:
                raw_bytes = raw_bytes[:max_fetch_bytes]
            content_type = resp.headers.get("Content-Type", "").lower()

        # Check if downloaded bytes are a ZIP (.docx)
        if raw_bytes[:4] == b"PK\x03\x04":
            with tempfile.NamedTemporaryFile(delete=False, suffix=".docx") as tmp:
                tmp.write(raw_bytes)
                tmp_path = tmp.name
            try:
                return extract_text_from_file(tmp_path)
            finally:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)

        # Decode text
        decoded = ""
        for enc in ("utf-8", "utf-8-sig", "cp949", "euc-kr"):
            try:
                decoded = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if not decoded:
            decoded = raw_bytes.decode("utf-8", errors="ignore")

        # If HTML page, strip tags cleanly
        if "<html" in decoded.lower() or "<!doctype html" in decoded.lower() or "text/html" in content_type:
            decoded = re.sub(r"<script[\s\S]*?</script>", " ", decoded, flags=re.IGNORECASE)
            decoded = re.sub(r"<style[\s\S]*?</style>", " ", decoded, flags=re.IGNORECASE)
            decoded = re.sub(r"<[^>]+>", "\n", decoded)
            decoded = re.sub(r"\n\s*\n+", "\n", decoded)

        return decoded.strip()
    except Exception as e:
        return f"[링크 불러오기 오류: {str(e)} (구글 드라이브/문서의 공유 설정이 '링크가 있는 모든 사용자에게 공개'인지 확인해 주세요)]"


class AIGenerator:
    def __init__(
        self,
        api_key: str = "",
        openai_api_key: str = "",
        gemini_api_key: str = "",
    ):
        self.env_config = load_ai_env()
        self._explicit_single_mode = False

        single_key = (api_key or "").strip()
        explicit_oa = (openai_api_key or "").strip()
        explicit_gm = (gemini_api_key or "").strip()

        if single_key and not explicit_oa and not explicit_gm:
            self._explicit_single_mode = True
            if detect_key_provider(single_key) == "openai":
                oa_key, gm_key = single_key, ""
            else:
                oa_key, gm_key = "", single_key
        elif explicit_oa or explicit_gm:
            self._explicit_single_mode = True
            oa_key, gm_key = explicit_oa, explicit_gm
        else:
            oa_key = (self.env_config.get("OPENAI_API_KEY") or "").strip()
            gm_key = (self.env_config.get("GEMINI_API_KEY") or "").strip()

        self.last_used_provider = ""
        self.last_used_model = ""
        self._build_clients(oa_key, gm_key)

    def _build_clients(self, openai_key: str, gemini_key: str) -> None:
        oa_base = self.env_config.get("OPENAI_BASE_URL", DEFAULT_AI_CONFIG["OPENAI_BASE_URL"])
        gm_base = self.env_config.get("GEMINI_BASE_URL", DEFAULT_AI_CONFIG["GEMINI_BASE_URL"])

        self.openai_client = (
            OpenAI(api_key=openai_key, base_url=oa_base, timeout=40.0)
            if openai_key else None
        )
        self.gemini_client = (
            OpenAI(api_key=gemini_key, base_url=gm_base, timeout=40.0)
            if gemini_key else None
        )

        pref = (self.env_config.get("AI_PROVIDER") or "auto").strip().lower()
        if pref == "gemini" and self.gemini_client:
            self.primary_provider = "gemini"
        elif pref == "openai" and self.openai_client:
            self.primary_provider = "openai"
        elif self.openai_client:
            self.primary_provider = "openai"
        elif self.gemini_client:
            self.primary_provider = "gemini"
        else:
            self.primary_provider = "openai"

        if self.primary_provider == "openai":
            self.client = self.openai_client
            self.base_url = oa_base
            self.model = self.env_config.get("OPENAI_MODEL_MAIN", DEFAULT_AI_CONFIG["OPENAI_MODEL_MAIN"])
        else:
            self.client = self.gemini_client
            self.base_url = gm_base
            self.model = self.env_config.get("GEMINI_MODEL_MAIN", DEFAULT_AI_CONFIG["GEMINI_MODEL_MAIN"])

    def get_active_summary(self) -> str:
        """Returns a concise summary of active primary/complex/backup models."""
        if self.primary_provider == "openai" and self.openai_client:
            m_main = self.env_config.get("OPENAI_MODEL_MAIN", DEFAULT_AI_CONFIG["OPENAI_MODEL_MAIN"])
            m_cx = self.env_config.get("OPENAI_MODEL_COMPLEX", DEFAULT_AI_CONFIG["OPENAI_MODEL_COMPLEX"])
            backup = " · 백업 Gemini" if self.gemini_client else ""
            return f"OpenAI (주력 {m_main} · 고난도 {m_cx}{backup})"
        if self.gemini_client:
            m_main = self.env_config.get("GEMINI_MODEL_MAIN", DEFAULT_AI_CONFIG["GEMINI_MODEL_MAIN"])
            m_cx = self.env_config.get("GEMINI_MODEL_COMPLEX", DEFAULT_AI_CONFIG["GEMINI_MODEL_COMPLEX"])
            return f"Gemini (주력 {m_main} · 고난도 {m_cx})"
        return "API 키 미설정"

    def _ensure_client(self) -> bool:
        if self.openai_client or self.gemini_client:
            return True
        if self._explicit_single_mode:
            return False
        self.env_config = load_ai_env()
        oa_key = (self.env_config.get("OPENAI_API_KEY") or "").strip()
        gm_key = (self.env_config.get("GEMINI_API_KEY") or "").strip()
        if oa_key or gm_key:
            self._build_clients(oa_key, gm_key)
            return True
        return False

    def set_api_key(self, api_key: str):
        api_key = (api_key or "").strip()
        if not api_key:
            return
        if detect_key_provider(api_key) == "openai":
            save_ai_env_keys(openai_api_key=api_key)
        else:
            save_ai_env_keys(gemini_api_key=api_key)
        self.env_config = load_ai_env()
        self._explicit_single_mode = False
        self._build_clients(
            (self.env_config.get("OPENAI_API_KEY") or "").strip(),
            (self.env_config.get("GEMINI_API_KEY") or "").strip(),
        )

    def test_connection(self) -> tuple:
        """Tests if the configured AI API key and active model respond properly."""
        try:
            res = self._call_llm(
                "Say OK",
                "OK",
                max_tokens=16,
                temperature=0.1,
                tier="fast",
                reasoning_effort="none",
            )
            prov = (self.last_used_provider or self.primary_provider).upper()
            mdl = self.last_used_model or self.model
            return True, f"연결 성공! ({prov} · {mdl}, 응답: {res[:20]})"
        except Exception as e:
            return False, f"연결 실패: {str(e)}"

    @staticmethod
    def _is_openai_reasoning_family(model_id: str) -> bool:
        m = (model_id or "").strip().lower()
        return m.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))

    def _build_route_plan(self, tier: str = "main") -> List[tuple]:
        cfg = self.env_config
        oa_fast = cfg.get("OPENAI_MODEL_FAST", DEFAULT_AI_CONFIG["OPENAI_MODEL_FAST"])
        oa_main = cfg.get("OPENAI_MODEL_MAIN", DEFAULT_AI_CONFIG["OPENAI_MODEL_MAIN"])
        oa_cx = cfg.get("OPENAI_MODEL_COMPLEX", DEFAULT_AI_CONFIG["OPENAI_MODEL_COMPLEX"])
        gm_fast = cfg.get("GEMINI_MODEL_FAST", DEFAULT_AI_CONFIG["GEMINI_MODEL_FAST"])
        gm_main = cfg.get("GEMINI_MODEL_MAIN", DEFAULT_AI_CONFIG["GEMINI_MODEL_MAIN"])
        gm_cx = cfg.get("GEMINI_MODEL_COMPLEX", DEFAULT_AI_CONFIG["GEMINI_MODEL_COMPLEX"])
        gm_fb = cfg.get("GEMINI_MODEL_FALLBACK", DEFAULT_AI_CONFIG["GEMINI_MODEL_FALLBACK"])

        raw_plan: List[tuple] = []
        if self.primary_provider == "openai" and self.openai_client:
            if tier == "fast":
                raw_plan.extend([("openai", oa_fast), ("openai", oa_main)])
                if self.gemini_client:
                    raw_plan.append(("gemini", gm_fast))
            elif tier == "complex":
                raw_plan.append(("openai", oa_cx))
                if self.gemini_client:
                    raw_plan.append(("gemini", gm_cx))
                raw_plan.append(("openai", oa_main))
                if self.gemini_client:
                    raw_plan.append(("gemini", gm_fb))
            else:  # "main"
                raw_plan.extend([("openai", oa_main), ("openai", oa_cx)])
                if self.gemini_client:
                    raw_plan.append(("gemini", gm_main))
        elif self.gemini_client:
            if tier == "fast":
                raw_plan.extend([("gemini", gm_fast), ("gemini", gm_main), ("gemini", gm_fb)])
            elif tier == "complex":
                raw_plan.extend([("gemini", gm_cx), ("gemini", gm_fb), ("gemini", gm_main)])
            else:  # "main"
                raw_plan.extend([("gemini", gm_main), ("gemini", gm_cx), ("gemini", gm_fb)])

        deduped: List[tuple] = []
        seen = set()
        for item in raw_plan:
            if item[1] and item not in seen:
                seen.add(item)
                deduped.append(item)
        return deduped

    def _build_chat_kwargs(
        self,
        provider: str,
        model: str,
        system_prompt: str,
        user_message: str,
        max_tokens: int,
        temperature: float,
        response_format: Optional[dict],
        reasoning_effort: str,
    ) -> dict:
        kwargs: Dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
        }
        eff = (reasoning_effort or "none").strip().lower()

        if provider == "openai" and self._is_openai_reasoning_family(model):
            kwargs["reasoning_effort"] = eff
            if eff == "none":
                kwargs["max_completion_tokens"] = max_tokens
                kwargs["temperature"] = temperature
            else:
                # OpenAI reasoning models reject non-default temperature when reasoning is active
                kwargs["max_completion_tokens"] = max_tokens + 1024
        elif provider == "gemini":
            kwargs["reasoning_effort"] = eff
            kwargs["temperature"] = temperature
            # Add headroom when reasoning is active so thinking tokens never starve output
            kwargs["max_tokens"] = (max_tokens + 1024) if eff != "none" else max_tokens
        else:
            kwargs["max_tokens"] = max_tokens
            kwargs["temperature"] = temperature

        if response_format:
            kwargs["response_format"] = response_format
        return kwargs

    def _call_llm(
        self,
        system_prompt: str,
        user_message: str,
        max_tokens: int = 1600,
        temperature: float = 0.55,
        response_format: Optional[dict] = None,
        tier: str = "main",
        reasoning_effort: str = "none",
    ) -> str:
        if not self._ensure_client():
            raise RuntimeError(
                "AI API 키(OpenAI 또는 Gemini)가 설정되지 않았습니다. "
                "상단 [⚙️ AI·수련자료 통합 설정]에서 API 키를 입력해 주세요."
            )

        route_plan = self._build_route_plan(tier)
        last_err = None

        for provider, model in route_plan:
            client = self.openai_client if provider == "openai" else self.gemini_client
            if client is None:
                continue

            kwargs = self._build_chat_kwargs(
                provider=provider,
                model=model,
                system_prompt=system_prompt,
                user_message=user_message,
                max_tokens=max_tokens,
                temperature=temperature,
                response_format=response_format,
                reasoning_effort=reasoning_effort,
            )

            try:
                response = client.chat.completions.create(**kwargs)
                content = response.choices[0].message.content
                if content:
                    self.last_used_provider = provider
                    self.last_used_model = model
                    return content.strip()
            except Exception as e:
                last_err = e
                # Retry once dropping optional params if rejected by a fallback model
                retry_kw = dict(kwargs)
                dropped = False
                if "reasoning_effort" in retry_kw:
                    retry_kw.pop("reasoning_effort", None)
                    if provider == "openai" and self._is_openai_reasoning_family(model):
                        retry_kw.pop("temperature", None)
                    dropped = True
                if response_format and "response_format" in retry_kw:
                    retry_kw.pop("response_format", None)
                    dropped = True
                if dropped:
                    try:
                        response = client.chat.completions.create(**retry_kw)
                        content = response.choices[0].message.content
                        if content:
                            self.last_used_provider = provider
                            self.last_used_model = model
                            return content.strip()
                    except Exception as e2:
                        last_err = e2
                continue

        raise RuntimeError(f"AI 호출 오류: {str(last_err)}")

    @staticmethod
    def _get_easy_conversational_english_guide(lang_mode: str) -> str:
        """
        Returns instructions for natural, easy, everyday conversational coaching English
        used in real gym/dojo workouts (avoiding textbook/stiff vocabulary).
        """
        common_vocab_guide = """[생생하고 쉬운 현장 생활/운동 영어 지침 - 매우 중요!]
- 딱딱한 교과서식 영어나 어려운 단어(Execute, Perform, Subsequent, Maintain, Recuperate 등)는 절대 쓰지 마세요!
- 실제 체육관 현장에서 원어민 코치가 아이들·수련생들과 호흡하며 일상적으로 자주 쓰는 **쉽고 직관적인 생활형·대화형 코칭 영어**를 사용하세요.
- 동작과 횟수를 수련생이 귀로 듣자마자 바로 몸이 반응할 수 있게 짧고 리듬감 있게 말하세요:
  • 팔굽혀펴기 2회 ➔ "Two pushups! Down and up!" 또는 "Two pushups, get right back up!"
  • 빠른 발차기 5회 ➔ "Five fast kicks! Kick, kick, kick!" 또는 "Five quick kicks, let's go!"
  • 버피 2회 ➔ "Two burpees! Jump up high!"
  • 스쿼트 점프 3회(쪼그려 점프) ➔ "Three squat jumps! Jump high!"
  • 무릎 점프 2회 ➔ "Two high knee jumps! Knees up!"
  • 나래차기 ➔ "Double kicks! Fast feet!"
  • 전방 회전낙법 후 신속히 일어나기 ➔ "Front roll breakfall, stand up quick!" 또는 "Roll forward and get right up!"
  • 후방 회전낙법 후 일어나기 ➔ "Back roll breakfall, stand up fast!"
  • 앞발 컷트 후 상단 발차기 ➔ "Front foot cut, then high kick! Nice!"
  • 백스텝 후 뒤차기 ➔ "Step back and back kick! Let's go!"
  • 자연스러운 연결/격려 추임새: "Let's go!", "Keep moving!", "Nice and fast!", "Don't stop!", "You got this!\""""

        mode_specific = {
            "kr": (
                "한국어 전용 모드입니다. 영어 없이 힘차고 명확한 한국어 사범 동작 지시로만 작성하세요.\n"
                "예시: '팔굽혀펴기 2회 후 빠른 발차기 5회, 버피 2회! 신속하게 다음 동작으로 연결!'"
            ),
            "mix_kids": (
                "한국어 동작 설명 + 쉽고 명확한 현장 생활 영어 동작 구령(1:1 매칭) 모드입니다.\n"
                "반드시 '한국어 동작 설명! - 쉬운 현장 영어 동작 구령!' 형식으로 작성하세요.\n"
                "예시: '팔굽혀펴기 2회 후 빠른 발차기 5회와 버피 2회! - Two pushups! Five fast kicks! Two burpees!'"
            ),
            "dual_step": (
                "한국어 동작 요약 + 자연스러운 코칭 영어 연결 모드입니다.\n"
                "반드시 '한국어 동작 요약! - 대화형 코칭 영어!' 형식으로 작성하세요.\n"
                "예시: '팔굽혀펴기 2회 후 빠른 발차기 5연타, 버피 2회 연결! - Down for two pushups, up fast for five quick kicks, then two burpees!'"
            ),
            "en_advanced": (
                "100% 원어민 코치의 자연스러운 실전 영어(Full English) 모드입니다. 한글 없이 영어로만 작성하세요.\n"
                "예시: 'Give me two pushups, jump up fast for five quick kicks, and finish with two burpees!'"
            ),
        }.get(lang_mode, "")

        return (
            f"{common_vocab_guide}\n\n[선택된 구령 언어 모드 ({lang_mode})]:\n{mode_specific}\n\n"
            "[🚨 조기 출발(오발) 방지 - 시작/독려 구령 절대 금지!]:\n"
            "수련생들은 사전 음성 지시를 듣고 난 후, 시스템의 [카운트다운: 준비 3, 2, 1]과 [시작 휘슬(삐익~)] 신호음에 맞춰 정확히 움직여야 합니다.\n"
            "따라서 음성 구령(speech) 어디에도 'Let's go', 'Keep moving', 'Move', 'Go go go', 'Go', 'Don't stop', 'Start', '출발', '시작', '가자' 등 행동 개시나 출발을 재촉하는 단어를 일절 포함하지 마세요!\n"
            "오직 수행할 동작과 기술(예: 'Two burpees, jump up fast for three quick kicks!')만을 명확히 지시하세요."
        )

    def generate_circuit_routine(
        self,
        user_prompt: str,
        lang_mode: str = "mix_kids",
        mode_type: str = "cycle",
        document_text: str = ""
    ) -> dict:
        """
        Generates an instant customizable circuit template (theme_title, intro_text, formatted_moves)
        from user requirements, uploaded file, Google Drive link, or shared common settings.
        """
        common_cfg = load_common_settings()
        common_info = common_cfg.get("common_info", "").strip()
        english_guide = self._get_easy_conversational_english_guide(lang_mode)

        req_count = extract_requested_circuit_combo_count(user_prompt)
        target_count = req_count if req_count is not None else 4

        combo_examples = []
        for c_i in range(1, target_count + 1):
            combo_examples.append(f"""    {{
      "speech": "{c_i}번 콤보 실제 음성 구령 텍스트 (체력운동 + 발차기 조합)",
      "tip": "사범님 참고용 상세 지도 팁 (➔ 화살표로 체력요소별 코칭 포인트와 연결 순서 명시)"
    }}""")
        combo_examples_str = ",\n".join(combo_examples)

        system_prompt = f"""당신은 무도·체력 체육관의 수석 사범이자 현장 코칭 대본 전문가입니다.
사범님이 입력한 운동 요구사항이나 계획표 내용을 바탕으로, 사범님이 바로 확인하고 입맛대로 수정할 수 있는 [즉석 서킷 인터벌 대본 템플릿]을 JSON으로 생성하세요.

[필수 준수 현장 코칭 규칙]
1. '도장'이라는 단어는 제목, 사전 설명(intro_text), 구령 어디에도 절대 사용하지 마세요.
2. '기립'이라는 한자어는 절대 쓰지 마세요. 대신 '신속히 일어나서', '빠르게 일어나', '신속하게 다음 동작 연결'로 표현하세요.
3. 반말은 절대 금지하며, 정중하고 절도 있는 사범님의 지도 존댓말("~하세요", "~해 주세요")을 사용하세요.
4. 사전 설명 방송(intro_text) - [첫 문장 고정 절대 금지 및 맞춤형 도입부 생성]:
   - **첫 문장 획일화 절대 금지**: 모든 훈련에서 기계적으로 "지금부터 실전 서킷 인터벌 훈련을 시작합니다!"라고 시작하지 마세요!
   - 사범님이 요청한 훈련 종목이나 핵심 운동(예: 플랭크, 코어, 인터벌, 버피, 스피드 피치, 낙법, 실전 겨루기 등)에 맞춰 **첫 문장부터 다채롭고 생동감 넘치게 맞춤형으로 작성**하세요:
     * 플랭크/복근/코어/버티기 중심 요구 시 ➔ "지금부터 단단한 코어와 신체 밸런스를 잡는 코어 집중 훈련을 시작합니다!", "단단한 중심과 흔들림 없는 균형감각을 기르는 코어 강화 트레이닝 시간입니다!"
     * 스피드/인터벌/고속 발놀림 요구 시 ➔ "지금부터 한계 스피드를 돌파하는 고강도 인터벌 트레이닝을 시작합니다!", "초고속 스텝과 번개 같은 연타 스피드를 극대화하는 시간입니다!"
     * 순발력/파워/점프 요구 시 ➔ "지금부터 순간적인 하체 폭발력과 타격 파워를 폭발시키는 순발력 훈련을 시작합니다!"
     * 민첩성/버피/방향전환/낙법 요구 시 ➔ "지금부터 신속한 자세 전환과 위기 대처 신체 협응력을 기르는 실전 연계 훈련을 시작합니다!"
     * 실전 겨루기/전술/스파링 요구 시 ➔ "지금부터 실전 대련 감각과 겨루기 득점 콤보를 완성하는 시간입니다!"
     * 복합 체력/서킷 요구 시 ➔ "지금부터 전신 근력과 심폐지구력을 동시에 끌어올리는 복합 서킷 트레이닝을 시작합니다!"
   - 이어지는 본문에서도 감지된 핵심 동작들(플랭크, 버피, 발차기 등)과 그에 따른 훈련 효과를 자연스럽고 당당한 사범님 존댓말로 설명하며, "지시하는 구령에 맞춰 끝까지 빠른 템포로 집중하세요! 모두 준비해 주세요!"처럼 마무리하세요.
   - 사전 설명에 '한국어', '원어민', '영어' 같은 언어 메타 단어는 절대 넣지 마세요.
5. {english_guide}
6. [스포츠 과학 표준 기반 체력 요소 분류 및 지능적 융합 원칙]
   - 서킷 인터벌 훈련은 '기능성 체력 운동 + 실전 발차기 기술'의 결합이며, 아래 스포츠 과학 표준 4대 체력 요소를 엄격히 구분하여 적용하세요:
     ① **순발력 (Explosive Power - 순간적인 최대 폭발력)**:
        * 본질: 짧은 순간에 최대 힘을 폭발시키는 플라이오메트릭 운동
        * 표준 종목: 스쿼트 점프(Squat Jump), 무릎 당겨 점프/터크 점프(Tuck Jump), 점핑 런지(Jumping Lunge), 폭발적 팔굽혀펴기/박수 푸시업(Explosive Pushup), 제자리 멀리뛰기 등
        * 발차기 연계: 공중 폭발력을 요하는 점프 뒤차기, 점프 앞차기, 뛰어 찍기 등 고파워 타격
     ② **민첩성 (Agility - 전신 자세 전환 및 방향 전환 협응력)**:
        * 본질: 바닥과 기립 사이의 레벨 체인지(Level Change) 및 신속한 방향·각도 전환, 회전 후 중심 복원
        * 표준 종목: 버피테스트(Burpee - 바닥에 엎드렸다 순식간에 일어나는 레벨 체인지), 앞구르기/회전 낙법(Forward Roll), 사이드 스텝/셔틀 스텝(Side Step), 플랭크 투 스쿼트, 4방향 코너 터치 등
        * 발차기 연계: 무게중심과 각도를 빠르게 전환하는 앉아 뒤돌아차기, 나래차기(좌우 연속 교차), 턴 차기
     ③ **스피드 (Speed / Quickness - 초고속 발놀림 및 동작 빈도)**:
        * 본질: 최단 시간에 사지와 발놀림을 최고 빈도(High Frequency)로 움직이는 능력
        * 표준 종목: 마운틴 클라이머(Mountain Climber - 빠른 다리 교차), 앞으로 숙여 제자리 빠른 발구르기(Foot Fire/Flutter Steps), 제자리 고속 피치/하이니(High Knees), 점핑잭(Jumping Jack) 등
        * 발차기 연계: 빠른 발차기 3~5연타, 초고속 연속 타격
     ④ **협응력 (Coordination / Agility & Balance - 전신 조화 및 신체 제어 능력)**:
        * 본질: 시선, 사지, 중심 이동의 정교한 일치와 신체 각 부위의 부드러운 연결 동작
        * 표준 종목: 앞구르기/낙법 후 신속 복원(Roll & Recover), 밸런스 점프/한 발 착지 균형(Balance Jump), 지그재그/십자 스텝 터치(Agility Steps), 플랭크 투 T-로테이션(Plank Rotation), 암워킹 등
        * 발차기 연계: 무게중심 전환과 회전축 제어가 중요한 나래차기(좌우 교차), 발바꿔 찍어차기, 하단 뒤돌려차기, 회전 타격 등

   - [스마트 양방향 인지 및 테마/설명(intro_text) 자동 배치 규칙]:
     * **방향 1 (요청 목적 ➔ 종목 지능적 배치)**:
       - 사범님이 "순발력 훈련" 요구 시: 스쿼트 점프, 터크 점프 등 [순발력 표준 종목] 위주로 배치.
       - 사범님이 "민첩성 훈련" 요구 시: 버피테스트, 앞구르기, 사이드 스텝 등 [민첩성 표준 종목] 위주로 배치.
       - 사범님이 "스피드 훈련" 요구 시: 마운틴 클라이머, 앞으로 숙여 발구르기, 빠른 피치 등 [스피드 표준 종목] 위주로 배치.
       - 사범님이 "협응력 훈련" 요구 시: 낙법 후 중심잡기, 밸런스 점프, 지그재그 스텝, 플랭크 로테이션 등 [협응력 표준 종목] 위주로 배치.
       - 사범님이 "서킷/복합 훈련" 요구 시: 1번 순발력 ➔ 2번 민첩성 ➔ 3번 협응력/스피드로 체계적 순환 배치.
     * **방향 2 (입력 종목 ➔ 훈련 목적 역추적 및 테마/설명 자동 최적화)**:
       - 사범님이 구체적으로 "버피", "앞구르기", "사이드스텝"을 입력창에 넣으면 ➔ AI가 '전신 레벨 전환을 통한 민첩성(Agility) 훈련'임을 스스로 파악하여 테마 제목과 사전 설명(intro_text)에 "전신 민첩성과 신속한 자세 전환 능력 강화"를 명시하세요.
       - 사범님이 "스쿼트 점프", "터크 점프" 등을 넣으면 ➔ '순간적인 폭발력과 순발력(Power) 훈련'임을 스스로 파악하여 "순간적인 하체 폭발력과 순발력 강화"를 명시하세요.
       - 사범님이 "마운틴 클라이머", "앞으로 숙여 발구르기", "빠른 피치", "빠른 발차기" 등을 넣으면 ➔ '초고속 발놀림과 스피드(Speed) 훈련'임을 파악하여 "초고속 스텝과 연타 스피드 극대화"를 명시하세요.
       - 사범님이 "플랭크", "코어" 등을 넣으면 ➔ '단단한 중심과 신체 균형을 잡는 코어 안정성 훈련'임을 파악하여 "단단한 코어와 밸런스 극대화"를 명시하세요.
       - 사범님이 "협응력" 또는 회전/복합 연결 기술을 넣으면 ➔ '전신 협응력과 실전 타격 제어 훈련'임을 파악하여 "신체 협응력과 부드러운 기술 연계 완성"을 명시하세요.
       - 여러 종목이 섞여 있으면 ➔ "순발력과 민첩성, 협응력을 완성하는 실전 복합 서킷"으로 스마트하게 설명하세요.
     * **지도 팁(tip)**:
       - 해당 체력 요소의 핵심 코칭 포인트(예: 순발력=착지 반동과 점프 폭발력, 민첩성=엎드렸다 신속히 일어나기/중심 제어, 스피드=발놀림의 최고 속도 유지, 협응력=시선과 중심축 고정 및 부드러운 기술 연결)를 화살표(➔)로 명시하세요.

7. [사범님이 나열한 기술의 콤보별 균등 분배 원칙 - 몰아넣기 절대 금지!]:
   - 사범님이 여러 발차기나 기술(예: "발바꿔 찍어차기 3회, 나래차기, 하단 뒤돌려차기")을 나열하면서 "각 콤보에 분배", "분배해서"라고 하거나 여러 기술을 요청한 경우:
   - **절대로 1개 콤보에 모든 기술을 몰아넣지 마세요!**
   - 사범님이 요구한 콤보 수(총 {target_count}개 콤보)에 맞춰 기술들을 1번 콤보부터 {target_count}번 콤보까지 1개씩 순서대로 나누어 배치하세요:
     * 1번 콤보: [해당 체력/협응력 운동] + [사범님 요청 기술 1 (예: 발바꿔 찍어차기 3회)]
     * 2번 콤보: [해당 체력/협응력 운동] + [사범님 요청 기술 2 (예: 나래차기)]
     * 3번 콤보: [해당 체력/협응력 운동] + [사범님 요청 기술 3 (예: 하단 뒤돌려차기)]
   - 콤보마다 1개의 핵심 타격 기술이 체력 운동과 깔끔하게 조화를 이루어야 수련생들이 지치지 않고 최고 강도로 집중할 수 있습니다!

8. [사범님 주문 콤보 개수 엄격 준수 - 정확히 총 {target_count}개 콤보]:
   - 사범님의 요청에 명시된 콤보 개수에 따라 **반드시 정확히 총 {target_count}개의 세트별 콤보(1번 콤보부터 {target_count}번 콤보까지)**를 완성도 높게 구성하세요.
   - 절대로 임의로 콤보를 추가하거나 4개로 강제하지 마세요. combos 배열 길이는 반드시 정확히 {target_count}개여야 합니다.
   - 모든 콤보의 speech와 tip은 절대로 빈칸 없이 100% 충실히 작성하세요.
9. 특수기호(&, · 등)는 읽을 때 어색하므로 제목과 구령에 절대 쓰지 마세요.
10. [조기 출발 방지 - 시작/독려 구령 절대 금지]: speech 내부에는 절대로 'Let's go', 'Keep moving', 'Move', 'Go go go', 'Go', 'Don't stop', '출발', '시작', '가자' 등 행동 개시나 출발을 재촉하는 단어를 일절 넣지 마세요! 수련생들은 설명 후 이어지는 [카운트다운과 시작 휘슬 신호음]에 맞춰 움직여야 하므로, 오직 수행할 동작과 기술만을 객관적으로 명시하세요.

- [JSON 문법 주의]: 모든 문자열 값(value) 내부에는 절대로 큰따옴표(")를 중복 사용하지 마세요! 강조나 영어 구령을 적을 때도 큰따옴표 대신 작은따옴표(')를 쓰거나 따옴표 없이 자연스럽게 작성하세요.

[반드시 아래 JSON 포맷으로만 응답하세요]
{{
  "theme_title": "입력 종목의 체력 요소에 맞춘 테마 제목 (예: 신체 협응력과 실전 타격 완성 서킷, 하체 폭발력 강화 루틴 등)",
  "intro_text": "훈련 종목의 특성에 맞춘 생동감 넘치는 사전 설명 방송 (예: 지금부터 신체 협응력과 정교한 발차기 기술을 완성하는 실전 복합 서킷 훈련을 시작합니다! 이번 훈련은...)",
  "combos": [
{combo_examples_str}
  ]
}}"""

        compact_doc = _compress_document_text(document_text, 4000)
        compact_common = _compress_document_text(common_info, 3000)
        user_msg = f"[사범님 운동 요구사항]\n{user_prompt.strip() if user_prompt else '제공된 수련계획표 기반 서킷 구성'}\n"
        if compact_doc:
            user_msg += f"\n[참고 수련계획표/링크 문서 내용]\n{compact_doc}\n"
        elif compact_common:
            user_msg += f"\n[공통 설정 수련계획표/기본 정보]\n{compact_common}\n"

        raw_resp = self._call_llm(
            system_prompt,
            user_msg,
            max_tokens=1600,
            temperature=0.45,
            response_format={"type": "json_object"},
            tier="complex" if len(document_text.strip()) > 2500 else "main",
            reasoning_effort="low",
        )
        return self._parse_circuit_json_response(raw_resp, expected_count=target_count)

    def refine_edited_circuit_routine(
        self,
        edited_moves_text: str,
        current_intro_text: str = "",
        user_prompt: str = "",
        lang_mode: str = "mix_kids",
        current_theme_title: str = "",
        mode_type: str = "cycle"
    ) -> dict:
        """
        Takes the template text that the user edited in Korean (in txt_circuit_moves),
        preserves the user's exact Korean exercise choices and counts, and regenerates
        matching easy conversational coaching English cues, intro_text, and coaching tips!
        """
        english_guide = self._get_easy_conversational_english_guide(lang_mode)

        # 사범님이 편집창에 작성한 실제 콤보 개수를 우선 감지, 또는 사용자 프롬프트에서 감지
        detected_count = count_combos_in_edited_text(edited_moves_text)
        req_count = extract_requested_circuit_combo_count(user_prompt)
        target_count = req_count if req_count is not None else detected_count

        combo_examples = []
        for c_i in range(1, target_count + 1):
            combo_examples.append(f"""    {{
      "speech": "{c_i}번 콤보 실제 음성 구령 텍스트 (한국어 동작! - 쉬운 현장 영어 구령!)",
      "tip": "수정된 동작에 맞춘 사범님 참고용 상세 지도 팁"
    }}""")
        combo_examples_str = ",\n".join(combo_examples)

        system_prompt = f"""당신은 무도·체력 체육관의 수석 사범이자 한/영 코칭 대본 전문가입니다.
사범님이 대본 편집창에서 [한국어 동작이나 횟수]를 직접 수정했습니다.
사범님이 수정한 각 콤보의 **한국어 동작 내용과 횟수, 구성을 100% 그대로 최우선 기준으로 삼아서**,
그에 딱 맞는 **쉽고 자연스러운 현장 생활/운동 영어 구령**과 **사범 지도 팁**, 그리고 전체 동작을 아우르는 **사전 설명 방송(intro_text)**과 **테마 제목(theme_title)**을 다시 맞춰주세요!

[핵심 규칙 - 절대 준수!]
1. 사범님이 수정한 각 세트의 한국어 동작과 횟수를 임의로 다른 운동으로 바꾸지 마세요! 사범님이 적은 한국어 동작을 그대로 살리면서 자연스럽게 다듬고, 뒷부분의 영어 구령(`- 영어 구령!`)과 아래 줄의 `➔ [지도 팁]`을 그 한국어 동작에 1:1로 정확히 일치시켜 다시 작성하세요.
2. [콤보 개수 엄격 유지 - 총 {target_count}개 콤보]:
   - 사범님이 편집창에 작성한 콤보 개수(총 {target_count}개)를 100% 동일하게 유지하세요!
   - 절대로 임의로 콤보 개수를 4개로 강제하거나 늘리지 말고, 정확히 {target_count}개의 콤보(1번 콤보부터 {target_count}번 콤보까지)만 combos 배열에 반환하세요.
3. '도장'과 '기립' 단어는 절대 쓰지 마세요 ('기립' 대신 '신속히 일어나서', '빠르게 일어나' 사용).
4. [JSON 문법 주의]: 값(value) 내부에는 절대로 큰따옴표(")를 중복 사용하지 마세요! 강조나 영어가 필요할 때는 작은따옴표(')를 쓰거나 따옴표 없이 자연스럽게 작성하세요.
5. {english_guide}
6. [스포츠 과학 체력 요소 역추적 및 사전 설명(intro_text) 첫 문장 맞춤형 다양화]:
   사범님이 수정한 대본에 포함된 운동 종목을 분석하여 테마 제목과 사전 설명(intro_text)의 **첫 문장부터 맞춤형으로 다채롭게** 작성하세요 (매번 '지금부터 실전 서킷 인터벌 훈련을 시작합니다'로 획일화 절대 금지!):
   - 플랭크/코어/복근/버티기 종목 포함 시 ➔ "지금부터 강력한 코어 안정성과 밸런스를 다지는 집중 훈련을 시작합니다!"
   - 버피/앞구르기/사이드스텝 포함 시 ➔ "지금부터 전신 민첩성과 신속한 자세 전환을 기르는 실전 연계 훈련을 시작합니다!"
   - 스쿼트점프/터크점프/점핑런지 포함 시 ➔ "지금부터 순간적인 하체 폭발력과 타격 파워를 기르는 순발력 훈련을 시작합니다!"
   - 마운틴클라이머/제자리 발구르기/빠른 피치 포함 시 ➔ "지금부터 한계 스피드를 돌파하는 초고속 인터벌 트레이닝을 시작합니다!"
   - 낙법/밸런스 점프/지그재그 스텝/플랭크 로테이션 포함 시 ➔ "지금부터 신체 컨트롤과 평형감각을 극대화하는 협응력 트레이닝을 시작합니다!"
   - 혼합 시 ➔ "지금부터 다양한 체력 요소와 실전 발차기를 결합한 맞춤형 트레이닝을 시작합니다!"
7. [조기 출발 방지]: speech 내부에는 절대로 'Let's go', 'Keep moving', 'Move', 'Go', 'Don't stop', '출발', '시작', '가자' 등 행동 개시 단어를 일절 넣지 마세요! 신호음 전에 선수들이 미리 움직이는 오발을 막아야 합니다.

[반드시 아래 JSON 포맷으로만 응답하세요]
{{
  "theme_title": "수정된 운동의 체력 요소에 맞춘 테마 제목 (예: 하체 폭발력과 전신 민첩성 복합 서킷, 단단한 코어와 밸런스 루틴 등)",
  "intro_text": "수정된 운동 종목의 특성에 맞춘 생동감 넘치는 사전 설명 방송 (예: 지금부터 강력한 코어와 신체 밸런스를 위한 플랭크 집중 훈련을 시작합니다! 이번 훈련은...)",
  "combos": [
{combo_examples_str}
  ]
}}"""

        user_msg = (
            f"[사범님이 직접 수정한 대본 템플릿 내용]\n{edited_moves_text.strip()}\n\n"
            f"[추가 요구사항 메모]: {user_prompt.strip() if user_prompt else '없음 (위 수정된 대본의 한글 동작 기준으로 영어와 설명 자동 맞춤)'}\n"
        )
        raw_resp = self._call_llm(
            system_prompt,
            user_msg,
            max_tokens=1600,
            temperature=0.4,
            response_format={"type": "json_object"},
            tier="main",
            reasoning_effort="none",
        )
        return self._parse_circuit_json_response(raw_resp, expected_count=target_count)

    @staticmethod
    def robust_json_loads(raw_resp: str) -> dict:
        """
        Robust JSON parser that repairs malformed LLM responses
        (unescaped inner quotes, trailing commas, missing commas, control characters, etc.)
        and falls back to regex-based key-value extraction if strict parsing fails.
        """
        if not raw_resp:
            return {}

        cleaned = re.sub(r"^```(?:json)?\s*", "", raw_resp.strip(), flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned.strip())
        s_idx = cleaned.find("{")
        e_idx = cleaned.rfind("}")
        if s_idx != -1 and e_idx != -1 and e_idx > s_idx:
            cleaned = cleaned[s_idx:e_idx + 1]

        # 1차 시도: 표준 json.loads (strict=False)
        try:
            return json.loads(cleaned, strict=False)
        except Exception:
            pass

        # 2차 시도: 일반적인 문법 결함 보정
        try:
            fixed = cleaned
            # 후행 쉼표 제거 (, } 또는 , ])
            fixed = re.sub(r",\s*([\}\]])", r"\1", fixed)
            # 줄바꿈 직후 쉼표 누락 보정: "value"\n"key": -> "value",\n"key":
            fixed = re.sub(r'("\s*)\n(\s*"[a-zA-Z0-9_]+"\s*:)', r'\1,\n\2', fixed)
            # 객체 사이 쉼표 누락: }\n{ -> },\n{
            fixed = re.sub(r'(\}\s*)\n(\s*\{)', r'\1,\n\2', fixed)
            return json.loads(fixed, strict=False)
        except Exception:
            pass

        # 3차 시도: 정규식 기반 키-값 추출 (Unescaped inner quotes 등 치명적 문법 파손 완벽 대응)
        extracted = {}

        # 3-1. theme_title
        m_theme = re.search(r'"theme_title"\s*:\s*"([^"\n\r]*)', cleaned)
        if m_theme:
            extracted["theme_title"] = m_theme.group(1).strip()

        # 3-2. intro_text / relay_intro
        m_intro = re.search(r'"(?:intro_text|relay_intro)"\s*:\s*"([\s\S]*?)(?=",\s*"\w+"|\s*"\w+"\s*:|\s*\}\s*$)', cleaned)
        if m_intro:
            extracted["intro_text"] = m_intro.group(1).replace('\\"', '"').strip()
            extracted["relay_intro"] = extracted["intro_text"]

        # 3-3. cues / reac_cues / cue_text / relay_cues
        m_cues = re.search(r'"(?:cues|reac_cues|cue_text|relay_cues)"\s*:\s*"([\s\S]*?)(?=",\s*"\w+"|\s*"\w+"\s*:|\s*\}\s*$)', cleaned)
        if m_cues:
            val = m_cues.group(1).replace('\\"', '"').strip()
            extracted["cues"] = val
            extracted["cue_text"] = val
            extracted["relay_cues"] = val
            extracted["reac_cues"] = val

        # 3-4. step_types / combo_steps
        m_steps = re.search(r'"(?:step_types|combo_steps)"\s*:\s*"([\s\S]*?)(?=",\s*"\w+"|\s*"\w+"\s*:|\s*\}\s*$)', cleaned)
        if m_steps:
            val = m_steps.group(1).replace('\\"', '"').strip()
            extracted["step_types"] = val
            extracted["combo_steps"] = val

        # 3-5. kick_types / combo_kicks
        m_kicks = re.search(r'"(?:kick_types|combo_kicks)"\s*:\s*"([\s\S]*?)(?=",\s*"\w+"|\s*"\w+"\s*:|\s*\}\s*$)', cleaned)
        if m_kicks:
            val = m_kicks.group(1).replace('\\"', '"').strip()
            extracted["kick_types"] = val
            extracted["combo_kicks"] = val

        # 3-6. promise_detail & caution_text
        m_prom = re.search(r'"promise_detail"\s*:\s*"([\s\S]*?)(?=",\s*"\w+"|\s*"\w+"\s*:|\s*\}\s*$)', cleaned)
        if m_prom:
            extracted["promise_detail"] = m_prom.group(1).replace('\\"', '"').strip()
        m_caut = re.search(r'"caution_text"\s*:\s*"([\s\S]*?)(?=",\s*"\w+"|\s*"\w+"\s*:|\s*\}\s*$)', cleaned)
        if m_caut:
            extracted["caution_text"] = m_caut.group(1).replace('\\"', '"').strip()

        # 3-7. combos 배열 정규식 추출
        combos = []
        blocks = re.findall(r'\{\s*"speech"\s*:\s*"([\s\S]*?)"\s*,\s*"tip"\s*:\s*"([\s\S]*?)"\s*\}', cleaned)
        if blocks:
            for sp, tp in blocks:
                combos.append({"speech": sp.strip(), "tip": tp.strip()})
        else:
            sp_matches = re.findall(r'"speech"\s*:\s*"([\s\S]*?)(?=",\s*"tip"|\s*"tip"\s*:)', cleaned)
            tp_matches = re.findall(r'"tip"\s*:\s*"([\s\S]*?)(?="\s*\}|\s*\}\s*,|\s*\}\s*\])', cleaned)
            for idx in range(max(len(sp_matches), len(tp_matches))):
                sp = sp_matches[idx].replace('\\"', '"').strip() if idx < len(sp_matches) else ""
                tp = tp_matches[idx].replace('\\"', '"').strip() if idx < len(tp_matches) else ""
                if sp:
                    combos.append({"speech": sp, "tip": tp})

        if combos:
            extracted["combos"] = combos

        return extracted

    @classmethod
    def _parse_circuit_json_response(cls, raw_resp: str, expected_count: Optional[int] = None) -> dict:
        data = cls.robust_json_loads(raw_resp)
        theme_title = data.get("theme_title", "실전 맞춤형 서킷 인터벌 콤보").strip()
        intro_text = data.get("intro_text", "").strip()
        combos = data.get("combos", [])

        # 목표 콤보 개수 결정: expected_count가 지정되면 최우선, 아니면 응답 길이 (최소 1, 없으면 4)
        if expected_count is not None and expected_count >= 1:
            target_n = expected_count
        else:
            target_n = len(combos) if len(combos) >= 1 else 4

        # 풍부한 기본 fallback 리스트
        default_fallbacks = [
            {"speech": "팔굽혀펴기 2회 후 빠른 발차기 5회! - Two pushups, five fast kicks! Go!", "tip": "푸시업 후 신속히 일어나서 빠른발 연결"},
            {"speech": "무릎 올려 제자리 점프 3회 후 앞차기! - High knees three times, front kick!", "tip": "무릎을 가슴까지 높게 당겨 점프 후 앞차기 타격"},
            {"speech": "개구리 점프 3회 후 나래차기와 전방낙법! - Three squat jumps, double kicks and front roll!", "tip": "하체 폭발력 점프 후 연속 발차기와 안전한 낙법"},
            {"speech": "버피 2회 후 뒤차기와 연속 타격! - Two burpees, back kick combo!", "tip": "지치지 않고 전력으로 다음 동작 신속히 연결"},
            {"speech": "스쿼트 점프 3회 후 돌려차기 양쪽! - Three squat jumps, roundhouse kick both sides!", "tip": "점프 폭발력 후 신속한 좌우 몸통 타격"},
            {"speech": "마운틴 클라이머 4회 후 빠른 발차기! - Mountain climbers four times, fast kicks!", "tip": "초고속 다리 피치 후 즉시 일어서서 연속 타격"},
            {"speech": "사이드 스텝 후 옆차기! - Side step, side kick!", "tip": "민첩한 스텝 이동 후 정확한 중심 잡고 타격"},
            {"speech": "터크 점프 2회 후 점프 뒤차기! - Tuck jump twice, jump back kick!", "tip": "높은 탄력 점프 후 공중에서 몸통 회전 타격"}
        ]

        if len(combos) > target_n:
            combos = combos[:target_n]
        else:
            while len(combos) < target_n:
                fallback_idx = len(combos) % len(default_fallbacks)
                combos.append(default_fallbacks[fallback_idx])

        lines = []
        for idx, c in enumerate(combos, 1):
            speech = str(c.get("speech", "")).strip()
            speech = re.sub(r"^\d+\s*번\s*콤보\s*:\s*", "", speech).strip()
            tip = str(c.get("tip", "")).strip()
            lines.append(f"{idx}번 콤보: {speech}\n   ➔ [지도 팁]: {tip}\n")

        formatted_moves = "\n".join(lines).strip()
        return {
            "theme_title": theme_title,
            "intro_text": intro_text,
            "formatted_moves": formatted_moves,
            "moves_text": formatted_moves,
            "combos": combos,
        }

    def generate_draft(
        self,
        user_text: str,
        difficulty_level: str = "3단계",
        document_text: str = "",
        existing_draft: str = ""
    ) -> str:
        """
        Generates or refines a general class TTS script with [딜레이 N초] tags
        and natural conversational coaching English for the main TTS tab.
        """
        common_cfg = load_common_settings()
        common_info = common_cfg.get("common_info", "").strip()

        system_prompt = """당신은 무도·체력 체육관에서 수련생을 지도하는 수석 사범이자 TTS 음성 방송 대본 전문가입니다.
사범님이 입력한 요구사항(또는 수정한 한글 대본, 수련계획표 문서/링크)을 바탕으로, 즉시 스피커로 틀어 수업을 진행할 수 있는 [즉석 TTS 수업 대본 템플릿]을 작성하세요.

[필수 작성 규칙]
1. 인사말이나 부연 설명 없이 오직 실제 스피커로 읽힐 대본과 [딜레이 N초] 태그만 출력하세요.
2. 반말을 절대 쓰지 말고, 정중하고 절도 있는 사범님의 지도 존댓말("~하세요", "~해 주세요")로 통일하세요.
3. '도장'이나 '기립' 같은 어색한 단어는 쓰지 마세요 ('기립' 대신 '신속히 일어나서' 사용).
4. 영어 구령은 교과서적인 어려운 영어가 아니라, 실제 운동 현장에서 원어민 코치가 일상적으로 자주 쓰는 **쉽고 자연스러운 생활/운동 대화형 영어**를 사용하세요:
   - 예: "Two pushups! Down and up!", "Five fast kicks! Let's go!", "Catch your breath! Deep breath!", "Take a break! Shake your legs!", "Good job everyone, keep moving!"
5. 문장이 너무 빠르지 않도록 호흡 구간마다 쉼표(,)를 자연스럽게 넣어주세요.
6. 동작과 동작 사이, 또는 수련생들이 실제로 운동을 수행하는 시간에는 반드시 [딜레이 3초], [딜레이 5초], [딜레이 10초] 형태로 대기 태그를 삽입하세요.
7. 만약 사범님이 기존 대본 초안의 한글 내용을 일부 수정해서 다시 생성을 요청한 경우, 수정된 한글 동작과 횟수를 100% 반영하여 영어 구령과 흐름을 자연스럽게 맞춰주세요."""

        compact_doc = _compress_document_text(document_text, 4000)
        compact_common = _compress_document_text(common_info, 3000)
        user_message = f"[사범님 요구사항 / 지시사항]:\n{user_text.strip() if user_text else '제공된 내용 기반 대본 작성'}\n"
        if existing_draft.strip():
            user_message += f"\n[사범님이 현재 화면에서 작성/수정한 대본 내용 (이 한글 내용을 기준으로 영어 구령과 대본 완성)]:\n{existing_draft.strip()}\n"
        if compact_doc:
            user_message += f"\n[첨부된 수련계획표/구글드라이브 문서 내용]:\n{compact_doc}\n"
        elif compact_common:
            user_message += f"\n[공통 설정 수련계획표/기본 정보]:\n{compact_common}\n"

        try:
            return self._call_llm(
                system_prompt,
                user_message,
                max_tokens=1600,
                temperature=0.55,
                tier="main",
                reasoning_effort="low" if len(document_text.strip()) > 2500 else "none",
            )
        except Exception as e:
            print(traceback.format_exc())
            return f"오류: {str(e)}"

    def generate_or_refine_sparring_tab(
        self,
        tab_mode: str,
        user_prompt: str,
        lang_mode: str = "mix_kids",
        document_text: str = "",
        refine_mode: bool = False,
        current_fields: dict = None
    ) -> dict:
        """
        Universal AI instant-template generator & Korean-to-English refiner for ALL 5 tabs
        of SparringDialog:
        - 'circuit': 기능성 서킷 인터벌 (HIIT)
        - 'relay': 1:1 / 1:2 / 1:3 릴레이 미트
        - 'reaction': 스텝 & 실전 반응
        - 'combo': 스텝 + 콤비네이션 연타
        - 'round': 정규 스파링 라운드
        """
        current_fields = current_fields or {}
        if tab_mode == "circuit":
            moves_text = current_fields.get("moves_text") or current_fields.get("formatted_moves") or ""
            intro_text = current_fields.get("intro_text", "")
            theme_title = current_fields.get("theme_title", "")
            mode_type = current_fields.get("mode_type", "cycle")
            if refine_mode:
                return self.refine_edited_circuit_routine(
                    edited_moves_text=moves_text,
                    current_intro_text=intro_text,
                    user_prompt=user_prompt,
                    lang_mode=lang_mode,
                    current_theme_title=theme_title,
                    mode_type=mode_type,
                )
            else:
                return self.generate_circuit_routine(
                    user_prompt=user_prompt,
                    lang_mode=lang_mode,
                    mode_type=mode_type,
                    document_text=document_text,
                )

        common_cfg = load_common_settings()
        common_info = common_cfg.get("common_info", "").strip()
        english_guide = self._get_easy_conversational_english_guide(lang_mode)

        relay_special_rules = ""
        if tab_mode == "relay":
            fighters = current_fields.get("fighters_count", 2)
            match_label = current_fields.get("match_label", "1:1 (플레이어 1명, 1번 보조자 1명)")
            role_desc = f"{match_label} 릴레이 미트 순환 훈련"

            r_intro = current_fields.get('intro_text') or current_fields.get('relay_intro', '')
            r_cue = current_fields.get('cue_text') or current_fields.get('relay_cues', '')
            current_context = (
                f"[현재 릴레이 인원 모드]: {match_label}\n"
                f"[현재 화면의 훈련 종합 설명]:\n{r_intro}\n\n"
                f"[현재 화면의 플레이어/보조자 지시 기술 대본]:\n{r_cue}\n"
            )

            schema_desc = """{
  "intro_text": "시작 전 플레이어와 보조자들에게 송출할 종합 훈련 설명 및 미트 착용 행동요령 (정중한 사범님 존댓말, '도장'/'기립'/'선수' 단어 절대 금지, '플레이어'와 '보조자' 명칭 사용, 훈련 특성에 맞는 도입부)",
  "cue_text": "플레이어 및 보조자별 기술 구령 (줄바꿈으로 구분, '플레이어: 기술명! - 영어 구령!\\n1번 보조자: 기술명! - 영어 구령!')"
}"""
            relay_special_rules = f"""
[릴레이 미트 훈련 대본(cue_text) 구성 엄격 규칙 - 위반 절대 금지!]
1. 현재 인원 구성: {match_label}
   - **1:1 모드**: 오직 '플레이어'와 '1번 보조자'만 나와야 합니다! (2번 보조자, 3번 보조자 절대 생성 금지)
   - **1:2 모드**: '플레이어', '1번 보조자', '2번 보조자'가 순서대로 나와야 합니다.
   - **1:3 모드**: '플레이어', '1번 보조자', '2번 보조자', '3번 보조자'가 순서대로 나와야 합니다.

2. [양쪽(좌우) 연습 세트 구성 vs 단방향 1세트 구성]:
   - **사범님이 '양쪽', '좌우', '양발'을 요구했거나 수정한 대본에 양쪽 훈련 의도가 있는 경우**:
     * 절대로 단순 복사/중복하지 말고, **1회차는 '오른쪽(우측)', 2회차는 '왼쪽(좌측)'**으로 명확히 구분된 2개 세트로 작성하세요!
     * 1:1 양쪽 훈련 작성 예시:
       플레이어: 방족술 전진 허리 감아 던지기 오른쪽! - Forward hip throw right side!
       1번 보조자: 전진 몸통차기 1회 오른쪽! - Forward body kick right side!
       플레이어: 방족술 전진 허리 감아 던지기 왼쪽! - Forward hip throw left side!
       1번 보조자: 전진 몸통차기 1회 왼쪽! - Forward body kick left side!
   - **사범님이 양쪽/좌우를 명시하지 않은 단방향 훈련인 경우**:
     * **동일 동작 중복 복사 전면 금지**: 1:1이면 플레이어 1줄, 1번 보조자 1줄로 **단 1세트만** 작성하세요! 똑같은 동작을 2번 반복해서 4줄로 늘리지 마세요!
     * 1:1 단방향 훈련 작성 예시:
       플레이어: 방족술 전진 허리 감아 던지기 동작 수행! - Forward hip throw, turn and throw!
       1번 보조자: 전진 몸통차기 1회! - Forward body kick, kick hard!

3. [사범님 지시 횟수 100% 엄격 준수 - 임의 횟수 변경 절대 금지!]:
   - 사범님이 '전진 몸통차기 1회', '몸통차기(한번)', '1회', '단타' 등으로 지시했으면 **반드시 1회/한번**으로 작성하세요.
   - 절대로 임의로 '2회!', '3회!' 등으로 횟수를 부풀리거나 바꾸지 마세요. 사범님이 주문한 그대로 작성하세요.

4. [사범님이 수정한 대본 정제(refine) 시 중복 정제 원칙]:
   - 사범님이 수정한 대본에 똑같은 내용이 2번 반복되어 있고 '양쪽' 요구가 있는 경우 ➔ 첫 번째는 '오른쪽', 두 번째는 '왼쪽' 세트로 명확히 나누어 작성하세요.
   - '양쪽' 요구가 없다면 ➔ 중복된 2번째 반복을 완전히 삭제하고 1세트만 깔끔하게 남기세요.
"""
        elif tab_mode == "reaction":
            schema_desc = """{
  "cues": "쉼표(,)로 구분된 4~6개의 실전 반응 타격 기술 구령 (선택된 언어 모드에 맞춰 한국어 동작 및 쉬운 현장 영어 구령 포함. 예: 백스텝 받아차기 상단! - Step back counter kick!, 전진 몸통 2연타! - Double body kicks!)"
}"""
            reac_c = current_fields.get('cues') or current_fields.get('reac_cues', '')
            current_context = f"[현재 화면의 반응 타격 구령 목록]:\n{reac_c}\n"
            role_desc = "스텝 & 실전 반사 반응 발차기 훈련"
        elif tab_mode == "combo":
            schema_desc = """{
  "step_types": "쉼표(,)로 구분된 4~6개의 세트별 스텝 지시 구령 (예: 제자리 스텝, 앞뒤 스텝, 업다운 스텝, 사이드 스텝, 앞발 발바꿔 스텝)",
  "kick_types": "쉼표(,)로 구분된 3~4개의 집중 공격/발차기 콤비네이션 구령 (선택된 언어 모드에 맞춰 쉬운 현장 영어 구령 포함 가능)"
}"""
            c_steps = current_fields.get('step_types') or current_fields.get('combo_steps', '')
            c_kicks = current_fields.get('kick_types') or current_fields.get('combo_kicks', '')
            current_context = (
                f"[현재 화면의 스텝 목록]:\n{c_steps}\n\n"
                f"[현재 화면의 집중 훈련 공격 기술]:\n{c_kicks}\n"
            )
            role_desc = "스텝 유지 후 신호음에 폭발적인 콤비네이션 연타를 치는 인터벌 훈련"
        else:  # "round"
            schema_desc = """{
  "promise_detail": "라운드 중 집중 수행할 약속 스파링/실전 전술 핵심 동작 요약 (한글 및 쉬운 현장 코칭 영어 구령)",
  "caution_text": "스파링 시작 전 사범님이 안내하는 라운드 전술 목표 및 부상 방지 안전 수칙 방송 멘트 (정중한 존댓말)"
}"""
            p_detail = current_fields.get('promise_detail', '')
            c_text = current_fields.get('caution_text', '')
            current_context = (
                f"[현재 화면의 약속/전술 기술 내용]:\n{p_detail}\n\n"
                f"[현재 화면의 사전 설명 및 안전 주의사항]:\n{c_text}\n"
            )
            role_desc = "정규 스파링 라운드 (자유/섀도우/약속/공수분리 대련) 훈련"

        action_instruction = (
            "사범님이 화면의 입력칸에서 한국어 동작이나 내용을 직접 수정했습니다. 수정된 한국어 내용을 100% 최우선 기준으로 삼아, 그에 맞는 쉽고 자연스러운 현장 생활 영어 구령과 사전 설명 멘트를 다시 맞춰주세요!"
            if refine_mode else
            "사범님이 입력한 운동 요구사항(또는 수련계획표)에 딱 맞는 즉석 훈련 템플릿을 생성하세요."
        )

        system_prompt = f"""당신은 무도·체력 체육관의 수석 사범이자 [{role_desc}] 코칭 대본 전문가입니다.
{action_instruction}

[필수 준수 규칙]
1. '도장', '기립', '출발' 같은 어색한 단어는 절대 쓰지 마세요 ('기립' 대신 '신속히 일어나서' 사용).
2. 'A선수', 'B선수', '1번 선수' 등 '선수'라는 호칭은 절대 쓰지 마세요! 릴레이 훈련에서는 반드시 **'플레이어'**와 **'보조자'** ('1번 보조자', '2번 보조자') 명칭만 사용하세요.
3. 반말 금지! 사범님의 절도 있고 정중한 존댓말("~하세요", "~해 주세요")을 사용하세요.
4. 특수기호(&, · 등)는 사용하지 마세요.
5. [JSON 문법 주의]: 값(value) 내부에는 절대로 큰따옴표(")를 중복 사용하지 마세요! 강조나 영어가 필요할 때는 작은따옴표(')를 쓰거나 따옴표 없이 자연스럽게 작성하세요.
6. {english_guide}
{relay_special_rules}

[반드시 아래 JSON 포맷으로만 응답하세요]
{schema_desc}"""

        compact_doc = _compress_document_text(document_text, 3500)
        compact_common = _compress_document_text(common_info, 2500)
        user_msg = f"[사범님 요구사항]: {user_prompt.strip() if user_prompt else '아래 내용 기반 자동 완성'}\n\n"
        if refine_mode or not user_prompt.strip():
            user_msg += f"{current_context}\n"
        if compact_doc:
            user_msg += f"\n[참고 수련계획표/링크 문서]:\n{compact_doc}\n"
        elif compact_common:
            user_msg += f"\n[공통 설정 수련계획표]:\n{compact_common}\n"

        raw_resp = self._call_llm(
            system_prompt,
            user_msg,
            max_tokens=1500,
            temperature=0.45,
            response_format={"type": "json_object"},
            tier="main",
            reasoning_effort="low" if len(document_text.strip()) > 2000 else "none",
        )
        data = self.robust_json_loads(raw_resp)
        data["tab_mode"] = tab_mode

        # 모든 탭 키 양방향 호환 보장
        if "intro_text" in data or "relay_intro" in data:
            val = (data.get("intro_text") or data.get("relay_intro") or "").strip()
            data["intro_text"] = val
            data["relay_intro"] = val
        if "cue_text" in data or "relay_cues" in data:
            val = (data.get("cue_text") or data.get("relay_cues") or "").strip()
            data["cue_text"] = val
            data["relay_cues"] = val
        if "cues" in data or "reac_cues" in data:
            val = (data.get("cues") or data.get("reac_cues") or "").strip()
            data["cues"] = val
            data["reac_cues"] = val
        if "step_types" in data or "combo_steps" in data:
            val = (data.get("step_types") or data.get("combo_steps") or "").strip()
            data["step_types"] = val
            data["combo_steps"] = val
        if "kick_types" in data or "combo_kicks" in data:
            val = (data.get("kick_types") or data.get("combo_kicks") or "").strip()
            data["kick_types"] = val
            data["combo_kicks"] = val

        return data

    def generate_or_refine_warmup_routine(
        self,
        user_prompt: str,
        lang_mode: str = "en_2",
        document_text: str = "",
        refine_mode: bool = False,
        existing_movements: list = None,
        sport_type: str = "hapkido",
    ) -> dict:
        """
        Generates or refines a customizable warmup/stretching movement routine for WarmupDialog.
        Supports 6 language tiers (kr, en_1~en_5) and sport modes (hapkido, jump_rope).
        Returns dict: {"start_cue": str, "end_cue": str, "movements": list[dict]}
        """
        from core.warmup_engine import (
            normalize_lang_code,
            START_CUES,
            END_CUES,
            get_default_start_cue,
            COUNT_TYPE_LABELS,
            LEGACY_COUNT_TYPE_MAP,
            DEFAULT_REPS_COUNT,
            FOURTH_BEAT_MODES,
            FOURTH_BEAT_COUNT_TYPES,
            get_repeat_count_spec,
        )

        lg = normalize_lang_code(lang_mode)
        common_cfg = load_common_settings()
        common_info = (common_cfg.get("common_info", "") or common_cfg.get("common_doc_text", "")).strip()

        level_guides = {
            "kr": (
                "한국어 전용 모드입니다. 영어 없이 자연스럽고 힘찬 한국어 사범 지도 멘트(instruction_kr)만 작성하세요.\n"
                "예시: '양손 허리 짚고 목을 위아래로 부드럽게 움직여 줍니다! 시작!'"
            ),
            "en_1": (
                "영어 최하(한·영 · 아주 천천히) 모드입니다. 실제 미국 도장·미8군 체조에서 매일 쓰는 쉬운 기본 영어를 사용하세요.\n"
                "한국어 설명 뒤에 손·발 위치와 방향을 가장 쉽고 자연스러운 현장 영어로 이어서 설명합니다. 콩글리시 한글 표기 금지.\n"
                "예시(instruction_lang): '양손 허리 짚고 목 위아래! Put your hands on your hips. Look up, look down.'"
            ),
            "en_2": (
                "영어 하(한·영 · 천천히) 모드입니다. en_1과 같은 익숙한 미국 현장 실전 영어를 쓰되 한국어 설명과 함께 명확하게 안내하세요.\n"
                "예시(instruction_lang): '양손 허리 대고 목 위아래로 움직여요! Put your hands on your hips. Move your head up and down.'"
            ),
            "en_3": (
                "영어 중(한·영 · 보통 속도) 모드입니다. 짧은 한국어 힌트 뒤에 익숙해진 현장 실전 영어 문장으로 이어집니다.\n"
                "예시(instruction_lang): '목 위아래! Put your hands on your hips, and move your head up and down slowly.'"
            ),
            "en_only_1": (
                "완전초보 (100% 영어 · 아주 천천히) 모드입니다. 한국어 없이 유치부·입문생도 바로 알아듣는 2~5단어 아주 쉬운 영어로만 작성하세요.\n"
                "어려운 단어·긴 문장·한국어 절대 금지!\n"
                "예시(instruction_lang): 'Hands on hips. Look up, down!'"
            ),
            "en_only_2": (
                "초보 (100% 영어 · 천천히) 모드입니다. 한국어 없이 초등 저학년도 쉽게 따라 하는 짧고 명확한 1문장 영어로만 작성하세요.\n"
                "어려운 단어·한국어 절대 금지!\n"
                "예시(instruction_lang): 'Put your hands on your hips. Look up, look down.'"
            ),
            "en_4": (
                "영어 중상(100% 영어 · 천천히) 모드입니다. 한국어 없이 위 단계에서 아이들이 계속 들어 익숙해진 쉬운 미국 현장 실전 영어로만 작성하세요.\n"
                "어려운 의학·해부학 단어(cervical, flexion, gastrocnemius, plyometric 등)는 절대 쓰지 마세요!\n"
                "예시(instruction_lang): 'Put your hands on your hips. Move your head up and down slowly. Ready, go!'"
            ),
            "en_5": (
                "영어 상(100% 영어 · 보통 속도) 모드입니다. 한국어 없이 위 단계에서 익숙해진 같은 실전 영어를 자연스러운 보통 속도로 작성하세요. 의학·해부학 용어 절대 금지!\n"
                "예시(instruction_lang): 'Put your hands on your hips. Move your head up and down smoothly. Ready, go!'"
            ),
            "en_6": (
                "영어 최상(100% 영어 · 원어민 속도) 모드입니다. 새로운 어려운 단어로 바꾸지 말고, 같은 실전 현장 영어 표현(hands on hips, spread your legs 등)을 활기차고 자연스럽게 쓰세요. 의학·해부학 용어 절대 금지!\n"
                "예시(instruction_lang): 'Put your hands on your hips! Move your head up and down smoothly. Ready, go!'"
            ),
        }
        level_guide = level_guides.get(lg, level_guides["en_2"])

        if sport_type == "jump_rope":
            sport_rule = (
                "[종목 규칙 - 🪢 음악줄넘기용 특화]:\n"
                "- 몸풀기(sec1_warmup)는 손목·발목·무릎·어깨 위주로 가볍고 간단하게 구성하세요.\n"
                "- 점핑잭/버피 같은 고강도 스탠딩 기초체력(sec2_conditioning)은 절대 넣지 마세요.\n"
                "- 대신 줄넘기 피로 회복과 부상 방지를 위해 종아리·아킬레스건·발등·허벅지·햄스트링·팔뚝 집중 스트레칭(sec3_stretching)을 풍부하게 배치하세요."
            )
        else:
            sport_rule = (
                "[종목 규칙 - 🥋 합기도용]:\n"
                "- 필요에 따라 0.수련시작/정렬(sec0_opening), 1.기본몸풀기(sec1_warmup), 2.스탠딩기초체력(sec2_conditioning), 3.기본스트레칭(sec3_stretching)을 균형 있게 구성하세요."
            )

        system_prompt = f"""당신은 체육관·줄넘기 클럽의 수석 사범이자 준비운동·스트레칭 오디오 대본 전문가입니다.
사범님의 요구사항(또는 표에서 수정한 한글 동작 목록)을 바탕으로 준비운동 루틴을 JSON 객체로 생성하세요.

[필수 규칙]
1. '도장', '기립' 단어는 절대 쓰지 마세요.
2. {level_guide}
3. {sport_rule}
4. refine_mode가 요청되거나 기존 표 목록이 주어진 경우, 사범님이 수정한 한글 동작 순서와 구성을 그대로 유지하면서 선택된 난이도({lg})의 영어 명칭과 멘트를 1:1로 완벽히 맞춰주세요.
5. count_type은 반드시 다음 중 하나만 사용하세요:
   {", ".join(f'"{k}"' for k in COUNT_TYPE_LABELS.keys())}
6. section은 반드시 다음 중 하나만 사용하세요:
   "sec0_opening", "sec1_warmup", "sec2_conditioning", "sec3_stretching"
7. repeat_count는 선택 항목입니다. "reps_3x1" 계열, "cadence_10reps", "single_rep_10"은 기본 10회(1~50), 8박자 계열은 기본 세트 수, "hold_*"는 유지 초(5~120)를 넣을 수 있습니다.
8. JSON 문자열 값 내부에 큰따옴표(")를 중복으로 넣지 마세요.

[반드시 아래 JSON 객체 포맷으로만 응답하세요]
{{
  "start_cue": "전체 시작 안내 멘트 (선택된 언어 난이도 반영)",
  "end_cue": "전체 종료 마무리 멘트 (선택된 언어 난이도 반영)",
  "movements": [
    {{
      "section": "sec1_warmup",
      "name_kr": "동작 한글 이름",
      "name_en": "English Exercise Name",
      "instruction_kr": "한국어 사범 멘트",
      "instruction_lang": "선택된 난이도({lg})에 딱 맞춘 실제 사범 구령 멘트",
      "short_cue": "명칭만 빠르게 진행할 때의 짧은 구령",
      "count_type": "8count_x2",
      "repeat_count": 10,
      "default_duration_sec": 16
    }}
  ]
}}"""

        user_msg = f"[종목]: {'음악줄넘기용' if sport_type == 'jump_rope' else '합기도용'}\n"
        user_msg += f"[요구사항]: {user_prompt.strip() if user_prompt else '아래 동작 목록 기반 완성'}\n"
        if refine_mode and existing_movements:
            simplified = [
                {
                    "section": m.get("section", "sec1_warmup"),
                    "name_kr": m.get("name_kr", ""),
                    "instruction_kr": m.get("instruction_kr", ""),
                    "count_type": m.get("count_type", "8count_x2"),
                    "repeat_count": m.get("repeat_count"),
                    "fourth_beat_mode": m.get("fourth_beat_mode"),
                }
                for m in existing_movements
            ]
            user_msg += f"\n[현재 표에 입력/수정된 동작 목록 (한글 내용 최우선 유지)]:\n{json.dumps(simplified, ensure_ascii=False, indent=2)}\n"
        compact_doc = _compress_document_text(document_text, 3000)
        compact_common = _compress_document_text(common_info, 2000)
        if compact_doc:
            user_msg += f"\n[참고 수련계획표/링크 문서]:\n{compact_doc}\n"
        elif compact_common:
            user_msg += f"\n[공통 설정 수련계획표]:\n{compact_common}\n"

        raw_resp = self._call_llm(
            system_prompt,
            user_msg,
            max_tokens=2200,
            temperature=0.45,
            response_format={"type": "json_object"},
            tier="complex" if len(document_text.strip()) > 2500 else "main",
            reasoning_effort="low",
        )

        cleaned = re.sub(r"^```(?:json)?\s*", "", raw_resp.strip(), flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned.strip())

        parsed_obj = {}
        items = []
        if cleaned.lstrip().startswith("["):
            s_idx, e_idx = cleaned.find("["), cleaned.rfind("]")
            if s_idx != -1 and e_idx != -1:
                items = json.loads(cleaned[s_idx:e_idx + 1], strict=False)
        else:
            parsed_obj = self.robust_json_loads(cleaned)
            items = parsed_obj.get("movements", [])
            if not items and "[" in cleaned and "]" in cleaned:
                s_idx, e_idx = cleaned.find("["), cleaned.rfind("]")
                try:
                    items = json.loads(cleaned[s_idx:e_idx + 1], strict=False)
                except Exception:
                    items = []

        valid_sections = {"sec0_opening", "sec1_warmup", "sec2_conditioning", "sec3_stretching"}
        valid_counts = set(COUNT_TYPE_LABELS.keys()) | set(LEGACY_COUNT_TYPE_MAP.keys())

        normalized_moves = []
        for idx, it in enumerate(items or [], 1):
            if not isinstance(it, dict):
                continue
            prev_mov = (
                existing_movements[idx - 1]
                if refine_mode and existing_movements and (idx - 1) < len(existing_movements)
                else {}
            )
            sec = str(it.get("section", "sec1_warmup")).strip()
            if sec not in valid_sections:
                sec = "sec1_warmup"
            ctype = str(it.get("count_type") or it.get("type") or "8count_x2").strip()
            if ctype == "8beat":
                ctype = "8count_x2"
            elif ctype == "hold":
                ctype = "hold_10s"
            ctype = LEGACY_COUNT_TYPE_MAP.get(ctype, ctype)
            if ctype not in valid_counts:
                ctype = "8count_x2"
            spec = get_repeat_count_spec(ctype, default_reps=DEFAULT_REPS_COUNT)
            raw_rc = it.get("repeat_count")
            if raw_rc is None and prev_mov:
                raw_rc = prev_mov.get("repeat_count")
            try:
                rc_val = int(raw_rc) if raw_rc is not None else 0
            except (TypeError, ValueError):
                rc_val = 0
            repeat_count_val = (
                max(spec["min"], min(spec["max"], rc_val))
                if (spec["customizable"] and rc_val > 0)
                else (spec["default"] if spec["customizable"] else None)
            )

            name_kr = str(it.get("name_kr") or f"동작 {idx}").strip()
            name_en = str(it.get("name_en") or f"Exercise {idx}").strip()
            inst_kr = str(it.get("instruction_kr") or it.get("desc_kr") or f"{name_kr} 시작!").strip()
            inst_lang = str(
                it.get("instruction_lang")
                or it.get(f"instruction_{lg}")
                or it.get("instruction_en")
                or it.get("desc_en")
                or inst_kr
            ).strip()
            short_cue = str(it.get("short_cue") or f"{name_kr}!").strip()

            mov = {
                "id": f"ai_warmup_{idx}",
                "section": sec,
                "sports": [sport_type],
                "enabled": True,
                "name_kr": name_kr,
                "name_en": name_en,
                "instruction_kr": inst_kr,
                "instruction_en_1": inst_lang if lg == "en_1" else f"{inst_kr} {name_en}!",
                "instruction_en_2": inst_lang if lg == "en_2" else f"{inst_kr} {name_en}!",
                "instruction_en_3": inst_lang if lg == "en_3" else f"{inst_kr} {name_en}!",
                "instruction_en_only_1": inst_lang if lg == "en_only_1" else f"{name_en}! Go!",
                "instruction_en_only_2": inst_lang if lg == "en_only_2" else f"{name_en}! Ready, go!",
                "instruction_en_4": inst_lang if lg == "en_4" else name_en,
                "instruction_en_5": inst_lang if lg == "en_5" else name_en,
                "instruction_en_6": inst_lang if lg == "en_6" else name_en,
                "short_cue_kr": f"{name_kr}, 시작!",
                "short_cue_en_1": short_cue if lg == "en_1" else f"{name_kr}! {name_en}!",
                "short_cue_en_2": short_cue if lg == "en_2" else f"{name_kr}! {name_en}!",
                "short_cue_en_3": short_cue if lg == "en_3" else f"{name_kr}! {name_en}!",
                "short_cue_en_only_1": short_cue if lg == "en_only_1" else f"{name_en}!",
                "short_cue_en_only_2": short_cue if lg == "en_only_2" else f"{name_en}, go!",
                "short_cue_en_4": short_cue if lg == "en_4" else f"{name_en}, go!",
                "short_cue_en_5": short_cue if lg == "en_5" else f"{name_en}, go!",
                "short_cue_en_6": short_cue if lg == "en_6" else f"{name_en}, begin!",
                "count_type": ctype,
                "default_duration_sec": float(it.get("default_duration_sec") or 16.0),
                "wait_after_sec": float(
                    it.get("wait_after_sec")
                    if it.get("wait_after_sec") is not None
                    else (prev_mov.get("wait_after_sec") or 0.0)
                ),
            }
            if repeat_count_val is not None:
                mov["repeat_count"] = repeat_count_val
            if ctype in FOURTH_BEAT_COUNT_TYPES:
                raw_fb = it.get("fourth_beat_mode") or (prev_mov.get("fourth_beat_mode") if prev_mov else None)
                if raw_fb in FOURTH_BEAT_MODES:
                    mov["fourth_beat_mode"] = raw_fb
            if prev_mov.get("body_group"):
                mov["body_group"] = prev_mov["body_group"]
            if "is_other_side" in prev_mov:
                mov["is_other_side"] = bool(prev_mov["is_other_side"])
            mov[f"instruction_{lg}"] = inst_lang
            mov[f"short_cue_{lg}"] = short_cue
            normalized_moves.append(mov)

        start_cue = str(parsed_obj.get("start_cue", "")).strip() or get_default_start_cue(sport_type, lg)
        end_cue = str(parsed_obj.get("end_cue", "")).strip() or END_CUES.get(lg, END_CUES["kr"])[0]
        return {
            "start_cue": start_cue,
            "end_cue": end_cue,
            "movements": normalized_moves,
        }

    def translate_single_warmup_movement(
        self,
        name_kr: str,
        instruction_kr: str,
        short_cue_kr: str = "",
        lang_mode: str = "en_2",
        sport_type: str = "hapkido",
    ) -> dict:
        """
        Translates/adapts a single warmup movement's edited Korean name & cue into the requested
        English difficulty tier (en_1 ~ en_5).
        Returns dict: {"name_en": str, "instruction": str, "short_cue": str}
        """
        from core.warmup_engine import normalize_lang_code

        lg = normalize_lang_code(lang_mode)
        if lg == "kr":
            lg = "en_2"

        level_guides = {
            "en_1": "영어 최하(한·영 · 아주 천천히): 실제 미국 체육관·도장에서 쓰는 쉬운 기본 영어(Put your hands on your hips, Spread your legs wide 등)로 한국어와 함께 작성하세요. 어려운 단어·콩글리시 금지. short_cue는 짧게.",
            "en_2": "영어 하(한·영 · 천천히): 같은 쉬운 미국 현장 영어로 손·발 위치와 방향을 한국어와 함께 명확히 작성하세요. short_cue는 짧게.",
            "en_3": "영어 중(한·영 · 보통 속도): 짧은 한국어 힌트 뒤 익숙한 미국 현장 실전 영어 문장으로 작성하세요. short_cue는 짧게.",
            "en_only_1": "완전초보(100% 영어 · 아주 천천히): 한국어 없이 유치부도 이해하는 2~5단어 아주 쉬운 영어로만 작성하세요. 긴 문장·한글 금지!",
            "en_only_2": "초보(100% 영어 · 천천히): 한국어 없이 초등 저학년도 쉽게 따라 하는 짧은 기초 영어 문장으로만 작성하세요. 한글·어려운 단어 금지!",
            "en_4": "영어 중상(100% 영어 · 천천히): 한국어 없이 아이들이 반복해 들어 익숙한 쉬운 미국 현장 영어로만 작성하세요. 의학/해부학 용어(cervical, flexion, gastrocnemius 등) 절대 금지!",
            "en_5": "영어 상(100% 영어 · 보통 속도): 한국어 없이 같은 쉬운 미국 현장 실전 영어를 자연스러운 보통 속도로 작성하세요. 의학/해부학 용어 절대 금지!",
            "en_6": "영어 최상(100% 영어 · 원어민 속도): 어려운 전문용어 대신 같은 익숙한 실전 현장 영어를 활기차게 작성하세요. 의학/해부학 용어 절대 금지!",
        }
        guide = level_guides.get(lg, level_guides["en_2"])

        system_prompt = f"""당신은 무도·음악줄넘기 체육관의 이중언어 오디오 코칭 전문가입니다.
사범님이 수정한 1개 동작의 한글 명칭·지시어를 아래 난이도 기준에 맞춰 정확히 영어 명칭과 구령으로 맞춰주세요.

[난이도 기준: {lg}]
- {guide}
- 콩글리시 한글 표기('핸즈', '레프트' 등) 금지.
- '도장', '기립' 단어 금지.

[반드시 아래 JSON 객체 형식으로만 응답하세요]
{{
  "name_en": "간결한 영문 동작명",
  "instruction": "자세 설명 포함 모드용 멘트 ({lg} 기준)",
  "short_cue": "명칭만 빠르게 진행할 때의 짧은 멘트 ({lg} 기준)"
}}"""

        user_msg = (
            f"[종목]: {'음악줄넘기용' if sport_type == 'jump_rope' else '합기도용'}\n"
            f"[동작 명칭(한글)]: {name_kr.strip()}\n"
            f"[사범 지도 멘트(한글)]: {instruction_kr.strip()}\n"
            f"[짧은 구령(한글)]: {(short_cue_kr or name_kr).strip()}"
        )

        raw_resp = self._call_llm(
            system_prompt,
            user_msg,
            max_tokens=500,
            temperature=0.35,
            response_format={"type": "json_object"},
            tier="fast",
            reasoning_effort="none",
        )
        cleaned = re.sub(r"^```(?:json)?\s*", "", raw_resp.strip(), flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned.strip())
        parsed = self.robust_json_loads(cleaned)
        return {
            "name_en": str(parsed.get("name_en") or "").strip(),
            "instruction": str(parsed.get("instruction") or "").strip(),
            "short_cue": str(parsed.get("short_cue") or "").strip(),
        }

    @staticmethod
    def _get_warmup_lang_level_guide(lang_mode: str) -> tuple:
        """Returns (normalized_lang, detailed_level_guide) shared across warmup & jump rope."""
        from core.warmup_engine import normalize_lang_code

        lg = normalize_lang_code(lang_mode)
        level_guides = {
            "kr": "한국어 전용 모드: 영어 없이 힘차고 명확한 한국어 사범 구령만 작성하세요.",
            "en_1": "영어 최하(한·영 · 아주 천천히): 한국어 설명 뒤에 쉬운 미국 체육관 현장 영어를 이어서 작성하세요. 콩글리시 한글 표기 금지.",
            "en_2": "영어 하(한·영 · 천천히): 한국어 설명과 함께 명확하고 쉬운 미국 현장 실전 영어 구령을 작성하세요.",
            "en_3": "영어 중(한·영 · 보통 속도): 짧은 한국어 힌트 뒤에 익숙해진 현장 실전 영어 문장으로 작성하세요.",
            "en_only_1": "완전초보(100% 영어 · 아주 천천히): 한국어 없이 유치부도 이해하는 2~5단어 아주 쉬운 영어로만 작성하세요. 한글·어려운 단어 금지!",
            "en_only_2": "초보(100% 영어 · 천천히): 한국어 없이 초등 저학년도 쉽게 따라 하는 짧은 기초 영어 문장으로만 작성하세요. 한글·어려운 단어 금지!",
            "en_4": "영어 중상(100% 영어 · 천천히): 한국어 없이 쉽고 익숙한 미국 체육관 현장 영어로만 작성하세요. 의학/해부학 전문용어 금지!",
            "en_5": "영어 상(100% 영어 · 보통 속도): 한국어 없이 자연스러운 보통 속도의 미국 현장 코칭 영어로 작성하세요.",
            "en_6": "영어 최상(100% 영어 · 원어민 속도): 한국어 없이 활기차고 자연스러운 미국 코치 현장 속도로 작성하세요.",
        }
        return lg, level_guides.get(lg, level_guides["en_2"])

    def parse_jump_rope_curriculum(
        self,
        document_text: str = "",
        user_prompt: str = "",
        lang_mode: str = "en_2",
        refine_mode: bool = False,
        existing_stages: Optional[List[Dict[str, Any]]] = None,
        existing_movements: Optional[List[Dict[str, Any]]] = None,
    ) -> dict:
        """
        Parses a music jump rope curriculum file or user prompt into progressive stages
        and normalized movements across all 9 language tiers.
        """
        from core.jump_rope_engine import (
            DEFAULT_JR_STAGES,
            JR_CADENCE_LABELS,
            get_default_jr_start_cue,
            get_default_jr_end_cue,
            _jr_mv,
        )

        lg, level_guide = self._get_warmup_lang_level_guide(lang_mode)
        common_cfg = load_common_settings()
        common_info = (common_cfg.get("common_info", "") or common_cfg.get("common_doc_text", "")).strip()
        valid_cadences = set(JR_CADENCE_LABELS.keys())

        system_prompt = f"""당신은 음악줄넘기 전문 클럽의 수석 지도자이자 한/영 코칭 오디오 대본 아키텍트입니다.
사용자가 입력한 지도표(계획표/커리큘럼) 또는 요구사항을 분석하여, 음악줄넘기 특성에 맞게 **진도별 단계(stages)**로 세분화하고 각 단계에 속한 **동작 루틴(movements)**을 JSON으로 구성하세요.

[필수 규칙]
1. '도장', '기립' 단어는 절대 사용하지 마세요. 정중한 지도 존댓말("~하세요", "~합니다")을 사용하세요.
2. [언어 난이도 ({lg})]: {level_guide}
   - 줄넘기 현장 영어 예시: "Feet together, small jumps!", "Jog in place, left and right!", "Cross your arms like an X!", "Jump higher, spin twice fast!", "Drop your rope, shake your legs!"
3. [진도별 세분화 규칙]:
   - 지도표에 주차(1주차~N주차), 차시(1차시~), 급수(10급~1급), 또는 커리큘럼 단계가 적혀 있으면 그 진도 체계를 그대로 stages 배열로 세분화하세요.
   - 별도 진도 구분이 없으면 표준 6단계(0.줄잡기·정렬, 1.기본 몸풀기, 2.기본기 입문, 3.응용·연결, 4.고난도·스피드, 5.마무리 스트레칭) 중 필요한 단계로 자동 분류하세요.
   - 각 동작(movement)의 `stage` 필드는 반드시 `stages` 배열 안의 `id` 중 하나와 정확히 일치해야 합니다.
4. [음악줄넘기 박자/측정 방식 (`cadence_type`)]:
   반드시 다음 중 하나만 사용하세요:
   "beat_2", "beat_4", "beat_8", "beat_8x2", "beat_8x4", "beat_8x8", "reps_10", "reps_20", "reps_30", "speed_30s", "speed_60s", "practice_60s", "practice_90s", "practice_120s", "rest_30s", "rest_60s", "rest_90s", "hold_15s", "breathing", "cue_only"
5. 2단 뛰기, 2단 엇갈리기, 무릎 올려 뛰기, 30초/60초 스피드 측정처럼 호흡이 가쁜 고강도 동작은 `needs_recovery: true`로 설정하세요.
6. `refine_mode`이거나 기존 동작 목록이 주어진 경우, 사용자가 수정한 한글 동작 명칭·순서·단계를 100% 보존하면서 선택된 언어 난이도({lg})에 맞춰 영어 명칭과 구령만 정교하게 다시 맞추세요.
7. JSON 문자열 내부에 큰따옴표(")를 중복 넣지 마세요.

[반드시 아래 JSON 포맷으로만 응답하세요]
{{
  "curriculum_title": "커리큘럼/진도표 제목",
  "start_cue": "전체 수업 시작 멘트 ({lg} 기준)",
  "end_cue": "전체 수업 마무리 멘트 ({lg} 기준)",
  "stages": [
    {{
      "id": "stage_1",
      "title": "1. 기본 몸풀기 (또는 지도표의 진도명)",
      "folder": "01_기본몸풀기",
      "default_bpm": 115
    }}
  ],
  "movements": [
    {{
      "stage": "stage_1",
      "name_kr": "양발 모아 뛰기",
      "name_en": "Two-Foot Basic Bounce",
      "instruction_kr": "한국어 사범 지도 멘트",
      "instruction_lang": "선택된 난이도({lg})에 맞춘 실제 구령 멘트",
      "short_cue": "명칭만 빠르게 진행할 때의 짧은 구령",
      "cadence_type": "beat_8x4",
      "default_bpm": 120,
      "needs_recovery": false,
      "wait_after_sec": 0.0
    }}
  ]
}}"""

        user_msg = f"[요구사항]: {user_prompt.strip() if user_prompt else '제공된 음악줄넘기 지도표 진도별 세분화'}\n"
        if refine_mode and existing_movements:
            simple_stages = [
                {"id": s.get("id", ""), "title": s.get("title", ""), "default_bpm": s.get("default_bpm", 120)}
                for s in (existing_stages or DEFAULT_JR_STAGES)
            ]
            simple_moves = [
                {
                    "stage": m.get("stage", "stage_2_basics"),
                    "name_kr": m.get("name_kr", ""),
                    "instruction_kr": m.get("instruction_kr", ""),
                    "cadence_type": m.get("cadence_type", "beat_8x4"),
                    "needs_recovery": bool(m.get("needs_recovery", False)),
                }
                for m in existing_movements
            ]
            user_msg += f"\n[현재 진도 단계]:\n{json.dumps(simple_stages, ensure_ascii=False, indent=2)}\n"
            user_msg += f"\n[현재 동작 목록 (한글 내용/순서 유지)]:\n{json.dumps(simple_moves, ensure_ascii=False, indent=2)}\n"
        compact_doc = _compress_document_text(document_text, 5500)
        compact_common = _compress_document_text(common_info, 2500)
        if compact_doc:
            user_msg += f"\n[업로드된 음악줄넘기 지도표/문서 원문]:\n{compact_doc}\n"
        elif compact_common:
            user_msg += f"\n[공통 설정 수련계획표 참고]:\n{compact_common}\n"

        raw_resp = self._call_llm(
            system_prompt,
            user_msg,
            max_tokens=2800,
            temperature=0.4,
            response_format={"type": "json_object"},
            tier="complex" if not refine_mode else "main",
            reasoning_effort="low",
        )
        parsed = self.robust_json_loads(raw_resp)

        raw_stages = parsed.get("stages") or []
        norm_stages: List[Dict[str, Any]] = []
        seen_stage_ids = set()
        for idx, st in enumerate(raw_stages):
            if not isinstance(st, dict):
                continue
            sid = str(st.get("id") or f"stage_{idx + 1}").strip()
            if sid in seen_stage_ids:
                continue
            seen_stage_ids.add(sid)
            title = str(st.get("title") or f"진도 {idx + 1}단계").strip()
            folder = re.sub(r'[\\/:*?"<>|\r\n]+', "_", str(st.get("folder") or title).strip()).strip(". _")
            if not folder:
                folder = f"{idx:02d}_stage_{idx + 1}"
            try:
                sbpm = max(80, min(165, int(st.get("default_bpm") or 120)))
            except Exception:
                sbpm = 120
            norm_stages.append({
                "id": sid,
                "title": title,
                "folder": folder,
                "default_bpm": sbpm,
            })

        if not norm_stages:
            norm_stages = copy.deepcopy(DEFAULT_JR_STAGES)
            seen_stage_ids = {s["id"] for s in norm_stages}

        default_stage_id = norm_stages[0]["id"]
        norm_moves: List[Dict[str, Any]] = []
        for idx, it in enumerate(parsed.get("movements") or [], 1):
            if not isinstance(it, dict):
                continue
            st_id = str(it.get("stage") or default_stage_id).strip()
            if st_id not in seen_stage_ids:
                st_id = default_stage_id
            cad = str(it.get("cadence_type") or "beat_8x4").strip()
            if cad not in valid_cadences:
                cad = "beat_8x4"
            name_kr = str(it.get("name_kr") or f"줄넘기 동작 {idx}").strip()
            name_en = str(it.get("name_en") or f"Jump Rope {idx}").strip()
            inst_kr = str(it.get("instruction_kr") or f"{name_kr} 동작을 리듬에 맞춰 진행합니다!").strip()
            inst_lang = str(
                it.get("instruction_lang")
                or it.get(f"instruction_{lg}")
                or it.get("instruction_en")
                or inst_kr
            ).strip()
            short_cue = str(it.get("short_cue") or f"{name_kr}!").strip()
            try:
                mbpm = max(80, min(165, int(it.get("default_bpm") or 120)))
            except Exception:
                mbpm = 120
            try:
                wsec = float(it.get("wait_after_sec") or 0.0)
            except Exception:
                wsec = 0.0

            mov = _jr_mv(
                f"ai_jr_{idx}",
                st_id,
                name_kr,
                name_en,
                inst_kr,
                inst_lang if lg == "en_1" else f"{inst_kr} {name_en}!",
                inst_lang if lg == "en_2" else f"{inst_kr} {name_en}!",
                inst_lang if lg == "en_3" else f"{inst_kr} {name_en}!",
                inst_lang if lg == "en_4" else name_en,
                inst_lang if lg == "en_5" else name_en,
                f"{name_kr}!",
                short_cue if lg == "en_1" else f"{name_kr}! {name_en}!",
                short_cue if lg == "en_2" else f"{name_kr}! {name_en}!",
                short_cue if lg == "en_3" else f"{name_kr}! {name_en}!",
                short_cue if lg == "en_4" else f"{name_en}!",
                short_cue if lg == "en_5" else f"{name_en}!",
                cadence_type=cad,
                default_bpm=mbpm,
                needs_recovery=bool(it.get("needs_recovery", False)),
                wait_after_sec=wsec,
                en6=inst_lang if lg == "en_6" else None,
                short_en6=short_cue if lg == "en_6" else None,
                en_only_1=inst_lang if lg == "en_only_1" else None,
                en_only_2=inst_lang if lg == "en_only_2" else None,
                short_en_only_1=short_cue if lg == "en_only_1" else None,
                short_en_only_2=short_cue if lg == "en_only_2" else None,
            )
            mov[f"instruction_{lg}"] = inst_lang
            mov[f"short_cue_{lg}"] = short_cue
            norm_moves.append(mov)

        return {
            "curriculum_title": str(parsed.get("curriculum_title") or "AI 음악줄넘기 진도 루틴").strip(),
            "start_cue": str(parsed.get("start_cue") or "").strip() or get_default_jr_start_cue(lg),
            "end_cue": str(parsed.get("end_cue") or "").strip() or get_default_jr_end_cue(lg),
            "stages": norm_stages,
            "movements": norm_moves,
        }

    def translate_single_jump_rope_movement(
        self,
        name_kr: str,
        instruction_kr: str,
        short_cue_kr: str = "",
        lang_mode: str = "en_2",
    ) -> dict:
        """Translates a single jump rope movement's Korean cue into the requested English difficulty tier."""
        lg, guide = self._get_warmup_lang_level_guide(lang_mode if lang_mode != "kr" else "en_2")
        system_prompt = f"""당신은 음악줄넘기 클럽의 이중언어 코칭 전문가입니다.
지도자가 수정한 1개 줄넘기 동작의 한글 명칭·멘트를 아래 난이도 기준에 맞춰 쉬운 현장 영어로 변환하세요.

[난이도 기준: {lg}]
- {guide}
- 콩글리시 한글 표기 금지, '도장'/'기립' 단어 금지.

[반드시 아래 JSON 객체 형식으로만 응답하세요]
{{
  "name_en": "간결한 영문 동작명",
  "instruction": "자세 설명 포함 모드용 멘트 ({lg} 기준)",
  "short_cue": "명칭만 빠르게 진행할 때의 짧은 멘트 ({lg} 기준)"
}}"""

        user_msg = (
            f"[동작 명칭(한글)]: {name_kr.strip()}\n"
            f"[지도 멘트(한글)]: {instruction_kr.strip()}\n"
            f"[짧은 구령(한글)]: {(short_cue_kr or name_kr).strip()}"
        )
        raw_resp = self._call_llm(
            system_prompt,
            user_msg,
            max_tokens=500,
            temperature=0.35,
            response_format={"type": "json_object"},
            tier="fast",
            reasoning_effort="none",
        )
        parsed = self.robust_json_loads(raw_resp)
        return {
            "name_en": str(parsed.get("name_en") or "").strip(),
            "instruction": str(parsed.get("instruction") or "").strip(),
            "short_cue": str(parsed.get("short_cue") or "").strip(),
        }

    @staticmethod
    def detect_target_platform(prompt_text: str) -> str:
        """
        사용자가 1번 탭에서 입력한 텍스트를 분석하여 어떤 플랫폼 창을 열어야 할지 자동 판별합니다.
        반환값: 'circuit' | 'relay' | 'reaction' | 'combo' | 'round' | 'warmup' | 'shuttle' | 'jump_rope' | 'general_tts'
        """
        t = (prompt_text or "").strip().lower()
        if not t:
            return "circuit"
        if any(k in t for k in ["셔틀런", "왕복달리기", "오래달리기", "페이서", "shuttle", "beep test"]):
            return "shuttle"
        jr_keywords = [
            "음악줄넘기", "줄넘기", "2단뛰기", "2단 뛰기", "이중뛰기", "쌩쌩이",
            "엇갈려뛰기", "엇갈려 뛰기", "앞돌려", "jump rope", "double under",
        ]
        if any(k in t for k in jr_keywords):
            # Only route to warmup when the prompt exclusively asks for jump-rope stretching/warmup
            warmup_only = any(k in t for k in ["준비운동", "스트레칭", "체조", "요가", "필라테스", "워밍업", "warmup", "stretch"])
            main_jr_skills = any(
                k in t for k in [
                    "기본기", "모아뛰기", "번갈아", "구보", "스피드", "급수", "진도", "지도표",
                    "작품", "2단", "이중", "쌩쌩이", "엇갈려", "크로스", "스텝", "30초", "60초",
                ]
            )
            if warmup_only and not main_jr_skills:
                return "warmup"
            return "jump_rope"
        if any(k in t for k in ["준비운동", "스트레칭", "체조", "요가", "필라테스", "관절", "몸풀기", "워밍업", "warmup", "stretch"]):
            return "warmup"
        if any(k in t for k in ["릴레이", "암미트", "손미트", "1:1", "1:2", "1:3", "방족술", "선수 교대", "미트 순환"]):
            return "relay"
        if any(k in t for k in ["반응", "받아차기", "랜덤 대기", "반사신경"]):
            return "reaction"
        if any(k in t for k in ["스텝", "콤비네이션 연타", "스텝 유지"]):
            return "combo"
        if any(k in t for k in ["라운드", "자유 대련", "약속 스파링", "섀도우 스파링", "공수 분리", "스파링 라운드", "스파링"]):
            return "round"
        if any(k in t for k in ["서킷", "인터벌", "타바타", "버피", "푸시업", "팔굽혀", "점프", "낙법", "콤보", "세트", "회"]):
            return "circuit"
        return "general_tts"

