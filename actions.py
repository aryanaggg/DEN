"""Action backends. Each device in config.json picks one via "backend".

  ha          Home Assistant service       {"service": "light/toggle", "entity": "light.x"}
  tuya        Tuya LAN (tinytuya, local)   {"id","ip","key","version","dp","op"}
  tuya_cloud  Tuya Cloud API               {"id","region","code","op"}  env: TUYA_KEY_ID, TUYA_SECRET
  http        any webhook / REST           {"url","method","json","headers","timeout","retries"}
  cmd         shell command                {"command": "..."}
  slack       Slack incoming webhook       {"url","text"}
  discord     Discord webhook              {"url","content"}
  telegram    Telegram bot                 {"token","chat_id","text"}
  ntfy        ntfy.sh push                 {"topic","title","message","priority"}
  pushover    Pushover                     {"token","user","message","title"}
  log         print only (testing/demo)    {"message"}
"op" = toggle | on | off   (default toggle)
"""
import os
import subprocess
import threading
import time

import requests

_cache = {}


def _target(op, current):
    return (not current) if op == "toggle" else op == "on"


def _http_post(url, **kw):
    r = requests.request(kw.get("method", "POST"), url, json=kw.get("json"),
                         data=kw.get("data"), headers=kw.get("headers"),
                         timeout=kw.get("timeout", 5))
    if r.status_code >= 400:
        raise RuntimeError(f"http {r.status_code}: {r.text[:200]}")
    return r


def _with_retry(fn, retries=0, backoff=0.5):
    last = None
    for i in range(retries + 1):
        try:
            return fn()
        except Exception as e:
            last = e
            if i < retries:
                time.sleep(backoff * (2 ** i))
    raise last


def _ha(c, g):
    ha = g.get("ha", {})
    url = os.getenv("HA_URL", ha.get("url", "http://homeassistant.local:8123"))
    token = os.getenv(ha.get("token_env", "HA_TOKEN"), "")
    r = _http_post(f"{url}/api/services/{c['service']}",
                   json={"entity_id": c["entity"]},
                   headers={"Authorization": f"Bearer {token}"})
    print(f"[ha] {c['service']} {c['entity']} -> {r.status_code}")


def _tuya(c, g):
    import tinytuya
    d = _cache.get(c["id"])
    if d is None:
        d = tinytuya.Device(c["id"], c.get("ip", "Auto"), c["key"], version=float(c.get("version", 3.4)))
        _cache[c["id"]] = d
    dp = str(c.get("dp", 1))
    op = c.get("op", "toggle")
    cur = False
    if op == "toggle":
        st = d.status()
        if "dps" not in st:
            print("[tuya] status error:", st); return
        cur = bool(st["dps"].get(dp))
    r = d.set_value(dp, _target(op, cur))
    print(f"[tuya] {c['id']} dp{dp} -> {r}")


def _tuya_cloud(c, g):
    import tinytuya
    cl = _cache.get("cloud")
    if cl is None:
        cl = tinytuya.Cloud(apiRegion=c.get("region", "eu"),
                            apiKey=os.getenv("TUYA_KEY_ID"), apiSecret=os.getenv("TUYA_SECRET"))
        _cache["cloud"] = cl
    code, op, cur = c.get("code", "switch_1"), c.get("op", "toggle"), False
    if op == "toggle":
        res = cl.getstatus(c["id"]).get("result", [])
        cur = bool(next((x["value"] for x in res if x["code"] == code), False))
    r = cl.sendcommand(c["id"], {"commands": [{"code": code, "value": _target(op, cur)}]})
    print(f"[tuya_cloud] {c['id']} {code} -> {r}")


def _http(c, g):
    retries = int(c.get("retries", 0))
    r = _with_retry(lambda: _http_post(c["url"], method=c.get("method", "POST"),
                                      json=c.get("json"), headers=c.get("headers"),
                                      data=c.get("data"), timeout=c.get("timeout", 5)),
                    retries=retries)
    print(f"[http] {c['url']} -> {r.status_code}")


def _cmd(c, g):
    subprocess.Popen(c["command"], shell=True)


def _slack(c, g):
    r = _http_post(c["url"], json={"text": c.get("text", "")})
    print(f"[slack] -> {r.status_code}")


def _discord(c, g):
    r = _http_post(c["url"], json={"content": c.get("content", "")})
    print(f"[discord] -> {r.status_code}")


def _telegram(c, g):
    token = c.get("token") or os.getenv("TELEGRAM_TOKEN", "")
    r = _http_post(f"https://api.telegram.org/bot{token}/sendMessage",
                   json={"chat_id": c["chat_id"], "text": c.get("text", "")})
    print(f"[telegram] -> {r.status_code}")


def _ntfy(c, g):
    headers = {}
    if c.get("title"):
        headers["Title"] = c["title"]
    if c.get("priority"):
        headers["Priority"] = str(c["priority"])
    r = _http_post(f"https://ntfy.sh/{c['topic']}", data=c.get("message", ""),
                   headers=headers)
    print(f"[ntfy] -> {r.status_code}")


def _pushover(c, g):
    r = _http_post("https://api.pushover.net/1/messages.json", data={
        "token": c.get("token") or os.getenv("PUSHOVER_TOKEN", ""),
        "user": c.get("user") or os.getenv("PUSHOVER_USER", ""),
        "message": c.get("message", ""),
        "title": c.get("title", ""),
    })
    print(f"[pushover] -> {r.status_code}")


def _log(c, g):
    print(f"[log] {c.get('message', '')}")


BACKENDS = {
    "ha": _ha, "tuya": _tuya, "tuya_cloud": _tuya_cloud, "http": _http,
    "cmd": _cmd, "slack": _slack, "discord": _discord, "telegram": _telegram,
    "ntfy": _ntfy, "pushover": _pushover, "log": _log,
}


def register_backend(name, fn):
    """Register a new device backend so future services don't require editing run()."""
    BACKENDS[name] = fn


def run(device_cfg, global_cfg, log=print):
    def job():
        try:
            BACKENDS[device_cfg.get("backend", "ha")](device_cfg, global_cfg)
            log("ok")
        except Exception as e:
            log(f"error: {e}")
    threading.Thread(target=job, daemon=True).start()
