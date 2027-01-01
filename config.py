# -*- coding: utf-8 -*-
"""تنظیمات از متغیرهای محیطی."""
import os


def _f(name, default):
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


def _i(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return int(default)


def _b(name, default="0"):
    return str(os.environ.get(name, default)).strip().lower() in ("1", "true", "yes", "on")


class Config:
    def __init__(self):
        self.session = os.environ.get("RUBIKA_SESSION", "").strip()
        if not self.session:
            sf = os.environ.get("RUBIKA_SESSION_FILE", "session.txt")
            if os.path.exists(sf):
                self.session = open(sf, encoding="utf-8").read().strip()
        if not self.session and os.environ.get("SESSION_KEY") and os.path.exists("session.enc"):
            import base64, hashlib
            from Crypto.Cipher import AES
            raw = base64.b64decode(open("session.enc").read().strip())
            k = hashlib.sha256(os.environ["SESSION_KEY"].strip().encode()).digest()
            c = AES.new(k, AES.MODE_GCM, nonce=raw[:12])
            self.session = c.decrypt_and_verify(raw[28:], raw[12:28]).decode().strip()
        self.port = _i("PORT", 8080)
        self.poll_interval = _f("POLL_INTERVAL", 3)
        self.data_file = os.environ.get("DATA_FILE", "data.json")
        self.db_in_saved = _b("DB_IN_SAVED", "1")
        self.name_clock = _b("NAME_CLOCK", "1")
        self.owner_name = os.environ.get("OWNER_NAME", "").strip()
        # فقط برای تست: اگر تنظیم شود ربات فقط این چت‌ها را می‌بیند (با کاما جدا)
        self.only_chats = {x.strip() for x in os.environ.get("ONLY_CHATS", "").split(",") if x.strip()}
        self.auto_clean_delay = _f("AUTO_CLEAN_DELAY", 1)
        self.ai_temperature = _f("AI_TEMPERATURE", 0.8)
        self.context_messages = _i("CONTEXT_MESSAGES", 15)
        self.ai_model = os.environ.get("AI_MODEL", "@cf/openai/gpt-oss-120b").strip()
        self.ai_reasoning = os.environ.get("AI_REASONING", "medium").strip()
        self.ai_trigger = os.environ.get("AI_TRIGGER", "ربات").strip() or "ربات"
        self.tz = os.environ.get("TZ_NAME", "Asia/Tehran")

    @staticmethod
    def providers():
        """CF_ACCOUNT_ID/CF_API_TOKEN و _2.._4 (تا _9 هم خوانده می‌شود)."""
        out, seen = [], set()
        for suf in [""] + [f"_{n}" for n in range(2, 10)]:
            acc = os.environ.get("CF_ACCOUNT_ID" + suf, "").strip()
            tok = os.environ.get("CF_API_TOKEN" + suf, "").strip()
            if acc and tok and (acc, tok) not in seen:
                seen.add((acc, tok))
                out.append({"name": f"حساب {len(out) + 1}", "acc": acc, "tok": tok,
                            "until": 0.0, "fails": 0, "calls": 0, "last_err": ""})
        return out
