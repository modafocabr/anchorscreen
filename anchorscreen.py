#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
anchorscreen - Alarme de ancora / anchor alarm screen for Signal K
Feito a bordo do veleiro Sailing Utopia / built aboard S/V Sailing Utopia

- Le do Signal K (WebSocket, sem dependencias externas) a posicao do barco e o que o
  signalk-anchoralarm-plugin publica: navigation.anchor.* e notifications.navigation.anchor
- Manda os comandos pro plugin pela API REST dele (soltar, raio, cabo, levantar)
- Toca o alarme no proprio Pi (aplay/ALSA). Silenciar vale ate a causa voltar ao normal,
  mas toca de novo se piorar ou se o barco se afastar mais AS_SILENCE_REARM_M metros
- Vigias proprios, pra nunca ficar em silencio achando que esta tudo bem: Signal K fora do ar,
  GPS sem posicao, plugin ausente ou que parou de publicar (e, nesse caso, confere o raio
  por conta propria)
- Serve a pagina + API (HTTP e Server-Sent Events) na porta 8100

Python 3.7+ (so biblioteca padrao).
"""

import base64
import datetime
import glob
import ipaddress
import json
import logging
import math
import os
import re
import shutil
import signal
import socket
import struct
import sys
import subprocess
import threading
import time
import urllib.error
import urllib.request
import wave
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

BASE = os.path.dirname(os.path.abspath(__file__))


def env(name, default):
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    try:
        if isinstance(default, bool):
            return v.lower() in ("1", "true", "yes", "on")
        if isinstance(default, int):
            return int(v)
        if isinstance(default, float):
            return float(v)
    except ValueError:
        raise SystemExit("anchorscreen: valor invalido em %s=%r (esperava %s)" % (name, v, type(default).__name__))
    return v


CFG = {
    "sk_host": env("SK_HOST", "127.0.0.1"),
    "sk_port": env("SK_PORT", 3000),
    # Token do Signal K (usuario com leitura E escrita: os comandos do plugin precisam escrever).
    # AS_SK_TOKEN tem prioridade; senao le o arquivo (padrao ~/anchorscreen/sk-token).
    "sk_token": env("AS_SK_TOKEN", ""),
    "sk_token_file": env("AS_SK_TOKEN_FILE", os.path.join(BASE, "sk-token")),
    "http_bind": env("AS_HTTP_BIND", "0.0.0.0"),
    "http_port": env("AS_HTTP_PORT", 8100),
    # Nomes aceitos no cabecalho Host alem de IPs e "localhost" (protecao contra DNS rebinding).
    "allowed_hosts": env("AS_ALLOWED_HOSTS", "openplotter,openplotter.local"),
    # Redes de onde a pagina e os comandos sao aceitos. Padrao: o proprio Pi, redes privadas
    # (LAN do barco) e o Tailscale (100.64.0.0/10). Wi-Fi de marina costuma ser rede privada
    # tambem: nesse caso troque pelas suas redes (ex.: 127.0.0.0/8,192.168.1.0/24,100.64.0.0/10).
    "allowed_nets": env("AS_ALLOWED_NETS", "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,"
                                            "100.64.0.0/10,fc00::/7,fe80::/10"),
    "static": os.path.join(BASE, "static"),
    "state_file": env("AS_STATE", os.path.join(BASE, "anchorscreen-state.json")),
    "flag_active": env("AS_FLAG_ACTIVE", "/dev/shm/anchor_active"),
    "flag_alarm": env("AS_FLAG_ALARM", "/dev/shm/anchor_alarm"),
    # Janela do anchorscreen aberta na DSI: o windscreen 1.2+ nao abre a dele enquanto este
    # existir (o vento aparece na meia tela do anchorscreen). Sem kiosk, nao existe.
    "flag_screen": env("AS_FLAG_SCREEN", "/dev/shm/anchor_screen"),
    "audio_player": env("AS_AUDIO_PLAYER", "aplay"),
    "audio_device": env("AS_AUDIO_DEVICE", ""),  # vazio = dispositivo padrao do ALSA
    "sound_dir": env("AS_SOUND_DIR", os.path.join(BASE, "sounds")),
    "pos_stale_s": env("AS_POS_STALE_S", 30.0),        # sem posicao do GPS por isso = falha
    "sk_lost_s": env("AS_SK_LOST_S", 30.0),            # sem Signal K por isso (com ancora) = falha
    "plugin_stale_s": env("AS_PLUGIN_STALE_S", 90.0),  # plugin sem publicar por isso = falha
    # Carencia do boot: o Signal K leva ~45 s para responder depois que o Pi liga. Ate a primeira
    # conexao, a falta de Signal K e de posicao so vira falha quando o sistema tiver isto (s) de
    # ligado (/proc/uptime). Um reinicio do servico mais tarde nao ganha carencia. Depois da
    # primeira conexao valem os prazos acima, sem carencia nenhuma.
    "boot_grace_s": env("AS_BOOT_GRACE_S", 90.0),
    # "Raio = distancia": manda pro plugin a distancia atual + esta folga (m). 0 = deixa o
    # plugin calcular (distancia + o "Fudge Factor" dele).
    "radius_margin_m": env("AS_RADIUS_MARGIN_M", 10.0),
    # Silenciado e o barco se afastou mais que isto (m) desde o silenciar: toca de novo. 0 = nao.
    "silence_rearm_m": env("AS_SILENCE_REARM_M", 15.0),
    # Falha silenciada (Signal K, GPS, plugin) toca de novo depois disto (s): sem dado nao ha
    # como saber se o barco garrou. 0 = so quando a falha acabar.
    "silence_fault_s": env("AS_SILENCE_FAULT_S", 900.0),
    # Conferencia propria do raio: fora do raio por isto (s) sem o plugin alarmar = alarme.
    # Cobre o plugin preso em "No position received" e o atraso ("delay") do plugin.
    "out_confirm_s": env("AS_OUT_CONFIRM_S", 30.0),
    # ---- telinha DSI (kiosk), como o windscreen
    "kiosk": env("AS_KIOSK", True),          # abre a pagina sozinha na DSI com a ancora no fundo
    "display": env("AS_DISPLAY", ":0"),
    "xauthority": env("AS_XAUTHORITY", os.path.expanduser("~/.Xauthority")),
    "browser_profile": env("AS_PROFILE", os.path.expanduser("~/.anchorscreen-chromium")),
    "monitor": env("AS_MONITOR", "DSI"),     # nome (ou parte) do monitor no xrandr --listmonitors
    "geometry": env("AS_GEOMETRY", ""),      # x,y,w,h fixo; vazio = acha o monitor pelo xrandr
    # Instrumentos ligados (/dev/shm/wind_active, do windscreen): vento e ancora lado a lado
    # na DSI. Vazio = ignora o windscreen.
    "wind_flag": env("AS_WIND_FLAG", "/dev/shm/wind_active"),
    # Meio a meio: a pagina do windscreen (layout compacto) embutida numa metade da DSI.
    "wind_url": env("AS_WIND_URL", "http://localhost:8099/?layout=half"),
    "split_side": env("AS_SPLIT_SIDE", "right"),  # lado da ancora: right (padrao) ou left
    # Desliga protetor de tela / DPMS do X enquanto fundeado (o apagar fica com o backlight).
    "no_dpms": env("AS_NO_DPMS", True),
    # Backlight acendido no alarme; vazio = o primeiro de /sys/class/backlight. "off" = nao mexe.
    "backlight": env("AS_BACKLIGHT", ""),
    # Alarme que some sozinho (barco no limite do raio): a janela fica mais isto (s), pra DSI
    # nao piscar entre a tela do vento e a do alarme. Silenciar fecha na hora.
    "alarm_hold_s": env("AS_ALARM_HOLD_S", 15.0),
    "track_every_s": 30,
    "track_hours": 24,
    "track_save_s": 300,  # a trilha vai pro disco a cada 5 min (ancora e raio: na hora)
    "idle_s": 30.0,       # sem nada do Signal K por isso: manda ping (e reconecta se nao responder)
    "max_streams": 20,    # paginas abertas ao mesmo tempo (SSE), sem contar o proprio Pi
    "max_conns": 64,      # conexoes HTTP simultaneas, sem contar o proprio Pi
    "http_timeout_s": 30,
}

__version__ = "0.6.0"

log = logging.getLogger("anchorscreen")
mono = time.monotonic  # idades e prazos: imune a acerto do relogio (Pi sem RTC)

# Gravidade dos estados de notificacao do Signal K (normal < alert < warn < alarm < emergency).
# "nominal" e um estado da especificacao equivalente a normal. Estado desconhecido = alarm.
RANK = {"normal": 0, "nominal": 0, "alert": 1, "warn": 2, "alarm": 3, "emergency": 4}
EARTH_R = 6371008.8  # raio medio da Terra (m)

MSG_NOPOS = "No position received"                          # plugin, src/index.ts
MSG_INCOMPLETE = "The anchoring process has not been completed"


def distance_m(lat1, lon1, lat2, lon2):
    """Distancia (m) entre dois pontos, haversine."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(min(1.0, math.sqrt(a)))


