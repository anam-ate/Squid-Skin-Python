"""
Server-side squid LED frame generator — ports the hardware-relevant math from public/app.js
(no Canvas). Used by the background UDP loop on the Raspberry Pi.
"""
from __future__ import annotations

import json
import math
import random
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

SPECTRUM_BARS = 64
AUDIO_FIELD_W = 40
AUDIO_FIELD_H = 24
RING_LED_COUNTS_SMALL = (5, 10, 15)
RING_LED_COUNTS_LARGE = (8, 14, 22)


def _clamp_byte(v: float) -> int:
    return max(0, min(255, int(v)))


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    t = max(0.0, min(1.0, (x - edge0) / (edge1 - edge0)))
    return t * t * (3 - 2 * t)


def _hash(x: float, y: float) -> float:
    s = math.sin(x * 127.1 + y * 311.7) * 43758.5453
    return s - math.floor(s)


def _hash_int(x: int, y: int) -> int:
    return int(_hash(float(x), float(y)) * 256) & 0xFF


def _fade_perlin(t: float) -> float:
    return t * t * t * (t * (t * 6 - 15) + 10)


def _grad2(h: int, x: float, y: float) -> float:
    h = h & 7
    u = x if h < 4 else y
    v = y if h < 4 else x
    return ((-u if (h & 1) else u) + (-v if (h & 2) else v))


def noise2d(x: float, y: float) -> float:
    xi = math.floor(x)
    yi = math.floor(y)
    xf = x - xi
    yf = y - yi
    h00 = _hash(xi, yi)
    h10 = _hash(xi + 1, yi)
    h01 = _hash(xi, yi + 1)
    h11 = _hash(xi + 1, yi + 1)
    u = xf * xf * (3 - 2 * xf)
    v = yf * yf * (3 - 2 * yf)
    nx0 = _lerp(h00, h10, u)
    nx1 = _lerp(h01, h11, u)
    return _lerp(nx0, nx1, v) * 2 - 1


def perlin2d(x: float, y: float) -> float:
    xi = int(math.floor(x))
    yi = int(math.floor(y))
    xf = x - xi
    yf = y - yi
    aa = _hash_int(xi, yi)
    ab = _hash_int(xi + 1, yi)
    ba = _hash_int(xi, yi + 1)
    bb = _hash_int(xi + 1, yi + 1)
    u = _fade_perlin(xf)
    v = _fade_perlin(yf)
    x1 = _lerp(_grad2(aa, xf, yf), _grad2(ab, xf - 1, yf), u)
    x2 = _lerp(_grad2(ba, xf, yf - 1), _grad2(bb, xf - 1, yf - 1), u)
    return _lerp(x1, x2, v)


def sine_noise2d(x: float, y: float, t: float) -> float:
    v1 = math.sin(x * 2.1 + t * 0.7) * math.cos(y * 1.9 - t * 0.5)
    v2 = math.sin((x + y * 0.3) * 3.7 - t * 0.9)
    v3 = math.cos((x * 0.7 - y) * 4.3 + t * 0.4)
    v = v1 * 0.6 + v2 * 0.3 + v3 * 0.1
    return max(-1.0, min(1.0, v))


def fbm2d(x: float, y: float) -> float:
    amp = 0.55
    freq = 1.0
    s = 0.0
    norm = 0.0
    for _ in range(4):
        s += amp * noise2d(x * freq, y * freq)
        norm += amp
        amp *= 0.5
        freq *= 2.02
    return s / max(1e-5, norm)


def ridged2d(x: float, y: float) -> float:
    amp = 0.6
    freq = 1.0
    s = 0.0
    norm = 0.0
    for _ in range(4):
        n = noise2d(x * freq, y * freq)
        r = 1 - abs(n)
        s += amp * (r * r)
        norm += amp
        amp *= 0.5
        freq *= 2.01
    v = s / max(1e-5, norm)
    return v * 2 - 1


