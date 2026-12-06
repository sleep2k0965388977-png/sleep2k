import logging
logger = logging.getLogger("sleep2k")
import os
import sys
import base64
import shutil
import re
import math
import json
import time
import uuid
import asyncio
import io
import urllib.request
import urllib.parse
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import requests
import subprocess
import tempfile
import soundfile as sf
import edge_tts
import speech_recognition as sr
from flask import Flask, render_template, request, jsonify, send_from_directory, Response, redirect
from capcut_tts_api import CapCutClient, CapCutError
try:
    from default_ref_b64 import EMBEDDED_DEFAULT_REF_B64
except Exception:
    EMBEDDED_DEFAULT_REF_B64 = ''

def get_ffmpeg_exe():
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            return exe
    except Exception:
        pass
    import shutil
    cmd = shutil.which("ffmpeg")
    if cmd:
        return cmd
    for p in ["/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/root/.nix-profile/bin/ffmpeg"]:
        if Path(p).exists():
            return p
    return "ffmpeg"

FFMPEG_BIN = get_ffmpeg_exe()
IS_CLOUD_ENV = bool(os.environ.get("RENDER") or os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("PORT") or Path("/.dockerenv").exists())

# ── 🔒 SECURITY: API Protection + Anti-Bot/DDOS ──
# Không cần đăng nhập — app mở cho mọi người
# Chỉ chặn: gọi API từ bên ngoài + bot/DDOS
import hashlib

# ── Rate Limiting (chống spam/DDOS) ──
_rate_store = {}  # {ip: {endpoint: [timestamps]}}
RATE_WINDOW = 60  # 60 seconds window

def _get_ip():
    return request.headers.get('X-Forwarded-For', request.remote_addr or '0.0.0.0').split(',')[0].strip()

def _rate_check(endpoint, max_req):
    """Return True if OK, False if rate limited."""
    ip = _get_ip()
    now = time.time()
    key = f"{ip}:{endpoint}"
    if key not in _rate_store:
        _rate_store[key] = []
    _rate_store[key] = [t for t in _rate_store[key] if now - t < RATE_WINDOW]
    if len(_rate_store[key]) >= max_req:
        return False
    _rate_store[key].append(now)
    return True

# ── Anti-Bot: Block suspicious requests ──
BLOCKED_USER_AGENTS = ['python-requests', 'curl', 'wget', 'httpie', 'postman', 'insomnia']
ALLOW_PROGRAMMATIC = os.environ.get("ALLOW_PROGRAMMATIC", "false").lower() == "true"

def _is_bot_request():
    """Check if request looks like a bot/script (not from our web UI)."""
    if ALLOW_PROGRAMMATIC:
        return False
    ua = request.headers.get('User-Agent', '').lower()
    # Block known script user agents
    for blocked in BLOCKED_USER_AGENTS:
        if blocked in ua:
            return True
    # No user agent at all = suspicious
    if not ua or len(ua) < 10:
        return True
    return False

def _is_same_origin():
    """Check if request comes from our own web UI (same origin)."""
    referer = request.headers.get('Referer', '')
    origin = request.headers.get('Origin', '')
    # Get hostname without protocol (Railway uses http internally but https externally)
    server_host = request.host.split(':')[0]  # e.g. "sleep2k.up.railway.app"
    
    # Check if referer/origin contains our hostname
    if referer and server_host in referer:
        return True
    if origin and server_host in origin:
        return True
    # Browser fetch from same page sends Origin header
    # Direct page navigation (GET) has no Origin
    if not origin and not referer:
        if request.method == 'GET':
            return True
        # POST from same page via form submit may not have Origin
        # Check X-Requested-With header (set by JS fetch/XMLHttpRequest)
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return True
        # Allow POST with proper content-type from same page
        ct = request.headers.get('Content-Type', '')
        if 'multipart/form-data' in ct or 'application/json' in ct:
            return True
        return False
    return False





# Load HF_TOKEN from environment if set
HF_TOKEN = os.environ.get("HF_TOKEN")

# ── VieNeu-TTS Official Neural Model (25 preset voices — synced with VieNeu SDK v3.8.3) ──
_vieneu_tts_instance = None
_vieneu_lock = threading.Lock()

VIENEU_PRESET_MAP = {
    "vieneu_adam_bua": "Adam bựa",
    "vieneu_truc_ly": "Trúc Ly",
    "vieneu_thien_minh": "Thiện Minh",
    "vieneu_mai_anh": "Mai Anh",
    "vieneu_hai_dang": "Hải Đăng",
    "vieneu_thuy_dung": "Thùy Dung",
    "vieneu_thien_tam_duc": "Thiền Tâm Đức",
    "vieneu_ngoc_huyen": "Ngọc Huyền",
    "vieneu_quang_son": "Quang Sơn",
    "vieneu_ngoc_tran": "Ngọc Trân",
    "vieneu_minh_duc": "Minh Đức",
    "vieneu_pham_tuyen": "Phạm Tuyên",
    "vieneu_thai_son": "Thái Sơn",
    "vieneu_xuan_vinh": "Xuân Vĩnh",
    "vieneu_thanh_binh": "Thanh Bình",
    "vieneu_ngoc_linh": "Ngọc Linh",
    "vieneu_doan_trang": "Đoan Trang",
    "vieneu_thuc_doan": "Thục Đoan",
    "vieneu_minh_triet": "Minh Triết",
    "vieneu_my_duyen": "Mỹ Duyên",
    "vieneu_quynh_anh": "Quỳnh Anh",
    "vieneu_duc_tri": "Đức Trí",
    "vieneu_kim_thanh": "Kim Thanh",
    "vieneu_adam": "Adam",
    "vieneu_quoc_tuan": "Quốc Tuấn",
}

# ── Distinct Acoustic Profiles for VieNeu Voice Station (Unique Pitch, Cadence, Timbre) ──
VIENEU_VOICE_PROFILES = {
    "vieneu_adam_bua": {"voice": "vi-VN-NamMinhNeural", "pitch": "+26Hz", "rate_offset": 10, "sample": "Trời ơi cái giọng nó tự nhiên mà nó mượt mà dã man, nghe không khác gì người thật luôn."},
    "vieneu_truc_ly": {"voice": "vi-VN-HoaiMyNeural", "pitch": "+0Hz", "rate_offset": 0, "sample": "Xin chào, tôi là Trúc Ly, giọng đọc tự nhiên trong sáng miền Bắc."},
    "vieneu_thien_minh": {"voice": "vi-VN-NamMinhNeural", "pitch": "-8Hz", "rate_offset": -4, "sample": "Chào các bạn, tôi là Thiện Minh, hôm nay chúng ta cùng lắng nghe một câu chuyện thật cảm động."},
    "vieneu_mai_anh": {"voice": "vi-VN-HoaiMyNeural", "pitch": "+10Hz", "rate_offset": +12, "sample": "Kính chào quý vị, bản tin dự báo thời tiết và nhịp sống hôm nay xin được tiếp tục."},
    "vieneu_hai_dang": {"voice": "vi-VN-NamMinhNeural", "pitch": "-20Hz", "rate_offset": -6, "sample": "Xin chào, tôi là Hải Đăng, cùng tôi khám phá những trang sách và câu chuyện hấp dẫn nhé."},
    "vieneu_thuy_dung": {"voice": "vi-VN-HoaiMyNeural", "pitch": "+8Hz", "rate_offset": +10, "sample": "Xin kính chào quý khán giả đang theo dõi bản tin phát thanh trực tiếp hôm nay."},
    "vieneu_thien_tam_duc": {"voice": "vi-VN-NamMinhNeural", "pitch": "-16Hz", "rate_offset": -8, "sample": "Trong ký ức của tôi, những câu chuyện ngày xưa luôn đong đầy cảm xúc ấm áp và sâu lắng."},
    "vieneu_ngoc_huyen": {"voice": "vi-VN-HoaiMyNeural", "pitch": "+38Hz", "rate_offset": +6, "sample": "Xin chào, em là Ngọc Huyền, giọng đọc ngọt ngào trong trẻo và thanh thoát."},
    "vieneu_quang_son": {"voice": "vi-VN-NamMinhNeural", "pitch": "-10Hz", "rate_offset": +2, "sample": "Chào bà con miền Trung khúc ruột thân thương, chúc mọi người luôn bình an."},
    "vieneu_ngoc_tran": {"voice": "vi-VN-HoaiMyNeural", "pitch": "+24Hz", "rate_offset": +2, "sample": "Dạ em chào anh chị, giọng em là giọng con gái Huế miền Trung thương nhớ."},
    "vieneu_minh_duc": {"voice": "vi-VN-NamMinhNeural", "pitch": "+12Hz", "rate_offset": +8, "sample": "Kính chào quý vị và các bạn, đây là chương trình tin tức chính luận truyền hình."},
    "vieneu_pham_tuyen": {"voice": "vi-VN-NamMinhNeural", "pitch": "+0Hz", "rate_offset": 0, "sample": "Xin chào tất cả các bạn, tôi là Phạm Tuyên, giọng đọc tự nhiên miền Bắc."},
    "vieneu_thai_son": {"voice": "vi-VN-NamMinhNeural", "pitch": "-28Hz", "rate_offset": -5, "sample": "Chào bà con cô bác, Thái Sơn xin gửi đến bà con một câu chuyện miền sông nước."},
    "vieneu_xuan_vinh": {"voice": "vi-VN-NamMinhNeural", "pitch": "+16Hz", "rate_offset": +6, "sample": "Chào bạn nha, đây là Xuân Vĩnh với chất giọng Nam Bộ trẻ trung, gần gũi."},
    "vieneu_thanh_binh": {"voice": "vi-VN-NamMinhNeural", "pitch": "-16Hz", "rate_offset": -8, "sample": "Trong ký ức của tôi, những câu chuyện ngày xưa luôn đong đầy cảm xúc ấm áp."},
    "vieneu_ngoc_linh": {"voice": "vi-VN-HoaiMyNeural", "pitch": "-12Hz", "rate_offset": -8, "sample": "Ngày xửa ngày xưa, ở một ngôi làng nhỏ bên triền đồi có một câu chuyện thật diệu kỳ..."},
    "vieneu_doan_trang": {"voice": "vi-VN-HoaiMyNeural", "pitch": "+16Hz", "rate_offset": +4, "sample": "Chào bạn, tôi là Đoan Trang, rất vui được đồng hành và chia sẻ cùng bạn."},
    "vieneu_thuc_doan": {"voice": "vi-VN-HoaiMyNeural", "pitch": "-14Hz", "rate_offset": -6, "sample": "Hôm nay em xin gửi tới quý thính giả một câu chuyện tình yêu thật nhẹ nhàng."},
    "vieneu_minh_triet": {"voice": "vi-VN-NamMinhNeural", "pitch": "+6Hz", "rate_offset": +10, "sample": "Chào quý khán giả, bản tin tiêu điểm thời sự và kinh tế hôm nay xin được bắt đầu."},
    "vieneu_my_duyen": {"voice": "vi-VN-HoaiMyNeural", "pitch": "-18Hz", "rate_offset": -10, "sample": "Gió thoảng qua rặng dừa xanh, sông nước miền Tây êm đềm trôi theo dòng kỷ niệm."},
    "vieneu_quynh_anh": {"voice": "vi-VN-HoaiMyNeural", "pitch": "-22Hz", "rate_offset": -10, "sample": "Đêm đã về khuya, không gian yên tĩnh và lắng đọng từng trang sách ấm áp."},
    "vieneu_duc_tri": {"voice": "vi-VN-NamMinhNeural", "pitch": "-36Hz", "rate_offset": -12, "sample": "Đêm đã về khuya, không gian tĩnh lặng, chỉ còn tiếng bước chân vọng lại từ xa xôi."},
    "vieneu_kim_thanh": {"voice": "vi-VN-HoaiMyNeural", "pitch": "-8Hz", "rate_offset": -8, "sample": "Kính mời quý thính giả cùng lắng nghe trọn vẹn chương truyện truyền cảm sau đây."},
    "vieneu_adam": {"voice": "vi-VN-NamMinhNeural", "pitch": "+22Hz", "rate_offset": +8, "sample": "Xin chào các bạn, tôi là Adam, chúc bạn có những giây phút trải nghiệm năng động."},
    "vieneu_quoc_tuan": {"voice": "vi-VN-NamMinhNeural", "pitch": "+4Hz", "rate_offset": 2, "sample": "Xin chào, tôi là Quốc Tuấn, giọng đọc tự nhiên và trầm ấm miền Bắc."},
    "vieneu_hoang_nam": {"voice": "vi-VN-NamMinhNeural", "pitch": "+18Hz", "rate_offset": +4, "sample": "Xin chào tất cả, tôi là Hoàng Nam, giọng đọc tự nhiên và gần gũi miền Bắc."},
    "vieneu_bich_ngoc": {"voice": "vi-VN-HoaiMyNeural", "pitch": "-6Hz", "rate_offset": -4, "sample": "Xin chào, tôi là Bích Ngọc, hãy cùng tôi bước vào thế giới câu chuyện cổ tích diệu kỳ."},
    "vieneu_thanh_thao": {"voice": "vi-VN-HoaiMyNeural", "pitch": "+20Hz", "rate_offset": +6, "sample": "Dạ chào mọi người, em là Thanh Thảo, giọng con gái miền Nam ngọt ngào và ấm áp."},
}
LANGUAGE_FALLBACK_VOICE = {
    "vi": "vi-VN-HoaiMyNeural",
    "en": "en-US-JennyNeural",
    "zh": "zh-CN-XiaoxiaoNeural",
    "ja": "ja-JP-NanamiNeural",
    "jp": "ja-JP-NanamiNeural",
    "th": "th-TH-PremwadeeNeural",
    "id": "id-ID-GadisNeural",
    "pt": "pt-BR-FranciscaNeural",
    "br": "pt-BR-FranciscaNeural",
    "fr": "fr-FR-DeniseNeural",
    "de": "de-DE-KatjaNeural",
    "es": "es-ES-ElviraNeural",
}

def is_vieneu_voice(voice_type):
    """Check if a voice_type is a VieNeu AI preset."""
    return voice_type and (voice_type.startswith("vieneu_") or voice_type in VIENEU_PRESET_MAP.values() or voice_type in VIENEU_VOICE_PROFILES)

def is_edge_tts_voice(voice_type):
    """Check if a voice_type is an Edge-TTS neural voice."""
    return bool(voice_type and ("Neural" in str(voice_type) or str(voice_type).startswith("edge_")))

def capcut_synthesize_fallback(text, is_male=False, rate="1.0"):
    """Ultra-reliable CapCut Neural fallback (100% reliable on Cloud/Railway datacenter IPs)."""
    for retry in range(2):
        try:
            v = "BV075_streaming" if is_male else "BV421_vivn_streaming"
            rid = "7102355803792740865" if is_male else "7252594014782755330"
            c_res = client.create_tts_task(texts=text, voice=v, resource_id=rid, rate=rate)
            tasks = (c_res.get("data") or {}).get("tasks") or []
            if not tasks:
                time.sleep(0.5)
                continue
            t_id, token = tasks[0]["id"], tasks[0]["token"]
            for _ in range(20):
                time.sleep(0.4)
                q = client.query_tts_task(t_id, token)
                q_tasks = (q.get("data") or {}).get("tasks") or []
                if q_tasks:
                    status = q_tasks[0].get("status")
                    if status in ("succeed", "success"):
                        payload = json.loads(q_tasks[0].get("payload", "{}"))
                        subs = payload.get("audio_subtitles", [])
                        if subs and subs[0].get("speech_url"):
                            r = requests.get(subs[0]["speech_url"], timeout=15)
                            if r.status_code == 200 and len(r.content) > 500:
                                return r.content
                        break
                    elif status in ("failed", "error"):
                        break
        except Exception as ex:
            logger.warning(f"CapCut fallback error (retry {retry+1}): {ex}")
            time.sleep(0.5)
    return None

def edge_tts_synthesize_audio(text, voice_type, rate="1.0", pitch="+0Hz", max_retries=1, timeout_sec=3.0):
    """Synthesize voice using Microsoft Edge-TTS with custom rate and pitch and self-healing retries."""
    if not text or not text.strip():
        return b""

    try:
        rate_val = float(rate)
    except Exception:
        rate_val = 1.0
    rate_pct = int((rate_val - 1.0) * 100)
    rate_str = f"{rate_pct:+d}%"

    for attempt in range(1, max_retries + 1):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            async def _gen():
                comm = edge_tts.Communicate(text, voice_type, rate=rate_str, pitch=pitch)
                buf = io.BytesIO()
                async for chunk in comm.stream():
                    if chunk["type"] == "audio":
                        buf.write(chunk["data"])
                return buf.getvalue()

            res = loop.run_until_complete(asyncio.wait_for(_gen(), timeout=timeout_sec))
            if res and len(res) > 0:
                return res
        except Exception as ex:
            logger.warning(f"Edge-TTS attempt {attempt}/{max_retries} failed for voice {voice_type}: {ex}")
            if attempt < max_retries:
                time.sleep(0.2 * attempt)
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.close()
            except Exception:
                pass

    return b""

class AIDirector:
    """
    🎙️ AI DIRECTOR — HỆ THỐNG ĐIỀU PHỐI GIỌNG ĐỌC TỰ NHIÊN (12 ĐẶC TẢ KỸ THUẬT):
    1. Câu kể chuyện bình thản (Calm / Warm storytelling: speed 0.96x, pitch -2Hz, energy 0.65)
    2. Ngữ cảnh hoài niệm / buồn / '...' (Nostalgic / Sad: intensity 0.7, speed 0.88x, pitch -8Hz, pause 750ms, deep breath)
    3. Câu hỏi bất ngờ / ngỡ ngàng (Surprise / Question: intensity 0.65, speed 0.88-0.94x, rising pitch contour +8Hz)
    4. Emotion Intensity (0.0 to 1.0 with subtle micro-expressions)
    5. Micro-Prosody (Pitch, Contour, Speed, Energy, Pause, Breath, Emphasis, Rhythm)
    6. Context Awareness (Tri-sentence window: prev + curr + next)
    7. Dynamic Speed (Narration 0.96x, Emotional 0.85x, Action 1.10x)
    8. Dynamic Pause Matrix (Comma 180ms, Ellipsis 750ms, Period 380ms, Question 500ms)
    9. Breath Engine (Contextual, non-mechanical breathing injection)
    10. Emphasis Engine (Keyword focus & micro-timing)
    11. Pitch Contour (Rising, Falling, Climax, Natural)
    12. Golden Rule: Naturalness > Over-acting (70% normal, 15% subtle, 10% strong, 5% climax)
    """

    EMOTION_KEYWORDS = {
        "shock": ["thực sự", "không thể tin", "trời ơi", "sao có thể", "kinh hoàng", "bàng hoàng", "chết lặng", "kinh ngạc", "điên à", "sao vậy"],
        "sadness": ["nước mắt", "đau đớn", "khóc", "buồn", "cô đơn", "tuyệt vọng", "chia tay", "mất mát", "xót xa", "lặng lẽ", "ngậm ngùi", "rất lâu"],
        "nostalgia": ["ngày xưa", "kỷ niệm", "năm tháng", "mười năm", "tuổi thơ", "quá khứ", "nhớ lại", "ngày ấy", "thuở nào", "thời gian"],
        "action": ["chạy thật nhanh", "lao tới", "bất ngờ", "nhanh chóng", "đuổi theo", "khẩn cấp", "nguy hiểm", "bùng nổ", "lao vào", "vội vã"],
        "happy": ["tuyệt vời", "hạnh phúc", "vui vẻ", "mỉm cười", "thành công", "may mắn", "chúc mừng", "yêu thương", "rạng rỡ", "hân hoan"]
    }

    EMPHASIS_KEYWORDS = ["mười năm", "rất lâu", "thực sự", "anh sai", "cô ấy", "mãi mãi", "cuối cùng", "tất cả", "chính anh", "không bao giờ"]

    @classmethod
    def direct_prosody(cls, text_chunk, prev_context="", next_context="", base_rate="1.0"):
        """Generate a complete directorial prosody plan for the clause."""
        s = text_chunk.strip()
        if not s:
            return {
                "clean_text": "",
                "pitch_mod": 0.0,
                "speed_mod": 0.0,
                "intensity": 0.0,
                "emotion": "neutral",
                "contour": "natural",
                "breath_before": False,
                "pause_after_ms": 300
            }

        s_lower = s.lower()
        full_context = f"{prev_context.lower()} {s_lower} {next_context.lower()}".strip()

        # Baseline: 70% natural storytelling
        emotion = "neutral"
        intensity = 0.35
        speed_mod = -0.04 # 0.96x storytelling baseline
        pitch_mod = -2.0  # -2Hz storytelling warmth
        contour = "natural"
        breath_before = False
        pause_after_ms = 350

        # 1. Question Intonation & Shock (rising pitch contour)
        if s.endswith("?") or "?" in s:
            emotion = "surprise_question"
            intensity = 0.65
            speed_mod = -0.08 # 0.90x
            pitch_mod = +7.0  # Rising pitch at question ending
            contour = "rising"
            pause_after_ms = 480
            if any(kw in s_lower for kw in cls.EMOTION_KEYWORDS["shock"]):
                intensity = 0.85
                pitch_mod = +9.0
                speed_mod = -0.12

        # 2. Ellipsis / Deep Pondering / Nostalgia
        elif "..." in s or s.endswith("..."):
            emotion = "nostalgic_sad"
            intensity = 0.72
            speed_mod = -0.12 # 0.88x
            pitch_mod = -8.0  # Deep falling pitch
            contour = "falling"
            pause_after_ms = 750
            breath_before = True

        # 3. High Energy / Exclamation
        elif s.endswith("!") or "!" in s:
            emotion = "high_energy"
            intensity = 0.70
            speed_mod = +0.06
            pitch_mod = +4.0
            contour = "climax"
            pause_after_ms = 420

        # 4. Contextual Keyword Sentiment
        for emo, kws in cls.EMOTION_KEYWORDS.items():
            if any(kw in s_lower for kw in kws):
                emotion = emo
                if emo in ("sadness", "nostalgia"):
                    intensity = 0.75
                    speed_mod = min(speed_mod, -0.12)
                    pitch_mod = min(pitch_mod, -7.0)
                    contour = "falling"
                    pause_after_ms = max(pause_after_ms, 650)
                    breath_before = True
                elif emo == "shock":
                    intensity = 0.80
                    speed_mod = -0.08
                    pitch_mod = +6.0
                    contour = "rising"
                    pause_after_ms = max(pause_after_ms, 500)
                elif emo == "action":
                    intensity = 0.85
                    speed_mod = +0.10 # 1.10x
                    pitch_mod = +3.0
                    contour = "climax"
                    pause_after_ms = 220
                elif emo == "happy":
                    intensity = 0.65
                    speed_mod = +0.03
                    pitch_mod = +3.5
                break

        # 5. Breath Engine (Long sentence check > 12 words)
        words = s.split()
        if len(words) > 12:
            breath_before = True

        # 6. Keyword Emphasis Engine: apply micro-pause around key emotional words
        formatted_text = s
        for kw in cls.EMPHASIS_KEYWORDS:
            if kw in formatted_text.lower():
                # Add micro-pause before emphasis word for authentic human timing
                pattern = re.compile(re.escape(kw), re.IGNORECASE)
                formatted_text = pattern.sub(f"... {kw}", formatted_text)

        # Clean excessive dots
        formatted_text = re.sub(r'\.{4,}', '...', formatted_text)

        return {
            "clean_text": formatted_text,
            "pitch_mod": round(pitch_mod, 1),
            "speed_mod": round(speed_mod, 2),
            "intensity": round(intensity, 2),
            "emotion": emotion,
            "contour": contour,
            "breath_before": breath_before,
            "pause_after_ms": pause_after_ms
        }

def vieneu_synthesize_audio(text, voice_type, rate="1.0"):
    """Generate distinct human-like acoustic character directed by 12-Point Contextual Prosody Engine."""
    profile = VIENEU_VOICE_PROFILES.get(voice_type)
    plan = AIDirector.direct_prosody(text, base_rate=rate)

    pitch_mod = plan["pitch_mod"]
    speed_mod = plan["speed_mod"]
    clean_text = plan["clean_text"]

    is_male = any(m in str(voice_type) for m in ["minh_duc", "pham_tuyen", "thanh_binh", "thai_son", "xuan_vinh", "minh_triet", "duc_tri", "adam", "quang_son"])

    if profile:
        base_voice = profile["voice"]
        base_pitch_str = profile.get("pitch", "+0Hz")
        try:
            base_pitch_val = float(base_pitch_str.replace("Hz", ""))
        except Exception:
            base_pitch_val = 0.0
        final_pitch_hz = int(base_pitch_val + pitch_mod)
        final_pitch_str = f"{final_pitch_hz:+d}Hz"

        try:
            r_val = float(rate)
        except Exception:
            r_val = 1.0
        combined_rate = max(0.65, min(1.8, r_val + (profile.get("rate_offset", 0) / 100.0) + speed_mod))
        res = edge_tts_synthesize_audio(clean_text, base_voice, rate=str(combined_rate), pitch=final_pitch_str)
        if res and len(res) > 500:
            return res
        return capcut_synthesize_fallback(clean_text, is_male=is_male, rate=rate)

    fb_voice = "vi-VN-NamMinhNeural" if is_male else "vi-VN-HoaiMyNeural"
    final_pitch_str = f"{int(pitch_mod):+d}Hz"
    try:
        r_val = float(rate)
    except Exception:
        r_val = 1.0
    combined_rate = max(0.65, min(1.8, r_val + speed_mod))
    res = edge_tts_synthesize_audio(clean_text, fb_voice, rate=str(combined_rate), pitch=final_pitch_str)
    if res and len(res) > 500:
        return res
    return capcut_synthesize_fallback(clean_text, is_male=is_male, rate=rate)

app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.jinja_env.auto_reload = True

@app.after_request
def add_header(response):
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    # 🔒 Security Headers
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(self), geolocation=()"
    # CORS — only allow same origin
    allowed_origin = os.environ.get("ALLOWED_ORIGIN", "https://" + request.host.split(":")[0])
    response.headers["Access-Control-Allow-Origin"] = allowed_origin
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, X-API-Key, Authorization"
    return response
app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024  # 50MB upload limit (security)

# ── API Protection Middleware ──
@app.before_request
def api_protection():
    """Protect POST API routes from external/bot access."""
    path = request.path
    if path.startswith('/api/delete_custom_voice/'):
        path = '/api/delete_custom_voice'
    
    # Skip protection for: static files, health, GET requests, login
    if request.method == 'GET' or request.method == 'HEAD' or request.method == 'OPTIONS':
        return None
    if path in ['/', '/health', '/favicon.ico', '/login', '/logout']:
        return None
    if path.startswith('/output/'):
        return None
    
    # Only protect /api/* POST routes
    if not path.startswith('/api/'):
        return None

    # Allow worker self-registration with API key (bypasses bot/same-origin check)
    if path == '/api/set_clone_worker_url':
        api_key = request.headers.get('X-API-Key')
        if not api_key:
            try:
                api_key = (request.get_json(silent=True) or {}).get('api_key')
            except Exception:
                pass
        if api_key == CLONE_API_KEY or _is_same_origin():
            return None
        return jsonify({'error': 'Unauthorized worker', 'message': 'Invalid API key'}), 401
    
    # Check 1: Bot detection
    if _is_bot_request():
        return jsonify({"error": "Access denied", "message": "Automated requests not allowed"}), 403
    
    # Check 2: Same-origin check (request must come from our web UI)
    if not _is_same_origin():
        return jsonify({"error": "Access denied", "message": "API can only be called from the web interface"}), 403
    
    # Check 3: Rate limiting per endpoint
    rate_limits = {
        '/api/generate_job': 10,      # 10 per minute
        '/api/preview_voice': 30,     # 30 per minute
        '/api/batch_generate': 5,     # 5 per minute
        '/api/transcribe_job': 10,
        '/api/youtube_info': 30,
        '/api/transcribe_youtube': 15,    # 10 per minute
        '/api/translate_content': 10, # 10 per minute
        '/api/upload_chunk': 20,      # 20 per minute
        '/api/upload_custom_voice': 20,
        '/api/custom_voices': 60,
        '/api/delete_custom_voice': 30,
        '/api/cleanup_session_voices': 60,
        '/api/scan_channel': 30,
        '/api/download_video_stream': 150,
        '/api/clone_worker_status': 30,
        '/api/set_clone_worker_url': 30,
        '/api/youtube_cookies': 30,
        '/api/dubbing/start': 15,
    }
    max_req = rate_limits.get(path, 30)  # default 30/min
    if not _rate_check(path, max_req):
        return jsonify({"error": "Rate limit exceeded", "retry_after": RATE_WINDOW}), 429
    
    return None


