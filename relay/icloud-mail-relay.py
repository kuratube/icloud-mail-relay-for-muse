#!/usr/bin/env python3
# icloud-mail-relay.py  (public release) - /move and /send (reply only), token auth
#
# Purpose:
#   Let Muse (on the same Tailscale network) read iCloud (@icloud.com) mail,
#   WITHOUT the app-specific password ever leaving this PC.
#
# How it works:
#   - This script listens ONLY on this PC's Tailscale IPv4 address
#     (100.64.0.0/10). It does not listen on the LAN or the internet.
#   - It logs in to iCloud Mail over IMAP (imap.mail.me.com:993, SSL)
#     with the app-specific password configured below, on this PC only.
#   - Reads are read-only: folders are opened read-only and bodies are
#     fetched with BODY.PEEK, so reading never marks mail as read.
#   - v2 adds POST /move for filing mail, restricted to an allowlist of
#     destination folders (Shopping, カード利用速報, カード利用速報/ペイディ,
#     ログイン通知, Trash). The caller must state the expected Message-ID;
#     if it does not match the message at that UID, nothing is moved.
#   - POST /send is for REPLIES only: the caller must identify the
#     original message (folder + uid + expected Message-ID) and the
#     recipient must be that message's sender. New-mail sending is not
#     supported. There is no permanent-delete endpoint.
#   - Every request must carry the shared RELAY_TOKEN (X-Relay-Token
#     header), so other devices on the same tailnet cannot use it.
#
# Setup:
#   1. Create an app-specific password for iCloud Mail:
#      https://account.apple.com -> Sign-In and Security ->
#      App-Specific Passwords -> generate one (name it e.g. "mail-relay").
#   2. Fill in EMAIL, APP_PASSWORD and RELAY_TOKEN below (on this PC's
#      copy only). RELAY_TOKEN is a long random string you invent; the
#      Muse-side helper must be configured with the same token.
#   3. Run:  python icloud-mail-relay.py
#   4. Keep this window open while you want Muse to read mail.
#      Close the window (or Ctrl+C) to stop.

import base64
import hmac
import email
import email.header
import email.policy
import email.utils
import imaplib
import json
import os
import re
import smtplib
import socket
import ssl
import sys
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

EMAIL = "PASTE_YOUR_ICLOUD_ADDRESS"
APP_PASSWORD = "PASTE_YOUR_APP_SPECIFIC_PASSWORD"
# Long random string shared with the Muse-side helper. Generate one with:
#   python -c "import secrets; print(secrets.token_urlsafe(32))"
RELAY_TOKEN = "PASTE_A_LONG_RANDOM_TOKEN"
PORT = 23375

# Folders that POST /move is allowed to file mail into. Edit to taste;
# keep this list as small as you can.
ALLOWED_DESTS = {"Shopping", "カード利用速報", "カード利用速報/ペイディ", "ログイン通知", "Trash"}

IMAP_HOST = os.environ.get("IMAP_HOST", "imap.mail.me.com")
IMAP_PORT = int(os.environ.get("IMAP_PORT", "993"))
SMTP_HOST = os.environ.get("SMTP_HOST", "smtp.mail.me.com")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
MAX_BODY_CHARS = 20000


def find_tailscale_ip():
    candidates = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            candidates.add(info[4][0])
    except OSError:
        pass
    for ip in sorted(candidates):
        parts = ip.split(".")
        if len(parts) == 4 and parts[0] == "100" and 64 <= int(parts[1]) <= 127:
            return ip
    return None


def decode_header(value):
    if not value:
        return ""
    try:
        return str(email.header.make_header(email.header.decode_header(value)))
    except Exception:
        return value


def imap_connect():
    ctx = ssl.create_default_context()
    conn = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, ssl_context=ctx, timeout=30)
    conn.login(EMAIL, APP_PASSWORD)
    return conn


