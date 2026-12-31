#!/usr/bin/env python3
"""
WinController - FIFA 22 Custom Gamepad Edition (Wi-Fi + Bluetooth)
==================================================================
Turns your Android phone (via APK or Browser) into a low-latency
landscape FIFA 22 controller for Windows 10/11 over Wi-Fi or Bluetooth.

Features:
  - DirectInput Hardware ScanCode input (works with FIFA 22 Frostbite engine)
  - Full Press & Hold support (charge Shot/Pass power bar, hold Sprint/Jockey)
  - 8-Direction Analog Stick -> Arrow Keys or WASD (with smooth diagonals)
  - Optional Xbox 360 Virtual Controller mode (if `vgamepad` is installed)
  - Ultra-low-latency Wi-Fi UDP (port 8766) + Wi-Fi Web Gamepad (port 8765)
  - Native Windows Bluetooth RFCOMM server (channel 4)
  - Classic / Alternate FIFA 22 control presets + customizable keymap

Run:
    python win_controller.py
    python win_controller.py --headless --port 8765 --udp-port 8766 --bt-channel 4
"""

from __future__ import annotations

import argparse
import ctypes
import json
import random
import socket
import sys
import threading
import time
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Optional

IS_WINDOWS = sys.platform == "win32"

# Optional Xbox 360 Virtual Gamepad support (pip install vgamepad)
try:
    import vgamepad as vg  # type: ignore

    HAS_VGAMEPAD = True
except Exception:
    vg = None
    HAS_VGAMEPAD = False

# ---------------------------------------------------------------------------
# Windows DirectInput Hardware ScanCode Engine (FIFA 22 / Frostbite Compatible)
# ---------------------------------------------------------------------------

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

# Hardware Scan Codes (Set 1) - (scancode, is_extended)
SCAN_CODES: dict[str, tuple[int, bool]] = {
    "esc": (0x01, False),
    "escape": (0x01, False),
    "1": (0x02, False),
    "2": (0x03, False),
    "3": (0x04, False),
    "4": (0x05, False),
    "q": (0x10, False),
    "w": (0x11, False),
    "e": (0x12, False),
    "r": (0x13, False),
    "a": (0x1E, False),
    "s": (0x1F, False),
    "d": (0x20, False),
    "f": (0x21, False),
    "lshift": (0x2A, False),
    "z": (0x2C, False),
    "x": (0x2D, False),
    "c": (0x2E, False),
    "v": (0x2F, False),
    "lctrl": (0x1D, False),
    "space": (0x39, False),
    "enter": (0x1C, False),
    "tab": (0x0F, False),
    # Extended Arrow Keys
    "up": (0x48, True),
    "down": (0x50, True),
    "left": (0x4B, True),
    "right": (0x4D, True),
    # Numpad (FIFA 22 PC Right Stick Skill Moves)
    "num8": (0x48, False),
    "num2": (0x50, False),
    "num4": (0x4B, False),
    "num6": (0x4D, False),
}

# Default FIFA 22 PC Keyboard Mapping (matches FIFA 22 Classic PC Controls)
DEFAULT_FIFA22_CLASSIC: dict[str, str] = {
    "pass": "s",        # Short Pass / Header / Switch Player (A / Cross)
    "through": "w",     # Through Ball / GK Rush (Y / Triangle)
    "shoot": "d",       # Shoot / Standing Tackle (B / Circle)
    "lob": "a",         # Lob Pass / Cross / Slide Tackle (X / Square)
    "sprint": "e",      # Sprint (RT / R2)
    "chip": "q",        # L1 / LB (Player Run / Chip Shot / Change Player)
    "finesse": "c",     # R1 / RB (Finesse Shot / Agile Dribble / Team Press)
    "jockey": "lshift", # L2 / LT (Jockey / Shield / Flair)
    "pause": "esc",     # Start / Pause Menu
    "select": "tab",    # Back / View
    "skill_up": "num8",
    "skill_down": "num2",
    "skill_left": "num4",
    "skill_right": "num6",
}

if IS_WINDOWS:
    ULONG_PTR = ctypes.POINTER(ctypes.c_ulong)

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", ctypes.c_long),
            ("dy", ctypes.c_long),
            ("mouseData", ctypes.c_ulong),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.c_ushort),
            ("wScan", ctypes.c_ushort),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", ctypes.c_ulong),
            ("wParamL", ctypes.c_ushort),
            ("wParamH", ctypes.c_ushort),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("_union",)
        _fields_ = [("type", ctypes.c_ulong), ("_union", _INPUT_UNION)]

    _send_input = ctypes.windll.user32.SendInput
    _send_input.argtypes = (ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int)
    _send_input.restype = ctypes.c_uint


