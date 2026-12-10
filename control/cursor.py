"""Safe cursor output for the controller (Windows SendInput via ctypes - no extra dependency).

Safety rules:
  * Nothing moves unless the operator has ENABLED control (F8 toggles; F9 = emergency stop, always disables).
  * Speed is capped (max_speed px/s) and so is each single step (max_step px).
  * Sub-pixel motion is accumulated, so slow speeds still move smoothly instead of rounding to zero.
  * dry_run=True never touches the real cursor; it only records the moves (used by tests).
Hotkeys are read with GetAsyncKeyState, so they work while another window has focus.
"""
import ctypes
import sys

VK_F8, VK_F9 = 0x77, 0x78
_IS_WIN = sys.platform == "win32"


class _MouseInput(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _Input(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("mi", _MouseInput), ("pad", ctypes.c_byte * 32)]
    _anonymous_ = ("u",)
    _fields_ = [("type", ctypes.c_ulong), ("u", _U)]


def _send_relative(dx, dy):
    inp = _Input(type=0)  # INPUT_MOUSE
    inp.mi = _MouseInput(dx, dy, 0, 0x0001, 0, None)  # MOUSEEVENTF_MOVE, relative (subject to Windows pointer speed)
    ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_Input))


class Cursor:
    def __init__(self, max_speed=2500.0, max_step=60, dry_run=False):
        self.max_speed, self.max_step, self.dry_run = max_speed, max_step, dry_run or not _IS_WIN
        self.enabled = False
        self.acc_x = self.acc_y = 0.0  # sub-pixel remainder
        self.moves = []  # recorded (dx, dy) when dry_run
        self._keys = {VK_F8: False, VK_F9: False}

    # --- operator control ---
    def poll_hotkeys(self):
        """Call regularly from the UI loop. Returns 'enabled' / 'disabled' / 'stopped' on a change, else None."""
        if self.dry_run:
            return None
        event = None
        for vk in (VK_F8, VK_F9):
            down = bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)
            if down and not self._keys[vk]:  # key press edge
                if vk == VK_F9:
                    self.stop()
                    event = "stopped"
                else:
                    self.enabled = not self.enabled
                    self.acc_x = self.acc_y = 0.0
                    event = "enabled" if self.enabled else "disabled"
            self._keys[vk] = down
        return event

    def stop(self):
        self.enabled = False
        self.acc_x = self.acc_y = 0.0

    # --- output ---
    def move_velocity(self, vx, vy, dt):
        """Move by a velocity (px/s, screen axes: +x right, +y down) applied over dt seconds."""
        if not self.enabled or dt <= 0:
            return (0, 0)
        speed = (vx * vx + vy * vy) ** 0.5
        if speed > self.max_speed:  # cap speed, keep direction
            vx, vy = vx * self.max_speed / speed, vy * self.max_speed / speed
        self.acc_x += vx * dt
        self.acc_y += vy * dt
        dx, dy = int(self.acc_x), int(self.acc_y)  # whole pixels now, remainder kept
        dx = max(-self.max_step, min(self.max_step, dx))
        dy = max(-self.max_step, min(self.max_step, dy))
        self.acc_x -= dx
        self.acc_y -= dy
        if dx or dy:
            if self.dry_run:
                self.moves.append((dx, dy))
            else:
                _send_relative(dx, dy)
        return (dx, dy)


def test_pattern_velocity(t, speed=300.0, side_s=1.0):
    """Velocity (px/s) tracing a square: right, down, left, up - each side side_s seconds; (0, 0) after 4 sides."""
    k = int(t // side_s)
    return [(speed, 0.0), (0.0, speed), (-speed, 0.0), (0.0, -speed)][k] if 0 <= k < 4 else (0.0, 0.0)
