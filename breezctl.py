#!/usr/bin/env python3
"""breezctl - minimal CLI for Cielo Breez / MrCool SmartHVAC devices.

Talks directly to Cielo's cloud API (api.smartcielo.com REST + wss.smartcielo.com
WebSocket), no Home Assistant required. Protocol derived from the bodyscape/cielo_home
integration.

Credentials: set env vars CIELO_EMAIL / CIELO_PASSWORD, or create breez_config.json
next to this file: {"email": "you@example.com", "password": "..."}

Usage:
  py breezctl.py list
  py breezctl.py status [--device NAME]
  py breezctl.py on     [--device NAME]
  py breezctl.py off    [--device NAME]
  py breezctl.py temp 72 [--device NAME]
  py breezctl.py mode cool|heat|dry|fan|auto [--device NAME]
  py breezctl.py fan low|medium|high|auto   [--device NAME]
  py breezctl.py swing auto|pos1|pos2|pos3   [--device NAME]
  py breezctl.py turbo on|off                [--device NAME]
  py breezctl.py followme on|off             [--device NAME]
  py breezctl.py calibrate -3                 [--device NAME]   # temp sensor offset
  py breezctl.py monitor [--secs 60]         [--device NAME]   # live state stream
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

import aiohttp

API = "api.smartcielo.com"
WSS = "wss.smartcielo.com"
ORIGIN = "https://home.cielowigle.com"
LOGIN_PATH = "user/smarthvac/login/1"
IOS_X_API_KEY = "T90bwfODtWaIUreVJtroN3itKWquNnUGRYiYUsf0"
WEB_X_API_KEY = "3iCWYuBqpY2g7yRq3yyTk1XCS4CMjt1n9ECCjdpd"
IOS_USER_AGENT = "MRCOOL SmartHVAC/4.3.0 (com.smarthvac; build:2; iOS 26.5.0) Alamofire/5.9.1"
WSS_USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 6.0; Nexus 5 Build/MRA58N) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/116.0.0.0 Mobile Safari/537.36"
)
TOKEN_FILE = Path(__file__).with_name("breez_token.json")


def load_auth() -> tuple:
    """Return ('token', access_token, refresh_token) or ('password', email, password).

    Prefers a saved/stored access token (breez_token.json or CIELO_TOKEN),
    falling back to email + password login.
    """
    token = os.environ.get("CIELO_TOKEN")
    if token:
        return ("token", token, os.environ.get("CIELO_REFRESH_TOKEN", ""))
    if TOKEN_FILE.exists():
        data = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
        if data.get("access_token"):
            return ("token", data["access_token"], data.get("refresh_token", ""))

    email = os.environ.get("CIELO_EMAIL")
    password = os.environ.get("CIELO_PASSWORD")
    if email and password:
        return ("password", email, password)
    cfg = Path(__file__).with_name("breez_config.json")
    if cfg.exists():
        data = json.loads(cfg.read_text(encoding="utf-8"))
        return ("password", data["email"], data["password"])
    sys.exit(
        "No auth. Provide a token (breez_token.json / CIELO_TOKEN) or "
        "credentials (CIELO_EMAIL/CIELO_PASSWORD or breez_config.json)."
    )


def save_tokens(access_token: str, refresh_token: str = "") -> None:
    data = {"access_token": access_token}
    if refresh_token:
        data["refresh_token"] = refresh_token
    TOKEN_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


class Cielo:
    def __init__(self, session: aiohttp.ClientSession):
        self.s = session
        self.access_token = ""
        self.refresh_token = ""
        self.user_id = ""
        self.session_id = ""

    def use_token(self, access_token: str, refresh_token: str = "") -> None:
        """Authenticate with a pre-obtained access token (no login round-trip)."""
        self.access_token = access_token
        self.refresh_token = refresh_token or ""
        self.session_id = "cli-" + str(int(datetime.now().timestamp() * 1000))

    async def login(self, email: str, password: str) -> None:
        pwd_hash = hashlib.sha256(password.encode("utf-8")).hexdigest()
        payload = {
            "user": {
                "isDeviceCountRequired": 1,
                "isSmartHVAC": 1,
                "ipAddress": "",
                "deviceTokenId": "N/A",
                "mobileDeviceId": uuid.uuid4().hex[:8].upper(),
                "deviceType": "iPhone17,1",
                "appType": "iOS",
                "userId": email,
                "password": pwd_hash,
                "timeZone": "-07:00",
                "mobileDeviceName": "iPhone",
                "locale": "en",
                "appVersion": "4.3.0",
            }
        }
        headers = {
            "accept": "*/*",
            "content-type": "application/json",
            "x-api-key": IOS_X_API_KEY,
            "user-agent": IOS_USER_AGENT,
        }
        async with self.s.post(
            f"https://{API}/{LOGIN_PATH}", headers=headers, json=payload
        ) as r:
            if r.status != 200:
                sys.exit(f"Login HTTP {r.status}: {await r.text()}")
            body = await r.json()
            if body.get("status") != 200:
                sys.exit(f"Login failed: {body.get('message')}")
            user = body["data"]["user"]
            self.access_token = user["accessToken"]
            self.refresh_token = user["refreshToken"]
            self.user_id = user["userId"]
            self.session_id = user.get("sessionId") or (
                "cli-" + str(int(datetime.now().timestamp() * 1000))
            )
            save_tokens(self.access_token, self.refresh_token)

    async def refresh(self) -> bool:
        """Rotate the access token using the stored refresh token. Persists the
        new pair. Returns False if there's no refresh token or the server rejects
        it (e.g. refresh token itself expired)."""
        if not self.refresh_token:
            return False
        headers = {
            "accept": "*/*",
            "content-type": "application/json",
            "x-api-key": IOS_X_API_KEY,
            "user-agent": IOS_USER_AGENT,
            "authorization": self.access_token,
        }
        async with self.s.post(
            f"https://{API}/user/token/refresh",
            headers=headers,
            json={"refreshToken": self.refresh_token},
        ) as r:
            if r.status != 200:
                return False
            body = await r.json()
            if body.get("status") != 200:
                return False
            data = body["data"]
            self.access_token = data["accessToken"]
            self.refresh_token = data.get("refreshToken", self.refresh_token)
            save_tokens(self.access_token, self.refresh_token)
            return True

    async def _fetch_devices(self) -> tuple[int, dict]:
        headers = {
            "authorization": self.access_token,
            "x-api-key": WEB_X_API_KEY,
            "content-type": "application/json; charset=UTF-8",
            "user-agent": WSS_USER_AGENT,
        }
        async with self.s.get(
            f"https://{API}/web/devices?limit=420", headers=headers
        ) as r:
            try:
                body = await r.json()
            except Exception:
                body = {}
            return r.status, body

    async def get_devices(self) -> list[dict]:
        status, body = await self._fetch_devices()
        if status != 200 or (isinstance(body, dict) and body.get("error")):
            # Token likely expired (498) or unauthorized (401). Try one refresh.
            if await self.refresh():
                status, body = await self._fetch_devices()
            if status != 200 or (isinstance(body, dict) and body.get("error")):
                err = (body.get("error") or {}) if isinstance(body, dict) else {}
                msg = err.get("message", "unknown error")
                if self.refresh_token:
                    hint = (
                        "The refresh token was also rejected. Log in again with a "
                        "password (set CIELO_EMAIL/CIELO_PASSWORD or breez_config.json)."
                    )
                else:
                    hint = (
                        "No refresh token is stored, so this saved access token "
                        "cannot be renewed. Log in with a password once "
                        "(set CIELO_EMAIL/CIELO_PASSWORD or breez_config.json) and "
                        "breezctl will store a refresh token and auto-renew from then on."
                    )
                sys.exit(f"Auth failed (HTTP {status}): {msg}. {hint}")
        return body.get("data", {}).get("listDevices", []) or body.get(
            "data", {}
        ).get("devices", [])


def pick_device(devices: list[dict], name: str | None) -> dict:
    if not devices:
        sys.exit("No devices on this account.")
    if name is None:
        return devices[0]
    for d in devices:
        if d.get("deviceName", "").lower() == name.lower():
            return d
    sys.exit(f"Device '{name}' not found. Available: " + ", ".join(
        d.get("deviceName", "?") for d in devices
    ))


def base_action(dev: dict) -> dict:
    la = dev["latestAction"]
    action = {
        "power": la["power"],
        "mode": la["mode"],
        "fanspeed": la["fanspeed"],
        "temp": la["temp"],
        "swing": la.get("swing", "auto"),
        "swinginternal": "",
    }
    if "turbo" in la:
        action["turbo"] = la["turbo"]
    return action


def build_frame(cielo: Cielo, dev: dict, action: dict, action_type: str, action_value) -> dict:
    la = dev["latestAction"]
    frame = {
        "action": "actionControl",
        "actionSource": "WEB",
        "macAddress": dev["macAddress"],
        "user_id": cielo.user_id,
        "fw_version": dev.get("fwVersion", ""),
        "deviceTypeVersion": dev.get("deviceTypeVersion", ""),
        "mid": "WEB",
        "connection_source": dev.get("connectionSource", 1),
        "application_version": "1.4.4",
        "ts": int(time.time()),
        "fwVersion": dev.get("fwVersion", ""),
        "applianceType": dev.get("applianceType", "AC"),
        "applianceId": dev.get("applianceId"),
        "myRuleConfiguration": dev.get("myRuleConfiguration"),
        "preset": 0,
        "actions": action,
        "oldPower": la["power"],
        "actionType": action_type,
        "actionValue": action_value,
    }
    return frame


def build_calibration_frame(cielo: Cielo, dev: dict, action_string: str) -> dict:
    """Temperature-calibration frames differ from actionControl:
    action='calibration', snake_case mac_address, an action_string, and no
    actions/actionType/actionValue fields.
    """
    return {
        "action": "calibration",
        "actionSource": "WEB",
        "mac_address": dev["macAddress"],
        "user_id": cielo.user_id,
        "fw_version": dev.get("fwVersion", ""),
        "deviceTypeVersion": dev.get("deviceTypeVersion", ""),
        "mid": "WEB",
        "connection_source": dev.get("connectionSource", 1),
        "application_version": "1.4.4",
        "ts": int(time.time()),
        "action_string": action_string,
    }


def _ws_ctx(cielo: Cielo):
    headers = {
        "Host": WSS,
        "Cache-control": "no-cache",
        "Pragma": "no-cache",
        "User-agent": WSS_USER_AGENT,
    }
    return cielo.s.ws_connect(
        f"wss://{WSS}/websocket/",
        headers=headers,
        params={"sessionId": cielo.session_id, "token": cielo.access_token},
        origin=ORIGIN,
        autoping=True,
        heartbeat=None,
    )


def fmt_state(action: dict, faren: bool = True) -> str:
    """One-line human summary of a StateUpdate action object."""
    unit = "F" if faren else "C"
    power = action.get("power", "?")
    if power == "off":
        return f"off (was {action.get('mode','?')} {action.get('temp','?')}{unit})"
    parts = [
        power,
        f"{action.get('mode','?')} {action.get('temp','?')}{unit}",
        f"fan {action.get('fanspeed','?')}",
    ]
    if action.get("swing") and action.get("swing") not in ("", " "):
        parts.append(f"swing {action['swing']}")
    if action.get("turbo") == "on":
        parts.append("turbo")
    return " | ".join(parts)


async def send_frame(cielo: Cielo, frame: dict, label: str, faren: bool = True) -> None:
    async with _ws_ctx(cielo) as ws:
        await ws.send_json(frame)
        print(label)
        try:
            for _ in range(4):
                msg = await asyncio.wait_for(ws.receive(), timeout=6)
                if msg.type == aiohttp.WSMsgType.TEXT:
                    txt = msg.data
                    if not txt or txt == "pong":
                        continue
                    try:
                        j = json.loads(txt)
                    except ValueError:
                        continue
                    mt = j.get("message_type")
                    if mt == "StateUpdate" and isinstance(j.get("action"), dict):
                        print("  now:", fmt_state(j["action"], faren))
                        return
                    if mt == "CalibrationAck":
                        print(f"  now: offset {j.get('temp_calibration_offset', '?')}")
                        return
                elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    break
        except asyncio.TimeoutError:
            pass


async def send_command(cielo: Cielo, dev: dict, action_type: str, action_value, mutate) -> None:
    action = base_action(dev)
    mutate(action)
    frame = build_frame(cielo, dev, action, action_type, action_value)
    await send_frame(
        cielo, frame,
        f"{dev.get('deviceName')}: {action_type} -> {action_value}",
        bool(dev.get("isFaren")),
    )


async def calibrate(cielo: Cielo, dev: dict, target: int) -> None:
    cur = dev.get("tempCalibrationOffset")
    if cur is None or cur == "":
        sys.exit("Current calibration offset unknown; cannot compute delta.")
    delta = target - int(cur)
    if delta == 0:
        print(f"Calibration offset already {target}; nothing to do.")
        return
    magnitude = min(abs(delta), 8)
    sign = "1" if delta > 0 else "2"
    frame = build_calibration_frame(cielo, dev, f"JTSC:{sign}{magnitude}")
    step = magnitude if delta > 0 else -magnitude
    await send_frame(
        cielo, frame,
        f"{dev.get('deviceName')}: calibrate {int(cur):+d} -> {int(cur) + step:+d} "
        f"(target {target:+d})",
        bool(dev.get("isFaren")),
    )


async def monitor(cielo: Cielo, dev: dict | None, secs: int) -> None:
    mac = dev.get("macAddress") if dev else None
    async with _ws_ctx(cielo) as ws:
        print(f"Listening {secs}s for live state (change the AC from any source) ...")
        end = time.time() + secs
        seen = 0
        while time.time() < end:
            try:
                msg = await asyncio.wait_for(ws.receive(), timeout=end - time.time())
            except asyncio.TimeoutError:
                break
            if msg.type != aiohttp.WSMsgType.TEXT:
                if msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    break
                continue
            if msg.data == "pong":
                continue
            try:
                j = json.loads(msg.data)
            except ValueError:
                continue
            if mac and j.get("mac_address") and j["mac_address"] != mac:
                continue
            seen += 1
            mt = j.get("message_type", "?")
            act = j.get("action", {})
            env = j.get("lat_env_var", {})
            ts = datetime.now().strftime("%H:%M:%S")
            print(f"[{ts}] {mt} src={act.get('action_source','?'):<4} "
                  f"power={act.get('power'):<3} {act.get('mode')}/{act.get('temp')} "
                  f"fan={act.get('fanspeed')} swing={act.get('swing')} "
                  f"room={env.get('temperature','?')}")
        print(f"--- {seen} update(s) ---")


def print_status(dev: dict) -> None:
    la = dev["latestAction"]
    env = dev.get("latEnv", {})
    print(f"Device : {dev.get('deviceName')}  ({dev.get('deviceType')} {dev.get('deviceTypeVersion')})")
    print(f"MAC    : {dev.get('macAddress')}   applianceId {dev.get('applianceId')}")
    print(f"Power  : {la.get('power')}")
    print(f"Mode   : {la.get('mode')}")
    print(f"Set    : {la.get('temp')}{'F' if dev.get('isFaren') else 'C'}")
    print(f"Fan    : {la.get('fanspeed')}")
    print(f"Swing  : {la.get('swing')}")
    print(f"Turbo  : {la.get('turbo', 'n/a')}")
    if la.get("followme") is not None:
        print(f"FollowMe: {la.get('followme')}")
    off = dev.get("tempCalibrationOffset")
    if off not in (None, ""):
        print(f"Calib  : {int(off):+d}")
    if env:
        print(f"Room   : {env.get('temp')}  humidity {env.get('humidity')}")


async def main() -> None:
    p = argparse.ArgumentParser(prog="breezctl")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    for name in ("status", "on", "off"):
        sp = sub.add_parser(name)
        sp.add_argument("--device", default=None)
    sp = sub.add_parser("temp"); sp.add_argument("value", type=int); sp.add_argument("--device", default=None)
    sp = sub.add_parser("mode"); sp.add_argument("value", choices=["cool", "heat", "dry", "fan", "auto"]); sp.add_argument("--device", default=None)
    sp = sub.add_parser("fan"); sp.add_argument("value", choices=["low", "medium", "high", "auto"]); sp.add_argument("--device", default=None)
    sp = sub.add_parser("swing"); sp.add_argument("value", choices=["auto", "pos1", "pos2", "pos3"]); sp.add_argument("--device", default=None)
    sp = sub.add_parser("turbo"); sp.add_argument("value", choices=["on", "off"]); sp.add_argument("--device", default=None)
    sp = sub.add_parser("followme"); sp.add_argument("value", choices=["on", "off"]); sp.add_argument("--device", default=None)
    sp = sub.add_parser("calibrate"); sp.add_argument("value", type=int, help="target sensor offset in degrees, e.g. -3"); sp.add_argument("--device", default=None)
    sp = sub.add_parser("monitor"); sp.add_argument("--secs", type=int, default=60); sp.add_argument("--device", default=None)
    args = p.parse_args()

    email, password = None, None
    auth = load_auth()
    async with aiohttp.ClientSession() as session:
        cielo = Cielo(session)
        if auth[0] == "token":
            cielo.use_token(auth[1], auth[2] if len(auth) > 2 else "")
        else:
            await cielo.login(auth[1], auth[2])
        devices = await cielo.get_devices()
        # In token mode we have no user_id from login; take it from the device.
        if not cielo.user_id and devices:
            cielo.user_id = devices[0].get("userId", "")

        if args.cmd == "list":
            for d in devices:
                la = d.get("latestAction", {})
                print(f"{d.get('deviceName'):<16} {d.get('deviceType'):<10} "
                      f"power={la.get('power'):<3} {la.get('mode')}/{la.get('temp')}")
            return

        dev = pick_device(devices, getattr(args, "device", None))

        if args.cmd == "status":
            print_status(dev)
        elif args.cmd == "on":
            await send_command(cielo, dev, "power", "on", lambda a: a.__setitem__("power", "on"))
        elif args.cmd == "off":
            await send_command(cielo, dev, "power", "off", lambda a: a.__setitem__("power", "off"))
        elif args.cmd == "temp":
            v = str(args.value)
            await send_command(cielo, dev, "temp", v, lambda a: a.__setitem__("temp", v))
        elif args.cmd == "mode":
            await send_command(cielo, dev, "mode", args.value, lambda a: a.__setitem__("mode", args.value))
        elif args.cmd == "fan":
            await send_command(cielo, dev, "fanspeed", args.value, lambda a: a.__setitem__("fanspeed", args.value))
        elif args.cmd == "swing":
            await send_command(cielo, dev, "swing", args.value, lambda a: a.__setitem__("swing", args.value))
        elif args.cmd == "turbo":
            await send_command(cielo, dev, "turbo", args.value, lambda a: a.__setitem__("turbo", args.value))
        elif args.cmd == "followme":
            await send_command(cielo, dev, "followme", args.value, lambda a: a.__setitem__("followme", args.value))
        elif args.cmd == "calibrate":
            await calibrate(cielo, dev, args.value)
        elif args.cmd == "monitor":
            await monitor(cielo, dev, args.secs)


if __name__ == "__main__":
    asyncio.run(main())
