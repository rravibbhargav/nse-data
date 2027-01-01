#!/usr/bin/env python3
"""Fetch/share/generate the Dhan access token for this job (see action.yml).

Prints no secret. Exports DHAN_ACCESS_TOKEN via GITHUB_ENV (masked).
"""
import base64, hashlib, hmac, json, os, struct, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
TODAY = datetime.now(IST).strftime("%Y-%m-%d")
CID = os.environ.get("DT_CLIENT_ID", "").strip()
PIN = os.environ.get("DT_PIN", "").strip()
TOTP = os.environ.get("DT_TOTP", "").replace(" ", "").strip().upper()
FALLBACK = os.environ.get("DT_FALLBACK", "").strip()
GH = os.environ.get("DT_GH_TOKEN", "").strip()
REPO = os.environ.get("GITHUB_REPOSITORY", "")
RUN = f"{os.environ.get('GITHUB_RUN_ID', 'local')}-{os.environ.get('GITHUB_JOB', '')}"
FORCE = os.environ.get("DT_FORCE", "") == "1"
PATH = "data/dhan_token.enc"
API = f"https://api.github.com/repos/{REPO}/contents/{PATH}"


def log(m):
    print(f"[dhan-token] {m}", flush=True)


def http(method, url, headers=None, body=None, timeout=20):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")
    except Exception as e:  # network
        return 0, str(e)


def valid(tok):
    if not tok:
        return False
    s, _ = http("GET", "https://api.dhan.co/v2/profile",
                {"access-token": tok, "Accept": "application/json"})
    return s == 200


def totp_now(offset=0):
    key = base64.b32decode(TOTP + "=" * (-len(TOTP) % 8))
    c = int(time.time() // 30) + offset
    h = hmac.new(key, struct.pack(">Q", c), hashlib.sha1).digest()
    o = h[-1] & 15
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 1000000:06d}"


def generate():
    for i in range(4):
        q = urllib.parse.urlencode({"dhanClientId": CID, "pin": PIN, "totp": totp_now()})
        s, b = http("POST", f"https://auth.dhan.co/app/generateAccessToken?{q}")
        tok = ""
        try:
            j = json.loads(b)
            tok = j.get("accessToken") or j.get("access_token") or (j.get("data") or {}).get("accessToken") or ""
        except Exception:
            pass
        if tok and valid(tok):
            log("fresh token generated from Dhan")
            return tok
        log(f"generate attempt {i + 1} failed (HTTP {s}: {b[:160]})")
        time.sleep(31 - time.time() % 30)  # next TOTP window
    return ""


def crypt(text, decrypt=False):
    args = ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "100000", "-a", "-A", "-pass", "env:DT_KEY"]
    if decrypt:
        args.insert(3, "-d")
    env = dict(os.environ, DT_KEY=TOTP + PIN + CID)
    r = subprocess.run(args, input=text.encode(), capture_output=True, env=env)
    return r.stdout.decode().strip() if r.returncode == 0 else ""


def gh_headers():
    return {"Authorization": f"Bearer {GH}", "Accept": "application/vnd.github+json",
            "User-Agent": "nse-data-dhan-token"}


def read_state():
    s, b = http("GET", f"{API}?ref=main", gh_headers())
    if s != 200:
        return None, {}
    j = json.loads(b)
    try:
        return j["sha"], json.loads(base64.b64decode(j["content"]).decode())
    except Exception:
        return j.get("sha"), {}


def write_state(sha, state):
    body = {"message": f"dhan token {state.get('state')} {TODAY} [skip ci]", "branch": "main",
            "content": base64.b64encode(json.dumps(state).encode()).decode()}
    if sha:
        body["sha"] = sha
    s, b = http("PUT", API, gh_headers(), body)
    if s in (200, 201):
        return json.loads(b)["content"]["sha"]
    log(f"state write refused (HTTP {s})")
    return None


def shared_token(state):
    if state.get("state") == "ready" and state.get("date") == TODAY and state.get("enc"):
        tok = crypt(state["enc"], decrypt=True)
        if valid(tok):
            return tok
    return ""


def main():
    can_gen = bool(CID and PIN and TOTP)
    can_share = bool(GH and REPO and can_gen)
    tok = ""
    if can_share:
        deadline = time.time() + 240
        while time.time() < deadline and not tok:
            sha, st = read_state()
            tok = "" if FORCE else shared_token(st)
            if tok:
                log("using today's shared token")
                break
            if st.get("state") == "pending" and st.get("run") != RUN and time.time() - st.get("ts", 0) < 150:
                log("another run is generating, waiting")
                time.sleep(10)
                continue
            # Old secret still good? use it, no need to spend a Dhan token.
            if not FORCE and valid(FALLBACK):
                log("DHAN_ACCESS_TOKEN secret still valid, using it")
                tok = FALLBACK
                break
            new_sha = write_state(sha, {"state": "pending", "date": TODAY, "run": RUN, "ts": time.time()})
            if not new_sha:
                time.sleep(3)
                _, st2 = read_state()
                if (st2.get("state") == "pending" and st2.get("run") != RUN) or shared_token(st2):
                    continue  # someone else claimed/generated: wait or pick it up
                tok = generate()  # no write permission: generate locally, don't share
                break
            tok = generate()
            if tok:
                write_state(new_sha, {"state": "ready", "date": TODAY, "run": RUN, "ts": time.time(),
                                      "enc": crypt(tok)})
            break
    elif can_gen:
        tok = FALLBACK if valid(FALLBACK) else generate()
    if not tok:
        log("could not get a working token; falling back to DHAN_ACCESS_TOKEN secret")
        tok = FALLBACK
    if tok:
        print(f"::add-mask::{tok}")
        with open(os.environ["GITHUB_ENV"], "a") as f:
            f.write(f"DHAN_ACCESS_TOKEN={tok}\n")
        if CID:
            with open(os.environ["GITHUB_ENV"], "a") as f:
                f.write(f"DHAN_CLIENT_ID={CID}\n")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"error {type(e).__name__}: {e}; using secret")
        if FALLBACK and os.environ.get("GITHUB_ENV"):
            print(f"::add-mask::{FALLBACK}")
            with open(os.environ["GITHUB_ENV"], "a") as f:
                f.write(f"DHAN_ACCESS_TOKEN={FALLBACK}\n")
    sys.exit(0)
