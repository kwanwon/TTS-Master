import sys
import os
import signal
import tempfile
import multiprocessing
import platform
import utils.edge_tts_patch  # Microsoft Edge-TTS 2026 엔드포인트 및 날짜 파싱 전역 패치

# Windows 환경에서 aiohttp / edge-tts 멀티스레드 웹소켓 통신 안정화 정책
if sys.platform == "win32":
    import asyncio
    try:
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    except Exception:
        pass

# 1. 앱 전역 실행 환경 및 작업 디렉토리 초기화 (macOS Finder 실행 시 CWD='/' Read-only 에러 원천 방지)
if getattr(sys, 'frozen', False):
    if platform.system() == "Windows":
        APP_DATA_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "AIMaster_TTS")
    else:
        APP_DATA_DIR = os.path.join(os.path.expanduser("~"), ".aimaster_tts")
else:
    APP_DATA_DIR = os.path.dirname(os.path.abspath(__file__))

# Windows 및 macOS GUI 실행 시 ffmpeg 및 실행 경로 자동 보정
app_dir = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, 'frozen', False) else __file__))
meipass_dir = getattr(sys, '_MEIPASS', '')
extra_paths = [
    app_dir,
    os.path.join(app_dir, "bin"),
    meipass_dir,
    os.path.join(meipass_dir, "bin"),
    "/opt/homebrew/bin",
    "/opt/homebrew/sbin",
    "/usr/local/bin",
    "/usr/bin",
    "/bin",
    "/usr/sbin",
    "/sbin",
    os.path.join(APP_DATA_DIR, "bin")
]
current_path = os.environ.get("PATH", "")
for p in extra_paths:
    if p and os.path.exists(p) and p not in current_path:
        current_path = f"{p}{os.pathsep}{current_path}"
os.environ["PATH"] = current_path

