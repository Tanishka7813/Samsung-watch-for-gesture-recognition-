"""Safe cursor output for the controller (Windows SendInput via ctypes - no extra dependency).

Safety rules:
  * Nothing moves unless the operator has ENABLED control (F8 toggles; F9 = emergency stop, always disables).
  * Speed is capped (max_speed px/s) and so is each single step (max_step px).
  * Sub-pixel motion is accumulated, so slow speeds still move smoothly instead of rounding to zero.
  * dry_run=True never touches the real cursor; it only records the moves (used by tests).
  * Moves are applied as exact pixel positions (GetCursorPos + SetCursorPos), NOT as relative mouse input:
    relative SendInput goes through Windows "Enhance pointer precision" (mouse acceleration), which
    multiplied the requested speed and made the Step 1 test pattern far too fast.
Hotkeys are read with GetAsyncKeyState, so they work while another window has focus.
"""
import ctypes
import sys

VK_F8, VK_F9 = 0x77, 0x78
_IS_WIN = sys.platform == "win32"


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def _move_by(dx, dy):
    """Move the cursor by exactly (dx, dy) pixels - unaffected by Windows pointer speed / acceleration."""
    p = _Point()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(p))
    ctypes.windll.user32.SetCursorPos(p.x + dx, p.y + dy)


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
                event = self.press(vk)
            self._keys[vk] = down
        return event

    def press(self, vk):
        """Apply one hotkey press (F9 = emergency stop, F8 = toggle). Returns the resulting event."""
        if vk == VK_F9:
            self.stop()
            return "stopped"
        self.enabled = not self.enabled
        self.acc_x = self.acc_y = 0.0
        return "enabled" if self.enabled else "disabled"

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
                _move_by(dx, dy)
        return (dx, dy)


def test_pattern_velocity(t, speed=300.0, side_s=1.0):
    """Velocity (px/s) tracing a square: right, down, left, up - each side side_s seconds; (0, 0) after 4 sides."""
    k = int(t // side_s)
    return [(speed, 0.0), (0.0, speed), (-speed, 0.0), (0.0, -speed)][k] if 0 <= k < 4 else (0.0, 0.0)


class TestPattern:
    """AUTOMATED cursor-driver test: moves the cursor in a square by itself. It does NOT use the watch or the hand.

    Safety: it starts only while control is ON, and it cancels itself - for good - the moment control goes
    OFF (F8 off or F9 stop) or cancel() is called; it never resumes, a new start() is needed.
    """
    __test__ = False  # not a unittest/pytest test class
    DEFAULT_SPEED = 80.0      # px/s - slow enough to watch (was 300 px/s, x Windows acceleration)
    MIN_SPEED, MAX_SPEED = 20.0, 400.0
    SIDE_PX = 200             # square side; each side takes SIDE_PX / speed seconds
    MAX_DT = 0.05             # a UI stall never turns into one big jump

    def __init__(self, cursor, speed=DEFAULT_SPEED):
        self.cursor, self.t = cursor, None
        self.set_speed(speed)

    def set_speed(self, speed):
        self.speed = max(self.MIN_SPEED, min(self.MAX_SPEED, self.cursor.max_speed, float(speed)))

    @property
    def running(self):
        return self.t is not None

    def start(self):
        """Returns False (and does nothing) unless control is ON."""
        if not self.cursor.enabled:
            return False
        self.t = 0.0
        self.cursor.acc_x = self.cursor.acc_y = 0.0
        return True

    def cancel(self):
        self.t = None

    def step(self, dt):
        """Advance by dt seconds. Returns 'running', 'finished', 'cancelled' or None (idle)."""
        if self.t is None:
            return None
        if not self.cursor.enabled:  # F8 off / F9 happened: stop for good
            self.cancel()
            return "cancelled"
        dt = min(max(dt, 0.0), self.MAX_DT)
        if dt == 0.0:
            return "running"
        (x0, y0), (x1, y1) = self._pos(self.t), self._pos(self.t + dt)
        self.t += dt
        self.cursor.move_velocity((x1 - x0) / dt, (y1 - y0) / dt, dt)  # position-based: the square closes exactly
        if self.t * self.speed >= 4 * self.SIDE_PX:
            self.cancel()
            return "finished"
        return "running"

    def _pos(self, t):
        """Point on the square (right, down, left, up) after t seconds; stays at the start once complete."""
        d = min(t * self.speed, 4 * self.SIDE_PX)
        k, r = divmod(d, self.SIDE_PX)
        return [(r, 0.0), (self.SIDE_PX, r), (self.SIDE_PX - r, self.SIDE_PX), (0.0, self.SIDE_PX - r), (0.0, 0.0)][int(k)]
