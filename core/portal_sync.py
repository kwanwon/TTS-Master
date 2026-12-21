"""Desktop <-> Web Portal 2-way Cloud Sync client (Scheduler & Settings)."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlparse

import requests

from core.ai_generator import (
    detect_key_provider,
    load_ai_env,
    load_common_settings,
    load_gemini_env,
    save_ai_env_keys,
    save_common_settings,
    save_gemini_api_key,
)
from core.serial_auth import SerialAuth

DEFAULT_PORTAL_URL = "http://129.225.239.250"
SESSION_NAMES = ["수련1", "수련2", "수련3", "수련4", "수련5", "수련6"]


def _sync_config_path() -> Path:
    cfg_dir = Path(SerialAuth().config_dir)
    cfg_dir.mkdir(parents=True, exist_ok=True)
    return cfg_dir / "portal_sync.json"


def get_portal_url() -> str:
    env_url = os.environ.get("AIMASTER_PORTAL_URL", "").strip()
    if env_url:
        return env_url.rstrip("/")
    fp = _sync_config_path()
    if fp.is_file():
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
            u = str(data.get("portal_url", "") or "").strip()
            if u:
                return u.rstrip("/")
        except Exception:
            pass
    return DEFAULT_PORTAL_URL


def save_portal_url(url: str) -> str:
    clean = (url or "").strip().rstrip("/") or DEFAULT_PORTAL_URL
    fp = _sync_config_path()
    data: Dict[str, Any] = {}
    if fp.is_file():
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["portal_url"] = clean
    fp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return clean


def _get_desktop_headers(serial_override: str = "") -> Dict[str, str]:
    serial = (serial_override or "").strip() or SerialAuth().load_config().get("serial_number", "").strip()
    if not serial:
        raise RuntimeError("PC 프로그램에 등록된 시리얼 번호가 없습니다. 먼저 시리얼 인증을 완료해 주세요.")
    return {
        "X-Portal-Client": "desktop",
        "X-Portal-Serial": serial,
    }


def _file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _safe_filename(raw: str, fallback: str = "audio") -> str:
    txt = re.sub(r"[\\/:*?\"<>|\r\n\t]+", "_", (raw or "").strip())
    return (txt[:60] or fallback).strip()


def _is_ip_url(url: str) -> bool:
    try:
        host = urlparse(url).hostname or ""
        ipaddress.ip_address(host)
        return True
    except Exception:
        return False


_SESSION_LOCAL = threading.local()


def _http_request(method: str, url: str, **kwargs) -> requests.Response:
    """Executes HTTP request using thread-local Keep-Alive session, bypassing proxy env vars for direct-IP portal URLs."""
    direct_ip = _is_ip_url(url)
    attr = "direct_session" if direct_ip else "proxy_session"
    sess = getattr(_SESSION_LOCAL, attr, None)
    if sess is None:
        sess = requests.Session()
        if direct_ip:
            sess.trust_env = False
        setattr(_SESSION_LOCAL, attr, sess)
    return sess.request(method, url, **kwargs)


def push_settings_only(
    portal_url: Optional[str] = None,
    serial_override: str = "",
) -> Dict[str, Any]:
    """Pushes local Gemini API key and common dojo notes to the user's encrypted cloud settings."""
    base_url = (portal_url or get_portal_url()).rstrip("/")
    headers = _get_desktop_headers(serial_override)
    ai_cfg = load_ai_env()
    common_cfg = load_common_settings()
    payload = {
        "gemini_api_key": (ai_cfg.get("OPENAI_API_KEY") or ai_cfg.get("GEMINI_API_KEY") or "").strip(),
        "gdrive_url": (common_cfg.get("gdrive_url") or "").strip(),
        "common_info": (common_cfg.get("common_info") or "").strip(),
    }
    resp = _http_request(
        "PUT",
        f"{base_url}/api/sync/settings",
        json=payload,
        headers=headers,
        timeout=20,
    )
    if not resp.ok:
        raise RuntimeError(f"설정 동기화 실패 (HTTP {resp.status_code}): {resp.text[:200]}")
    return resp.json()