# pydub ffmpeg / ffprobe 위치 자동 탐지 및 주입 (번들된 ffmpeg 최우선)
try:
    import shutil
    import pydub
    from pydub.utils import which

    ffmpeg_bin = None
    ffprobe_bin = None

    # 1. 앱 번들 디렉토리 우선 탐색 (Chocolatey shim 등 100KB 이하 가짜 바이너리 제외)
    for candidate_dir in [app_dir, os.path.join(app_dir, "bin"), meipass_dir]:
        if candidate_dir and os.path.exists(candidate_dir):
            for f_name in ["ffmpeg.exe", "ffmpeg"]:
                fp = os.path.join(candidate_dir, f_name)
                if os.path.exists(fp) and os.path.getsize(fp) > 100_000:
                    ffmpeg_bin = fp
                    break
            for f_name in ["ffprobe.exe", "ffprobe"]:
                fp = os.path.join(candidate_dir, f_name)
                if os.path.exists(fp) and os.path.getsize(fp) > 100_000:
                    ffprobe_bin = fp
                    break
        if ffmpeg_bin and ffprobe_bin:
            break

    # 2. 시스템 PATH 폴백 탐색
    if not ffmpeg_bin:
        ffmpeg_bin = shutil.which("ffmpeg") or which("ffmpeg")
    if not ffprobe_bin:
        ffprobe_bin = shutil.which("ffprobe") or which("ffprobe")

    if ffmpeg_bin:
        pydub.AudioSegment.converter = ffmpeg_bin
        print(f"[Init] ffmpeg detected: {ffmpeg_bin}")
    if ffprobe_bin:
        pydub.AudioSegment.ffprobe = ffprobe_bin
        import pydub.utils
        pydub.utils.get_prober_name = lambda: ffprobe_bin
        print(f"[Init] ffprobe detected & patched: {ffprobe_bin}")

    # Patch mediainfo_json to handle bits_per_sample == 0 (pcm_s0le error on MP3/M4A/OGG)
    import pydub.utils
    import pydub.audio_segment
    _orig_mediainfo_json = pydub.utils.mediainfo_json

    def _safe_mediainfo_json(*args, **kwargs):
        info = _orig_mediainfo_json(*args, **kwargs)
        if isinstance(info, dict) and isinstance(info.get("streams"), list):
            audio_streams = [s for s in info["streams"] if isinstance(s, dict) and s.get("codec_type") == "audio"]
            if not audio_streams:
                return None
            for s in audio_streams:
                bps = s.get("bits_per_sample")
                try:
                    bps_int = int(bps) if bps is not None else 0
                except (ValueError, TypeError):
                    bps_int = 0
                if bps_int not in (8, 16, 24, 32):
                    s["bits_per_sample"] = 16
        return info

    pydub.utils.mediainfo_json = _safe_mediainfo_json
    pydub.audio_segment.mediainfo_json = _safe_mediainfo_json

    # Windows --windowed 환경에서 pydub의 ffmpeg/ffprobe 호출 시 콘솔 창 깜빡임 및 핸들 오류 방지
    import subprocess
    import types
    import io
    import uuid
    import pydub.exceptions

    class _SilentPopen(subprocess.Popen):
        def __init__(self, *args, **kwargs):
            if sys.platform == "win32":
                flags = kwargs.get("creationflags", 0) or 0
                create_new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
                if not (flags & create_new_console):
                    flags |= 0x08000000  # CREATE_NO_WINDOW
                kwargs["creationflags"] = flags
            if kwargs.get("stdin") is None:
                kwargs["stdin"] = subprocess.DEVNULL
            super().__init__(*args, **kwargs)

    if sys.platform == "win32":
        _pydub_subprocess = types.SimpleNamespace(
            Popen=_SilentPopen,
            PIPE=subprocess.PIPE,
            DEVNULL=subprocess.DEVNULL,
            STDOUT=subprocess.STDOUT,
            run=subprocess.run,
        )
        pydub.utils.Popen = _SilentPopen
        pydub.audio_segment.subprocess = _pydub_subprocess

    # Windows non-WAV export fix: avoid NamedTemporaryFile lock (Permission denied) in pydub 0.25.1
    _orig_audio_export = pydub.AudioSegment.export

    def _safe_audio_export(
        self,
        out_f=None,
        format="mp3",
        codec=None,
        bitrate=None,
        parameters=None,
        tags=None,
        id3v2_version="4",
        cover=None,
    ):
        format_lower = (format or "mp3").lower()
        if format_lower == "raw" or (
            format_lower == "wav"
            and codec is None
            and parameters is None
            and tags is None
            and cover is None
        ):
            return _orig_audio_export(
                self,
                out_f=out_f,
                format=format,
                codec=codec,
                bitrate=bitrate,
                parameters=parameters,
                tags=tags,
                id3v2_version=id3v2_version,
                cover=cover,
            )

        tmp_in_wav = os.path.join(tempfile.gettempdir(), f"pydub_in_{uuid.uuid4().hex[:10]}.wav")
        tmp_out = os.path.join(tempfile.gettempdir(), f"pydub_out_{uuid.uuid4().hex[:10]}.{format_lower}")
        try:
            _orig_audio_export(self, tmp_in_wav, format="wav")
            cmd = [self.converter, "-y", "-f", "wav", "-i", tmp_in_wav]

            eff_codec = codec
            if eff_codec is None:
                eff_codec = "aac" if format_lower == "m4a" else self.DEFAULT_CODECS.get(format_lower, None)

            if cover is not None:
                if cover.lower().endswith((".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff")) and format_lower == "mp3":
                    cmd.extend(["-i", cover, "-map", "0", "-map", "1", "-c:v", "mjpeg"])
                else:
                    raise AttributeError(
                        "Currently cover images are only supported by MP3 files. The allowed image formats are: .tif, .jpg, .bmp, .jpeg and .png."
                    )

            if eff_codec is not None:
                cmd.extend(["-acodec", eff_codec])
            if bitrate is not None:
                cmd.extend(["-b:a", bitrate])
            if parameters is not None:
                cmd.extend(parameters)
            if tags is not None:
                if not isinstance(tags, dict):
                    raise pydub.exceptions.InvalidTag("Tags must be a dictionary.")
                for k, v in tags.items():
                    cmd.extend(["-metadata", f"{k}={v}"])
                if format_lower == "mp3":
                    if id3v2_version not in ("3", "4"):
                        raise pydub.exceptions.InvalidID3TagVersion("id3v2_version not allowed")
                    cmd.extend(["-id3v2_version", id3v2_version])

            if sys.platform == "darwin" and eff_codec == "mp3":
                cmd.extend(["-write_xing", "0"])

            if format_lower == "m4a":
                cmd.append(tmp_out)
            else:
                cmd.extend(["-f", format_lower, tmp_out])

            run_kwargs = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
            }
            if sys.platform == "win32":
                run_kwargs["creationflags"] = 0x08000000
            res = subprocess.run(cmd, **run_kwargs)
            if res.returncode != 0 or not os.path.exists(tmp_out):
                raise pydub.exceptions.CouldntEncodeError(
                    f"Encoding failed. ffmpeg returned error code: {res.returncode}\n"
                    f"Output from ffmpeg:\n{res.stderr.decode(errors='ignore')}"
                )

            if out_f is None:
                with open(tmp_out, "rb") as rf:
                    return io.BytesIO(rf.read())
            if hasattr(out_f, "write"):
                with open(tmp_out, "rb") as rf:
                    out_f.write(rf.read())
                if hasattr(out_f, "seek"):
                    out_f.seek(0)
                return out_f

            dest_path = os.fspath(out_f)
            dest_dir = os.path.dirname(os.path.abspath(dest_path))
            if dest_dir:
                os.makedirs(dest_dir, exist_ok=True)
            shutil.copyfile(tmp_out, dest_path)
            return io.BytesIO()
        finally:
            for tmp_p in (tmp_in_wav, tmp_out):
                try:
                    if os.path.exists(tmp_p):
                        os.remove(tmp_p)
                except Exception:
                    pass

    pydub.AudioSegment._win_safe_export = _safe_audio_export
    if sys.platform == "win32":
        pydub.AudioSegment.export = _safe_audio_export
