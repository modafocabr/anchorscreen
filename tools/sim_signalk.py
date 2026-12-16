#!/usr/bin/env python3
# Fake Signal K server + anchor alarm plugin, for testing anchorscreen without a boat.
#   python3 tools/sim_signalk.py [port]          (default 3000)
#
# It serves what anchorscreen uses:
#   - WebSocket /signalk/v1/stream: navigation.position (1 Hz), navigation.anchor.*,
#     notifications.navigation.anchor
#   - REST GET /signalk/v1/api/vessels/self and .../navigation/anchor
#   - REST POST /plugins/anchoralarm/dropAnchor | setRadius | setRodeLength | raiseAnchor,
#     following the logic of signalk-anchoralarm-plugin 2.0.1's src/index.ts (simplified: no bow
#     offset, no delay, warning radius at SIM_WARN_PCT % of the radius), including its
#     "No position received" alarm that is never cleared
#
# Test controls (POST, no body):  /sim/drag   the boat starts dragging (0.5 m/s away)
#                                 /sim/hold   the anchor holds again (back inside the swing)
#                                 /sim/gps-off  /sim/gps-on    stop / resume positions
#                                 /sim/plugin-off  /sim/plugin-on  plugin stops publishing
#                                 /sim/silence  sets the notification method to [] (like an
#                                               external alarm silencer)
# Env: SIM_TOKEN=x  requires "Authorization: Bearer x" (401 otherwise), to test the token path.
#      SIM_WARN_PCT=80  warning radius (% of the alarm radius, 0 = none)
#      SIM_STATE=emergency  notification state when outside the radius
import base64
import hashlib
import json
import math
import os
import random
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 3000
TOKEN = os.environ.get("SIM_TOKEN", "")
WARN_PCT = float(os.environ.get("SIM_WARN_PCT", "80"))
ALARM_STATE = os.environ.get("SIM_STATE", "emergency")
NO_POS_S = 10          # plugin's default noPositionAlarmTime
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
R = 6371008.8
START = (40.9236, 9.5172)

lock = threading.Lock()
S = {
    "boat": START, "anchor": None, "max_radius": None, "rode": None, "drag": 0.0, "dragging": False,
    "gps": True, "plugin": True, "notif": {"state": "normal", "method": [], "message": ""},
    "last_pos_t": time.time(), "t0": time.time(),
}
clients = []


def offset(p, north_m, east_m):
    lat = p[0] + math.degrees(north_m / R)
    lon = p[1] + math.degrees(east_m / (R * math.cos(math.radians(p[0]))))
    return (lat, lon)


def dist(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = p2 - p1, math.radians(b[1] - a[1])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(min(1, math.sqrt(h)))


def bearing(a, b):
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dl = math.radians(b[1] - a[1])
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return math.atan2(y, x) % (2 * math.pi)


def frame(text):
    p = text.encode()
    n = len(p)
    h = bytearray([0x81])
    if n < 126:
        h.append(n)
    elif n < 65536:
        h.append(126)
        h += struct.pack("!H", n)
    else:
        h.append(127)
        h += struct.pack("!Q", n)
    return bytes(h) + p


def broadcast(values):
    msg = frame(json.dumps({"context": "vessels.self", "updates": [{
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()), "values": values}]}))
    for c in list(clients):
        try:
            c.sendall(msg)
        except OSError:
            if c in clients:
                clients.remove(c)


def notify(state, message=""):
    """Like getAnchorAlarmDelta: keeps the existing method while the state is not normal."""
    n = S["notif"]
    method = ["visual", "sound"]
    if n["state"] != "normal":
        method = n["method"]
    S["notif"] = {"state": state, "method": method, "message": message or
                  "Anchor Alarm - " + state.capitalize()}
    broadcast([{"path": "notifications.navigation.anchor", "value": S["notif"]}])