def warp2d(x: float, y: float, t: float) -> float:
    qx = fbm2d(x + 1.7 + t * 0.15, y + 9.2)
    qy = fbm2d(x + 8.3, y + 2.8 + t * 0.15)
    wx = x + 0.7 * qx
    wy = y + 0.7 * qy
    return fbm2d(wx, wy)


def sample_noise(kind: str, x: float, y: float, t: float) -> float:
    if kind == "sine":
        return sine_noise2d(x, y, t)
    if kind == "perlin":
        return perlin2d(x, y)
    if kind == "basic":
        return noise2d(x, y)
    if kind == "ridged":
        return ridged2d(x, y)
    if kind == "warp":
        return warp2d(x, y, t)
    return fbm2d(x, y)


def hex_to_rgb(hexv: str) -> Tuple[int, int, int]:
    if not hexv or not isinstance(hexv, str):
        return 255, 255, 255
    h = hexv.strip()
    if h.startswith("#"):
        h = h[1:]
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    try:
        v = int(h, 16)
        return (v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF
    except ValueError:
        return 255, 255, 255


def load_nodes(json_path: str) -> Tuple[List[Dict[str, Any]], Dict[str, float]]:
    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    small_pins = data.get("pins", {}).get("small") or {}
    large_pins = data.get("pins", {}).get("large") or {}
    all_nodes: List[Dict[str, Any]] = []
    min_x = float("inf")
    max_x = float("-inf")
    min_y = float("inf")
    max_y = float("-inf")

    def push_nodes(pin_group: Dict, typ: str) -> None:
        nonlocal min_x, max_x, min_y, max_y
        for pin_key, lst in pin_group.items():
            try:
                pin_index = int(pin_key.replace("PIN_", ""))
            except ValueError:
                continue
            for node in lst:
                pos = node.get("normalizedPositionUniform") or node.get("normalizedPosition") or node.get("centeredPosition")
                if not pos or len(pos) < 2:
                    continue
                x, y = float(pos[0]), float(pos[1])
                min_x = min(min_x, x)
                max_x = max(max_x, x)
                min_y = min(min_y, y)
                max_y = max(max_y, y)
                all_nodes.append(
                    {
                        "pin": pin_index,
                        "index": int(node.get("index", 0)),
                        "type": typ,
                        "x": x,
                        "y": y,
                        "ringSizes": node.get("ringSizes"),
                        "phaseSeed": random.random() * math.pi * 2,
                        "spiralDir": 1 if random.random() < 0.5 else -1,
                    }
                )

    push_nodes(small_pins, "small")
    push_nodes(large_pins, "large")
    bounds = {"minX": min_x, "maxX": max_x, "minY": min_y, "maxY": max_y}
    return all_nodes, bounds


def recompute_min_node_dist(node_list: List[Dict[str, Any]]) -> float:
    n = len(node_list)
    if n < 2:
        return 1.0
    m = float("inf")
    for i in range(n):
        for j in range(i + 1, n):
            dx = node_list[i]["x"] - node_list[j]["x"]
            dy = node_list[i]["y"] - node_list[j]["y"]
            d = math.sqrt(dx * dx + dy * dy)
            if d > 1e-8 and d < m:
                m = d
    return 1.0 if m == float("inf") else m


def shuffle_in_place(arr: List[Any]) -> None:
    for i in range(len(arr) - 1, 0, -1):
        j = random.randint(0, i)
        arr[i], arr[j] = arr[j], arr[i]


@dataclass
class Effector:
    x: float
    y: float
    vx: float
    vy: float


@dataclass
class SquidEngine:
    nodes: List[Dict[str, Any]]
    bounds: Dict[str, float]
    min_node_dist: float = 1.0
    time_accum: float = 0.0
    last_region_shuffle: float = 0.0
    ring_state: Dict[str, List[float]] = field(default_factory=dict)
    audio_field: List[float] = field(default_factory=lambda: [0.0] * (AUDIO_FIELD_W * AUDIO_FIELD_H))
    audio_bars: List[float] = field(default_factory=lambda: [0.0] * SPECTRUM_BARS)
    audio_regions: List[Dict[str, int]] = field(default_factory=list)
    audio_region_count: int = 6
    audio_low_band: float = 0.0
    audio_mid_band: float = 0.0
    audio_high_band: float = 0.0
    audio_level: float = 0.0
    audio_env: float = 0.0
    auto_effectors: List[Effector] = field(default_factory=list)
    eff_px: float = 0.5
    eff_py: float = 0.5

    def __post_init__(self) -> None:
        self.min_node_dist = recompute_min_node_dist(self.nodes)
        self.rebuild_audio_regions()

    def rebuild_audio_regions(self) -> None:
        count = max(3, int(self.audio_region_count))
        bars_per_region = max(1, SPECTRUM_BARS // count)
        segments: List[Dict[str, int]] = []
        start = 0
        for i in range(count):
            if i == count - 1:
                end = SPECTRUM_BARS - 1
            else:
                end = min(SPECTRUM_BARS - 1, start + bars_per_region - 1)
            segments.append({"startBar": start, "endBar": end})
            start = end + 1
            if start >= SPECTRUM_BARS:
                break
        while len(segments) < count:
            segments.append(dict(segments[-1]))
        shuffle_in_place(segments)
        self.audio_regions = segments

    def reset_effectors_auto(self, count: int) -> None:
        self.auto_effectors = []
        for _ in range(max(1, count)):
            self.auto_effectors.append(
                Effector(
                    x=random.random(),
                    y=random.random(),
                    vx=(random.random() - 0.5) * 0.1,
                    vy=(random.random() - 0.5) * 0.1,
                )
            )

    def build_udp_payload(self, state: Dict[str, Any]) -> bytes:
        """One animation step using `state` from the browser, return UDP packet."""
        dt = float(state.get("dt", 0.025))
        now_s = time.monotonic()
        if now_s - self.last_region_shuffle > 10.0:
            self.rebuild_audio_regions()
            self.last_region_shuffle = now_s

        self.time_accum += dt
        t_noise = self.time_accum * (float(state.get("noiseSpeed", 70)) / 100.0)

        min_x = self.bounds["minX"]
        max_x = self.bounds["maxX"]
        min_y = self.bounds["minY"]
        max_y = self.bounds["maxY"]
        span_x = max(1e-5, max_x - min_x)
        span_y = max(1e-5, max_y - min_y)
        center_x = (min_x + max_x) * 0.5
        center_y = (min_y + max_y) * 0.5

        global_brightness = max(0, min(60, int(state.get("maxBrightness", 30))))
        noise_scale = float(state.get("noiseScale", 60)) / 100.0
        noise_type = state.get("noiseType", "fbm")
        noise_type2 = state.get("noiseType2", "none")
        noise_blend = float(state.get("noiseBlend", 0)) / 100.0
        black_level = float(state.get("blackLevel", 20)) / 100.0
        noise_cutoff = float(state.get("noiseCutoff", 15)) / 100.0
        noise_smooth = float(state.get("noiseSmooth", 35)) / 100.0
        noise_contrast = float(state.get("noiseContrast", 140)) / 100.0
        noise_gamma = float(state.get("noiseGamma", 120)) / 100.0
        eff_radius = float(state.get("effRadius", 25)) / 100.0
        eff_strength = float(state.get("effStrength", 40)) / 100.0

        inner_c = hex_to_rgb(str(state.get("innerColor", "#4f46e5")))
        middle_c = hex_to_rgb(str(state.get("middleColor", "#22c55e")))
        outer_c = hex_to_rgb(str(state.get("outerColor", "#eab308")))
        base_colors = [inner_c, middle_c, outer_c]
        color_variation = float(state.get("colorVariation", 0)) / 100.0
        spiral_enabled = bool(state.get("spiralMode", False))
        spiral_width_indices = max(1, min(10, int(state.get("spiralWidth", 4) or 4)))

        arc = max(3, min(12, int(state.get("audioRegionCount", 6) or 6)))
        if arc != self.audio_region_count:
            self.audio_region_count = arc
            self.rebuild_audio_regions()

        self.eff_px = float(state.get("effPxNorm", self.eff_px))
        self.eff_py = float(state.get("effPyNorm", self.eff_py))

        dual_view = bool(state.get("dualView", False))
        w = 1000.0
        h = 1000.0
        w_view = w / 2 if dual_view else w
        scale = min(w_view / span_x, h / span_y) * 0.9

        eff_px = self.eff_px * w
        eff_py = self.eff_py * h
        min_dim = min(w_view, h)
        eff_radius_px = eff_radius * 0.5 * min_dim

        eff_mode_mouse = bool(state.get("effModeMouse", True))
        if not eff_mode_mouse:
            dt_clamped = min(dt, 0.05)
            speed_factor = float(state.get("wanderSpeed", 80)) / 100.0
            for e in self.auto_effectors:
                e.x += e.vx * dt_clamped * speed_factor
                e.y += e.vy * dt_clamped * speed_factor
                if e.x < 0 or e.x > 1:
                    e.vx *= -1
                if e.y < 0 or e.y > 1:
                    e.vy *= -1
                e.x = max(0.0, min(1.0, e.x))
                e.y = max(0.0, min(1.0, e.y))

        decay = math.exp(-dt / 0.25)
        for i in range(len(self.audio_field)):
            self.audio_field[i] *= decay

        audio_enable = bool(state.get("audioEnable", False))
        if audio_enable:
            for i in range(SPECTRUM_BARS):
                self.audio_bars[i] *= 0.95
                if self.audio_bars[i] < 0.01:
                    self.audio_bars[i] = 0.0
        else:
            self.audio_level *= 0.9
            self.audio_env *= 0.9
            self.audio_low_band *= 0.9
            self.audio_mid_band *= 0.9
            self.audio_high_band *= 0.9
            for i in range(SPECTRUM_BARS):
                self.audio_bars[i] *= 0.9

        if not self.audio_regions:
            self.rebuild_audio_regions()

        band_levels = [self.audio_low_band, self.audio_mid_band, self.audio_high_band]
        audio_amp = float(state.get("audioAmp", 130)) / 100.0
        audio_drive = self.audio_env if audio_enable else 0.0
        audio_blend = float(state.get("audioBlend", 55)) / 100.0

        strand_test_active = bool(state.get("strandTestEnable", False))
        strand_checks = state.get("strandTestPins") or {}
        test_mode = bool(state.get("testMode", False))

        frame_nodes: List[Dict[str, Any]] = []

        for n in self.nodes:
            nx = (n["x"] - min_x) / span_x
            ny = (n["y"] - min_y) / span_y
            key = f'{n["pin"]}:{n["index"]}'
            smooth_arr = self.ring_state.get(key)
            if not smooth_arr:
                smooth_arr = [0.0, 0.0, 0.0, 0.0]
                self.ring_state[key] = smooth_arr

            cx_back = w_view * 0.5 + (n["x"] - center_x) * scale
            cy_screen = h * 0.5 - (n["y"] - center_y) * scale
            cx_screen = cx_back

            eff_total = 0.0
            if eff_mode_mouse:
                dx = cx_screen - eff_px
                dy = cy_screen - eff_py
                d = math.sqrt(dx * dx + dy * dy)
                eff_total = 1 - _smoothstep(0, eff_radius_px, d)
            else:
                for e in self.auto_effectors:
                    ex = e.x * w
                    ey = (1 - e.y) * h
                    dx = cx_screen - ex
                    dy = cy_screen - ey
                    d = math.sqrt(dx * dx + dy * dy)
                    eff = 1 - _smoothstep(0, eff_radius_px, d)
                    eff_total = max(eff_total, eff)

            bar_level_node = 0.0
            if audio_enable and self.audio_regions:
                idx = max(0, min(len(self.audio_regions) - 1, int(nx * len(self.audio_regions))))
                region = self.audio_regions[idx]
                if region:
                    ssum = 0.0
                    count = 0
                    for b in range(region["startBar"], region["endBar"] + 1):
                        v = self.audio_bars[b] if b < len(self.audio_bars) else 0.0
                        ssum += v
                        count += 1
                    if count > 0:
                        bar_level_node = max(0.0, min(1.0, ssum / count))

            fx = max(0, min(AUDIO_FIELD_W - 1, int(nx * AUDIO_FIELD_W)))
            fy = max(0, min(AUDIO_FIELD_H - 1, int((1 - ny) * AUDIO_FIELD_H)))
            field_idx = fy * AUDIO_FIELD_W + fx
            neighbor_sample = self.audio_field[field_idx] if field_idx < len(self.audio_field) else 0.0

            if audio_enable:
                tau_bar = 1.0
                a_bar = 1 - math.exp(-dt / max(1e-5, tau_bar))
                prev_bar = smooth_arr[3] if len(smooth_arr) > 3 else bar_level_node
                smoothed = prev_bar + (bar_level_node - prev_bar) * a_bar
                smooth_arr[3] = smoothed
                bar_level_node = smoothed
            else:
                smooth_arr[3] *= 0.9

            rings: List[Dict[str, int]] = []

            if strand_test_active:
                pin_s = str(n["pin"])
                checked = bool(strand_checks.get(pin_s, False))
                base = [inner_c, middle_c, outer_c]
                for k in range(3):
                    c = base[k]
                    r = _clamp_byte(c[0]) if checked else 0
                    g = _clamp_byte(c[1]) if checked else 0
                    b = _clamp_byte(c[2]) if checked else 0
                    rings.append({"r": r, "g": g, "b": b})
            elif test_mode:
                base = [inner_c, middle_c, outer_c]
                for k in range(3):
                    c = base[k]
                    rings.append({"r": _clamp_byte(c[0]), "g": _clamp_byte(c[1]), "b": _clamp_byte(c[2])})
            else:
                node_rand = (n["phaseSeed"] / (math.pi * 2)) % 1.0
                if spiral_enabled:
                    pool_index = int(node_rand * 3) % 3
                    chosen = base_colors[pool_index]
                    node_palette = [chosen, chosen, chosen]
                else:
                    use_flip = node_rand < color_variation
                    if use_flip:
                        node_palette = [outer_c, middle_c, inner_c]
                    else:
                        node_palette = [inner_c, middle_c, outer_c]

                for k in range(3):
                    n_primary = sample_noise(
                        noise_type,
                        nx * noise_scale * 6 + t_noise * 0.35 + k * 11.3,
                        ny * noise_scale * 6 + t_noise * 0.38 + k * 7.9,
                        t_noise + k * 0.07,
                    )
                    ns = n_primary
                    if noise_type2 != "none":
                        n_secondary = sample_noise(
                            noise_type2,
                            nx * noise_scale * 6 + t_noise * 0.55 + k * 5.1,
                            ny * noise_scale * 6 + t_noise * 0.62 + k * 3.7,
                            t_noise + k * 0.31,
                        )
                        ns = _lerp(n_primary, n_secondary, noise_blend)
                    v_raw = 0.5 + 0.5 * ns
                    v_raw = max(0.0, v_raw - black_level)
                    v_gate = _smoothstep(noise_cutoff, 1.0, v_raw)
                    v = v_gate
                    v = max(0.0, min(1.0, (v - 0.5) * noise_contrast + 0.5))
                    v = pow(v, max(0.1, noise_gamma))

                    ring_start = 0.18 * k
                    ring_gate = _smoothstep(ring_start, 1.0, eff_total)
                    eff_ring = eff_total * ring_gate
                    base_noise = max(0.0, min(1.0, (v + eff_ring * eff_strength))) * v_gate
                    brightness_noise = base_noise

                    ring_layer = 1.0
                    if audio_enable:
                        layer_step = 0.35 / max(0.5, audio_amp)
                        ring_layer = max(
                            0.0,
                            min(1.0, (bar_level_node - layer_step * k) / max(1e-5, layer_step)),
                        )

                    ring_audio = 0.0
                    if audio_enable:
                        band_level = band_levels[k] if k < len(band_levels) else 0.0
                        band_gain = pow(audio_amp, 1.1)
                        base_a = band_level * band_gain
                        spatial = 0.4 + 0.6 * bar_level_node
                        ring_audio = max(0.0, min(1.0, base_a * spatial))

                    audio_gain = max(ring_audio, audio_drive)
                    noise_weight = 1 - audio_blend
                    audio_weight = audio_blend
                    hotspot = pow(brightness_noise, 0.7)
                    audio_scale = 0.3 + 2.0 * audio_gain * hotspot
                    audio_component = brightness_noise * audio_scale * ring_layer
                    neighbor_strength = float(state.get("audioNeighbor", 40)) / 100.0
                    neighbor_boost = neighbor_strength * neighbor_sample * audio_amp
                    brightness_mixed = base_noise * noise_weight + (audio_component + neighbor_boost) * audio_weight
                    brightness_mixed = max(0.0, min(1.0, brightness_mixed))

                    tau_base = 0.02 + (noise_smooth * 0.35)
                    tau_scale = 1 - 0.7 * audio_blend * hotspot
                    tau = tau_base * max(0.25, tau_scale)
                    a = 1 - math.exp(-dt / max(1e-5, tau))
                    smooth_arr[k] = smooth_arr[k] + (brightness_mixed - smooth_arr[k]) * a
                    brightness_smooth = smooth_arr[k]

                    base = node_palette[k]
                    r = _clamp_byte(base[0] * brightness_smooth)
                    g = _clamp_byte(base[1] * brightness_smooth)
                    b = _clamp_byte(base[2] * brightness_smooth)
                    rings.append({"r": r, "g": g, "b": b})

                    if k == 0 and audio_enable:
                        src = ring_audio * ring_layer * brightness_mixed
                        if src > self.audio_field[field_idx]:
                            self.audio_field[field_idx] = src

            rings_hw = [rings[2], rings[1], rings[0]]
            frame_nodes.append({"pin": n["pin"], "index": n["index"], "rings": rings_hw})

        if global_brightness == 0:
            for fn in frame_nodes:
                fn["rings"] = [
                    {"r": 0, "g": 0, "b": 0},
                    {"r": 0, "g": 0, "b": 0},
                    {"r": 0, "g": 0, "b": 0},
                ]

        spiral_speed_val = max(10, min(200, int(state.get("spiralSpeed", 80) or 80)))
        spiral_dir_mix_val = max(0, min(100, int(state.get("spiralDirMix", 50) or 50)))
        speed_index = max(0, min(15, int(round(((spiral_speed_val - 10) / (200 - 10)) * 15))))
        dir_index = max(0, min(15, int(round((spiral_dir_mix_val / 100) * 15))))
        spiral_speed_packed = ((dir_index & 0x0F) << 4) | (speed_index & 0x0F)

        brightness_flags = global_brightness & 0x7F
        if spiral_enabled:
            brightness_flags |= 0x80

        node_count = min(len(frame_nodes), 255)
        bytes_per_node = 2 + 3 * 3
        buf = bytearray(5 + node_count * bytes_per_node)
        buf[0] = ord("S")
        buf[1] = brightness_flags & 0xFF
        buf[2] = spiral_width_indices & 0x0F
        buf[3] = spiral_speed_packed & 0xFF
        buf[4] = node_count & 0xFF
        off = 5
        for i in range(node_count):
            fn = frame_nodes[i]
            pin = int(fn.get("pin", 0))
            index = int(fn.get("index", 0))
            rings = fn.get("rings") or []
            buf[off] = pin & 0xFF
            buf[off + 1] = index & 0xFF
            off += 2
            for r in range(3):
                ring = rings[r] if r < len(rings) else {}
                buf[off] = _clamp_byte(ring.get("r", 0))
                buf[off + 1] = _clamp_byte(ring.get("g", 0))
                buf[off + 2] = _clamp_byte(ring.get("b", 0))
                off += 3

        return bytes(buf)
