import asyncio
import json
import os
import re
import subprocess
import time
from pathlib import Path

import nest_asyncio
import requests
from deep_translator import GoogleTranslator
from requests.adapters import HTTPAdapter
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.request import HTTPXRequest
from urllib3.util.retry import Retry

nest_asyncio.apply()

BOT_TOKEN = os.getenv("BOT_TOKEN", "9157268564:AAEut23gaL2KoK4QhLtMm6x1TWQmYPMjPtA").strip()
ALLOWED_USER_ID = int(os.getenv("ALLOWED_USER_ID", "0"))
BRAND_NAME = os.getenv("BRAND_NAME", "MY STUDIO").strip()
FORCE_CHANNEL = os.getenv("FORCE_CHANNEL", "@termuxrun").strip()
FORCE_CHANNEL_URL = os.getenv("FORCE_CHANNEL_URL", "https://t.me/termuxrun").strip()

ELEVENLABS_API_KEY = os.getenv(
    "ELEVENLABS_API_KEY",
    "sk_f8bd9d8354d6badd82462c37172d27fc5a10c99be92891ab",
).strip()
ELEVENLABS_VOICE_ID = os.getenv("ELEVENLABS_VOICE_ID", "XrExE9yKIg1WjnnlVkGX").strip()
ELEVENLABS_MODEL_ID = os.getenv("ELEVENLABS_MODEL_ID", "eleven_v4").strip()

VOICE_PRESETS: dict[str, tuple[str, str]] = {
    "matilda": ("Matilda (Soft / Clear)", "XrExE9yKIg1WjnnlVkGX"),
    "rachel": ("Rachel (Calm / Narration)", "21m00Tcm4TlvDq8ikWAM"),
    "adam": ("Adam (Deep / Male)", "pNInz6obpgDQGcFmaJgB"),
    "charlotte": ("Charlotte (Expressive)", "XB0fDUnXU5powFXDhCwa"),
    "josh": ("Josh (Storyteller)", "TxGEqnHWrfWFTfGW9XjX"),
}

WORK_DIR = Path.home() / "mm_sub_work"
USER_PREFS_FILE = WORK_DIR / "user_voice_prefs.json"
USER_MODEL_FILE = WORK_DIR / "user_model_prefs.json"
WHISPER_CLI = Path.home() / "whisper.cpp/build/bin/whisper-cli"
WHISPER_MODELS_DIR = Path.home() / "whisper.cpp/models"
HF_WHISPER_BASE_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main"
FONT_FILE = Path("/system/fonts/NotoSansMyanmar-Regular.otf")

# key: (label, filename, lang_code, size_hint, description)
WHISPER_PRESETS: dict[str, tuple[str, str, str, str, str]] = {
    "tiny_en": (
        "Tiny.en (~75MB • Ultra Fast)",
        "ggml-tiny.en.bin",
        "en",
        "~75 MB",
        "အမြန်ဆုံး (စက္ကန့်ပိုင်း) • EN သီးသန့်",
    ),
    "tiny": (
        "Tiny (~75MB • Multi)",
        "ggml-tiny.bin",
        "auto",
        "~75 MB",
        "အမြန်ဆုံး • ဘာသာစုံ ဖတ်မယ်",
    ),
    "base_en": (
        "Base.en (~142MB • Fast EN)",
        "ggml-base.en.bin",
        "en",
        "~142 MB",
        "မြန်ပြီး စာလုံးပေါင်း ပိုမှန်မယ် • EN သီးသန့်",
    ),
    "base": (
        "Base (~142MB • Multi)",
        "ggml-base.bin",
        "auto",
        "~142 MB",
        "မြန်မယ် • ဘာသာစုံ အသင့်အတင့်ကောင်း",
    ),
    "small_en": (
        "Small.en (~466MB • Pro EN)",
        "ggml-small.en.bin",
        "en",
        "~466 MB",
        "မြန် + Accuracy ကောင်း • EN ဦးစားပေး",
    ),
    "small": (
        "Small (~466MB • Balanced)",
        "ggml-small.bin",
        "auto",
        "~466 MB",
        "မြန် + ဘာသာစုံ စာတန်းထိုးကောင်း",
    ),
    "medium_q5": (
        "Medium Q5 (~539MB • High)",
        "ggml-medium-q5_0.bin",
        "auto",
        "~539 MB",
        "အသံမပီတာတွေပါ တိတိကျကျ ဖတ်ပေးမယ်",
    ),
    "turbo_auto": (
        "Large-v3-Turbo Q5 (~574MB • Max)",
        "ggml-large-v3-turbo-q5_0.bin",
        "auto",
        "~574 MB",
        "Accuracy အကောင်းဆုံး • စာတန်းထိုး အချိန်ပိုကြာမယ်",
    ),
}

ACTIVE_DOWNLOADS: set[str] = set()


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


def load_json_dict(path: Path) -> dict[str, str]:
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
        except Exception:
            pass
    return {}


def save_json_dict(path: Path, data: dict[str, str]) -> None:
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


USER_VOICE_PREFS: dict[str, str] = load_json_dict(USER_PREFS_FILE)
USER_MODEL_PREFS: dict[str, str] = load_json_dict(USER_MODEL_FILE)


def get_voice_id_for_user(user_id: int | None) -> str:
    if user_id is not None:
        chosen = USER_VOICE_PREFS.get(str(user_id))
        if chosen:
            return chosen
    return ELEVENLABS_VOICE_ID


def get_voice_label(voice_id: str) -> str:
    for _, (label, vid) in VOICE_PRESETS.items():
        if vid == voice_id:
            return label
    return f"Custom ({voice_id[:10]}…)"


def set_voice_for_user(user_id: int, voice_id: str) -> None:
    USER_VOICE_PREFS[str(user_id)] = voice_id.strip()
    save_json_dict(USER_PREFS_FILE, USER_VOICE_PREFS)


def get_model_key_for_user(user_id: int | None) -> str:
    if user_id is not None:
        chosen = USER_MODEL_PREFS.get(str(user_id))
        if chosen in WHISPER_PRESETS:
            return chosen
    return "turbo_auto"


def get_model_config(user_id: int | None) -> tuple[str, str, Path, str, str, str]:
    mkey = get_model_key_for_user(user_id)
    label, fname, lang_code, size_hint, desc = WHISPER_PRESETS[mkey]
    mpath = WHISPER_MODELS_DIR / fname
    return mkey, label, mpath, lang_code, size_hint, desc