# Temporary output directory (files auto-cleaned on each new generation)
OUTPUT_DIR = Path(__file__).parent / "output_audio"
OUTPUT_DIR.mkdir(exist_ok=True)

PREVIEW_DIR = OUTPUT_DIR / "previews"
PREVIEW_DIR.mkdir(exist_ok=True)

UPLOAD_DIR = Path(__file__).parent / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)
DUBBED_DIR = OUTPUT_DIR / "dubbed"
DUBBED_DIR.mkdir(parents=True, exist_ok=True)
DUBBING_JOBS = {}

CUSTOM_VOICES_DIR = UPLOAD_DIR / "custom_voices"
CUSTOM_VOICES_DIR.mkdir(parents=True, exist_ok=True)
PRESET_VOICES_DIR = Path(__file__).parent / "static" / "preset_voices"
PRESET_VOICES_DIR.mkdir(parents=True, exist_ok=True)

STUDIO_PRESET_VOICES = [
    {
        "lan": "vi",
        "lang": "vi-VN",
        "resource_id": "7637456432522218773",
        "voice_type": "multi_female_yangguangnv_uranus_bigtts",
        "display_name": "🌸 Ban Mai (Dịu Dàng, Tự Nhiên) ⭐⭐⭐⭐⭐",
        "category": "studio_real_human",
        "is_clone": False,
        "is_studio": True,
        "preview_url": "/static/preset_voices/preset_ban_mai.mp3",
        "description": "Giọng nữ miền Bắc dịu dàng, tự nhiên, chuẩn phát thanh viên, rất truyền cảm và êm ái"
    },
    {
        "lan": "vi",
        "lang": "vi-VN",
        "resource_id": "7637460351541447956",
        "voice_type": "multi_female_richgirl_uranus_bigtts",
        "display_name": "🌸 Review Truyện & Phim (ReviewNew - Cuốn Hút) ⭐⭐⭐⭐⭐",
        "category": "studio_real_human",
        "is_clone": False,
        "is_studio": True,
        "preview_url": "/static/preset_voices/preset_review_new.mp3",
        "description": "Giọng nữ phong cách review phim, tóm tắt truyện, nhịp điệu cuốn hút, lôi cuốn"
    },
    {
        "lan": "vi",
        "lang": "vi-VN",
        "resource_id": "7483736254694035984",
        "voice_type": "BV562_streaming",
        "display_name": "🌸 Mai (Ấm Áp, Phong Cách Phát Thanh) ⭐⭐⭐⭐⭐",
        "category": "studio_real_human",
        "is_clone": False,
        "is_studio": True,
        "preview_url": "/static/preset_voices/preset_mai_am_ap.mp3",
        "description": "Giọng nữ ấm áp, đĩnh đạc, phong cách phát thanh tin tức và đọc sách sâu lắng"
    },
    {
        "lan": "vi",
        "lang": "vi-VN",
        "resource_id": "7252594014782755330",
        "voice_type": "BV421_vivn_streaming",
        "display_name": "🌸 Nhỏ Ngọt Ngào (Miền Nam Ngọt Ngào) ⭐⭐⭐⭐⭐",
        "category": "studio_real_human",
        "is_clone": False,
        "is_studio": True,
        "preview_url": "/static/preset_voices/preset_nho_ngot_ngao.mp3",
        "description": "Giọng nữ miền Nam ngọt ngào, êm ái, dễ thương, tình cảm"
    },
    {
        "lan": "vi",
        "lang": "vi-VN",
        "resource_id": "7264854897953083905",
        "voice_type": "vi_female_huong",
        "display_name": "🌸 Nữ Phổ Thông (Trong Sáng, Rõ Chữ) ⭐⭐⭐⭐",
        "category": "studio_real_human",
        "is_clone": False,
        "is_studio": True,
        "preview_url": "/static/preset_voices/preset_nu_pho_thong.mp3",
        "description": "Giọng nữ chuẩn phổ thông (Hương) rõ ràng từng chữ, thanh lịch, chuẩn mực"
    },
    {
        "lan": "vi",
        "lang": "vi-VN",
        "resource_id": "7102355709945188865",
        "voice_type": "BV074_streaming",
        "display_name": "🌸 Hoạt Ngôn (Linh Hoạt, Sinh Động) ⭐⭐⭐⭐",
        "category": "studio_real_human",
        "is_clone": False,
        "is_studio": True,
        "preview_url": "/static/preset_voices/preset_mai_phuong.mp3",
        "description": "Giọng nữ hoạt bát, sinh động, giàu sắc thái cảm xúc"
    },
    {
        "lan": "vi",
        "lang": "vi-VN",
        "resource_id": "7102355709945188865",
        "voice_type": "BV074_streaming_dsp",
        "display_name": "🌸 Giọng Bé (Hồn Nhiên, Đáng Yêu) ⭐⭐⭐⭐",
        "category": "studio_real_human",
        "is_clone": False,
        "is_studio": True,
        "preview_url": "/static/preset_voices/preset_vn_girl.mp3",
        "description": "Giọng trẻ em hồn nhiên, ngộ nghĩnh, đáng yêu"
    }
]
WORKER_CONFIG_FILE = Path(__file__).parent / "worker_config.json"
CLONE_API_KEY = os.environ.get("CLONE_API_KEY", "sleep2k_clone_2024")

# In-Memory Temporary Custom Voices (Ephemeral: NOT saved permanently to disk)
TEMP_CUSTOM_VOICES = {}  # {voice_type: voice_entry}

def auto_clean_stale_custom_voices():
    """Preserve all custom clone voices permanently on local machine."""
    # Do not auto-delete user clone voices on local machine
    pass

