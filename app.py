"""
Flask front-end (same static UI as Node) + background thread sending UDP frames to Teensy.
Run on Raspberry Pi:  pip install -r requirements.txt && python app.py
"""
from __future__ import annotations

import os
import socket
import threading
import time
from copy import deepcopy
from typing import Any, Dict

from flask import Flask, jsonify, request, send_from_directory

from engine import SquidEngine, load_nodes

ROOT = os.path.dirname(os.path.abspath(__file__))
PUBLIC = os.path.join(ROOT, "public")
PIN_NODES = os.path.join(ROOT, "pin_nodes.json")

TEENSY_IP = os.environ.get("TEENSY_IP", "192.168.0.50")
TEENSY_PORT = int(os.environ.get("TEENSY_PORT", "6000"))
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "3000"))
SEND_INTERVAL_MS = float(os.environ.get("SEND_INTERVAL_MS", "25"))

DEFAULT_STATE: Dict[str, Any] = {
    "maxBrightness": 30,
    "screenBrightness": 100,
    "previewNodeScale": 100,
    "spiralMode": False,
    "spiralWidth": 4,
    "spiralSpeed": 80,
    "spiralDirMix": 50,
    "testMode": False,
    "strandTestEnable": False,
    "strandTestPins": {str(i): False for i in range(9)},
    "dualView": False,
    "innerColor": "#4f46e5",
    "middleColor": "#22c55e",
    "outerColor": "#eab308",
    "colorVariation": 0,
    "noiseType": "fbm",
    "noiseType2": "none",
    "noiseScale": 60,
    "noiseSpeed": 70,
    "blackLevel": 20,
    "noiseCutoff": 15,
    "noiseSmooth": 35,
    "noiseBlend": 0,
    "noiseContrast": 140,
    "noiseGamma": 120,
    "effModeMouse": True,
    "wanderSpeed": 80,
    "wanderCount": 3,
    "effRadius": 25,
    "effStrength": 40,
    "audioEnable": False,
    "audioAmp": 130,
    "audioNeighbor": 40,
    "audioRegionCount": 6,
    "audioBlend": 55,
    "effPxNorm": 0.5,
    "effPyNorm": 0.5,
}

_state_lock = threading.Lock()
_state: Dict[str, Any] = deepcopy(DEFAULT_STATE)
_prev_eff_auto = True
_prev_wander_count = 3

app = Flask(__name__, static_folder=PUBLIC, static_url_path="")

nodes, bounds = load_nodes(PIN_NODES)
engine = SquidEngine(nodes=nodes, bounds=bounds)
engine.reset_effectors_auto(int(_state.get("wanderCount", 3) or 3))


def _merge_state(updates: Dict[str, Any]) -> None:
    global _prev_eff_auto, _prev_wander_count
    with _state_lock:
        for k, v in updates.items():
            if k == "strandTestPins" and isinstance(v, dict):
                cur = dict(_state.get("strandTestPins") or {})
                for pk, pv in v.items():
                    cur[str(pk)] = bool(pv)
                _state["strandTestPins"] = cur
            else:
                _state[k] = v
        eff_auto = not bool(_state.get("effModeMouse", True))
        wc = int(_state.get("wanderCount", 3) or 3)
        if eff_auto != _prev_eff_auto or wc != _prev_wander_count:
            if eff_auto:
                engine.reset_effectors_auto(wc)
            else:
                engine.auto_effectors = []
            _prev_eff_auto = eff_auto
            _prev_wander_count = wc


def _snapshot_state() -> Dict[str, Any]:
    with _state_lock:
        return deepcopy(_state)


def _lan_ips() -> list:
    """Best-effort non-loopback IPv4 (connect trick avoids extra dependencies)."""
    out = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.2)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith("127."):
            out.append(ip)
    except OSError:
        pass
    return out


def udp_loop() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    last = time.monotonic()
    while True:
        now = time.monotonic()
        dt = now - last
        last = now
        if dt > 0.2:
            dt = 0.025
        st = _snapshot_state()
        st["dt"] = dt
        try:
            packet = engine.build_udp_payload(st)
            sock.sendto(packet, (TEENSY_IP, TEENSY_PORT))
        except OSError as e:
            print("UDP send error:", e)
        time.sleep(SEND_INTERVAL_MS / 1000.0)


@app.route("/")
def index():
    path = os.path.join(PUBLIC, "index.html")
    with open(path, "r", encoding="utf-8") as f:
        html = f.read()
    inject = '<script>window.SQUID_PY_SERVER=true;</script>\n  <script src="app.js"></script>'
    html = html.replace('<script src="app.js"></script>', inject)
    return html


@app.route("/pin_nodes.json")
def pin_nodes():
    return send_from_directory(ROOT, "pin_nodes.json", mimetype="application/json")


@app.route("/api/health")
def health():
    return jsonify(ok=True, teensy=f"{TEENSY_IP}:{TEENSY_PORT}")


@app.route("/api/state", methods=["GET"])
def get_state():
    return jsonify(_snapshot_state())


@app.route("/api/state", methods=["POST"])
def post_state():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify(error="expected JSON object"), 400
    _merge_state(data)
    return jsonify(ok=True)


@app.route("/api/effector", methods=["POST"])
def effector():
    data = request.get_json(silent=True) or {}
    try:
        ex = float(data.get("x"))
        ey = float(data.get("y"))
    except (TypeError, ValueError):
        return jsonify(error="need x,y floats 0..1"), 400
    ex = max(0.0, min(1.0, ex))
    ey = max(0.0, min(1.0, ey))
    _merge_state({"effPxNorm": ex, "effPyNorm": ey})
    return jsonify(ok=True)


def main() -> None:
    t = threading.Thread(target=udp_loop, daemon=True)
    t.start()
    print(f"Squid Python — http://{HOST}:{PORT}")
    print(f"UDP → {TEENSY_IP}:{TEENSY_PORT} every ~{SEND_INTERVAL_MS}ms")
    for ip in _lan_ips():
        print(f"  LAN: http://{ip}:{PORT}")
    app.run(host=HOST, port=PORT, threaded=True, use_reloader=False)


if __name__ == "__main__":
    main()