def bearing_deg(lat1, lon1, lat2, lon2):
    """Rumo verdadeiro (graus, 0..360) de 1 para 2."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def system_uptime(path="/proc/uptime"):
    """Segundos desde o boot do sistema, ou None (fora do Linux, sem /proc)."""
    try:
        with open(path) as f:
            v = float(f.read().split()[0])
        return v if math.isfinite(v) and v >= 0 else None
    except (OSError, ValueError, IndexError):
        return None


def finite(v):
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) else None


def latlon(v):
    """(lat, lon) de um valor de posicao do Signal K, ou None se nao for uma posicao valida."""
    if not isinstance(v, dict):
        return None
    lat, lon = finite(v.get("latitude")), finite(v.get("longitude"))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return (lat, lon)


ISO_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?(Z|z|([+-]\d{2}):?(\d{2}))?$")


def iso_epoch(ts):
    """Timestamp ISO do Signal K -> segundos epoch (None se nao der)."""
    if not ts or not isinstance(ts, str):
        return None
    m = ISO_RE.match(ts.strip())
    if not m:
        return None
    try:
        dt = datetime.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None
    off = 0
    if m.group(3) and m.group(3) not in ("Z", "z"):
        sign = -1 if m.group(3)[0] == "-" else 1
        off = sign * (abs(int(m.group(4))) * 3600 + int(m.group(5)) * 60)
    return dt.timestamp() + float(m.group(2) or 0) - off


def out_text(d, r):
    """"41 m de 40 m"; com decimal quando o arredondamento empataria ("40,3 m de 40 m")."""
    if round(d) <= round(r):
        return ("%.1f m de %.0f m" % (max(math.ceil(d * 10) / 10, r + 0.1), r)).replace(".", ",", 1)
    return "%.0f m de %.0f m" % (d, r)


# --------------------------------------------------------------------------------------
# Signal K: token, REST e WebSocket
# --------------------------------------------------------------------------------------
def sk_token():
    """Token do Signal K: variavel AS_SK_TOKEN ou o arquivo sk-token (lido a cada uso)."""
    if CFG["sk_token"]:
        return CFG["sk_token"].strip()
    try:
        with open(CFG["sk_token_file"]) as f:
            return f.read().strip()
    except OSError:
        return ""


def sk_url(path):
    return "http://{}:{}{}".format(CFG["sk_host"], CFG["sk_port"], path)


def sk_request(path, body=None, timeout=8):
    """GET (body None) ou POST JSON no Signal K. Devolve (status, json ou None).
    status 0 = sem resposta. Nunca levanta excecao."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(sk_url(path), data=data, method="GET" if body is None else "POST")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    tok = sk_token()
    if tok:
        req.add_header("Authorization", "Bearer " + tok)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(1 << 20)
            status = r.status
    except urllib.error.HTTPError as e:
        try:
            raw = e.read(1 << 16)
        except Exception:
            raw = b""
        status = e.code
    except Exception as e:  # sem rede, recusado, timeout...
        log.debug("Signal K %s: %s", path, e)
        return 0, None
    try:
        return status, json.loads(raw.decode("utf-8")) if raw else None
    except (ValueError, UnicodeDecodeError):
        return status, None


PLUGIN_MSGS = {  # mensagens do plugin (src/index.ts) traduzidas pra tela
    "no position available": "sem posição do GPS",
    "the anchor has not been dropped": "a âncora não foi solta",
    "no length provided": "comprimento do cabo não informado",
    "can't save config": "o plugin não conseguiu salvar o estado",
}


def plugin_call(cmd, body):
    """Comando pro signalk-anchoralarm-plugin (POST /plugins/anchoralarm/<cmd>).
    Devolve (ok, mensagem em pt-BR)."""
    status, j = sk_request("/plugins/anchoralarm/" + cmd, body)
    msg = j.get("message") if isinstance(j, dict) else None
    if status == 200 and not (isinstance(j, dict) and j.get("state") == "FAILED"):
        return True, ""
    if status == 0:
        return False, "o Signal K não respondeu"
    if msg:
        return False, PLUGIN_MSGS.get(msg, str(msg)[:200])
    if status in (401, 403):
        return False, "o Signal K recusou o comando: o token precisa de permissão de escrita (veja o README)"
    if status == 404:
        return False, "plugin de alarme de âncora não encontrado no Signal K (instalado e ativado?)"
    return False, "o Signal K respondeu HTTP %s" % status


def sk_needs_login():
    """True se o Signal K recusa leitura com o token atual (ou sem token). Nesse caso o
    WebSocket conecta mas nao manda dado nenhum, entao a REST e o unico jeito de perceber."""
    status, _ = sk_request("/signalk/v1/api/vessels/self", timeout=5)
    return status in (401, 403)


def plugin_present():
    """True/False se o plugin responde no Signal K; None se nao deu pra saber (ex.: 401)."""
    status, _ = sk_request("/plugins/anchoralarm/getTrack", timeout=5)
    if status == 200:
        return True
    if status == 404:
        return False
    return None


class WSClient:
    """Cliente WebSocket minimo (RFC 6455), so o necessario pra assinar o Signal K."""

    def __init__(self, host, port, path, token=""):
        self.host, self.port, self.path = host, port, path
        self.token = token
        self.sock = None
        self.buf = b""
        self.ping_out = False

    def connect(self):
        s = socket.create_connection((self.host, self.port), timeout=10)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            "GET {} HTTP/1.1\r\nHost: {}:{}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            "Sec-WebSocket-Key: {}\r\nSec-WebSocket-Version: 13\r\n{}\r\n"
        ).format(self.path, self.host, self.port, key,
                 "Authorization: Bearer {}\r\n".format(self.token) if self.token else "")
        s.sendall(req.encode())
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = s.recv(4096)
            if not chunk:
                raise ConnectionError("conexao fechada no handshake")
            data += chunk
            if len(data) > 65536:
                raise ConnectionError("handshake grande demais")
        head, self.buf = data.split(b"\r\n\r\n", 1)
        status = head.split(b"\r\n", 1)[0]
        if b" 101 " not in status + b" ":
            msg = status.decode(errors="replace")
            if b" 401 " in status + b" ":
                msg += " (token do Signal K invalido ou expirado: gere outro, veja o README)"
            raise ConnectionError("handshake recusado: " + msg)
        # Sem dado por idle_s manda um ping; sem resposta ate o proximo timeout, a conexao
        # esta morta (meia-aberta) e reconecta.
        s.settimeout(CFG["idle_s"])
        self.sock = s

    def _read(self, n):
        while len(self.buf) < n:
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                if self.ping_out:
                    raise ConnectionError("servidor nao respondeu ao ping")
                self.ping_out = True
                self._send_frame(0x9, b"as")
                continue
            self.ping_out = False
            if not chunk:
                raise ConnectionError("conexao fechada")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _send_frame(self, opcode, payload):
        hdr = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126)
            hdr += struct.pack("!H", n)
        else:
            hdr.append(0x80 | 127)
            hdr += struct.pack("!Q", n)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(hdr) + mask + masked)

    def send_text(self, text):
        self._send_frame(0x1, text.encode())

    def recv_text(self):
        parts = []
        total = 0
        while True:
            b1, b2 = self._read(2)
            fin, op = b1 & 0x80, b1 & 0x0F
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._read(8))[0]
            total += n
            if total > (16 << 20):
                raise ConnectionError("mensagem grande demais do Signal K")
            mask = self._read(4) if b2 & 0x80 else None
            payload = self._read(n)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if op == 0x9:  # ping
                self._send_frame(0xA, payload)
                continue
            if op == 0xA:  # pong
                continue
            if op == 0x8:
                raise ConnectionError("servidor fechou o websocket")
            parts.append(payload)
            if fin:
                return b"".join(parts).decode("utf-8", errors="replace")

    def close(self):
        try:
            if self.sock:
                self.sock.close()
        except OSError:
            pass
        self.sock = None


ANCHOR_PATHS = ("position", "maxRadius", "currentRadius", "warningRadius", "bearingTrue",
                "distanceFromBow", "rodeLength", "fudgeFactor")


def signalk_reader(anchor, stop):
    path = "/signalk/v1/stream?subscribe=none"
    sub = {
        "context": "vessels.self",
        "subscribe": [{"path": "navigation.position", "policy": "instant", "minPeriod": 1000},
                      {"path": "navigation.speedOverGround", "policy": "instant", "minPeriod": 2000},
                      {"path": "notifications.navigation.anchor", "policy": "instant"}]
        + [{"path": "navigation.anchor." + p, "policy": "instant"} for p in ANCHOR_PATHS],
    }
    delay = 2
    while not stop.is_set():
        tok = sk_token()
        ws = WSClient(CFG["sk_host"], CFG["sk_port"], path, tok)
        try:
            ws.connect()
            need = sk_needs_login()
            anchor.on_connect(auth=("invalid" if tok else "missing") if need else None,
                              plugin=None if need else plugin_present())
            if need:
                log.warning("o Signal K exige login e nao vai mandar dado nenhum: %s. Veja no README "
                            "a secao sobre o token.",
                            "o token foi recusado (invalido, expirado ou sem permissao)" if tok
                            else "\"Allow Readonly Access\" esta desligado e nao ha token")
            else:
                anchor.load_snapshot()
            ws.send_text(json.dumps(sub))
            log.info("conectado ao Signal K %s:%s%s", CFG["sk_host"], CFG["sk_port"],
                     " com token" if tok else "")
            delay = 2
            seen = set()  # so o primeiro valor de cada caminho pode ser o velho do cache
            while not stop.is_set():
                try:
                    msg = json.loads(ws.recv_text())
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                updates = msg.get("updates")
                for upd in updates if isinstance(updates, list) else []:
                    if not isinstance(upd, dict):
                        continue
                    ts = iso_epoch(upd.get("timestamp"))
                    values = upd.get("values")
                    for pv in values if isinstance(values, list) else []:
                        if not isinstance(pv, dict) or not isinstance(pv.get("path"), str):
                            continue
                        p = pv["path"]
                        first = p not in seen
                        seen.add(p)
                        # dado velho re-enviado do cache na conexao (so na primeira vez: um
                        # relogio do Pi adiantado nao pode transformar todo dado em velho)
                        stale = first and ts is not None and time.time() - ts > 30
                        anchor.on_value(p, pv.get("value"), ts=ts, stale=stale)
        except Exception as e:
            if " 401 " in str(e):
                anchor.set_auth("invalid")
            log.warning("Signal K: %s (tentando de novo em %ss)", e, delay)
        finally:
            ws.close()
            anchor.on_disconnect()
        stop.wait(delay)
        delay = min(delay * 2, 30)


# --------------------------------------------------------------------------------------
# Som: WAVs gerados aqui mesmo (sem arquivo de terceiros) e tocados em loop pelo aplay
# --------------------------------------------------------------------------------------
RATE = 22050
SOUND_KINDS = ("alarm", "warn", "fault")
SELFTEST_TIMEOUT_S = 3.0   # aplay de 0,2 s de silencio que passa disso: dispositivo travado
SELFTEST_RETRY_S = 60.0    # com erro de som, refaz o autoteste a cada isto (s)


