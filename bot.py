import asyncio
import base64
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import nest_asyncio
import requests
from deep_translator import GoogleTranslator
from gtts import gTTS
from requests.adapters import HTTPAdapter
from telegram import Update
from telegram.ext import ApplicationBuilder, ContextTypes, MessageHandler, filters
from telegram.request import HTTPXRequest
from urllib3.util.retry import Retry

nest_asyncio.apply()

BOT_TOKEN = os.getenv("BOT_TOKEN", "9157268564:AAH-Tp1lFyvWleGV1_-OiMc1iW6gYVfR-nA").strip()
ALLOWED_USER_ID = int(os.getenv("ALLOWED_USER_ID", "0"))
BRAND_NAME = os.getenv("BRAND_NAME", "MY STUDIO").strip()

# F5 TTS / Voice Clone endpoint settings (Colab cloudflared / ngrok URL or HF Space)
F5_API_URL = os.getenv("F5_API_URL", "").strip().rstrip("/")
HF_SPACE_ID = os.getenv("HF_SPACE_ID", "").strip()
HF_TOKEN = os.getenv("HF_TOKEN", "").strip()
VOICE_CLONE_ENABLED = os.getenv("VOICE_CLONE", "1").strip().lower() in ("1", "true", "yes")
VOICE_CLONE_REF = os.getenv("VOICE_CLONE_REF", "").strip()
USER_VOICE_REF_FILE = Path(os.getenv("USER_VOICE_REF_FILE", str(Path.home() / "voice_ref.wav")))

WORK_DIR = Path(os.getenv("WORK_DIR", str(Path.home() / "mm_sub_work")))
WHISPER_CLI = Path(
    os.getenv("WHISPER_CLI", str(Path.home() / "whisper.cpp/build/bin/whisper-cli"))
)
WHISPER_MODEL = Path(
    os.getenv("WHISPER_MODEL", str(Path.home() / "whisper.cpp/models/ggml-base.bin"))
)
EDGE_VOICE = os.getenv("MM_TTS_VOICE", "my-MM-NilarNeural")

FFMPEG_BIN = shutil.which("ffmpeg") or "ffmpeg"
FFPROBE_BIN = shutil.which("ffprobe") or "ffprobe"


def resolve_font_file() -> Path | None:
    custom_font = os.getenv("FONT_FILE", "").strip()
    candidates = [
        Path(custom_font) if custom_font else None,
        Path("/system/fonts/NotoSansMyanmar-Regular.otf"),
        Path("/usr/share/fonts/truetype/noto/NotoSansMyanmar-Regular.ttf"),
        Path("/usr/share/fonts/opentype/noto/NotoSansMyanmar-Regular.otf"),
    ]
    for p in candidates:
        if p and p.exists() and p.is_file():
            return p
    return None


FONT_FILE = resolve_font_file()

_LOCAL_F5_CHECKED = False
_LOCAL_F5_AVAILABLE = False


def build_http_session() -> requests.Session:
    sess = requests.Session()
    retry = Retry(
        total=2,
        connect=2,
        read=1,
        backoff_factor=1.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET", "POST"]),
    )
    adapter = HTTPAdapter(max_retries=retry)
    sess.mount("https://", adapter)
    sess.mount("http://", adapter)
    return sess


HTTP_SESSION = build_http_session()


def is_allowed(update: Update) -> bool:
    if ALLOWED_USER_ID == 0:
        return True
    return bool(update.effective_user and update.effective_user.id == ALLOWED_USER_ID)


def fmt_elapsed(sec: float) -> str:
    sec = max(0, int(sec))
    m, s = divmod(sec, 60)
    return f"{m}m {s:02d}s" if m else f"{s}s"


def make_bar(pct: int, width: int = 12) -> str:
    pct = max(0, min(100, pct))
    filled = round((pct / 100) * width)
    return "▰" * filled + "▱" * (width - filled)


