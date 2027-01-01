# -*- coding: utf-8 -*-
"""ساخت کلاینت rubpy از RUBIKA_SESSION (base64 از JSON [phone, auth, guid, agent, private_key])."""
import base64
import json
import logging
import sqlite3


class SessionError(ValueError):
    pass


def decode_session(value):
    if not value:
        raise SessionError("RUBIKA_SESSION تنظیم نشده")
    try:
        data = json.loads(base64.b64decode(value.strip()).decode("utf-8"))
    except Exception:
        raise SessionError("RUBIKA_SESSION معتبر نیست (باید base64 از یک لیست JSON باشد)")
    if not isinstance(data, list) or len(data) < 5 or not data[1] or not data[4]:
        raise SessionError("RUBIKA_SESSION باید [phone, auth, guid, agent, private_key] باشد")
    return data


def encode_from_sqlite(path):
    """تبدیل فایل سشن .rp به فرمت RUBIKA_SESSION (برای ساخت متغیر محیطی)."""
    row = sqlite3.connect(path).execute("select phone, auth, guid, agent, private_key from session").fetchone()
    if not row:
        raise SessionError("سشنی داخل فایل نیست")
    return base64.b64encode(json.dumps(list(row)).encode("utf-8")).decode("ascii")


def build_client(value):
    # لاگ rubpy اطلاعات سشن را در سطح INFO چاپ می‌کند؛ هرگز اجازه نده
    logging.getLogger("rubpy").setLevel(logging.WARNING)
    from rubpy import Client
    from rubpy.sessions import StringSession
    decode_session(value)  # اعتبارسنجی
    return Client(StringSession(value), max_retries=2, timeout=20)


if __name__ == "__main__":  # python session.py file.rp  → چاپ مقدار RUBIKA_SESSION
    import sys
    print(encode_from_sqlite(sys.argv[1]))