def set_model_for_user(user_id: int, model_key: str) -> None:
    if model_key in WHISPER_PRESETS:
        USER_MODEL_PREFS[str(user_id)] = model_key
        save_json_dict(USER_MODEL_FILE, USER_MODEL_PREFS)


def is_model_ready(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 10 * 1024 * 1024


def is_allowed(update: Update) -> bool:
    if ALLOWED_USER_ID == 0:
        return True
    return bool(update.effective_user and update.effective_user.id == ALLOWED_USER_ID)
def _channel_chat_id() -> str | int | None:
    if not FORCE_CHANNEL:
        return None
    ch = FORCE_CHANNEL.strip()
    if ch.startswith("-100") or ch.lstrip("-").isdigit():
        try:
            return int(ch)
        except ValueError:
            return ch
    if not ch.startswith("@"):
        return f"@{ch}"
    return ch


def _channel_join_url() -> str | None:
    if FORCE_CHANNEL_URL:
        return FORCE_CHANNEL_URL
    ch = FORCE_CHANNEL.strip()
    if ch.startswith("@"):
        return f"https://t.me/{ch[1:]}"
    if ch and not ch.startswith("-"):
        return f"https://t.me/{ch}"
    return None


async def is_channel_joined(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    target = _channel_chat_id()
    if not target:
        return True
    try:
        member = await context.bot.get_chat_member(chat_id=target, user_id=user_id)
        return member.status in ("member", "administrator", "creator", "owner")
    except Exception:
        return False


def build_join_keyboard() -> InlineKeyboardMarkup | None:
    rows: list[list[InlineKeyboardButton]] = []
    url = _channel_join_url()
    if url:
        rows.append([InlineKeyboardButton("📢 Channel Join မည်", url=url)])
    rows.append([InlineKeyboardButton("✅ Join ပြီးပါပြီ (ပြန်စစ်မယ်)", callback_data="check_join")])
    return InlineKeyboardMarkup(rows) if rows else None


def esc_html(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


async def ensure_joined_or_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not FORCE_CHANNEL:
        return True
    user = update.effective_user
    if not user:
        return False
    if await is_channel_joined(user.id, context):
        return True

    text = (
        "<code>┌──[ ACCESS LOCKED // CHANNEL GATE ]──┐</code>\n"
        f"<code>│ CREATOR  : {esc_html(BRAND_NAME)}</code>\n"
        f"<code>│ TARGET   : {esc_html(FORCE_CHANNEL)}</code>\n"
        "<code>│ STATUS   : JOIN REQUIRED</code>\n"
        "<code>└────────────────────────────────────┘</code>\n"
        "🔒 အောက်ပါ Channel ကို Join ပြီး <b>«Join ပြီးပါပြီ»</b> နှိပ်ပါ။"
    )
    kb = build_join_keyboard()
    if update.callback_query:
        try:
            await update.callback_query.answer("Channel မ Join ရသေးပါ!", show_alert=True)
        except Exception:
            pass
        try:
            await update.callback_query.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
        except Exception:
            await update.callback_query.message.reply_text(text, parse_mode="HTML", reply_markup=kb)
    elif update.message:
        await update.message.reply_text(text, parse_mode="HTML", reply_markup=kb)
    return False


def build_voice_keyboard(active_voice_id: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for key, (label, vid) in VOICE_PRESETS.items():
        prefix = "⚡ " if vid == active_voice_id else "◈ "
        rows.append([InlineKeyboardButton(f"{prefix}{label}", callback_data=f"set_voice:{key}")])
    rows.append([InlineKeyboardButton("🎛️ Custom Voice ID ထည့်မည်", callback_data="custom_voice_prompt")])
    rows.append([InlineKeyboardButton("🔙 Main Console", callback_data="open_home")])
    return InlineKeyboardMarkup(rows)


def build_model_keyboard(active_model_key: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for key, (label, fname, _, _, _) in WHISPER_PRESETS.items():
        ready = is_model_ready(WHISPER_MODELS_DIR / fname)
        if key == active_model_key and ready:
            badge = "✅ "
        elif ready:
            badge = "📦 "
        else:
            badge = "⬇️ "
        rows.append([InlineKeyboardButton(f"{badge}{label}", callback_data=f"set_model:{key}")])
    rows.append([InlineKeyboardButton("🔙 Main Console", callback_data="open_home")])
    return InlineKeyboardMarkup(rows)


def build_home_keyboard() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton("🧠 Model ရွေးရန် (/model)", callback_data="open_model"),
            InlineKeyboardButton("🎙️ အသံရွေးရန် (/voice)", callback_data="open_voice"),
        ],
        [InlineKeyboardButton("📊 System Probe", callback_data="open_status")],
    ]
    url = _channel_join_url()
    if url:
        rows.append([InlineKeyboardButton("📢 Official Channel", url=url)])
    return InlineKeyboardMarkup(rows)


def render_home_card(user_id: int | None) -> str:
    vid = get_voice_id_for_user(user_id)
    vlabel = esc_html(get_voice_label(vid))
    _, mlabel, mpath, lang_code, _, mdesc = get_model_config(user_id)
    ch_line = esc_html(FORCE_CHANNEL) if FORCE_CHANNEL else "OPEN"
    file_ok = "READY" if is_model_ready(mpath) else "AUTO-DL"
    return (
        "<code>╔══════════════════════════════════╗</code>\n"
        f"<code>║  ☠ {esc_html(BRAND_NAME)} // OPS CONSOLE   ║</code>\n"
        "<code>╚══════════════════════════════════╝</code>\n"
        "<code>[SYS] MODEL  :: </code>" + f"<b>{esc_html(mlabel)}</b> (<code>{file_ok}</code>)\n"
        "<code>[SYS] LANG   :: </code>" + f"<code>{esc_html(lang_code.upper())}</code> • <i>{esc_html(mdesc)}</i>\n"
        "<code>[SYS] VOICE  :: </code>" + f"<b>{vlabel}</b>\n"
        "<code>[SYS] GATE   :: </code>" + f"<code>{ch_line}</code>\n"
        "<code>────────────────────────────────────</code>\n"
        "<code>❯ ဗီဒီယိုဖိုင် ပို့လိုက်ပါ — Live Log ဖြင့် အလုပ်လုပ်ပါမည် █</code>"
    )


def render_voice_card(user_id: int | None) -> str:
    vid = get_voice_id_for_user(user_id)
    vlabel = esc_html(get_voice_label(vid))
    return (
        "<code>┌──[ ELEVENLABS VOICE MATRIX ]──────┐</code>\n"
        f"<code>│ ACTIVE : {vlabel}</code>\n"
        f"<code>│ ID     : {esc_html(vid)}</code>\n"
        f"<code>│ MODEL  : {esc_html(ELEVENLABS_MODEL_ID)}</code>\n"
        "<code>└────────────────────────────────────┘</code>\n"
        "<code>❯ အသံရွေးပါ (သို့) /voice &lt;Voice_ID&gt; ရိုက်ထည့်ပါ █</code>"
    )


def render_model_card(user_id: int | None) -> str:
    _, mlabel, mpath, lang_code, _, mdesc = get_model_config(user_id)
    status_txt = "✅ Ready (အသုံးပြုနိုင်ပြီ)" if is_model_ready(mpath) else "⬇️ ရွေးလိုက်တာနဲ့ Auto Download ဆွဲပါမယ်"
    lines = [
        "<code>┌──[ WHISPER STT MODEL MATRIX ]─────┐</code>",
        f"<code>│ ACTIVE : {esc_html(mlabel)}</code>",
        f"<code>│ FILE   : {esc_html(mpath.name)}</code>",
        f"<code>│ LANG   : {esc_html(lang_code.upper())}</code>",
        "<code>└────────────────────────────────────┘</code>",
        f"📌 <b>Status:</b> {status_txt}",
        f"💡 <b>Info:</b> <i>{esc_html(mdesc)}</i>",
        "━━━━━━━━━━━━━━━━━━━━",
        "📦 = ဖိုင်ရှိပြီးသား  |  ⬇️ = နှိပ်ရင် Auto Download ဆွဲမယ်",
        "<code>❯ ကြိုက်နှစ်သက်ရာ Model ကို နှိပ်ရွေးပါ █</code>",
    ]
    return "\n".join(lines)


def fmt_elapsed(sec: float) -> str:
    sec = max(0, int(sec))
    m, s = divmod(sec, 60)
    return f"{m}m {s:02d}s" if m else f"{s}s"


def make_bar(pct: int, width: int = 14) -> str:
    pct = max(0, min(100, pct))
    filled = round((pct / 100) * width)
    return "█" * filled + "░" * (width - filled)


async def download_whisper_model_with_ui(
    msg,
    user_id: int,
    model_key: str,
    loop: asyncio.AbstractEventLoop,
) -> bool:
    label, fname, lang_code, size_hint, desc = WHISPER_PRESETS[model_key]
    WHISPER_MODELS_DIR.mkdir(parents=True, exist_ok=True)
    dest = WHISPER_MODELS_DIR / fname
    tmp_dest = WHISPER_MODELS_DIR / f"{fname}.part"
    url = f"{HF_WHISPER_BASE_URL}/{fname}"

    if fname in ACTIVE_DOWNLOADS:
        try:
            await msg.edit_text(
                f"⏳ <code>{esc_html(fname)}</code> ကို လက်ရှိ Download ဆွဲနေဆဲဖြစ်ပါတယ်... ခဏစောင့်ပါ။",
                parse_mode="HTML",
            )
        except Exception:
            pass
        return False

    ACTIVE_DOWNLOADS.add(fname)
    start_ts = time.time()
    progress_state = {"done_bytes": 0, "total_bytes": 0, "err": None, "finished": False}

    def _worker() -> None:
        try:
            with requests.get(url, stream=True, timeout=(20, 120), allow_redirects=True) as r:
                r.raise_for_status()
                total = int(r.headers.get("Content-Length") or 0)
                progress_state["total_bytes"] = total
                downloaded = 0
                with open(tmp_dest, "wb") as f:
                    for chunk in r.iter_content(chunk_size=1024 * 256):
                        if not chunk:
                            continue
                        f.write(chunk)
                        downloaded += len(chunk)
                        progress_state["done_bytes"] = downloaded
            if tmp_dest.exists() and tmp_dest.stat().st_size > 10 * 1024 * 1024:
                tmp_dest.replace(dest)
            else:
                raise RuntimeError("Downloaded file incomplete or too small.")
        except Exception as ex:
            progress_state["err"] = str(ex)
            if tmp_dest.exists():
                try:
                    tmp_dest.unlink()
                except Exception:
                    pass
        finally:
            progress_state["finished"] = True

    dl_task = asyncio.create_task(asyncio.to_thread(_worker))
    spin_frames = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
    tick = 0

    while not dl_task.done():
        tick += 1
        spin = spin_frames[tick % len(spin_frames)]
        done_b = progress_state["done_bytes"]
        tot_b = progress_state["total_bytes"]
        done_mb = done_b / (1024 * 1024)
        tot_mb = tot_b / (1024 * 1024) if tot_b > 0 else 0.0
        pct = int((done_b / tot_b) * 100) if tot_b > 0 else min(95, tick * 4)
        bar = make_bar(pct)
        elapsed = fmt_elapsed(time.time() - start_ts)
        speed_mb = done_mb / max(0.5, time.time() - start_ts)
        size_line = f"{done_mb:.1f} / {tot_mb:.1f} MB" if tot_mb > 0 else f"{done_mb:.1f} MB ({size_hint})"

        text = (
            "<code>╔══════════════════════════════════╗</code>\n"
            f"<code>║ {spin} DOWNLOADING WHISPER MODEL     ║</code>\n"
            "<code>╚══════════════════════════════════╝</code>\n"
            f"📦 <b>Model:</b> <code>{esc_html(fname)}</code>\n"
            f"<code>[{bar}] {pct:>3}%  ⏱ {elapsed}</code>\n"
            f"📥 <b>Size:</b> <code>{size_line}</code> • <code>{speed_mb:.2f} MB/s</code>\n"
            "<code>────────────────────────────────────</code>\n"
            "<code>❯ HuggingFace မှ ဒေါင်းလုဒ်ဆွဲနေပါတယ်... █</code>"
        )
        try:
            await msg.edit_text(text, parse_mode="HTML")
        except Exception:
            pass
        await asyncio.sleep(1.5)

    await dl_task
    ACTIVE_DOWNLOADS.discard(fname)

    if progress_state["err"] or not is_model_ready(dest):
        err_msg = progress_state["err"] or "Unknown download error"
        try:
            await msg.edit_text(
                f"❌ <b>Model Download မအောင်မြင်ပါ</b>\n"
                f"📦 <code>{esc_html(fname)}</code>\n"
                f"🚨 <code>{esc_html(err_msg[:220])}</code>",
                parse_mode="HTML",
                reply_markup=build_model_keyboard(get_model_key_for_user(user_id)),
            )
        except Exception:
            pass
        return False

    set_model_for_user(user_id, model_key)
    total_dur = fmt_elapsed(time.time() - start_ts)
    final_mb = dest.stat().st_size / (1024 * 1024)
    done_text = (
        "<code>╔══════════════════════════════════╗</code>\n"
        "<code>║ ✅ MODEL DOWNLOADED &amp; READY!     ║</code>\n"
        "<code>╚══════════════════════════════════╝</code>\n"
        f"🧠 <b>Active Model:</b> <code>{esc_html(label)}</code>\n"
        f"📦 <b>File:</b> <code>{esc_html(fname)}</code> (<code>{final_mb:.1f} MB</code>)\n"
        f"🌐 <b>Language Mode:</b> <code>{esc_html(lang_code.upper())}</code>\n"
        f"⏱️ <b>Download Time:</b> <code>{total_dur}</code>\n"
        f"💡 <i>{esc_html(desc)}</i>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "✅ <b>ရပါပြီ!</b> အခုပဲ ဗီဒီယိုဖိုင် ပို့ပြီး စတင်သုံးနိုင်ပါပြီ။"
    )
    try:
        await msg.edit_text(done_text, parse_mode="HTML", reply_markup=build_model_keyboard(model_key))
    except Exception:
        pass
    return True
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
    SPINNER = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
    PULSE = ["⚡", "◈", "◉", "◎", "❖"]
    CURSOR = ["█", "▓", "▒", "░"]

    def __init__(self, msg, brand_name: str = BRAND_NAME, max_logs: int = 16):
        self.msg = msg
        self.brand_name = brand_name.strip() or "MY STUDIO"
        self.max_logs = max_logs
        self.start_ts = time.time()
        self.last_edit_ts = 0.0
        self.tick = 0
        self.pct = 3
        self.tag = "BOOT"
        self.detail = "System initialization..."
        self.meta: dict[str, str] = {}
        self.error_text: str | None = None
        self.banner_active = False
        self.logs: list[str] = []
        self._last_log = ""
        self.add_log("BOOT", "Console daemon စတင်နေပါတယ်...")

    def add_log(self, tag: str, text: str) -> None:
        clean = re.sub(r"<[^>]+>", "", text).strip()
        if not clean:
            return
        entry_key = f"{tag}:{clean}"
        if entry_key == self._last_log:
            return
        self._last_log = entry_key
        stamp = fmt_elapsed(time.time() - self.start_ts)
        glyph = self.PULSE[self.tick % len(self.PULSE)]
        safe_tag = re.sub(r"[^A-Z0-9_/-]", "", tag.upper())[:8] or "SYS"
        self.logs.append(f"{glyph} [{stamp}] [{safe_tag:<7}] {clean[:52]}")
        if len(self.logs) > self.max_logs:
            self.logs = self.logs[-self.max_logs :]

    def render(self) -> str:
        elapsed = fmt_elapsed(time.time() - self.start_ts)
        bar = make_bar(self.pct)
        spin = self.SPINNER[self.tick % len(self.SPINNER)]
        cur = self.CURSOR[self.tick % len(self.CURSOR)]
        safe_brand = esc_html(self.brand_name)

        header = (
            f"<code>╔══════════════════════════════════╗</code>\n"
            f"<code>║ {spin} {safe_brand} // LIVE LOG SHELL  ║</code>\n"
            f"<code>╚══════════════════════════════════╝</code>\n"
            f"<code>[{bar}] {self.pct:>3}%  ⏱ {elapsed}</code>"
        )

        if self.meta:
            meta_str = " | ".join(f"{esc_html(k)}={esc_html(v)}" for k, v in self.meta.items())
            header += f"\n<code>◈ {meta_str}</code>"

        if self.banner_active:
            header += (
                f"\n<code>┌──[ BRAND INJECT // {safe_brand} ]──┐</code>\n"
                f"<code>│ ⚡ INTRO &amp; WATERMARK READY       │</code>\n"
                f"<code>└────────────────────────────────────┘</code>"
            )

        log_lines = [f"<code>{esc_html(item)}</code>" for item in self.logs]
        if self.error_text:
            log_lines.append(f"<code>✖ [ERR!   ] {esc_html(self.error_text[:120])}</code>")
        else:
            log_lines.append(f"<code>❯ [{self.tag:<7}] {esc_html(self.detail[:46])} {cur}</code>")

        return header + "\n<code>────────────────────────────────────</code>\n" + "\n".join(log_lines)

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
        log_tag: str | None = None,
        force: bool = False,
    ) -> None:
        self.tick += 1
        if key:
            self.tag = key.upper()
        if pct is not None:
            self.pct = pct
        if detail is not None:
            self.detail = detail
        if meta_update:
            self.meta.update(meta_update)
        if error is not None:
            self.error_text = error
            self.add_log("ERROR", error)
        if banner is not None:
            self.banner_active = banner

        active_tag = log_tag or self.tag
        if log_note:
            self.add_log(active_tag, log_note)
        elif detail:
            self.add_log(active_tag, detail)

        now = time.time()
        if not force and (now - self.last_edit_ts) < 1.1:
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


def translate_with_backoff(
    text: str,
    cache: dict[str, str],
    loop: asyncio.AbstractEventLoop | None = None,
    ui: LiveUI | None = None,
) -> str:
    if text in cache:
        if ui and loop:
            asyncio.run_coroutine_threadsafe(
                ui.update(log_tag="CACHE", log_note=f"Cache hit: {cache[text][:36]}"),
                loop,
            )
        return cache[text]

    providers = [
        ("google_gtx", _tr_gtx_direct),
        ("deep_google", _tr_deep_google),
        ("mymemory", _tr_mymemory),
    ]

    for attempt in range(3):
        for name, fn in providers:
            try:
                if ui and loop:
                    asyncio.run_coroutine_threadsafe(
                        ui.update(log_tag="XLATE", log_note=f"[{name}] '{text[:24]}' ပြန်နေသည်..."),
                        loop,
                    )
                out = fn(text)
                if out and out.strip() != text.strip():
                    translated = out.strip()
                    cache[text] = translated
                    time.sleep(1.5)
                    return translated
            except Exception as ex:
                print(f"[{name} attempt {attempt + 1}] {ex}")
                if ui and loop:
                    asyncio.run_coroutine_threadsafe(
                        ui.update(log_tag="RETRY", log_note=f"{name} fail -> next provider"),
                        loop,
                    )
        wait_sec = 3 * (attempt + 1)
        print(f"[Translate fallback wait {wait_sec}s]")
        if ui and loop:
            asyncio.run_coroutine_threadsafe(
                ui.update(log_tag="WAIT", log_note=f"Backoff sleep {wait_sec}s..."),
                loop,
            )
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

    asyncio.run_coroutine_threadsafe(
        ui.update(log_tag="XLATE", log_note=f"SRT block {len(blocks)} ခုကို စစ်ဆေးနေသည်..."),
        loop,
    )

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
                asyncio.run_coroutine_threadsafe(
                    ui.update(log_tag="SKIP", log_note=f"ထပ်နေသောစာ #{idx} ကျော်လိုက်ပြီ"),
                    loop,
                )
                continue
        else:
            prev_norm = norm
            repeat_count = 0

        mm_text = translate_with_backoff(src_text, cache, loop, ui)
        print(f"[SRT #{idx}] {src_text}  -->  {mm_text}")
        out_blocks.append(f"{idx}\n{ts}\n{mm_text}")

        sub_pct = 48 + int((i / total_blocks) * 14)
        preview_src = src_text[:20] + ("…" if len(src_text) > 20 else "")
        preview_mm = mm_text[:22] + ("…" if len(mm_text) > 22 else "")
        asyncio.run_coroutine_threadsafe(
            ui.update(
                pct=sub_pct,
                meta_update={"Lines": f"{len(out_blocks)}/{total_blocks}"},
                detail=f"#{idx}: {preview_src} → {preview_mm}",
                log_note=f"#{idx} MM: {mm_text}",
                log_tag="XLATE",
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


def _probe_duration_sec(media_path: Path) -> float:
    try:
        out = subprocess.check_output(
            [
                "ffprobe",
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


def _synth_elevenlabs_sync(
    text: str,
    out_mp3: Path,
    voice_id: str = ELEVENLABS_VOICE_ID,
    model_id: str = ELEVENLABS_MODEL_ID,
    previous_text: str | None = None,
    next_text: str | None = None,
) -> bool:
    if not ELEVENLABS_API_KEY or not voice_id:
        raise RuntimeError("ELEVENLABS_API_KEY သို့မဟုတ် ELEVENLABS_VOICE_ID မရှိပါ။")

    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
    headers = {
        "xi-api-key": ELEVENLABS_API_KEY,
        "Content-Type": "application/json",
        "Accept": "audio/mpeg",
    }
    payload = {
        "text": text,
        "model_id": model_id,
        "apply_text_normalization": "auto",
        "voice_settings": {
            "stability": 0.50,
            "similarity_boost": 0.75,
        },
    }
    if previous_text:
        payload["previous_text"] = previous_text[-250:]
    if next_text:
        payload["next_text"] = next_text[:250]

    last_err = ""
    for attempt in range(2):
        try:
            r = HTTP_SESSION.post(url, headers=headers, json=payload, timeout=(15, 90))
            if r.status_code == 200 and r.content and len(r.content) > 200:
                out_mp3.write_bytes(r.content)
                return True
            last_err = f"ElevenLabs HTTP {r.status_code}: {r.text[:180]}"
            print(f"[{last_err}]")
        except Exception as ex:
            last_err = str(ex)
            print(f"[ElevenLabs attempt {attempt + 1} failed] {ex}")
            time.sleep(1.5)

    raise RuntimeError(last_err or "ElevenLabs audio generation failed.")


def _apply_atempo_chain(in_wav: Path, out_wav: Path, tempo: float) -> None:
    if tempo <= 1.01:
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(in_wav), "-c:a", "copy", str(out_wav)],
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
            "ffmpeg",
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
    loop: asyncio.AbstractEventLoop,
    ui: LiveUI,
    voice_id: str = ELEVENLABS_VOICE_ID,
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
        mp3_path = tts_work_dir / f"seg_{i:03d}_11labs.mp3"
        raw_wav = tts_work_dir / f"seg_{i:03d}_raw.wav"

        asyncio.run_coroutine_threadsafe(
            ui.update(
                log_tag="11LABS",
                log_note=f"seg_{i:03d} -> POST /v1/text-to-speech ({voice_id[:8]})",
            ),
            loop,
        )

        prev_txt = entries[i - 2][2] if i >= 2 else None
        next_txt = entries[i][2] if i < total_entries else None
        _synth_elevenlabs_sync(
            txt,
            mp3_path,
            voice_id,
            ELEVENLABS_MODEL_ID,
            previous_text=prev_txt,
            next_text=next_txt,
        )

        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(mp3_path),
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
        tempo_note = ""
        if dur > target_slot * 1.05:
            tempo = min(1.5, dur / target_slot)
            spd_wav = tts_work_dir / f"seg_{i:03d}_spd.wav"
            _apply_atempo_chain(raw_wav, spd_wav, tempo)
            use_wav = spd_wav
            dur = _probe_duration_sec(use_wav)
            tempo_note = f" [atempo {tempo:.2f}x]"

        actual_dur = max(0.5, min(dur, max_avail))
        clip_wavs.append((start_sec, actual_dur, use_wav, txt))
        cursor_sec = start_sec + actual_dur + 0.04

        pct = 62 + int((i / total_entries) * 10)
        prev_txt = txt[:24] + ("…" if len(txt) > 24 else "")
        asyncio.run_coroutine_threadsafe(
            ui.update(
                pct=pct,
                meta_update={"TTS": f"{len(clip_wavs)}/{total_entries}", "Voice": voice_id[:8]},
                detail=f"@{start_sec:.1f}s ({actual_dur:.1f}s){tempo_note}: {prev_txt}",
                log_note=f"seg_{i:03d} @{start_sec:.1f}s{tempo_note}: {txt}",
                log_tag="TTS_SYNC",
            ),
            loop,
        )

    if not clip_wavs:
        return None

    asyncio.run_coroutine_threadsafe(
        ui.update(log_tag="SRT_MAP", log_note=f"Synced SRT {len(clip_wavs)} lines ရေးသားနေသည်..."),
        loop,
    )
    synced_blocks = []
    for idx_s, (s_sec, s_dur, _, line_txt) in enumerate(clip_wavs, start=1):
        synced_blocks.append(f"{idx_s}\n{fmt_srt_ts(s_sec)} --> {fmt_srt_ts(s_sec + s_dur)}\n{line_txt}")
    synced_srt_out.write_text("\n\n".join(synced_blocks) + "\n", encoding="utf-8")

    asyncio.run_coroutine_threadsafe(
        ui.update(log_tag="MIXER", log_note=f"Audio tracks {len(clip_wavs)} ခုကို adelay+amix ပေါင်းနေသည်..."),
        loop,
    )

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
            "ffmpeg",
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
    loop: asyncio.AbstractEventLoop | None = None,
    ui: LiveUI | None = None,
) -> None:
    if ui and loop:
        asyncio.run_coroutine_threadsafe(
            ui.update(log_tag="ASS_GEN", log_note="SRT -> ASS subtitle format ပြောင်းနေသည်..."),
            loop,
        )

    ass_file = video_in.with_suffix(".ass")
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(srt_my), str(ass_file)],
        check=True,
        timeout=240,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    if ui and loop:
        asyncio.run_coroutine_threadsafe(
            ui.update(log_tag="STYLE", log_note="Noto Sans Myanmar style & margin patch ထည့်နေသည်..."),
            loop,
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
    safe_brand = _escape_drawtext(brand_name.strip() or "MY STUDIO")

    intro_name = (
        f"drawtext=text='{safe_brand}':fontsize=h*0.042:fontcolor=white@0.95:"
        f"box=1:boxcolor=0x111827@0.78:boxborderw=12:"
        f"x=(w-text_w)/2:y=h*0.14:enable='between(t,0,2.4)'"
    )
    corner_wm = (
        f"drawtext=text='{safe_brand}':fontsize=h*0.026:fontcolor=white@0.42:"
        f"box=1:boxcolor=0x000000@0.25:boxborderw=6:"
        f"x=w-text_w-24:y=22"
    )
    sub_flt = f"ass='{ass_escaped}':fontsdir='{fonts_escaped}'"
    vf_filter = f"{intro_name},{corner_wm},{sub_flt}"

    if ui and loop:
        asyncio.run_coroutine_threadsafe(
            ui.update(log_tag="X264", log_note="libx264 + AAC muxing စတင်နေသည်..."),
            loop,
        )

    if tts_wav and tts_wav.exists():
        cmd = [
            "ffmpeg",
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
            "23",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-shortest",
            "-movflags",
            "+faststart",
            str(video_out),
        ]
    else:
        cmd = [
            "ffmpeg",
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
            "23",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-shortest",
            "-movflags",
            "+faststart",
            str(video_out),
        ]

    subprocess.run(cmd, check=True, timeout=7200)
```[span_5](start_span)[span_5](end_span)

---```python
async def send_video_with_eta(msg, out_mp4: Path, caption: str, ui: LiveUI) -> None:
    size_bytes = out_mp4.stat().st_size if out_mp4.exists() else 0
    size_mb = max(0.1, size_bytes / (1024 * 1024))
    est_total_sec = max(6.0, (size_mb * 1024 * 1024) / (256 * 1024))
    upload_start = time.time()
    eta_clock = time.strftime("%I:%M:%S %p", time.localtime(upload_start + est_total_sec))

    await ui.update(
        pct=93,
        log_tag="UPLINK",
        meta_update={"Size": f"{size_mb:.1f}MB"},
        detail=f"Payload {size_mb:.1f} MB -> ETA ~ {eta_clock}",
        log_note=f"TX start ({size_mb:.1f}MB) | ETA ~ {eta_clock}",
        force=True,
    )

    async def _do_upload() -> None:
        for attempt in range(3):
            try:
                with open(out_mp4, "rb") as vid_f:
                    await msg.reply_video(
                        video=vid_f,
                        caption=caption,
                        parse_mode="HTML",
                        supports_streaming=True,
                        read_timeout=600,
                        write_timeout=600,
                        connect_timeout=120,
                        pool_timeout=120,
                    )
                return
            except Exception as ex:
                if attempt == 2:
                    raise
                print(f"[Upload retry {attempt + 1}] {ex}")
                await ui.update(log_tag="RETRY", log_note=f"TX retry #{attempt + 1}...", force=True)
                await asyncio.sleep(3)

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
            log_tag="UPLINK",
            detail=f"Uploading... ETA ~ {eta_now} ({fmt_elapsed(rem_sec)})",
            log_note=f"TX stream | ETA ~ {eta_now} (-{fmt_elapsed(rem_sec)})",
        )

    await task


async def run_whisper_with_ui(
    whisper_prefix: Path,
    wav_16k: Path,
    model_path: Path,
    lang_code: str,
    ui: LiveUI,
) -> str:
    detected_lang = lang_code if lang_code != "auto" else "auto"
    cmd = [
        str(WHISPER_CLI),
        "-m",
        str(model_path),
        "-f",
        str(wav_16k),
        "-l",
        lang_code,
        "-t",
        "4",
        "-osrt",
        "-of",
        str(whisper_prefix),
    ]
    await ui.update(
        log_tag="WHISPER",
        log_note=f"Exec whisper-cli (lang={lang_code}, model={model_path.name[:20]})",
        force=True,
    )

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
                log_tag="LANG_ID",
                meta_update={"Lang": detected_lang.upper()},
                detail=f"Detected lang: {detected_lang.upper()}",
                log_note=f"Language locked -> {detected_lang.upper()}",
            )

        if txt.startswith("[") and "-->" in txt:
            line_count += 1
            ts_match = re.match(r"^\[([^\]]+)\]", txt)
            ts_short = ts_match.group(1)[:17] if ts_match else f"#{line_count}"
            raw_seg = re.sub(r"^\[[^\]]+\]\s*", "", txt).strip()
            snippet = raw_seg[:34]
            await ui.update(
                pct=min(46, 32 + line_count * 2),
                log_tag="STT_SEG",
                meta_update={"Lang": detected_lang.upper(), "Segs": str(line_count)},
                detail=f"{ts_short}: {snippet}",
                log_note=f"seg#{line_count} [{ts_short}]: {raw_seg}",
            )

rc = await proc.wait()
    if rc != 0:
        raise RuntimeError(f"whisper-cli exited with code {rc}")
    return detected_lang


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update) or not update.message:
        return
    if not await ensure_joined_or_prompt(update, context):
        return
    uid = update.effective_user.id if update.effective_user else None
    await update.message.reply_text(
        render_home_card(uid),
        parse_mode="HTML",
        reply_markup=build_home_keyboard(),
    )


async def cmd_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update) or not update.message:
        return
    if not await ensure_joined_or_prompt(update, context):
        return
    user = update.effective_user
    if context.args and user:
        raw_arg = context.args[0].strip()
        chosen_id = VOICE_PRESETS[raw_arg.lower()][1] if raw_arg.lower() in VOICE_PRESETS else raw_arg
        set_voice_for_user(user.id, chosen_id)
        await update.message.reply_text(
            f"✅ <code>[VOICE_SET]</code> <b>{esc_html(get_voice_label(chosen_id))}</b> → <code>{esc_html(chosen_id)}</code>",
            parse_mode="HTML",
            reply_markup=build_voice_keyboard(chosen_id),
        )
        return

    uid = user.id if user else None
    await update.message.reply_text(
        render_voice_card(uid),
        parse_mode="HTML",
        reply_markup=build_voice_keyboard(get_voice_id_for_user(uid)),
    )