def _tone(freq_fn, secs, amp=0.85):
    """Amostras 16 bits de um tom (freq_fn(t) em Hz), levemente saturado (mais alto em
    alto-falante pequeno) e com 5 ms de rampa nas pontas (sem estalo)."""
    n = int(secs * RATE)
    out = []
    phase = 0.0
    ramp = int(0.005 * RATE)
    for i in range(n):
        t = i / RATE
        phase += 2 * math.pi * freq_fn(t) / RATE
        v = math.tanh(2.5 * math.sin(phase)) / math.tanh(2.5)
        g = min(1.0, i / ramp, (n - 1 - i) / ramp) if ramp else 1.0
        out.append(int(32767 * amp * v * g))
    return out


def _silence(secs):
    return [0] * int(secs * RATE)


def build_sounds(folder):
    """alarm: sirene de dois tons (fora do raio). warn: dois bipes curtos (raio de aviso).
    fault: tom descendo (falha do sistema: Signal K, GPS ou plugin). Devolve {nome: arquivo}."""
    pats = {
        "alarm": [_tone(lambda t: 2400, 0.22), _tone(lambda t: 1800, 0.22)] * 4 + [_silence(0.15)],
        "warn": [_tone(lambda t: 1500, 0.12), _silence(0.1), _tone(lambda t: 1500, 0.12), _silence(2.0)],
        "fault": [_tone(lambda t: 1300 - 900 * t / 0.7, 0.7), _silence(0.15),
                  _tone(lambda t: 1300 - 900 * t / 0.7, 0.7), _silence(1.2)],
    }
    os.makedirs(folder, exist_ok=True)
    files = {}
    for name, parts in pats.items():
        files[name] = _write_wav(os.path.join(folder, name + ".wav"), [s for p in parts for s in p])
    return files


def build_selftest(folder):
    """0,2 s de silencio no mesmo formato dos alarmes: o autoteste abre o dispositivo de audio
    de verdade (pega "device busy", "no such device", formato recusado) sem tocar nada."""
    os.makedirs(folder, exist_ok=True)
    return _write_wav(os.path.join(folder, "selftest.wav"), _silence(0.2))


def _write_wav(path, samples):
    tmp = path + ".tmp"
    w = wave.open(tmp, "wb")
    try:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(struct.pack("<%dh" % len(samples), *samples))
    finally:
        w.close()
    os.replace(tmp, path)
    return path


