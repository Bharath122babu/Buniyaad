"""Read-only VS Code terminal task. No shell, no saved credentials, loopback only."""

import argparse
import getpass
import json
import re
import time
import urllib.error
import urllib.request


def monitor(port, code, once=False):
    base = f"http://127.0.0.1:{port}/v1/factory/"

    class LocalOnly(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), LocalOnly())

    def call(route, body=None, key=None):
        headers = {"Content-Type": "application/json"}
        if key:
            headers["X-Astra-Monitor"] = key
        req = urllib.request.Request(
            base + route,
            headers=headers,
            data=json.dumps(body).encode() if body else None,
        )
        with opener.open(req, timeout=8) as r:
            return json.load(r)

    key = call("pair", {"code": code})["key"]
    print(
        "FORGE VOICE DRIVE  /  read-only  ·  Ctrl+C to stop  ·  expires in 30 minutes", flush=True
    )
    cursor = 0
    while True:
        rows = call("follow?after=" + str(cursor), key=key)
        for row in rows:
            cursor = row["id"]
            line = f"{row['stamp'][11:19]}  {row['run'][-6:]}  {row['agent']:<21} {row['body']}"
            print(re.sub(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", "", line), flush=True)
        if once:
            return
        time.sleep(0.8 if len(rows) < 100 else 0.05)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18573)
    args = parser.parse_args()
    try:
        monitor(
            args.port,
            getpass.getpass(
                "Paste one-time code from Office > Terminal (hidden): "
            ).strip(),
        )
    except KeyboardInterrupt:
        pass
    except urllib.error.HTTPError as e:
        raise SystemExit(f"HTTP {e.code}. Pair again from Office.")
    except OSError as e:
        raise SystemExit("Open Forge Voice Drive first and check the port: " + str(e))