def anchor_values():
    a = S["anchor"]
    if not a:
        return [{"path": "navigation.anchor." + k, "value": None}
                for k in ("position", "currentRadius", "maxRadius", "distanceFromBow", "rodeLength")]
    v = [{"path": "navigation.anchor.position", "value": {"latitude": a[0], "longitude": a[1]}},
         {"path": "navigation.anchor.distanceFromBow", "value": dist(S["boat"], a)},
         {"path": "navigation.anchor.bearingTrue", "value": bearing(S["boat"], a)},
         {"path": "navigation.anchor.currentRadius", "value": dist(S["boat"], a)}]
    if S["max_radius"]:
        v.append({"path": "navigation.anchor.maxRadius", "value": S["max_radius"]})
        if WARN_PCT:
            v.append({"path": "navigation.anchor.warningRadius", "value": S["max_radius"] * WARN_PCT / 100})
    if S["rode"]:
        v.append({"path": "navigation.anchor.rodeLength", "value": S["rode"]})
    return v


def check():
    """Like checkPosition + the alarm part of the position subscription."""
    a, r = S["anchor"], S["max_radius"]
    if not a or not r:
        return
    d = dist(S["boat"], a)
    state = "normal"
    if d > r:
        state = ALARM_STATE
    elif WARN_PCT and d > r * WARN_PCT / 100:
        state = "warn"
    if state == "normal" and S["notif"]["message"] == "No position received":
        return  # like plugin 2.0.1: this alarm is never cleared (alarmSent === null never true)
    if state != S["notif"]["state"]:
        notify(state)