class Sound:
    def __init__(self):
        self.lock = threading.Lock()
        self.want = None         # "alarm" | "warn" | "fault" | None
        self.test_until = 0.0    # monotonic
        self.player = shutil.which(CFG["audio_player"])
        # Dois tipos de erro: fixed_error nao tem conserto sem reiniciar (sem player, sem os
        # sons) e nada o apaga; error vem de tocar (aplay que falhou) e some quando o
        # dispositivo volta a tocar (alarme ou autoteste).
        self.fixed_error = None if self.player else "player de áudio '%s' não encontrado" % CFG["audio_player"]
        self.error = None
        self.playing = None
        self.proc = None
        # Autoteste silencioso: None = ainda nao (ou o player nao e o aplay), True = o
        # dispositivo abriu e tocou o silencio, False = falhou (o erro vai em self.error).
        # Sem ele, "ok" so queria dizer "nada falhou ainda", ja que fora do alarme nada toca.
        self.verified = None
        self.selftest_m = -1e9
        self.selftest_file = None
        try:
            self.files = build_sounds(CFG["sound_dir"])
        except Exception as e:  # sem som ainda tem a tela: nunca derruba o servico
            self.files = {}
            self.fixed_error = "não consegui gerar os sons em %s: %s" % (CFG["sound_dir"], e)
        try:
            self.selftest_file = build_selftest(CFG["sound_dir"])
        except Exception as e:  # sem autoteste o som continua: so o "verified" fica None
            log.warning("som: nao consegui gerar o arquivo do autoteste: %s", e)
        if self.fixed_error:
            log.warning("som: %s - o alarme NAO vai tocar no Pi", self.fixed_error)
        self.stop_ev = threading.Event()
        self.popen = subprocess.Popen
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def set(self, kind):
        with self.lock:
            self.want = kind

    def test(self, secs=5.0):
        """Toca o alarme por secs. Ja testando: nao estende (botao apertado varias vezes)."""
        with self.lock:
            if mono() < self.test_until:
                return False
            self.test_until = mono() + secs
            return True

    def status(self):
        with self.lock:
            fixed = self.fixed_error
            if fixed is None and not all(k in self.files for k in SOUND_KINDS):
                fixed = "faltam os sons do alarme em %s" % CFG["sound_dir"]
            err = fixed or self.error
            if not self.thread.is_alive() and not self.stop_ev.is_set():
                err = "a rotina de som parou (veja o log)"
            # com erro fixo o autoteste nao prova nada (o silencio toca, a sirene nao existe)
            return {"ok": err is None, "error": err, "playing": self.playing,
                    "testing": mono() < self.test_until,
                    "verified": None if fixed else self.verified}

    def _cmd(self, path):
        if os.path.basename(self.player).startswith("aplay"):
            cmd = [self.player, "-q"]
            if CFG["audio_device"]:
                cmd += ["-D", CFG["audio_device"]]
            return cmd + [path]
        return [self.player, path]

    def _current(self):
        with self.lock:
            return "alarm" if mono() < self.test_until else self.want

    def _loop(self):
        while not self.stop_ev.is_set():
            try:
                self._play_once()
            except Exception as e:  # nunca morre: sem esta thread o alarme fica mudo
                log.exception("som: erro inesperado")
                with self.lock:
                    self.error = "erro na rotina de som: %s" % e
                    self.playing = None
                self.stop_ev.wait(2)

    def _is_aplay(self):
        return bool(self.player) and os.path.basename(self.player).startswith("aplay")

    def _selftest_due(self, now_m):
        """Na partida, e de novo a cada SELFTEST_RETRY_S enquanto houver erro de som (um
        "device busy" passageiro nao pode deixar o aviso preso: fora do alarme nada toca)."""
        if not self.selftest_file or not self._is_aplay():
            return False
        with self.lock:
            if self.fixed_error or not self.files:
                return False  # sem player ou sem os sons: nao ha o que conferir
            if self.verified is None:
                return True
            return self.error is not None and now_m - self.selftest_m >= SELFTEST_RETRY_S

    def selftest(self):
        """Toca 0,2 s de silencio no AS_AUDIO_DEVICE e guarda o resultado. Nada audivel.
        True/False = resultado; None = interrompido (pediram o alarme: ele vem antes)."""
        self.selftest_m = mono()
        name = os.path.basename(self.player)
        try:
            p = self.popen(self._cmd(self.selftest_file), stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            return self._selftest_result("autoteste: falha ao chamar %s: %s" % (self.player, e))
        self.proc = p
        deadline = mono() + SELFTEST_TIMEOUT_S
        interrupted = timed_out = stuck = False
        while p.poll() is None:
            if self._current() or self.stop_ev.is_set():
                interrupted = True
                break
            if mono() >= deadline:
                timed_out = True
                break
            time.sleep(0.02)
        if p.poll() is None:
            try:
                p.kill()
                p.wait(2)
            except subprocess.TimeoutExpired:
                stuck = True  # preso no kernel (estado D): larga e segue, a thread nao trava
            except OSError:
                pass
        err_txt = b""
        if p.stderr:
            try:
                if not stuck:
                    err_txt = p.stderr.read(2000)
            except (OSError, ValueError):
                pass
            finally:
                try:
                    p.stderr.close()
                except OSError:
                    pass
        if interrupted:
            return None
        if stuck or timed_out:
            return self._selftest_result("autoteste: %s não terminou em %.0f s (dispositivo ocupado?)"
                                         % (name, SELFTEST_TIMEOUT_S))
        if p.returncode != 0:
            return self._selftest_result("autoteste: %s saiu com código %s: %s" % (
                name, p.returncode, err_txt.decode(errors="replace").strip()[:300]))
        return self._selftest_result(None)

    def _selftest_result(self, err):
        with self.lock:
            before = (self.verified, self.error)
            self.verified = err is None
            self.error = err  # so o erro de tocar: o fixed_error nunca e apagado daqui
            if (self.verified, self.error) != before:
                if err:
                    log.warning("som: %s - o alarme NAO vai tocar no Pi", err)
                else:
                    log.info("som: autoteste ok (dispositivo %s)", CFG["audio_device"] or "padrao do ALSA")
        return err is None

    def _play_once(self):
        kind = self._current()
        if not kind and self._selftest_due(mono()):
            self.selftest()
            return
        if not kind or not self.player or kind not in self.files:
            with self.lock:
                self.playing = None
            self.stop_ev.wait(0.2)
            return
        with self.lock:
            self.playing = kind
        is_aplay = self._is_aplay()
        try:
            # aplay escreve pouco no stderr; outro player pode escrever muito e travar no pipe
            p = self.popen(self._cmd(self.files[kind]), stdout=subprocess.DEVNULL,
                                 stderr=subprocess.PIPE if is_aplay else subprocess.DEVNULL)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            with self.lock:
                self.error = "falha ao chamar %s: %s" % (self.player, e)
            log.warning("som: %s", self.error)
            self.stop_ev.wait(2)
            return
        self.proc = p
        stopped = False
        while p.poll() is None:
            if self._current() != kind or self.stop_ev.is_set():
                stopped = True
                p.terminate()
                try:
                    p.wait(2)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(2)
                break
            time.sleep(0.05)
        err = b""
        if p.stderr:
            try:
                err = p.stderr.read(2000)
            except (OSError, ValueError):
                pass
            finally:
                p.stderr.close()
        rc = p.returncode
        if stopped:
            return
        with self.lock:
            if rc == 0:
                self.error = None
                if is_aplay:
                    self.verified = True  # tocou de verdade: vale como autoteste
                return
            if is_aplay:
                self.verified = False
            new = "%s saiu com código %s: %s" % (os.path.basename(self.player), rc,
                                                 err.decode(errors="replace").strip()[:300])
            if new != self.error:
                log.warning("som: %s", new)
            self.error = new
        self.stop_ev.wait(1)  # nao entra em loop rapido com dispositivo quebrado

    def shutdown(self):
        self.stop_ev.set()
        p = self.proc
        if p and p.poll() is None:
            try:
                p.terminate()
            except OSError:
                pass


# --------------------------------------------------------------------------------------
# Estado da ancora + decisao do alarme
# --------------------------------------------------------------------------------------
class Anchor:
    def __init__(self):
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.tick_lock = threading.Lock()
        self.save_lock = threading.Lock()
        self.seq = 0
        t0 = mono()
        self.start_m = t0                # partida do servico
        # carencia que sobra do boot: AS_BOOT_GRACE_S menos o tempo que o sistema ja estava ligado
        # na partida (reinicio do servico mais tarde = sem carencia; fora do Linux = sem carencia)
        up = system_uptime()
        self.grace_s = max(0.0, CFG["boot_grace_s"] - up) if up is not None else 0.0
        self.ever_connected = False      # ja conectou ao Signal K alguma vez desde a partida
        self.sk_connected = False
        self.sk_up_m = t0                # ultima vez que estava conectado
        self.sk_auth = None              # None = ok; "missing"/"invalid" = Signal K exige token
        self.plugin_ok = None            # True/False = plugin responde/nao existe; None = nao sei
        self.pos = None
        self.pos_m = t0                  # ultima posicao nova (comeca com a carencia da partida)
        self.sog = None
        self.anchor = None               # (lat, lon) da ancora, ou None = nao esta fundeado
        self.anchor_ts = None            # horario (epoch, do Signal K) da ultima posicao da ancora
        self.max_radius = None
        self.max_radius_ts = None
        self.warn_radius = None
        self.cur_radius = None
        self.radius_m = t0               # ultima vez que o plugin publicou currentRadius
        self.bearing = None              # rumo verdadeiro da proa pra ancora (graus)
        self.dist_bow = None
        self.rode = None
        self.fudge = None
        self.notif = None                # {"state", "method", "message"}
        self.silenced = {}               # causa -> {"rank", "dist", "m"} no momento do silenciar
        self.out_since_m = None          # desde quando a distancia passa do raio (conferencia propria)
        self.track_m = None              # mono() do ultimo ponto da trilha
        self.save_ev = threading.Event() # pede gravacao a thread de gravacao (fsync fora do alarme)
        self.track = deque(maxlen=int(CFG["track_hours"] * 3600 / CFG["track_every_s"]))
        self.dirty_anchor = False        # ancora/raio mudou: grava ja
        self.dirty_track = False         # so a trilha: grava a cada track_save_s
        self.last_save_m = t0
        self.causes = []
        self.sounding = None
        self._load()

    # ---- persistencia: lembra que estava fundeado mesmo se o Signal K nao voltar
    def _load(self):
        try:
            with open(CFG["state_file"]) as f:
                d = json.load(f)
        except (OSError, ValueError):
            return
        if not isinstance(d, dict):
            return
        a = latlon(d.get("anchor") or {})
        if a:
            self.anchor = a
            self.max_radius = finite(d.get("max_radius"))
            for p in d.get("track") or []:
                if isinstance(p, list) and len(p) == 3 and all(finite(x) is not None for x in p):
                    self.track.append((float(p[0]), float(p[1]), int(p[2])))
            log.info("estava fundeado em %.5f, %.5f (raio %s): vigiando", a[0], a[1], self.max_radius)

    def save(self, force=False):
        with self.save_lock:
            with self.lock:
                if not (self.dirty_anchor or self.dirty_track or force):
                    return
                d = {"anchor": {"latitude": self.anchor[0], "longitude": self.anchor[1]} if self.anchor else None,
                     "max_radius": self.max_radius,
                     "track": [list(p) for p in self.track] if self.anchor else []}
                self.dirty_anchor = self.dirty_track = False
                self.last_save_m = mono()
            tmp = CFG["state_file"] + ".tmp"
            try:
                with open(tmp, "w") as f:
                    json.dump(d, f, separators=(",", ":"))
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, CFG["state_file"])
            except OSError as e:
                log.warning("nao consegui gravar %s: %s", CFG["state_file"], e)

    # ---- conexao
    def on_connect(self, auth, plugin=None):
        with self.lock:
            now_m = mono()
            if not self.ever_connected:
                self.ever_connected = True
                # Primeira conexao ainda dentro da carencia do boot: o GPS e o plugin ganham o
                # prazo normal contado daqui (antes da conexao nada podia chegar). Fora da
                # carencia o "sem Signal K" ja tocou: nada muda, o alarme continua sem pausa.
                if now_m - self.start_m < self.grace_s:
                    self.pos_m = max(self.pos_m, now_m)
                    self.radius_m = max(self.radius_m, now_m)
            self.sk_connected = True
            self.sk_up_m = now_m
            self.sk_auth = auth
            self.plugin_ok = plugin
            if plugin is False:
                log.warning("o plugin de alarme de ancora nao respondeu no Signal K (instalado e ativado?)")
            self._changed()

    def on_disconnect(self):
        with self.lock:
            if self.sk_connected:
                self.sk_connected = False
                self.sk_up_m = mono()
                self._changed()

    def set_auth(self, auth):
        with self.lock:
            self.sk_auth = auth
            self._changed()

    def load_snapshot(self):
        """Na conexao, le o que o Signal K tem da ancora. A assinatura so manda o que existe; a
        REST confirma o "levantada" (position null). Um 404 NAO e levantada: e o que se ve com
        o plugin parado ou o Signal K ainda subindo, justo quando os vigias sao necessarios."""
        status, j = sk_request("/signalk/v1/api/vessels/self/navigation/anchor", timeout=5)
        if status != 200 or not isinstance(j, dict):
            return
        for p in ANCHOR_PATHS:  # position primeiro: o horario dela decide se o raio e velho
            node = j.get(p)
            if isinstance(node, dict) and "value" in node:
                self.on_value("navigation.anchor." + p, node["value"], ts=iso_epoch(node.get("timestamp")))

    # ---- entrada de dados
    def _set_anchor(self, a):
        if a is None:
            if self.anchor is not None:
                log.info("ancora levantada")
                self.dirty_anchor = True
            self.anchor = self.anchor_ts = None
            self.max_radius = self.max_radius_ts = self.warn_radius = self.cur_radius = None
            self.bearing = self.dist_bow = self.rode = None
            self.track.clear()
            self.silenced.clear()
            return
        if self.anchor is None or distance_m(self.anchor[0], self.anchor[1], a[0], a[1]) > 5:
            # fundeio novo (ou ancora reposicionada): o raio antigo nao vale mais. O plugin
            # so publica maxRadius quando ele existe, entao sem isso o raio velho ficaria.
            log.info("ancora em %.5f, %.5f", a[0], a[1])
            self.track.clear()
            self.silenced.clear()
            self._forget_radius()
            self.radius_m = mono()
            self.dirty_anchor = True
        self.anchor = a

    def _forget_radius(self):
        if self.max_radius is not None:
            self.dirty_anchor = True
        self.max_radius = self.max_radius_ts = self.warn_radius = self.cur_radius = None

    def on_value(self, path, value, ts=None, stale=False):
        if not isinstance(path, str):
            return
        with self.lock:
            if path == "navigation.position":
                p = latlon(value)
                if p and not stale:
                    self.pos, self.pos_m = p, mono()
                    self._track()
            elif path == "navigation.speedOverGround":
                self.sog = finite(value)
            elif path == "notifications.navigation.anchor":
                if isinstance(value, dict):
                    st = value.get("state")
                    meth = value.get("method")
                    self.notif = {"state": st if isinstance(st, str) else "alarm",
                                  "method": [m for m in meth if isinstance(m, str)] if isinstance(meth, list) else [],
                                  "message": str(value.get("message") or "")[:200]}
                else:
                    self.notif = None
            elif path.startswith("navigation.anchor."):
                self._anchor_value(path[len("navigation.anchor."):], value, ts)
            else:
                return
            self._changed()

    def _anchor_value(self, k, value, ts):
        if k == "position":
            if value is None:
                self._set_anchor(None)
                return
            a = latlon(value)
            if not a:
                return
            self._set_anchor(a)
            if ts is not None:
                self.anchor_ts = ts
                # o plugin republica position e maxRadius juntos a cada posicao: raio muito mais
                # velho que a ancora e de um fundeio anterior (re-solta sem raio)
                if self.max_radius_ts is not None and ts - self.max_radius_ts > 10:
                    self._forget_radius()
            return
        if k == "maxRadius":
            v = finite(value)
            if v is not None and v > 0:
                if ts is not None and self.anchor_ts is not None and self.anchor_ts - ts > 10:
                    return  # raio velho (cache) de um fundeio anterior
                if v != self.max_radius:
                    self.dirty_anchor = True
                self.max_radius, self.max_radius_ts = v, ts
            else:
                self._forget_radius()
        elif k == "warningRadius":
            v = finite(value)
            self.warn_radius = v if v and v > 0 and self.max_radius else None
        elif k == "currentRadius":
            self.cur_radius = finite(value)
            if self.cur_radius is not None and self.anchor:
                self.radius_m = mono()
        elif k == "bearingTrue":
            v = finite(value)
            self.bearing = None if v is None else math.degrees(v) % 360.0
        elif k == "distanceFromBow":
            self.dist_bow = finite(value)
        elif k == "rodeLength":
            self.rode = finite(value)
        elif k == "fudgeFactor":
            self.fudge = finite(value)

    def _track(self):
        if not self.anchor:
            return
        now_m = mono()
        if not self.track or self.track_m is None or now_m - self.track_m >= CFG["track_every_s"]:
            self.track.append((round(self.pos[0], 6), round(self.pos[1], 6), int(time.time())))
            self.track_m = now_m
            self.dirty_track = True

    def _changed(self):
        self.seq += 1
        self.cond.notify_all()

    # ---- comandos vindos da pagina (o plugin confirma pelo Signal K)
    def after_drop(self):
        with self.lock:
            self._forget_radius()  # o plugin solta sem raio: nao herda o do fundeio anterior
            self.radius_m = mono()
            self._changed()
        self.save(force=True)

    def after_raise(self):
        with self.lock:
            self._set_anchor(None)
            self._changed()
        self.save(force=True)

    def silence(self):
        with self.lock:
            d = self.distance_now()
            n = 0
            for c in self.causes:
                if c["sound"] and not c["silenced"]:
                    self.silenced[c["id"]] = {"rank": c["rank"], "dist": d, "m": mono()}
                    n += 1
            self._changed()
            return n

    # ---- decisao do alarme
    def own_distance(self):
        if self.anchor and self.pos:
            return distance_m(self.pos[0], self.pos[1], self.anchor[0], self.anchor[1])
        return None

    def distance_now(self, now_m=None):
        """Distancia do plugin (da proa, com o ajuste da antena) se recente; senao a nossa."""
        now_m = now_m or mono()
        if self.cur_radius is not None and now_m - self.radius_m < 5:
            return self.cur_radius
        return self.own_distance()

    def _plugin_cause(self, now_m):
        """Classifica a notificacao do plugin. Cada tipo e uma causa separada: silenciar um nao
        silencia outro. Alarme (rank >= 3) toca mesmo se outro app tirou "sound" do method: o
        plugin copia o method antigo enquanto o estado nao volta a normal (getAnchorAlarmDelta),
        e um aviso silenciado em outro app deixaria mudo o alarme de garrar que vem depois."""
        n = self.notif
        r = RANK.get(n["state"], 3) if n else 0
        if r <= 0:
            return None
        msg = n["message"]
        has_sound = "sound" in n["method"]
        if msg == MSG_NOPOS:
            # O plugin 2.0.1 nunca limpa esse alarme (startWatchingPosition compara
            # alarmSent === null, que nunca e verdade). Com posicao chegando, e alarme velho:
            # ignora. Sem posicao, o nosso no_pos ja toca.
            if now_m - self.pos_m < CFG["pos_stale_s"]:
                return None
            return {"id": "plugin_nopos", "rank": max(r, 3), "kind": "fault", "sound": True,
                    "text": "o plugin não recebe posição do GPS"}
        if msg == MSG_INCOMPLETE:
            return {"id": "plugin_incomplete", "rank": r, "kind": "warn", "sound": r >= 3 or has_sound,
                    "text": "fundeio não concluído: defina o raio"}
        d = self.distance_now(now_m)
        out = self.max_radius is not None and d is not None and d > self.max_radius
        if out or (r >= 3 and n["state"] != "warn"):
            text = ("fora do raio: " + out_text(d, self.max_radius)) if out else (
                "alarme de âncora (%s)" % n["state"])
            return {"id": "plugin_out", "rank": max(r, 3), "kind": "alarm", "sound": True, "text": text}
        text = ("passou do raio de aviso (%.0f m)" % self.warn_radius) if self.warn_radius else "aviso de âncora"
        return {"id": "plugin_warn", "rank": r, "kind": "warn", "sound": has_sound, "text": text}

    def evaluate(self, now_m=None, sound_err=None):
        """Lista de causas de alarme agora. Cada uma: id, rank (gravidade), kind (som), texto,
        sound (se deve tocar), silenced. Chamado com o lock. Sem ancora: nada (notificacao que
        sobrou do plugin depois de levantar nao toca)."""
        now_m = now_m or mono()
        causes = []
        backup = None
        if self.anchor is None:
            self.out_since_m = None
        else:
            pc = self._plugin_cause(now_m)
            if pc:
                causes.append(pc)
            # Os prazos contam do ultimo dado bom, nao da (re)conexao: um Signal K reiniciando
            # em loop (sobe 20 s, cai 2 s) nao pode zerar a vigia. So antes da primeira conexao,
            # e so logo depois do boot do Pi, vale a carencia (o Signal K demora a subir). Os
            # prazos normais continuam valendo como minimo.
            grace = 0.0 if self.ever_connected else self.grace_s
            if not self.sk_connected and now_m - self.sk_up_m >= max(CFG["sk_lost_s"], grace):
                causes.append({"id": "sk_down", "rank": 3, "kind": "fault", "sound": True,
                               "text": "sem conexão com o Signal K"})
            elif self.sk_connected and self.sk_auth:
                causes.append({"id": "sk_auth", "rank": 3, "kind": "fault", "sound": True,
                               "text": "o Signal K pede login (token)"})
            elif now_m - self.pos_m >= max(CFG["pos_stale_s"], grace):
                causes.append({"id": "no_pos", "rank": 3, "kind": "fault", "sound": True,
                               "text": "GPS sem posição"})
            elif now_m - self.radius_m >= max(CFG["plugin_stale_s"], grace):
                # o plugin publica currentRadius a cada posicao recebida (checkPosition)
                causes.append({"id": "plugin_silent", "rank": 2, "kind": "fault", "sound": True,
                               "text": "o plugin de âncora não está publicando"
                                       + (" (não encontrado no Signal K)" if self.plugin_ok is False else "")})
                d = self.own_distance()
                if d is not None and self.max_radius and d > self.max_radius:
                    backup = d
            # Conferencia propria do raio, independente da notificacao do plugin: ele pode
            # ficar preso em "No position received" (mesmo estado = nao manda outra) ou em
            # normal/aviso. Espera out_confirm_s para respeitar o atraso do plugin e ignorar um
            # salto isolado do GPS.
            d_out = self.distance_now(now_m)
            if self.max_radius and d_out is not None and d_out > self.max_radius:
                if self.out_since_m is None:
                    self.out_since_m = now_m
                # ja tocava por estar fora (o plugin trocou o alarme por "No position
                # received" no meio): continua sem esperar
                was_out = any(c["id"] in ("plugin_out", "backup_out") for c in self.causes)
                if (backup is None and not any(c["id"] == "plugin_out" for c in causes)
                        and (was_out or now_m - self.out_since_m >= CFG["out_confirm_s"])):
                    backup = d_out
            else:
                self.out_since_m = None
            if backup is not None:
                causes.append({"id": "backup_out", "rank": 4, "kind": "alarm", "sound": True,
                               "text": "fora do raio: %s (conferido pelo anchorscreen)"
                                       % out_text(backup, self.max_radius)})
            if sound_err:
                causes.append({"id": "no_sound", "rank": 2, "kind": "fault", "sound": False,
                               "text": "o Pi não consegue tocar o alarme: " + sound_err})
        # silenciar vale ate a causa sumir (voltar ao normal); toca de novo se piorar ou se o
        # barco se afastar mais silence_rearm_m desde o silenciar
        ids = {c["id"] for c in causes}
        # fora do raio pelo plugin ou pela conferencia propria e o mesmo alarme: o silencio passa
        for x, y in (("plugin_out", "backup_out"), ("backup_out", "plugin_out")):
            if y in ids and x not in ids and x in self.silenced and y not in self.silenced:
                self.silenced[y] = self.silenced[x]
        for k in list(self.silenced):
            if k not in ids:
                del self.silenced[k]
        d = self.distance_now(now_m)
        for c in causes:
            s = self.silenced.get(c["id"])
            c["silenced"] = False
            if not (c["sound"] and s):
                continue
            rearm = (CFG["silence_rearm_m"] > 0 and d is not None and s["dist"] is not None
                     and d - s["dist"] > CFG["silence_rearm_m"])
            # falha de dado: nao ha distancia para re-armar, entao re-arma por tempo
            rearm_t = (c["kind"] == "fault" and CFG["silence_fault_s"] > 0
                       and now_m - s.get("m", now_m) >= CFG["silence_fault_s"])
            if c["rank"] > s["rank"] or rearm or rearm_t:
                del self.silenced[c["id"]]
                if rearm:
                    c["text"] += " (afastou mais %.0f m desde o silenciar)" % (d - s["dist"])
                elif rearm_t:
                    c["text"] += " (continua depois de %.0f min silenciado)" % (CFG["silence_fault_s"] / 60)
            else:
                c["silenced"] = True
        return causes

    def tick(self, sound):
        """Recalcula o alarme, liga/desliga o som e os flags. Chamado a cada 1 s (e logo
        depois de silenciar). O tick_lock mantem a ordem: o som nunca volta por um tick velho."""
        with self.tick_lock:
            sst = sound.status()
            with self.lock:
                if self.sk_connected:
                    self.sk_up_m = mono()
                causes = self.evaluate(sound_err=None if sst["ok"] else sst["error"])
                ring = [c for c in causes if c["sound"] and not c["silenced"]]
                kind = None
                for k in ("alarm", "fault", "warn"):
                    if any(c["kind"] == k for c in ring):
                        kind = k
                        break
                sig = [(c["id"], c["silenced"]) for c in causes]
                if sig != [(c["id"], c["silenced"]) for c in self.causes] or kind != self.sounding:
                    if causes:
                        log.warning("alarme: %s", "; ".join(
                            "%s (%s%s)" % (c["text"], c["id"], ", silenciado" if c["silenced"]
                                           else "" if c["sound"] else ", sem som") for c in causes))
                    elif self.causes:
                        log.info("alarme: tudo normal")
                    self._changed()
                self.causes, self.sounding = causes, kind
                active = self.anchor is not None
                save_now = self.dirty_anchor or (
                    self.dirty_track and mono() - self.last_save_m >= CFG["track_save_s"])
            sound.set(kind)
            set_flag(CFG["flag_active"], active)
            set_flag(CFG["flag_alarm"], kind is not None)
        if save_now:
            self.save_ev.set()  # fsync no cartao SD pode travar segundos: fora da thread do alarme

    def state(self, extra=None):
        now_m = mono()
        with self.lock:
            d = self.distance_now(now_m)
            st = {
                "v": __version__,
                "now": time.time(),
                "sk": {"connected": self.sk_connected, "auth": self.sk_auth, "plugin": self.plugin_ok},
                "pos": self.pos,
                "pos_age": now_m - self.pos_m if self.pos else None,
                "sog": self.sog,
                "anchor": self.anchor,
                "max_radius": self.max_radius,
                "warn_radius": self.warn_radius,
                "distance": d,
                "bearing": self.bearing if self.bearing is not None else (
                    bearing_deg(self.pos[0], self.pos[1], self.anchor[0], self.anchor[1])
                    if self.pos and self.anchor else None),
                "dist_bow": self.dist_bow,
                "rode": self.rode,
                "fudge": self.fudge,
                "radius_margin": CFG["radius_margin_m"],
                "silence_rearm": CFG["silence_rearm_m"],
                "silence_fault": CFG["silence_fault_s"],
                "causes": self.causes,
                "sounding": self.sounding,
                "track_n": len(self.track),
                "track_last": self.track[-1][2] if self.track else None,
            }
        if extra:
            st.update(extra)
        return st

    def track_list(self):
        with self.lock:
            return [list(p) for p in self.track]