except Exception as e:
    print(f"[Init] ffmpeg setup warning: {e}")

# SSL 루트 인증서 경로 설정 (PyInstaller macOS 환경에서 Edge-TTS / HTTPS 통신 오류 원천 차단)
try:
    import certifi
    ca_bundle = certifi.where()
    if os.path.exists(ca_bundle):
        os.environ["SSL_CERT_FILE"] = ca_bundle
        os.environ["REQUESTS_CA_BUNDLE"] = ca_bundle
        print(f"[Init] SSL CA bundle configured: {ca_bundle}")
except Exception as e_cert:
    print(f"[Init] certifi setup warning: {e_cert}")

try:
    os.makedirs(APP_DATA_DIR, exist_ok=True)
    os.makedirs(os.path.join(APP_DATA_DIR, "projects", "temp_tts"), exist_ok=True)
    os.makedirs(os.path.join(APP_DATA_DIR, "effects"), exist_ok=True)
    os.makedirs(os.path.join(APP_DATA_DIR, "voice_samples"), exist_ok=True)
    os.chdir(APP_DATA_DIR)
except Exception as e:
    print(f"[Init] Working directory setup error: {e}")

# 모듈 검색 경로 설정
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS'):
    sys.path.insert(0, sys._MEIPASS)

# 번들된 effects(심판 구령 wav 등) 동기화 및 기본 필수 효과음 에셋 자동 생성
try:
    import shutil as _shutil
    target_effects_dir = os.path.join(APP_DATA_DIR, "effects")
    os.makedirs(target_effects_dir, exist_ok=True)
    for src_effects_dir in [os.path.join(app_dir, "effects"), os.path.join(meipass_dir, "effects") if meipass_dir else ""]:
        if src_effects_dir and os.path.isdir(src_effects_dir) and os.path.abspath(src_effects_dir) != os.path.abspath(target_effects_dir):
            for fname in os.listdir(src_effects_dir):
                if fname.lower().endswith((".wav", ".mp3")):
                    src_fp = os.path.join(src_effects_dir, fname)
                    dst_fp = os.path.join(target_effects_dir, fname)
                    if os.path.isfile(src_fp) and (not os.path.exists(dst_fp) or os.path.getsize(dst_fp) == 0):
                        try:
                            _shutil.copy2(src_fp, dst_fp)
                        except Exception:
                            pass
    from utils.effects_generator import ensure_default_effects
    ensure_default_effects(target_effects_dir)
except Exception as e:
    print(f"[Init] Effects generation warning: {e}")

# 24시간 경과된 temp_tts 임시 오디오 자동 정리 (cue_cache 하위 폴더 보존)
def _cleanup_old_temp_tts():
    try:
        import time
        temp_tts_dir = os.path.join(APP_DATA_DIR, "projects", "temp_tts")
        if not os.path.isdir(temp_tts_dir):
            return
        cutoff = time.time() - 86400
        for fname in os.listdir(temp_tts_dir):
            fpath = os.path.join(temp_tts_dir, fname)
            if os.path.isfile(fpath) and fname.lower().endswith((".wav", ".mp3")):
                try:
                    if os.path.getmtime(fpath) < cutoff:
                        os.remove(fpath)
                except Exception:
                    pass
    except Exception:
        pass

import threading as _init_threading
_init_threading.Thread(target=_cleanup_old_temp_tts, daemon=True).start()

from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon
from ui.layout import MainWindow
from core.serial_auth import SerialAuth
from ui.serial_auth_dialog import SerialAuthDialog
from utils.auto_updater import AutoUpdater
from utils.theme_manager import setup_theme_listener

LOCK_FILE = os.path.join(tempfile.gettempdir(), "aimaster_tts_running.lock")