def world():
    """Boat swings on the chain around the anchor (or drifts slowly before anchoring)."""
    while True:
        time.sleep(1)
        with lock:
            t = time.time() - S["t0"]
            a = S["anchor"]
            if a:
                if S["dragging"]:
                    S["drag"] += 0.5
                elif S["drag"] > 0:
                    S["drag"] = max(0.0, S["drag"] - 2)
                swing = math.radians(200 + 35 * math.sin(t / 45.0))
                rr = 20 + 2 * math.sin(t / 13.0) + S["drag"] + random.gauss(0, 0.6)
                S["boat"] = offset(a, rr * math.cos(swing), rr * math.sin(swing))
            else:
                S["boat"] = offset(START, 8 * math.sin(t / 60.0), 8 * math.cos(t / 80.0))
            if S["gps"]:
                S["last_pos_t"] = time.time()
                broadcast([{"path": "navigation.position",
                            "value": {"latitude": S["boat"][0], "longitude": S["boat"][1]}},
                           {"path": "navigation.speedOverGround", "value": abs(random.gauss(0.05, 0.03))}])
                if S["plugin"] and a:
                    broadcast(anchor_values())
                    check()
            elif S["plugin"] and a and time.time() - S["last_pos_t"] > NO_POS_S \
                    and S["notif"]["message"] != "No position received":
                notify(ALARM_STATE, "No position received")


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("sim: %s %s\n" % (self.command, self.path))

    def _auth(self):
        if TOKEN and self.headers.get("Authorization") != "Bearer " + TOKEN:
            self._json(401, {"message": "Unauthorized"})
            return False
        return True

    def _json(self, code, d):
        b = json.dumps(d).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.startswith("/signalk/v1/stream"):
            return self._ws()
        if not self._auth():
            return
        with lock:
            if self.path == "/plugins/anchoralarm/getTrack":
                return self._json(200, [])
            if self.path == "/signalk/v1/api/vessels/self":
                return self._json(200, {"navigation": {}})
            if self.path == "/signalk/v1/api/vessels/self/navigation/anchor":
                if not S["anchor"] and S["max_radius"] is None:
                    return self._json(404, {})
                return self._json(200, {v["path"].split(".")[-1]: {"value": v["value"]} for v in anchor_values()})
        self._json(404, {})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            body = {}
        p = self.path
        with lock:
            if p.startswith("/sim/"):
                k = p[5:]
                if k == "drag":
                    S["dragging"] = True
                elif k == "hold":
                    S["dragging"] = False
                elif k in ("gps-off", "gps-on"):
                    S["gps"] = k == "gps-on"
                elif k in ("plugin-off", "plugin-on"):
                    S["plugin"] = k == "plugin-on"
                elif k == "silence":
                    S["notif"]["method"] = []
                    broadcast([{"path": "notifications.navigation.anchor", "value": S["notif"]}])
                else:
                    return self._json(404, {})
                print("sim:", k, flush=True)
                return self._json(200, {"ok": True})
            if not self._auth():
                return
            fail = lambda m: self._json(403, {"statusCode": 403, "state": "FAILED", "message": m})
            ok = lambda: self._json(200, {"statusCode": 200, "state": "COMPLETED"})
            if p == "/plugins/anchoralarm/dropAnchor":
                if not S["gps"]:
                    return fail("no position available")
                S["anchor"], S["drag"], S["dragging"], S["rode"] = S["boat"], 0.0, False, None
                S["max_radius"] = body.get("radius")
                notify("normal")
                broadcast(anchor_values())
                return ok()
            if p == "/plugins/anchoralarm/setRadius":
                if not S["gps"]:
                    return fail("no position available")
                if not S["anchor"]:
                    return fail("the anchor has not been dropped")
                r = body.get("radius")
                S["max_radius"] = float(r) if r is not None else dist(S["boat"], S["anchor"])
                broadcast(anchor_values())
                return ok()
            if p == "/plugins/anchoralarm/setRodeLength":
                if body.get("length") is None:
                    return fail("no length provided")
                if not S["anchor"]:
                    return fail("the anchor has not been dropped")
                S["rode"] = S["max_radius"] = float(body["length"])
                broadcast(anchor_values())
                return ok()
            if p == "/plugins/anchoralarm/raiseAnchor":
                S["anchor"] = S["max_radius"] = S["rode"] = None
                broadcast(anchor_values())
                # like the plugin: only an out-of-radius/warning alarm is cleared on raise,
                # a "No position received" one stays
                if S["notif"]["state"] != "normal" and S["notif"]["message"] != "No position received":
                    notify("normal")
                return ok()
        self._json(404, {})

    def _ws(self):
        key = self.headers.get("Sec-WebSocket-Key", "")
        if TOKEN and self.headers.get("Authorization") != "Bearer " + TOKEN:
            # the real server accepts the socket and just sends nothing without permission
            pass
        acc = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        self.wfile.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          "Sec-WebSocket-Accept: %s\r\n\r\n" % acc).encode())
        self.wfile.flush()
        c = self.connection
        authed = not TOKEN or self.headers.get("Authorization") == "Bearer " + TOKEN
        with lock:
            if authed:
                c.sendall(frame(json.dumps({"name": "sim", "version": "0", "self": "vessels.self"})))
                c.sendall(frame(json.dumps({"context": "vessels.self", "updates": [{"values": (
                    anchor_values() if S["anchor"] else []) + [
                    {"path": "notifications.navigation.anchor", "value": S["notif"]}]}]})))
                clients.append(c)
        try:
            while True:  # keep reading (pings, subscription) until the client goes away
                d = c.recv(4096)
                if not d:
                    break
                if d[0] & 0x0F == 0x9:  # ping from the client: answer with an empty pong
                    c.sendall(bytes([0x8A, 0]))
        except OSError:
            pass
        with lock:
            if c in clients:
                clients.remove(c)
        self.close_connection = True


class Srv(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


if __name__ == "__main__":
    threading.Thread(target=world, daemon=True).start()
    print("sim Signal K on http://127.0.0.1:%d (token %s)" % (PORT, "required" if TOKEN else "off"), flush=True)
    Srv(("127.0.0.1", PORT), H).serve_forever()