_flag_state = {}
_flag_lock = threading.Lock()


def set_flag(path, on):
    """Arquivo-flag em /dev/shm (contrato com o windscreen e o screen-idle.sh). So mexe quando
    muda, e recria se alguem apagou."""
    if not path:
        return
    with _flag_lock:
        exists = os.path.exists(path)
        if on == exists and _flag_state.get(path) == on:
            if on:
                try:
                    if abs(time.time() - os.stat(path).st_mtime) >= 10:
                        os.utime(path, None)  # "estou vivo": o outro app ignora flag velho
                except OSError:
                    pass
            return
        try:
            if on:
                with open(path, "w") as f:
                    f.write(str(int(time.time())))
            elif exists:
                os.remove(path)
            _flag_state[path] = on
        except OSError as e:
            if _flag_state.get(path) != "err":
                log.warning("flag %s: %s", path, e)
                _flag_state[path] = "err"


# --------------------------------------------------------------------------------------
# Telinha DSI: Chromium em kiosk (mesma ideia do windscreen)
# --------------------------------------------------------------------------------------
MONITOR_RE = re.compile(r"(\d+)/\d+x(\d+)/\d+\+(-?\d+)\+(-?\d+)")


def parse_monitors(out, name):
    """[x, y, w, h] do monitor cujo nome contem `name` na saida do `xrandr --listmonitors`
    (ex.: " 1: +DSI-1 800/155x480/86+1920+0  DSI-1"). None se nao achar."""
    for line in (out or "").splitlines()[1:]:
        parts = line.split()
        if len(parts) < 4 or name not in parts[-1]:
            continue
        m = MONITOR_RE.search(line)
        if m:
            w, h, x, y = (int(v) for v in m.groups())
            return [x, y, w, h]
    return None