def ensure_single_instance() -> bool:
    """PID 기반 안전한 중복 실행 방지 (포트 충돌 및 소켓 에러 완벽 해결)"""
    try:
        current_pid = os.getpid()
        if os.path.exists(LOCK_FILE):
            try:
                with open(LOCK_FILE, "r") as f:
                    old_pid = int(f.read().strip())
                if old_pid != current_pid:
                    # 기존 프로세스가 실제로 실행 중인지 확인
                    import psutil
                    if psutil.pid_exists(old_pid):
                        proc = psutil.Process(old_pid)
                        if "AIMaster" in proc.name() or "python" in proc.name():
                            return False
            except Exception:
                pass
                
        # 현재 PID로 락 갱신
        with open(LOCK_FILE, "w") as f:
            f.write(str(current_pid))
        return True
    except Exception:
        return True

def cleanup_lock():
    try:
        if os.path.exists(LOCK_FILE):
            os.remove(LOCK_FILE)
    except Exception:
        pass

def global_exception_handler(exctype, value, tb):
    """PyQt6 슬롯 예외 발생 시 macOS 강제 종료(SIGABRT) 방지 및 안전 로깅"""
    import traceback
    err_str = "".join(traceback.format_exception(exctype, value, tb))
    print("[Unhandled Exception]", err_str)
    try:
        log_path = os.path.join(APP_DATA_DIR, "crash_prevented.log")
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"\n--- {exctype.__name__}: {value} ---\n{err_str}\n")
    except Exception:
        pass

sys.excepthook = global_exception_handler

_MACOS_APP_NAP_TOKEN = None


def _disable_macos_app_nap():
    """Prevent macOS App Nap from throttling scheduler QTimers when backgrounded."""
    global _MACOS_APP_NAP_TOKEN
    if sys.platform != "darwin" or _MACOS_APP_NAP_TOKEN is not None:
        return
    try:
        import ctypes
        import ctypes.util

        objc_path = ctypes.util.find_library("objc")
        if not objc_path:
            return
        objc = ctypes.cdll.LoadLibrary(objc_path)
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Foundation.framework/Foundation")

        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]

        # Bind explicit signatures for arm64 ABI safety on Apple Silicon
        msg_void = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        msg_str = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p)(
            ("objc_msgSend", objc)
        )
        msg_act = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint64, ctypes.c_void_p
        )(("objc_msgSend", objc))

        ns_process_info = objc.objc_getClass(b"NSProcessInfo")
        ns_string = objc.objc_getClass(b"NSString")
        sel_process_info = objc.sel_registerName(b"processInfo")
        sel_utf8 = objc.sel_registerName(b"stringWithUTF8String:")
        sel_begin = objc.sel_registerName(b"beginActivityWithOptions:reason:")
        sel_retain = objc.sel_registerName(b"retain")

        pinfo = msg_void(ns_process_info, sel_process_info)
        reason = msg_str(ns_string, sel_utf8, b"AIMaster TTS Scheduler Real-Time Audio")
        # NSActivityUserInitiated (0x00FFFFFF) | NSActivityLatencyCritical (0xFF00000000)
        opts = 0x00FFFFFF | 0xFF00000000
        token = msg_act(pinfo, sel_begin, opts, reason)
        if token:
            msg_void(token, sel_retain)
            _MACOS_APP_NAP_TOKEN = token
    except Exception as e:
        print(f"[Init] App Nap disable skipped: {e}")