async def cmd_model(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update) or not update.message:
        return
    if not await ensure_joined_or_prompt(update, context):
        return
    uid = update.effective_user.id if update.effective_user else None
    await update.message.reply_text(
        render_model_card(uid),
        parse_mode="HTML",
        reply_markup=build_model_keyboard(get_model_key_for_user(uid)),
    )


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return
    query = update.callback_query
    if not query or not query.message:
        return
    user = query.from_user
    data = query.data or ""

    if data == "check_join":
        if await ensure_joined_or_prompt(update, context):
            await query.answer("Channel Join verified!")
            try:
                await query.message.edit_text(
                    render_home_card(user.id if user else None),
                    parse_mode="HTML",
                    reply_markup=build_home_keyboard(),
                )
            except Exception:
                pass
        return

    if not await ensure_joined_or_prompt(update, context):
        return

    if data == "open_home":
        await query.answer()
        try:
            await query.message.edit_text(
                render_home_card(user.id if user else None),
                parse_mode="HTML",
                reply_markup=build_home_keyboard(),
            )
        except Exception:
            pass
    elif data == "open_model":
        await query.answer()
        uid = user.id if user else None
        try:
            await query.message.edit_text(
                render_model_card(uid),
                parse_mode="HTML",
                reply_markup=build_model_keyboard(get_model_key_for_user(uid)),
            )
        except Exception:
            pass
    elif data == "open_voice":
        await query.answer()
        vid = get_voice_id_for_user(user.id if user else None)
        try:
            await query.message.edit_text(
                render_voice_card(user.id if user else None),
                parse_mode="HTML",
                reply_markup=build_voice_keyboard(vid),
            )
        except Exception:
            pass
    elif data == "open_status":
        await query.answer()
        vid = get_voice_id_for_user(user.id if user else None)
        _, mlabel, mpath, lang_code, _, _ = get_model_config(user.id if user else None)
        txt = (
            "<code>┌──[ SYSTEM PROBE ]──────────────────┐</code>\n"
            f"<code>│ CREATOR : {esc_html(BRAND_NAME)}</code>\n"
            f"<code>│ MODEL   : {esc_html(mlabel)} ({esc_html(lang_code.upper())})</code>\n"
            f"<code>│ M-FILE  : {'ONLINE' if is_model_ready(mpath) else 'AUTO-DL'}</code>\n"
            f"<code>│ VOICE   : {esc_html(get_voice_label(vid))}</code>\n"
            f"<code>│ CLI     : {'ONLINE' if WHISPER_CLI.exists() else 'OFFLINE'}</code>\n"
            f"<code>│ FONT    : {'ONLINE' if FONT_FILE.exists() else 'OFFLINE'}</code>\n"
            "<code>└────────────────────────────────────┘</code>"
        )
        try:
            await query.message.edit_text(txt, parse_mode="HTML", reply_markup=build_home_keyboard())
        except Exception:
            pass
    elif data == "custom_voice_prompt":
        await query.answer()
        await query.message.reply_text(
            "<code>❯ /voice &lt;YOUR_ELEVENLABS_VOICE_ID&gt;</code>",
            parse_mode="HTML",
        )
    elif data.startswith("set_voice:"):
        preset_key = data.split(":", 1)[1]
        if preset_key in VOICE_PRESETS and user:
            label, vid = VOICE_PRESETS[preset_key]
            set_voice_for_user(user.id, vid)
            await query.answer(f"Voice locked: {label}")
            try:
                await query.message.edit_text(
                    render_voice_card(user.id),
                    parse_mode="HTML",
                    reply_markup=build_voice_keyboard(vid),
                )
            except Exception:
                pass
    elif data.startswith("set_model:"):
        model_key = data.split(":", 1)[1]
        if model_key in WHISPER_PRESETS and user:
            label, fname, _, _, _ = WHISPER_PRESETS[model_key]
            mpath = WHISPER_MODELS_DIR / fname
            if is_model_ready(mpath):
                set_model_for_user(user.id, model_key)
                await query.answer(f"✅ ရပါပြီ: {label}")
                try:
                    await query.message.edit_text(
                        render_model_card(user.id),
                        parse_mode="HTML",
                        reply_markup=build_model_keyboard(model_key),
                    )
                except Exception:
                    pass
            else:
                await query.answer(f"⬇️ {fname} ကို Download စတင်ဆွဲနေပါပြီ...")
                loop = asyncio.get_running_loop()
                asyncio.create_task(download_whisper_model_with_ui(query.message, user.id, model_key, loop))