def kiosk_mode(active, alarm, wind):
    """O que a DSI mostra. None = nada do anchorscreen (janela fechada).
    - ancora no fundo, instrumentos desligados: ancora em tela cheia ("full");
    - ancora no fundo e instrumentos ligados: meio a meio, vento e ancora ("split");
    - alarme tocando (nao silenciado): ancora em tela cheia ("alarm").
    E sempre a mesma janela: muda so o layout da pagina, nada pisca."""
    if not active:
        return None
    if alarm:
        return "alarm"
    if wind:
        return "split"
    return "full"


def flag_fresh(path, max_age=60.0):
    """Arquivo-flag existe e foi renovado ha pouco (o dono dele esta vivo)."""
    if not path:
        return False
    try:
        return abs(time.time() - os.stat(path).st_mtime) < max_age  # abs: relogio que pulou
    except OSError:
        return False


def placed_ok(w, g):
    """A janela do kiosk esta no monitor? Centro dentro dele e tela do tamanho dele."""
    try:
        x, y, wd, ht = (int(v) for v in g)
        dpr = float(w.get("dpr") or 1) or 1
        cx = (float(w["x"]) + float(w["ow"]) / 2) * dpr
        cy = (float(w["y"]) + float(w["oh"]) / 2) * dpr
        sw, sh = float(w["sw"]) * dpr, float(w["sh"]) * dpr
    except (KeyError, TypeError, ValueError, AttributeError):
        return True  # relatorio estranho: nao mexe
    inside = x <= cx < x + wd and y <= cy < y + ht
    same_size = abs(sw - wd) <= 2 and abs(sh - ht) <= 2
    return inside and same_size