def main():
    # 0. PyInstaller 서브프로세스 재실행 방지 (가장 중요)
    multiprocessing.freeze_support()

    # 터미널에서 Ctrl+C를 눌렀을 때 macOS 에러창(예기치 않게 종료)이 뜨지 않도록 안전한 종료 처리
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    
    app = QApplication(sys.argv)
    if sys.platform == "darwin":
        _disable_macos_app_nap()
    app.aboutToQuit.connect(cleanup_lock)
    
    # 앱 전체 아이콘 설정 (사자 엠블럼) 및 macOS 데스크톱 .app 번들 아이콘 자동 복구
    for icon_path in [
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "icon.png"),
        os.path.join(getattr(sys, '_MEIPASS', ''), "assets", "icon.png") if hasattr(sys, '_MEIPASS') else "",
        os.path.join(os.path.expanduser("~"), ".aimaster_tts", "assets", "icon.png"),
        "assets/icon.png"
    ]:
        if icon_path and os.path.exists(icon_path):
            app.setWindowIcon(QIcon(icon_path))
            break

    if sys.platform == "darwin":
        def _ensure_mac_bundle_icon():
            try:
                import subprocess
                icns_candidates = [
                    os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "icon.icns"),
                    os.path.join(getattr(sys, '_MEIPASS', ''), "assets", "icon.icns") if hasattr(sys, '_MEIPASS') else "",
                ]
                icns_path = next((p for p in icns_candidates if p and os.path.exists(p)), "")
                desktop_app = os.path.expanduser("~/Desktop/AIMaster_TTS_Mac.app")
                if icns_path and os.path.exists(desktop_app):
                    icon_r = os.path.join(desktop_app, "Icon\r")
                    if not os.path.exists(icon_r) or os.path.getsize(icon_r) == 0:
                        subprocess.run([
                            "swift", "-e",
                            f'import AppKit; if let img = NSImage(contentsOfFile: "{icns_path}") {{ '
                            f'NSWorkspace.shared.setIcon(img, forFile: "{desktop_app}", options: []); '
                            f'NSWorkspace.shared.noteFileSystemChanged("{desktop_app}") }}'
                        ], check=False)
            except Exception:
                pass
        import threading
        threading.Thread(target=_ensure_mac_bundle_icon, daemon=True).start()
    elif sys.platform == "win32":
        def _ensure_windows_desktop_shortcut():
            try:
                import subprocess
                exe_path = sys.executable if getattr(sys, 'frozen', False) else os.path.abspath("main.py")
                if not exe_path.lower().endswith(".exe"):
                    return

                app_dir = os.path.dirname(exe_path)
                icon_path = os.path.join(app_dir, "assets", "icon.ico")
                if not os.path.exists(icon_path):
                    icon_path = exe_path

                ps_cmd = (
                    "$desktop = [Environment]::GetFolderPath([Environment+SpecialFolder]::Desktop); "
                    "if (-not $desktop) { $desktop = [Environment]::GetFolderPath('Desktop') }; "
                    f"$ws = New-Object -ComObject WScript.Shell; "
                    f"$shortcutPath = Join-Path $desktop 'AI 마스터 (TTS 컨트롤).lnk'; "
                    f"$s = $ws.CreateShortcut($shortcutPath); "
                    f"$s.TargetPath = '{exe_path}'; "
                    f"$s.WorkingDirectory = '{app_dir}'; "
                    f"$s.IconLocation = '{icon_path},0'; "
                    f"$s.Save()"
                )
                subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                    check=False,
                    timeout=6,
                    creationflags=0x08000000 if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
                )
            except Exception:
                pass
        import threading
        threading.Thread(target=_ensure_windows_desktop_shortcut, daemon=True).start()
    
    # 중복 실행 방지: 이미 실행 중인 경우 알림 후 종료
    if not ensure_single_instance():
        QMessageBox.warning(None, "중복 실행 방지", "AI 마스터 (TTS 컨트롤러)가 이미 실행 중입니다.\n기존에 열려 있는 창을 확인해 주세요.")
        sys.exit(0)

    # 다크 모드 및 라이트 모드 실시간 자동 대응 고대비 테마 리스너 활성화
    # (macOS 네이티브 아쿠아 테마 충돌 및 QComboBox 흰 글씨/흰 배경 가림 현상 원천 차단)
    setup_theme_listener(app)

    # 앱 전체 모든 입력창(QTextEdit, QPlainTextEdit, QLineEdit) 한글 자모 분리 자동 보정 장착
    from utils.hangul_composer import install_global_hangul_composer
    install_global_hangul_composer(app)

    # 1. 시리얼 인증 사전 검사 (0.001초 로컬 캐시 즉시 신뢰하여 시작 렉/슬립 대기 완전 제거)
    serial_auth = SerialAuth()
    is_valid = serial_auth.has_valid_cache()
        
    # 캐시된 시리얼이 없거나 만료된 경우에만 모달 다이얼로그 호출
    if not is_valid:
        dialog = SerialAuthDialog(serial_auth=serial_auth)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            cleanup_lock()
            sys.exit(0)

    # 2. 메인 윈도우 실행 (화면 최상단으로 강제 활성화)
    window = MainWindow()
    window.show()
    window.raise_()
    window.activateWindow()
    
    # 3. 비동기 자동 업데이트 확인 및 새 버전 첫 실행 팝업
    try:
        window.updater = AutoUpdater(parent_widget=window)
        window.updater.check_first_run_after_update()
        window.updater.check_for_updates_async(show_no_update_dialog=False)
    except Exception as e:
        print(f"[Updater] Update check skipped: {e}")
    
    ret = app.exec()
    cleanup_lock()
    sys.exit(ret)

if __name__ == "__main__":
    main()