class Fifa22InputDriver:
    """Drives FIFA 22 using Windows DirectInput ScanCodes OR Xbox 360 vgamepad."""

    def __init__(self, logger: Optional[Callable[[str], None]] = None) -> None:
        self._log = logger or (lambda msg: None)
        self._lock = threading.Lock()
        self.mode = "keyboard"  # "keyboard" or "xbox360"
        self.move_scheme = "arrows"  # "arrows" or "wasd"
        self.preset = "classic"  # "classic" or "alternate" (swaps shoot/lob)
        self.keymap = dict(DEFAULT_FIFA22_CLASSIC)

        self._held_keys: set[str] = set()
        self._held_dirs: set[str] = set()
        self._xbox_pad: Any = None

    def set_mode(self, mode: str) -> tuple[bool, str]:
        with self._lock:
            self.release_all()
            if mode == "xbox360":
                if not HAS_VGAMEPAD:
                    return False, "vgamepad not installed (pip install vgamepad)"
                try:
                    if self._xbox_pad is None:
                        self._xbox_pad = vg.VX360Gamepad()
                    self.mode = "xbox360"
                    self._log("[Driver] Switched to Xbox 360 Virtual Controller")
                    return True, "Xbox 360 Virtual Controller Active"
                except Exception as exc:
                    return False, f"ViGEmBus error: {exc}"
            self.mode = "keyboard"
            self._log("[Driver] Switched to FIFA 22 Keyboard (ScanCode)")
            return True, "FIFA 22 Keyboard (ScanCode) Active"

    def set_move_scheme(self, scheme: str) -> None:
        with self._lock:
            self._update_directions(set())
            self.move_scheme = "wasd" if scheme == "wasd" else "arrows"
            self._log(f"[FIFA 22] Movement keys: {self.move_scheme.upper()}")

    def set_preset(self, preset: str) -> None:
        with self._lock:
            self.release_all()
            self.preset = "alternate" if preset == "alternate" else "classic"
            self._log(f"[FIFA 22] Preset: {self.preset.upper()}")

    def _send_scancode(self, key_name: str, pressed: bool) -> None:
        entry = SCAN_CODES.get(key_name.lower())
        if not entry:
            return
        scancode, extended = entry
        if not IS_WINDOWS:
            return
        flags = KEYEVENTF_SCANCODE
        if extended:
            flags |= KEYEVENTF_EXTENDEDKEY
        if not pressed:
            flags |= KEYEVENTF_KEYUP
        inp = INPUT(
            type=INPUT_KEYBOARD,
            ki=KEYBDINPUT(wVk=0, wScan=scancode, dwFlags=flags, time=0, dwExtraInfo=None),
        )
        _send_input(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def _set_key_state(self, key_name: str, pressed: bool) -> None:
        if pressed and key_name not in self._held_keys:
            self._held_keys.add(key_name)
            self._send_scancode(key_name, True)
        elif not pressed and key_name in self._held_keys:
            self._held_keys.discard(key_name)
            self._send_scancode(key_name, False)

    def _dir_key(self, direction: str) -> str:
        if self.move_scheme == "wasd":
            return {"up": "w", "down": "s", "left": "a", "right": "d"}[direction]
        return direction

    def _update_directions(self, new_dirs: set[str]) -> None:
        for d in self._held_dirs - new_dirs:
            self._set_key_state(self._dir_key(d), False)
        for d in new_dirs - self._held_dirs:
            self._set_key_state(self._dir_key(d), True)
        self._held_dirs = set(new_dirs)

    def set_left_stick(self, x: float, y: float) -> None:
        """x in [-1, 1] (left..right), y in [-1, 1] (up=-1..down=+1)."""
        x = max(-1.0, min(1.0, float(x)))
        y = max(-1.0, min(1.0, float(y)))
        with self._lock:
            if self.mode == "xbox360" and self._xbox_pad is not None:
                # Xbox Y axis is inverted (+1 is up)
                self._xbox_pad.left_joystick_float(x_value_float=x, y_value_float=-y)
                self._xbox_pad.update()
                return

            deadzone = 0.28
            dirs: set[str] = set()
            if x < -deadzone:
                dirs.add("left")
            elif x > deadzone:
                dirs.add("right")
            if y < -deadzone:
                dirs.add("up")
            elif y > deadzone:
                dirs.add("down")
            self._update_directions(dirs)

    def set_right_stick(self, x: float, y: float) -> None:
        """Right stick for FIFA 22 Skill Moves."""
        x = max(-1.0, min(1.0, float(x)))
        y = max(-1.0, min(1.0, float(y)))
        with self._lock:
            if self.mode == "xbox360" and self._xbox_pad is not None:
                self._xbox_pad.right_joystick_float(x_value_float=x, y_value_float=-y)
                self._xbox_pad.update()
                return

            deadzone = 0.45
            self._set_key_state(self.keymap["skill_left"], x < -deadzone)
            self._set_key_state(self.keymap["skill_right"], x > deadzone)
            self._set_key_state(self.keymap["skill_up"], y < -deadzone)
            self._set_key_state(self.keymap["skill_down"], y > deadzone)

    def set_button(self, button: str, pressed: bool) -> bool:
        btn = button.lower().strip()
        # Handle Classic vs Alternate (swaps shoot and lob)
        if self.preset == "alternate":
            if btn == "shoot":
                btn = "lob"
            elif btn == "lob":
                btn = "shoot"

        with self._lock:
            if self.mode == "xbox360" and self._xbox_pad is not None and vg is not None:
                return self._set_xbox_button(btn, pressed)

            key_name = self.keymap.get(btn)
            if not key_name:
                return False
            self._set_key_state(key_name, pressed)
            return True

    def _set_xbox_button(self, btn: str, pressed: bool) -> bool:
        pad = self._xbox_pad
        if btn == "sprint":
            pad.right_trigger_float(1.0 if pressed else 0.0)
            pad.update()
            return True
        if btn == "jockey":
            pad.left_trigger_float(1.0 if pressed else 0.0)
            pad.update()
            return True

        btn_map = {
            "pass": vg.XUSB_BUTTON.XUSB_GAMEPAD_A,
            "shoot": vg.XUSB_BUTTON.XUSB_GAMEPAD_B,
            "lob": vg.XUSB_BUTTON.XUSB_GAMEPAD_X,
            "through": vg.XUSB_BUTTON.XUSB_GAMEPAD_Y,
            "chip": vg.XUSB_BUTTON.XUSB_GAMEPAD_LEFT_SHOULDER,
            "finesse": vg.XUSB_BUTTON.XUSB_GAMEPAD_RIGHT_SHOULDER,
            "pause": vg.XUSB_BUTTON.XUSB_GAMEPAD_START,
            "select": vg.XUSB_BUTTON.XUSB_GAMEPAD_BACK,
        }
        xb = btn_map.get(btn)
        if xb is None:
            return False
        if pressed:
            pad.press_button(xb)
        else:
            pad.release_button(xb)
        pad.update()
        return True

    def release_all(self) -> None:
        for k in list(self._held_keys):
            self._send_scancode(k, False)
        self._held_keys.clear()
        self._held_dirs.clear()
        if self._xbox_pad is not None:
            self._xbox_pad.reset()
            self._xbox_pad.update()


# ---------------------------------------------------------------------------
# Unified Gamepad Command Dispatcher (Wi-Fi HTTP, Wi-Fi UDP, Bluetooth)
# ---------------------------------------------------------------------------


class GamepadDispatcher:
    def __init__(
        self,
        driver: Fifa22InputDriver,
        pin: str = "",
        logger: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.driver = driver
        self.pin = pin.strip()
        self._log = logger or (lambda msg: None)

    def check_pin(self, supplied: str) -> bool:
        return (not self.pin) or (supplied.strip() == self.pin)

    def execute(self, payload: dict[str, Any], source: str = "Wi-Fi") -> tuple[bool, str]:
        cmd = str(payload.get("cmd", "")).lower().strip()
        if cmd == "stick":
            which = str(payload.get("which", "left")).lower()
            x = float(payload.get("x", 0.0))
            y = float(payload.get("y", 0.0))
            if which == "right":
                self.driver.set_right_stick(x, y)
            else:
                self.driver.set_left_stick(x, y)
            return True, "ok"

        if cmd == "btn":
            name = str(payload.get("name", ""))
            state = bool(payload.get("down", False))
            ok = self.driver.set_button(name, state)
            if ok and state:
                self._log(f"[{source}] FIFA22 {name.upper()} DOWN")
            return ok, "ok" if ok else f"Unknown button: {name}"

        if cmd == "preset":
            preset = str(payload.get("value", "classic"))
            self.driver.set_preset(preset)
            return True, preset

        if cmd == "release_all":
            self.driver.release_all()
            return True, "ok"

        return False, f"Unknown command: {cmd}"


# ---------------------------------------------------------------------------
# Landscape Multi-Touch FIFA 22 Mobile Web Gamepad (Served over Wi-Fi)
# ---------------------------------------------------------------------------

FIFA22_GAMEPAD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<title>FIFA 22 Gamepad - WinController</title>
<style>
  :root {
    --bg: #07111f;
    --panel: rgba(20, 34, 56, 0.88);
    --pitch: #10b981;
    --accent: #38bdf8;
    --text: #f8fafc;
    --muted: #94a3b8;
    --border: rgba(255,255,255,0.12);
  }
  * { box-sizing: border-box; user-select: none; -webkit-user-select: none; touch-action: none; }
  html, body {
    margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden;
    background: radial-gradient(circle at 50% 0%, #0f2942 0%, var(--bg) 70%);
    color: var(--text); font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }
  .pad {
    display: flex; flex-direction: column; width: 100vw; height: 100dvh; padding: 8px 14px 10px;
  }
  /* Top shoulder row */
  .top-bar {
    display: grid; grid-template-columns: 1fr 1fr 1.6fr 1fr 1fr; gap: 8px; align-items: center;
    margin-bottom: 8px;
  }
  .sh-btn {
    height: 44px; border-radius: 12px; border: 1px solid var(--border);
    background: var(--panel); color: var(--text); font-weight: 700; font-size: 13px;
    display: flex; flex-direction: column; align-items: center; justify-content: center; line-height: 1.1;
  }
  .sh-btn small { font-size: 9px; color: var(--muted); font-weight: 500; }
  .sh-btn.active { background: var(--pitch); color: #052e16; border-color: #34d399; transform: scale(0.96); }
  .sh-btn.sprint.active { background: #f59e0b; color: #1c1917; }

  .center-hud {
    display: flex; flex-direction: column; align-items: center; gap: 4px;
  }
  .hud-row { display: flex; gap: 6px; align-items: center; }
  .badge {
    font-size: 11px; padding: 3px 9px; border-radius: 999px;
    background: rgba(16,185,129,0.2); color: #34d399; font-weight: 700;
  }
  .badge.err { background: rgba(239,68,68,0.2); color: #fca5a5; }
  .mini-btn {
    padding: 4px 9px; border-radius: 8px; border: 1px solid var(--border);
    background: var(--panel); color: var(--text); font-size: 11px; font-weight: 600;
  }
  .mini-btn.active { background: var(--accent); color: #07111f; }

  /* Main body: Left Joystick | Center Skill/Pause | Right Diamond Buttons */
  .main-grid {
    flex: 1; display: grid; grid-template-columns: 1.25fr 0.7fr 1.25fr; align-items: center; gap: 8px;
  }
  .stick-zone {
    display: flex; align-items: center; justify-content: center; height: 100%;
  }
  .stick-base {
    position: relative; width: 170px; height: 170px; border-radius: 50%;
    background: radial-gradient(circle, rgba(56,189,248,0.12), rgba(15,23,42,0.9));
    border: 2px solid rgba(56,189,248,0.35);
    box-shadow: inset 0 0 24px rgba(0,0,0,0.6);
  }
  .stick-knob {
    position: absolute; width: 68px; height: 68px; border-radius: 50%;
    left: 50%; top: 50%; transform: translate(-50%, -50%);
    background: radial-gradient(circle at 35% 35%, #38bdf8, #1d4ed8);
    border: 2px solid rgba(255,255,255,0.5);
    box-shadow: 0 6px 18px rgba(0,0,0,0.55);
  }

  /* Center skill moves + pause */
  .center-col {
    display: flex; flex-direction: column; align-items: center; justify-content: space-between; height: 100%; padding: 6px 0;
  }
  .skill-grid {
    display: grid; grid-template-columns: repeat(3, 38px); grid-template-rows: repeat(3, 38px); gap: 4px;
  }
  .skill-btn {
    border-radius: 10px; border: 1px solid var(--border); background: var(--panel);
    color: var(--accent); font-size: 13px; font-weight: 700; display: flex; align-items: center; justify-content: center;
  }
  .skill-btn.active { background: var(--accent); color: #07111f; }
  .skill-label { font-size: 10px; color: var(--muted); letter-spacing: 0.6px; margin-bottom: 2px; }

  /* Right FIFA Diamond (Y / X / B / A) */
  .diamond-wrap {
    display: flex; align-items: center; justify-content: center; height: 100%;
  }
  .diamond {
    position: relative; width: 196px; height: 196px;
  }
  .act-btn {
    position: absolute; width: 66px; height: 66px; border-radius: 50%;
    border: 2px solid rgba(255,255,255,0.22); color: #fff;
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    font-weight: 800; font-size: 15px; line-height: 1.05;
    box-shadow: 0 6px 14px rgba(0,0,0,0.45);
  }
  .act-btn small { font-size: 9px; font-weight: 600; opacity: 0.9; }
  .act-btn.active { transform: scale(0.92); filter: brightness(1.3); }

  .btn-y { top: 0; left: 65px; background: linear-gradient(145deg, #eab308, #a16207); }
  .btn-x { top: 65px; left: 0; background: linear-gradient(145deg, #3b82f6, #1d4ed8); }
  .btn-b { top: 65px; right: 0; background: linear-gradient(145deg, #ef4444, #b91c1c); }
  .btn-a { bottom: 0; left: 65px; background: linear-gradient(145deg, #22c55e, #15803d); }

  .pin-modal {
    position: fixed; inset: 0; background: rgba(7,17,31,0.92); z-index: 20;
    display: none; align-items: center; justify-content: center;
  }
  .pin-card {
    background: #142238; padding: 18px; border-radius: 16px; border: 1px solid var(--border);
    display: flex; gap: 8px; align-items: center;
  }
  .pin-card input {
    width: 140px; padding: 10px; border-radius: 10px; border: 1px solid var(--border);
    background: #07111f; color: #fff; font-size: 16px; user-select: text;
  }
  .pin-card button {
    padding: 10px 16px; border-radius: 10px; border: none; background: var(--pitch); color: #052e16; font-weight: 700;
  }
  @media (orientation: portrait) {
    .rotate-hint { display: block !important; }
  }
  .rotate-hint {
    display: none; text-align: center; font-size: 11px; color: #facc15; margin-bottom: 4px;
  }
</style>
</head>
<body>
<div class="pin-modal" id="pinModal">
  <div class="pin-card">
    <input id="pinInput" type="password" inputmode="numeric" placeholder="PC PIN">
    <button onclick="savePin()">Unlock</button>
  </div>
</div>

<div class="pad">
  <div class="rotate-hint">Rotate phone to Landscape for best FIFA 22 play</div>
  <div class="top-bar">
    <div class="sh-btn" data-btn="jockey">L2 / LT<small>Jockey</small></div>
    <div class="sh-btn" data-btn="chip">L1 / LB<small>Switch/Chip</small></div>
    <div class="center-hud">
      <div class="hud-row">
        <span id="status" class="badge">FIFA 22 Ready</span>
        <button id="presetBtn" class="mini-btn" onclick="togglePreset()">Classic</button>
        <button class="mini-btn" onclick="goFullscreen()">Full</button>
      </div>
    </div>
    <div class="sh-btn" data-btn="finesse">R1 / RB<small>Finesse</small></div>
    <div class="sh-btn sprint" data-btn="sprint">R2 / RT<small>SPRINT</small></div>
  </div>

  <div class="main-grid">
    <!-- Left Analog Stick -->
    <div class="stick-zone">
      <div class="stick-base" id="leftStick">
        <div class="stick-knob" id="leftKnob"></div>
      </div>
    </div>

    <!-- Center Skill Moves + Pause -->
    <div class="center-col">
      <button class="mini-btn" data-btn="pause" style="padding:7px 14px;">PAUSE (ESC)</button>
      <div style="text-align:center;">
        <div class="skill-label">SKILL MOVES</div>
        <div class="skill-grid">
          <div></div>
          <div class="skill-btn" data-btn="skill_up">&#9650;</div>
          <div></div>
          <div class="skill-btn" data-btn="skill_left">&#9664;</div>
          <div class="skill-btn" style="font-size:9px;color:#94a3b8;">RS</div>
          <div class="skill-btn" data-btn="skill_right">&#9654;</div>
          <div></div>
          <div class="skill-btn" data-btn="skill_down">&#9660;</div>
          <div></div>
        </div>
      </div>
      <div style="font-size:10px;color:#64748b;">Multi-Touch Active</div>
    </div>

    <!-- Right Action Diamond -->
    <div class="diamond-wrap">
      <div class="diamond">
        <div class="act-btn btn-y" data-btn="through">Y<small>Through</small></div>
        <div class="act-btn btn-x" data-btn="lob">X<small id="lblX">Lob/Slide</small></div>
        <div class="act-btn btn-b" data-btn="shoot">B<small id="lblB">Shoot</small></div>
        <div class="act-btn btn-a" data-btn="pass">A<small>Pass</small></div>
      </div>
    </div>
  </div>
</div>

<script>
  let pin = localStorage.getItem("wc_pin") || "";
  let preset = "classic";
  const statusEl = document.getElementById("status");
  const pinModal = document.getElementById("pinModal");

  function setStatus(ok, txt) {
    statusEl.textContent = txt;
    statusEl.className = ok ? "badge" : "badge err";
  }

  function savePin() {
    pin = document.getElementById("pinInput").value.trim();
    localStorage.setItem("wc_pin", pin);
    pinModal.style.display = "none";
    checkPing();
  }

  function goFullscreen() {
    if (!document.fullscreenElement) document.documentElement.requestFullscreen().catch(() => {});
    else document.exitFullscreen().catch(() => {});
  }

  function togglePreset() {
    preset = preset === "classic" ? "alternate" : "classic";
    document.getElementById("presetBtn").textContent = preset === "classic" ? "Classic" : "Alternate";
    document.getElementById("lblB").textContent = preset === "classic" ? "Shoot" : "Lob/Slide";
    document.getElementById("lblX").textContent = preset === "classic" ? "Lob/Slide" : "Shoot";
    send({ cmd: "preset", value: preset });
  }

  async function checkPing() {
    try {
      const r = await fetch("/api/ping");
      const d = await r.json();
      if (d.pin_required && !pin) pinModal.style.display = "flex";
      setStatus(true, "Wi-Fi Ready");
    } catch {
      setStatus(false, "Offline");
    }
  }

  function send(payload) {
    fetch("/api/gamepad", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Pin": pin },
      body: JSON.stringify(payload),
      keepalive: true
    }).then(r => {
      if (r.status === 401) pinModal.style.display = "flex";
    }).catch(() => setStatus(false, "Offline"));
  }

  // Multi-touch buttons (supports hold + release simultaneously)
  document.querySelectorAll("[data-btn]").forEach(el => {
    const name = el.getAttribute("data-btn");
    const down = e => {
      e.preventDefault();
      if (!el.classList.contains("active")) {
        el.classList.add("active");
        if (navigator.vibrate) navigator.vibrate(12);
        send({ cmd: "btn", name, down: true });
      }
    };
    const up = e => {
      e.preventDefault();
      if (el.classList.contains("active")) {
        el.classList.remove("active");
        send({ cmd: "btn", name, down: false });
      }
    };
    el.addEventListener("touchstart", down, { passive: false });
    el.addEventListener("touchend", up, { passive: false });
    el.addEventListener("touchcancel", up, { passive: false });
    el.addEventListener("mousedown", down);
    el.addEventListener("mouseup", up);
    el.addEventListener("mouseleave", up);
  });

  // Multi-touch Left Analog Stick
  const stick = document.getElementById("leftStick");
  const knob = document.getElementById("leftKnob");
  let stickTouchId = null;
  let lastSentX = 0, lastSentY = 0;

  function updateStick(clientX, clientY) {
    const rect = stick.getBoundingClientRect();
    const cx = rect.left + rect.width / 2;
    const cy = rect.top + rect.height / 2;
    const maxR = rect.width / 2 - 22;
    let dx = clientX - cx;
    let dy = clientY - cy;
    const dist = Math.hypot(dx, dy);
    if (dist > maxR) {
      dx = (dx / dist) * maxR;
      dy = (dy / dist) * maxR;
    }
    knob.style.transform = `translate(calc(-50% + ${dx}px), calc(-50% + ${dy}px))`;
    const nx = Math.round((dx / maxR) * 100) / 100;
    const ny = Math.round((dy / maxR) * 100) / 100;
    if (Math.abs(nx - lastSentX) > 0.08 || Math.abs(ny - lastSentY) > 0.08) {
      lastSentX = nx; lastSentY = ny;
      send({ cmd: "stick", which: "left", x: nx, y: ny });
    }
  }

  function resetStick() {
    stickTouchId = null;
    knob.style.transform = "translate(-50%, -50%)";
    if (lastSentX !== 0 || lastSentY !== 0) {
      lastSentX = 0; lastSentY = 0;
      send({ cmd: "stick", which: "left", x: 0, y: 0 });
    }
  }

  stick.addEventListener("touchstart", e => {
    e.preventDefault();
    if (stickTouchId === null && e.changedTouches.length > 0) {
      const t = e.changedTouches[0];
      stickTouchId = t.identifier;
      updateStick(t.clientX, t.clientY);
    }
  }, { passive: false });

  stick.addEventListener("touchmove", e => {
    e.preventDefault();
    for (const t of e.changedTouches) {
      if (t.identifier === stickTouchId) {
        updateStick(t.clientX, t.clientY);
        break;
      }
    }
  }, { passive: false });

  stick.addEventListener("touchend", e => {
    for (const t of e.changedTouches) {
      if (t.identifier === stickTouchId) resetStick();
    }
  });
  stick.addEventListener("touchcancel", resetStick);

  checkPing();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Wi-Fi HTTP Server + Ultra-Low-Latency UDP Server
# ---------------------------------------------------------------------------


def get_local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


class WifiGamepadServer:
    def __init__(
        self,
        dispatcher: GamepadDispatcher,
        http_port: int = 8765,
        udp_port: int = 8766,
        logger: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.dispatcher = dispatcher
        self.http_port = http_port
        self.udp_port = udp_port
        self._log = logger or (lambda msg: None)
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._udp_sock: Optional[socket.socket] = None
        self._udp_running = False

    @property
    def is_running(self) -> bool:
        return self._httpd is not None

    def start(self) -> tuple[bool, str]:
        if self._httpd is not None:
            return True, f"http://{get_local_ip()}:{self.http_port} (UDP:{self.udp_port})"

        dispatcher = self.dispatcher

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, code: int, data: dict[str, Any]) -> None:
                body = json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                if self.path in ("/", "/index.html"):
                    body = FIFA22_GAMEPAD_HTML.encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/api/ping":
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "app": "WinController-FIFA22", "pin_required": bool(dispatcher.pin)},
                    )
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False})

            def do_POST(self) -> None:  # noqa: N802
                if self.path not in ("/api/gamepad", "/api/cmd"):
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(min(length, 16384))
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except Exception:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON"})
                    return
                supplied = self.headers.get("X-Pin") or str(payload.get("pin", ""))
                if not dispatcher.check_pin(supplied):
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "Invalid PIN"})
                    return
                ok, msg = dispatcher.execute(payload, source="Wi-Fi")
                self._send_json(HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST, {"ok": ok, "message": msg})

        try:
            self._httpd = ThreadingHTTPServer(("0.0.0.0", self.http_port), Handler)
            threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        except OSError as exc:
            return False, f"HTTP failed: {exc}"

        # Start ultra-low-latency UDP listener for the Android APK
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind(("0.0.0.0", self.udp_port))
            sock.settimeout(1.0)
            self._udp_sock = sock
            self._udp_running = True
            threading.Thread(target=self._udp_loop, daemon=True).start()
        except OSError as exc:
            self._log(f"[Wi-Fi UDP] Could not bind UDP {self.udp_port}: {exc}")

        info = f"http://{get_local_ip()}:{self.http_port} (UDP:{self.udp_port})"
        self._log(f"[Wi-Fi] FIFA 22 Gamepad listening at {info}")
        return True, info

    def _udp_loop(self) -> None:
        assert self._udp_sock is not None
        while self._udp_running:
            try:
                data, _addr = self._udp_sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                payload = json.loads(data.decode("utf-8"))
                if self.dispatcher.check_pin(str(payload.get("pin", ""))):
                    self.dispatcher.execute(payload, source="Wi-Fi UDP")
            except Exception:
                continue

    def stop(self) -> None:
        self._udp_running = False
        if self._udp_sock is not None:
            try:
                self._udp_sock.close()
            except OSError:
                pass
            self._udp_sock = None
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
            self._log("[Wi-Fi] Stopped")


# ---------------------------------------------------------------------------
# Bluetooth RFCOMM Gamepad Server
# ---------------------------------------------------------------------------


class BluetoothGamepadServer:
    def __init__(
        self,
        dispatcher: GamepadDispatcher,
        channel: int = 4,
        logger: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.dispatcher = dispatcher
        self.channel = channel
        self._log = logger or (lambda msg: None)
        self._sock: Optional[socket.socket] = None
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> tuple[bool, str]:
        if self._running:
            return True, f"RFCOMM Channel {self.channel}"
        if not hasattr(socket, "AF_BLUETOOTH"):
            msg = "Bluetooth sockets not available in this Python build"
            self._log(f"[Bluetooth] {msg}")
            return False, msg
        try:
            sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
            sock.bind((socket.BDADDR_ANY, self.channel))
            sock.listen(1)
            sock.settimeout(1.0)
        except OSError as exc:
            msg = f"Turn ON PC Bluetooth: {exc}"
            self._log(f"[Bluetooth] {msg}")
            return False, msg

        self._sock = sock
        self._running = True
        threading.Thread(target=self._accept_loop, daemon=True).start()
        info = f"RFCOMM Channel {self.channel}"
        self._log(f"[Bluetooth] Listening on {info}")
        return True, info

    def _accept_loop(self) -> None:
        assert self._sock is not None
        while self._running:
            try:
                client, addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self._log(f"[Bluetooth] Gamepad connected: {addr}")
            self._handle_client(client)
            self.dispatcher.driver.release_all()
            self._log(f"[Bluetooth] Disconnected: {addr}")

    def _handle_client(self, client: socket.socket) -> None:
        buf = ""
        try:
            while self._running:
                chunk = client.recv(1024)
                if not chunk:
                    break
                buf += chunk.decode("utf-8", errors="ignore")
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        payload = json.loads(line)
                        self.dispatcher.execute(payload, source="Bluetooth")
                    except json.JSONDecodeError:
                        continue
        except OSError:
            pass
        finally:
            try:
                client.close()
            except OSError:
                pass

    def stop(self) -> None:
        self._running = False
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
            self._log("[Bluetooth] Stopped")


# ---------------------------------------------------------------------------
# Desktop GUI (Tkinter)
# ---------------------------------------------------------------------------


def launch_gui(
    driver: Fifa22InputDriver,
    wifi: WifiGamepadServer,
    bt: BluetoothGamepadServer,
    pin: str,
    log_queue: list[str],
) -> None:
    import tkinter as tk
    from tkinter import scrolledtext

    root = tk.Tk()
    root.title("WinController - FIFA 22 Gamepad (Wi-Fi + Bluetooth)")
    root.geometry("600x520")
    root.configure(bg="#07111f")

    card = "#142238"
    tk.Label(
        root,
        text="FIFA 22 Custom Controller (Wi-Fi + Bluetooth)",
        font=("Segoe UI", 15, "bold"),
        bg="#07111f",
        fg="#34d399",
    ).pack(pady=(12, 2))
    tk.Label(
        root,
        text="Use the Android APK (UDP Wi-Fi / Bluetooth) or open the Wi-Fi URL in Phone Browser",
        font=("Segoe UI", 9),
        bg="#07111f",
        fg="#94a3b8",
    ).pack(pady=(0, 8))

    info = tk.Frame(root, bg=card, padx=14, pady=10)
    info.pack(fill="x", padx=16, pady=4)

    wifi_var = tk.StringVar(value="Wi-Fi: Starting...")
    bt_var = tk.StringVar(value="Bluetooth: Starting...")
    pin_var = tk.StringVar(value=f"PIN: {pin if pin else 'Disabled'}   |   Driver: Keyboard (ScanCode)")

    tk.Label(info, textvariable=wifi_var, font=("Consolas", 10, "bold"), bg=card, fg="#34d399", anchor="w").pack(fill="x")
    tk.Label(info, textvariable=bt_var, font=("Consolas", 10), bg=card, fg="#38bdf8", anchor="w").pack(fill="x", pady=(3, 0))
    tk.Label(info, textvariable=pin_var, font=("Consolas", 10, "bold"), bg=card, fg="#facc15", anchor="w").pack(fill="x", pady=(3, 0))

    # Controls row
    ctrl_row = tk.Frame(root, bg="#07111f")
    ctrl_row.pack(fill="x", padx=16, pady=8)

    def switch_driver() -> None:
        target = "xbox360" if driver.mode == "keyboard" else "keyboard"
        ok, msg = driver.set_mode(target)
        pin_var.set(f"PIN: {pin if pin else 'Disabled'}   |   Driver: {msg}")
        if ok:
            drv_btn.config(text="Mode: Xbox 360" if driver.mode == "xbox360" else "Mode: Keyboard")

    def switch_move() -> None:
        nxt = "wasd" if driver.move_scheme == "arrows" else "arrows"
        driver.set_move_scheme(nxt)
        move_btn.config(text=f"Move: {driver.move_scheme.upper()}")

    def switch_preset() -> None:
        nxt = "alternate" if driver.preset == "classic" else "classic"
        driver.set_preset(nxt)
        preset_btn.config(text=f"FIFA: {driver.preset.title()}")

    drv_btn = tk.Button(ctrl_row, text="Mode: Keyboard", command=switch_driver, bg="#2563eb", fg="white", relief="flat", padx=10, pady=6)
    drv_btn.pack(side="left", padx=(0, 6))

    move_btn = tk.Button(ctrl_row, text="Move: ARROWS", command=switch_move, bg="#0d9488", fg="white", relief="flat", padx=10, pady=6)
    move_btn.pack(side="left", padx=(0, 6))

    preset_btn = tk.Button(ctrl_row, text="FIFA: Classic", command=switch_preset, bg="#4f46e5", fg="white", relief="flat", padx=10, pady=6)
    preset_btn.pack(side="left")

    # Keymap legend
    legend = (
        "FIFA 22 Keys -> Move: Arrows | Pass(A): S | Shoot(B): D | Lob(X): A | Through(Y): W\n"
        "Sprint(R2): E | Finesse(R1): C | Chip/Switch(L1): Q | Jockey(L2): L-Shift | Skills: Num 2/4/6/8"
    )
    tk.Label(root, text=legend, font=("Consolas", 8), bg="#0f172a", fg="#cbd5e1", justify="left", padx=10, pady=6).pack(
        fill="x", padx=16, pady=(0, 6)
    )

    log_box = scrolledtext.ScrolledText(root, height=11, bg="#020617", fg="#e2e8f0", font=("Consolas", 9), relief="flat")
    log_box.pack(fill="both", expand=True, padx=16, pady=(0, 12))

    ok_w, msg_w = wifi.start()
    wifi_var.set(f"Wi-Fi: {msg_w}" if ok_w else f"Wi-Fi Error: {msg_w}")
    ok_b, msg_b = bt.start()
    bt_var.set(f"Bluetooth: {msg_b}" if ok_b else f"Bluetooth: {msg_b}")

    def pump() -> None:
        while log_queue:
            log_box.insert(tk.END, log_queue.pop(0) + "\n")
            log_box.see(tk.END)
        root.after(150, pump)

    pump()

    def on_close() -> None:
        driver.release_all()
        wifi.stop()
        bt.stop()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()


def main() -> None:
    parser = argparse.ArgumentParser(description="WinController - FIFA 22 Custom Gamepad")
    parser.add_argument("--port", type=int, default=8765, help="Wi-Fi HTTP port")
    parser.add_argument("--udp-port", type=int, default=8766, help="Wi-Fi low-latency UDP port")
    parser.add_argument("--bt-channel", type=int, default=4, help="Bluetooth RFCOMM channel")
    parser.add_argument("--pin", type=str, default=None, help="4-digit PIN ('' to disable)")
    parser.add_argument("--headless", action="store_true", help="Run without GUI")
    args = parser.parse_args()

    pin = f"{random.randint(1000, 9999)}" if args.pin is None else args.pin
    log_queue: list[str] = []

    def log(msg: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
        log_queue.append(line)
        print(line, flush=True)

    driver = Fifa22InputDriver(logger=log)
    dispatcher = GamepadDispatcher(driver=driver, pin=pin, logger=log)
    wifi = WifiGamepadServer(dispatcher=dispatcher, http_port=args.port, udp_port=args.udp_port, logger=log)
    bt = BluetoothGamepadServer(dispatcher=dispatcher, channel=args.bt_channel, logger=log)

    if args.headless:
        ok_w, msg_w = wifi.start()
        ok_b, msg_b = bt.start()
        print(f"Wi-Fi     : {msg_w} ({'ON' if ok_w else 'OFF'})")
        print(f"Bluetooth : {msg_b} ({'ON' if ok_b else 'OFF'})")
        print(f"PIN       : {pin if pin else 'Disabled'}")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            driver.release_all()
            wifi.stop()
            bt.stop()
        return

    try:
        launch_gui(driver, wifi, bt, pin, log_queue)
    except Exception as exc:
        log(f"GUI unavailable ({exc}); running headless.")
        wifi.start()
        bt.start()
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            driver.release_all()
            wifi.stop()
            bt.stop()


if __name__ == "__main__":
    main()