async def handle_video(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return

    msg = update.message
    if not msg or not msg.video:
        return

    if not await ensure_joined_or_prompt(update, context):
        return

    if not WHISPER_CLI.exists():
        await msg.reply_text("❌ <code>whisper-cli</code> မတွေ့ပါ။", parse_mode="HTML")
        return

    if not FONT_FILE.exists():
        await msg.reply_text(f"❌ Font ဖိုင် မတွေ့ပါ: <code>{FONT_FILE}</code>", parse_mode="HTML")
        return

    uid_user = update.effective_user.id if update.effective_user else None
    mkey, active_model_label, active_model_path, active_lang_code, _, _ = get_model_config(uid_user)

    if not is_model_ready(active_model_path):
        if uid_user is None:
            return
        dl_msg = await msg.reply_text(
            f"⬇️ <code>{esc_html(active_model_path.name)}</code> မရှိသေးပါသဖြင့် အလိုအလျောက် Download ဆွဲနေပါတယ်...",
            parse_mode="HTML",
        )
        ok = await download_whisper_model_with_ui(dl_msg, uid_user, mkey, asyncio.get_running_loop())
        if not ok or not is_model_ready(active_model_path):
            return

    active_voice_id = get_voice_id_for_user(uid_user)
    active_voice_label = get_voice_label(active_voice_id)

    WORK_DIR.mkdir(parents=True, exist_ok=True)
    status_msg = await msg.reply_text("<code>⚡ [BOOT] Live Log Console တက်လာနေပါတယ်...</code>", parse_mode="HTML")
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
        model_short = active_model_path.name.replace("ggml-", "").replace(".bin", "")[:14]
        await ui.update(
            key="NET_DL",
            pct=10,
            meta_update={
                "Dur": f"{int(dur)}s" if dur else "N/A",
                "Model": model_short,
                "Voice": active_voice_label.split(" ")[0],
            },
            detail=f"Pulling video stream ({uid})...",
            log_note=f"Model={active_model_path.name} ({active_lang_code}) | GET {in_mp4.name}",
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
                log_tag="PROBE",
                meta_update={"Dur": f"{int(dur)}s"},
                log_note=f"ffprobe duration detected: {dur:.1f}s",
                force=True,
            )

        await ui.update(
            key="FFMPEG",
            pct=20,
            detail="Extracting 16kHz mono PCM WAV...",
            log_note="ffmpeg -vn -ar 16000 -ac 1 -c:a pcm_s16le",
            force=True,
        )
        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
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
        wav_kb = wav_16k.stat().st_size // 1024 if wav_16k.exists() else 0
        await ui.update(
            key="WHISPER",
            pct=28,
            log_note=f"WAV ready ({wav_kb} KB) -> {active_model_path.name} [{active_lang_code}]",
            detail=f"Loading {active_model_path.name}...",
            force=True,
        )
        detected_lang = await run_whisper_with_ui(whisper_prefix, wav_16k, active_model_path, active_lang_code, ui)

        if not raw_srt.exists() or not raw_srt.read_text(encoding="utf-8", errors="replace").strip():
            await ui.update(
                pct=100,
                log_tag="NULL_VOX",
                detail="No speech detected in audio stream.",
                log_note="ဗီဒီယိုထဲမှာ ဖတ်လို့ရတဲ့ စကားသံ မတွေ့ပါ",
                force=True,
            )
            return

        await ui.update(
            key="XLATE",
            pct=48,
            meta_update={"Lang": detected_lang.upper()},
            detail="Translating segments -> Burmese (my)...",
            log_note=f"Translate pipeline started ({detected_lang.upper()} -> MY)",
            force=True,
        )
        mm_count = await asyncio.to_thread(translate_srt_sync, raw_srt, mm_srt, loop, ui)

        await ui.update(
            key="11LABS",
            pct=62,
            meta_update={"Subs": str(mm_count), "Voice": active_voice_id[:8]},
            detail=f"Synthesizing {mm_count} lines ({active_voice_label})...",
            log_note=f"ElevenLabs {ELEVENLABS_MODEL_ID} init [{active_voice_id}]",
            force=True,
        )
        final_tts_wav = await asyncio.to_thread(
            build_myanmar_tts_track, mm_srt, synced_srt, dur, tts_wav, tts_dir, loop, ui, active_voice_id
        )
        sub_for_burn = synced_srt if synced_srt.exists() else mm_srt

        await ui.update(
            key="BRAND",
            pct=75,
            banner=True,
            detail=f"Injecting {ui.brand_name} intro & corner tag...",
            log_note=f"Watermark & intro hook armed: {ui.brand_name}",
            force=True,
        )
        await asyncio.sleep(1.5)

        await ui.update(
            key="RENDER",
            pct=82,
            banner=True,
            detail="Burning ASS subtitles + watermark + TTS audio...",
            log_note="Video filtergraph compile & encode start",
            force=True,
        )
        await asyncio.to_thread(
            burn_sub_watermark_and_tts, in_mp4, sub_for_burn, final_tts_wav, out_mp4, ui.brand_name, loop, ui
        )

        await ui.update(
            key="UPLINK",
            pct=92,
            banner=False,
            detail="Preparing final video payload...",
            log_note=f"Render complete -> {out_mp4.name}",
            force=True,
        )
        total_time = fmt_elapsed(time.time() - ui.start_ts)
        caption = (
            f"✅ <b>မြန်မာစာတန်း + ElevenLabs v4 ဗီဒီယို</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🪪 <b>Creator:</b> <code>{esc_html(ui.brand_name)}</code>\n"
            f"🧠 <b>STT Model:</b> <code>{esc_html(active_model_label)}</code>\n"
            f"🌐 <b>Source Lang:</b> <code>{esc_html(detected_lang.upper())}</code>\n"
            f"🎙️ <b>Voice:</b> <code>{esc_html(active_voice_label)}</code>\n"
            f"🆔 <b>Model / ID:</b> <code>{esc_html(ELEVENLABS_MODEL_ID)} / {esc_html(active_voice_id)}</code>\n"
            f"💬 <b>Subtitles:</b> <code>{mm_count} lines</code>\n"
            f"⏱️ <b>Total Time:</b> <code>{total_time}</code>"
        )
        await send_video_with_eta(msg, out_mp4, caption, ui)

        await ui.update(
            pct=100,
            banner=False,
            log_tag="CLEANUP",
            log_note="Temp cache files wipe & unlink...",
            force=True,
        )

        for p in (in_mp4, wav_16k, raw_srt, mm_srt, synced_srt, tts_wav, out_mp4, in_mp4.with_suffix(".ass")):
            if p.exists():
                p.unlink()
        if tts_dir.exists():
            for child in tts_dir.glob("*"):
                child.unlink()
            tts_dir.rmdir()

        await ui.update(
            pct=100,
            banner=False,
            log_tag="DONE",
            detail=f"All tasks completed in {total_time}.",
            log_note=f"Mission complete ({total_time}) ✓",
            force=True,
        )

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
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("model", cmd_model))
    app.add_handler(CommandHandler("voice", cmd_voice))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.VIDEO, handle_video))
    print(f"Bot running | Creator: {BRAND_NAME} | Model: {ELEVENLABS_MODEL_ID} | Default Voice: {ELEVENLABS_VOICE_ID}")
    app.run_polling(timeout=120)


if __name__ == "__main__":
    main()
```[span_6](start_span)[span_6](end_span)

---

### Copy ကူးထည့်တဲ့အခါ သတိပြုရန်
* အပိုင်း (၁) ကနေ (၅) အထိ ကြားမှာ လိုင်းလွတ် (blank line) ဒါမှမဟုတ် စာသားအပိုတွေ မပါအောင် အစဉ်လိုက် ပေါင်းထည့်ပါ[span_7](start_span)[span_7](end_span)။
* `IndentationError` ဖြစ်ခဲ့တဲ့ `download_whisper_model_with_ui` ထဲက `while not dl_task.done():` loop ကိုလည်း အပိုင်း (၂) ထဲမှာ indentation မှန်အောင် ပြန်ညှိပေးထားပါတယ်[span_8](start_span)[span_8](end_span)။