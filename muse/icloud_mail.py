#!/usr/bin/env python3
"""Client for the iCloud mail relay on your Windows PC.

The relay (icloud-mail-relay.py) listens only on the PC's Tailscale address
and holds the iCloud app-specific password locally on that PC. This helper
reaches it through Muse's Tailscale tunnel proxy; no password exists here.
Reads never mark mail as read. `move` files one message into an
allowlisted destination folder (Shopping / カード利用速報 /
カード利用速報/ペイディ / ログイン通知 / Trash) and requires the expected
Message-ID from a prior search, so a stale UID cannot move the wrong mail.

Usage:
  icloud_mail.py healthz
  icloud_mail.py folders
  icloud_mail.py search '<json>'   e.g. '{"days":7,"limit":20}'
                                        '{"from":"example","unseen":true}'
                                        '{"folder":"INBOX","subject":"請求"}'
  icloud_mail.py fetch '<json>'    e.g. '{"folder":"INBOX","uid":"12345"}'
  icloud_mail.py move '<json>'     e.g. '{"folder":"INBOX","uid":"12345",
                                        "dest":"Shopping",
                                        "expect_message_id":"<abc@example>"}'
  icloud_mail.py send '<json>'     reply only; recipient must be the
                                   original sender. e.g.
                                   '{"folder":"INBOX","uid":"12345",
                                     "expect_message_id":"<abc@example>",
                                     "to":"sender@example.com",
                                     "subject":"Re: ...","body":"..."}'
"""
import json
import os
import sys
import urllib.request

# Set these in the environment, or edit the defaults:
#   ICLOUD_RELAY_URL    e.g. http://100.x.x.x:23375  (the PC's Tailscale IP)
#   ICLOUD_RELAY_TOKEN  the same token set in the relay script on the PC
RELAY = os.environ.get("ICLOUD_RELAY_URL", "http://100.x.x.x:23375")
TOKEN = os.environ.get("ICLOUD_RELAY_TOKEN", "")


def opener():
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or ""
    if not proxy:
        raise RuntimeError("HTTPS_PROXY is not set; cannot reach the tailnet")
    tunnel_proxy = proxy.rsplit(":", 1)[0] + ":3130"
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": tunnel_proxy, "https": tunnel_proxy})
    )


def get(path):
    req = urllib.request.Request(RELAY + path)
    req.add_header("X-Relay-Token", TOKEN)
    with opener().open(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def post(path, params):
    data = json.dumps(params).encode()
    req = urllib.request.Request(RELAY + path, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Relay-Token", TOKEN)
    try:
        with opener().open(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"relay error {e.code}: {body}") from None


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "healthz":
        print(json.dumps(get("/healthz"), ensure_ascii=False))
    elif cmd == "folders":
        print(json.dumps(get("/folders"), ensure_ascii=False, indent=2))
    elif cmd in ("search", "fetch", "move", "send"):
        params = json.loads(argv[2]) if len(argv) > 2 else {}
        print(json.dumps(post("/" + cmd, params), ensure_ascii=False, indent=2))
    else:
        print(f"unknown command: {cmd}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