def quote(value):
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def search_messages(params):
    folder = params.get("folder", "INBOX")
    limit = max(1, min(int(params.get("limit", 20)), 100))
    criteria = []
    if params.get("unseen"):
        criteria.append("UNSEEN")
    days = params.get("days")
    if days:
        since = datetime.now(timezone.utc) - timedelta(days=int(days))
        criteria.append("SINCE " + since.strftime("%d-%b-%Y"))
    if params.get("from"):
        criteria.append("FROM " + quote(str(params["from"])))
    if params.get("subject"):
        criteria.append("SUBJECT " + quote(str(params["subject"])))
    if params.get("text"):
        criteria.append("TEXT " + quote(str(params["text"])))
    if not criteria:
        criteria.append("ALL")

    conn = imap_connect()
    try:
        status, _ = conn.select(quote(folder), readonly=True)
        if status != "OK":
            raise RuntimeError(f"cannot open folder {folder!r}")
        status, data = conn.uid("SEARCH", None, *criteria)
        if status != "OK":
            raise RuntimeError("search failed")
        uids = data[0].split()
        uids = uids[-limit:][::-1]  # newest first
        items = []
        for uid in uids:
            status, msg_data = conn.uid(
                "FETCH", uid, "(FLAGS BODY.PEEK[HEADER.FIELDS (DATE FROM SUBJECT MESSAGE-ID)])"
            )
            if status != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                continue
            raw = msg_data[0][1]
            headers = email.message_from_bytes(raw, policy=email.policy.default)
            flags = ""
            meta = msg_data[0][0].decode("utf-8", "replace")
            m = re.search(r"FLAGS \(([^)]*)\)", meta)
            if m:
                flags = m.group(1)
            items.append(
                {
                    "uid": uid.decode(),
                    "folder": folder,
                    "date": str(headers.get("Date", "")),
                    "from": decode_header(str(headers.get("From", ""))),
                    "subject": decode_header(str(headers.get("Subject", ""))),
                    "seen": "\\Seen" in flags,
                    "message_id": str(headers.get("Message-ID", "")).strip(),
                }
            )
        return {"folder": folder, "count": len(items), "items": items}
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def fetch_message(params):
    folder = params.get("folder", "INBOX")
    uid = str(params["uid"])
    conn = imap_connect()
    try:
        status, _ = conn.select(quote(folder), readonly=True)
        if status != "OK":
            raise RuntimeError(f"cannot open folder {folder!r}")
        status, msg_data = conn.uid("FETCH", uid, "(BODY.PEEK[])")
        if status != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
            raise RuntimeError(f"message uid {uid} not found in {folder!r}")
        msg = email.message_from_bytes(msg_data[0][1], policy=email.policy.default)
        body = ""
        attachments = []
        if msg.is_multipart():
            for part in msg.walk():
                ctype = part.get_content_type()
                disposition = str(part.get("Content-Disposition") or "")
                if "attachment" in disposition:
                    payload = part.get_payload(decode=True) or b""
                    attachments.append(
                        {"filename": part.get_filename() or "", "size": len(payload)}
                    )
                elif ctype == "text/plain" and not body:
                    body = part.get_content()
                elif ctype == "text/html" and not body:
                    html = part.get_content()
                    body = re.sub(r"<[^>]+>", " ", html)
                    body = re.sub(r"\s+", " ", body).strip()
        else:
            try:
                body = msg.get_content()
            except Exception:
                payload = msg.get_payload(decode=True) or b""
                body = payload.decode("utf-8", "replace")
        if len(body) > MAX_BODY_CHARS:
            body = body[:MAX_BODY_CHARS] + "\n...[truncated]"
        return {
            "uid": uid,
            "folder": folder,
            "date": str(msg.get("Date", "")),
            "from": decode_header(str(msg.get("From", ""))),
            "to": decode_header(str(msg.get("To", ""))),
            "subject": decode_header(str(msg.get("Subject", ""))),
            "body": body,
            "attachments": attachments,
        }
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def list_folders():
    conn = imap_connect()
    try:
        status, data = conn.list()
        if status != "OK":
            raise RuntimeError("list failed")
        folders = []
        for line in data:
            text = line.decode("utf-8", "replace") if isinstance(line, bytes) else str(line)
            m = re.search(r'"([^"]*)"\s*$', text)
            name = m.group(1) if m else text.rsplit(" ", 1)[-1]
            folders.append(name)
        return {"folders": folders, "folders_decoded": [utf7_decode(f) for f in folders]}
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def utf7_encode(text):
    """Encode a folder name as IMAP modified UTF-7."""
    out = []
    buf = []
    def flush():
        if buf:
            raw = "".join(buf).encode("utf-16-be")
            out.append("&" + base64.b64encode(raw).decode().rstrip("=").replace("/", ",") + "-")
            buf.clear()
    for ch in text:
        if 0x20 <= ord(ch) <= 0x7e and ch != "&":
            flush()
            out.append(ch)
        elif ch == "&":
            flush()
            out.append("&-")
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def utf7_decode(text):
    out = []
    i = 0
    while i < len(text):
        if text[i] == "&":
            j = text.find("-", i)
            if j == -1:
                out.append(text[i:])
                break
            chunk = text[i + 1:j]
            if chunk == "":
                out.append("&")
            else:
                raw = base64.b64decode(chunk.replace(",", "/") + "=" * (-len(chunk) % 4))
                out.append(raw.decode("utf-16-be"))
            i = j + 1
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def move_message(params):
    folder = params.get("folder", "INBOX")
    uid = str(params["uid"])
    dest = str(params["dest"])
    expect_mid = str(params.get("expect_message_id") or "").strip()
    if dest not in ALLOWED_DESTS:
        raise ValueError(f"destination not allowed: {dest!r}")
    if not expect_mid:
        raise ValueError("expect_message_id is required")
    conn = imap_connect()
    try:
        # Create destination if missing (allowlisted names only).
        status, _ = conn.select(quote(utf7_encode(dest)), readonly=True)
        if status != "OK":
            status, _ = conn.create(quote(utf7_encode(dest)))
            if status != "OK":
                raise RuntimeError(f"cannot create folder {dest!r}")
        status, _ = conn.select(quote(folder), readonly=False)
        if status != "OK":
            raise RuntimeError(f"cannot open folder {folder!r}")
        status, msg_data = conn.uid(
            "FETCH", uid, "(FLAGS BODY.PEEK[HEADER.FIELDS (MESSAGE-ID FROM SUBJECT DATE)])"
        )
        if status != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
            raise RuntimeError(f"message uid {uid} not found in {folder!r}")
        headers = email.message_from_bytes(msg_data[0][1], policy=email.policy.default)
        actual_mid = str(headers.get("Message-ID", "")).strip()
        if actual_mid != expect_mid:
            return {"moved": False, "reason": "message-id mismatch",
                    "actual_message_id": actual_mid,
                    "from": decode_header(str(headers.get("From", ""))),
                    "subject": decode_header(str(headers.get("Subject", "")))}
        dest_enc = quote(utf7_encode(dest))
        status, _ = conn.uid("MOVE", uid, dest_enc)
        method = "MOVE"
        if status != "OK":
            # Fallback: COPY + flag deleted + UID EXPUNGE (this UID only).
            status, _ = conn.uid("COPY", uid, dest_enc)
            if status != "OK":
                raise RuntimeError("COPY to destination failed")
            conn.uid("STORE", uid, "+FLAGS", "(\\Deleted)")
            status, _ = conn.uid("EXPUNGE", uid)
            method = "COPY+UID EXPUNGE" if status == "OK" else "COPY only (original flagged deleted, not expunged)"
        return {"moved": True, "method": method, "folder": folder, "uid": uid,
                "dest": dest,
                "from": decode_header(str(headers.get("From", ""))),
                "subject": decode_header(str(headers.get("Subject", "")))}
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def send_reply(params):
    """Send a reply via iCloud SMTP. Reply-only: recipient must be the
    sender of the identified original message."""
    folder = params.get("folder", "INBOX")
    uid = str(params["uid"])
    expect_mid = str(params.get("expect_message_id") or "").strip()
    to_addr = str(params["to"]).strip()
    subject = str(params["subject"])
    body = str(params["body"])
    if not expect_mid:
        raise ValueError("expect_message_id is required")
    conn = imap_connect()
    try:
        status, _ = conn.select(quote(folder), readonly=True)
        if status != "OK":
            raise RuntimeError(f"cannot open folder {folder!r}")
        status, msg_data = conn.uid(
            "FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID FROM SUBJECT REFERENCES)])"
        )
        if status != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
            raise RuntimeError(f"message uid {uid} not found in {folder!r}")
        headers = email.message_from_bytes(msg_data[0][1], policy=email.policy.default)
        actual_mid = str(headers.get("Message-ID", "")).strip()
        if actual_mid != expect_mid:
            return {"sent": False, "reason": "message-id mismatch"}
        orig_from = email.utils.parseaddr(str(headers.get("From", "")))[1]
        if to_addr.lower() != orig_from.lower():
            return {"sent": False, "reason": "recipient is not the original sender",
                    "original_sender": orig_from}
        refs = str(headers.get("References", "")).strip()
        references = (refs + " " + actual_mid).strip() if refs else actual_mid
    finally:
        try:
            conn.logout()
        except Exception:
            pass
    msg = email.message.EmailMessage()
    msg["From"] = EMAIL
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["In-Reply-To"] = actual_mid
    msg["References"] = references
    msg.set_content(body)
    ctx = ssl.create_default_context()
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30) as smtp:
        smtp.starttls(context=ctx)
        smtp.login(EMAIL, APP_PASSWORD)
        smtp.send_message(msg)
    return {"sent": True, "to": to_addr, "subject": subject}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        given = self.headers.get("X-Relay-Token") or ""
        return hmac.compare_digest(given, RELAY_TOKEN)

    def do_GET(self):
        if not self._authorized():
            self._send_json(401, {"error": "unauthorized"})
            return
        if self.path == "/healthz":
            self._send_json(200, {"ok": True})
            print(f"{datetime.now():%H:%M:%S} GET /healthz", flush=True)
        elif self.path == "/folders":
            self._handle(list_folders, "GET /folders")
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self):
        if not self._authorized():
            self._send_json(401, {"error": "unauthorized"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            params = json.loads(raw.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            self._send_json(400, {"error": "invalid JSON"})
            return
        if self.path == "/search":
            self._handle(lambda: search_messages(params), "POST /search")
        elif self.path == "/fetch":
            self._handle(lambda: fetch_message(params), "POST /fetch")
        elif self.path == "/move":
            self._handle(lambda: move_message(params), "POST /move")
        elif self.path == "/send":
            self._handle(lambda: send_reply(params), "POST /send")
        else:
            self._send_json(404, {"error": "not found"})

    def _handle(self, fn, label):
        try:
            result = fn()
            self._send_json(200, result)
            print(f"{datetime.now():%H:%M:%S} {label} -> ok", flush=True)
        except imaplib.IMAP4.error as e:
            self._send_json(502, {"error": f"IMAP error: {e}"})
            print(f"{datetime.now():%H:%M:%S} {label} -> IMAP error", flush=True)
        except Exception as e:
            self._send_json(500, {"error": str(e)})
            print(f"{datetime.now():%H:%M:%S} {label} -> error: {e}", flush=True)


def main():
    email_addr = os.environ.get("ICLOUD_EMAIL", EMAIL)
    password = os.environ.get("ICLOUD_APP_PASSWORD", APP_PASSWORD)
    globals()["EMAIL"] = email_addr
    globals()["APP_PASSWORD"] = password
    token = os.environ.get("ICLOUD_RELAY_TOKEN", RELAY_TOKEN)
    globals()["RELAY_TOKEN"] = token
    if not email_addr or email_addr.startswith("PASTE_") or password.startswith("PASTE_"):
        print("EMAIL / APP_PASSWORD are not set. Edit the top of this script.")
        return 1
    if not token or token.startswith("PASTE_") or len(token) < 24:
        print("RELAY_TOKEN is not set (or too short). Set a long random token")
        print('at the top of this script:  python -c "import secrets; print(secrets.token_urlsafe(32))"')
        return 1
    bind = os.environ.get("RELAY_BIND") or find_tailscale_ip()
    if not bind:
        print("Tailscale IPv4 address not found. Is Tailscale running and connected?")
        return 1
    server = ThreadingHTTPServer((bind, PORT), Handler)
    print(f"iCloud mail relay listening on http://{bind}:{PORT}  (Tailscale only)")
    print(f"Tell Muse this address: {bind}:{PORT}")
    print("Close this window or press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