class Kiosk:
    """Abre/fecha a pagina na DSI conforme a ancora, o alarme e a tela de vento. Roda na
    propria thread: xrandr/xset/Chromium lentos nunca atrasam o laco do alarme.
    Nunca troca modo de video (xrandr --mode derruba o driver vc4 do Pi): so le o layout."""

    def __init__(self, anchor, run=subprocess.run, popen=subprocess.Popen, clock=mono):
        self.anchor = anchor
        self.run, self.popen, self.clock = run, popen, clock
        self.mode = None
        self.proc = None
        self.geo = None
        self.last_launch = -1e9
        self.last_wake = -1e9
        self.last_dpms = -1e9
        self.last_geo_check = -1e9
        self.last_xrandr = -1e9   # ultima leitura do xrandr na checagem de hotplug
        self.drm_sig = None       # estado dos conectores em /sys/class/drm na ultima leitura
        self.drm_changed = -1e9   # quando esse estado mudou (a TV ligou/desligou)
        self.drm_glob = "/sys/class/drm/card*-*/status"
        self.last_where_check = -1e9
        self.last_backlight = -1e9
        self.where = None
        self.where_t = -1e9
        self.misplaced_since = None
        self.where_fixes = []
        self.warned = set()
        self.alarm_m = -1e9      # ultima vez que o alarme tocava
        self.last_up = -1e9      # ultima vez que a janela estava aberta (ou fechada de proposito)
        self.retry_s = 15.0      # espera entre tentativas de abrir o Chromium (cresce se ele cai)
        self.lock = threading.Lock()
        self.where_lock = threading.Lock()  # /api/where nunca espera xrandr/Chromium

    # ---- X
    def _xenv(self):
        e = os.environ.copy()
        e["DISPLAY"] = CFG["display"]
        e["XAUTHORITY"] = CFG["xauthority"]
        return e

    def _x(self, args):
        try:
            return self.run(args, env=self._xenv(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=5, universal_newlines=True).stdout or ""
        except (OSError, subprocess.SubprocessError) as e:
            self._warn_once(args[0], "%s: %s" % (args[0], e))
            return ""

    def _warn_once(self, key, msg):
        if key not in self.warned:
            self.warned.add(key)
            log.warning("kiosk: %s", msg)

    def _wake_x(self, now):
        """Zera o protetor de tela e liga a imagem (DPMS). O backlight fica com o screen-idle."""
        self._x(["xset", "s", "reset"])
        self._x(["xset", "dpms", "force", "on"])
        self.last_wake = now

    def _keep_x(self, now):
        if CFG["no_dpms"] and now - self.last_dpms >= 60:
            self.last_dpms = now
            self._x(["xset", "s", "off", "s", "noblank", "-dpms"])

    def _backlight(self, now):
        """No alarme: acende o backlight (sysfs, seguro), caso o script de apagar nao exista."""
        if CFG["backlight"] == "off" or now - self.last_backlight < 10:
            return
        self.last_backlight = now
        d = CFG["backlight"]
        if not d:
            try:
                names = sorted(os.listdir("/sys/class/backlight"))
            except OSError:
                return
            if not names:
                return
            d = os.path.join("/sys/class/backlight", names[0])
        p = os.path.join(d, "bl_power")
        try:
            with open(p) as f:
                if f.read().strip() == "0":
                    return
            with open(p, "w") as f:
                f.write("0")
            log.info("kiosk: backlight aceso para o alarme")
        except OSError as e:
            self._warn_once("backlight", "nao consegui acender o backlight (%s): %s" % (p, e))

    def _geometry(self, strict=False):
        if CFG["geometry"]:
            try:
                g = [int(v) for v in CFG["geometry"].split(",")]
                if len(g) == 4:
                    return g
            except ValueError:
                pass
            self._warn_once("geometry", "AS_GEOMETRY invalido (x,y,w,h): %r" % CFG["geometry"])
        # --current: so le o layout que o X ja tem. Sem ele o xrandr manda o X sondar todas as
        # saidas (bem mais lento no Bookworm, ~140 ms contra ~60 ms no Pi 4). O X ja fica
        # sabendo do hotplug sozinho (evento do kernel), entao a leitura continua certa.
        g = parse_monitors(self._x(["xrandr", "--current", "--listmonitors"]), CFG["monitor"])
        if g is None and not strict:
            self._warn_once("monitor", "monitor %r nao encontrado no xrandr: usando 0,0 800x480" % CFG["monitor"])
            return [0, 0, 800, 480]
        return g

    def _drm_status(self):
        """Estado dos conectores de video (connected/disconnected) lido do sysfs, quase de
        graca. None = sem sysfs (ai o xrandr e lido sempre)."""
        try:
            paths = sorted(glob.glob(self.drm_glob))
            if not paths:
                return None
            out = []
            for p in paths:
                with open(p) as f:
                    out.append((p, f.read().strip()))
            return tuple(out)
        except OSError:
            return None

    def _geo_due(self, now):
        """Hora de reler o xrandr na checagem de hotplug? So quando um conector mudou no
        sysfs (e nos 30 s seguintes, enquanto o desktop arruma as telas) ou a cada 30 s de
        reserva (layout mudado sem hotplug). Sem sysfs: a cada checagem, como antes."""
        sig = self._drm_status()
        if sig is None:
            return True
        if sig != self.drm_sig:
            self.drm_sig, self.drm_changed = sig, now
        return now - self.drm_changed < 30 or now - self.last_xrandr >= 30

    # ---- Chromium
    @staticmethod
    def _browser():
        for name in ("chromium-browser", "chromium"):
            p = shutil.which(name)
            if p:
                return p
        return None

    def _launch(self, now):
        self.last_launch = now
        with self.where_lock:
            self.where = None
        exe = self._browser()
        if not exe:
            self._warn_once("chromium", "Chromium nao encontrado: a pagina continua na rede, mas nao abre sozinha")
            return
        x, y, w, h = self.geo = self._geometry()
        args = [
            exe,
            "--kiosk",
            "--app=http://localhost:{}/kiosk".format(CFG["http_port"]),
            "--window-position={},{}".format(x, y),
            "--window-size={},{}".format(w, h),
            "--user-data-dir=" + CFG["browser_profile"],
            "--noerrdialogs",
            "--disable-session-crashed-bubble",
            "--no-first-run",
            "--disable-features=Translate,TranslateUI",
            # sem atualizar componentes nem trafego de fundo (Safe Browsing, metricas...): o
            # barco muitas vezes esta sem internet ou no 4G, e o Pi so mostra uma pagina local
            "--disable-component-update",
            "--disable-background-networking",
            "--check-for-update-interval=31536000",
            "--password-store=basic",
            "--overscroll-history-navigation=0",
            "--disable-pinch",
        ]
        try:
            self.proc = self.popen(args, env=self._xenv(), stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
            log.info("kiosk: aberto no %s em %s,%s (%sx%s), pid %s", CFG["monitor"], x, y, w, h, self.proc.pid)
        except OSError as e:
            self.proc = None
            self._warn_once("launch", "falha abrindo o Chromium: %s" % e)

    def _kill(self):
        p, self.proc = self.proc, None
        if not p or p.poll() is not None:
            return
        try:
            killpg = getattr(os, "killpg", None)
            if killpg:
                killpg(p.pid, signal.SIGTERM)
            else:
                p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                if killpg:
                    killpg(p.pid, signal.SIGKILL)
                else:
                    p.kill()
        except (ProcessLookupError, PermissionError, OSError):
            pass
        log.info("kiosk: fechado")

    def _dead(self):
        return self.proc is None or self.proc.poll() is not None

    def report_where(self, d):
        """A propria pagina do kiosk diz onde a janela esta (POST /api/where, so do Pi)."""
        with self.where_lock:
            self.where = d
            self.where_t = self.clock()

    # ---- laco
    def _relaunch(self, now):
        self._kill()
        self._wake_x(now)
        self._launch(now)

    def tick(self):
        try:
            self._tick()
        finally:
            with self.lock:
                # "minha janela esta na DSI": so com ela aberta, ou reabrindo ha menos de 30 s
                # (contados de quando ela esteve aberta pela ultima vez). Sem Chromium (ou com
                # AS_KIOSK=0) o windscreen continua mostrando o vento sozinho.
                now = self.clock()
                if self.mode is None or not self._dead():
                    self.last_up = now
                up = self.mode is not None and CFG["kiosk"] and now - self.last_up < 30
            set_flag(CFG["flag_screen"], up)

    def _tick(self):
        now = self.clock()
        with self.anchor.lock:
            active = self.anchor.anchor is not None
            alarm = self.anchor.sounding is not None
            pending = bool(self.anchor.causes)  # ainda ha causa (silenciada)
        wind = flag_fresh(CFG["wind_flag"])
        with self.lock:
            if alarm:
                self.alarm_m = now
            mode = kiosk_mode(active, alarm, wind)
            if (mode in ("full", "split") and self.mode == "alarm" and not pending
                    and now - self.alarm_m < CFG["alarm_hold_s"]):
                mode = "alarm"  # sumiu sozinho agora ha pouco: segura, pra tela nao piscar
            if mode == "alarm":
                self._backlight(now)
            if mode != self.mode:
                log.info("kiosk: %s -> %s (ancora %s, alarme %s, vento %s)",
                         self.mode, mode, active, alarm, wind)
                was = self.mode
                self.mode = mode
                if mode is None:
                    self._kill()
                    return
                if was is None:
                    self.last_up = now  # comeca a contar a tolerancia da janela abrindo
                self._keep_x(now)
                self._wake_x(now)
                if was is None and CFG["kiosk"]:
                    self._relaunch(now)  # full/split/alarm: mesma janela, so o layout muda
                return
            if mode is None:
                return
            self._keep_x(now)
            if now - self.last_wake >= 10:
                self._wake_x(now)  # a DSI fica acesa a noite toda com a ancora no fundo
            if not CFG["kiosk"]:
                return
            if self.proc is not None and self.proc.poll() is not None:
                lived = now - self.last_launch
                self.retry_s = 15.0 if lived > 60 else min(self.retry_s * 2, 300.0)
                log.warning("kiosk: o Chromium fechou depois de %.0f s; tento de novo em %.0f s", lived, self.retry_s)
                self.proc = None
            if self.proc is None:
                if now - self.last_launch >= self.retry_s:
                    self._launch(now)  # caiu, ou o X ainda nao estava pronto no boot
                return
            # TV liga/desliga (hotplug HDMI) muda o layout: a DSI troca de lugar. Reabre.
            if self.geo and not CFG["geometry"] and now - self.last_geo_check >= 3:
                self.last_geo_check = now
                if self._geo_due(now):
                    self.last_xrandr = now
                    g = self._geometry(strict=True)
                    if g and g != self.geo:  # None = a DSI sumiu um instante no hotplug: espera
                        log.info("kiosk: layout das telas mudou (%s -> %s): reabrindo", self.geo, g)
                        self._relaunch(now)
                        return
            # Sem mudar o lugar da DSI, o hotplug pode jogar a janela para a TV: a pagina diz
            # onde esta a cada 2 s. Fora do lugar por 3 s: reabre (no maximo 3 vezes em 10 min).
            self.where_fixes = [t for t in self.where_fixes if now - t < 600]
            if now - self.last_where_check >= 2 and len(self.where_fixes) < 3:
                self.last_where_check = now
                with self.where_lock:
                    w, wt = self.where, self.where_t
                if w and now - wt < 6 and wt > self.last_launch + 3 and self.geo:
                    if not placed_ok(w, self.geo):
                        self.misplaced_since = self.misplaced_since or now
                        if now - self.misplaced_since >= 3:
                            log.info("kiosk: janela fora do %s: reabrindo", CFG["monitor"])
                            self.misplaced_since = None
                            self.where_fixes.append(now)
                            if len(self.where_fixes) >= 3:
                                log.warning("kiosk: 3 reaberturas em 10 min: pausando essa checagem")
                            self._relaunch(now)
                    else:
                        self.misplaced_since = None

    def screen(self, alarm=False):
        """Layout que a pagina do kiosk deve mostrar (vai no estado). Com o alarme tocando ja
        e tela cheia, sem esperar o proximo ciclo do kiosk."""
        with self.lock:
            mode = self.mode
        return "alarm" if alarm and mode in ("full", "split") else mode

    def shutdown(self):
        with self.lock:
            self._kill()
        set_flag(CFG["flag_screen"], False)


# --------------------------------------------------------------------------------------
# HTTP + SSE
# --------------------------------------------------------------------------------------
def host_allowed(host_header):
    """Aceita IP (v4/v6), localhost e os nomes de AS_ALLOWED_HOSTS. Um ataque de DNS rebinding
    chega com o nome do dominio do atacante no Host, e ai e recusado."""
    if not host_header:
        return False
    h = host_header.strip().lower()
    if h.startswith("["):
        h = h[1:].split("]", 1)[0]
    elif h.count(":") == 1:
        h = h.split(":", 1)[0]
    if h == "localhost":
        return True
    try:
        ipaddress.ip_address(h.split("%", 1)[0])
        return True
    except ValueError:
        pass
    names = [n.strip().lower() for n in CFG["allowed_hosts"].split(",") if n.strip()]
    return h in names


_nets_cache = {}


def client_allowed(addr):
    """O cliente esta numa das redes de AS_ALLOWED_NETS (LAN do barco, Tailscale, o Pi)?"""
    spec = CFG["allowed_nets"]
    nets = _nets_cache.get(spec)
    if nets is None:
        nets = []
        for n in spec.split(","):
            n = n.strip()
            if n:
                try:
                    nets.append(ipaddress.ip_network(n, strict=False))
                except ValueError:
                    log.warning("AS_ALLOWED_NETS: rede invalida %r ignorada", n)
        _nets_cache[spec] = nets
    try:
        ip = ipaddress.ip_address(str(addr).split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip.version == n.version and ip in n for n in nets)


def is_loopback(addr):
    try:
        ip = ipaddress.ip_address(str(addr).split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback


PROXY_HEADERS = ("X-Forwarded-For", "Forwarded", "X-Real-IP")


def forwarded_client(peer, xff):
    """Endereco real do cliente. Atras de um proxy reverso no proprio Pi (ex.: Caddy com o
    dominio), toda conexao chega de 127.0.0.1; o proxy diz quem e o cliente no X-Forwarded-For.
    So vale vindo do loopback (um processo do Pi), e so o ultimo endereco da lista, que e o que
    o proxy viu: os anteriores vem do proprio cliente e podem ser inventados. "" = invalido."""
    if not xff or not is_loopback(peer):
        return peer
    last = xff.split(",")[-1].strip()
    if last.startswith("["):
        last = last[1:].split("]", 1)[0]
    elif last.count(":") == 1:
        last = last.split(":", 1)[0]
    try:
        ipaddress.ip_address(last.split("%", 1)[0])
    except ValueError:
        return ""
    return last


def num_in(body, key, lo, hi):
    """Numero de body[key] dentro de [lo, hi]; None se ausente; ValueError se invalido."""
    if key not in body or body[key] is None:
        return None
    v = finite(body[key])
    if v is None or not (lo <= v <= hi):
        raise ValueError("%s deve estar entre %s e %s" % (key, lo, hi))
    return v


def make_handler(anchor, sound, kiosk=None):
    streams = threading.BoundedSemaphore(CFG["max_streams"])

    wind_origin = "{0.scheme}://{0.netloc}".format(urlparse(CFG["wind_url"]))

    def full_state():
        extra = {"sound": sound.status()}
        if kiosk is not None:
            with anchor.lock:
                ringing = anchor.sounding is not None
            extra["screen"] = kiosk.screen(ringing)
            extra["split"] = {"wind_url": CFG["wind_url"], "side": CFG["split_side"]}
        return anchor.state(extra)

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "anchorscreen"
        sys_version = ""
        timeout = CFG["http_timeout_s"]  # cliente lento/sumido nao segura a thread pra sempre

        def log_message(self, fmt, *args):
            pass

        def _headers(self, code, ctype, length=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            if length is not None:
                self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("Referrer-Policy", "no-referrer")

        def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, separators=(",", ":")).encode()
            elif isinstance(body, str):
                body = body.encode()
            if code >= 300:
                self.close_connection = True  # corpo nao lido nao vira "proxima requisicao"
            self._headers(code, ctype, len(body))
            if self.close_connection:
                self.send_header("Connection", "close")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _client(self):
            """Cliente real (o do X-Forwarded-For quando a conexao vem do proxy no Pi)."""
            xff = ",".join(self.headers.get_all("X-Forwarded-For") or [])
            return forwarded_client(self.client_address[0], xff)

        def _local(self):
            """O proprio Pi (o kiosk), e nao alguem chegando pelo proxy reverso."""
            return is_loopback(self.client_address[0]) and not any(
                self.headers.get(h) is not None for h in PROXY_HEADERS)

        def _gate(self):
            if not client_allowed(self._client()):
                self._send(403, {"error": "client network not allowed"})
                return False
            if not host_allowed(self.headers.get("Host")):
                self._send(421, {"error": "host not allowed"})
                return False
            return True

        def do_GET(self):
            if not self._gate():
                return
            u = urlparse(self.path)
            if u.path in ("/", "/index.html"):
                try:
                    with open(os.path.join(CFG["static"], "index.html"), "rb") as f:
                        body = f.read()
                except OSError:
                    return self._send(500, "index.html nao encontrado", "text/plain; charset=utf-8")
                return self._send(200, body, "text/html; charset=utf-8", {
                    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                                               "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                                               "connect-src 'self'; frame-ancestors 'self'; base-uri 'none'; "
                                               "form-action 'none'"})
            if u.path == "/kiosk":
                # moldura da DSI (so no proprio Pi): ancora + vento do windscreen lado a lado
                if not self._local():
                    return self._send(403, {"error": "local only"})
                try:
                    with open(os.path.join(CFG["static"], "kiosk.html"), "rb") as f:
                        body = f.read()
                except OSError:
                    return self._send(500, "kiosk.html nao encontrado", "text/plain; charset=utf-8")
                return self._send(200, body, "text/html; charset=utf-8", {
                    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                                               "style-src 'self' 'unsafe-inline'; connect-src 'self'; "
                                               "frame-src 'self' " + wind_origin + "; frame-ancestors 'none'; "
                                               "base-uri 'none'; form-action 'none'"})
            if u.path == "/api/state":
                return self._send(200, full_state())
            if u.path == "/api/track":
                return self._send(200, {"track": anchor.track_list()})
            if u.path == "/api/stream":
                return self._stream()
            return self._send(404, {"error": "not found"})

        def do_OPTIONS(self):
            # sem CORS: navegador de outro site nao consegue mandar comando (preflight falha)
            self._send(405, {"error": "method not allowed"})

        def _body(self):
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("Transfer-Encoding nao suportado")
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ValueError("Content-Length invalido")
            if n < 0 or n > 1024:
                raise ValueError("corpo grande demais")
            raw = self.rfile.read(n) if n > 0 else b""
            if len(raw) != n:
                raise ValueError("corpo incompleto")
            d = json.loads(raw.decode("utf-8")) if raw.strip() else {}
            if not isinstance(d, dict):
                raise ValueError("esperava um objeto JSON")
            return d

        def do_POST(self):
            if not self._gate():
                return
            # Comando so da propria pagina: o cabecalho proprio obriga um preflight de CORS
            # (que recusamos) em qualquer pagina de outra origem, e a Origin tem que bater.
            if self.headers.get("X-Anchorscreen") != "1":
                return self._send(403, {"error": "missing X-Anchorscreen header"})
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).netloc.lower() != (self.headers.get("Host") or "").lower():
                return self._send(403, {"error": "cross-origin request refused"})
            try:
                body = self._body()
            except (ValueError, UnicodeDecodeError) as e:
                return self._send(400, {"ok": False, "error": str(e)})
            u = urlparse(self.path).path
            try:
                if u == "/api/drop":
                    radius = num_in(body, "radius", 5, 1000)
                    ok, msg = plugin_call("dropAnchor", {} if radius is None else {"radius": radius})
                    if ok and radius is None:
                        anchor.after_drop()
                elif u == "/api/radius":
                    radius = num_in(body, "radius", 5, 1000)
                    if radius is None and CFG["radius_margin_m"] > 0:
                        with anchor.lock:
                            d = anchor.distance_now()
                        if d is None:
                            raise ValueError("sem distância da âncora (GPS?)")
                        radius = max(5.0, float(round(d + CFG["radius_margin_m"])))
                    ok, msg = plugin_call("setRadius", {} if radius is None else {"radius": radius})
                elif u == "/api/rode":
                    length = num_in(body, "length", 1, 500)
                    if length is None:
                        raise ValueError("length obrigatorio")
                    ok, msg = plugin_call("setRodeLength", {"length": length})
                elif u == "/api/raise":
                    if body.get("confirm") is not True:
                        raise ValueError("confirmacao obrigatoria")
                    ok, msg = plugin_call("raiseAnchor", {})
                    if ok:
                        anchor.after_raise()
                elif u == "/api/silence":
                    anchor.silence()
                    anchor.tick(sound)  # para o som ja, sem esperar o proximo ciclo
                    ok, msg = True, ""
                elif u == "/api/where":
                    # so a janela do kiosk, aberta no proprio Pi, informa onde esta
                    if not self._local() or kiosk is None:
                        return self._send(403, {"error": "local only"})
                    w = {k: finite(body.get(k)) for k in ("x", "y", "ow", "oh", "sw", "sh", "dpr")}
                    if any(v is None for v in w.values()):
                        raise ValueError("posicao invalida")
                    kiosk.report_where(w)
                    return self._send(200, {"ok": True})
                elif u == "/api/sound-test":
                    sound.test(5.0)
                    ok, msg = True, ""
                else:
                    return self._send(404, {"error": "not found"})
            except ValueError as e:
                return self._send(400, {"ok": False, "error": str(e)})
            who = self._client()
            if ok:
                log.info("comando %s %s (de %s)", u, json.dumps(body) if body else "", who)
            else:
                log.warning("comando %s falhou (de %s): %s", u, who, msg)
            return self._send(200 if ok else 502, {"ok": ok, "error": msg or None})

        def _event(self, name, data):
            payload = "event: {}\ndata: {}\n\n".format(name, json.dumps(data, separators=(",", ":")))
            self.wfile.write(payload.encode())
            self.wfile.flush()

        def _stream(self):
            local = self._local()  # o kiosk do proprio Pi nunca fica de fora
            if not local and not streams.acquire(blocking=False):
                return self._send(503, {"error": "too many open pages"})
            try:
                self.close_connection = True
                self._headers(200, "text/event-stream")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                last_seq, last_sent = -1, 0.0
                self.wfile.write(b"retry: 2000\n\n")
                while True:
                    with anchor.cond:
                        if anchor.seq == last_seq:
                            anchor.cond.wait(timeout=1.0)
                        seq = anchor.seq
                    now = mono()
                    if (seq != last_seq and now - last_sent >= 0.25) or now - last_sent >= 1.0:
                        self._event("state", full_state())
                        last_seq, last_sent = seq, now
                    else:
                        time.sleep(0.05)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return
            finally:
                if not local:
                    streams.release()

    return H


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, *a, **kw):
        self.conns = threading.BoundedSemaphore(CFG["max_conns"])
        super().__init__(*a, **kw)

    def handle_error(self, request, client_address):
        # navegador que fecha a conexao (aba fechada, celular bloqueado) nao e erro: sem
        # traceback no journal. O resto vira uma linha de log.
        e = sys.exc_info()[1]
        if isinstance(e, (ConnectionError, socket.timeout)):
            return
        log.warning("http: erro com %s: %r", client_address[0], e)

    def process_request(self, request, client_address):
        # limite de conexoes simultaneas (o proprio Pi fica fora do limite)
        if is_loopback(client_address[0]):
            return super().process_request(request, client_address)
        if not self.conns.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.conns.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            if not is_loopback(client_address[0]):
                self.conns.release()


# --------------------------------------------------------------------------------------
def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    anchor = Anchor()
    sound = Sound()
    stop = threading.Event()

    def bye(*_):
        stop.set()

    signal.signal(signal.SIGTERM, bye)
    signal.signal(signal.SIGINT, bye)

    def saver():
        while not stop.is_set():
            if anchor.save_ev.wait(1.0):
                anchor.save_ev.clear()
                try:
                    anchor.save()
                except Exception:
                    log.exception("erro ao gravar o estado")

    threading.Thread(target=signalk_reader, args=(anchor, stop), daemon=True).start()
    threading.Thread(target=saver, daemon=True).start()
    kiosk = Kiosk(anchor)

    def kiosk_loop():
        while not stop.is_set():
            try:
                kiosk.tick()
            except Exception:  # a tela nunca derruba o alarme
                log.exception("erro no kiosk")
            stop.wait(1.0)

    threading.Thread(target=kiosk_loop, daemon=True).start()
    httpd = Server((CFG["http_bind"], CFG["http_port"]), make_handler(anchor, sound, kiosk))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    log.info("anchorscreen %s: alarme de ancora em http://%s:%s/", __version__, CFG["http_bind"], CFG["http_port"])

    while not stop.is_set():
        try:
            anchor.tick(sound)
        except Exception:  # o laco do alarme nunca pode morrer
            log.exception("erro no laco principal")
        stop.wait(1.0)

    sound.shutdown()
    kiosk.shutdown()
    anchor.save(force=True)
    set_flag(CFG["flag_alarm"], False)
    set_flag(CFG["flag_active"], False)
    httpd.shutdown()
    log.info("encerrado")


if __name__ == "__main__":
    main()