def push_to_portal(
    scheduler_state: Dict[str, Any],
    sync_settings: bool = True,
    progress_cb: Optional[Callable[[str], None]] = None,
    portal_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Uploads scheduler audio files (deduplicated by SHA-256) and syncs playlists/schedules to Portal."""
    base_url = (portal_url or get_portal_url()).rstrip("/")
    headers = _get_desktop_headers()

    uploaded_files = 0
    skipped_files = 0
    local_cache: Dict[str, Dict[str, Any]] = {}
    clean_sessions: Dict[str, Any] = {}

    raw_sessions = scheduler_state.get("sessions") or {}
    for sess_name in SESSION_NAMES:
        s_data = raw_sessions.get(sess_name) or {}
        out_items = []
        for it in s_data.get("items") or []:
            local_path = str(it.get("path") or it.get("local_path") or "").strip()
            file_id = str(it.get("file_id") or "").strip()
            title = str(it.get("title") or "").strip()
            filename = str(it.get("filename") or "").strip()

            if local_path and os.path.isfile(local_path):
                if local_path in local_cache:
                    cached = local_cache[local_path]
                    file_id = cached["file_id"]
                    title = title or cached["title"]
                    filename = cached["filename"]
                    skipped_files += 1
                else:
                    if progress_cb:
                        progress_cb(f"음원 동기화 중: {os.path.basename(local_path)}")
                    with open(local_path, "rb") as fp:
                        up_resp = _http_request(
                            "POST",
                            f"{base_url}/api/library/upload",
                            files={"file": (os.path.basename(local_path), fp)},
                            data={
                                "category": "generated",
                                "title": title or Path(local_path).stem,
                            },
                            headers=headers,
                            timeout=90,
                        )
                    if not up_resp.ok:
                        raise RuntimeError(
                            f"음원 업로드 실패 ({os.path.basename(local_path)}): HTTP {up_resp.status_code}"
                        )
                    up_item = up_resp.json()
                    file_id = up_item.get("file_id", file_id)
                    title = up_item.get("title", title or Path(local_path).stem)
                    filename = up_item.get("filename", filename)
                    if up_item.get("deduplicated"):
                        skipped_files += 1
                    else:
                        uploaded_files += 1
                    local_cache[local_path] = {
                        "file_id": file_id,
                        "title": title,
                        "filename": filename,
                    }

            out_items.append(
                {
                    "file_id": file_id,
                    "title": title or (Path(local_path).stem if local_path else "오디오"),
                    "filename": filename,
                    "path": local_path,
                    "local_path": local_path,
                    "delay": float(it.get("delay", 0.0) or 0.0),
                }
            )

        clean_sessions[sess_name] = {
            "repeat": bool(s_data.get("repeat", False)),
            "volume": int(s_data.get("volume", 100)),
            "items": out_items,
        }

    if progress_cb:
        progress_cb("스케줄·시간표 클라우드 저장 중...")
    sync_resp = _http_request(
        "PUT",
        f"{base_url}/api/sync/scheduler",
        json={
            "sessions": clean_sessions,
            "schedules": scheduler_state.get("schedules") or [],
            "source": "desktop",
        },
        headers=headers,
        timeout=30,
    )
    if not sync_resp.ok:
        raise RuntimeError(f"스케줄 저장 실패 (HTTP {sync_resp.status_code}): {sync_resp.text[:200]}")

    sync_res = sync_resp.json()
    settings_synced = False
    if sync_settings:
        try:
            push_settings_only(base_url)
            settings_synced = True
        except Exception:
            settings_synced = False

    return {
        "revision": sync_res.get("revision", 0),
        "updated_at": sync_res.get("updated_at", ""),
        "uploaded_files": uploaded_files,
        "skipped_files": skipped_files,
        "settings_synced": settings_synced,
        "state": sync_res.get("state") or {"sessions": clean_sessions, "schedules": scheduler_state.get("schedules") or []},
    }


def pull_from_portal(
    sync_settings: bool = True,
    progress_cb: Optional[Callable[[str], None]] = None,
    portal_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Fetches scheduler state + missing cloud audio files into projects/portal_sync/."""
    base_url = (portal_url or get_portal_url()).rstrip("/")
    headers = _get_desktop_headers()

    resp = _http_request("GET", f"{base_url}/api/sync/scheduler", headers=headers, timeout=25)
    if not resp.ok:
        raise RuntimeError(f"포털 스케줄 조회 실패 (HTTP {resp.status_code}): {resp.text[:200]}")

    data = resp.json()
    remote_state = data.get("state") or {}
    download_dir = Path("projects") / "portal_sync"
    download_dir.mkdir(parents=True, exist_ok=True)
    downloaded_files = 0

    sessions_out: Dict[str, Any] = {}
    raw_sessions = remote_state.get("sessions") or {}
    for sess_name in SESSION_NAMES:
        s_data = raw_sessions.get(sess_name) or {}
        desktop_items = []
        for it in s_data.get("items") or []:
            fid = str(it.get("file_id") or "").strip()
            title = str(it.get("title") or "").strip()
            local_cand = str(it.get("local_path") or it.get("path") or "").strip()

            resolved_path = ""
            if local_cand and os.path.isfile(local_cand):
                resolved_path = local_cand
            elif fid:
                ext = Path(str(it.get("filename") or "")).suffix or ".mp3"
                safe_title = _safe_filename(title or fid, fallback=fid)
                target_fp = download_dir / f"{safe_title}_{fid}{ext}"
                if target_fp.is_file() and target_fp.stat().st_size > 100:
                    resolved_path = str(target_fp)
                else:
                    if progress_cb:
                        progress_cb(f"음원 내려받는 중: {safe_title}")
                    dl = _http_request(
                        "GET",
                        f"{base_url}/api/library/{fid}/download",
                        headers=headers,
                        timeout=90,
                        stream=True,
                    )
                    if dl.ok:
                        tmp_part = target_fp.with_suffix(target_fp.suffix + ".part")
                        wrote = 0
                        try:
                            with open(tmp_part, "wb") as wf:
                                for chunk in dl.iter_content(chunk_size=65536):
                                    if chunk:
                                        wf.write(chunk)
                                        wrote += len(chunk)
                            if wrote > 0:
                                os.replace(tmp_part, target_fp)
                                resolved_path = str(target_fp)
                                downloaded_files += 1
                            else:
                                tmp_part.unlink(missing_ok=True)
                        except Exception:
                            tmp_part.unlink(missing_ok=True)
                            raise
                        finally:
                            dl.close()
                    else:
                        dl.close()

            desktop_items.append(
                {
                    "path": resolved_path or local_cand,
                    "local_path": resolved_path or local_cand,
                    "file_id": fid,
                    "title": title,
                    "filename": str(it.get("filename") or ""),
                    "delay": float(it.get("delay", 0.0) or 0.0),
                }
            )

        sessions_out[sess_name] = {
            "repeat": bool(s_data.get("repeat", False)),
            "volume": int(s_data.get("volume", 100)),
            "items": desktop_items,
        }

    if sync_settings:
        try:
            s_resp = _http_request("GET", f"{base_url}/api/sync/settings", headers=headers, timeout=15)
            if s_resp.ok:
                remote_cfg = s_resp.json()
                remote_key = (remote_cfg.get("gemini_api_key") or "").strip()
                if remote_key:
                    local_env = load_ai_env()
                    if detect_key_provider(remote_key) == "openai":
                        if not (local_env.get("OPENAI_API_KEY") or "").strip():
                            save_ai_env_keys(openai_api_key=remote_key)
                    else:
                        if not (local_env.get("GEMINI_API_KEY") or "").strip():
                            save_gemini_api_key(remote_key)
                cur_common = load_common_settings()
                changed = False
                if remote_cfg.get("gdrive_url") and not cur_common.get("gdrive_url"):
                    cur_common["gdrive_url"] = remote_cfg["gdrive_url"]
                    changed = True
                if remote_cfg.get("common_info") and not cur_common.get("common_info"):
                    cur_common["common_info"] = remote_cfg["common_info"]
                    changed = True
                if changed:
                    save_common_settings(cur_common)
        except Exception:
            pass

    return {
        "revision": int(data.get("revision", 0) or 0),
        "source": str(data.get("source", "") or ""),
        "updated_at": str(data.get("updated_at", "") or ""),
        "downloaded_files": downloaded_files,
        "state": {
            "sessions": sessions_out,
            "schedules": remote_state.get("schedules") or [],
        },
    }


def check_remote_revision(portal_url: Optional[str] = None) -> Dict[str, Any]:
    """Lightweight check for remote scheduler revision and source."""
    base_url = (portal_url or get_portal_url()).rstrip("/")
    headers = _get_desktop_headers()
    resp = _http_request("GET", f"{base_url}/api/sync/scheduler", headers=headers, timeout=10)
    if not resp.ok:
        raise RuntimeError(f"HTTP {resp.status_code}")
    data = resp.json()
    return {
        "revision": int(data.get("revision", 0) or 0),
        "source": str(data.get("source", "") or ""),
        "updated_at": str(data.get("updated_at", "") or ""),
    }