def esc_html(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def fmt_srt_ts(sec: float) -> str:
    sec = max(0.0, sec)
    ms = int(round((sec - int(sec)) * 1000))
    if ms >= 1000:
        sec += 1.0
        ms -= 1000
    tot = int(sec)
    h = tot // 3600
    m = (tot % 3600) // 60
    s = tot % 60
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


class LiveUI:
    STEPS = [
        ("dl", "📥 ဗီဒီယို ဆွဲယူခြင်း"),
        ("wav", "🔊 အသံခွဲထုတ်ခြင်း (16kHz)"),
        ("stt", "📝 Whisper စာသားဖတ်ခြင်း"),
        ("tr", "🌐 မြန်မာဘာသာ ပြန်ခြင်း"),
        ("tts", "🎭 F5 Voice Clone အစားထိုးခြင်း"),
        ("brand", "✨ နာမည် / Tag ပြသခြင်း"),
        ("burn", "🎞️ စာတန်း + Watermark ပေါင်းခြင်း"),
        ("up", "📤 ဗီဒီယို ပြန်ပို့ခြင်း"),
    ]

    def __init__(self, msg, brand_name: str = BRAND_NAME, max_logs: int = 7):
        self.msg = msg
        self.brand_name = brand_name.strip() or "MY STUDIO"
        self.max_logs = max_logs
        self.start_ts = time.time()
        self.last_edit_ts = 0.0
        self.pct = 5
        self.current_key = "dl"
        self.done_keys: set[str] = set()
        self.detail = "စတင်ပြင်ဆင်နေပါတယ်..."
        self.meta: dict[str, str] = {}
        self.error_text: str | None = None
        self.banner_active = False
        self.logs: list[str] = []
        self._last_log = ""
        self.add_log("စတင်ပြင်ဆင်နေပါတယ်...")

    def add_log(self, text: str) -> None:
        clean = re.sub(r"<[^>]+>", "", text).strip()
        if not clean or clean == self._last_log:
            return
        self._last_log = clean
        stamp = fmt_elapsed(time.time() - self.start_ts)
        self.logs.append(f"[{stamp}] {clean[:54]}")
        if len(self.logs) > self.max_logs:
            self.logs = self.logs[-self.max_logs :]

    def render(self) -> str:
        elapsed = fmt_elapsed(time.time() - self.start_ts)
        bar = make_bar(self.pct)
        safe_brand = esc_html(self.brand_name)

        lines = [
            "🎬 <b>MYANMAR AUTO SUB + TTS BOT</b>",
            f"🪪 <b>CREATOR:</b> <code>✦ {safe_brand} ✦</code>",
            "━━━━━━━━━━━━━━━━━━━━",
        ]

        if self.banner_active:
            lines.extend(
                [
                    "┏━━━━━━━━━━━━━━━━━━┓",
                    f"┃  🌟 <b>{safe_brand}</b>  🌟",
                    "┃  <i>စာတန်းမထိုးခင် Intro &amp; Tag အဆင်သင့်ပြီ</i>",
                    "┗━━━━━━━━━━━━━━━━━━┛",
                    "━━━━━━━━━━━━━━━━━━━━",
                ]
            )

        lines.extend(
            [
                f"📊 <b>Progress:</b> <code>[{bar}] {self.pct}%</code>",
                f"⏱️ <b>Elapsed:</b> <code>{elapsed}</code>",
            ]
        )

        if self.meta:
            meta_str = " • ".join(
                f"<b>{esc_html(k)}:</b> <code>{esc_html(v)}</code>" for k, v in self.meta.items()
            )
            lines.append(f"📌 {meta_str}")

        lines.append("━━━━━━━━━━━━━━━━━━━━")

        for key, label in self.STEPS:
            if key in self.done_keys:
                lines.append(f"✅ {label}")
            elif key == self.current_key and not self.error_text:
                lines.append(f"🔄 <b>{label}</b>")
            elif key == self.current_key and self.error_text:
                lines.append(f"❌ <b>{label}</b>")
            else:
                lines.append(f"◻️ {label}")

        lines.extend(
            [
                "━━━━━━━━━━━━━━━━━━━━",
                "📜 <b>LOG:</b>",
            ]
        )
        for item in self.logs:
            lines.append(f"• <code>{esc_html(item)}</code>")

        lines.append("━━━━━━━━━━━━━━━━━━━━")
        if self.error_text:
            lines.append(f"🚨 <b>Error:</b> <code>{esc_html(self.error_text[:250])}</code>")
        else:
            lines.append(f"💬 <i>{self.detail}</i>")

        return "\n".join(lines)

    async def update(
        self,
        *,
        key: str | None = None,
        done_prev: str | None = None,
        pct: int | None = None,
        detail: str | None = None,
        meta_update: dict[str, str] | None = None,
        error: str | None = None,
        banner: bool | None = None,
        log_note: str | None = None,
        force: bool = False,
    ) -> None:
        if done_prev:
            self.done_keys.add(done_prev)
        if key:
            self.current_key = key
        if pct is not None:
            self.pct = pct
        if detail is not None:
            self.detail = detail
        if meta_update:
            self.meta.update(meta_update)
        if error is not None:
            self.error_text = error
            self.add_log(f"Error: {error}")
        if banner is not None:
            self.banner_active = banner

        if log_note:
            self.add_log(log_note)
        elif detail:
            self.add_log(detail)

        now = time.time()
        if not force and (now - self.last_edit_ts) < 1.5:
            return

        self.last_edit_ts = now
        try:
            await self.msg.edit_text(self.render(), parse_mode="HTML")
        except Exception:
            pass
def normalize_for_dedup(text: str) -> str:
    cleaned = re.sub(r"^[\s\-–—•*]+", "", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    return cleaned


def _tr_deep_google(text: str) -> str | None:
    res = GoogleTranslator(source="auto", target="my").translate(text)
    return res.strip() if res and res.strip() else None


def _tr_gtx_direct(text: str) -> str | None:
    r = HTTP_SESSION.get(
        "https://translate.googleapis.com/translate_a/single",
        params={"client": "gtx", "sl": "auto", "tl": "my", "dt": "t", "q": text},
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=(15, 30),
    )
    r.raise_for_status()
    data = r.json()
    if isinstance(data, list) and data and isinstance(data[0], list):
        out = "".join(part[0] for part in data[0] if part and part[0]).strip()
        return out or None
    return None


def _tr_mymemory(text: str) -> str | None:
    r = HTTP_SESSION.get(
        "https://api.mymemory.translated.net/get",
        params={"q": text, "langpair": "autodetect|my"},
        timeout=(15, 30),
    )
    r.raise_for_status()
    data = r.json()
    tr = (data.get("responseData") or {}).get("translatedText", "").strip()
    if tr and "MYMEMORY WARNING" not in tr.upper():
        return tr
    return None


def translate_with_backoff(text: str, cache: dict[str, str]) -> str:
    if text in cache:
        return cache[text]

    providers = [
        ("google_gtx", _tr_gtx_direct),
        ("deep_google", _tr_deep_google),
        ("mymemory", _tr_mymemory),
    ]

    for attempt in range(3):
        for name, fn in providers:
            try:
                out = fn(text)
                if out and out.strip() != text.strip():
                    translated = out.strip()
                    cache[text] = translated
                    time.sleep(1.5)
                    return translated
            except Exception as ex:
                print(f"[{name} attempt {attempt + 1}] {ex}")
        wait_sec = 3 * (attempt + 1)
        print(f"[Translate fallback wait {wait_sec}s]")
        time.sleep(wait_sec)

    return text


def translate_srt_sync(
    srt_in: Path,
    srt_out: Path,
    loop: asyncio.AbstractEventLoop,
    ui: LiveUI,
) -> int:
    raw = srt_in.read_text(encoding="utf-8", errors="replace")
    blocks = re.split(r"\n\s*\n", raw.strip())
    total_blocks = max(1, len(blocks))
    out_blocks = []
    cache: dict[str, str] = {}
    prev_norm = ""
    repeat_count = 0

    for i, block in enumerate(blocks, start=1):
        lines = [ln.rstrip("\r") for ln in block.splitlines() if ln.strip()]
        if len(lines) < 3:
            continue
        idx = lines[0].strip()
        ts = lines[1].strip()
        src_text = " ".join(lines[2:]).strip()
        src_text = re.sub(r"<[^>]+>", "", src_text).strip()

        if not src_text:
            continue

        norm = normalize_for_dedup(src_text)
        if norm and norm == prev_norm:
            repeat_count += 1
            if repeat_count >= 1:
                print(f"[Skip repeated hallucination #{idx}] {src_text}")
                continue
        else:
            prev_norm = norm
            repeat_count = 0

        mm_text = translate_with_backoff(src_text, cache)
        print(f"[SRT #{idx}] {src_text}  -->  {mm_text}")
        out_blocks.append(f"{idx}\n{ts}\n{mm_text}")

        sub_pct = 48 + int((i / total_blocks) * 14)
        preview_src = src_text[:24] + ("…" if len(src_text) > 24 else "")
        preview_mm = mm_text[:24] + ("…" if len(mm_text) > 24 else "")
        asyncio.run_coroutine_threadsafe(
            ui.update(
                pct=sub_pct,
                meta_update={"Lines": f"{len(out_blocks)}/{total_blocks}"},
                detail=f"#{idx}: {preview_src} → <b>{preview_mm}</b>",
                log_note=f"#{idx}: {mm_text}",
            ),
            loop,
        )

    if not out_blocks:
        out_blocks.append("1\n00:00:00,000 --> 00:00:03,000\nစကားပြော ကြည်လင်မှု မရှိပါ။")

    srt_out.write_text("\n\n".join(out_blocks) + "\n", encoding="utf-8")
    return len(out_blocks)


def parse_srt_ts_to_sec(ts_str: str) -> float:
    m = re.match(r"(\d+):(\d+):(\d+)[,.](\d+)", ts_str.strip())
    if not m:
        return 0.0
    h, mi, s, ms = map(int, m.groups())
    return h * 3600 + mi * 60 + s + ms / 1000.0


def resolve_clone_ref(fallback_audio: Path | None) -> Path | None:
    if USER_VOICE_REF_FILE.exists() and USER_VOICE_REF_FILE.is_file() and USER_VOICE_REF_FILE.stat().st_size > 200:
        return USER_VOICE_REF_FILE
    if VOICE_CLONE_REF:
        p = Path(VOICE_CLONE_REF).expanduser()
        if p.exists() and p.is_file() and p.stat().st_size > 200:
            return p
    if fallback_audio and fallback_audio.exists() and fallback_audio.stat().st_size > 200:
        return fallback_audio
    return None


def _probe_duration_sec(media_path: Path) -> float:
    try:
        out = subprocess.check_output(
            [
                FFPROBE_BIN,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(media_path),
            ],
            text=True,
            timeout=60,
        ).strip()
        return max(0.2, float(out))
    except Exception:
        return 2.0


def save_voice_sample_5_to_10s(raw_audio: Path, out_ref_wav: Path) -> float:
    out_ref_wav.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            FFMPEG_BIN,
            "-y",
            "-i",
            str(raw_audio),
            "-t",
            "10",
            "-ar",
            "24000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(out_ref_wav),
        ],
        check=True,
        timeout=120,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return _probe_duration_sec(out_ref_wav)


def _save_audio_bytes_or_b64(resp: requests.Response, out_wav: Path) -> bool:
    ctype = (resp.headers.get("Content-Type") or "").lower()
    if resp.content and len(resp.content) > 200 and ("audio/" in ctype or "octet-stream" in ctype):
        out_wav.write_bytes(resp.content)
        return True
    try:
        js = resp.json()
        if isinstance(js, dict):
            for k in ("audio", "audio_base64", "wav_base64", "data", "output"):
                val = js.get(k)
                if isinstance(val, str) and len(val) > 200:
                    raw = base64.b64decode(val.split(",", 1)[-1])
                    if len(raw) > 200:
                        out_wav.write_bytes(raw)
                        return True
    except Exception:
        pass
    return False


def _synth_f5_remote_or_local(text: str, ref_audio: Path | None, out_wav: Path) -> bool:
    global _LOCAL_F5_CHECKED, _LOCAL_F5_AVAILABLE
    if not VOICE_CLONE_ENABLED:
        return False

    ref_b64 = ""
    if ref_audio and ref_audio.exists():
        ref_b64 = base64.b64encode(ref_audio.read_bytes()).decode("ascii")

    if F5_API_URL:
        for attempt in range(2):
            try:
                headers = {"Content-Type": "application/json", "Connection": "close"}
                if HF_TOKEN:
                    headers["Authorization"] = f"Bearer {HF_TOKEN}"
                r = requests.post(
                    F5_API_URL,
                    headers=headers,
                    json={
                        "text": text,
                        "ref_audio_base64": ref_b64,
                        "ref_text": "",
                        "lang": "my",
                    },
                    timeout=(25, 180),
                )
                if r.status_code == 200 and _save_audio_bytes_or_b64(r, out_wav):
                    return True
                print(f"[F5_API_URL status={r.status_code}] {r.text[:160]}")
                break
            except Exception as ex:
                print(f"[F5_API_URL attempt {attempt + 1} failed] {ex}")
                time.sleep(2)

    if HF_SPACE_ID:
        try:
            headers = {"Authorization": f"Bearer {HF_TOKEN}"} if HF_TOKEN else {}
            space_base = f"https://{HF_SPACE_ID.replace('/', '-')}.hf.space"
            r = HTTP_SESSION.post(
                f"{space_base}/run/predict",
                headers=headers,
                json={"data": [text, ref_b64, ""]},
                timeout=(25, 180),
            )
            if r.status_code == 200:
                js = r.json()
                out_list = js.get("data") if isinstance(js, dict) else None
                if isinstance(out_list, list) and out_list:
                    first = out_list[0]
                    if isinstance(first, dict) and first.get("url"):
                        dl = HTTP_SESSION.get(first["url"], headers=headers, timeout=(25, 180))
                        if dl.status_code == 200 and len(dl.content) > 200:
                            out_wav.write_bytes(dl.content)
                            return True
                    if isinstance(first, str) and len(first) > 200:
                        raw = base64.b64decode(first.split(",", 1)[-1])
                        if len(raw) > 200:
                            out_wav.write_bytes(raw)
                            return True
        except Exception as ex:
            print(f"[F5 HF_SPACE_ID failed] {ex}")

    if not _LOCAL_F5_CHECKED:
        _LOCAL_F5_CHECKED = True
        try:
            import f5_myanmar_tts as _f5_mod  # noqa: F401
            _LOCAL_F5_AVAILABLE = True
        except Exception as ex:
            _LOCAL_F5_AVAILABLE = False
            print(f"[F5 local unavailable] {ex}")

    if _LOCAL_F5_AVAILABLE:
        try:
            import f5_myanmar_tts as f5m

            ref_path = str(ref_audio) if (ref_audio and ref_audio.exists()) else None
            for fn_name in ("infer", "synthesize", "tts", "clone", "generate"):
                fn = getattr(f5m, fn_name, None)
                if callable(fn):
                    fn(text=text, ref_audio=ref_path, output_path=str(out_wav))
                    if out_wav.exists() and out_wav.stat().st_size > 200:
                        return True
        except Exception as ex:
            print(f"[f5_myanmar_tts run failed] {ex}")

    return False


def _synth_edge_tts_sync(text: str, out_mp3: Path, voice: str = EDGE_VOICE) -> bool:
    async def _run():
        import edge_tts

        comm = edge_tts.Communicate(text, voice)
        await asyncio.wait_for(comm.save(str(out_mp3)), timeout=45)

    for attempt in range(2):
        try:
            new_loop = asyncio.new_event_loop()
            try:
                new_loop.run_until_complete(_run())
            finally:
                new_loop.close()
            if out_mp3.exists() and out_mp3.stat().st_size > 200:
                return True
        except Exception as ex:
            print(f"[edge-tts attempt {attempt + 1} failed] {ex}")
            time.sleep(1.5)
    return False


def _synth_gtts_sync(text: str, out_mp3: Path) -> bool:
    for attempt in range(2):
        try:
            tts = gTTS(text=text, lang="my", timeout=40)
            tts.save(str(out_mp3))
            if out_mp3.exists() and out_mp3.stat().st_size > 200:
                return True
        except Exception as ex:
            print(f"[gTTS attempt {attempt + 1} failed] {ex}")
            time.sleep(1.5)
    return False


def _apply_atempo_chain(in_wav: Path, out_wav: Path, tempo: float) -> None:
    if tempo <= 1.01:
        subprocess.run(
            [FFMPEG_BIN, "-y", "-i", str(in_wav), "-c:a", "copy", str(out_wav)],
            check=True,
            timeout=180,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return

    factors: list[float] = []
    rem = tempo
    while rem > 2.0:
        factors.append(2.0)
        rem /= 2.0
    if rem > 1.01:
        factors.append(round(rem, 3))

    flt = ",".join(f"atempo={f:.3f}" for f in factors) if factors else "anull"
    subprocess.run(
        [
            FFMPEG_BIN,
            "-y",
            "-i",
            str(in_wav),
            "-filter:a",
            flt,
            "-ar",
            "44100",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(out_wav),
        ],
        check=True,
        timeout=180,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def build_myanmar_tts_track(
    srt_my: Path,
    synced_srt_out: Path,
    video_duration_sec: float,
    out_wav: Path,
    tts_work_dir: Path,
    ref_audio: Path | None,
    loop: asyncio.AbstractEventLoop,
    ui: LiveUI,
) -> Path | None:
    tts_work_dir.mkdir(parents=True, exist_ok=True)
    raw = srt_my.read_text(encoding="utf-8", errors="replace")
    blocks = re.split(r"\n\s*\n", raw.strip())

    entries: list[tuple[float, float, str]] = []
    for block in blocks:
        lines = [ln.rstrip("\r") for ln in block.splitlines() if ln.strip()]
        if len(lines) < 3 or "-->" not in lines[1]:
            continue
        start_s, end_s = [p.strip() for p in lines[1].split("-->", 1)]
        t0 = parse_srt_ts_to_sec(start_s)
        t1 = parse_srt_ts_to_sec(end_s)
        txt = " ".join(lines[2:]).strip()
        if txt:
            entries.append((t0, max(t0 + 0.8, t1), txt))

    if not entries:
        return None

    total_entries = len(entries)
    total_len = max(video_duration_sec, entries[-1][1] + 1.0, 2.0)
    clip_wavs: list[tuple[float, float, Path, str]] = []
    cursor_sec = 0.0

    for i, (t0, t1, txt) in enumerate(entries, start=1):
        f5_wav = tts_work_dir / f"seg_{i:03d}_f5.wav"
        fb_mp3 = tts_work_dir / f"seg_{i:03d}_fb.mp3"
        raw_wav = tts_work_dir / f"seg_{i:03d}_raw.wav"

        if _synth_f5_remote_or_local(txt, ref_audio, f5_wav):
            src_media = f5_wav
            engine_tag = "F5"
        else:
            ok = _synth_edge_tts_sync(txt, fb_mp3)
            if not ok:
                ok = _synth_gtts_sync(txt, fb_mp3)
            if not ok or not fb_mp3.exists():
                print(f"[TTS skip #{i}] {txt}")
                continue
            src_media = fb_mp3
            engine_tag = "Fallback"

        subprocess.run(
            [
                FFMPEG_BIN,
                "-y",
                "-i",
                str(src_media),
                "-ar",
                "44100",
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                str(raw_wav),
            ],
            check=True,
            timeout=180,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        start_sec = max(t0, cursor_sec)
        next_t0 = entries[i][0] if i < total_entries else total_len
        desired_dur = max(0.8, t1 - t0)
        max_avail = max(0.6, (next_t0 - start_sec - 0.05) if i < total_entries else (total_len - start_sec))
        target_slot = max(0.6, min(desired_dur, max_avail))

        dur = _probe_duration_sec(raw_wav)
        use_wav = raw_wav
        if dur > target_slot * 1.05:
            tempo = min(1.5, dur / target_slot)
            spd_wav = tts_work_dir / f"seg_{i:03d}_spd.wav"
            _apply_atempo_chain(raw_wav, spd_wav, tempo)
            use_wav = spd_wav
            dur = _probe_duration_sec(use_wav)

        actual_dur = max(0.5, min(dur, max_avail))
        clip_wavs.append((start_sec, actual_dur, use_wav, txt))
        cursor_sec = start_sec + actual_dur + 0.04

        pct = 62 + int((i / total_entries) * 10)
        prev_txt = esc_html(txt[:26] + ("…" if len(txt) > 26 else ""))
        asyncio.run_coroutine_threadsafe(
            ui.update(
                pct=pct,
                meta_update={"TTS": f"{len(clip_wavs)}/{total_entries}", "Clone": engine_tag},
                detail=f"{engine_tag} အသံထည့်နေဆဲ ({start_sec:.1f}s): <b>{prev_txt}</b>",
                log_note=f"{engine_tag} ({start_sec:.1f}s): {txt}",
            ),
            loop,
        )

    if not clip_wavs:
        return None

    synced_blocks = []
    for idx_s, (s_sec, s_dur, _, line_txt) in enumerate(clip_wavs, start=1):
        synced_blocks.append(f"{idx_s}\n{fmt_srt_ts(s_sec)} --> {fmt_srt_ts(s_sec + s_dur)}\n{line_txt}")
    synced_srt_out.write_text("\n\n".join(synced_blocks) + "\n", encoding="utf-8")

    final_total_len = max(video_duration_sec, clip_wavs[-1][0] + clip_wavs[-1][1] + 0.5, 2.0)
    inputs = ["-f", "lavfi", "-t", f"{final_total_len:.3f}", "-i", "anullsrc=r=44100:cl=stereo"]
    filter_parts = []
    mix_labels = ["[0:a]"]

    for idx_c, (start_sec, seg_dur, wpath, _) in enumerate(clip_wavs, start=1):
        inputs.extend(["-i", str(wpath)])
        delay_ms = max(0, int(round(start_sec * 1000)))
        lbl = f"[a{idx_c}]"
        filter_parts.append(
            f"[{idx_c}:a]atrim=duration={seg_dur:.3f},asetpts=PTS-STARTPTS,"
            f"adelay={delay_ms}|{delay_ms},apad=pad_dur={final_total_len:.3f}{lbl}"
        )
        mix_labels.append(lbl)

    mix_cmd = (
        ";".join(filter_parts)
        + f";{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:normalize=0,volume=1.25[aout]"
    )

    subprocess.run(
        [
            FFMPEG_BIN,
            "-y",
            *inputs,
            "-filter_complex",
            mix_cmd,
            "-map",
            "[aout]",
            "-t",
            f"{final_total_len:.3f}",
            "-c:a",
            "pcm_s16le",
            str(out_wav),
        ],
        check=True,
        timeout=max(600, int(final_total_len) * 10),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    return out_wav if out_wav.exists() else None
def _escape_drawtext(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("%", "\\%")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )


def burn_sub_watermark_and_tts(
    video_in: Path,
    srt_my: Path,
    tts_wav: Path | None,
    video_out: Path,
    brand_name: str,
) -> None:
    safe_brand = _escape_drawtext(brand_name.strip() or "MY STUDIO")
    filters_chain = [
        f"drawtext=text='{safe_brand}':fontsize=h*0.042:fontcolor=white@0.95:"
        f"box=1:boxcolor=0x111827@0.78:boxborderw=12:"
        f"x=(w-text_w)/2:y=h*0.14:enable='between(t,0,2.4)'",
        f"drawtext=text='{safe_brand}':fontsize=h*0.026:fontcolor=white@0.42:"
        f"box=1:boxcolor=0x000000@0.25:boxborderw=6:"
        f"x=w-text_w-24:y=22",
    ]

    if FONT_FILE and FONT_FILE.exists():
        ass_file = video_in.with_suffix(".ass")
        subprocess.run(
            [FFMPEG_BIN, "-y", "-i", str(srt_my), str(ass_file)],
            check=True,
            timeout=240,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        ass_lines = []
        for line in ass_file.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("Style: Default,"):
                parts = line.split(",")
                if len(parts) >= 23:
                    parts[1] = "Noto Sans Myanmar"
                    parts[2] = "20"
                    parts[16] = "2"
                    parts[17] = "1"
                    parts[18] = "2"
                    parts[21] = "28"
                    line = ",".join(parts)
            ass_lines.append(line)

        ass_file.write_text("\n".join(ass_lines), encoding="utf-8")
        fonts_dir = str(FONT_FILE.parent)
        ass_escaped = str(ass_file).replace("\\", "/").replace(":", "\\:")
        fonts_escaped = fonts_dir.replace("\\", "/").replace(":", "\\:")
        filters_chain.append(f"ass='{ass_escaped}':fontsdir='{fonts_escaped}'")

    vf_filter = ",".join(filters_chain)
    crf_val = os.getenv("VIDEO_CRF", "24")
    audio_br = os.getenv("AUDIO_BITRATE", "112k")

    if tts_wav and tts_wav.exists():
        cmd = [
            FFMPEG_BIN,
            "-y",
            "-i",
            str(video_in),
            "-i",
            str(tts_wav),
            "-vf",
            vf_filter,
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            str(crf_val),
            "-c:a",
            "aac",
            "-b:a",
            str(audio_br),
            "-shortest",
            "-movflags",
            "+faststart",
            str(video_out),
        ]
    else:
        cmd = [
            FFMPEG_BIN,
            "-y",
            "-i",
            str(video_in),
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=stereo",
            "-vf",
            vf_filter,
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            str(crf_val),
            "-c:a",
            "aac",
            "-b:a",
            str(audio_br),
            "-shortest",
            "-movflags",
            "+faststart",
            str(video_out),
        ]

    subprocess.run(cmd, check=True, timeout=7200)


async def send_video_with_eta(msg, out_mp4: Path, caption: str, ui: LiveUI) -> None:
    size_bytes = out_mp4.stat().st_size if out_mp4.exists() else 0
    size_mb = max(0.1, size_bytes / (1024 * 1024))
    est_total_sec = max(8.0, (size_mb * 1024 * 1024) / (192 * 1024))
    upload_start = time.time()
    eta_clock = time.strftime("%I:%M:%S %p", time.localtime(upload_start + est_total_sec))

    await ui.update(
        pct=93,
        detail=f"ဗီဒီယို ({size_mb:.1f} MB) ပြန်ပို့နေပါတယ်... ရောက်မယ့်အချိန် ~ <b>{eta_clock}</b>",
        log_note=f"ပို့နေဆဲ ({size_mb:.1f}MB) | ရောက်မည် ~ {eta_clock}",
        force=True,
    )

    async def _do_upload() -> None:
        fresh_req = HTTPXRequest(
            connect_timeout=120.0,
            read_timeout=900.0,
            write_timeout=900.0,
            pool_timeout=120.0,
        )
        for attempt in range(4):
            try:
                async with fresh_req:
                    with open(out_mp4, "rb") as vid_f:
                        await msg.reply_video(
                            video=vid_f,
                            caption=caption,
                            parse_mode="HTML",
                            supports_streaming=True,
                            read_timeout=900,
                            write_timeout=900,
                            connect_timeout=120,
                            pool_timeout=120,
                        )
                return
            except Exception as ex:
                if attempt == 3:
                    raise
                print(f"[Upload retry {attempt + 1}] {type(ex).__name__}: {ex}")
                await asyncio.sleep(5)

    task = asyncio.create_task(_do_upload())
    while not task.done():
        await asyncio.sleep(2.0)
        if task.done():
            break
        elapsed_up = time.time() - upload_start
        rem_sec = max(1, int(est_total_sec - elapsed_up))
        eta_now = time.strftime("%I:%M:%S %p", time.localtime(time.time() + rem_sec))
        cur_pct = min(99, 93 + int(min(1.0, elapsed_up / est_total_sec) * 6))
        await ui.update(
            pct=cur_pct,
            detail=f"ဗီဒီယို ပြန်ပို့နေဆဲ... ရောက်မယ့်အချိန် ~ <b>{eta_now}</b> ({fmt_elapsed(rem_sec)} ခန့်)",
            log_note=f"ရောက်မည် ~ {eta_now} ({fmt_elapsed(rem_sec)} ခန့်)",
        )

    await task


async def run_whisper_with_ui(whisper_prefix: Path, wav_16k: Path, ui: LiveUI) -> str:
    detected_lang = "auto"
    cmd = [
        str(WHISPER_CLI),
        "-m",
        str(WHISPER_MODEL),
        "-f",
        str(wav_16k),
        "-l",
        "auto",
        "-t",
        "4",
        "-osrt",
        "-of",
        str(whisper_prefix),
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )

    line_count = 0
    assert proc.stdout is not None
    while True:
        raw_line = await proc.stdout.readline()
        if not raw_line:
            break
        txt = raw_line.decode("utf-8", errors="replace").strip()
        if not txt:
            continue
        print(txt)

        m_lang = re.search(r"auto-detected language:\s*([a-zA-Z\-]+)", txt)
        if m_lang:
            detected_lang = m_lang.group(1)
            await ui.update(
                pct=32,
                meta_update={"Lang": detected_lang.upper()},
                detail=f"ဘာသာစကား သိရှိပြီ: <b>{detected_lang.upper()}</b>",
                log_note=f"Lang: {detected_lang.upper()}",
            )

        if txt.startswith("[") and "-->" in txt:
            line_count += 1
            raw_seg = re.sub(r"^\[[^\]]+\]\s*", "", txt).strip()
            snippet = raw_seg[:36]
            await ui.update(
                pct=min(46, 32 + line_count * 2),
                meta_update={"Lang": detected_lang.upper(), "Segs": str(line_count)},
                detail=f"ဖတ်နေဆဲ: <code>{snippet}</code>",
                log_note=f"#{line_count}: {raw_seg}",
            )

    rc = await proc.wait()
    if rc != 0:
        raise RuntimeError(f"whisper-cli exited with code {rc}")
    return detected_lang


async def handle_voice_sample(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return
    msg = update.message
    if not msg:
        return

    media_obj = msg.voice or msg.audio
    if not media_obj:
        return

    WORK_DIR.mkdir(parents=True, exist_ok=True)
    status_msg = await msg.reply_text("🎙️ <b>Clone လုပ်မယ့် Voice သိမ်းနေပါတယ်...</b>", parse_mode="HTML")
    ui = LiveUI(status_msg, brand_name=BRAND_NAME)

    tmp_raw = WORK_DIR / f"ref_raw_{media_obj.file_unique_id}"
    try:
        await ui.update(
            key="wav",
            pct=35,
            detail="Voice sample (၅ - ၁၀ စက္ကန့်) ဆွဲယူနေပါတယ်...",
            log_note="Voice sample ဆွဲယူနေပါတယ်...",
            force=True,
        )
        tg_file = await media_obj.get_file(read_timeout=300, write_timeout=300, connect_timeout=120, pool_timeout=120)
        await tg_file.download_to_drive(
            custom_path=str(tmp_raw),
            read_timeout=300,
            write_timeout=300,
            connect_timeout=120,
            pool_timeout=120,
        )

        saved_dur = await asyncio.to_thread(save_voice_sample_5_to_10s, tmp_raw, USER_VOICE_REF_FILE)
        await ui.update(
            key="tts",
            done_prev="wav",
            pct=100,
            meta_update={"Ref": f"{saved_dur:.1f}s"},
            detail=f"✅ Voice sample (<b>{saved_dur:.1f}s</b>) သိမ်းပြီးပါပြီ! အခု <b>ဗီဒီယို</b> ပို့လို့ရပါပြီ။",
            log_note=f"Voice ref saved ({saved_dur:.1f}s)",
            force=True,
        )
    except Exception as e:
        await ui.update(error=str(e), force=True)
    finally:
        if tmp_raw.exists():
            try:
                tmp_raw.unlink()
            except Exception:
                pass


async def handle_video(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return

    msg = update.message
    if not msg or not msg.video:
        return

    if not WHISPER_CLI.exists() or not WHISPER_MODEL.exists():
        await msg.reply_text(
            "❌ <code>whisper-cli</code> သို့မဟုတ် <code>ggml-base.bin</code> မတွေ့ပါ။ "
            "(Render free environment မှာ <code>WHISPER_CLI</code> / <code>FFMPEG</code> မရှိရင် Termux ဘက်မှာ run ပါ။)",
            parse_mode="HTML",
        )
        return

    WORK_DIR.mkdir(parents=True, exist_ok=True)
    status_msg = await msg.reply_text("⏳ <b>UI Dashboard စတင်နေပါတယ်...</b>", parse_mode="HTML")
    ui = LiveUI(status_msg, brand_name=BRAND_NAME)

    uid = msg.video.file_unique_id
    dur = float(msg.video.duration or 0)
    in_mp4 = WORK_DIR / f"{uid}_in.mp4"
    wav_16k = WORK_DIR / f"{uid}_16k.wav"
    whisper_prefix = WORK_DIR / f"{uid}_raw"
    raw_srt = Path(f"{whisper_prefix}.srt")
    mm_srt = WORK_DIR / f"{uid}_mm.srt"
    synced_srt = WORK_DIR / f"{uid}_synced.srt"
    tts_dir = WORK_DIR / f"{uid}_tts"
    tts_wav = WORK_DIR / f"{uid}_mm_tts.wav"
    out_mp4 = WORK_DIR / f"{uid}_mm_subbed.mp4"

    loop = asyncio.get_running_loop()

    try:
        await ui.update(
            key="dl",
            pct=10,
            meta_update={"Dur": f"{int(dur)}s" if dur else "N/A"},
            detail="Telegram မှ ဗီဒီယိုဖိုင်ကို ဒေါင်းလုဒ်ဆွဲနေပါတယ်...",
            log_note="ဗီဒီယို ဆွဲယူနေပါတယ်...",
            force=True,
        )
        tg_file = await msg.video.get_file(read_timeout=600, write_timeout=600, connect_timeout=120, pool_timeout=120)
        await tg_file.download_to_drive(
            custom_path=str(in_mp4),
            read_timeout=600,
            write_timeout=600,
            connect_timeout=120,
            pool_timeout=120,
        )

        if dur <= 0:
            dur = _probe_duration_sec(in_mp4)

        await ui.update(
            key="wav",
            done_prev="dl",
            pct=20,
            detail="FFmpeg ဖြင့် 16kHz mono WAV အသံဖိုင် ခွဲထုတ်နေပါတယ်...",
            log_note="အသံခွဲထုတ်နေပါတယ်...",
            force=True,
        )
        await asyncio.to_thread(
            subprocess.run,
            [
                FFMPEG_BIN,
                "-y",
                "-i",
                str(in_mp4),
                "-vn",
                "-ar",
                "16000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(wav_16k),
            ],
            check=True,
            timeout=1800,
        )

        await ui.update(
            key="stt",
            done_prev="wav",
            pct=28,
            detail="Whisper model ကို load လုပ်ပြီး စကားသံ ဖတ်နေပါတယ်...",
            log_note="Whisper စာသားဖတ်နေပါတယ်...",
            force=True,
        )
        detected_lang = await run_whisper_with_ui(whisper_prefix, wav_16k, ui)

        if not raw_srt.exists() or not raw_srt.read_text(encoding="utf-8", errors="replace").strip():
            await ui.update(
                pct=100,
                detail="⚠️ ဗီဒီယိုထဲမှာ ဖတ်လို့ရတဲ့ စကားပြောအသံ မတွေ့ပါဘူး။",
                log_note="စကားပြောအသံ မတွေ့ပါ",
                force=True,
            )
            return

        await ui.update(
            key="tr",
            done_prev="stt",
            pct=48,
            meta_update={"Lang": detected_lang.upper()},
            detail="စာတန်းစာကြောင်းများကို မြန်မာဘာသာ ပြန်နေပါတယ်...",
            log_note="မြန်မာဘာသာ ပြန်နေပါတယ်...",
            force=True,
        )
        mm_count = await asyncio.to_thread(translate_srt_sync, raw_srt, mm_srt, loop, ui)

        ref_audio = resolve_clone_ref(wav_16k if wav_16k.exists() else None)
        ref_tag = "USER_5_10S" if USER_VOICE_REF_FILE.exists() else "AUTO_REF"
        await ui.update(
            key="tts",
            done_prev="tr",
            pct=62,
            meta_update={"Subs": str(mm_count), "Ref": ref_tag},
            detail="F5 Voice Clone အစားထိုးနေပါတယ်...",
            log_note=f"F5 Clone ({ref_tag}) အသံထုတ်နေပါတယ်...",
            force=True,
        )
        final_tts_wav = await asyncio.to_thread(
            build_myanmar_tts_track, mm_srt, synced_srt, dur, tts_wav, tts_dir, ref_audio, loop, ui
        )
        sub_for_burn = synced_srt if synced_srt.exists() else mm_srt

        await ui.update(
            key="brand",
            done_prev="tts",
            pct=75,
            banner=True,
            detail=f"စာတန်းမထိုးခင် <b>{ui.brand_name}</b> Banner ကို ပြသနေပါတယ်...",
            log_note=f"Banner: {ui.brand_name}",
            force=True,
        )
        await asyncio.sleep(1.5)

        await ui.update(
            key="burn",
            done_prev="brand",
            pct=82,
            banner=True,
            detail=f"<b>{ui.brand_name}</b> Watermark + မြန်မာစာတန်း + F5 Voice Clone ပေါင်းနေပါတယ်...",
            log_note="စာတန်း + Watermark + F5 Clone ပေါင်းနေပါတယ်...",
            force=True,
        )
        await asyncio.to_thread(
            burn_sub_watermark_and_tts, in_mp4, sub_for_burn, final_tts_wav, out_mp4, ui.brand_name
        )

        await ui.update(
            key="up",
            done_prev="burn",
            pct=92,
            banner=False,
            detail="ပြီးစီးသော ဗီဒီယိုဖိုင်ကို Telegram ထဲ ပြန်ပို့နေပါတယ်...",
            log_note="ဗီဒီယို ပြန်ပို့နေပါတယ်...",
            force=True,
        )
        total_time = fmt_elapsed(time.time() - ui.start_ts)
        caption = (
            f"✅ <b>မြန်မာစာတန်း + F5 Voice Clone ဗီဒီယို</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🪪 <b>Creator:</b> <code>{ui.brand_name}</code>\n"
            f"🌐 <b>Source Lang:</b> <code>{detected_lang.upper()}</code>\n"
            f"🎭 <b>Audio:</b> <code>F5 Clone ({ref_tag})</code>\n"
            f"💬 <b>Subtitles:</b> <code>{mm_count} lines</code>\n"
            f"⏱️ <b>Total Time:</b> <code>{total_time}</code>"
        )
        await send_video_with_eta(msg, out_mp4, caption, ui)

        await ui.update(
            done_prev="up",
            pct=100,
            banner=False,
            detail=f"ပြီးစီးပါပြီ! စုစုပေါင်း <code>{total_time}</code> ကြာမြင့်ပါတယ်။",
            log_note=f"ပြီးစီးပါပြီ ({total_time})",
            force=True,
        )

        for p in (in_mp4, wav_16k, raw_srt, mm_srt, synced_srt, tts_wav, out_mp4, in_mp4.with_suffix(".ass")):
            if p.exists():
                p.unlink()
        if tts_dir.exists():
            for child in tts_dir.glob("*"):
                child.unlink()
            tts_dir.rmdir()

    except Exception as e:
        await ui.update(error=str(e), force=True)


def main() -> None:
    req = HTTPXRequest(
        connect_timeout=120.0,
        read_timeout=600.0,
        write_timeout=600.0,
        pool_timeout=120.0,
    )
    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .request(req)
        .get_updates_request(req)
        .build()
    )
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, handle_voice_sample))
    app.add_handler(MessageHandler(filters.VIDEO, handle_video))
    print(f"Bot running with creator tag: {BRAND_NAME}")
    app.run_polling(timeout=120)


if __name__ == "__main__":
    main()