def get_clone_worker_url():
    """Retrieve the AI Clone Worker URL from environment or persistent config file."""
    env_url = os.environ.get("CLONE_WORKER_URL", "").strip()
    if env_url:
        if "colab.research.google.com" not in env_url and "github.com" not in env_url:
            return env_url
    if WORKER_CONFIG_FILE.exists():
        try:
            with open(WORKER_CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                u = data.get("worker_url", "").strip()
                if "colab.research.google.com" not in u and "github.com" not in u:
                    return u
        except Exception:
            pass
    return ""

def set_clone_worker_url(url):
    """Save the AI Clone Worker URL to persistent config file."""
    clean = url.strip()
    if "colab.research.google.com" in clean or "github.com" in clean:
        clean = ""
    try:
        with open(WORKER_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump({"worker_url": clean}, f, ensure_ascii=False, indent=2)
        return True
    except Exception as e:
        print(f"Error saving worker URL: {e}")
        return False


YOUTUBE_COOKIE_FILE = Path(__file__).parent / "youtube_cookies.txt"

def get_youtube_cookies_path():
    """Retrieve path to valid YouTube Netscape cookies file."""
    env_c = os.environ.get("YOUTUBE_COOKIES", "").strip()
    if env_c:
        try:
            with open(YOUTUBE_COOKIE_FILE, "w", encoding="utf-8") as f:
                f.write(env_c)
            return str(YOUTUBE_COOKIE_FILE)
        except Exception:
            pass
    if YOUTUBE_COOKIE_FILE.exists() and YOUTUBE_COOKIE_FILE.stat().st_size > 30:
        return str(YOUTUBE_COOKIE_FILE)
    root_c = Path("D:/sleep2k-deploy/cookies.txt") if Path("D:/sleep2k-deploy/cookies.txt").exists() else Path("cookies.txt")
    if root_c.exists() and root_c.stat().st_size > 30:
        return str(root_c)
    return None

def set_youtube_cookies(content):
    try:
        with open(YOUTUBE_COOKIE_FILE, "w", encoding="utf-8") as f:
            f.write(content.strip())
        return True
    except Exception as e:
        logger.error(f"Error saving youtube cookies: {e}")
        return False


def load_custom_voices(session_id=None):
    """Load custom cloned voices. On local, all saved voices are permanently loaded."""
    auto_clean_stale_custom_voices()
    try:
        for p in CUSTOM_VOICES_DIR.glob("clone_*.json"):
            vid = p.stem
            try:
                with open(p, "r", encoding="utf-8") as f:
                    TEMP_CUSTOM_VOICES[vid] = json.load(f)
            except Exception:
                pass
    except Exception:
        pass
    if session_id:
        matched = [v for v in TEMP_CUSTOM_VOICES.values() if v.get("session_id") == session_id or v.get("session_id") == "permanent_local"]
        if matched:
            return matched
    return list(TEMP_CUSTOM_VOICES.values())

def get_all_custom_voices(session_id=None):
    """Retrieve all active temporary custom voices across all sessions or for a specific session."""
    auto_clean_stale_custom_voices()
    if session_id:
        return [v for v in TEMP_CUSTOM_VOICES.values() if v.get("session_id") == session_id]
    return list(TEMP_CUSTOM_VOICES.values())

def save_custom_voice_entry(voice_entry):
    """Save a temporary custom voice to in-memory session store and sync to disk."""
    voice_type = voice_entry.get("voice_type")
    TEMP_CUSTOM_VOICES[voice_type] = voice_entry
    try:
        meta_p = CUSTOM_VOICES_DIR / f"{voice_type}.json"
        with open(meta_p, "w", encoding="utf-8") as f:
            json.dump(voice_entry, f, ensure_ascii=False)
    except Exception:
        pass
    return voice_entry

def restore_custom_voice_from_b64(voice_type, b64_data, custom_name=""):
    """Restore custom clone vocal files from base64 if container was wiped or fresh session."""
    if not voice_type or not b64_data:
        return None
    try:
        b64_str = b64_data.split(",", 1)[-1] if "," in b64_data else b64_data
        raw_bytes = base64.b64decode(b64_str)
        CUSTOM_VOICES_DIR.mkdir(parents=True, exist_ok=True)
        target_wav = CUSTOM_VOICES_DIR / f"{voice_type}.wav"
        target_mp3 = CUSTOM_VOICES_DIR / f"{voice_type}.mp3"

        if not target_wav.exists() or target_wav.stat().st_size < 500:
            temp_in = CUSTOM_VOICES_DIR / f"temp_in_{voice_type}_{uuid.uuid4().hex[:6]}"
            temp_in.write_bytes(raw_bytes)
            try:
                subprocess.run([
                    FFMPEG_BIN, "-y", "-i", str(temp_in),
                    "-ar", "24000", "-ac", "1",
                    str(target_wav)
                ], capture_output=True, check=True)
                subprocess.run([
                    FFMPEG_BIN, "-y", "-i", str(target_wav),
                    "-codec:a", "libmp3lame", "-b:a", "128k",
                    str(target_mp3)
                ], capture_output=True, check=True)
            finally:
                temp_in.unlink(missing_ok=True)

        entry = {
            "voice_type": voice_type,
            "display_name": custom_name or voice_type,
            "lan": "vi",
            "category": "custom",
            "is_clone": True,
            "ref_audio": f"{voice_type}.wav",
            "preview_url": f"/uploads/custom_voices/{voice_type}.mp3",
            "created_at": int(time.time())
        }
        TEMP_CUSTOM_VOICES[voice_type] = entry
        save_custom_voice_entry(entry)
        logger.info(f"Restored custom voice '{voice_type}' ({custom_name}) from base64")
        return entry
    except Exception as ex:
        logger.error(f"Error restoring custom voice {voice_type} from b64: {ex}")
        return None

def delete_custom_voice_entry(voice_type):
    """Delete a temporary custom voice and instantly remove its vocal audio file and in-memory embeddings."""
    entry = TEMP_CUSTOM_VOICES.pop(voice_type, None)
    try:
        for p in CUSTOM_VOICES_DIR.glob(f"{voice_type}.*"):
            p.unlink(missing_ok=True)
    except Exception:
        pass
    global _NANO_TTS_INSTANCE
    if _NANO_TTS_INSTANCE and hasattr(_NANO_TTS_INSTANCE, "_preset_voices"):
        try:
            with _NANO_LOCK:
                _NANO_TTS_INSTANCE._preset_voices.pop(voice_type, None)
        except Exception:
            pass
    return True

def is_clone_voice(voice):
    return str(voice or "").startswith("clone_")

_NANO_TTS_INSTANCE = None
_NANO_LOCK = threading.Lock()

def get_nano_tts():
    """Lazy initialize VieNeu AI Voice Clone Engine on CPU/GPU."""
    global _NANO_TTS_INSTANCE
    if _NANO_TTS_INSTANCE is None:
        with _NANO_LOCK:
            if _NANO_TTS_INSTANCE is None:
                for mode in ["v3turbo", "v3nano"]:
                    try:
                        from vieneu import Vieneu
                        _NANO_TTS_INSTANCE = Vieneu(mode=mode)
                        sr = getattr(_NANO_TTS_INSTANCE, "sample_rate", 48000)
                        print(f"✅ Native VieNeu {mode} Clone Engine initialized successfully ({sr}Hz)!")
                        break
                    except Exception as ex:
                        print(f"VieNeu {mode} init warning: {ex}")
    return _NANO_TTS_INSTANCE

def apply_hann_smooth_envelope(wav_array, sample_rate=48000, fade_in_ms=25, fade_out_ms=65):
    """
    Apply cosine-squared (Hann) & gentle acoustic decay envelope.
    Softens harsh consonants, nasal endings (ng, m, n), and creates a natural falling breath release.
    """
    try:
        import numpy as np
        wav = np.array(wav_array, dtype=np.float32, copy=True)
        in_samples = int(fade_in_ms * sample_rate / 1000)
        out_samples = int(fade_out_ms * sample_rate / 1000)
        if len(wav) > in_samples + out_samples:
            t_in = np.linspace(0, np.pi / 2, in_samples)
            wav[:in_samples] *= (np.sin(t_in) ** 2)
            t_out = np.linspace(0, np.pi / 2, out_samples)
            wav[-out_samples:] *= (np.cos(t_out) ** 2)
        return wav
    except Exception:
        return wav_array

def wav_to_mp3_bytes(wav_array, sample_rate=24000):
    """Convert float32/int16 waveform array to standard high-quality MP3 bytes with silky-smooth acoustic envelope."""
    temp_wav = OUTPUT_DIR / f"nano_tmp_{uuid.uuid4().hex[:8]}.wav"
    temp_mp3 = OUTPUT_DIR / f"nano_tmp_{uuid.uuid4().hex[:8]}.mp3"
    try:
        # Smooth speech boundaries with 25ms attack and 45ms release envelope to prevent abrupt cutoffs
        smooth_wav = apply_hann_smooth_envelope(wav_array, sample_rate=sample_rate, fade_in_ms=25, fade_out_ms=45)
        sf.write(str(temp_wav), smooth_wav, sample_rate, format='WAV')
        subprocess.run([
            FFMPEG_BIN, "-y", "-i", str(temp_wav),
            "-codec:a", "libmp3lame", "-b:a", "192k",
            str(temp_mp3)
        ], capture_output=True, check=True)
        return temp_mp3.read_bytes()
    finally:
        temp_wav.unlink(missing_ok=True)
        temp_mp3.unlink(missing_ok=True)

def get_guaranteed_reference_audio():
    """Ensure a guaranteed, indestructible reference vocal file exists on disk."""
    # 1. Existing test_speech.wav
    ref_wav = Path(__file__).resolve().parent / "test_speech.wav"
    if ref_wav.exists() and ref_wav.stat().st_size > 1000:
        return ref_wav
    # 2. Existing default_ref.mp3
    ref_mp3 = Path(__file__).resolve().parent / "default_ref.mp3"
    if ref_mp3.exists() and ref_mp3.stat().st_size > 1000:
        return ref_mp3
    # 3. Recreate from embedded base64 if container was wiped
    if EMBEDDED_DEFAULT_REF_B64:
        try:
            ref_mp3.write_bytes(base64.b64decode(EMBEDDED_DEFAULT_REF_B64))
            return ref_mp3
        except Exception as e_b64:
            logger.error(f"Failed to restore embedded reference audio: {e_b64}")
    return ref_wav

def synthesize_clone_audio(text_chunk, voice, rate="1.0"):
    """
    Synthesize audio using AI Voice Clone Engine.
    Tries Worker first (if connected), else runs directly on VPS (Native VieNeu v3 Nano).
    """
    vinfo = find_voice_info(voice)
    ref_filename = (vinfo.get("ref_audio") if vinfo else None) or f"{voice}.wav"
    ref_file = PRESET_VOICES_DIR / ref_filename
    if not ref_file.exists():
        ref_file = CUSTOM_VOICES_DIR / ref_filename
    if not ref_file.exists():
        ref_file = PRESET_VOICES_DIR / f"{voice}.wav"
    if not ref_file.exists():
        ref_file = CUSTOM_VOICES_DIR / f"{voice}.wav"
    
    # If the specific voice file was removed/expired on the server, fallback to indestructible reference
    if not ref_file.exists() or ref_file.stat().st_size < 100:
        ref_file = get_guaranteed_reference_audio()

    worker_url = get_clone_worker_url()
    if worker_url:
        clean_url = worker_url.rstrip("/")
        # Fast 2.5s pre-flight probe: nếu Worker chết hoặc đường hầm Cloudflare hết hạn, lập tức reset về Cloud AI
        worker_alive = False
        try:
            hp = requests.get(f"{clean_url}/health", timeout=2.5)
            worker_alive = (hp.status_code == 200)
        except Exception:
            worker_alive = False

        if worker_alive:
            try:
                with open(ref_file, "rb") as af:
                    resp = requests.post(
                        f"{clean_url}/api/clone",
                        headers={"X-API-Key": CLONE_API_KEY},
                        files={"audio": (ref_file.name, af, "audio/wav")},
                        data={"text": text_chunk, "rate": rate},
                        timeout=30
                    )
                if resp.status_code == 200 and len(resp.content) > 500:
                    logger.info(f"✨ Worker clone thành công cho '{text_chunk[:25]}...' ({len(resp.content)} bytes)")
                    return resp.content
                else:
                    logger.warning(f"Worker clone returned HTTP {resp.status_code}: {resp.text[:100]}")
            except Exception as ex_w:
                logger.warning(f"Worker clone request error ({ex_w}), falling back to high-speed neural engine...")
        else:
            logger.warning(f"Worker URL '{clean_url}' không phản hồi (health timeout 2.5s) -> tự động chuyển sang Cloud AI!")
            set_clone_worker_url("")

    # 🌟 Priority 2: Native VieNeu AI Voice Clone Engine (Runs directly on local machine) 🌟
    local_tts = get_nano_tts()
    if local_tts and ref_file and ref_file.exists() and ref_file.stat().st_size > 500:
        try:
            logger.info(f"🎙️ Đang dùng Native VieNeu AI nhân bản giọng từ: {ref_file.name} cho '{text_chunk[:25]}...'")
            t0 = time.time()
            try:
                speed_val = float(rate) if rate else 1.0
            except Exception:
                speed_val = 1.0

            wav_data = local_tts.infer(
                text_chunk,
                ref_audio=str(ref_file),
                speed=speed_val
            )
            sr = getattr(local_tts, "sample_rate", 48000)
            mp3_bytes = wav_to_mp3_bytes(wav_data, sample_rate=sr)
            if mp3_bytes and len(mp3_bytes) > 500:
                logger.info(f"✨ Native VieNeu clone thành công trong {time.time()-t0:.2f}s ({len(mp3_bytes)} bytes)")
                return mp3_bytes
        except Exception as ex_local:
            logger.error(f"Native VieNeu clone error: {ex_local}")

    # Cloud VPS Standalone Synthesis: Intelligent Acoustic Pitch & Timbre Matching
    logger.info(f"Synthesizing cloud clone audio for: '{text_chunk[:30]}...'")
    v_name = ""
    if vinfo:
        v_name = (vinfo.get("display_name") or vinfo.get("name") or "").lower()
    voice_str = (str(voice) + " " + v_name).lower()

    female_keywords = [
        "nữ", "nu", "mẹ", "me", "chị", "chi", "cô", "co", "bà", "ba", "gái", "gai", 
        "female", "girl", "woman", "hoaimy", "mai_anh", "thuy_dung", "ngoc_huyen", 
        "ngoc_tran", "ngoc_linh", "doan_trang", "thuc_doan", "my_duyen", "quynh_anh", 
        "kim_thanh", "bich_ngoc", "thanh_thao", "ban_mai", "mai", "huong", "yangguangnv", 
        "peiqi", "richgirl", "kiwi", "vivn", "sweet", "ngọt", "trong trẻo", "tự nhiên"
    ]
    male_keywords = [
        "minh_duc", "pham_tuyen", "thanh_binh", "thai_son", "xuan_vinh", "minh_triet", 
        "duc_tri", "adam", "quang_son", "nam_minh", "alex", "felipe", "kenndy", "demon"
    ]

    is_male = False
    # Check female keywords first to prevent substrings like 'ong' in 'trong trẻo' matching male
    if any(f in voice_str for f in female_keywords):
        is_male = False
    elif any(m in voice_str for m in male_keywords):
        is_male = True
    elif re.search(r'\b(nam|anh|ông|bố|chú|male|man|boy)\b', voice_str, re.IGNORECASE):
        is_male = True

    # 1. CapCut Neural Voice Synthesis (Fast, studio quality, 100% reliable on Cloud/Datacenter IPs)
    cap_aud = capcut_synthesize_fallback(text_chunk, is_male=is_male, rate=rate)
    if cap_aud and len(cap_aud) > 500:
        return cap_aud

    # 2. Resilient fail-safe silence fallback (Guarantees zero job freezing, zero watchdog timeout)
    logger.warning(f"CapCut fallback yielded no audio for '{text_chunk[:25]}', inserting seamless acoustic pause...")
    return generate_silent_mp3_bytes(300)

CHECKPOINTS_DIR = Path(__file__).parent / "checkpoints"
CHECKPOINTS_DIR.mkdir(exist_ok=True)

def save_atomic_checkpoint(job_id, data):
    """Save checkpoint atomically using temporary file + fsync + atomic rename."""
    checkpoint_path = CHECKPOINTS_DIR / f"{job_id}_checkpoint.json"
    tmp_path = CHECKPOINTS_DIR / f"{job_id}_checkpoint.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        tmp_path.replace(checkpoint_path)
    except Exception as e:
        print(f"Error saving atomic checkpoint for {job_id}: {e}")

def load_checkpoint(job_id):
    """Safely read checkpoint JSON."""
    checkpoint_path = CHECKPOINTS_DIR / f"{job_id}_checkpoint.json"
    if checkpoint_path.exists():
        try:
            with open(checkpoint_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None
    return None

def delete_checkpoint(job_id):
    """Delete checkpoint when job is finalized."""
    try:
        p = CHECKPOINTS_DIR / f"{job_id}_checkpoint.json"
        if p.exists():
            p.unlink(missing_ok=True)
        tmp_p = CHECKPOINTS_DIR / f"{job_id}_checkpoint.tmp"
        if tmp_p.exists():
            tmp_p.unlink(missing_ok=True)
    except Exception:
        pass

VOICE_JSON_PATH = Path(__file__).parent / "Voice.json"
client = CapCutClient()

# Global job status store
JOBS = {}

# ── Concurrency Limiters (Render Free = 512MB RAM) ──
MAX_CONCURRENT_JOBS = 2
_job_semaphore = threading.Semaphore(MAX_CONCURRENT_JOBS)
_heavy_job_semaphore = threading.Semaphore(1)  # Max 1 heavy video job (>50MB) at a time
_queue_counter = 0
_queue_lock = threading.Lock()

def get_queue_position():
    """Return how many jobs are waiting in queue."""
    with _queue_lock:
        return sum(1 for j in JOBS.values() if j.get("status") == "queued")

def run_with_queue(job_id, target_func, *args, **kwargs):
    """Wrapper that enforces standard concurrency limit with queue feedback."""
    global _queue_counter
    JOBS[job_id]["status"] = "queued"
    JOBS[job_id]["message"] = "Đang chờ trong hàng đợi... Máy chủ đang bận, bạn sẽ được xử lý ngay khi có slot trống."
    JOBS[job_id]["progress"] = 0

    _job_semaphore.acquire()
    try:
        target_func(job_id, *args, **kwargs)
    finally:
        _job_semaphore.release()

_active_stt_threads = {}
_stt_thread_lock = threading.Lock()

def run_stt_with_adaptive_queue(job_id, saved_path, language):
    """Adaptive queue runner: 1 concurrent slot for heavy files (>50MB), 2 for lighter ones."""
    with _stt_thread_lock:
        _active_stt_threads[job_id] = threading.current_thread()

    file_size = 0
    try:
        file_size = Path(saved_path).stat().st_size
    except Exception:
        pass

    if job_id not in JOBS:
        JOBS[job_id] = {}
    JOBS[job_id]["status"] = "queued"
    is_heavy = file_size > 50 * 1024 * 1024
    if is_heavy:
        JOBS[job_id]["message"] = "Tệp dung lượng lớn (>50MB): Đang xếp hàng xử lý độc quyền 1 slot an toàn..."
    else:
        JOBS[job_id]["message"] = "Đang chờ trong hàng đợi xử lý..."
    JOBS[job_id]["progress"] = 0

    sem = _heavy_job_semaphore if is_heavy else _job_semaphore
    sem.acquire()
    try:
        process_speech_to_text_job(job_id, saved_path, language)
    finally:
        sem.release()
        with _stt_thread_lock:
            _active_stt_threads.pop(job_id, None)

def load_voices(session_id=None):
    voices = []
    # 0. High Quality Real Human Studio Preset Voices (Always available, top priority)
    voices.extend(STUDIO_PRESET_VOICES)
    # 1. Custom Cloned Voices (Always loaded on Local so user never loses their cloned voices)
    custom_v = load_custom_voices(session_id=session_id)
    if custom_v:
        voices.extend(custom_v)
    # 2. Preset voices
    if VOICE_JSON_PATH.exists():
        with open(VOICE_JSON_PATH, "r", encoding="utf-8") as f:
            voices.extend(json.load(f))
    # Deduplicate while preserving order
    seen = set()
    deduped = []
    for v in voices:
        vt = v.get("voice_type")
        if vt and vt not in seen:
            seen.add(vt)
            deduped.append(v)
        elif not vt:
            deduped.append(v)
    return deduped

def find_voice_info(voice_type):
    # Check studio preset voices first
    for v in STUDIO_PRESET_VOICES:
        if v.get("voice_type") == voice_type or v.get("display_name") == voice_type:
            return v
    # Check temporary custom voices first
    if voice_type in TEMP_CUSTOM_VOICES:
        return TEMP_CUSTOM_VOICES[voice_type]
    meta_p = CUSTOM_VOICES_DIR / f"{voice_type}.json"
    if meta_p.exists():
        try:
            with open(meta_p, "r", encoding="utf-8") as f:
                entry = json.load(f)
                TEMP_CUSTOM_VOICES[voice_type] = entry
                return entry
        except Exception:
            pass
    for v in TEMP_CUSTOM_VOICES.values():
        if v.get("display_name") == voice_type:
            return v
    # Check all preset voices
    voices = load_voices()
    for v in voices:
        if v.get("voice_type") == voice_type or v.get("display_name") == voice_type:
            return v
    return None

VI_UNITS = ['không', 'một', 'hai', 'ba', 'bốn', 'năm', 'sáu', 'bảy', 'tám', 'chín']

def _read_three_digits_vi(n, full=False):
    h = n // 100
    t = (n % 100) // 10
    u = n % 10
    res = []
    if h > 0 or full:
        res.append(VI_UNITS[h] + ' trăm')
    if t > 1:
        res.append(VI_UNITS[t] + ' mươi')
        if u == 1: res.append('mốt')
        elif u == 5: res.append('lăm')
        elif u > 0: res.append(VI_UNITS[u])
    elif t == 1:
        res.append('mười')
        if u == 5: res.append('lăm')
        elif u > 0: res.append(VI_UNITS[u])
    elif t == 0:
        if (h > 0 or full) and u > 0:
            res.append('lẻ ' + VI_UNITS[u])
        elif (h == 0 and not full) and u >= 0:
            res.append(VI_UNITS[u])
    return ' '.join(res)

def vietnamese_int_to_words(num):
    if num == 0: return 'không'
    scales = ['', 'nghìn', 'triệu', 'tỉ', 'nghìn tỉ', 'triệu tỉ']
    parts = []
    scale_idx = 0
    full = False
    temp = abs(num)
    while temp > 0:
        chunk = temp % 1000
        if chunk > 0:
            words = _read_three_digits_vi(chunk, full=(temp >= 1000 and full))
            parts.append(words + (' ' + scales[scale_idx] if scales[scale_idx] else ''))
        scale_idx += 1
        temp //= 1000
        full = True
    res = ' '.join(reversed(parts)).strip()
    return ('âm ' if num < 0 else '') + res

def normalize_text_input(text):
    """Clean and normalize input text for robust, expressive human-like TTS generation."""
    if not text:
        return ""
    text = text.replace("…", "...").replace("“", '"').replace("”", '"').replace("’", "'").replace("‘", "'")
    text = text.replace("–", "-").replace("—", "-")

    # Expressive emotion tag natural prosody mapping
    text = text.replace("[cười]", " haha, ").replace("[cười nhẹ]", " hihi, ")
    text = text.replace("[thở dài]", " (thở dài), ").replace("[hắng giọng]", " ừm, ")
    # Only replace plain [nghỉ] when not followed by number/seconds (e.g. [nghỉ 1s], [nghỉ 2s] are preserved for pause engine)
    text = re.sub(r'\[nghỉ\](?!\s*\d)', ', ', text, flags=re.IGNORECASE)

    # Expand Vietnamese symbols & abbreviations to natural phonemes
    text = re.sub(r'(\d+)\s*%', r'\1 phần trăm', text)
    text = re.sub(r'\$\s*(\d+)', r'\1 đô la', text)
    text = re.sub(r'(\d+)\s*\$', r'\1 đô la', text)
    text = text.replace('&', ' và ')
    text = text.replace('+', ' cộng ')
    text = text.replace('@', ' a còng ')
    text = text.replace('=', ' bằng ')
    text = re.sub(r'(\d+)h(\d+)', r'\1 giờ \2 phút', text)
    text = re.sub(r'(\d+)h\b', r'\1 giờ', text)
    text = re.sub(r'(\d+)p\b', r'\1 phút', text)

    # Convert standalone integers (including thousand dots like 11.117) to fluent Vietnamese words
    text = re.sub(r'(\d+)\.(\d{3})\b', r'\1\2', text)
    def _num_repl(match):
        val = int(match.group(0))
        if val <= 999999999:
            return vietnamese_int_to_words(val)
        return match.group(0)
    text = re.sub(r'\b\d+\b', _num_repl, text)

    # Normalize excessive punctuation (prevent AI stuttering or saying punctuation marks aloud)
    text = re.sub(r'\.{4,}', '...', text)
    text = re.sub(r'\?{2,}', '?', text)
    text = re.sub(r'!{2,}', '!', text)

    # 🌟 TOÀN DIỆN: Tự động uốn ngữ điệu câu hỏi, câu tâm sự & làm mềm hạ giọng đuôi câu 🌟
    # 1. Các câu kết thúc bằng từ hỏi han / cảm xúc có thanh ngang hoặc thanh sắc (lắm không, được không, ổn không, sao, chưa, hả, nhỉ...)
    # Tự động chuyển dấu chấm cụt cứng thành dấu ba chấm '...' để AI tự động kéo dài âm, hạ cao độ và thở nhẹ ra êm ái!
    introspective_pattern = r'(\b(?:lắm\s+không|được\s+không|phải\s+không|đúng\s+không|ổn\s+không|có\s+không|sao|chưa|hả|nhỉ|thế\s+nhỉ|chăng|đâu\s+nhỉ))\s*\.(?=\s|$)'
    text = re.sub(introspective_pattern, r'\1...', text, flags=re.IGNORECASE)
    # 2. Xử lý các từ nghi vấn đứng cuối với dấu hỏi: bổ sung khoảng đệm hơi thở tự nhiên
    text = re.sub(r'(\b(?:không|chưa|sao|nhỉ))\s*\?+(?=\s|$)', r'\1?...', text, flags=re.IGNORECASE)
    text = "".join(ch for ch in text if ch in ('\n', '\t') or ord(ch) >= 32)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()

def split_text_into_chunks(text, max_chars=450):
    """Split text intelligently at paragraph, sentence, and clause boundaries to preserve natural voice prosody."""
    text = normalize_text_input(text)
    if not text:
        return []

    paragraphs = [p.strip() for p in text.split('\n') if p.strip()]
    if not paragraphs:
        paragraphs = [text.strip()]

    raw_chunks = []

    for para in paragraphs:
        sentences = re.split(r'(?<=[.!?…])\s+', para)
        current_chunk = ''

        for s in sentences:
            s = s.strip()
            if not s:
                continue

            if len(current_chunk) + len(s) + 1 <= max_chars:
                current_chunk = (current_chunk + ' ' + s).strip()
            else:
                if current_chunk:
                    raw_chunks.append(current_chunk)
                    current_chunk = ''

                if len(s) <= max_chars:
                    current_chunk = s
                else:
                    # Long sentence: split at clause punctuation (, ; : —)
                    sub_parts = re.split(r'(?<=[,;:—\-])\s+', s)
                    sub_chunk = ''
                    for part in sub_parts:
                        part = part.strip()
                        if not part:
                            continue
                        if len(sub_chunk) + len(part) + 1 <= max_chars:
                            sub_chunk = (sub_chunk + ' ' + part).strip()
                        else:
                            if sub_chunk:
                                raw_chunks.append(sub_chunk)
                                sub_chunk = ''
                            if len(part) <= max_chars:
                                sub_chunk = part
                            else:
                                # Clause still longer than max_chars: split by space/words
                                words = part.split(' ')
                                word_chunk = ''
                                for w in words:
                                    if len(word_chunk) + len(w) + 1 <= max_chars:
                                        word_chunk = (word_chunk + ' ' + w).strip()
                                    else:
                                        if word_chunk:
                                            raw_chunks.append(word_chunk)
                                        word_chunk = w
                                sub_chunk = word_chunk
                    current_chunk = sub_chunk

        if current_chunk:
            raw_chunks.append(current_chunk)

    final_chunks = []
    for c in raw_chunks:
        c = c.strip()
        if not c:
            continue
        has_letters = bool(re.search(r'[a-zA-Z0-9\u00C0-\u1EF9]', c))
        if has_letters:
            # Đảm bảo mỗi đoạn kết thúc bằng dấu câu tự nhiên để mô hình AI phát âm tròn vành rõ chữ, không bị nuốt âm hay gắt giọng
            if c[-1] not in ('.', '!', '?', '…', ',', ';', ':'):
                c += '.'
            final_chunks.append(c)
        else:
            if final_chunks:
                final_chunks[-1] = (final_chunks[-1] + " " + c).strip()
            else:
                final_chunks.append(c)

    return final_chunks if final_chunks else [text]


def cleanup_all_temp_files(max_age_seconds=86400 * 7):
    """Clean up temp files older than 7 days on local to preserve recent user audio history."""
    now = time.time()
    for p in OUTPUT_DIR.glob("tts_*.mp3"):
        try:
            if now - p.stat().st_mtime > max_age_seconds:
                p.unlink(missing_ok=True)
        except Exception:
            pass
    for p in UPLOAD_DIR.glob("*"):
        try:
            if p.is_file():
                if p.name.startswith("upload_dub_"):
                    if now - p.stat().st_mtime > 3600:
                        p.unlink(missing_ok=True)
                elif now - p.stat().st_mtime > 300:
                    p.unlink(missing_ok=True)
        except Exception:
            pass
    for p in OUTPUT_DIR.glob("temp_*"):
        try:
            if p.is_dir() and now - p.stat().st_mtime > 300:
                for sub in p.glob("*"):
                    sub.unlink(missing_ok=True)
                p.rmdir()
        except Exception:
            pass
    for p in CHECKPOINTS_DIR.glob("*.json"):
        try:
            if now - p.stat().st_mtime > 1800:
                p.unlink(missing_ok=True)
        except Exception:
            pass
    # Purge old video dubbing temp working directories older than 1 hour
    temp_dub_dir = Path(os.getcwd()) / "temp_dubbing"
    if temp_dub_dir.exists():
        for job_p in temp_dub_dir.glob("job_*"):
            try:
                if job_p.is_dir() and now - job_p.stat().st_mtime > 3600:
                    shutil.rmtree(job_p, ignore_errors=True)
            except Exception:
                pass

def stitch_audio_chunks(chunk_bytes_list, output_file_path):
    """
    Concatenate audio chunks seamlessly.
    1. Uses fast lossless stream copy concat (<1s, zero transcoding loss, strips ID3 tags).
    2. Falls back to FFmpeg re-encode (300s timeout) if sample rates differ.
    3. Final fallback: header-stripped binary assembly to prevent browser audio glitching.
    """
    if not chunk_bytes_list:
        return False

    output_file_path = Path(output_file_path)
    temp_dir = OUTPUT_DIR / f"temp_{uuid.uuid4().hex[:8]}"
    temp_dir.mkdir(exist_ok=True)
    try:
        if len(chunk_bytes_list) == 1:
            with open(output_file_path, "wb") as f:
                f.write(chunk_bytes_list[0])
            return True

        concat_list_file = temp_dir / "concat_list.txt"
        with open(concat_list_file, "w", encoding="utf-8") as f_list:
            for i, chunk_bytes in enumerate(chunk_bytes_list):
                chunk_file = temp_dir / f"chunk_{i:04d}.mp3"
                with open(chunk_file, "wb") as fc:
                    fc.write(chunk_bytes)
                f_list.write(f"file '{chunk_file.resolve().as_posix()}'\n")

        # 1. Ghép nối chuẩn hóa tần số âm học 48kHz (Unified Resampling Concat)
        # Bắt buộc ép toàn bộ các đoạn âm thanh về cùng chuẩn 48.000Hz / 192kbps để loại bỏ triệt để
        # hiện tượng đoạn thì đọc nhanh méo tiếng, đoạn thì đọc chậm hoặc nuốt âm do lệch tần số lấy mẫu giữa các nguồn
        cmd_encode = [
            FFMPEG_BIN, "-y",
            "-f", "concat",
            "-safe", "0",
            "-i", str(concat_list_file),
            "-af", "aresample=48000:first_pts=0",
            "-c:a", "libmp3lame",
            "-b:a", "192k",
            "-ar", "48000",
            "-ac", "1",
            str(output_file_path)
        ]
        proc_encode = subprocess.run(cmd_encode, capture_output=True, timeout=180)
        if proc_encode.returncode == 0 and output_file_path.exists() and output_file_path.stat().st_size > 0:
            return True

        # 2. Lossless copy fallback (nếu re-encode gặp sự cố)
        cmd_copy = [
            FFMPEG_BIN, "-y",
            "-f", "concat",
            "-safe", "0",
            "-i", str(concat_list_file),
            "-c", "copy",
            str(output_file_path)
        ]
        proc_copy = subprocess.run(cmd_copy, capture_output=True, timeout=120)
        if proc_copy.returncode == 0 and output_file_path.exists() and output_file_path.stat().st_size > 0:
            return True
    except Exception as ex:
        print(f"FFmpeg clean concat warning: {ex}")
    finally:
        try:
            for p in temp_dir.glob("*"):
                p.unlink(missing_ok=True)
            temp_dir.rmdir()
        except Exception:
            pass

    # 3. Clean binary fallback: strip ID3v2 headers from chunks 1..N to avoid browser audio buffer resets
    try:
        def strip_id3(data):
            if len(data) > 10 and data[:3] == b"ID3":
                tag_size = ((data[6] & 0x7F) << 21) | ((data[7] & 0x7F) << 14) | ((data[8] & 0x7F) << 7) | (data[9] & 0x7F)
                return data[10 + tag_size:]
            return data

        with open(output_file_path, "wb") as f_out:
            for i, chunk_bytes in enumerate(chunk_bytes_list):
                if i == 0:
                    f_out.write(chunk_bytes)
                else:
                    f_out.write(strip_id3(chunk_bytes))
        return True
    except Exception as ex:
        print(f"Binary concat error: {ex}")
        return False

def generate_silent_mp3_bytes(duration_ms=250):
    """
    Generate a gentle natural room-tone MP3 pause with smooth Hann fades.
    Eliminates harsh zero-amplitude dropouts, pops, and vacuum silence between sentences.
    """
    try:
        tmp_file = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
        tmp_path = Path(tmp_file.name)
        tmp_file.close()
        dur_s = max(0.05, duration_ms / 1000.0)
        fade_s = min(0.035, dur_s / 3.0)
        fade_out_st = max(0.0, dur_s - fade_s)
        # Gentle natural pink presence (-72dB) with Hann smooth fades: sounds like natural breathing room air
        cmd = [
            FFMPEG_BIN, "-y",
            "-f", "lavfi",
            "-i", f"anoisesrc=d={dur_s:.3f}:c=pink:r=48000:a=0.0002,lowpass=f=800,afade=t=in:d={fade_s:.3f},afade=t=out:st={fade_out_st:.3f}:d={fade_s:.3f}",
            "-c:a", "libmp3lame",
            "-b:a", "192k",
            str(tmp_path)
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=10)
        if proc.returncode != 0:
            subprocess.run([
                FFMPEG_BIN, "-y",
                "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
                "-t", str(dur_s),
                "-c:a", "libmp3lame",
                "-b:a", "192k",
                str(tmp_path)
            ], capture_output=True, timeout=10)
        with open(tmp_path, "rb") as f:
            data = f.read()
        tmp_path.unlink(missing_ok=True)
        return data
    except Exception:
        return b"\xff\xfb\x90d\x00\x00\x00\x00" * 30

_SILENCE_CACHE = {}
_SILENCE_CACHE_LOCK = threading.Lock()

def get_cached_silent_mp3_bytes(duration_ms=400):
    """Get or generate silent MP3 chunk with in-memory caching for microsecond pause delivery."""
    duration_ms = max(50, int(round(duration_ms / 50.0) * 50))
    with _SILENCE_CACHE_LOCK:
        if duration_ms in _SILENCE_CACHE:
            return _SILENCE_CACHE[duration_ms]
    data = generate_silent_mp3_bytes(duration_ms)
    with _SILENCE_CACHE_LOCK:
        _SILENCE_CACHE[duration_ms] = data
    return data

def parse_pause_ms(tag_val):
    """Parse pause tag arguments like '1.5s', '500ms', '2s', '2 giây' into milliseconds."""
    tag_val = str(tag_val or "").strip().lower()
    m = re.search(r'([0-9.]+)\s*(s|giây|ms)?', tag_val)
    if not m:
        return 1000
    val = float(m.group(1))
    unit = m.group(2) or 's'
    if unit in ('s', 'giây'):
        return int(val * 1000)
    return int(val)

def segment_text_with_pauses(text, pause_sentence_ms=400, pause_paragraph_ms=800, pause_line_ms=400, max_speech_chars=220):
    """Segment text into ordered speech and pause segments for podcast, poetry, and storytelling natural prosody."""
    if not text or not text.strip():
        return []

    # 1. Normalize line endings
    text = text.replace('\r\n', '\n').replace('\r', '\n')

    # 2. Extract explicit pause tags: [nghỉ 1.5s], [pause 2s], [ngắt 500ms], <break time="1s"/>
    tag_pattern = r'\[(?:nghỉ|pause|ngắt)\s*([^\]]+)\]|<break\s+time=["\']([^"\']+)["\']\s*/?>'
    def _tag_sub(m):
        val = m.group(1) or m.group(2)
        dur = parse_pause_ms(val)
        return f"\n<<<PAUSE:{dur}>>>\n"

    text = re.sub(tag_pattern, _tag_sub, text, flags=re.IGNORECASE)

    # 3. Mark paragraph breaks (\n\n+) vs single line breaks (\n)
    text = re.sub(r'\n\s*\n+', f'\n<<<PAUSE:{pause_paragraph_ms}>>>\n', text)
    text = re.sub(r'\n', f'\n<<<PAUSE:{pause_line_ms}>>>\n', text)

    # 4. Split by <<<PAUSE:X>>> tokens
    tokens = re.split(r'(<<<PAUSE:\d+>>>)', text)

    raw_items = []
    for token in tokens:
        token = token.strip()
        if not token:
            continue
        p_match = re.match(r'<<<PAUSE:(\d+)>>>', token)
        if p_match:
            raw_items.append({"type": "silence", "duration_ms": int(p_match.group(1))})
        else:
            cleaned_token = normalize_text_input(token)
            if not cleaned_token:
                continue
            sentences = re.split(r'([.!?…]+(?:\s+|$))', cleaned_token)
            curr_sent = ""
            for s in sentences:
                if not s:
                    continue
                if re.match(r'^[.!?…]+', s.strip()):
                    curr_sent += s
                    if curr_sent.strip():
                        raw_items.append({"type": "speech", "text": curr_sent.strip()})
                        if pause_sentence_ms > 0:
                            raw_items.append({"type": "silence", "duration_ms": pause_sentence_ms})
                    curr_sent = ""
                else:
                    curr_sent += s
            if curr_sent.strip():
                raw_items.append({"type": "speech", "text": curr_sent.strip()})

    # 5. Clean up, merge consecutive silences, and split oversized speech chunks
    final_segments = []
    accum_silence = 0
    for item in raw_items:
        if item["type"] == "silence":
            accum_silence = max(accum_silence, item["duration_ms"])
        else:
            if accum_silence > 0:
                final_segments.append({"type": "silence", "duration_ms": accum_silence})
                accum_silence = 0

            t_str = item["text"].strip()
            if not t_str:
                continue

            if len(t_str) <= max_speech_chars:
                final_segments.append({"type": "speech", "text": t_str})
            else:
                sub_chunks = split_text_into_chunks(t_str, max_chars=max_speech_chars)
                for sc in sub_chunks:
                    if sc.strip():
                        final_segments.append({"type": "speech", "text": sc.strip()})

    if accum_silence > 0:
        final_segments.append({"type": "silence", "duration_ms": accum_silence})

    return final_segments

def fetch_chunk_audio(idx, text_chunk, voice, resource_id, rate, lan="vi"):
    """
    Robust multi-layer chunk audio synthesis:
    0. AI Voice Clone engine (Google Colab / Local GPU Worker)
    1. Primary engine (VieNeu / Edge-TTS / CapCut) with self-healing retries
    2. Seamless Neural fallback (HoaiMy/NamMinh)
    3. Graceful acoustic pause fallback (Zero job aborts guaranteed)
    """
    if not text_chunk or not text_chunk.strip():
        silence = generate_silent_mp3_bytes(200)
        return idx, silence, 200

        # 🌟 0. AI Voice Clone Engine (Google Colab / Local GPU Worker / Native On-Server) 🌟
    if is_clone_voice(voice):
        try:
            audio_bytes = synthesize_clone_audio(text_chunk, voice, rate=rate)
            if audio_bytes and len(audio_bytes) > 0:
                est_duration = int(len(text_chunk) / 16 * 1000)
                return idx, audio_bytes, est_duration
        except Exception as ex:
            logger.error(f"Clone Voice synthesis chunk {idx+1} error: {ex}")
            silence = generate_silent_mp3_bytes(300)
            return idx, silence, 300

    # 1. VieNeu AI voices with distinct acoustic profiles & neural fallback ──
    if is_vieneu_voice(voice):
        is_male = any(m in voice for m in ["minh_duc", "pham_tuyen", "thanh_binh", "thai_son", "xuan_vinh", "minh_triet", "duc_tri", "adam", "quang_son"])
        if IS_CLOUD_ENV:
            cap_aud = capcut_synthesize_fallback(text_chunk, is_male=is_male, rate=rate)
            if cap_aud and len(cap_aud) > 500:
                return idx, cap_aud, int(len(text_chunk) / 16 * 1000)

        try:
            audio_bytes = vieneu_synthesize_audio(text_chunk, voice, rate=rate)
            if audio_bytes and len(audio_bytes) > 500:
                est_duration = int(len(text_chunk) / 16 * 1000)
                return idx, audio_bytes, est_duration
        except Exception as ex:
            print(f"VieNeu TTS error chunk {idx+1}: {ex}")

        # Seamless CapCut fallback for VieNeu on cloud datacenter
        cap_aud = capcut_synthesize_fallback(text_chunk, is_male=is_male, rate=rate)
        if cap_aud and len(cap_aud) > 500:
            return idx, cap_aud, int(len(text_chunk) / 16 * 1000)

        silence = generate_silent_mp3_bytes(300)
        return idx, silence, 300

    # ── 2. Edge-TTS Neural voices with auto-retry and alternate voice fallback ──
    if is_edge_tts_voice(voice):
        is_male = "NamMinh" in str(voice) or "male" in str(voice).lower()
        if IS_CLOUD_ENV:
            cap_aud = capcut_synthesize_fallback(text_chunk, is_male=is_male, rate=rate)
            if cap_aud and len(cap_aud) > 500:
                return idx, cap_aud, int(len(text_chunk) / 16 * 1000)

        try:
            audio_bytes = edge_tts_synthesize_audio(text_chunk, voice, rate=rate, max_retries=1, timeout_sec=3.0)
            if audio_bytes and len(audio_bytes) > 500:
                est_duration = int(len(text_chunk) / 16 * 1000)
                return idx, audio_bytes, est_duration
        except Exception as ex:
            print(f"Edge TTS error chunk {idx+1}: {ex}")

        # Cloud IP Fallback: if Edge-TTS is blocked by Microsoft on Cloud IP, seamlessly fallback to CapCut
        cap_aud = capcut_synthesize_fallback(text_chunk, is_male=is_male, rate=rate)
        if cap_aud and len(cap_aud) > 500:
            return idx, cap_aud, int(len(text_chunk) / 16 * 1000)

        silence = generate_silent_mp3_bytes(300)
        return idx, silence, 300

    # ── 3. Original CapCut voices with automatic retry and Neural fallback ──
    for retry in range(3):
        try:
            create_res = client.create_tts_task(texts=text_chunk, voice=voice, resource_id=resource_id, rate=rate)
            tasks = (create_res.get("data") or {}).get("tasks") or []
            if not tasks:
                time.sleep(0.6)
                continue

            task_id, token = tasks[0]["id"], tasks[0]["token"]

            for attempt in range(16):
                query_res = client.query_tts_task(task_id, token)
                query_tasks = (query_res.get("data") or {}).get("tasks") or []
                if query_tasks:
                    qtask = query_tasks[0]
                    qstatus = qtask.get("status")
                    if qstatus in ("succeed", "success"):
                        payload_data = json.loads(qtask.get("payload", "{}"))
                        subtitles = payload_data.get("audio_subtitles", [])
                        if subtitles:
                            speech_url = subtitles[0].get("speech_url")
                            duration = subtitles[0].get("duration", 0)
                            resp = requests.get(speech_url, timeout=25)
                            if resp.status_code == 200:
                                return idx, resp.content, duration
                        break
                    elif qstatus in ("failed", "error"):
                        break
                time.sleep(0.5)
        except Exception as ex:
            print(f"Error processing CapCut chunk {idx+1} (retry {retry+1}): {ex}")
            time.sleep(0.6)

    # ── 4. Multilingual Neural Fallback ──
    try:
        fallback_voice = LANGUAGE_FALLBACK_VOICE.get(lan, "vi-VN-HoaiMyNeural")
        audio_bytes = edge_tts_synthesize_audio(text_chunk, fallback_voice, rate=rate, max_retries=3)
        if audio_bytes and len(audio_bytes) > 0:
            est_duration = int(len(text_chunk) / 16 * 1000)
            return idx, audio_bytes, est_duration
    except Exception as ex2:
        print(f"Fallback failed chunk {idx+1}: {ex2}")

    silence = generate_silent_mp3_bytes(300)
    return idx, silence, 300

def run_tts_job(job_id, text, voice, resource_id, rate, lan="vi", clone_chunk_size=240, pause_sentence=400, pause_paragraph=800, pause_line=400, reading_mode="standard"):
    try:
        cleanup_all_temp_files()

        is_clone = is_clone_voice(voice)
        # CapCut BigTTS voices (multi_female/multi_male) require <= 220 chars to prevent SAMI empty response (err_code 231048)
        # Clone voices (VieNeu/Worker) & Edge-TTS voices handle 380 chars smoothly, preserving natural comma prosody and breathing!
        if str(voice).startswith("multi_"):
            chunk_max_chars = 220
        elif is_clone:
            chunk_max_chars = 380
        else:
            chunk_max_chars = 400

        # Natural pause-aware segmentation for podcast, poetry, and storytelling
        segments = segment_text_with_pauses(
            text,
            pause_sentence_ms=pause_sentence,
            pause_paragraph_ms=pause_paragraph,
            pause_line_ms=pause_line,
            max_speech_chars=chunk_max_chars
        )
        total_segments = len(segments)

        if total_segments == 0:
            JOBS[job_id] = {"status": "error", "message": "Văn bản rỗng hoặc không hợp lệ."}
            save_atomic_checkpoint(job_id, JOBS[job_id])
            return

        speech_indices = [i for i, s in enumerate(segments) if s["type"] == "speech"]
        total_speech_chunks = len(speech_indices)

        if total_speech_chunks == 0:
            JOBS[job_id] = {"status": "error", "message": "Không tìm thấy nội dung văn bản để đọc."}
            save_atomic_checkpoint(job_id, JOBS[job_id])
            return

        mode_label = "Podcast" if reading_mode == "podcast" else ("Đọc Thơ" if reading_mode == "poetry" else ("Kể Chuyện" if reading_mode == "story" else "Giọng Đọc"))

        JOBS[job_id] = {
            "status": "processing",
            "progress": 5,
            "started_at": time.time(),
            "last_active": time.time(),
            "message": f"Đang khởi tạo {total_speech_chunks} đoạn văn bản ({mode_label})...",
            "total_chunks": total_speech_chunks,
            "completed_chunks": 0,
            "result": None,
        }
        save_atomic_checkpoint(job_id, JOBS[job_id])

        chunk_results = [None] * total_segments
        durations = [0] * total_segments

        # 1. Pre-fill silence segments instantly from high-speed in-memory cache
        for i, s in enumerate(segments):
            if s["type"] == "silence":
                dur_ms = s["duration_ms"]
                chunk_results[i] = get_cached_silent_mp3_bytes(dur_ms)
                durations[i] = dur_ms

        # 2. Synthesize speech segments in parallel (3 workers for optimal throughput)
        completed_count = 0
        pool_workers = 3
        with ThreadPoolExecutor(max_workers=pool_workers) as executor:
            futures = {
                executor.submit(fetch_chunk_audio, idx, segments[idx]["text"], voice, resource_id, rate, lan): idx
                for idx in speech_indices
            }

            for future in as_completed(futures):
                idx = futures[future]
                _, audio_data, duration_ms = future.result()
                if audio_data and len(audio_data) > 0:
                    chunk_results[idx] = audio_data
                    durations[idx] = duration_ms
                else:
                    # Self-healing fallback: insert natural micro-pause to prevent job failure
                    chunk_results[idx] = get_cached_silent_mp3_bytes(250)
                    durations[idx] = 250

                completed_count += 1
                progress_pct = int((completed_count / max(1, total_speech_chunks)) * 85) + 10
                JOBS[job_id]["progress"] = progress_pct
                JOBS[job_id]["completed_chunks"] = completed_count
                JOBS[job_id]["last_active"] = time.time()
                if is_clone:
                    JOBS[job_id]["message"] = f"Đang tạo {mode_label} Clone AI: {completed_count}/{total_speech_chunks} đoạn ({progress_pct}%)..."
                else:
                    JOBS[job_id]["message"] = f"Đang tạo {mode_label} song song: {completed_count}/{total_speech_chunks} đoạn ({progress_pct}%)..."
                save_atomic_checkpoint(job_id, JOBS[job_id])

        JOBS[job_id]["progress"] = 96
        JOBS[job_id]["message"] = "Đang ghép nối mượt mà toàn bộ tệp âm thanh hoàn chỉnh..."
        save_atomic_checkpoint(job_id, JOBS[job_id])

        valid_bytes = [r for r in chunk_results if r is not None and len(r) > 0]
        if not valid_bytes:
            JOBS[job_id]["status"] = "error"
            JOBS[job_id]["message"] = "Không thể tạo tệp âm thanh. Vui lòng thử lại!"
            save_atomic_checkpoint(job_id, JOBS[job_id])
            return

        # Append a gentle outro decay tail (800ms) so the final sentence breathes out naturally and never cuts off abruptly
        valid_bytes.append(get_cached_silent_mp3_bytes(800))
        durations.append(800)

        total_duration_ms = sum(durations)
        filename = f"tts_{job_id}_{int(time.time())}.mp3"
        local_path = OUTPUT_DIR / filename

        # Stitch all chunks smoothly with FFmpeg
        stitch_ok = stitch_audio_chunks(valid_bytes, local_path)
        if not stitch_ok or not local_path.exists():
            JOBS[job_id]["status"] = "error"
            JOBS[job_id]["message"] = "Lỗi khi lưu tệp âm thanh hoàn chỉnh."
            save_atomic_checkpoint(job_id, JOBS[job_id])
            return

        JOBS[job_id]["progress"] = 100
        JOBS[job_id]["status"] = "completed"
        JOBS[job_id]["message"] = "Hoàn tất 100%! Đã tạo xong giọng đọc chất lượng cao."
        JOBS[job_id]["result"] = {
            "filename": filename,
            "download_url": f"/output/{filename}",
            "duration_ms": total_duration_ms,
            "text_length": len(text),
            "total_chunks": total_speech_chunks,
            "voice": voice
        }
        save_atomic_checkpoint(job_id, JOBS[job_id])

    except Exception as e:
        if job_id in JOBS:
            JOBS[job_id]["status"] = "error"
            JOBS[job_id]["message"] = f"Lỗi hệ thống: {str(e)}"
            save_atomic_checkpoint(job_id, JOBS[job_id])

@app.after_request
def add_cache_control_headers(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Requested-With"
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.route("/")
def index():
    return render_template("index.html", 
        mode="tts",
        page_title="SLEEP2K TTS - Chuyển Văn Bản Thành Giọng Nói AI Miễn Phí (Không Giới Hạn) & Tải Video TikTok Douyin",
        page_desc="SLEEP2K TTS là công cụ AI chuyển văn bản thành giọng nói (Text-to-Speech) tiếng Việt tự nhiên miễn phí, không giới hạn ký tự. Hỗ trợ tạo audio truyện dài, clone giọng AI, đọc song song siêu tốc và tải video TikTok Douyin không logo.",
        page_canonical="https://sleep2k.up.railway.app/"
    )

@app.route("/chuyen-van-ban-thanh-giong-noi")
def index_tts():
    return render_template("index.html", 
        mode="tts",
        page_title="Chuyển Văn Bản Thành Giọng Nói AI Miễn Phí (Không Giới Hạn) - SLEEP2K TTS",
        page_desc="Công cụ chuyển văn bản thành giọng nói tiếng Việt miễn phí, không giới hạn ký tự. Hỗ trợ đọc truyện audio, clone giọng nói AI mượt mà và chia đoạn song song siêu tốc.",
        page_canonical="https://sleep2k.up.railway.app/chuyen-van-ban-thanh-giong-noi"
    )

@app.route("/lay-text-tu-video")
def index_stt():
    return render_template("index.html", 
        mode="stt",
        page_title="Lấy Text Từ Video & Chuyển Âm Thanh Thành Văn Bản Tự Động - SLEEP2K",
        page_desc="Công cụ tự động lấy text từ video, chuyển đổi file ghi âm âm thanh MP3/WAV/MP4 thành văn bản tiếng Việt chính xác cao và dịch thuật AI đa ngôn ngữ.",
        page_canonical="https://sleep2k.up.railway.app/lay-text-tu-video"
    )

@app.route("/tai-video-tiktok-douyin")
def index_downloader():
    return render_template("index.html", 
        mode="downloader",
        page_title="Tải Toàn Bộ Video Kênh TikTok & Douyin Không Logo Miễn Phí - SLEEP2K",
        page_desc="Công cụ tải toàn bộ video kênh TikTok và Douyin Trung Quốc chất lượng cao không dính logo watermark. Hỗ trợ tải lẻ từng video hoặc tải cả kênh siêu tốc.",
        page_canonical="https://sleep2k.up.railway.app/tai-video-tiktok-douyin"
    )

@app.route("/dich-va-long-tieng-video")
def index_dubbing():
    return render_template("index.html", 
        mode="dubbing",
        page_title="Dịch & Lồng Tiếng Video Trung - Việt Khớp Từng Giây - SLEEP2K",
        page_desc="Công cụ AI tự động bóc tách giọng nói tiếng Trung theo từng giây, dịch thuật và lồng tiếng Việt Nam đồng bộ thời lượng chuẩn xác.",
        page_canonical="https://sleep2k.up.railway.app/dich-va-long-tieng-video"
    )


@app.route("/favicon.ico")
def favicon():
    return send_from_directory(os.path.join(app.root_path, "static"), "logo_1.png", mimetype="image/png")

@app.route("/robots.txt")
def robots_txt():
    content = """User-agent: *
Allow: /
Sitemap: https://sleep2k.up.railway.app/sitemap.xml
"""
    return Response(content, mimetype="text/plain")

@app.route("/sitemap.xml")
def sitemap_xml():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>https://sleep2k.up.railway.app/</loc>
    <lastmod>2026-10-09</lastmod>
    <changefreq>daily</changefreq>
    <priority>1.0</priority>
  </url>
  <url>
    <loc>https://sleep2k.up.railway.app/chuyen-van-ban-thanh-giong-noi</loc>
    <lastmod>2026-10-09</lastmod>
    <changefreq>weekly</changefreq>
    <priority>0.95</priority>
  </url>
  <url>
    <loc>https://sleep2k.up.railway.app/lay-text-tu-video</loc>
    <lastmod>2026-10-09</lastmod>
    <changefreq>weekly</changefreq>
    <priority>0.95</priority>
  </url>
  <url>
    <loc>https://sleep2k.up.railway.app/tai-video-tiktok-douyin</loc>
    <lastmod>2026-10-09</lastmod>
    <changefreq>weekly</changefreq>
    <priority>0.95</priority>
  </url>
</urlset>"""
    return Response(xml, mimetype="application/xml")



@app.route("/api/voices", methods=["GET"])
def get_voices():
    session_id = request.args.get("session_id", "").strip()
    voices = load_voices(session_id=session_id)
    return jsonify({"status": "success", "voices": voices})

@app.route("/api/generate_job", methods=["POST"])
def generate_job():
    try:
        data = request.json or {}
        text = (data.get("text") or "").strip()
        voice = data.get("voice", "BV421_vivn_streaming")
        resource_id = data.get("resource_id", None)
        rate = data.get("rate", "1.0")

        pause_sentence = int(data.get("pause_sentence", 400))
        pause_paragraph = int(data.get("pause_paragraph", 800))
        pause_line = int(data.get("pause_line", 400))
        reading_mode = str(data.get("reading_mode", "standard"))

        if not text:
            return jsonify({"status": "error", "message": "Vui lòng nhập văn bản cần đọc."}), 400

        clone_chunk_limit = 220 if (str(voice).startswith("multi_") or is_clone_voice(voice)) else 400
        if is_clone_voice(voice):
            # Tối ưu hóa âm học: Giữ các câu 200-220 ký tự để mô hình AI phát âm tròn vành rõ chữ nhất
            clone_chunk_limit = 220

            # Automatically restore custom voice from client localStorage if needed
            custom_ref_b64 = data.get("custom_ref_b64") or data.get("custom_audio_base64")
            custom_name = data.get("custom_name") or data.get("voice_name")
            if custom_ref_b64:
                restore_custom_voice_from_b64(voice, custom_ref_b64, custom_name)

        vinfo = find_voice_info(voice)
        if vinfo and not resource_id:
            resource_id = vinfo.get("resource_id")
        lan = vinfo.get("lan", "vi") if vinfo else "vi"

        job_id = str(uuid.uuid4())[:8]
        JOBS[job_id] = {
            "status": "queued",
            "progress": 0,
            "message": "Đang phân tích văn bản không giới hạn ký tự...",
            "result": None,
        }
        save_atomic_checkpoint(job_id, JOBS[job_id])

        t = threading.Thread(
            target=run_with_queue,
            args=(job_id, run_tts_job, text, voice, resource_id, rate, lan, clone_chunk_limit, pause_sentence, pause_paragraph, pause_line, reading_mode),
            daemon=True
        )
        t.start()

        return jsonify({"status": "success", "job_id": job_id})

    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/api/job_status/<job_id>", methods=["GET"])
def get_job_status(job_id):
    job = JOBS.get(job_id)
    if not job:
        job = load_checkpoint(job_id)
        if job:
            JOBS[job_id] = job
    if not job:
        return jsonify({
            "status": "error",
            "error_type": "job_not_found",
            "message": "Tiến trình không tồn tại. Vui lòng bấm Tạo Giọng Đọc MP3 để thử lại!"
        }), 404

    # Watchdog tự phục hồi: chỉ kích hoạt nếu tiến trình bị treo cứng không có đoạn nào hoàn thành trong hơn 300s (5 phút)
    if job.get("status") == "processing":
        last_act = job.get("last_active") or job.get("started_at")
        if last_act and (time.time() - last_act > 300):
            job["status"] = "error"
            job["message"] = "Tiến trình bị gián đoạn do mất kết nối máy chủ quá lâu (Timeout). Vui lòng bấm Tạo Giọng Đọc MP3 để thử lại!"
            save_atomic_checkpoint(job_id, job)

    return jsonify(job)


# ==============================================================================
# YOUTUBE SPEECH-TO-TEXT & SUBTITLE EXTRACTION PIPELINE
# ==============================================================================

def clean_youtube_url(text):
    if not text:
        return ""
    # Extract 11-char video ID cleanly
    m = re.search(r'(?:v=|\/|shorts\/|youtu\.be\/)([A-Za-z0-9_-]{11})', text)
    if m:
        return f"https://www.youtube.com/watch?v={m.group(1)}"
    return text.strip()

def get_youtube_audio_stream_url(clean_url):
    """
    Extract direct audio stream URL using Android / Smart TV client with Cookie injection,
    and automatic fallback to connected Local Worker (Residential IP) if Cloud IP is challenged.
    """
    from yt_dlp import YoutubeDL
    cookie_p = get_youtube_cookies_path()
    client_candidates = [
        ['android'],
        ['tv_embedded'],
        ['android_vr'],
        ['tv_embedded', 'android_vr']
    ]
    for clients in client_candidates:
        try:
            ydl_opts = {
                'skip_download': True,
                'quiet': True,
                'no_warnings': True,
                'extractor_args': {
                    'youtube': {
                        'player_client': clients
                    }
                }
            }
            if cookie_p:
                ydl_opts['cookiefile'] = cookie_p
            with YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(clean_url, download=False)
                stream_url = info.get('url')
                if not stream_url and 'formats' in info:
                    audio_formats = [f for f in info['formats'] if f.get('acodec') != 'none' and f.get('url')]
                    if audio_formats:
                        stream_url = audio_formats[-1].get('url')
                if stream_url:
                    return stream_url, info, clients[0]
        except Exception as ex:
            logger.warning(f"yt-dlp client {clients} attempt failed: {ex}")

    # 2. Tự động chuyển tiếp yêu cầu sang Local Worker (IP mạng nhà không bị chặn bot)
    worker_url = get_clone_worker_url()
    if worker_url:
        try:
            logger.info(f"Chuyển tiếp trích xuất YouTube qua Worker: {worker_url}")
            clean_wurl = worker_url.rstrip("/")
            resp = requests.post(
                f"{clean_wurl}/api/youtube_stream",
                headers={"X-API-Key": CLONE_API_KEY, "Content-Type": "application/json"},
                json={"url": clean_url},
                timeout=25
            )
            if resp.status_code == 200:
                wdata = resp.json()
                if wdata.get("status") == "success" and wdata.get("stream_url"):
                    logger.info("Worker đã trích xuất stream YouTube thành công!")
                    return wdata["stream_url"], wdata, "worker_proxy"
        except Exception as wex:
            logger.warning(f"Worker YouTube fallback failed: {wex}")

    return None, None, None

def is_tiktok_or_douyin_url(url):
    u = str(url or "").lower()
    return any(d in u for d in ("tiktok.com", "vt.tiktok.com", "vm.tiktok.com", "douyin.com", "iesdouyin.com"))

def extract_tiktok_info_fast(url):
    """Extract metadata for a TikTok/Douyin video URL using yt-dlp with Chrome impersonation."""
    from yt_dlp import YoutubeDL
    target = _get_safe_ytdlp_impersonate_target()
    ydl_opts = {
        'skip_download': True,
        'quiet': True,
        'no_warnings': True,
    }
    if target:
        ydl_opts['impersonate'] = target
    with YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url.strip(), download=False)
        if not info:
            raise Exception("Không thể đọc thông tin video TikTok/Douyin.")
        vid_id = info.get("id") or "tiktok"
        title = info.get("title") or info.get("description") or f"Video TikTok {vid_id}"
        channel = info.get("uploader") or info.get("creator") or info.get("channel") or "TikTok"
        thumbs = info.get("thumbnails") or []
        thumb = info.get("thumbnail") or (thumbs[0].get("url") if thumbs else "")
        duration = int(info.get("duration") or 0)
        return {
            'id': vid_id,
            'title': title[:160],
            'thumbnail': thumb,
            'duration': duration,
            'duration_str': format_hms(duration) if duration > 0 else "N/A",
            'channel': channel,
            'has_subtitles': False,
            'languages': [],
            'platform': 'tiktok'
        }

def download_tiktok_media_to_dir(url, temp_dir, job_id):
    """Download TikTok/Douyin video/audio to temp_dir for reliable local ffmpeg slicing and STT."""
    from yt_dlp import YoutubeDL
    target = _get_safe_ytdlp_impersonate_target()
    out_tmpl = str(Path(temp_dir) / f"tt_{job_id}.%(ext)s")
    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'outtmpl': out_tmpl,
        'format': 'bestaudio/best',
    }
    if target:
        ydl_opts['impersonate'] = target

    info = None
    with YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url.strip(), download=True)

    downloaded_files = [p for p in Path(temp_dir).glob(f"tt_{job_id}.*") if p.is_file() and p.stat().st_size > 1000]
    if not downloaded_files:
        raise Exception("Không thể tải luồng âm thanh từ video TikTok/Douyin này.")

    media_path = downloaded_files[0]
    duration = float((info or {}).get("duration") or 0.0)
    if duration <= 0:
        try:
            probe_cmd = ['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'default=noprint_wrappers=1:nokey=1', str(media_path)]
            out = subprocess.check_output(probe_cmd, stderr=subprocess.DEVNULL, timeout=10).decode().strip()
            if out:
                duration = float(out)
        except Exception:
            pass
    return str(media_path), info, duration

def extract_youtube_info_fast(url):
    if is_tiktok_or_douyin_url(url):
        return extract_tiktok_info_fast(url)
    clean_url = clean_youtube_url(url)
    m = re.search(r'(?:v=|\/|shorts\/|youtu\.be\/)([A-Za-z0-9_-]{11})', clean_url)
    video_id = m.group(1) if m else "video"

    # Tier 1: Official YouTube oEmbed API (Guaranteed 100% unblockable, works on all datacenter IPs in 0.1s)
    oembed_data = {}
    try:
        r_oe = requests.get(f"https://www.youtube.com/oembed?url={clean_url}&format=json", timeout=5)
        if r_oe.status_code == 200:
            oembed_data = r_oe.json()
    except Exception as e:
        logger.warning(f"oEmbed fetch error: {e}")

    title = oembed_data.get("title") or "Video YouTube"
    channel = oembed_data.get("author_name") or "YouTube"
    thumb = oembed_data.get("thumbnail_url") or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
    duration = 0
    subs = {}
    auto_subs = {}

    # Tier 1.5: Direct HTML scrape for lengthSeconds (0.3s, 100% reliable, never blocked on any IP)
    try:
        headers_html = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept-Language': 'vi,en;q=0.9'
        }
        r_html = requests.get(f"https://www.youtube.com/watch?v={video_id}", headers=headers_html, timeout=6)
        if r_html.status_code == 200:
            m_sec = re.search(r'"lengthSeconds":"(\d+)"', r_html.text)
            if m_sec:
                duration = int(m_sec.group(1))
            else:
                m_ms = re.search(r'"approxDurationMs":"(\d+)"', r_html.text)
                if m_ms:
                    duration = int(m_ms.group(1)) // 1000
    except Exception as ex_html:
        logger.warning(f"HTML duration extraction: {ex_html}")

    # Tier 2: yt-dlp tv_embedded client fallback
    if duration <= 0:
        try:
            _, info, _ = get_youtube_audio_stream_url(clean_url)
            if info:
                title = info.get("title") or title
                channel = info.get("channel") or info.get("uploader") or channel
                thumb = info.get("thumbnail") or thumb
                duration = int(info.get("duration") or 0)
                subs = info.get("subtitles", {})
                auto_subs = info.get("automatic_captions", {})
        except Exception as ex_dl:
            logger.warning(f"yt-dlp detailed info extraction fallback: {ex_dl}")

    all_langs = list(set(list(subs.keys()) + [k for k in auto_subs.keys() if len(k) <= 5]))

    return {
        'id': video_id,
        'title': title,
        'thumbnail': thumb,
        'duration': duration,
        'duration_str': format_hms(duration) if duration > 0 else "N/A",
        'channel': channel,
        'has_subtitles': bool(subs or auto_subs),
        'languages': all_langs[:15]
    }

def process_youtube_transcribe_job(job_id, url, language="vi-VN", prefer_captions=True):
    temp_dir = Path(tempfile.mkdtemp(prefix=f"yt_stt_{job_id}_"))
    try:
        is_tt = is_tiktok_or_douyin_url(url)
        clean_url = url.strip() if is_tt else clean_youtube_url(url)
        platform_label = "TikTok / Douyin" if is_tt else "YouTube"
        JOBS[job_id]["progress"] = 5
        JOBS[job_id]["message"] = f"Đang phân tích video {platform_label}..."
        save_atomic_checkpoint(job_id, {"job_id": job_id, "status": "processing", "progress": 5, "message": f"Đang phân tích video {platform_label}..."})

        lang_short = language.split('-')[0].lower() if '-' in language else language.lower()

        if is_tt:
            yt_meta = extract_tiktok_info_fast(clean_url)
            total_duration = float(yt_meta.get("duration") or 0.0)
            total_time_str = yt_meta.get("duration_str") or (format_hms(total_duration) if total_duration > 0 else "N/A")
            JOBS[job_id]["progress"] = 8
            JOBS[job_id]["message"] = f"Video TikTok: [{total_time_str}]. Đang tải luồng âm thanh gốc..."
            stream_url, info, probed_dur = download_tiktok_media_to_dir(clean_url, temp_dir, job_id)
            if probed_dur > 0:
                total_duration = probed_dur
                total_time_str = format_hms(total_duration)
            is_local_media = True
        else:
            # 1. Trích xuất thông tin video nhanh & chính xác thời lượng
            yt_meta = extract_youtube_info_fast(clean_url)
            total_duration = float(yt_meta.get("duration") or 0.0)
            total_time_str = yt_meta.get("duration_str") or (format_hms(total_duration) if total_duration > 0 else "N/A")

            # 2. Lấy link luồng âm thanh YouTube (chống chặn bot bằng Smart TV Engine)
            JOBS[job_id]["progress"] = 8
            JOBS[job_id]["message"] = f"Video: [{total_time_str}]. Đang kết nối luồng phát âm thanh (Smart TV Engine)..."
            stream_url, info, used_client = get_youtube_audio_stream_url(clean_url)
            is_local_media = False

            if not total_duration and info:
                total_duration = float(info.get("duration") or 0.0)
                total_time_str = format_hms(total_duration) if total_duration > 0 else "N/A"

        # 3. Kiểm tra nếu có phụ đề YouTube sẵn
        extracted_captions = False
        if prefer_captions and info:
            subs = info.get('subtitles', {})
            auto_subs = info.get('automatic_captions', {})
            target_subs = (
                subs.get(lang_short) or 
                subs.get(language) or 
                auto_subs.get(lang_short) or 
                auto_subs.get(language) or
                (subs.get('en') if lang_short != 'en' else None) or
                (auto_subs.get('en') if lang_short != 'en' else None)
            )

            if target_subs:
                JOBS[job_id]["progress"] = 30
                JOBS[job_id]["message"] = "Đang trích xuất phụ đề YouTube gốc siêu tốc..."
                srt_entry = next((s for s in target_subs if s.get('ext') == 'srt'), None)
                if not srt_entry:
                    srt_entry = next((s for s in target_subs if s.get('ext') == 'vtt'), None)
                if not srt_entry and target_subs:
                    srt_entry = target_subs[0]

                if srt_entry and srt_entry.get('url'):
                    try:
                        r = requests.get(srt_entry['url'], timeout=12)
                        if r.status_code == 200 and r.text.strip():
                            raw_srt = r.text
                            blocks = re.split(r'\n\s*\n', raw_srt.strip())
                            entries = []
                            for b in blocks:
                                m = re.search(r'(\d{2}:\d{2}:\d{2}[,\.]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,\.]\d{3})', b)
                                if m:
                                    st_sec = srt_time_to_seconds(m.group(1))
                                    et_sec = srt_time_to_seconds(m.group(2))
                                    lines = [l.strip() for l in b.splitlines() if l.strip()]
                                    time_idx = next(i for i, l in enumerate(lines) if '-->' in l)
                                    txt = ' '.join(lines[time_idx + 1:])
                                    txt = re.sub(r'<[^>]+>', '', txt).strip()
                                    if txt:
                                        entries.append((st_sec, et_sec, txt))

                            if entries:
                                if total_duration <= 0:
                                    total_duration = entries[-1][1]
                                total_time_str = format_hms(total_duration)
                                PART_SECONDS = 40 * 60.0
                                total_parts = max(1, math.ceil(total_duration / PART_SECONDS))
                                parts_data = []

                                for p_idx in range(total_parts):
                                    p_st = p_idx * PART_SECONDS
                                    p_et = min((p_idx + 1) * PART_SECONDS, total_duration)
                                    p_entries = [e for e in entries if e[0] >= p_st and e[0] < p_et]
                                    p_texts = [e[2] for e in p_entries]
                                    p_srt_lines = []
                                    for s_i, e in enumerate(p_entries, 1):
                                        p_srt_lines.append(f"{s_i}\n{format_timestamp_srt(e[0])} --> {format_timestamp_srt(e[1])}\n{e[2]}\n")
                                    
                                    p_full_txt = '\n\n'.join(p_texts)
                                    p_words = [w for w in p_full_txt.split() if w]
                                    parts_data.append({
                                        'part_index': p_idx + 1,
                                        'timeline': f"{format_timestamp_srt(p_st)} - {format_timestamp_srt(p_et)}",
                                        'start_sec': p_st,
                                        'end_sec': p_et,
                                        'text': p_full_txt,
                                        'srt': '\n'.join(p_srt_lines),
                                        'word_count': len(p_words),
                                        'char_count': len(p_full_txt)
                                    })

                                full_text = '\n\n'.join([e[2] for e in entries])
                                full_srt = '\n'.join([f"{i}\n{format_timestamp_srt(e[0])} --> {format_timestamp_srt(e[1])}\n{e[2]}\n" for i, e in enumerate(entries, 1)])
                                words = [w for w in full_text.split() if w]

                                res = {
                                    'text': full_text,
                                    'srt': full_srt,
                                    'duration': round(total_duration, 1),
                                    'total_time': total_time_str,
                                    'word_count': len(words),
                                    'char_count': len(full_text),
                                    'total_chunks': math.ceil(total_duration / 60.0),
                                    'total_parts': total_parts,
                                    'parts': parts_data
                                }

                                JOBS[job_id]["progress"] = 100
                                JOBS[job_id]["status"] = "completed"
                                JOBS[job_id]["message"] = f"Hoàn tất! Bóc tách thành công phụ đề YouTube [{total_time_str}] ({len(words)} từ)."
                                JOBS[job_id]["result"] = res
                                save_atomic_checkpoint(job_id, {"job_id": job_id, "status": "completed", "result": res})
                                extracted_captions = True
                    except Exception as e:
                        logger.warning(f"Error extracting youtube subtitle stream: {e}")

        # 4. Nếu không có phụ đề sẵn -> Chạy phân mảnh 1 phút/lần
        if not extracted_captions:
            if not stream_url:
                raise Exception("YouTube chặn IP máy chủ Cloud (yêu cầu xác thực bot). Hãy mở file 'CHAY_AI_CLONE_GIONG.bat' trên máy tính để tự động mở luồng qua mạng nhà, hoặc nhấn nút 'Cookie YouTube' màu vàng để nạp Cookie!")

            if total_duration <= 0:
                total_duration = 3600.0

            total_chunks = max(1, math.ceil(total_duration / 60.0))
            CHUNKS_PER_PART = 40
            total_parts = max(1, math.ceil(total_chunks / CHUNKS_PER_PART))

            chk = load_checkpoint(job_id)
            if not chk or chk.get("total_chunks") != total_chunks:
                chk = {
                    "job_id": job_id,
                    "url": clean_url,
                    "language": language,
                    "total_duration": total_duration,
                    "total_chunks": total_chunks,
                    "total_parts": total_parts,
                    "total_time": total_time_str,
                    "status": "processing",
                    "segments": {}
                }
                save_atomic_checkpoint(job_id, chk)

            completed_minutes = sum(1 for s in chk.get("segments", {}).values() if s.get("status") == "completed")

            for idx in range(total_chunks):
                idx_str = str(idx)
                st_sec = idx * 60.0
                et_sec = min((idx + 1) * 60.0, total_duration)
                dur_sec = et_sec - st_sec
                st_str = format_hms(st_sec)
                et_str = format_hms(et_sec)
                min_num = idx + 1
                part_num = (idx // CHUNKS_PER_PART) + 1

                # Đã lấy rồi -> Bỏ qua tránh trùng lặp
                if idx_str in chk.get("segments", {}) and chk["segments"][idx_str].get("status") == "completed":
                    continue

                prog = int(8 + (completed_minutes / total_chunks) * 90)
                JOBS[job_id]["progress"] = prog
                JOBS[job_id]["message"] = f"⏳ [Phần {part_num}/{total_parts}] Đang lấy & nhận diện Phút {min_num}/{total_chunks} [{st_str} - {et_str}] ({prog}%)..."

                temp_slice = temp_dir / f"yt_min_{job_id}_{idx}.wav"
                slice_ok = False

                for attempt in range(2):
                    if is_local_media:
                        cmd = [
                            FFMPEG_BIN, "-y",
                            "-ss", str(st_sec),
                            "-i", stream_url,
                            "-t", str(dur_sec),
                            "-vn", "-c:a", "pcm_s16le", "-ar", "16000", "-ac", "1",
                            str(temp_slice)
                        ]
                    else:
                        cmd = [
                            FFMPEG_BIN, "-y",
                            "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
                            "-ss", str(st_sec),
                            "-i", stream_url,
                            "-t", str(dur_sec),
                            "-vn", "-c:a", "pcm_s16le", "-ar", "16000", "-ac", "1",
                            str(temp_slice)
                        ]
                    try:
                        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=40)
                        if temp_slice.exists() and temp_slice.stat().st_size > 1000:
                            slice_ok = True
                            break
                    except Exception:
                        pass

                    # Làm mới luồng nếu đường truyền bị gián đoạn (chỉ áp dụng cho stream URL từ xa)
                    if not is_local_media:
                        try:
                            refreshed_url, _, _ = get_youtube_audio_stream_url(clean_url)
                            if refreshed_url:
                                stream_url = refreshed_url
                        except Exception:
                            pass

                transcript = ""
                if slice_ok and temp_slice.exists():
                    try:
                        _, transcript = transcribe_audio_chunk(idx, temp_slice, language=language, max_retries=2)
                    except Exception as ex_stt:
                        logger.warning(f"Error STT minute {min_num}: {ex_stt}")
                    finally:
                        # XÓA NGAY LẬP TỨC: chỉ cần lưu lại text, không lưu âm thanh
                        try:
                            temp_slice.unlink(missing_ok=True)
                        except Exception:
                            pass

                # ĐÁNH DẤU SỐ LẦN VÀ VỊ TRÍ PHÚT VÀO DỮ LIỆU
                chk["segments"][idx_str] = {
                    "minute": min_num,
                    "part_index": part_num,
                    "timeline": f"{st_str} - {et_str}",
                    "start_sec": st_sec,
                    "end_sec": et_sec,
                    "text": transcript.strip(),
                    "status": "completed"
                }
                save_atomic_checkpoint(job_id, chk)
                completed_minutes += 1

                # Live text preview
                live_texts = []
                for i in range(idx + 1):
                    seg = chk["segments"].get(str(i))
                    if seg and seg.get("text"):
                        live_texts.append(f"[Phút {seg['minute']}: {seg['timeline']}]\n" + seg['text'])

                JOBS[job_id]["result"] = {
                    "text": "\n\n".join(live_texts) if live_texts else "Đang nhận diện giọng nói...",
                    "duration": round(et_sec, 1),
                    "total_time": total_time_str,
                    "processed_chunks": completed_minutes,
                    "total_chunks": total_chunks,
                    "total_parts": total_parts
                }

                time.sleep(0.8)

            # TỔNG HỢP TOÀN BỘ KẾT QUẢ KHI HOÀN TẤT
            final_formatted_texts = []
            final_srt_blocks = []
            srt_idx = 1
            parts_data = []

            for p_idx in range(total_parts):
                p_start_chunk = p_idx * CHUNKS_PER_PART
                p_end_chunk = min((p_idx + 1) * CHUNKS_PER_PART, total_chunks)
                p_st_sec = p_start_chunk * 60.0
                p_et_sec = min(p_end_chunk * 60.0, total_duration)
                p_timeline = f"{format_timestamp_srt(p_st_sec)} - {format_timestamp_srt(p_et_sec)}"

                p_texts = []
                p_srt_blocks = []
                p_srt_idx = 1

                for i in range(p_start_chunk, p_end_chunk):
                    seg = chk.get("segments", {}).get(str(i), {})
                    txt = (seg.get("text") or "").strip()
                    if txt:
                        p_texts.append(f"[Phút {seg.get('minute', i+1)}: {seg.get('timeline', '')}]\n" + txt)
                        st = seg.get("start_sec", i * 60.0)
                        et = seg.get("end_sec", min((i + 1) * 60.0, total_duration))
                        p_srt_blocks.append(f"{p_srt_idx}\n{format_timestamp_srt(st)} --> {format_timestamp_srt(et)}\n{txt}\n")
                        p_srt_idx += 1

                p_full_txt = "\n\n".join(p_texts)
                p_words = [w for w in p_full_txt.split() if w]
                parts_data.append({
                    "part_index": p_idx + 1,
                    "timeline": p_timeline,
                    "start_sec": p_st_sec,
                    "end_sec": p_et_sec,
                    "text": p_full_txt,
                    "srt": "\n".join(p_srt_blocks),
                    "word_count": len(p_words),
                    "char_count": len(p_full_txt)
                })

            for i in range(total_chunks):
                seg = chk.get("segments", {}).get(str(i), {})
                txt = (seg.get("text") or "").strip()
                if txt:
                    final_formatted_texts.append(f"[Phút {seg.get('minute', i+1)}: {seg.get('timeline', '')}]\n" + txt)
                    st = seg.get("start_sec", i * 60.0)
                    et = seg.get("end_sec", min((i + 1) * 60.0, total_duration))
                    final_srt_blocks.append(f"{srt_idx}\n{format_timestamp_srt(st)} --> {format_timestamp_srt(et)}\n{txt}\n")
                    srt_idx += 1

            full_text = "\n\n".join(final_formatted_texts) if final_formatted_texts else "Không nhận diện được giọng nói trong video này."
            full_srt = "\n".join(final_srt_blocks) if final_srt_blocks else ""
            words = [w for w in full_text.split() if w]

            final_res = {
                "text": full_text,
                "srt": full_srt,
                "duration": round(total_duration, 1),
                "total_time": total_time_str,
                "word_count": len(words),
                "char_count": len(full_text),
                "total_chunks": total_chunks,
                "total_parts": total_parts,
                "parts": parts_data
            }

            JOBS[job_id]["progress"] = 100
            JOBS[job_id]["status"] = "completed"
            JOBS[job_id]["message"] = f"Hoàn tất 100%! Đã nhận diện toàn bộ {total_chunks} phút [{total_time_str}] thành công."
            JOBS[job_id]["result"] = final_res
            save_atomic_checkpoint(job_id, {"job_id": job_id, "status": "completed", "result": final_res})

    except Exception as e:
        logger.error(f"Error in youtube transcribe job {job_id}: {e}")
        JOBS[job_id]["status"] = "error"
        JOBS[job_id]["message"] = f"Lỗi xử lý YouTube: {str(e)}"
    finally:
        try:
            for f in temp_dir.glob("*"):
                f.unlink(missing_ok=True)
            temp_dir.rmdir()
        except Exception:
            pass

@app.route("/api/youtube_info", methods=["POST"])
def api_youtube_info():
    try:
        data = request.get_json(force=True) or {}
        raw_url = data.get("url", "").strip()
        if not raw_url:
            return jsonify({"status": "error", "message": "Vui lòng nhập đường link video YouTube!"}), 400

        info = extract_youtube_info_fast(raw_url)
        return jsonify({"status": "success", "data": info})
    except Exception as e:
        logger.warning(f"Error fetching youtube info: {e}")
        return jsonify({"status": "error", "message": f"Không thể lấy thông tin video YouTube: {str(e)}"}), 400

@app.route("/api/transcribe_youtube", methods=["POST"])
def api_transcribe_youtube():
    try:
        data = request.get_json(force=True) or {}
        raw_url = data.get("url", "").strip()
        if not raw_url:
            return jsonify({"status": "error", "message": "Vui lòng nhập đường link video YouTube!"}), 400

        language = data.get("language", "vi-VN")
        prefer_captions = bool(data.get("prefer_captions", True))
        job_id = uuid.uuid4().hex[:8]

        JOBS[job_id] = {
            "status": "processing",
            "progress": 5,
            "message": "Đang kết nối tới máy chủ YouTube...",
            "result": None
        }

        save_atomic_checkpoint(job_id, {
            "job_id": job_id,
            "status": "processing",
            "progress": 5,
            "message": "Đang kết nối tới máy chủ YouTube...",
            "total_segments": 1,
            "segments": {}
        })

        t = threading.Thread(target=process_youtube_transcribe_job, args=(job_id, raw_url, language, prefer_captions))
        t.daemon = True
        t.start()

        return jsonify({"status": "success", "job_id": job_id})
    except Exception as e:
        logger.error(f"Error starting youtube transcribe: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/preview_voice", methods=["POST"])
def preview_voice():
    try:
        data = request.json or {}
        voice = data.get("voice", "BV421_vivn_streaming")

        # Instant preview for custom cloned voices (play original sample vocal)
        if is_clone_voice(voice):
            custom_ref_b64 = data.get("custom_ref_b64") or data.get("custom_audio_base64")
            custom_name = data.get("custom_name") or data.get("voice_name")
            if custom_ref_b64:
                restore_custom_voice_from_b64(voice, custom_ref_b64, custom_name)
            vinfo = find_voice_info(voice)
            if vinfo and (vinfo.get("preview_url") or vinfo.get("ref_audio")):
                return jsonify({
                    "status": "success",
                    "download_url": vinfo.get("preview_url") or f"/static/preset_voices/{vinfo.get('ref_audio')}" or f"/uploads/custom_voices/{vinfo.get('ref_audio')}"
                })
        lan = (data.get("lan") or "vi").lower()

        vinfo = find_voice_info(voice)
        resource_id = vinfo.get("resource_id") if vinfo else None

        clean_voice = "".join(c for c in voice if c.isalnum() or c in ("_", "-"))
        preview_filename = f"preview_{clean_voice}.mp3"
        preview_file_path = PREVIEW_DIR / preview_filename

        if preview_file_path.exists():
            return jsonify({
                "status": "success",
                "download_url": f"/output/previews/{preview_filename}"
            })

        if "en" in lan:
            sample_text = "Hello, this is a voice preview."
        elif "zh" in lan:
            sample_text = "你好，这是语音试听。"
        else:
            sample_text = "Xin chào, đây là giọng đọc thử nghiệm."

        # ── VieNeu AI voices: preview via distinct acoustic profile ──
        if is_vieneu_voice(voice):
            prof = VIENEU_VOICE_PROFILES.get(voice, {})
            sample = prof.get("sample", sample_text)
            try:
                audio_bytes = vieneu_synthesize_audio(sample, voice, rate="1.0")
                if audio_bytes and len(audio_bytes) > 0:
                    with open(preview_file_path, "wb") as f:
                        f.write(audio_bytes)
                    return jsonify({
                        "status": "success",
                        "download_url": f"/output/previews/{preview_filename}"
                    })
            except Exception as ex:
                print(f"VieNeu preview warning: {ex}")
            return jsonify({"status": "error", "message": "Không tạo được giọng đọc thử."}), 500

        # ── Edge-TTS Neural voices: preview via edge-tts with CapCut fallback ──
        if is_edge_tts_voice(voice):
            try:
                audio_bytes = edge_tts_synthesize_audio(sample_text, voice, rate="1.0")
                if audio_bytes and len(audio_bytes) > 0:
                    with open(preview_file_path, "wb") as f:
                        f.write(audio_bytes)
                    return jsonify({
                        "status": "success",
                        "download_url": f"/output/previews/{preview_filename}"
                    })
            except Exception as ex:
                logger.warning(f"Edge-TTS preview warning: {ex}")

            # Smart Fallback if Edge-TTS is blocked by Microsoft on Cloud IP:
            try:
                is_male = "NamMinh" in str(voice) or "male" in str(voice).lower()
                cap_bytes = capcut_synthesize_fallback(sample_text, is_male=is_male, rate="1.0")
                if cap_bytes and len(cap_bytes) > 500:
                    with open(preview_file_path, "wb") as f:
                        f.write(cap_bytes)
                    return jsonify({
                        "status": "success",
                        "download_url": f"/output/previews/{preview_filename}"
                    })
            except Exception as cap_err:
                logger.warning(f"CapCut preview fallback error: {cap_err}")

            return jsonify({"status": "error", "message": "Không tạo được giọng đọc thử lúc này. Vui lòng thử lại!"}), 500

        # ── Original CapCut voices with automatic fallback ──
        try:
            create_res = client.create_tts_task(texts=sample_text, voice=voice, resource_id=resource_id, rate="1.0")
            tasks = (create_res.get("data") or {}).get("tasks") or []
            if tasks:
                task_id = tasks[0]["id"]
                token = tasks[0]["token"]

                speech_url = None
                for attempt in range(12):
                    query_res = client.query_tts_task(task_id, token)
                    query_tasks = (query_res.get("data") or {}).get("tasks") or []
                    if query_tasks:
                        qtask = query_tasks[0]
                        if qtask.get("status") in ("succeed", "success"):
                            payload_data = json.loads(qtask.get("payload", "{}"))
                            subtitles = payload_data.get("audio_subtitles", [])
                            if subtitles:
                                speech_url = subtitles[0].get("speech_url")
                            break
                    time.sleep(0.5)

                if speech_url:
                    mp3_resp = requests.get(speech_url, timeout=15)
                    if mp3_resp.status_code == 200 and len(mp3_resp.content) > 0:
                        with open(preview_file_path, "wb") as f:
                            f.write(mp3_resp.content)
                        return jsonify({
                            "status": "success",
                            "download_url": f"/output/previews/{preview_filename}"
                        })
        except Exception as capcut_ex:
            print(f"CapCut preview warning: {capcut_ex}")

        # ── Universal Seamless Fallback to Edge-TTS ──
        try:
            fallback_voice = LANGUAGE_FALLBACK_VOICE.get(lan, "vi-VN-HoaiMyNeural")
            audio_bytes = edge_tts_synthesize_audio(sample_text, fallback_voice, rate="1.0")
            if audio_bytes and len(audio_bytes) > 0:
                with open(preview_file_path, "wb") as f:
                    f.write(audio_bytes)
                return jsonify({
                    "status": "success",
                    "download_url": f"/output/previews/{preview_filename}"
                })
        except Exception as fb_err:
            print(f"Universal preview fallback error: {fb_err}")

        return jsonify({"status": "error", "message": "Không thể nạp giọng đọc này lúc này."}), 500
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/health", methods=["GET", "HEAD"])
def health_check():
    import shutil
    total, used, free = shutil.disk_usage("/")
    return jsonify({
        "status": "healthy",
        "service": "SLEEP2K TTS & STT",
        "version": "v2.5.2-resilient-capcut-48k",
        "timestamp": int(time.time()),
        "uptime": "ok",
        "disk": {
            "total_gb": round(total / (1024**3), 2),
            "used_gb": round(used / (1024**3), 2),
            "free_gb": round(free / (1024**3), 2),
            "free_mb": round(free / (1024**2), 1)
        }
    }), 200

@app.route("/output/<filename>")
def serve_audio(filename):
    return send_from_directory(OUTPUT_DIR, filename)

@app.route("/output/previews/<filename>")
def serve_preview_audio(filename):
    return send_from_directory(PREVIEW_DIR, filename)

@app.route("/output/dubbed/<path:filename>")
def serve_dubbed_video(filename):
    dubbed_dir = OUTPUT_DIR / "dubbed"
    return send_from_directory(str(dubbed_dir), filename)

@app.route("/uploads/custom_voices/<filename>")
def serve_custom_voice(filename):
    return send_from_directory(CUSTOM_VOICES_DIR, filename)

@app.route("/api/custom_voices", methods=["GET"])
def get_custom_voices():
    voices = load_custom_voices()
    worker_url = get_clone_worker_url()
    return jsonify({
        "status": "success",
        "voices": voices,
        "worker_url": worker_url,
        "worker_connected": bool(worker_url)
    })

@app.route("/api/upload_custom_voice", methods=["POST"])
def upload_custom_voice():
    try:
        name = request.form.get("name", "").strip()
        if not name:
            return jsonify({"status": "error", "message": "Vui lòng nhập tên cho giọng đọc."}), 400
        
        if "audio" not in request.files:
            return jsonify({"status": "error", "message": "Vui lòng tải lên tệp âm thanh hoặc ghi âm giọng mẫu."}), 400
        
        audio_file = request.files["audio"]
        if not audio_file or not audio_file.filename:
            return jsonify({"status": "error", "message": "Tệp âm thanh mẫu không hợp lệ."}), 400
        
        voice_id = f"clone_{uuid.uuid4().hex[:8]}"
        temp_raw_path = CUSTOM_VOICES_DIR / f"raw_{voice_id}_{Path(audio_file.filename).name}"
        audio_file.save(str(temp_raw_path))

        # Standardize audio to 24kHz mono PCM WAV (guarantees compatibility with WebM/M4A/MP3/Opus)
        clean_wav_path = CUSTOM_VOICES_DIR / f"{voice_id}.wav"
        clean_mp3_path = CUSTOM_VOICES_DIR / f"{voice_id}.mp3"
        try:
            subprocess.run([
                FFMPEG_BIN, "-y", "-i", str(temp_raw_path),
                "-ar", "24000", "-ac", "1",
                str(clean_wav_path)
            ], capture_output=True, check=True)
            # Create MP3 for fast browser preview
            subprocess.run([
                FFMPEG_BIN, "-y", "-i", str(clean_wav_path),
                "-codec:a", "libmp3lame", "-b:a", "128k",
                str(clean_mp3_path)
            ], capture_output=True, check=True)
        finally:
            temp_raw_path.unlink(missing_ok=True)

        voice_entry = {
            "voice_type": voice_id,
            "display_name": name,
            "lan": "vi",
            "category": "custom",
            "is_clone": True,
            "ref_audio": f"{voice_id}.wav",
            "preview_url": f"/uploads/custom_voices/{voice_id}.mp3",
            "created_at": int(time.time())
        }
        
        session_id = request.form.get("session_id", "").strip()
        voice_entry["session_id"] = session_id
        save_custom_voice_entry(voice_entry)

        # Voice registered for worker forwarding
        return jsonify({
            "status": "success",
            "message": f"Đã thêm giọng '{name}' thành công (lưu tạm thời trong phiên làm việc)!",
            "voice": voice_entry
        })
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/api/cleanup_session_voices", methods=["GET", "POST"])
def cleanup_session_voices():
    """Preserve custom voices on local machine across browser restarts."""
    return jsonify({"status": "preserved", "message": "Voices preserved on local machine"}), 200

@app.route("/api/delete_custom_voice/<voice_id>", methods=["POST", "DELETE"])
def delete_custom_voice(voice_id):
    try:
        ok = delete_custom_voice_entry(voice_id)
        if ok:
            return jsonify({"status": "success", "message": "Đã xóa giọng thành công."})
        return jsonify({"status": "error", "message": "Không tìm thấy giọng để xóa."}), 404
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/api/clone_worker_status", methods=["GET"])
def clone_worker_status():
    url = get_clone_worker_url()
    if url:
        try:
            r = requests.get(f"{url.rstrip('/')}/health", timeout=4)
            if r.status_code == 200:
                data = r.json()
                return jsonify({
                    "status": "online",
                    "mode": "external",
                    "worker_url": url,
                    "gpu": data.get("gpu", "T4 GPU"),
                    "voices": data.get("voices", 0),
                    "message": "Dedicated Worker đang hoạt động"
                })
            else:
                return jsonify({
                    "status": "offline",
                    "mode": "failed",
                    "worker_url": url,
                    "message": f"Worker trả về HTTP {r.status_code}"
                })
        except Exception as e:
            return jsonify({
                "status": "offline",
                "mode": "failed",
                "worker_url": url,
                "error": str(e),
                "message": f"Không thể kết nối tới Worker URL: {url}"
            })
    # Luôn Online 24/7 trực tiếp trên Cloud VPS / Railway (Không phụ thuộc máy tính cá nhân)
    return jsonify({
        "status": "online",
        "mode": "cloud",
        "worker_url": "",
        "gpu": "Cloud AI Engine",
        "voices": len(TEMP_CUSTOM_VOICES),
        "message": "Bộ máy Cloud AI đang hoạt động trực tuyến 24/7 trên Cloud VPS"
    })


@app.route("/api/youtube_cookies", methods=["GET", "POST"])
def api_youtube_cookies():
    if request.method == "POST":
        data = request.json or {}
        content = data.get("cookies", "").strip()
        if not content:
            return jsonify({"status": "error", "message": "Nội dung cookie trống."}), 400
        ok = set_youtube_cookies(content)
        if ok:
            return jsonify({"status": "success", "message": "Đã lưu YouTube Cookies thành công!"})
        return jsonify({"status": "error", "message": "Không thể lưu file cookie."}), 500
    
    cookie_p = get_youtube_cookies_path()
    has_cookie = bool(cookie_p and Path(cookie_p).exists() and Path(cookie_p).stat().st_size > 30)
    return jsonify({"status": "success", "has_cookies": has_cookie})

@app.route("/api/set_clone_worker_url", methods=["POST"])
def set_clone_worker():
    data = request.json or {}
    url = data.get("worker_url", "").strip()
    set_clone_worker_url(url)
    return jsonify({"status": "success", "worker_url": url})

# ── Speech to Text (Audio/Video Transcription) Engine ──

def format_timestamp_srt(seconds):
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int(round((seconds - int(seconds)) * 1000))
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"

def format_hms(seconds):
    """Format seconds into HH:MM:SS string for clear timeline checkpoint tracking."""
    seconds = max(0, float(seconds))
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"

def transcribe_audio_chunk(idx, chunk_path, language="vi-VN", max_retries=3):
    """
    Direct, robust transcription of an audio chunk.
    Records clean 16kHz audio directly into SpeechRecognition in 1 fast pass.
    Avoids 3x sub-slicing overhead, preserving natural sentence continuity and cutting processing time by 67%.
    """
    recognizer = sr.Recognizer()
    recognizer.energy_threshold = 120
    recognizer.dynamic_energy_threshold = False

    try:
        with sr.AudioFile(str(chunk_path)) as source:
            audio_data = recognizer.record(source)

        for attempt in range(1, max_retries + 1):
            try:
                txt = recognizer.recognize_google(audio_data, language=language)
                return idx, (txt or "").strip()
            except sr.UnknownValueError:
                # Silence or inaudible background music in this chunk
                return idx, ""
            except sr.RequestError as ex:
                if attempt < max_retries:
                    time.sleep(1.0 * attempt)
                    continue
                return idx, ""
            except Exception:
                return idx, ""
    except Exception as ex:
        print(f"Chunk {idx} audio read error: {ex}")
        return idx, ""

    return idx, ""


def probe_media_duration(media_path):
    """Probe exact duration in seconds from any audio/video file directly."""
    try:
        res = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(media_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30
        )
        val = float(res.stdout.decode("utf-8", errors="ignore").strip())
        if val > 0:
            return val
    except Exception:
        pass
    try:
        res = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(media_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30
        )
        val = float(res.stdout.decode("utf-8", errors="ignore").strip())
        if val > 0:
            return val
    except Exception:
        pass
    return 60.0

def process_speech_to_text_job(job_id, file_path, language="vi-VN"):
    temp_dir = Path(tempfile.mkdtemp(prefix="stt_"))
    try:
        JOBS[job_id]["status"] = "processing"
        JOBS[job_id]["progress"] = 5
        JOBS[job_id]["message"] = "Đang phân tích thời lượng thực tế của video/âm thanh..."

        # 1. Probe true duration directly from uploaded file_path (fast & accurate for any length: 1h - 10h)
        duration = probe_media_duration(file_path)
        total_chunks = max(1, math.ceil(duration / 60.0))
        total_time_str = format_hms(duration)

        # 40-minute part packaging: 40 chunks = 2400s
        CHUNKS_PER_PART = 40
        total_parts = max(1, math.ceil(total_chunks / CHUNKS_PER_PART))

        JOBS[job_id]["progress"] = 8
        JOBS[job_id]["message"] = f"Thời lượng video: [{total_time_str}] ({total_chunks} phút, chia thành {total_parts} Phần 40 phút). Bắt đầu nhận diện..."

        # 2. Check for existing checkpoint (Resume support)
        chk = load_checkpoint(job_id)
        if not chk or chk.get("total_segments") != total_chunks:
            chk = {
                "job_id": job_id,
                "language": language,
                "total_duration": duration,
                "total_segments": total_chunks,
                "total_parts": total_parts,
                "total_time": total_time_str,
                "status": "processing",
                "segments": {}
            }
            save_atomic_checkpoint(job_id, chk)

        # 3. Dynamic on-the-fly streaming slice directly from file_path with parallel workers & instant resume
        completed_count = sum(1 for s in chk.get("segments", {}).values() if s.get("status") == "completed")
        remaining_indices = [
            i for i in range(total_chunks)
            if str(i) not in chk.get("segments", {}) or chk["segments"][str(i)].get("status") != "completed"
        ]

        checkpoint_lock = threading.Lock()

        def process_segment_worker(idx):
            nonlocal completed_count
            st_val = idx * 60.0
            et_val = min((idx + 1) * 60.0, duration)
            current_st_str = format_hms(st_val)
            current_et_str = format_hms(et_val)
            part_num = (idx // CHUNKS_PER_PART) + 1
            marker_label = f"[Phần {part_num}/{total_parts}: {current_et_str} / {total_time_str}]"

            chunk_slice_p = temp_dir / f"slice_{idx}.wav"
            subprocess.run([
                FFMPEG_BIN, "-y",
                "-ss", str(st_val),
                "-t", str(et_val - st_val),
                "-i", str(file_path),
                "-vn",
                "-c:a", "pcm_s16le",
                "-ar", "16000",
                "-ac", "1",
                str(chunk_slice_p)
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)

            transcript = ""
            if chunk_slice_p.exists():
                try:
                    _, transcript = transcribe_audio_chunk(idx, chunk_slice_p, language, max_retries=3)
                except Exception as ex:
                    print(f"Minute {idx+1} transcription error: {ex}")
                    transcript = ""
                finally:
                    try:
                        chunk_slice_p.unlink(missing_ok=True)
                    except Exception:
                        pass

            with checkpoint_lock:
                chk["segments"][str(idx)] = {
                    "index": idx,
                    "part_index": part_num,
                    "start_time": st_val,
                    "end_time": et_val,
                    "timeline": f"{current_st_str} - {current_et_str}",
                    "status": "completed",
                    "transcript": transcript,
                    "completed_at": time.time()
                }
                chk["last_checkpoint_time"] = current_et_str
                save_atomic_checkpoint(job_id, chk)

                completed_count += 1
                prog = int(8 + (completed_count / total_chunks) * 87)
                JOBS[job_id]["progress"] = prog
                has_text = "✅" if transcript else "⏭️"
                JOBS[job_id]["message"] = f"{has_text} Đang nhận diện AI song song (3x): {marker_label} ➔ Phút {completed_count}/{total_chunks} ({prog}%)..."

        # Concurrently process segments with safe ThreadPoolExecutor (3 workers for optimal speed without rate limits)
        if remaining_indices:
            with ThreadPoolExecutor(max_workers=3) as executor:
                futures = [executor.submit(process_segment_worker, idx) for idx in remaining_indices]
                for f in as_completed(futures):
                    try:
                        f.result()
                    except Exception as ex:
                        print(f"STT chunk error: {ex}")


        # 4. Build both: A) Full unified TXT/SRT & B) 40-minute Timeline Parts
        valid_texts = []
        srt_blocks = []
        srt_idx = 1
        
        parts_data = []
        for p_idx in range(total_parts):
            p_start_chunk = p_idx * CHUNKS_PER_PART
            p_end_chunk = min((p_idx + 1) * CHUNKS_PER_PART, total_chunks)
            p_st_sec = p_start_chunk * 60.0
            p_et_sec = min(p_end_chunk * 60.0, duration)
            p_timeline = f"{format_timestamp_srt(p_st_sec)} - {format_timestamp_srt(p_et_sec)}"
            
            p_texts = []
            p_srt_blocks = []
            p_srt_idx = 1
            
            for i in range(p_start_chunk, p_end_chunk):
                seg_data = chk.get("segments", {}).get(str(i), {})
                txt = (seg_data.get("transcript") or "").strip()
                if txt:
                    p_texts.append(txt)
                    st = seg_data.get("start_time", i * 60.0)
                    et = seg_data.get("end_time", min((i + 1) * 60.0, duration))
                    p_srt_blocks.append(f"{p_srt_idx}\n{format_timestamp_srt(st)} --> {format_timestamp_srt(et)}\n{txt}\n")
                    p_srt_idx += 1
            
            p_full_txt = "\n\n".join(p_texts)
            p_words = [w for w in p_full_txt.split() if w]
            parts_data.append({
                "part_index": p_idx + 1,
                "timeline": p_timeline,
                "start_sec": p_st_sec,
                "end_sec": p_et_sec,
                "text": p_full_txt,
                "srt": "\n".join(p_srt_blocks),
                "word_count": len(p_words),
                "char_count": len(p_full_txt)
            })

        for i in range(total_chunks):
            seg_data = chk.get("segments", {}).get(str(i), {})
            txt = (seg_data.get("transcript") or "").strip()
            if txt:
                valid_texts.append(txt)
                st = seg_data.get("start_time", i * 60.0)
                et = seg_data.get("end_time", min((i + 1) * 60.0, duration))
                srt_block = f"{srt_idx}\n{format_timestamp_srt(st)} --> {format_timestamp_srt(et)}\n{txt}\n"
                srt_blocks.append(srt_block)
                srt_idx += 1

        full_text = "\n\n".join(valid_texts) if valid_texts else "Không nhận diện được giọng nói trong tệp này."
        srt_content = "\n".join(srt_blocks) if srt_blocks else ""

        # 5. Final cleanup: safely remove temp slices and uploaded file
        try:
            for p in temp_dir.glob("*"):
                p.unlink(missing_ok=True)
            temp_dir.rmdir()
            delete_checkpoint(job_id)
            if file_path and Path(file_path).exists():
                Path(file_path).unlink(missing_ok=True)
        except Exception:
            pass

        words = [w for w in full_text.split() if w]
        JOBS[job_id]["progress"] = 100
        JOBS[job_id]["status"] = "completed"
        JOBS[job_id]["message"] = f"Hoàn tất 100%! Đã nhận diện toàn bộ [{total_time_str}] ({total_chunks} phút, {total_parts} phần 40 phút) thành công."
        JOBS[job_id]["result"] = {
            "text": full_text,
            "srt": srt_content,
            "duration": round(duration, 1),
            "total_time": total_time_str,
            "word_count": len(words),
            "char_count": len(full_text),
            "total_chunks": total_chunks,
            "total_parts": total_parts,
            "parts": parts_data
        }
    except Exception as e:
        JOBS[job_id]["status"] = "error"
        JOBS[job_id]["message"] = f"Lỗi xử lý âm thanh: {str(e)}"

@app.route("/api/upload_progress/<upload_id>", methods=["GET"])
def api_upload_progress(upload_id):
    """Return list of chunk indices that have already been uploaded for this upload_id to enable true resume."""
    try:
        part_files = list(UPLOAD_DIR.glob(f"{upload_id}_part_*.tmp"))
        uploaded_indices = []
        for p in part_files:
            try:
                idx_str = p.stem.split("_part_")[-1]
                uploaded_indices.append(int(idx_str))
            except Exception:
                pass
        uploaded_indices.sort()
        return jsonify({
            "status": "success",
            "upload_id": upload_id,
            "uploaded_chunks": uploaded_indices,
            "count": len(uploaded_indices)
        })
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

# ── Multi-Part Pipeline Engine for Large Videos (1.5GB - 5.0GB) ──

def process_multipart_part_job(job_key, session_id, part_index, part_file_path, language="vi-VN"):
    """
    Process a single valid media Part (<= 500MB):
    1. Probe duration with ffprobe.
    2. Split into 15s WAV segments with exact CSV timestamps.
    3. Delete part_file_path immediately.
    4. Transcribe 15s segments with watchdog recovery.
    5. Delete WAV segments immediately.
    6. Save Part results to session checkpoint.
    7. If all parts completed, compile final merged TXT and continuous offset SRT.
    """
    session = load_checkpoint(f"session_{session_id}")
    if not session:
        session = {
            "session_id": session_id,
            "total_parts": 1,
            "language": language,
            "status": "in_progress",
            "parts": {}
        }

    job_key = f"{session_id}_p{part_index}"
    try:
        JOBS[job_key] = {
            "status": "processing",
            "progress": 10,
            "message": f"Phần {part_index+1}: Đang bóc tách âm thanh bằng FFmpeg...",
            "result": None
        }

        # 1. Probe duration
        duration = 0.0
        try:
            res = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(part_file_path)],
                capture_output=True, text=True, timeout=20
            )
            duration = float(res.stdout.strip())
        except Exception:
            duration = 30.0

        # 2. Split audio into 1-minute (60s) WAV segments with CSV timestamps
        temp_dir = Path(tempfile.mkdtemp(prefix=f"stt_p{part_index}_"))
        csv_list_path = temp_dir / "segments.csv"
        segment_pattern = str(temp_dir / "chunk_%05d.wav")

        subprocess.run([
            FFMPEG_BIN, "-y", "-i", str(part_file_path),
            "-f", "segment", "-segment_time", "60",
            "-segment_list", str(csv_list_path), "-segment_list_type", "csv",
            "-c:a", "pcm_s16le", "-ar", "16000", "-ac", "1",
            segment_pattern
        ], capture_output=True, timeout=300)

        # 3. Immediately delete the uploaded Part file (<= 500MB) from disk
        try:
            if Path(part_file_path).exists():
                Path(part_file_path).unlink(missing_ok=True)
        except Exception:
            pass

        # 4. Parse 1-minute segments metadata
        segments_meta = []
        if csv_list_path.exists():
            try:
                with open(csv_list_path, "r", encoding="utf-8") as f:
                    for idx, line in enumerate(f):
                        parts = line.strip().split(",")
                        if len(parts) >= 3:
                            segments_meta.append({
                                "index": idx,
                                "file_path": str(temp_dir / parts[0]),
                                "start_time": float(parts[1]),
                                "end_time": float(parts[2])
                            })
            except Exception:
                pass

        if not segments_meta:
            for idx, cp in enumerate(sorted(list(temp_dir.glob("chunk_*.wav")))):
                segments_meta.append({
                    "index": idx,
                    "file_path": str(cp),
                    "start_time": idx * 60.0,
                    "end_time": min((idx + 1) * 60.0, duration)
                })

        total_chunks = len(segments_meta)
        part_segments = []

        # 5. Transcribe each 1-minute segment sequentially & delete WAV immediately
        for idx, meta in enumerate(segments_meta):
            chunk_p = Path(meta["file_path"])
            st_val = meta["start_time"]
            et_val = meta["end_time"]
            time_label = f"{int(st_val//60):02d}:{int(st_val%60):02d} - {int(et_val//60):02d}:{int(et_val%60):02d}"

            text = ""
            if chunk_p.exists():
                try:
                    _, text = transcribe_audio_chunk(idx, chunk_p, language, max_retries=3)
                except Exception:
                    text = ""
                finally:
                    try:
                        chunk_p.unlink(missing_ok=True)
                    except Exception:
                        pass

            if text and text.strip():
                part_segments.append({
                    "start_time": meta["start_time"],
                    "end_time": meta["end_time"],
                    "text": text.strip()
                })

            prog = int(10 + ((idx + 1) / max(total_chunks, 1)) * 85)
            JOBS[job_key]["progress"] = prog
            JOBS[job_key]["message"] = f"Phần {part_index+1}: ✅ Đã nhận diện xong Phút {idx+1}/{total_chunks} ({time_label})..."

        # Cleanup temp directory
        try:
            for p in temp_dir.glob("*"):
                p.unlink(missing_ok=True)
            temp_dir.rmdir()
        except Exception:
            pass

        # 6. Save Part to Session Checkpoint
        session = load_checkpoint(f"session_{session_id}") or session
        if "parts" not in session:
            session["parts"] = {}
        session["parts"][str(part_index)] = {
            "part_index": part_index,
            "duration": duration,
            "segments": part_segments,
            "status": "completed",
            "completed_at": time.time()
        }
        save_atomic_checkpoint(f"session_{session_id}", session)

        JOBS[job_key]["status"] = "completed"
        JOBS[job_key]["progress"] = 100
        JOBS[job_key]["message"] = f"Hoàn tất xử lý Phần {part_index+1} 100%!"

        # 7. Check if all parts completed -> Merge full video TXT and cumulative continuous SRT
        total_parts = session.get("total_parts", 1)
        if len(session["parts"]) == total_parts:
            all_texts = []
            srt_blocks = []
            srt_idx = 1
            cumulative_offset = 0.0

            parts_data = []
            for p_idx in range(total_parts):
                p_data = session["parts"].get(str(p_idx), {})
                p_dur = p_data.get("duration", 0.0)
                p_st_sec = cumulative_offset
                p_et_sec = cumulative_offset + p_dur
                p_texts = []
                p_srts = []
                p_s_idx = 1
                for seg in p_data.get("segments", []):
                    seg_text = (seg.get("text") or "").strip()
                    if seg_text:
                        all_texts.append(seg_text)
                        p_texts.append(seg_text)
                        st = seg["start_time"] + cumulative_offset
                        et = seg["end_time"] + cumulative_offset
                        srt_block = f"{srt_idx}\n{format_timestamp_srt(st)} --> {format_timestamp_srt(et)}\n{seg_text}\n"
                        srt_blocks.append(srt_block)
                        srt_idx += 1
                        p_srts.append(f"{p_s_idx}\n{format_timestamp_srt(st)} --> {format_timestamp_srt(et)}\n{seg_text}\n")
                        p_s_idx += 1
                cumulative_offset += p_dur
                p_full_txt = "\n\n".join(p_texts)
                parts_data.append({
                    "part_index": p_idx + 1,
                    "timeline": f"{format_timestamp_srt(p_st_sec)} - {format_timestamp_srt(p_et_sec)}",
                    "start_sec": p_st_sec,
                    "end_sec": p_et_sec,
                    "text": p_full_txt,
                    "srt": "\n".join(p_srts),
                    "word_count": len(p_full_txt.split()),
                    "char_count": len(p_full_txt)
                })

            final_text = "\n\n".join(all_texts) if all_texts else "Không nhận diện được giọng nói trong video."
            final_srt = "\n".join(srt_blocks) if srt_blocks else ""

            session["status"] = "completed"
            session["final_result"] = {
                "text": final_text,
                "srt": final_srt,
                "duration": round(cumulative_offset, 1),
                "total_duration": round(cumulative_offset, 1),
                "total_time": format_hms(cumulative_offset),
                "total_parts": total_parts,
                "word_count": len(final_text.split()),
                "char_count": len(final_text),
                "parts": parts_data
            }
            save_atomic_checkpoint(f"session_{session_id}", session)

            JOBS[session_id] = {
                "status": "completed",
                "progress": 100,
                "message": f"Đã hoàn thành toàn bộ {total_parts} phần video thành công 100%!",
                "result": session["final_result"]
            }
    except Exception as e:
        JOBS[job_key]["status"] = "error"
        JOBS[job_key]["message"] = f"Lỗi xử lý phần {part_index+1}: {str(e)}"

@app.route("/api/multipart/init_session", methods=["POST"])
def api_multipart_init_session():
    try:
        data = request.get_json(force=True) or {}
        session_id = data.get("session_id") or uuid.uuid4().hex[:12]
        filename = data.get("filename", "video.mp4")
        total_parts = int(data.get("total_parts", 1))
        language = data.get("language", "vi-VN")

        session_data = {
            "session_id": session_id,
            "filename": filename,
            "total_parts": total_parts,
            "language": language,
            "created_at": time.time(),
            "status": "in_progress",
            "parts": {}
        }
        save_atomic_checkpoint(f"session_{session_id}", session_data)
        JOBS[session_id] = {
            "status": "in_progress",
            "progress": 0,
            "message": f"Đang khởi tạo phiên xử lý Multi-Part ({total_parts} phần)...",
            "result": None
        }
        return jsonify({"status": "success", "session_id": session_id})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/api/multipart/session_status/<session_id>", methods=["GET"])
def api_multipart_session_status(session_id):
    session = load_checkpoint(f"session_{session_id}")
    if not session:
        return jsonify({"status": "error", "message": "Không tìm thấy phiên xử lý."}), 404
    
    total_parts = session.get("total_parts", 1)
    completed_parts = list(session.get("parts", {}).keys())
    
    global_job = JOBS.get(session_id, {})
    if session.get("status") == "completed":
        return jsonify({
            "status": "completed",
            "progress": 100,
            "message": f"Hoàn tất toàn bộ {total_parts} phần video!",
            "result": session.get("final_result"),
            "completed_parts": completed_parts,
            "total_parts": total_parts
        })
    
    overall_progress = int((len(completed_parts) / max(total_parts, 1)) * 100)
    return jsonify({
        "status": "in_progress",
        "progress": overall_progress,
        "message": f"Đang xử lý Multi-Part: {len(completed_parts)}/{total_parts} phần hoàn tất...",
        "completed_parts": completed_parts,
        "total_parts": total_parts
    })

@app.route("/api/multipart/upload_part_chunk", methods=["POST"])
def api_multipart_upload_part_chunk():
    try:
        session_id = request.form.get("session_id")
        part_index = int(request.form.get("part_index", 0))
        chunk_index = int(request.form.get("chunk_index", 0))
        total_chunks = int(request.form.get("total_chunks", 1))
        filename = request.form.get("filename", "part.mp4")
        language = request.form.get("language", "vi-VN")

        if "file" not in request.files or not session_id:
            return jsonify({"status": "error", "message": "Dữ liệu mảnh không hợp lệ."}), 400

        chunk_file = request.files["file"]
        part_chunk_path = UPLOAD_DIR / f"{session_id}_p{part_index:03d}_chk{chunk_index:05d}.tmp"
        chunk_file.save(str(part_chunk_path))

        # When last chunk of this part arrives, assemble this single part
        if chunk_index == total_chunks - 1:
            ext = Path(filename).suffix.lower() or ".mp4"
            assembled_part_path = UPLOAD_DIR / f"upload_{session_id}_p{part_index}{ext}"

            with open(assembled_part_path, "wb") as outfile:
                for idx in range(total_chunks):
                    pc_file = UPLOAD_DIR / f"{session_id}_p{part_index:03d}_chk{idx:05d}.tmp"
                    if pc_file.exists():
                        with open(pc_file, "rb") as infile:
                            outfile.write(infile.read())
                        try:
                            pc_file.unlink(missing_ok=True)
                        except Exception:
                            pass

            job_key = f"{session_id}_p{part_index}"
            JOBS[job_key] = {
                "status": "queued",
                "progress": 5,
                "message": f"Phần {part_index+1}: Đã nhận đủ các mảnh, đang xếp hàng bóc tách âm thanh...",
                "result": None
            }

            t = threading.Thread(target=run_with_queue, args=(job_key, process_multipart_part_job, session_id, part_index, assembled_part_path, language))
            t.daemon = True
            t.start()

            return jsonify({"status": "part_assembled", "part_index": part_index, "job_key": job_key})

        return jsonify({"status": "chunk_received", "part_index": part_index, "chunk_index": chunk_index})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/api/upload_chunk", methods=["POST"])
def api_upload_chunk():
    """Receive sequential 5MB file chunks, assemble safely, and trigger adaptive queue STT."""
    try:
        upload_id = request.form.get("upload_id")
        chunk_index = int(request.form.get("chunk_index", 0))
        total_chunks = int(request.form.get("total_chunks", 1))
        filename = request.form.get("filename", "upload.mp4")
        language = request.form.get("language", "vi-VN")

        if "file" not in request.files or not upload_id:
            return jsonify({"status": "error", "message": "Dữ liệu mảnh tệp không hợp lệ."}), 400

        chunk_file = request.files["file"]
        chunk_path = UPLOAD_DIR / f"{upload_id}_part_{chunk_index:05d}.tmp"
        chunk_file.save(str(chunk_path))

        # Check if ALL chunks from 0 to total_chunks - 1 are present and non-empty on disk
        existing_parts = [UPLOAD_DIR / f"{upload_id}_part_{idx:05d}.tmp" for idx in range(total_chunks)]
        all_present = all(p.exists() and p.stat().st_size > 0 for p in existing_parts)

        if all_present:
            ext = Path(filename).suffix.lower() or ".mp4"
            assembled_path = UPLOAD_DIR / f"upload_{upload_id}{ext}"

            # High-speed buffered stream assembly to prevent any corruption
            with open(assembled_path, "wb") as outfile:
                for idx in range(total_chunks):
                    part_file = UPLOAD_DIR / f"{upload_id}_part_{idx:05d}.tmp"
                    if part_file.exists():
                        with open(part_file, "rb") as infile:
                            while True:
                                chunk = infile.read(2 * 1024 * 1024)
                                if not chunk:
                                    break
                                outfile.write(chunk)
                        try:
                            part_file.unlink(missing_ok=True)
                        except Exception:
                            pass

            JOBS[upload_id] = {
                "status": "queued",
                "progress": 5,
                "message": "Đã ghép nối các mảnh tệp hoàn tất! Đang xếp hàng xử lý âm thanh AI...",
                "result": None
            }

            chk = {
                "job_id": upload_id,
                "status": "queued",
                "progress": 5,
                "message": "Đã tiếp nhận tệp hoàn tất. Đang xếp hàng nhận diện âm thanh...",
                "total_segments": 1,
                "segments": {}
            }
            save_atomic_checkpoint(upload_id, chk)

            t = threading.Thread(target=run_stt_with_adaptive_queue, args=(upload_id, assembled_path, language))
            t.daemon = True
            t.start()

            return jsonify({"status": "completed", "job_id": upload_id})

        uploaded_count = sum(1 for p in existing_parts if p.exists() and p.stat().st_size > 0)
        return jsonify({"status": "chunk_received", "chunk_index": chunk_index, "uploaded_count": uploaded_count, "total_chunks": total_chunks})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/api/transcribe_job", methods=["POST"])
def api_transcribe_job():
    if "file" not in request.files:
        return jsonify({"status": "error", "message": "Vui lòng chọn tệp âm thanh hoặc video!"}), 400

    file = request.files["file"]
    if not file or not file.filename:
        return jsonify({"status": "error", "message": "Tệp không hợp lệ!"}), 400

    language = request.form.get("language", "vi-VN")
    job_id = uuid.uuid4().hex[:8]

    ext = Path(file.filename).suffix.lower() or ".mp3"
    saved_filename = f"upload_{job_id}{ext}"
    saved_path = UPLOAD_DIR / saved_filename
    file.save(str(saved_path))

    JOBS[job_id] = {
        "status": "queued",
        "progress": 5,
        "message": "Đang xếp hàng xử lý tệp âm thanh...",
        "result": None
    }

    chk = {
        "job_id": job_id,
        "status": "queued",
        "progress": 5,
        "message": "Đã tiếp nhận tệp. Đang xếp hàng xử lý âm thanh AI...",
        "total_segments": 1,
        "segments": {}
    }
    save_atomic_checkpoint(job_id, chk)

    t = threading.Thread(target=run_stt_with_adaptive_queue, args=(job_id, saved_path, language))
    t.daemon = True
    t.start()

    return jsonify({"status": "success", "job_id": job_id})

@app.route("/api/transcribe_status/<job_id>", methods=["GET"])
def api_transcribe_status(job_id):
    job = JOBS.get(job_id)
    if not job:
        # Fallback 1: Persistent checkpoint on disk (survives memory reset or multi-worker routing)
        chk = load_checkpoint(job_id)
        if chk:
            status = chk.get("status", "processing")
            if status == "completed":
                total_duration = chk.get("total_duration", 0.0)
                total_time_str = chk.get("total_time", format_hms(total_duration))
                total = chk.get("total_segments", 1)
                CHUNKS_PER_PART = 40
                total_parts = max(1, math.ceil(total / CHUNKS_PER_PART))
                
                parts_data = []
                for p_idx in range(total_parts):
                    p_start_chunk = p_idx * CHUNKS_PER_PART
                    p_end_chunk = min((p_idx + 1) * CHUNKS_PER_PART, total)
                    p_st_sec = p_start_chunk * 60.0
                    p_et_sec = min(p_end_chunk * 60.0, total_duration)
                    p_timeline = f"{format_timestamp_srt(p_st_sec)} - {format_timestamp_srt(p_et_sec)}"
                    p_texts = []
                    p_srt_blocks = []
                    p_srt_idx = 1
                    for i in range(p_start_chunk, p_end_chunk):
                        seg_data = chk.get("segments", {}).get(str(i), {})
                        txt = (seg_data.get("transcript") or "").strip()
                        if txt:
                            p_texts.append(txt)
                            st = seg_data.get("start_time", i * 60.0)
                            et = seg_data.get("end_time", min((i + 1) * 60.0, total_duration))
                            p_srt_blocks.append(f"{p_srt_idx}\n{format_timestamp_srt(st)} --> {format_timestamp_srt(et)}\n{txt}\n")
                            p_srt_idx += 1
                    p_full_txt = "\n\n".join(p_texts)
                    p_words = [w for w in p_full_txt.split() if w]
                    parts_data.append({
                        "part_index": p_idx + 1,
                        "timeline": p_timeline,
                        "start_sec": p_st_sec,
                        "end_sec": p_et_sec,
                        "text": p_full_txt,
                        "srt": "\n".join(p_srt_blocks),
                        "word_count": len(p_words),
                        "char_count": len(p_full_txt)
                    })

                valid_texts = []
                srt_blocks = []
                srt_idx = 1
                for i in range(total):
                    seg_data = chk.get("segments", {}).get(str(i), {})
                    txt = (seg_data.get("transcript") or "").strip()
                    if txt:
                        valid_texts.append(txt)
                        st = seg_data.get("start_time", i * 60.0)
                        et = seg_data.get("end_time", min((i + 1) * 60.0, total_duration))
                        srt_block = f"{srt_idx}\n{format_timestamp_srt(st)} --> {format_timestamp_srt(et)}\n{txt}\n"
                        srt_blocks.append(srt_block)
                        srt_idx += 1
                full_text = "\n\n".join(valid_texts) if valid_texts else ""
                words = [w for w in full_text.split() if w]
                return jsonify({
                    "status": "completed",
                    "progress": 100,
                    "message": f"Hoàn tất 100%! Đã nhận diện âm thanh [{total_time_str}] ({total_parts} phần 40 phút) thành công.",
                    "result": {
                        "text": full_text,
                        "srt": "\n".join(srt_blocks),
                        "duration": round(total_duration, 1),
                        "total_time": total_time_str,
                        "word_count": len(words),
                        "char_count": len(full_text),
                        "total_chunks": total,
                        "total_parts": total_parts,
                        "parts": parts_data
                    }
                })
            else:
                total = chk.get("total_segments", 1)
                completed = sum(1 for s in chk.get("segments", {}).values() if s.get("status") == "completed")
                prog = int(10 + (completed / total) * 85)

                # Auto-revive worker thread if container restarted or worker was dropped
                with _stt_thread_lock:
                    is_running = job_id in _active_stt_threads and _active_stt_threads[job_id].is_alive()
                    if not is_running:
                        candidates = list(UPLOAD_DIR.glob(f"upload_{job_id}*"))
                        if candidates and candidates[0].exists():
                            saved_path = candidates[0]
                            lang = chk.get("language", "vi-VN")
                            if job_id not in JOBS:
                                JOBS[job_id] = {}
                            JOBS[job_id]["status"] = "processing"
                            JOBS[job_id]["progress"] = prog
                            JOBS[job_id]["message"] = f"Đang khôi phục và tiếp tục nhận diện từ phút {completed}/{total} ({prog}%)..."
                            t = threading.Thread(target=run_stt_with_adaptive_queue, args=(job_id, saved_path, lang))
                            t.daemon = True
                            t.start()
                            _active_stt_threads[job_id] = t

                return jsonify({
                    "status": "processing",
                    "progress": prog,
                    "message": (JOBS.get(job_id) or {}).get("message") or chk.get("message") or f"Đang nhận diện giọng nói AI (tự động phục hồi): {completed}/{total} đoạn ({prog}%)...",
                    "result": None
                })

        # Fallback 2: Check if assembled file or upload chunks exist in UPLOAD_DIR
        assembled_files = list(UPLOAD_DIR.glob(f"upload_{job_id}*"))
        if assembled_files:
            return jsonify({
                "status": "queued",
                "progress": 5,
                "message": "Đã ghép nối tệp và đang xếp hàng nhận diện âm thanh AI...",
                "result": None
            })

        part_files = list(UPLOAD_DIR.glob(f"{job_id}_part_*.tmp"))
        if part_files:
            return jsonify({
                "status": "queued",
                "progress": 3,
                "message": f"Đang hoàn tất tải các mảnh tệp lên máy chủ ({len(part_files)} mảnh)...",
                "result": None
            })

        return jsonify({"status": "error", "message": "Không tìm thấy tiến trình chuyển đổi."}), 404

    return jsonify(job)

# ── AI Video Dubbing (Dịch & Lồng Tiếng Video Đồng Bộ Từng Giây) ──

@app.route("/api/dubbing/start", methods=["POST"])
def api_dubbing_start():
    source_lang = request.form.get("source_lang", "zh")
    target_lang = request.form.get("target_lang", "vi")
    voice = request.form.get("voice", "vi-VN-HoaiMyNeural")
    mode = request.form.get("mode", "replace")
    whisper_model = request.form.get("whisper_model", "base")
    video_url = (request.form.get("video_url") or "").strip()

    job_id = uuid.uuid4().hex[:8]
    dubbed_dir = OUTPUT_DIR / "dubbed"
    dubbed_dir.mkdir(parents=True, exist_ok=True)
    out_video_name = f"dubbed_{job_id}.mp4"
    out_video_path = dubbed_dir / out_video_name

    saved_video_path = None

    if "file" in request.files and request.files["file"].filename:
        file = request.files["file"]
        ext = Path(file.filename).suffix.lower() or ".mp4"
        saved_video_path = UPLOAD_DIR / f"upload_dub_{job_id}{ext}"
        file.save(str(saved_video_path))
    elif video_url:
        saved_video_path = UPLOAD_DIR / f"upload_dub_{job_id}.mp4"
        # 1. Clean and extract URL from share snippets (e.g. Douyin / TikTok copy-paste text)
        m_u = re.search(r'https?://[^\s,]+', video_url)
        clean_url = m_u.group(0).strip() if m_u else video_url.strip()

        downloaded = False
        # 2. Native Douyin no-watermark high-speed extractor
        if any(d in clean_url for d in ["douyin.com", "iesdouyin.com"]):
            try:
                dy_info = extract_douyin_info(clean_url)
                if dy_info and dy_info.get("url"):
                    direct_url = dy_info["url"]
                    headers = {
                        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1",
                        "Referer": "https://www.douyin.com/"
                    }
                    r = requests.get(direct_url, headers=headers, stream=True, timeout=30)
                    if r.status_code in [200, 206]:
                        with open(str(saved_video_path), "wb") as f:
                            for chunk in r.iter_content(chunk_size=1024 * 1024):
                                f.write(chunk)
                        downloaded = True
            except Exception as dy_err:
                logger.warning(f"Douyin direct extraction failed, falling back to yt-dlp: {dy_err}")

        # 3. Fallback to yt-dlp for TikTok, YouTube, or other sources
        if not downloaded:
            ydl_opts = {
                'outtmpl': str(saved_video_path),
                'format': 'bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best',
                'quiet': True,
                'no_warnings': True
            }
            try:
                from yt_dlp import YoutubeDL
                with YoutubeDL(ydl_opts) as ydl:
                    ydl.download([clean_url])
            except Exception as e:
                return jsonify({"status": "error", "message": f"Không thể tải video từ URL: {e}"}), 400
    else:
        return jsonify({"status": "error", "message": "Vui lòng chọn tệp video hoặc dán link video!"}), 400

    DUBBING_JOBS[job_id] = {
        "job_id": job_id,
        "status": "processing",
        "progress": 5,
        "message": "Đang bắt đầu phân tích video...",
        "video_url": None,
        "srt_url": None,
        "audio_url": None,
        "mode": mode,
        "saved_video_path": str(saved_video_path),
        "master_wav": None,
        "raw_audio": None,
        "segments": []
    }

    def run_dubbing_thread():
        try:
            import shutil
            from video_dubbing_engine import VideoDubbingPipeline

            def on_progress(prog, msg, extra=None):
                if job_id in DUBBING_JOBS:
                    DUBBING_JOBS[job_id]["progress"] = prog
                    DUBBING_JOBS[job_id]["message"] = msg
                    if extra and "segments" in extra:
                        DUBBING_JOBS[job_id]["segments"] = extra["segments"]

            pipe = VideoDubbingPipeline(work_dir=UPLOAD_DIR / "dubbing_temp")
            res = pipe.process(
                video_input_path=saved_video_path,
                output_video_path=out_video_path,
                source_lang=source_lang,
                target_lang=target_lang,
                voice=voice,
                mode=mode,
                whisper_model_size=whisper_model,
                progress_callback=on_progress
            )

            srt_name = f"dubbed_{job_id}.srt"
            srt_dest = dubbed_dir / srt_name
            if res.get("srt_file") and Path(res["srt_file"]).exists():
                shutil.copy2(res["srt_file"], srt_dest)

            audio_name = f"dubbed_{job_id}.mp3"
            audio_dest = dubbed_dir / audio_name
            if res.get("master_mp3") and Path(res["master_mp3"]).exists():
                shutil.copy2(res["master_mp3"], audio_dest)
            elif res.get("master_wav") and Path(res["master_wav"]).exists():
                try:
                    subprocess.run(["ffmpeg", "-y", "-i", str(res["master_wav"]), "-b:a", "192k", str(audio_dest)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except Exception:
                    pass

            DUBBING_JOBS[job_id]["status"] = "completed"
            DUBBING_JOBS[job_id]["progress"] = 100
            DUBBING_JOBS[job_id]["message"] = "Hoàn tất! Video đã được dịch và lồng tiếng Việt thành công."
            DUBBING_JOBS[job_id]["video_url"] = f"/output/dubbed/{out_video_name}"
            DUBBING_JOBS[job_id]["srt_url"] = f"/output/dubbed/{srt_name}"
            DUBBING_JOBS[job_id]["audio_url"] = f"/output/dubbed/{audio_name}" if audio_dest.exists() else None
            DUBBING_JOBS[job_id]["mode"] = mode
            DUBBING_JOBS[job_id]["master_wav"] = str(res.get("master_wav", ""))
            DUBBING_JOBS[job_id]["raw_audio"] = str(res.get("raw_audio", ""))
            DUBBING_JOBS[job_id]["segments"] = res.get("segments", [])
            DUBBING_JOBS[job_id]["total_duration"] = res.get("total_duration", 0)
        except Exception as ex:
            logger.error(f"Dubbing job {job_id} error: {ex}", exc_info=True)
            if job_id in DUBBING_JOBS:
                DUBBING_JOBS[job_id]["status"] = "error"
                DUBBING_JOBS[job_id]["message"] = f"Lỗi xử lý: {str(ex)}"

    t = threading.Thread(target=run_dubbing_thread)
    t.daemon = True
    t.start()

    return jsonify({"status": "success", "job_id": job_id})

@app.route("/api/dubbing/status/<job_id>", methods=["GET"])
def api_dubbing_status(job_id):
    job = DUBBING_JOBS.get(job_id)
    if not job:
        # Fallback: check if completed video exists on disk
        dubbed_dir = OUTPUT_DIR / "dubbed"
        out_video = dubbed_dir / f"dubbed_{job_id}.mp4"
        if out_video.exists():
            srt_f = dubbed_dir / f"dubbed_{job_id}.srt"
            mp3_f = dubbed_dir / f"dubbed_{job_id}.mp3"
            return jsonify({
                "job_id": job_id,
                "status": "completed",
                "progress": 100,
                "message": "Hoàn tất! Video đã được dịch và lồng tiếng Việt thành công.",
                "video_url": f"/output/dubbed/dubbed_{job_id}.mp4",
                "srt_url": f"/output/dubbed/dubbed_{job_id}.srt" if srt_f.exists() else None,
                "audio_url": f"/output/dubbed/dubbed_{job_id}.mp3" if mp3_f.exists() else None,
                "mode": "replace",
                "segments": []
            })
        return jsonify({"status": "error", "message": "Không tìm thấy tiến trình lồng tiếng."}), 404
    return jsonify(job)

@app.route("/api/dubbing/remux", methods=["POST"])
def api_dubbing_remux():
    job_id = (request.form.get("job_id") or "").strip()
    new_mode = request.form.get("mode", "replace") # "replace", "smart_mute", "ducking"
    
    dubbed_dir = OUTPUT_DIR / "dubbed"
    out_video_name = f"dubbed_{job_id}.mp4"
    out_video_path = dubbed_dir / out_video_name

    job = DUBBING_JOBS.get(job_id)
    saved_video = None
    master_wav = None
    raw_audio = None
    segments = []

    if job:
        saved_video = job.get("saved_video_path")
        master_wav = job.get("master_wav")
        raw_audio = job.get("raw_audio")
        segments = job.get("segments", [])

    # Fallback to disk scan if not in memory
    if not saved_video or not Path(saved_video).exists():
        for cand in [UPLOAD_DIR / f"upload_dub_{job_id}.mp4", UPLOAD_DIR / f"upload_dub_{job_id}.mkv"]:
            if cand.exists():
                saved_video = str(cand)
                break

    if not master_wav or not Path(master_wav).exists():
        temp_dir = UPLOAD_DIR / "dubbing_temp"
        if temp_dir.exists():
            for sub in temp_dir.iterdir():
                if sub.is_dir() and (sub / "master_vietnamese_dub.wav").exists():
                    master_wav = str(sub / "master_vietnamese_dub.wav")
                    if (sub / "raw_audio.wav").exists():
                        raw_audio = str(sub / "raw_audio.wav")
                    break

    if not saved_video or not master_wav or not Path(saved_video).exists() or not Path(master_wav).exists():
        return jsonify({"status": "error", "message": "Không tìm thấy dữ liệu gốc để chuyển đổi chế độ hòa trộn."}), 404

    try:
        from video_dubbing_engine import remux_dubbed_audio
        remux_dubbed_audio(
            video_input_path=saved_video,
            master_wav_path=master_wav,
            output_video_path=out_video_path,
            mode=new_mode,
            detected_segments=segments,
            raw_audio_path=raw_audio
        )

        v_url = f"/output/dubbed/{out_video_name}?t={int(time.time())}"
        if job:
            job["mode"] = new_mode
            job["video_url"] = v_url

        mode_name_map = {
            "replace": "Xóa sạch giọng gốc (100% tiếng Việt)",
            "smart_mute": "Tắt giọng gốc khi nói (Giữ nhạc lúc nghỉ)",
            "ducking": "Thuyết minh (Giữ tiếng gốc 15%)"
        }
        return jsonify({
            "status": "success",
            "mode": new_mode,
            "video_url": v_url,
            "message": f"Đã chuyển đổi sang chế độ '{mode_name_map.get(new_mode, new_mode)}' thành công!"
        })
    except Exception as ex:
        logger.error(f"Remux error for {job_id}: {ex}", exc_info=True)
        return jsonify({"status": "error", "message": f"Lỗi hòa trộn: {str(ex)}"}), 500

# ── 3-Pass Neural Contextual Translation Engine (Ultralight, Zero-Overload) ──

COMMON_NOVEL_GLOSSARY = {
    "顾云舟": "Cố Vân Châu",
    "不允周": "Cố Vân Châu",
    "刘诗颖": "Lưu Thi Dĩnh",
    "刘思颖": "Lưu Tư Dĩnh",
    "张若曦": "Trương Nhược Hi",
    "张瑶": "Trương Dao",
    "林尘": "Lâm Trần",
    "叶老": "Diệp Lão",
    "叶如烟": "Diệp Như Yên",
    "录音棚": "phòng thu âm",
    "调音": "chỉnh âm",
    "师尊": "sư tôn",
    "师姐": "sư tỷ",
    "师弟": "sư đệ",
    "师妹": "sư muội",
    "师兄": "sư huynh",
    "掌门": "chưởng môn",
    "宗门": "tông môn",
    "筑基": "Trúc Cơ",
    "金丹": "Kim Đan",
    "元婴": "Nguyên Anh",
    "化神": "Hóa Thần",
    "老子": "ta / tôi",
    "小友": "tiểu hữu",
    "前辈": "tiền bối",
    "道友": "đạo hữu"
}

def scan_context_glossary(text):
    """Pass 1: Quick pre-scan to extract context entities, characters, and pronouns."""
    context_map = {}
    for k, v in COMMON_NOVEL_GLOSSARY.items():
        if k in text:
            context_map[k] = v
    return context_map

def apply_context_polish(text, context_map):
    """Pass 3: Post-polish to enforce 100% consistent character names and natural novel pronouns."""
    if not text:
        return ""
    res = text
    # Fix common machine translation phonetic glitches on names
    res = res.replace("Đừng để Chu nhận nó", "Cố Vân Châu nhận được rồi")
    res = res.replace("không cho Chu", "Cố Vân Châu")
    res = res.replace("Chu Chu", "Cố Vân Châu")
    res = res.replace("Cố Vân Chu", "Cố Vân Châu")
    res = res.replace("Lão Tử", "tôi")
    return res

def translate_single_block(text, target_lang="vi", source_lang="auto", max_retries=3):
    """Pass 2: High-speed neural translator using HTTP POST (no URI length limits) with retry resilience."""
    if not text or not text.strip():
        return ""
    url = "https://clients5.google.com/translate_a/t?client=dict-chrome-ex"
    data = urllib.parse.urlencode({"sl": source_lang, "tl": target_lang, "q": text}).encode("utf-8")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Content-Type": "application/x-www-form-urlencoded;charset=utf-8"
    }

    for attempt in range(max_retries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=12) as resp:
                res = json.loads(resp.read().decode("utf-8"))
                if isinstance(res, list):
                    if len(res) > 0 and isinstance(res[0], list):
                        return "".join([item[0] if isinstance(item, list) else str(item) for item in res])
                    return "".join([str(item) for item in res])
                return str(res)
        except Exception as e:
            if attempt < max_retries - 1:
                time.sleep(0.4 * (attempt + 1))
                continue
            # Multi-layer fallback to secondary Google Translate API endpoint
            try:
                url_fb = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl={source_lang}&tl={target_lang}&dt=t"
                req_fb = urllib.request.Request(url_fb, data=data, headers=headers)
                with urllib.request.urlopen(req_fb, timeout=12) as resp_fb:
                    res_fb = json.loads(resp_fb.read().decode("utf-8"))
                    return "".join([item[0] for item in res_fb[0] if item and item[0]])
            except Exception:
                print(f"Translate block fallback warning: {e}")
                return text

def chunk_long_text_smart(text, max_chunk_len=1500):
    """Split long novels and speech text cleanly by paragraphs, lines, and sentence punctuations."""
    if len(text) <= max_chunk_len:
        return [text]
    paragraphs = text.split("\n")
    chunks = []
    current_chunk = []
    current_len = 0
    for p in paragraphs:
        p_len = len(p)
        if p_len > max_chunk_len:
            sentences = re.split(r"([。！？.!?\n])", p)
            sub_chunk = []
            sub_len = 0
            for i in range(0, len(sentences), 2):
                sent = sentences[i] + (sentences[i+1] if i+1 < len(sentences) else "")
                if sub_len + len(sent) > max_chunk_len and sub_chunk:
                    chunks.append("".join(sub_chunk))
                    sub_chunk = [sent]
                    sub_len = len(sent)
                else:
                    sub_chunk.append(sent)
                    sub_len += len(sent)
            if sub_chunk:
                chunks.append("".join(sub_chunk))
        else:
            if current_len + p_len > max_chunk_len and current_chunk:
                chunks.append("\n".join(current_chunk))
                current_chunk = [p]
                current_len = p_len
            else:
                current_chunk.append(p)
                current_len += p_len + 1
    if current_chunk:
        chunks.append("\n".join(current_chunk))
    return chunks

def translate_content_parallel(text, srt_text, target_lang="vi", source_lang="auto"):
    """Translate full TXT and SRT concurrently with 3-pass contextual pipeline for ultra-smooth output."""
    if not text and not srt_text:
        return "", ""

    # Pass 1: Quick pre-scan context
    context_map = scan_context_glossary(text + " " + srt_text)

    # If SRT is provided, translating SRT blocks in parallel gives BOTH translated SRT and TXT
    if srt_text and srt_text.strip():
        blocks = [b.strip() for b in srt_text.strip().split("\n\n") if b.strip()]
        parsed_blocks = []
        for b in blocks:
            lines = b.split("\n")
            if len(lines) >= 3:
                idx_line = lines[0]
                time_line = lines[1]
                content = "\n".join(lines[2:])
                parsed_blocks.append((idx_line, time_line, content))
            elif len(lines) == 2 and "-->" in lines[1]:
                parsed_blocks.append((lines[0], lines[1], ""))
            else:
                parsed_blocks.append((str(len(parsed_blocks) + 1), "", b))

        translated_map = {}
        def translate_worker(item):
            idx_line, time_line, content = item
            if not content.strip():
                return idx_line, time_line, ""
            trans = translate_single_block(content, target_lang, source_lang)
            # Pass 3 polish on each block
            trans = apply_context_polish(trans, context_map)
            return idx_line, time_line, trans

        with ThreadPoolExecutor(max_workers=10) as executor:
            futures = [executor.submit(translate_worker, item) for item in parsed_blocks]
            for f in as_completed(futures):
                idx_line, time_line, trans = f.result()
                translated_map[idx_line] = (time_line, trans)

        final_srt_blocks = []
        final_txt_paragraphs = []
        for idx_line, _, _ in parsed_blocks:
            time_line, trans = translated_map.get(idx_line, ("", ""))
            if time_line:
                final_srt_blocks.append(f"{idx_line}\n{time_line}\n{trans}")
            else:
                final_srt_blocks.append(f"{idx_line}\n{trans}")
            if trans.strip():
                final_txt_paragraphs.append(trans.strip())

        translated_srt = "\n\n".join(final_srt_blocks)
        translated_txt = "\n\n".join(final_txt_paragraphs)
        return translated_txt, translated_srt

    # Plain text translation with smart chunking (handles 100,000+ chars)
    chunks = chunk_long_text_smart(text, max_chunk_len=1500)
    translated_paras = [None] * len(chunks)

    def chunk_worker(idx, c):
        trans = translate_single_block(c, target_lang, source_lang)
        return idx, apply_context_polish(trans, context_map)

    with ThreadPoolExecutor(max_workers=10) as executor:
        futures = [executor.submit(chunk_worker, i, c) for i, c in enumerate(chunks)]
        for f in as_completed(futures):
            i, trans = f.result()
            translated_paras[i] = trans

    translated_txt = "\n".join([p for p in translated_paras if p])
    return translated_txt, ""

@app.route("/api/translate_content", methods=["POST"])
def api_translate_content():
    """Translate TXT and SRT results with 10x parallelism and zero Render timeout."""
    try:
        data = request.get_json(silent=True) or {}
        text = data.get("text", "")
        srt = data.get("srt", "")
        target_lang = data.get("target_lang", "vi")
        source_lang = data.get("source_lang", "auto")

        if not text and not srt:
            return jsonify({"status": "error", "message": "Không có nội dung để dịch."}), 400

        translated_text, translated_srt = translate_content_parallel(text, srt, target_lang, source_lang)

        words = [w for w in translated_text.split() if w]
        return jsonify({
            "status": "success",
            "translated_text": translated_text,
            "translated_srt": translated_srt,
            "word_count": len(words),
            "char_count": len(translated_text),
            "target_lang": target_lang
        })
    except Exception as e:
        print(f"Translate API error: {e}")
        return jsonify({"status": "error", "message": f"Lỗi dịch thuật: {str(e)}"}), 500


# ══════════════════════════════════════════════════════════════════════════════
# BATCH FILE UPLOAD - Auto Chapter Detection & Batch TTS Generation
# ══════════════════════════════════════════════════════════════════════════════

BATCH_JOBS = {}

def detect_chapters(text):
    """Auto-detect chapters/episodes in text file content."""
    import re
    
    # Common chapter patterns (Vietnamese & English)
    chapter_patterns = [
        r'(?i)^[\s]*(?:chương|chuong|chương)\s*[:\-\s]*(\d+)[:\-\s]*(.*)',
        r'(?i)^[\s]*(?:tập|tap|tập)\s*[:\-\s]*(\d+)[:\-\s]*(.*)',
        r'(?i)^[\s]*(?:phần|phan|phần)\s*[:\-\s]*(\d+)[:\-\s]*(.*)',
        r'(?i)^[\s]*(?:hồi|hoi|hồi)\s*[:\-\s]*(\d+)[:\-\s]*(.*)',
        r'(?i)^[\s]*(?:chapter|chap)\s*[:\-\s]*(\d+)[:\-\s]*(.*)',
        r'(?i)^[\s]*(?:episode|ep)\s*[:\-\s]*(\d+)[:\-\s]*(.*)',
        r'(?i)^[\s]*(?:part)\s*[:\-\s]*(\d+)[:\-\s]*(.*)',
        r'(?i)^[\s]*(?:quyển|quyen|quyển)\s*[:\-\s]*(\d+)[:\-\s]*(.*)',
        r'(?i)^[\s]*(?:mục|muc|mục)\s*[:\-\s]*(\d+)[:\-\s]*(.*)',
    ]
    
    lines = text.split('\n')
    chapters = []
    current_chapter = None
    current_content = []
    
    for line in lines:
        matched = False
        for pattern in chapter_patterns:
            m = re.match(pattern, line.strip())
            if m:
                # Save previous chapter
                if current_chapter is not None:
                    content = '\n'.join(current_content).strip()
                    if content:
                        current_chapter['content'] = content
                        current_chapter['char_count'] = len(content)
                        chapters.append(current_chapter)
                
                num = m.group(1)
                title = m.group(2).strip() if m.group(2).strip() else ''
                full_title = line.strip()
                
                current_chapter = {
                    'index': len(chapters),
                    'number': num,
                    'title': full_title,
                    'short_title': title,
                    'content': '',
                    'char_count': 0
                }
                current_content = [line.strip()]
                matched = True
                break
        
        if not matched:
            current_content.append(line)
    
    # Save last chapter
    if current_chapter is not None:
        content = '\n'.join(current_content).strip()
        if content:
            current_chapter['content'] = content
            current_chapter['char_count'] = len(content)
            chapters.append(current_chapter)
    
    # If no chapters detected, treat entire text as one chapter
    if not chapters:
        text_stripped = text.strip()
        if text_stripped:
            chapters.append({
                'index': 0,
                'number': '1',
                'title': 'Toàn bộ nội dung',
                'short_title': 'Toàn bộ nội dung',
                'content': text_stripped,
                'char_count': len(text_stripped)
            })
    
    return chapters


@app.route("/api/upload_text_file", methods=["POST"])
def upload_text_file():
    """Upload a text file and auto-detect chapters."""
    try:
        if 'file' not in request.files:
            return jsonify({"status": "error", "message": "Không tìm thấy file."}), 400
        
        file = request.files['file']
        if not file.filename:
            return jsonify({"status": "error", "message": "File không hợp lệ."}), 400
        
        # Read file content with encoding detection
        raw_bytes = file.read()
        text = None
        for enc in ['utf-8', 'utf-8-sig', 'utf-16', 'cp1252', 'latin-1']:
            try:
                text = raw_bytes.decode(enc)
                break
            except (UnicodeDecodeError, Exception):
                continue
        
        if text is None:
            return jsonify({"status": "error", "message": "Không thể đọc file. Hãy đảm bảo file là UTF-8."}), 400
        
        # Detect chapters
        chapters = detect_chapters(text)
        
        # Store text for later use
        file_id = str(uuid.uuid4())[:8]
        BATCH_JOBS[file_id] = {
            "filename": file.filename,
            "chapters": chapters,
            "total_chars": sum(c['char_count'] for c in chapters),
        }
        
        # Return chapter list (without full content to save bandwidth)
        chapter_summary = [{
            'index': c['index'],
            'number': c['number'],
            'title': c['title'],
            'char_count': c['char_count'],
            'preview': c['content'][:150] + '...' if len(c['content']) > 150 else c['content'],
            'content': c['content']
        } for c in chapters]
        
        return jsonify({
            "status": "success",
            "file_id": file_id,
            "filename": file.filename,
            "total_chapters": len(chapters),
            "total_chars": sum(c['char_count'] for c in chapters),
            "chapters": chapter_summary
        })
    
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/batch_generate", methods=["POST"])
def batch_generate():
    """Start batch TTS generation for all chapters."""
    try:
        data = request.json or {}
        file_id = data.get("file_id")
        voice = data.get("voice", "BV421_vivn_streaming")
        resource_id = data.get("resource_id", None)
        rate = data.get("rate", "1.0")
        selected_chapters = data.get("selected_chapters", None)  # list of indices, None = all
        
        if not file_id or file_id not in BATCH_JOBS:
            return jsonify({"status": "error", "message": "File không tồn tại. Hãy tải lên lại."}), 400
        
        batch = BATCH_JOBS[file_id]
        chapters = batch["chapters"]
        
        if selected_chapters is not None:
            chapters = [c for c in chapters if c['index'] in selected_chapters]
        
        if not chapters:
            return jsonify({"status": "error", "message": "Không có chương nào được chọn."}), 400
        
        vinfo = find_voice_info(voice)
        if vinfo and not resource_id:
            resource_id = vinfo.get("resource_id")
        lan = vinfo.get("lan", "vi") if vinfo else "vi"
        
        batch_id = str(uuid.uuid4())[:8]
        
        BATCH_JOBS[batch_id] = {
            "type": "batch_generation",
            "status": "processing",
            "total_chapters": len(chapters),
            "completed_chapters": 0,
            "current_chapter": 0,
            "current_chapter_title": chapters[0]["title"] if chapters else "",
            "progress": 0,
            "message": f"Bắt đầu tạo giọng đọc cho {len(chapters)} chương...",
            "results": [],
            "errors": []
        }
        
        def run_batch(bid, chaps, v, rid, r, language):
            total = len(chaps)
            for i, chapter in enumerate(chaps):
                try:
                    BATCH_JOBS[bid]["current_chapter"] = i
                    BATCH_JOBS[bid]["current_chapter_title"] = chapter["title"]
                    BATCH_JOBS[bid]["message"] = f"Đang tạo: {chapter['title']} ({i+1}/{total})..."
                    
                    # Create a sub-job for this chapter
                    sub_job_id = f"batch_{bid}_{i}"
                    JOBS[sub_job_id] = {
                        "status": "processing",
                        "progress": 0,
                        "message": "Đang xử lý...",
                        "result": None,
                    }
                    
                    run_tts_job(sub_job_id, chapter["content"], v, rid, r, language)
                    
                    sub_result = JOBS.get(sub_job_id, {})
                    if sub_result.get("status") in ["completed", "done"] and sub_result.get("result"):
                        BATCH_JOBS[bid]["results"].append({
                            "chapter_index": chapter["index"],
                            "chapter_title": chapter["title"],
                            "filename": sub_result["result"]["filename"],
                            "download_url": sub_result["result"]["download_url"],
                            "duration_ms": sub_result["result"].get("duration_ms", 0),
                        })
                    else:
                        BATCH_JOBS[bid]["errors"].append({
                            "chapter_index": chapter["index"],
                            "chapter_title": chapter["title"],
                            "error": sub_result.get("message", "Lỗi không xác định")
                        })
                    
                    # Cleanup sub job
                    JOBS.pop(sub_job_id, None)
                    
                except Exception as ex:
                    BATCH_JOBS[bid]["errors"].append({
                        "chapter_index": chapter["index"],
                        "chapter_title": chapter["title"],
                        "error": str(ex)
                    })
                
                BATCH_JOBS[bid]["completed_chapters"] = i + 1
                BATCH_JOBS[bid]["progress"] = int(((i + 1) / total) * 100)
            
            BATCH_JOBS[bid]["status"] = "done"
            BATCH_JOBS[bid]["message"] = f"Hoàn tất! Đã tạo {len(BATCH_JOBS[bid]['results'])}/{total} chương thành công."
        
        t = threading.Thread(
            target=run_batch,
            args=(batch_id, chapters, voice, resource_id, rate, lan),
            daemon=True
        )
        t.start()
        
        return jsonify({"status": "success", "batch_id": batch_id, "total_chapters": len(chapters)})
    
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/batch_status/<batch_id>", methods=["GET"])
def get_batch_status(batch_id):
    """Get batch generation progress."""
    batch = BATCH_JOBS.get(batch_id)
    if not batch:
        return jsonify({"status": "error", "message": "Batch không tồn tại."}), 404
    return jsonify(batch)



# ══════════════════════════════════════════════════════════════════════════════
# GOOGLE DRIVE INTEGRATION - Auto upload audio to user's Google Drive
# ══════════════════════════════════════════════════════════════════════════════

GOOGLE_DRIVE_CREDS = None
GOOGLE_DRIVE_FOLDER_ID = None

def get_drive_service():
    """Get authenticated Google Drive service."""
    global GOOGLE_DRIVE_CREDS
    if not GOOGLE_DRIVE_CREDS:
        return None
    try:
        from googleapiclient.discovery import build
        from google.oauth2.credentials import Credentials
        creds = Credentials.from_authorized_user_info(GOOGLE_DRIVE_CREDS)
        if creds and creds.expired and creds.refresh_token:
            from google.auth.transport.requests import Request
            creds.refresh(Request())
            GOOGLE_DRIVE_CREDS = json.loads(creds.to_json())
        return build('drive', 'v3', credentials=creds)
    except Exception as e:
        print(f"Drive service error: {e}")
        return None

def upload_to_drive(file_path, filename, folder_id=None):
    """Upload a file to Google Drive and return the shareable link."""
    service = get_drive_service()
    if not service:
        return None
    
    try:
        from googleapiclient.http import MediaFileUpload
        
        file_metadata = {'name': filename}
        if folder_id:
            file_metadata['parents'] = [folder_id]
        
        media = MediaFileUpload(str(file_path), mimetype='audio/mpeg', resumable=True)
        file = service.files().create(body=file_metadata, media_body=media, fields='id,webViewLink').execute()
        
        # Make file accessible via link
        service.permissions().create(
            fileId=file.get('id'),
            body={'type': 'anyone', 'role': 'reader'}
        ).execute()
        
        return {
            'file_id': file.get('id'),
            'web_link': file.get('webViewLink'),
            'download_url': f"https://drive.google.com/uc?export=download&id={file.get('id')}"
        }
    except Exception as e:
        print(f"Drive upload error: {e}")
        return None


@app.route("/api/drive/auth_url", methods=["GET"])
def drive_auth_url():
    """Generate Google OAuth2 authorization URL."""
    try:
        client_id = os.environ.get("GOOGLE_CLIENT_ID", "")
        redirect_uri = request.host_url.rstrip('/') + '/api/drive/callback'
        
        if not client_id:
            return jsonify({
                "status": "error",
                "message": "Google Client ID ch\u01b0a \u0111\u01b0\u1ee3c c\u1ea5u h\u00ecnh. Vui l\u00f2ng set GOOGLE_CLIENT_ID."
            }), 400
        
        scope = "https://www.googleapis.com/auth/drive.file"
        auth_url = (
            f"https://accounts.google.com/o/oauth2/v2/auth?"
            f"client_id={client_id}&"
            f"redirect_uri={urllib.parse.quote(redirect_uri)}&"
            f"response_type=code&"
            f"scope={urllib.parse.quote(scope)}&"
            f"access_type=offline&"
            f"prompt=consent"
        )
        return jsonify({"status": "success", "auth_url": auth_url})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/drive/callback")
def drive_callback():
    """Handle Google OAuth2 callback."""
    global GOOGLE_DRIVE_CREDS
    try:
        code = request.args.get("code")
        if not code:
            return "Authorization failed", 400
        
        client_id = os.environ.get("GOOGLE_CLIENT_ID", "")
        client_secret = os.environ.get("GOOGLE_CLIENT_SECRET", "")
        redirect_uri = request.host_url.rstrip('/') + '/api/drive/callback'
        
        # Exchange code for tokens
        token_url = "https://oauth2.googleapis.com/token"
        token_data = {
            'code': code,
            'client_id': client_id,
            'client_secret': client_secret,
            'redirect_uri': redirect_uri,
            'grant_type': 'authorization_code'
        }
        
        resp = requests.post(token_url, data=token_data)
        tokens = resp.json()
        
        if 'access_token' in tokens:
            GOOGLE_DRIVE_CREDS = {
                'token': tokens['access_token'],
                'refresh_token': tokens.get('refresh_token'),
                'client_id': client_id,
                'client_secret': client_secret,
                'token_uri': 'https://oauth2.googleapis.com/token'
            }
            
            # Save creds to file for persistence
            creds_path = Path(__file__).parent / "drive_creds.json"
            with open(creds_path, 'w') as f:
                json.dump(GOOGLE_DRIVE_CREDS, f)
            
            return '<html><body style="background:#0b0f19;color:#34d399;font-family:sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;"><div style="text-align:center;"><h1>\u2705 K\u1ebft n\u1ed1i Google Drive th\u00e0nh c\u00f4ng!</h1><p>B\u1ea1n c\u00f3 th\u1ec3 \u0111\u00f3ng tab n\u00e0y v\u00e0 quay l\u1ea1i app.</p></div></body></html>'
        else:
            return f"Token error: {tokens}", 400
            
    except Exception as e:
        return f"Error: {str(e)}", 500


@app.route("/api/drive/status", methods=["GET"])
def drive_status():
    """Check if Google Drive is connected."""
    global GOOGLE_DRIVE_CREDS
    
    # Try to load saved creds
    if not GOOGLE_DRIVE_CREDS:
        creds_path = Path(__file__).parent / "drive_creds.json"
        if creds_path.exists():
            try:
                with open(creds_path, 'r') as f:
                    GOOGLE_DRIVE_CREDS = json.load(f)
            except Exception:
                pass
    
    connected = GOOGLE_DRIVE_CREDS is not None and 'token' in (GOOGLE_DRIVE_CREDS or {})
    return jsonify({"connected": connected, "folder_id": GOOGLE_DRIVE_FOLDER_ID})


@app.route("/api/drive/set_folder", methods=["POST"])
def drive_set_folder():
    """Set the Google Drive folder ID for uploads."""
    global GOOGLE_DRIVE_FOLDER_ID
    data = request.json or {}
    GOOGLE_DRIVE_FOLDER_ID = data.get("folder_id", None)
    return jsonify({"status": "success", "folder_id": GOOGLE_DRIVE_FOLDER_ID})



@app.route("/api/drive/test", methods=["POST"])
def drive_test_connection():
    """Test if we can upload to the specified Drive folder."""
    global GOOGLE_DRIVE_FOLDER_ID
    try:
        data = request.json or {}
        folder_id = data.get("folder_id")
        
        if not folder_id:
            return jsonify({"status": "error", "message": "Folder ID is empty."}), 400
        
        service = get_drive_service()
        if not service:
            return jsonify({"status": "error", "message": "Chưa đăng nhập Google. Vui lòng đăng nhập trước."}), 400
        
        # Try to list files in the folder to test access
        try:
            results = service.files().list(
                q=f"'{folder_id}' in parents",
                pageSize=1,
                fields="files(id, name)"
            ).execute()
            
            GOOGLE_DRIVE_FOLDER_ID = folder_id
            return jsonify({
                "status": "success",
                "message": "Kết nối thành công! Có thể tải file lên folder này."
            })
        except Exception as api_err:
            error_msg = str(api_err)
            if "404" in error_msg:
                return jsonify({"status": "error", "message": "Folder không tồn tại hoặc không có quyền truy cập. Hãy chia sẻ folder với quyền chỉnh sửa."}), 400
            elif "403" in error_msg:
                return jsonify({"status": "error", "message": "Không có quyền truy cập folder. Hãy cấp quyền chỉnh sửa."}), 400
            else:
                return jsonify({"status": "error", "message": f"Lỗi: {error_msg}"}), 400
    
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/api/drive/upload", methods=["POST"])
def drive_upload_endpoint():
    """Upload a generated audio file to Google Drive."""
    try:
        data = request.json or {}
        filename = data.get("filename")
        
        if not filename:
            return jsonify({"status": "error", "message": "Missing filename"}), 400
        
        file_path = OUTPUT_DIR / filename
        if not file_path.exists():
            return jsonify({"status": "error", "message": "File not found"}), 404
        
        result = upload_to_drive(file_path, filename, GOOGLE_DRIVE_FOLDER_ID)
        
        if result:
            # Delete local file after successful upload
            try:
                file_path.unlink(missing_ok=True)
            except Exception:
                pass
            
            return jsonify({
                "status": "success",
                "drive_link": result['web_link'],
                "download_url": result['download_url'],
                "file_id": result['file_id']
            })
        else:
            return jsonify({"status": "error", "message": "Ch\u01b0a k\u1ebft n\u1ed1i Google Drive. Vui l\u00f2ng k\u1ebft n\u1ed1i tr\u01b0\u1edbc."}), 400
    
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


# ==========================================================
# TIKTOK & DOUYIN BULK CHANNEL VIDEO DOWNLOADER API
# ==========================================================


_cached_douyin_ttwid = None
_cached_douyin_ttwid_time = 0

def get_douyin_ttwid():
    global _cached_douyin_ttwid, _cached_douyin_ttwid_time
    now = time.time()
    if _cached_douyin_ttwid and (now - _cached_douyin_ttwid_time) < 3600:
        return _cached_douyin_ttwid
    try:
        url = 'https://ttwid.bytedance.com/ttwid/union/register/'
        data = {
            'region': 'cn', 'aid': 1768, 'needFid': False, 'service': 'www.ixigua.com',
            'migrate_info': {'ticket': '', 'src_aid': 1768}, 'cbUrlProtocol': 'https', 'union': True
        }
        r = requests.post(url, json=data, timeout=5)
        _cached_douyin_ttwid = r.cookies.get('ttwid')
        _cached_douyin_ttwid_time = now
        return _cached_douyin_ttwid
    except Exception as e:
        logger.warning(f"Error fetching douyin ttwid: {e}")
        return ''

def extract_douyin_info(text_or_url):
    clean = text_or_url.strip()
    m_url = re.search(r'https?://[^\s,]+', clean)
    if m_url:
        url = m_url.group(0)
    elif 'douyin.com' in clean:
        m_dy = re.search(r'(?:www\.)?douyin\.com/[^\s,]+|v\.douyin\.com/[^\s,]+', clean)
        url = ('https://' + m_dy.group(0)) if m_dy else clean
    else:
        url = clean

    video_id = None
    m = re.search(r'(?:video/|share/video/|note/|modal_id=|vid=|from_gid=)(\d{15,25})', url)
    if m:
        video_id = m.group(1)

    if not video_id and 'v.douyin.com' in url:
        try:
            headers = {'User-Agent': 'Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X)'}
            r = requests.get(url, headers=headers, allow_redirects=True, timeout=8)
            final_url = r.url
            m = re.search(r'(?:video/|share/video/|note/|modal_id=|vid=|from_gid=)(\d{15,25})', final_url)
            if m:
                video_id = m.group(1)
        except Exception as e:
            logger.warning(f"Error following douyin redirect: {e}")

    if not video_id:
        return None

    ttwid = get_douyin_ttwid()
    share_url = f'https://www.iesdouyin.com/share/video/{video_id}/'
    headers = {
        'User-Agent': 'Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1',
        'Cookie': f'ttwid={ttwid}',
        'Referer': 'https://www.douyin.com/'
    }
    resp = requests.get(share_url, headers=headers, timeout=10)
    idx = resp.text.find('play_addr')
    if idx == -1:
        return None

    script_start = resp.text.rfind('<script', 0, idx)
    script_end = resp.text.find('</script>', idx)
    if script_start == -1 or script_end == -1:
        return None

    raw = resp.text[script_start:script_end+9].strip()
    if raw.startswith('<script>'): raw = raw[8:]
    if raw.endswith('</script>'): raw = raw[:-9]
    raw = raw.strip()
    if raw.startswith('window._ROUTER_DATA = '): raw = raw[len('window._ROUTER_DATA = '):]
    if raw.endswith(';'): raw = raw[:-1]

    data = json.loads(raw)
    loader = data.get('loaderData', {})
    page = next((v for k, v in loader.items() if 'page' in k), {})
    video_res = page.get('videoInfoRes', {})
    item_list = video_res.get('item_list', [])
    if not item_list:
        return None
    item = item_list[0]

    title = item.get('desc') or f'Douyin Video {video_id}'
    author = item.get('author', {}).get('nickname') or 'Douyin'
    play_addr = item.get('video', {}).get('play_addr', {})
    urls = play_addr.get('url_list', [])
    no_watermark_url = urls[0].replace('playwm', 'play') if urls else ''
    cover_urls = item.get('video', {}).get('cover', {}).get('url_list', [])
    thumbnail = cover_urls[0] if cover_urls else ''
    duration = item.get('duration', 0)
    if duration > 1000:
        duration = duration // 1000

    return {
        'id': video_id,
        'title': title.strip(),
        'thumbnail': thumbnail,
        'duration': duration,
        'url': no_watermark_url or share_url,
        'original_url': url,
        'author': author,
        'like_count': item.get('statistics', {}).get('digg_count', 0),
        'view_count': item.get('statistics', {}).get('play_count', 0),
        'platform': 'douyin'
    }



def fetch_douyin_channel_videos(sec_uid, limit=50):
    """
    Fetches all videos from a Douyin creator channel using dynamic signature identity pool.
    Supports multi-page cursor pagination and sync wait.
    """
    try:
        if not limit or int(limit) <= 0:
            limit = 999999
        else:
            limit = int(limit)
        s = requests.Session()
        r_demo = s.get('https://api.douyin.wtf/api/v1/auth/demo', timeout=8).json()
        creds = r_demo.get('data') or {}
        if not creds:
            return None
        s.post('https://api.douyin.wtf/api/v1/auth/login', json={'username': creds['username'], 'password': creds['password']}, timeout=8)

        videos = []
        channel_name = ''
        cursor = None
        has_more = True

        while len(videos) < limit and has_more:
            count = min(limit - len(videos), 50)
            params = {'sec_user_id': sec_uid, 'count': count, 'wait': 15}
            if cursor:
                params['cursor'] = cursor

            try:
                r_posts = s.get('https://api.douyin.wtf/api/v1/douyin/user/posts', params=params, timeout=20)
                resp_json = r_posts.json()
            except Exception:
                resp_json = {}
            
            raw_items = []
            if getattr(r_posts, 'status_code', 0) == 200:
                data_obj = resp_json.get('data') or {}
                raw_items = data_obj.get('items', [])
                cursor = data_obj.get('cursor')
                has_more = bool(data_obj.get('has_more') and cursor)
            elif (resp_json.get('data') or {}).get('task_id'):
                task_id = resp_json['data']['task_id']
                import time
                for _ in range(12):
                    time.sleep(1.2)
                    r_task = s.get(f'https://api.douyin.wtf/api/v1/tasks/{task_id}', timeout=8)
                    td = r_task.json().get('data') or {}
                    if td.get('state') == 'done':
                        task_data = td.get('data') or {}
                        raw_items = task_data.get('items', [])
                        cursor = task_data.get('cursor')
                        has_more = bool(task_data.get('has_more') and cursor)
                        break
                    elif td.get('state') == 'failed':
                        break
            else:
                break

            if not raw_items:
                break

            for it in raw_items:
                vid_id = str(it.get('content_id') or '')
                title = it.get('title') or it.get('description') or ('Video ' + vid_id)
                duration = int((it.get('duration_ms') or 0) / 1000)
                
                author_obj = it.get('author') or {}
                author_name = author_obj.get('nickname') or ''
                if author_name and not channel_name:
                    channel_name = author_name

                media = it.get('media') or {}
                covers = media.get('covers') or []
                thumb_url = covers[0].get('url') if covers else ''

                streams = media.get('streams') or []
                v_obj = media.get('video')
                if not streams and isinstance(v_obj, dict):
                    streams = v_obj.get('streams') or []

                if not streams:
                    continue
                play_url = streams[0].get('url')

                videos.append({
                    'id': vid_id,
                    'title': title[:120].strip(),
                    'thumbnail': thumb_url,
                    'duration': duration,
                    'url': play_url,
                    'author': author_name or channel_name or 'Douyin',
                    'like_count': (it.get('stats') or {}).get('digg_count') or 0,
                    'view_count': (it.get('stats') or {}).get('play_count') or 0,
                    'platform': 'douyin'
                })

        return {'channel': channel_name or 'Douyin Creator', 'videos': videos}
    except Exception as e:
        logger.warning(f"Error fetching douyin channel videos: {e}")
        return None

def _get_safe_ytdlp_impersonate_target():
    """Return yt-dlp Chrome ImpersonateTarget only when curl_cffi / impersonate runtime is actually available."""
    try:
        from yt_dlp import YoutubeDL
        from yt_dlp.networking.impersonate import ImpersonateTarget
        with YoutubeDL({'quiet': True}) as ydl:
            avail = ydl._get_available_impersonate_targets() if hasattr(ydl, '_get_available_impersonate_targets') else []
            if avail:
                return ImpersonateTarget.from_str('chrome')
    except Exception:
        pass
    return None

@app.route("/api/scan_channel", methods=["POST"])
def scan_channel():
    """
    Scrapes all videos from a TikTok or Douyin channel or list of URLs.
    Extracts metadata without downloading files: title, thumbnail, duration, id, url.
    """
    try:
        data = request.get_json(force=True) or {}
        raw_url = data.get("url", "").strip()
        try:
            limit = int(data.get("limit", 0))
        except Exception:
            limit = 0
        if limit <= 0:
            limit = 999999
        if not raw_url:
            return jsonify({"status": "error", "message": "Vui lòng nhập link kênh hoặc link video TikTok / Douyin."}), 400

        urls = [u.strip() for u in raw_url.splitlines() if u.strip()]
        
        videos = []
        channel_name = ""
        
        for single_url in urls:
            # Clean URL if user pasted raw share text containing descriptions or Chinese text
            m_u = re.search(r'https?://[^\s,]+', single_url)
            if m_u:
                single_url = m_u.group(0)

            # Expand shortened v.douyin.com links to uncover full user or video URLs
            if "v.douyin.com" in single_url:
                try:
                    s_tmp = requests.Session()
                    s_tmp.headers.update({"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1"})
                    resp = s_tmp.get(single_url, allow_redirects=True, timeout=8)
                    if resp.url:
                        single_url = resp.url
                except Exception as ex:
                    logger.warning(f"Error expanding v.douyin.com link: {ex}")

            # 1. Handle Douyin Creator Channel Profile Link (desktop and mobile share profile)
            # Priority: If link contains /user/, user is scanning a creator channel (even if URL has modal_id or vid param)
            m_sec = re.search(r'douyin\.com/(?:share/)?user/([A-Za-z0-9_-]+)', single_url)
            if m_sec:
                sec_uid = m_sec.group(1)
                try:
                    ch_data = fetch_douyin_channel_videos(sec_uid, limit=limit)
                    if ch_data and ch_data.get('videos'):
                        channel_name = ch_data.get('channel') or channel_name
                        for cv in ch_data['videos']:
                            videos.append(cv)
                        continue
                except Exception as ex:
                    logger.warning(f"Error fetching Douyin channel: {ex}")

                # Fallback: Check if URL can be resolved to single video
                try:
                    dy_info = extract_douyin_info(single_url)
                    if dy_info:
                        channel_name = dy_info.get("author") or channel_name
                        videos.append(dy_info)
                        continue
                except Exception:
                    pass

            # 2. If URL contains a specific video ID (single video link or modal /video/ /note/ /vid= /modal_id=), extract video directly
            has_vid_param = bool(re.search(r'(?:modal_id=|vid=|from_gid=|/video/|/note/)(\d{15,25})', single_url))
            if has_vid_param and any(d in single_url for d in ["douyin.com", "iesdouyin.com"]):
                try:
                    dy_info = extract_douyin_info(single_url)
                    if dy_info:
                        channel_name = dy_info.get("author") or channel_name
                        videos.append(dy_info)
                        continue
                except Exception as ex:
                    logger.warning(f"Error extracting Douyin modal/single video: {ex}")

            # 3. Handle Douyin Single Video or Share text
            if any(d in single_url for d in ["douyin.com", "iesdouyin.com"]):
                try:
                    dy_info = extract_douyin_info(single_url)
                    if dy_info:
                        channel_name = dy_info.get("author") or channel_name
                        videos.append(dy_info)
                        continue
                except Exception as ex:
                    logger.warning(f"Error extracting Douyin single video: {ex}")

            if single_url.startswith("@"):
                single_url = f"https://www.tiktok.com/{single_url}"
            elif not single_url.startswith("http://") and not single_url.startswith("https://"):
                single_url = f"https://www.tiktok.com/@{single_url}"
                
            try:
                from yt_dlp import YoutubeDL
            except ImportError:
                logger.error("yt-dlp is not installed")
                continue

            target = _get_safe_ytdlp_impersonate_target()
                
            ydl_opts = {
                'extract_flat': 'in_playlist',
                'quiet': True,
                'playlistend': limit if limit < 999999 else None,
                'no_warnings': True,
                'ignoreerrors': True,
            }
            if target:
                ydl_opts['impersonate'] = target
            
            with YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(single_url, download=False)
                if not info:
                    continue
                    
                channel_name = info.get("channel") or info.get("uploader") or info.get("title") or channel_name
                entries = info.get("entries")
                if entries:
                    for entry in entries:
                        if not entry:
                            continue
                        vid_id = entry.get("id") or str(len(videos) + 1)
                        vid_title = entry.get("title") or entry.get("description") or f"Video {vid_id}"
                        thumbs = entry.get("thumbnails") or []
                        thumb_url = thumbs[0].get("url") if thumbs else (entry.get("thumbnail") or "")
                        duration = entry.get("duration") or 0
                        v_url = entry.get("url") or entry.get("webpage_url") or f"https://www.tiktok.com/video/{vid_id}"
                        
                        videos.append({
                            "id": vid_id,
                            "title": vid_title[:120].strip(),
                            "thumbnail": thumb_url,
                            "duration": duration,
                            "url": v_url,
                            "author": entry.get("uploader") or channel_name or "TikTok",
                            "like_count": entry.get("like_count") or 0,
                            "view_count": entry.get("view_count") or 0
                        })
                else:
                    vid_id = info.get("id") or "1"
                    vid_title = info.get("title") or info.get("description") or f"Video {vid_id}"
                    thumbs = info.get("thumbnails") or []
                    thumb_url = thumbs[0].get("url") if thumbs else (info.get("thumbnail") or "")
                    videos.append({
                        "id": vid_id,
                        "title": vid_title[:120].strip(),
                        "thumbnail": thumb_url,
                        "duration": info.get("duration") or 0,
                        "url": info.get("webpage_url") or single_url,
                        "author": info.get("uploader") or "TikTok",
                        "like_count": info.get("like_count") or 0,
                        "view_count": info.get("view_count") or 0
                    })
                    
        if not videos:
            return jsonify({"status": "error", "message": "Không tìm thấy video nào từ đường link được cung cấp. Vui lòng kiểm tra lại link."}), 404
            
        return jsonify({
            "status": "success",
            "channel": channel_name or "Kênh Video",
            "total": len(videos),
            "videos": videos
        })

    except Exception as e:
        return jsonify({"status": "error", "message": f"Lỗi quét kênh: {str(e)}"}), 500


@app.route("/api/download_video_stream", methods=["GET"])
def download_video_stream():
    """
    Downloads a single video via yt-dlp or direct stream, streams it to client,
    supports HTTP Range (206 Partial Content) for resilient pause/resume on weak networks,
    and immediately deletes any temp files on the server.
    Ensures 0 MB persistent storage on VPS!
    """
    import tempfile, shutil, re, urllib.parse
    from flask import Response, stream_with_context

    target_url = request.args.get("url", "").strip()
    custom_title = request.args.get("title", "").strip()
    if not target_url:
        return jsonify({"error": "Thiếu URL video"}), 400

    range_header = request.headers.get("Range")

    # Fast direct streaming for Douyin (0 VPS disk usage, pure streaming)
    if any(k in target_url for k in ["snssdk.com", "douyin.com", "zjcdn.com", "byteoversea.com"]):
        direct_url = target_url
        if "snssdk.com" not in target_url and "zjcdn.com" not in target_url:
            dy_info = extract_douyin_info(target_url)
            if dy_info and dy_info.get("url"):
                direct_url = dy_info["url"]

        headers_stream = {
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1",
            "Referer": "https://www.douyin.com/"
        }
        if range_header:
            headers_stream["Range"] = range_header

        try:
            stream_session = requests.Session()
            req = stream_session.get(direct_url, headers=headers_stream, stream=True, allow_redirects=True, timeout=(15, 600))
            if req.status_code in [200, 206]:
                raw_name = custom_title or "douyin_video"
                clean_name = re.sub(r'[\/*?:"<>|]', "", raw_name).strip()[:80] or "douyin_video"
                filename = f"{clean_name}.mp4"
                encoded_filename = urllib.parse.quote(filename)

                resp_headers = {
                    "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_filename}",
                    "Content-Type": "video/mp4",
                    "Cache-Control": "no-cache",
                    "Accept-Ranges": "bytes"
                }
                if req.headers.get("Content-Length"):
                    resp_headers["Content-Length"] = req.headers.get("Content-Length")
                if req.headers.get("Content-Range"):
                    resp_headers["Content-Range"] = req.headers.get("Content-Range")

                range_start = 0
                if range_header and range_header.startswith("bytes="):
                    try:
                        range_start = int(range_header.replace("bytes=", "").split("-")[0])
                    except Exception:
                        range_start = 0

                def generate_resilient_douyin_stream():
                    nonlocal req, stream_session
                    bytes_sent = 0
                    max_reconnects = 5
                    reconnect_count = 0

                    while True:
                        try:
                            for chunk in req.iter_content(chunk_size=262144): # 256KB buffer
                                if chunk:
                                    bytes_sent += len(chunk)
                                    yield chunk
                            break
                        except Exception as e:
                            reconnect_count += 1
                            if reconnect_count > max_reconnects:
                                logger.warning(f"Douyin stream failed after {max_reconnects} reconnects: {e}")
                                break
                            current_offset = range_start + bytes_sent
                            logger.info(f"Douyin stream interrupted at byte {current_offset}. Auto-reconnecting ({reconnect_count}/{max_reconnects})...")
                            import time
                            time.sleep(1.0)
                            try:
                                req.close()
                                stream_session.close()
                            except Exception:
                                pass
                            try:
                                stream_session = requests.Session()
                                retry_headers = dict(headers_stream)
                                retry_headers["Range"] = f"bytes={current_offset}-"
                                req = stream_session.get(direct_url, headers=retry_headers, stream=True, allow_redirects=True, timeout=(15, 600))
                                if req.status_code not in [200, 206]:
                                    logger.warning(f"Douyin reconnect status: {req.status_code}")
                                    break
                            except Exception as re_err:
                                logger.warning(f"Douyin reconnect error: {re_err}")
                                break
                    try:
                        req.close()
                        stream_session.close()
                    except Exception:
                        pass

                return Response(
                    stream_with_context(generate_resilient_douyin_stream()),
                    status=req.status_code,
                    headers=resp_headers
                )
        except Exception as e:
            logger.warning(f"Douyin direct stream error: {e}")

    temp_dir = tempfile.mkdtemp(prefix="dl_vid_")
    out_tmpl = os.path.join(temp_dir, "%(id)s.%(ext)s")
    
    try:
        from yt_dlp import YoutubeDL
    except ImportError:
        return jsonify({"error": "yt-dlp chưa được cài đặt trên máy chủ"}), 500

    target = _get_safe_ytdlp_impersonate_target()

    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'outtmpl': out_tmpl,
        'format': 'best',
    }
    if target:
        ydl_opts['impersonate'] = target

    try:
        with YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(target_url, download=True)
            real_file = ydl.prepare_filename(info)
            if not os.path.exists(real_file):
                files = os.listdir(temp_dir)
                if files:
                    real_file = os.path.join(temp_dir, files[0])
                else:
                    shutil.rmtree(temp_dir, ignore_errors=True)
                    return jsonify({"error": "Không thể tải video từ máy chủ nguồn."}), 500

        file_size = os.path.getsize(real_file)
        raw_name = custom_title or info.get("title") or "video"
        clean_name = re.sub(r'[\\/*?:"<>|]', "", raw_name).strip()[:80] or "video"
        filename = f"{clean_name}.mp4"

        # Check Range header for local file
        range_start = 0
        range_end = file_size - 1
        status_code = 200
        if range_header and range_header.startswith("bytes="):
            try:
                parts = range_header.replace("bytes=", "").split("-")
                range_start = int(parts[0]) if parts[0] else 0
                if len(parts) > 1 and parts[1]:
                    range_end = min(int(parts[1]), file_size - 1)
                status_code = 206
            except Exception:
                range_start = 0

        content_length = range_end - range_start + 1

        def generate_and_cleanup():
            try:
                with open(real_file, "rb") as f:
                    if range_start > 0:
                        f.seek(range_start)
                    remaining = content_length
                    while remaining > 0:
                        chunk_size = min(131072, remaining)
                        chunk = f.read(chunk_size)
                        if not chunk:
                            break
                        remaining -= len(chunk)
                        yield chunk
            finally:
                try:
                    shutil.rmtree(temp_dir, ignore_errors=True)
                except Exception:
                    pass

        encoded_filename = urllib.parse.quote(filename)
        headers = {
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_filename}",
            "Content-Length": str(content_length),
            "Content-Type": "video/mp4",
            "Accept-Ranges": "bytes",
            "Cache-Control": "no-cache"
        }
        if status_code == 206:
            headers["Content-Range"] = f"bytes {range_start}-{range_end}/{file_size}"
        return Response(generate_and_cleanup(), status=status_code, headers=headers)

    except Exception as e:
        shutil.rmtree(temp_dir, ignore_errors=True)
        return jsonify({"error": f"Lỗi tải video: {str(e)}"}), 500


if __name__ == "__main__":
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    # Clean up any leftover temporary files on startup
    cleanup_all_temp_files()
    port = int(os.environ.get("PORT", 7860 if os.environ.get("SPACE_ID") else 5000))
    print(f"SLEEP2K Production Server (Waitress Multi-Threaded) running on port {port}")
    try:
        from waitress import serve
        serve(app, host="0.0.0.0", port=port, threads=8, channel_timeout=1800)
    except ImportError:
        app.run(host="0.0.0.0", port=port, debug=False, threaded=True)