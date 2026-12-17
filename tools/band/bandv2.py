"""
bandv2 - Predict EMG armband "Band Protocol v2" codec, legacy DATA decoder and timeline helpers.

Normative sources (in order of precedence):
  * docs/armband/decisions/ADR-001-band-protocol-v2.md
  * docs/armband/research/08-ble-transport-design.md sections 3-5 and 9-10
Golden vectors: firmware/protocol/golden-vectors.json (tests/test_bandv2.py checks them byte for byte).
Derived from the executable reference docs/armband/research/scripts/band_v2_probe.py.

Pure standard library, so it runs anywhere the repo venv runs (and without it).

Timeline model (08 section 5.4): the shared axis is x = the EMG acquisition index (a float). EMG sample k of a
v2 EMG frame sits at x = emg_index + k; legacy DATA samples sit at x = unrolled u8 counter + offset, where the
offset comes from TIME anchors (08 section 5.5); ACC sample k sits at
x = emg_index + emg_frac/65536 + k * period_q16/65536. Seconds since START on the band clock are x * P, with P
the TIME frames' EMG period, emg_period_ns (nominal 1/emg_rate before the first anchor).
"""
from __future__ import annotations

import math
import random
import struct
from collections import Counter, deque
from dataclasses import dataclass, field
from itertools import chain
from typing import ClassVar, Iterable, Optional, Sequence, Union

# ------------------------------------------------------------------------------------------------
# GATT contract (ADR-001 items 1-2)
# ------------------------------------------------------------------------------------------------
SERVICE = "4fafc201-1fb5-459e-8fcc-c5c9c331914b"
DATA = "beb5483e-36e1-4688-b7f5-ea07361b26a8"      # legacy EMG, NOTIFY (frozen, big-endian)
CONTROL = "0000ff01-0000-1000-8000-00805f9b34fb"   # legacy START/STOP/WHORU/STATUS (frozen, no CCCD)
BATTERY = "f633d0ec-46b4-43c1-a39f-1ca06d0602e1"   # legacy u8 percent (frozen)
STREAM = "5cc5dcd9-03cd-4c26-9ee3-bfacb33a8629"    # v2 typed frames, NOTIFY + CCCD
CMD = "4ceb7fad-2a9a-4d82-ae1a-41cb6845a17f"       # v2 ASCII commands, WRITE/WRITE_NR + NOTIFY + CCCD
INFO = "d90310e9-7743-419f-a548-ee14d9200132"      # v2 capabilities, READ, 46 B little-endian
UUID_NAMES = {DATA: "DATA", CONTROL: "CONTROL", BATTERY: "BATTERY", STREAM: "STREAM", CMD: "CMD", INFO: "INFO"}

EMG_RATE_DEFAULT = 500.0
LEGACY_BLOCK = 10          # samples per legacy DATA notification

# ------------------------------------------------------------------------------------------------
# Frame types, flag bits (08 section 4)
# ------------------------------------------------------------------------------------------------
FT_EMG, FT_ACC, FT_TIME, FT_EVENT, FT_STATUS, FT_GYRO = 0x01, 0x02, 0x03, 0x04, 0x05, 0x06
FRAME_TYPE_NAMES = {FT_EMG: "EMG", FT_ACC: "ACC", FT_TIME: "TIME", FT_EVENT: "EVENT", FT_STATUS: "STATUS",
                    FT_GYRO: "GYRO"}

EMG_FLAG_NAMES = {0: "DROP_BEFORE", 1: "SAT"}
ACC_FLAG_NAMES = {0: "OVR", 1: "I2C_ERR", 2: "TS_HW", 3: "CFG_CHANGED", 4: "CLIP", 5: "TX_GAP"}
TIME_FLAG_NAMES = {0: "START", 1: "DISCONTINUITY", 2: "RATE_CHANGED"}
STATUS_FLAG_NAMES = {0: "streaming", 1: "imu_present", 2: "imu_running", 3: "usb_serial_streaming",
                     4: "charging_suspected", 5: "congested_now", 6: "low_battery"}
EVENT_CODES = {1: "MARK", 2: "BUTTON", 3: "IMU_STATE", 4: "LOW_BATTERY", 5: "TX_DROP", 6: "CONFIG", 7: "EMG_DROP",
               8: "CONN"}
IMU_STATES = {0: "absent", 1: "idle", 2: "armed", 3: "running", 4: "error", 5: "recovering"}
IMU_PARTS = {0: "none", 1: "LIS3DH-compatible", 2: "BMI270", 3: "MPU6050", 4: "LSM6DS3"}
PLAYMATES = {0: "PROTO", 1: "VIBZ", 2: "VIBZ_PLUS", 3: "DRYELEC", 0xFF: "unknown"}
FEATURE_BITS = ["STREAM", "CMD", "ACC", "EMG_V2", "TIME", "EVENT_MARK", "STATUS", "SYNC", "USB_SERIAL", "OTA",
                "GYRO", "START_RESUME"]

ACC_OVR, ACC_I2C_ERR, ACC_TS_HW, ACC_CFG_CHANGED, ACC_CLIP, ACC_TX_GAP = 0x01, 0x02, 0x04, 0x08, 0x10, 0x20
TIME_START, TIME_DISCONTINUITY, TIME_RATE_CHANGED = 0x01, 0x02, 0x04
EMG_DROP_BEFORE = 0x01


def flag_names(flags: int, names: dict) -> list:
    return [n for bit, n in sorted(names.items()) if flags >> bit & 1]


# ------------------------------------------------------------------------------------------------
# LIS3DH configuration codes and scale (ADR-001 item 5, 08 section 4.2)
# ------------------------------------------------------------------------------------------------
ODR_HZ = {1: 1.0, 2: 10.0, 3: 25.0, 4: 50.0, 5: 100.0, 6: 200.0, 7: 400.0, 8: 1600.0, 9: 1344.0}
ODR_CODE = {v: k for k, v in ODR_HZ.items()}
FS_G = {0: 2, 1: 4, 2: 8, 3: 16}
FS_CODE = {v: k for k, v in FS_G.items()}
RES_NAMES = {0: "LP8", 1: "NORMAL10", 2: "HR12"}
RES_CODE = {"lp": 0, "normal": 1, "hr": 2}
# mg per left-justified 16-bit LSB, by FS code: ST HR mg/digit / 16 (= normal / 64 = LP / 256).
MG_PER_LSB16 = {0: 1.0 / 16, 1: 2.0 / 16, 2: 4.0 / 16, 3: 12.0 / 16}
MG_PER_LSB16_BY_G = {FS_G[c]: v for c, v in MG_PER_LSB16.items()}
COUNTS_PER_G = {2: 16000, 4: 8000, 8: 4000, 16: 1333}   # 16000/12 = 1333.3 at +-16 g


def acc_cfg(odr_code: int, fs_code: int, res_code: int) -> int:
    """Build the ACC `cfg` byte: b3..0 ODR code, b5..4 FS code, b7..6 resolution."""
    return (odr_code & 0x0F) | ((fs_code & 3) << 4) | ((res_code & 3) << 6)


def split_cfg(cfg: int) -> tuple:
    """(odr_code, fs_code, res_code) from an ACC/INFO cfg byte."""
    return cfg & 0x0F, (cfg >> 4) & 3, (cfg >> 6) & 3


def raw_to_mg(raw: float, fs_code: int) -> float:
    """Left-justified LIS3DH count (any resolution) -> milli-g."""
    return raw * MG_PER_LSB16[fs_code]


def period_q16(emg_rate: float, odr_hz: float) -> int:
    """IMU sample period in EMG samples x 65536."""
    return int(round(emg_rate / odr_hz * 65536))


@dataclass(frozen=True)
class ImuProfile:
    """ADR-001 A1 profile with the register values of research/06 section 5.3."""
    id: str
    odr_hz: float
    fs_g: int
    res: str
    frame_n: int
    ctrl_reg1: int
    ctrl_reg4: int
    fifo_ctrl: int
    experimental: bool
    use: str

    @property
    def odr_code(self) -> int:
        return ODR_CODE[self.odr_hz]

    @property
    def fs_code(self) -> int:
        return FS_CODE[self.fs_g]

    @property
    def res_code(self) -> int:
        return RES_CODE[self.res]

    @property
    def cfg(self) -> int:
        return acc_cfg(self.odr_code, self.fs_code, self.res_code)

    @property
    def mg_per_lsb16(self) -> float:
        return MG_PER_LSB16[self.fs_code]

    def period_q16(self, emg_rate: float = EMG_RATE_DEFAULT) -> int:
        return period_q16(emg_rate, self.odr_hz)

    def command(self) -> str:
        return f"IMU PROFILE {self.id}"


PROFILES = {
    "S": ImuProfile("S", 100.0, 2, "normal", 10, 0x57, 0x80, 0x8A, False, "quiet/balance/upper-limb QA"),
    "D": ImuProfile("D", 200.0, 8, "normal", 10, 0x67, 0xA0, 0x94, False, "default; dynamic lower-limb"),
    "I": ImuProfile("I", 400.0, 16, "normal", 20, 0x77, 0xB0, 0x94, False, "impacts, shank-mounted hub"),
    "M": ImuProfile("M", 1344.0, 2, "normal", 32, 0x97, 0x80, 0x90, True,
                    "experimental MMG; host should send CONN FAST"),
}

# ------------------------------------------------------------------------------------------------
# STREAM frame codecs (one little-endian frame per notification)
# ------------------------------------------------------------------------------------------------
EMG_HDR = struct.Struct("<BBHIBB")                # 10: type flags seq emg_index n nch
ACC_HDR = struct.Struct("<BBHIIHIBB")             # 20: type flags seq imu_index emg_index emg_frac period_q16 n cfg
TIME_FMT = struct.Struct("<BBHIQIIBB")            # 26: type flags seq emg_index t_us emg_period_ns dropped nch rsv
EVENT_HDR = struct.Struct("<BBHIHB")              # 11: type code seq emg_index emg_frac len (+payload)
STATUS_FMT = struct.Struct("<BBHIHBBHHHIIHH6B")   # 36
INFO_FMT = struct.Struct("<8BIHBBHBBHH6BH6sHBBI")  # 46
assert (EMG_HDR.size, ACC_HDR.size, TIME_FMT.size, EVENT_HDR.size, STATUS_FMT.size, INFO_FMT.size) == \
    (10, 20, 26, 11, 36, 46)


class FrameError(ValueError):
    """A notification that claims a known frame type but violates its layout."""


@dataclass
class EmgFrame:
    seq: int
    emg_index: int
    samples: list                  # list of per-sample tuples of nch raw ADC codes
    flags: int = 0
    nch: int = 0
    type: ClassVar[int] = FT_EMG

    def __post_init__(self):
        self.samples = [tuple(s) for s in self.samples]
        if not self.nch and self.samples:
            self.nch = len(self.samples[0])

    @property
    def n(self) -> int:
        return len(self.samples)

    def encode(self) -> bytes:
        if self.nch <= 0:
            raise FrameError("EMG frame needs nch > 0")
        body = b"".join(struct.pack("<%dH" % self.nch, *s) for s in self.samples)
        return EMG_HDR.pack(FT_EMG, self.flags & 0xFF, self.seq & 0xFFFF, self.emg_index & 0xFFFFFFFF, self.n,
                            self.nch) + body

    @classmethod
    def decode(cls, b: bytes) -> "EmgFrame":
        if len(b) < EMG_HDR.size:
            raise FrameError(f"EMG frame too short: {len(b)}")
        _, flags, seq, idx, n, nch = EMG_HDR.unpack_from(b, 0)
        need = EMG_HDR.size + 2 * n * nch
        if nch == 0 or len(b) != need:
            raise FrameError(f"EMG len {len(b)} != {need}")
        vals = struct.unpack_from("<%dH" % (n * nch), b, EMG_HDR.size)
        return cls(seq=seq, emg_index=idx, samples=[vals[i * nch:(i + 1) * nch] for i in range(n)], flags=flags,
                   nch=nch)

    def to_dict(self) -> dict:
        return dict(type=FT_EMG, flags=self.flags, seq=self.seq, emg_index=self.emg_index, n=self.n, nch=self.nch,
                    samples=[list(s) for s in self.samples])

    @classmethod
    def from_dict(cls, d: dict) -> "EmgFrame":
        return cls(seq=d["seq"], emg_index=d["emg_index"], samples=d["samples"], flags=d.get("flags", 0),
                   nch=d.get("nch", 0))


@dataclass
class AccFrame:
    seq: int
    imu_index: int
    emg_index: int
    emg_frac: int
    period_q16: int
    cfg: int
    samples: list                  # list of (x, y, z) raw left-justified counts, sensor axes
    flags: int = 0
    type: ClassVar[int] = FT_ACC

    def __post_init__(self):
        self.samples = [tuple(s) for s in self.samples]

    @property
    def n(self) -> int:
        return len(self.samples)

    @property
    def odr_code(self) -> int:
        return self.cfg & 0x0F

    @property
    def fs_code(self) -> int:
        return (self.cfg >> 4) & 3

    @property
    def res(self) -> int:
        return (self.cfg >> 6) & 3

    @property
    def odr_hz(self) -> float:
        return ODR_HZ.get(self.odr_code, float("nan"))

    @property
    def fs_g(self) -> int:
        return FS_G[self.fs_code]

    @property
    def mg_per_lsb16(self) -> float:
        return MG_PER_LSB16[self.fs_code]

    def position(self, k: int, emg_index: Optional[int] = None) -> float:
        """EMG-axis position of sample k: emg_index + emg_frac/65536 + k * period_q16/65536.

        Pass an unrolled `emg_index` to place the frame on an axis longer than 32 bits."""
        base = self.emg_index if emg_index is None else emg_index
        return base + self.emg_frac / 65536.0 + k * self.period_q16 / 65536.0

    def positions(self, emg_index: Optional[int] = None) -> list:
        return [self.position(k, emg_index) for k in range(self.n)]

    def samples_mg(self) -> list:
        m = self.mg_per_lsb16
        return [(x * m, y * m, z * m) for x, y, z in self.samples]

    def flag_names(self) -> list:
        return flag_names(self.flags, ACC_FLAG_NAMES)

    def encode(self) -> bytes:
        body = b"".join(struct.pack("<3h", *s) for s in self.samples)
        return ACC_HDR.pack(FT_ACC, self.flags & 0xFF, self.seq & 0xFFFF, self.imu_index & 0xFFFFFFFF,
                            self.emg_index & 0xFFFFFFFF, self.emg_frac & 0xFFFF, self.period_q16 & 0xFFFFFFFF,
                            self.n, self.cfg & 0xFF) + body

    @classmethod
    def decode(cls, b: bytes) -> "AccFrame":
        if len(b) < ACC_HDR.size:
            raise FrameError(f"ACC frame too short: {len(b)}")
        _, flags, seq, imu_idx, emg_idx, frac, per, n, cfg = ACC_HDR.unpack_from(b, 0)
        need = ACC_HDR.size + 6 * n
        if len(b) != need:
            raise FrameError(f"ACC len {len(b)} != {need}")
        xyz = struct.unpack_from("<%dh" % (3 * n), b, ACC_HDR.size)
        return cls(seq=seq, imu_index=imu_idx, emg_index=emg_idx, emg_frac=frac, period_q16=per, cfg=cfg,
                   samples=[xyz[i * 3:i * 3 + 3] for i in range(n)], flags=flags)

    def to_dict(self) -> dict:
        return dict(type=FT_ACC, flags=self.flags, seq=self.seq, imu_index=self.imu_index, emg_index=self.emg_index,
                    emg_frac=self.emg_frac, period_q16=self.period_q16, n=self.n, cfg=self.cfg,
                    odr_code=self.odr_code, fs_code=self.fs_code, res=self.res,
                    samples=[list(s) for s in self.samples])

    @classmethod
    def from_dict(cls, d: dict) -> "AccFrame":
        return cls(seq=d["seq"], imu_index=d["imu_index"], emg_index=d["emg_index"], emg_frac=d["emg_frac"],
                   period_q16=d["period_q16"], cfg=d["cfg"], samples=d["samples"], flags=d.get("flags", 0))


@dataclass
class TimeFrame:
    seq: int
    emg_index: int
    t_us: int
    emg_period_ns: int
    emg_dropped: int
    nch: int
    flags: int = 0
    type: ClassVar[int] = FT_TIME

    def flag_names(self) -> list:
        return flag_names(self.flags, TIME_FLAG_NAMES)

    def encode(self) -> bytes:
        return TIME_FMT.pack(FT_TIME, self.flags & 0xFF, self.seq & 0xFFFF, self.emg_index & 0xFFFFFFFF, self.t_us,
                             self.emg_period_ns, self.emg_dropped & 0xFFFFFFFF, self.nch, 0)

    @classmethod
    def decode(cls, b: bytes) -> "TimeFrame":
        if len(b) < TIME_FMT.size:      # appended fields are allowed (len >= minimum)
            raise FrameError(f"TIME frame too short: {len(b)}")
        _, flags, seq, idx, t_us, per_ns, dropped, nch, _r = TIME_FMT.unpack_from(b, 0)
        return cls(seq=seq, emg_index=idx, t_us=t_us, emg_period_ns=per_ns, emg_dropped=dropped, nch=nch,
                   flags=flags)

    def to_dict(self) -> dict:
        return dict(type=FT_TIME, flags=self.flags, seq=self.seq, emg_index=self.emg_index, t_us=self.t_us,
                    emg_period_ns=self.emg_period_ns, emg_dropped=self.emg_dropped, nch=self.nch)

    @classmethod
    def from_dict(cls, d: dict) -> "TimeFrame":
        return cls(seq=d["seq"], emg_index=d["emg_index"], t_us=d["t_us"], emg_period_ns=d["emg_period_ns"],
                   emg_dropped=d["emg_dropped"], nch=d["nch"], flags=d.get("flags", 0))


@dataclass
class EventFrame:
    seq: int
    code: int
    emg_index: int
    emg_frac: int = 0
    payload: bytes = b""
    type: ClassVar[int] = FT_EVENT

    @property
    def name(self) -> str:
        return EVENT_CODES.get(self.code, f"CODE{self.code}")

    @property
    def position(self) -> float:
        return self.emg_index + self.emg_frac / 65536.0

    def encode(self) -> bytes:
        if len(self.payload) > 255:
            raise FrameError("EVENT payload > 255 bytes")
        return EVENT_HDR.pack(FT_EVENT, self.code & 0xFF, self.seq & 0xFFFF, self.emg_index & 0xFFFFFFFF,
                              self.emg_frac & 0xFFFF, len(self.payload)) + bytes(self.payload)

    @classmethod
    def decode(cls, b: bytes) -> "EventFrame":
        if len(b) < EVENT_HDR.size:
            raise FrameError(f"EVENT frame too short: {len(b)}")
        _, code, seq, idx, frac, ln = EVENT_HDR.unpack_from(b, 0)
        if len(b) < EVENT_HDR.size + ln:
            raise FrameError(f"EVENT payload truncated: len={ln}, have {len(b) - EVENT_HDR.size}")
        return cls(seq=seq, code=code, emg_index=idx, emg_frac=frac,
                   payload=bytes(b[EVENT_HDR.size:EVENT_HDR.size + ln]))

    def to_dict(self) -> dict:
        return dict(type=FT_EVENT, code=self.code, seq=self.seq, emg_index=self.emg_index, emg_frac=self.emg_frac,
                    payload=self.payload.hex())

    @classmethod
    def from_dict(cls, d: dict) -> "EventFrame":
        p = d.get("payload", b"")
        return cls(seq=d["seq"], code=d["code"], emg_index=d["emg_index"], emg_frac=d.get("emg_frac", 0),
                   payload=bytes.fromhex(p) if isinstance(p, str) else bytes(p))


STATUS_KEYS = ("flags seq uptime_ms batt_mv batt_pct phy att_mtu conn_interval ll_tx_octets emg_dropped "
               "notify_fail imu_overruns i2c_errors").split()


@dataclass
class StatusFrame:
    seq: int
    flags: int
    uptime_ms: int
    batt_mv: int
    batt_pct: int
    phy: int
    att_mtu: int
    conn_interval: int
    ll_tx_octets: int
    emg_dropped: int
    notify_fail: int
    imu_overruns: int
    i2c_errors: int
    quality: tuple = (0xFF,) * 6
    type: ClassVar[int] = FT_STATUS

    def flag_names(self) -> list:
        return flag_names(self.flags, STATUS_FLAG_NAMES)

    def encode(self) -> bytes:
        return STATUS_FMT.pack(FT_STATUS, self.flags & 0xFF, self.seq & 0xFFFF, self.uptime_ms & 0xFFFFFFFF,
                               self.batt_mv, self.batt_pct, self.phy, self.att_mtu, self.conn_interval,
                               self.ll_tx_octets, self.emg_dropped & 0xFFFFFFFF, self.notify_fail & 0xFFFFFFFF,
                               self.imu_overruns & 0xFFFF, self.i2c_errors & 0xFFFF, *tuple(self.quality)[:6])

    @classmethod
    def decode(cls, b: bytes) -> "StatusFrame":
        if len(b) < STATUS_FMT.size:
            raise FrameError(f"STATUS frame too short: {len(b)}")
        v = STATUS_FMT.unpack_from(b, 0)
        d = dict(zip(["type"] + STATUS_KEYS, v[:14]))
        d.pop("type")
        return cls(quality=tuple(v[14:20]), **d)

    def to_dict(self) -> dict:
        d = dict(type=FT_STATUS)
        d.update({k: getattr(self, k) for k in STATUS_KEYS})
        d["quality"] = list(self.quality)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "StatusFrame":
        return cls(quality=tuple(d.get("quality", (0xFF,) * 6)), **{k: d[k] for k in STATUS_KEYS})


@dataclass
class UnknownFrame:
    """Future or vendor frame type: readers skip it (08 section 4.1)."""
    type: int
    flags: int
    seq: int
    raw: bytes

    def to_dict(self) -> dict:
        return dict(type=self.type, flags=self.flags, seq=self.seq, unknown=True, raw=self.raw.hex())


Frame = Union[EmgFrame, AccFrame, TimeFrame, EventFrame, StatusFrame, UnknownFrame]
_DECODERS = {FT_EMG: EmgFrame, FT_ACC: AccFrame, FT_TIME: TimeFrame, FT_EVENT: EventFrame, FT_STATUS: StatusFrame}


def decode_frame(b: bytes) -> Frame:
    """Decode one STREAM notification. Unknown types come back as UnknownFrame; malformed known types raise."""
    b = bytes(b)
    if len(b) < 4:
        raise FrameError("frame shorter than the common 4-byte prefix")
    cls = _DECODERS.get(b[0])
    if cls is None:
        return UnknownFrame(type=b[0], flags=b[1], seq=struct.unpack_from("<H", b, 2)[0], raw=b)
    return cls.decode(b)


def frame_from_dict(d: dict) -> Frame:
    """Inverse of Frame.to_dict() (used by the golden-vector tests)."""
    cls = _DECODERS.get(d["type"])
    if cls is None:
        raise FrameError(f"unknown frame type {d['type']}")
    return cls.from_dict(d)


# ------------------------------------------------------------------------------------------------
# INFO characteristic (READ, >= 46 bytes, little-endian, append-only)
# ------------------------------------------------------------------------------------------------
INFO_FIELDS = ("info_ver proto_major proto_minor board_id fw_major fw_minor fw_patch fw_flags fw_git chip_rev "
               "playmate emg_ch emg_rate emg_bits emg_legacy_block adc_fullscale_mv features imu_part imu_addr "
               "imu_whoami imu_state imu_cfg imu_max_n imu_odr_mask ble_addr att_mtu acc_frame_n emg_frame_n "
               "reserved").split()


def _mac_str(b: bytes) -> str:
    return ":".join(f"{x:02X}" for x in b)


def _mac_bytes(s: Union[str, bytes]) -> bytes:
    if isinstance(s, (bytes, bytearray)):
        return bytes(s)
    return bytes.fromhex(s.replace(":", "").replace("-", ""))


@dataclass
class Info:
    info_ver: int = 1
    proto_major: int = 2
    proto_minor: int = 0
    board_id: int = 1
    fw_major: int = 1
    fw_minor: int = 1
    fw_patch: int = 0
    fw_flags: int = 0
    fw_git: int = 0
    chip_rev: int = 0
    playmate: int = 3
    emg_ch: int = 3
    emg_rate: int = 500
    emg_bits: int = 12
    emg_legacy_block: int = 10
    adc_fullscale_mv: int = 0
    features: int = 0
    imu_part: int = 0
    imu_addr: int = 0
    imu_whoami: int = 0
    imu_state: int = 0
    imu_cfg: int = 0
    imu_max_n: int = 32
    imu_odr_mask: int = 0
    ble_addr: bytes = b"\x00" * 6
    att_mtu: int = 23
    acc_frame_n: int = 0
    emg_frame_n: int = 0
    reserved: int = 0
    extra_bytes: int = 0

    @property
    def features_list(self) -> list:
        return [n for i, n in enumerate(FEATURE_BITS) if self.features >> i & 1]

    def has_feature(self, name: str) -> bool:
        return name.upper() in self.features_list

    @property
    def ble_address(self) -> str:
        return _mac_str(self.ble_addr)

    @property
    def proto(self) -> str:
        return f"{self.proto_major}.{self.proto_minor}"

    @property
    def fw_version(self) -> str:
        return f"{self.fw_major}.{self.fw_minor}.{self.fw_patch}+{self.fw_git:08x}"

    @property
    def imu_present(self) -> bool:
        return self.imu_part != 0 and self.imu_state != 0

    def encode(self) -> bytes:
        vals = [getattr(self, k) for k in INFO_FIELDS]
        vals[INFO_FIELDS.index("ble_addr")] = _mac_bytes(self.ble_addr)
        return INFO_FMT.pack(*vals)

    @classmethod
    def decode(cls, b: bytes) -> "Info":
        b = bytes(b)
        if len(b) < INFO_FMT.size:
            raise FrameError(f"INFO too short: {len(b)}")
        d = dict(zip(INFO_FIELDS, INFO_FMT.unpack_from(b, 0)))
        return cls(extra_bytes=len(b) - INFO_FMT.size, **d)   # later minor versions append, never reorder

    def to_dict(self) -> dict:
        d = {k: getattr(self, k) for k in INFO_FIELDS}
        d["ble_addr"] = self.ble_address
        d["features_list"] = self.features_list
        d["extra_bytes"] = self.extra_bytes
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Info":
        kw = {k: d[k] for k in INFO_FIELDS if k in d}
        if "ble_addr" in kw:
            kw["ble_addr"] = _mac_bytes(kw["ble_addr"])
        return cls(**kw)


def decode_info(b: bytes) -> Info:
    return Info.decode(b)


def format_info(info: Info) -> str:
    odr, fs, res = split_cfg(info.imu_cfg)
    return "\n".join([
        f"  protocol {info.proto} (info_ver {info.info_ver}), firmware {info.fw_version}, board {info.board_id}, "
        f"chip_rev {info.chip_rev}, playmate {PLAYMATES.get(info.playmate, info.playmate)}",
        f"  EMG: {info.emg_ch} ch @ {info.emg_rate} Hz, {info.emg_bits} bit, legacy block {info.emg_legacy_block}, "
        f"v2 frame n {info.emg_frame_n}, adc_fullscale_mv {info.adc_fullscale_mv or 'uncalibrated'}",
        f"  IMU: {IMU_PARTS.get(info.imu_part, info.imu_part)} addr 0x{info.imu_addr:02X} "
        f"WHO_AM_I 0x{info.imu_whoami:02X} state {IMU_STATES.get(info.imu_state, info.imu_state)}; cfg "
        f"ODR {ODR_HZ.get(odr, '?')} Hz, +-{FS_G[fs]} g, {RES_NAMES.get(res, res)}; frame n {info.acc_frame_n}, "
        f"max n {info.imu_max_n}, odr_mask 0x{info.imu_odr_mask:04X}",
        f"  BLE {info.ble_address}, ATT MTU {info.att_mtu}; features {','.join(info.features_list) or '-'}"
        + (f"; {info.extra_bytes} appended byte(s)" if info.extra_bytes else ""),
    ])


# ------------------------------------------------------------------------------------------------
# Legacy DATA (frozen: 10 x [u8 counter][u16 BE x nch])
# ------------------------------------------------------------------------------------------------
LEGACY_LENGTHS = (7, 13, 70, 130)


def legacy_sample_length(n: int) -> Optional[int]:
    """Bytes per sample, with the same rule as BlePacketDecoder.sampleLengthFor (Kotlin/Swift)."""
    if n <= 0:
        return None
    if n == 130 or (n % 13 == 0 and n % 7 != 0):
        return 13
    if n % 7 == 0:
        return 7
    return None


def decode_legacy(b: bytes) -> Optional[list]:
    """Legacy DATA packet -> [(counter, (ch0, ch1, ...)), ...] or None for an undecodable length."""
    b = bytes(b)
    sl = legacy_sample_length(len(b))
    if sl is None:
        return None
    out = []
    for off in range(0, len(b) - sl + 1, sl):
        ch = tuple((b[off + 1 + 2 * i] << 8) | b[off + 2 + 2 * i] for i in range((sl - 1) // 2))
        out.append((b[off], ch))
    return out


def encode_legacy(counters: Union[int, Sequence[int]], samples: Sequence[Sequence[int]]) -> bytes:
    """Build a legacy DATA packet. `counters` is the first counter (then +1 per sample) or one per sample."""
    if isinstance(counters, int):
        counters = [(counters + i) & 0xFF for i in range(len(samples))]
    out = bytearray()
    for c, s in zip(counters, samples):
        out.append(c & 0xFF)
        for v in s:
            out += struct.pack(">H", v & 0xFFFF)
    return bytes(out)


class Unwrapper:
    """Unwrap an N-bit counter with the same policy as SampleCounterTracker (forward delta <= modulus/2).

    push(c) -> (unrolled, missing_before) or (None, 0) for a duplicate/reordered value. The first value is
    returned as-is (golden: 254,255,0,1,3 -> 259 with 1 missing)."""

    def __init__(self, bits: int):
        self.mod = 1 << bits
        self.last: Optional[int] = None

    def push(self, c: int):
        if self.last is None:
            self.last = c
            return c, 0
        d = (c - self.last) % self.mod
        if d == 0 or d > self.mod // 2:
            return None, 0
        self.last += d
        return self.last, d - 1


def unroll_near(value: int, reference: int, bits: int = 32) -> int:
    """The unrolled integer congruent to `value` (mod 2**bits) that is nearest to `reference`."""
    mod = 1 << bits
    cand = reference - (reference % mod) + (value % mod)
    if cand - reference > mod // 2:
        cand -= mod
    elif reference - cand > mod // 2:
        cand += mod
    return cand


# ------------------------------------------------------------------------------------------------
# CMD grammar (08 section 4.9)
# ------------------------------------------------------------------------------------------------
CMD_MAX_LEN = 60
ERR_CODES = ("unknown", "args", "state", "absent", "mtu", "busy", "i2c")


def format_command(verb: str, *args, tag: Optional[int] = None) -> bytes:
    """ASCII command, e.g. format_command('IMU', 'PROFILE', 'D', tag=7) -> b'#7 IMU PROFILE D'."""
    text = " ".join([verb.strip().upper()] + [str(a) for a in args])
    if tag is not None:
        if not 0 <= int(tag) <= 9999:
            raise ValueError("tag must be 0..9999")
        text = f"#{int(tag)} {text}"
    return check_command(text)


def check_command(text: str) -> bytes:
    b = text.strip().encode("ascii")
    if not b:
        raise ValueError("empty command")
    if len(b) > CMD_MAX_LEN:
        raise ValueError(f"command longer than {CMD_MAX_LEN} bytes")
    return b


@dataclass
class Reply:
    raw: str
    ok: bool
    verb: str
    kv: dict
    words: list                    # positional words after the verb (ERR code, WHORU name, VERSION string)
    tag: Optional[int] = None

    @property
    def errcode(self) -> Optional[str]:
        return None if self.ok or not self.words else self.words[0].lower()


def parse_reply(data: Union[bytes, str]) -> Optional[Reply]:
    """Parse `[#id ](OK|ERR) VERB k=v ...`; None when the text is not a CMD reply."""
    text = data.decode("ascii", "replace") if isinstance(data, (bytes, bytearray)) else str(data)
    text = text.replace("\x00", "").strip()
    toks = text.split()
    tag = None
    if toks and toks[0].startswith("#") and toks[0][1:].isdigit():
        tag = int(toks[0][1:])
        toks = toks[1:]
    if not toks or toks[0].upper() not in ("OK", "ERR"):
        return None
    kv, words = {}, []
    for t in toks[2:]:
        if "=" in t:
            k, v = t.split("=", 1)
            kv[k] = v
        else:
            words.append(t)
    return Reply(raw=text, ok=toks[0].upper() == "OK", verb=toks[1].upper() if len(toks) > 1 else "", kv=kv,
                 words=words, tag=tag)


def imu_on_command(odr_hz: float, fs_g: int, res: str = "NORMAL", n: Optional[int] = None) -> str:
    parts = ["IMU", "ON", f"{odr_hz:g}", str(int(fs_g)), res.upper()]
    if n:
        parts.append(str(int(n)))
    return " ".join(parts)


# ------------------------------------------------------------------------------------------------
# Timeline helpers
# ------------------------------------------------------------------------------------------------
def _linfit(xs: Sequence[float], ys: Sequence[float]):
    """Least squares y = a + b x (centred for precision). Returns (a, b) or (None, None)."""
    n = len(xs)
    if n < 2:
        return None, None
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None, None
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    return my - b * mx, b


class TimeAnchors:
    """TIME anchors -> device clock model t_us = t0_us + period_us * x (x = unrolled EMG index).

    The rule the firmware implements (08 sections 5.2, 5.4; timebase.c pb_tb_frame/pb_tb_time_us): TIME carries
    t_us = T0 + P * emg_index with P = its emg_period_ns and T0 = its running lower envelope, which only moves down
    as later ADC frames show less ISR latency. So period_us is the anchors' emg_period_ns and t0_us the lowest
    t_us - P * x. (A free least-squares line through the converging anchors tilts: -7 ppm and T0 81 us late on
    firmware/protocol/firmware-session.json.) One epoch: one BandDecoder per START, and RATE only changes while
    stopped. Same rule as the Kotlin/Swift TimeAnchorFit."""

    def __init__(self, nominal_period_us: float = 1e6 / EMG_RATE_DEFAULT):
        self.nominal_period_us = nominal_period_us
        self.points: list = []            # (x, t_us)
        self.frames: list = []
        self._t0_range = None             # (lowest, highest) t_us - P * x

    def add(self, x: int, frame: TimeFrame):
        self.points.append((x, frame.t_us))
        self.frames.append(frame)
        if frame.emg_period_ns:
            self.nominal_period_us = frame.emg_period_ns / 1000.0
        t0 = frame.t_us - self.nominal_period_us * x
        lo, hi = self._t0_range or (t0, t0)
        self._t0_range = (min(lo, t0), max(hi, t0))

    def __len__(self):
        return len(self.points)

    def fit(self):
        """(t0_us, period_us); t0 = 0 before the first anchor."""
        return (self._t0_range[0] if self._t0_range else 0.0), self.nominal_period_us

    @property
    def period_us(self) -> float:
        """The anchors' emg_period_ns in us (nominal 1/emg_rate before the first anchor)."""
        return self.nominal_period_us

    @property
    def t0_us(self) -> float:
        return self.fit()[0]

    @property
    def ppm_vs_nominal(self) -> Optional[float]:
        """Always None: P is the anchors' own emg_period_ns, so TIME carries no crystal error to measure (the band
        clock against the host is ClockMapper.drift_ppm)."""
        return None

    def max_residual_samples(self) -> float:
        """How far the highest anchor sits above the T0 line, in EMG samples (> 1 is flagged, 08 section 5.4)."""
        if not self._t0_range:
            return 0.0
        return (self._t0_range[1] - self._t0_range[0]) / self.nominal_period_us

    def seconds(self, x: float) -> float:
        """Seconds since START (index 0) on the band clock."""
        return x * self.period_us / 1e6

    def device_us(self, x: float) -> float:
        t0, p = self.fit()
        return t0 + p * x

    @property
    def emg_dropped(self) -> int:
        return self.frames[-1].emg_dropped if self.frames else 0

    @property
    def discontinuities(self) -> int:
        return sum(1 for f in self.frames if f.flags & TIME_DISCONTINUITY)


class ClockMapper:
    """Device seconds -> host seconds with a lower-envelope fit (08 section 5.7).

    For each notification add(dev_s of its newest sample, host arrival time). The minimum of
    (host - dev) per `window_s` window approximates the fastest transport path; a line through those minima
    gives host = dev + a + b * dev (b = clock drift). Timestamps therefore carry the constant floor latency."""

    def __init__(self, window_s: float = 1.0, max_windows: int = 120, min_fit_windows: int = 4,
                 outlier_s: float = 0.005):
        self.window_s = window_s
        self.max_windows = max_windows
        self.min_fit_windows = min_fit_windows
        self.outlier_s = outlier_s
        self.minima: dict = {}            # window id -> (d_min, dev_s)
        self._ab = None

    def add(self, dev_s: float, host_s: float):
        w = int(math.floor(dev_s / self.window_s))
        d = host_s - dev_s
        cur = self.minima.get(w)
        if cur is None or d < cur[0]:
            self.minima[w] = (d, dev_s)
            self._ab = None
        if len(self.minima) > self.max_windows:
            for k in sorted(self.minima)[:len(self.minima) - self.max_windows]:
                del self.minima[k]

    @property
    def ready(self) -> bool:
        return bool(self.minima)

    def coefficients(self):
        """(a, b) with host = dev + a + b * dev. Only closed windows are fitted (the newest window's minimum is
        still converging); until `min_fit_windows` exist, b = 0 and a = the smallest minimum. One robust pass
        drops windows more than `outlier_s` above the line (e.g. a congested second)."""
        if self._ab is None:
            if not self.minima:
                self._ab = (0.0, 0.0)
            else:
                keys = sorted(self.minima)
                pts = [self.minima[k] for k in (keys[:-1] if len(keys) > 1 else keys)]
                ab = (min(p[0] for p in pts), 0.0)
                if len(pts) >= self.min_fit_windows:
                    a, b = _linfit([p[1] for p in pts], [p[0] for p in pts])
                    if a is not None:
                        keep = [p for p in pts if p[0] - (a + b * p[1]) < self.outlier_s]
                        if self.min_fit_windows <= len(keep) < len(pts):
                            a2, b2 = _linfit([p[1] for p in keep], [p[0] for p in keep])
                            if a2 is not None:
                                a, b = a2, b2
                        ab = (a, b)
                self._ab = ab
        return self._ab

    def to_host(self, dev_s: float) -> float:
        a, b = self.coefficients()
        return dev_s + a + b * dev_s

    @property
    def drift_ppm(self) -> float:
        return self.coefficients()[1] * 1e6


# ------------------------------------------------------------------------------------------------
# Decoder pipeline: notifications -> samples on the EMG-index axis
# ------------------------------------------------------------------------------------------------
@dataclass
class EmgSample:
    x: int                         # EMG acquisition index (v2 axis; unrolled u8 counter on legacy-only firmware)
    codes: tuple                   # raw ADC codes per channel
    host_t: float                  # arrival time of the notification that carried it


@dataclass
class AccSample:
    x: float                       # position on the EMG axis
    imu_index: int
    raw: tuple                     # left-justified counts, sensor axes
    mg: tuple
    fs_g: int
    flags: int
    host_t: float


@dataclass
class DecoderStats:
    legacy_packets: int = 0
    legacy_bad_len: int = 0
    legacy_samples: int = 0
    legacy_gaps: int = 0
    legacy_missing: int = 0
    legacy_dup_or_reorder: int = 0
    legacy_resyncs: int = 0          # counter accepted after an arrival pause although it looked backwards
    legacy_slips_fixed: int = 0      # a segment after a gap needed a +k*256 offset (fixed before release)
    legacy_slips_late: int = 0       # a segment released on a guessed offset was later corrected by TIME
    legacy_misplaced: int = 0        # samples emitted on a guessed offset that TIME later showed was wrong
    legacy_unconfirmed: int = 0      # samples emitted on an offset no TIME anchor has confirmed (v2 firmware)
    legacy_offset_mismatch: int = 0  # anchor implied an offset that would move a segment backwards (ignored)
    legacy_anchors_matched: int = 0  # TIME anchors whose DATA block was found (confirmations included)
    legacy_anchors_unmatched: int = 0  # TIME anchors whose DATA block never arrived in the match window
    legacy_mapping: str = "none"     # "time" | "counter" (legacy-only firmware) | "none"
    legacy_offset: Optional[int] = None
    emg_v2_frames: int = 0
    emg_v2_samples: int = 0
    emg_v2_gaps: int = 0
    emg_v2_missing: int = 0
    emg_ignored_frames: int = 0
    stream_frames: Counter = field(default_factory=Counter)
    stream_decode_errors: int = 0
    stream_seq_lost: int = 0
    stream_unknown: int = 0
    acc_frames: int = 0
    acc_samples: int = 0
    acc_gaps: int = 0
    acc_missing: int = 0
    acc_backward: int = 0
    acc_flags: Counter = field(default_factory=Counter)
    events: list = field(default_factory=list)
    last_status: Optional[StatusFrame] = None
    battery_pct: Optional[int] = None
    emg_nch: int = 0
    cmd_replies: list = field(default_factory=list)


class BandDecoder:
    """Turns recorded or live notifications into EMG and ACC samples on the common EMG-index axis.

    emg_source: "legacy" (DATA characteristic) or "v2" (EMG frames on STREAM).
    expect_time: True for v2 firmware (legacy samples are held back until a TIME anchor fixes their offset,
    at most `holdback_s`; offline decoding passes math.inf so nothing is released on a guess that a later
    anchor could still correct), False for legacy-only firmware (x = unrolled u8 counter, emitted immediately).
    One decoder per START: a new START restarts the band's index at 0.

    Legacy timeline (08 section 5.5; first-light bug L-20260925-23, fix L-20260925-62). The legacy counter is
    emg_index & 0xFF, so the unrolled counter u differs from the true index by an offset that is a multiple of
    256 and can only change across a DATA arrival pause > `outage_s` (a shorter pause cannot hide 256 samples
    behind the firmware's 16-slot ring). Blocks are grouped into pause-free segments with one offset each.

    * A TIME anchor x names the first sample of one DATA block; because blocks start every 10 ticks, the blocks
      sharing x's counter byte are exactly those at x + k*1280. An anchor is matched only to (1) a block whose
      segment offset TIME already fixed and that maps to exactly x, or (2) a block of a segment whose offset is
      still open (or guessed), at most `anchor_lookback` samples behind the newest counter and, once the
      band-to-host clock is known, arriving within [-0.25 s, `anchor_max_delay_s`] of the moment block x was
      made (a wrong same-byte block is ~2.56 s off; the true one can be late by a link stall).
    * The firmware sends TIME from a lower-priority ring than DATA, so an anchor reaches the host before its own
      block only when the host dispatches one connection event's STREAM notifications before its DATA ones (the
      first-light pattern). Such an anchor waits up to `anchor_early_s` for its block instead of matching the
      newest same-byte block, which is x - 1280 (the old decoder did that and wrote 51 blocks 1280 samples late).
    * A segment no anchor fixes is guessed (_guess): the block phase gives the hidden wraps mod 5, the arrival
      clock the multiple of 1280. `legacy_segments()` reports how every run was placed."""

    PHASE_GUESS_TOLERANCE_S = 0.5    # floor-fit error tolerated when the block phase fixes m mod 5
    MAX_CLOCK_DRIFT = 500e-6         # a steeper band-to-host slope is a filling TX queue, not a crystal

    def __init__(self, emg_rate: float = EMG_RATE_DEFAULT, emg_source: str = "legacy", expect_time: bool = True,
                 holdback_s: float = 2.5, outage_s: float = 0.25, anchor_lookback: int = 640,
                 anchor_early_s: float = 0.5, anchor_max_delay_s: float = 2.3, guess_tolerance_s: float = 0.1):
        if emg_source not in ("legacy", "v2"):
            raise ValueError("emg_source must be 'legacy' or 'v2'")
        if not 0 < anchor_lookback < 1280:
            raise ValueError("anchor_lookback must be inside the 1280-sample counter-byte ambiguity")
        self.emg_rate = float(emg_rate)
        self.emg_source = emg_source
        self.expect_time = expect_time
        self.holdback_s = holdback_s
        self.outage_s = outage_s
        self.anchor_lookback = int(anchor_lookback)
        self.anchor_early_s = anchor_early_s
        self.anchor_max_delay_s = anchor_max_delay_s
        self.guess_tolerance_s = guess_tolerance_s
        self._arrival = ClockMapper()           # band seconds -> host arrival floor, from TIME-confirmed blocks
        self._arrival_counter = ClockMapper()   # the same from "counter" segments (before any anchor matched)
        self._time_floor: Optional[float] = None  # min(host - band seconds) over TIME frames (>= the true floor)
        self.anchors = TimeAnchors(1e6 / self.emg_rate)
        self.stats = DecoderStats()
        self._u_last: Optional[int] = None
        self._legacy_host_last: Optional[float] = None
        self._pending: deque = deque()          # legacy blocks waiting for their segment offset (arrival order)
        self._recent: deque = deque(maxlen=160)  # released legacy blocks, for anchor matching
        self._segs: list = []                   # gap-free segments: dict(offset, state, released)
        self._early: deque = deque()            # anchors waiting for their DATA block: (x, host_t, newest_u)
        self._u8_missing = 0                    # missing samples as the u8 counter sees them
        self._x_ref = 0
        self._seq = Unwrapper(16)
        self._acc_next: Optional[int] = None
        self._acc_ref = 0
        self._emg_next: Optional[int] = None
        self._emg_out: list = []
        self._acc_out: list = []
        if not expect_time and emg_source == "legacy":
            self.stats.legacy_mapping = "counter"
            self.stats.legacy_offset = 0

    # ---------------------------------------------------------------- dispatch
    def feed(self, uuid: str, payload: bytes, host_t: float):
        u = uuid.lower()
        if u == DATA:
            self.feed_data(payload, host_t)
        elif u == STREAM:
            self.feed_stream(payload, host_t)
        elif u == BATTERY:
            if payload:
                self.stats.battery_pct = payload[0]
        elif u == CMD:
            rep = parse_reply(payload)
            self.stats.cmd_replies.append((host_t, rep.raw if rep else bytes(payload).decode("ascii", "replace")))

    # ---------------------------------------------------------------- legacy DATA
    def feed_data(self, payload: bytes, host_t: float):
        st = self.stats
        st.legacy_packets += 1
        payload = bytes(payload)
        s = decode_legacy(payload)
        if s is None or len(payload) not in LEGACY_LENGTHS:
            st.legacy_bad_len += 1
            return
        if self.emg_source != "legacy":
            return
        pause = (host_t - self._legacy_host_last) if self._legacy_host_last is not None else 0.0
        self._legacy_host_last = host_t
        block_samples, u_first, byte_first = [], None, None
        for i, (c, codes) in enumerate(s):
            if self._u_last is None:
                u = c
            else:
                d = (c - self._u_last) % 256
                if d == 0 or d > 128:
                    if i == 0 and pause > self.outage_s:
                        d = d or 256                 # outage: take it as forward; TIME fixes multiples of 256
                        st.legacy_resyncs += 1
                    else:
                        st.legacy_dup_or_reorder += 1
                        continue
                u = self._u_last + d
                if d > 1:
                    st.legacy_gaps += 1
                    st.legacy_missing += d - 1
                    self._u8_missing += d - 1
            self._u_last = u
            if u_first is None:
                u_first, byte_first = u, c
            block_samples.append((u, codes))
            st.legacy_samples += 1
        if not block_samples:
            return
        st.emg_nch = len(block_samples[0][1])
        # A u8 wrap can hide only behind an arrival pause: between DATA arrivals < outage_s apart the firmware
        # ring (16 blocks, drop-oldest) can skip at most ~14 blocks (< 256 samples), so a visible counter gap
        # without a pause is exact and keeps the segment's offset.
        if not self._segs or pause > self.outage_s:
            self._open_segment()
        seg = self._segs[-1]
        self._note_phase(seg, block_samples)
        if seg["u_first"] is None:
            seg["u_first"], seg["host_first"] = u_first, host_t
        seg["u_last"], seg["host_last"] = block_samples[-1][0], host_t
        seg["n"] += len(block_samples)
        block = dict(u_first=u_first, byte=byte_first, samples=block_samples, host_t=host_t,
                     seg=len(self._segs) - 1, released=False)
        self._pending.append(block)
        self._match_early(block)
        self._feed_clock((block,))
        self._drain()
        self._expire_pending(host_t)

    # A segment is a run of legacy blocks without an arrival pause, with one offset (true index - unrolled counter,
    # a multiple of 256). state: "open" (offset unknown, blocks held back), "time" (set or confirmed by a TIME
    # anchor), "guess" (holdback expired or finish(): offset from its neighbours and the arrival clock), "counter"
    # (no anchor has matched yet: the counter is the axis).
    def _open_segment(self):
        seg = dict(offset=None, state="open", released=0, phase=None, n=0, u_first=None, u_last=None,
                   host_first=None, host_last=None)
        if not self.expect_time:
            seg["offset"], seg["state"] = (self._segs[-1]["offset"] if self._segs else 0), "counter"
        self._segs.append(seg)

    def legacy_segments(self) -> list:
        """The legacy timeline as runs of DATA blocks between arrival pauses: first/last EMG index, samples,
        how the offset was fixed ("time" = a TIME anchor matched a block of the run; "guess" = block phase +
        arrival clock; "counter" = no anchor at all; "open" = not decided yet) and host arrival span. Samples in
        "guess" runs sit on the right index unless a stall delayed them > ~2 s (then +-1280 is possible)."""
        out = []
        for seg in self._segs:
            if not seg["n"]:
                continue
            off = seg["offset"]
            out.append(dict(first=None if off is None else seg["u_first"] + off,
                            last=None if off is None else seg["u_last"] + off, samples=seg["n"],
                            state=seg["state"], offset=off, host_first=seg["host_first"],
                            host_last=seg["host_last"]))
        return out

    @staticmethod
    def _note_phase(seg: dict, block_samples: list):
        """Block phase of a segment: u_first mod 10 of its full, gap-free blocks (-1 when they disagree).

        The firmware starts a DATA block every 10 acquisition ticks and its TX ring drops whole blocks, so the
        true block starts keep one phase mod 10 across link losses (a firmware ADC drop can shift it; TIME then
        carries DISCONTINUITY). A hidden slip of 256*m moves the unrolled phase by -6*m mod 10, which fixes m
        mod 5 without any TIME anchor (_guess)."""
        if seg["phase"] == -1 or len(block_samples) != LEGACY_BLOCK:
            return
        u0 = block_samples[0][0]
        if block_samples[-1][0] - u0 != LEGACY_BLOCK - 1:
            return                           # a counter gap inside the block: not a whole block
        p = u0 % LEGACY_BLOCK
        if seg["phase"] is None:
            seg["phase"] = p
        elif seg["phase"] != p:
            seg["phase"] = -1

    def _release(self, block: dict):
        seg = self._segs[block["seg"]]
        block["released"] = True
        seg["released"] += len(block["samples"])
        if seg["state"] != "time" and self.expect_time:
            self.stats.legacy_unconfirmed += len(block["samples"])
        self._recent.append(block)
        if seg["state"] == "counter":
            # provisional arrival clock while no TIME anchor has matched (TIME starved or absent): it assumes the
            # counter axis, which is all the decoder has then; used only to bound hidden wraps in _guess.
            self._arrival_counter.add(self.seconds(block["samples"][-1][0] + seg["offset"]), block["host_t"])
        for u, codes in block["samples"]:
            self._emg_out.append(EmgSample(x=u + seg["offset"], codes=codes, host_t=block["host_t"]))

    def _feed_clock(self, blocks):
        """Arrival clock from blocks whose segment offset TIME confirmed (released or still held)."""
        for blk in blocks:
            seg = self._segs[blk["seg"]]
            if seg["state"] == "time" and not blk.get("clocked"):
                blk["clocked"] = True
                self._arrival.add(self.seconds(blk["samples"][-1][0] + seg["offset"]), blk["host_t"])

    def _arrival_ok(self, x: int, blk: dict) -> bool:
        """Could `blk` be the block that starts at index x, judging by when it arrived?

        `late` = arrival - (band time of its last sample mapped to the host at the floor latency). The floor comes
        from TIME-confirmed blocks; before any exists, from TIME frames' own arrivals, which can only overestimate
        it (a TIME frame may trail its DATA block by the TX backlog, hence the wider lower tolerance and the
        tighter upper one). Same-byte blocks are 2.56 s apart, so a wrong candidate is >= ~2.5 s early or late;
        the true block can be late by a link stall (its 16-slot ring keeps the newest blocks)."""
        dev_s = self.seconds(x + len(blk["samples"]) - 1)
        if self._arrival.ready:
            a, drift = self._clock_coefficients(self._arrival)
            late, lo, hi = blk["host_t"] - (dev_s + a + drift * dev_s), -0.25, self.anchor_max_delay_s
        elif self._time_floor is not None:
            late, lo, hi = blk["host_t"] - (dev_s + self._time_floor), -0.75, min(self.anchor_max_delay_s, 1.5)
        else:
            return True
        return lo <= late <= hi

    def _clock_coefficients(self, clock: ClockMapper):
        """(a, drift) of an arrival clock; a slope beyond MAX_CLOCK_DRIFT (latency growing while the TX ring fills
        on an overloaded link) is replaced by the smallest latency seen, with no slope."""
        a, drift = clock.coefficients()
        if abs(drift) > self.MAX_CLOCK_DRIFT:
            a, drift = min(d for d, _ in clock.minima.values()), 0.0
        return a, drift

    def _drain(self):
        """Release held blocks in arrival order while their segment offset is known."""
        while self._pending and self._segs[self._pending[0]["seg"]]["offset"] is not None:
            self._release(self._pending.popleft())

    def _guess(self, seg_i: int):
        """No anchor matched this segment in time: take the previous offset plus the hidden u8 wraps m that the
        block phase (m mod 5) and the arrival clock (multiples of 5 = 1280 samples) imply. A later TIME anchor
        can still correct it (counted as a late slip when samples were already emitted)."""
        seg = self._segs[seg_i]
        ref = next((s for s in reversed(self._segs[:seg_i]) if s["offset"] is not None), None)
        prev = ref["offset"] if ref is not None else None
        if prev is None and not self._arrival.ready:
            # No TIME anchor ever matched (legacy-only firmware or TIME disabled): the counter is the axis.
            seg["offset"], seg["state"] = 0, "counter"
            if self.stats.legacy_mapping != "time":
                self.stats.legacy_mapping = "counter"
        else:
            base = prev or 0                 # offsets are >= 0 and only grow
            m5 = None
            p_ref, p_seg = (ref["phase"] if ref is not None else None), seg["phase"]
            if p_ref is not None and p_seg is not None and p_ref >= 0 and p_seg >= 0:
                # (p_seg + base + 256 m) and (p_ref + base) are the same true phase mod 10 (None: it moved)
                m5 = next((m for m in range(5) if (p_seg - p_ref + 256 * m) % 10 == 0), None)
            if m5 is None:                   # the clock alone: exact while the least delay is < ~0.4 s
                m_max = self._wraps_from_arrival(seg_i, base, self.guess_tolerance_s)
                m = max(0, m_max) if m_max is not None else 0
            else:                            # phase fixes m mod 5; the clock only has to pick within 2.56 s
                m_max = self._wraps_from_arrival(seg_i, base, self.PHASE_GUESS_TOLERANCE_S)
                m = m5 if m_max is None or m_max < m5 else m5 + 5 * ((m_max - m5) // 5)
            off = base + 256 * m
            _, hi = self._time_bounds(seg_i)
            if hi is not None and off > hi:
                fits = [base + 256 * k for k in range((hi - base) // 256 + 1) if m5 is None or k % 5 == m5]
                off = max(fits) if fits else hi
            seg["offset"], seg["state"] = off, "guess"
            self.stats.legacy_slips_fixed += prev is not None and off != prev
        self._update_missing()

    def _wraps_from_arrival(self, seg_i: int, prev: int, tol_s: float) -> Optional[int]:
        """Most hidden u8 wraps a held segment can have, from the arrival times of its blocks on the band clock;
        None before any arrival clock exists.

        With offset `prev`, a block arriving at host time h sits (h at the floor latency, in samples) minus
        (its last u + prev) = 256*m + its queueing delay (>= 0) behind, so the least-delayed block bounds m from
        above; `tol_s` absorbs error in the floor estimate. The clock is the TIME-confirmed one, else the
        provisional counter-axis one."""
        clock = self._arrival if self._arrival.ready else self._arrival_counter
        if not clock.ready:
            return None
        a, drift = self._clock_coefficients(clock)
        per_s = self.anchors.period_us / 1e6
        excess = [((blk["host_t"] - a) / (1.0 + drift)) / per_s - (blk["samples"][-1][0] + prev)
                  for blk in self._pending if blk["seg"] == seg_i]
        if not excess:
            return None
        return int(math.floor((min(excess) + tol_s / per_s) / 256.0))

    def _expire_pending(self, now: float):
        while self._early and now - self._early[0][1] > self.anchor_early_s:
            self._early.popleft()
            self.stats.legacy_anchors_unmatched += 1
        while self._pending and now - self._pending[0]["host_t"] > self.holdback_s:
            self._guess(self._pending[0]["seg"])
            self._drain()

    def _update_missing(self):
        """legacy_missing = what the u8 counter saw + the k*256 slips between segments with known offsets."""
        extra, prev = 0, None
        for seg in self._segs:
            if seg["offset"] is None:
                continue
            if prev is not None:
                extra += seg["offset"] - prev
            prev = seg["offset"]
        self.stats.legacy_missing = self._u8_missing + extra
        if prev is not None:
            self.stats.legacy_offset = prev

    def _time_bounds(self, seg_i: int):
        """Offsets of the nearest TIME-confirmed segments before and after seg_i (slips only move forward)."""
        lo = next((s["offset"] for s in reversed(self._segs[:seg_i]) if s["state"] == "time"), None)
        hi = next((s["offset"] for s in self._segs[seg_i + 1:] if s["state"] == "time"), None)
        return lo, hi

    def _find_block(self, x: int) -> Optional[dict]:
        """The DATA block anchored by TIME index x among the blocks already received, or None.

        Candidates share x's counter byte and start at most `anchor_lookback` samples behind the newest counter.
        A block that a TIME-confirmed segment offset maps to exactly x wins; otherwise the newest candidate in an
        open or guessed segment. A byte match inside a TIME-confirmed segment that maps elsewhere is the block
        x - k*1280, never the anchor's own block (the first-light bug, L-20260925-23)."""
        if self._u_last is None:
            return None
        low, best = x & 0xFF, None
        for blk in chain(reversed(self._pending), reversed(self._recent)):
            if self._u_last - blk["u_first"] > self.anchor_lookback:
                break
            if blk["byte"] != low:
                continue
            seg = self._segs[blk["seg"]]
            if seg["state"] == "time":
                if blk["u_first"] + seg["offset"] == x:
                    return blk
            elif best is None and self._arrival_ok(x, blk):
                best = blk
        return best

    def _accept(self, x: int, blk: dict) -> bool:
        """Apply anchor x to its DATA block. False when that contradicts what TIME already established."""
        st = self.stats
        seg_i = blk["seg"]
        seg = self._segs[seg_i]
        implied = x - blk["u_first"]
        if seg["state"] != "time" and not self._arrival_ok(x, blk):
            return False                     # arrived seconds away from when block x was made: x +- k*1280
        if seg["offset"] != implied:
            if seg["state"] == "time":
                return False                 # a TIME-confirmed segment has no slip inside it
            lo, hi = self._time_bounds(seg_i)
            lo = max(lo or 0, 0)             # the first counter is true & 0xFF and slips only add wraps
            if implied < lo or (hi is not None and implied > hi):
                st.legacy_offset_mismatch += 1
                return False                 # would move the segment backwards over a neighbour
            if seg["offset"] is not None and seg["released"]:
                st.legacy_slips_late += 1    # samples already emitted on the guessed offset stay misplaced
                st.legacy_misplaced += seg["released"]
            else:
                prev = next((s["offset"] for s in reversed(self._segs[:seg_i]) if s["offset"] is not None), None)
                if prev is not None and implied != prev:
                    st.legacy_slips_fixed += 1
            seg["offset"] = implied
        if seg["state"] != "time" and seg["released"] and self.expect_time:
            st.legacy_unconfirmed -= seg["released"]     # confirmed now, or counted as misplaced above
        seg["state"] = "time"
        st.legacy_anchors_matched += 1
        st.legacy_mapping = "time"
        self._feed_clock(b for b in chain(self._recent, self._pending) if b["seg"] == seg_i)
        self._update_missing()
        self._drain()
        return True

    def _match_early(self, block: dict):
        """Anchors that arrived before their DATA block (STREAM dispatched before DATA) meet it here."""
        if not self._early:
            return
        keep = deque()
        for x, h_a, u_at in self._early:
            if (block["byte"] == x & 0xFF and block["host_t"] - h_a <= self.anchor_early_s
                    and (u_at is None or 0 < block["u_first"] - u_at <= self.anchor_lookback)
                    and self._accept(x, block)):
                continue
            keep.append((x, h_a, u_at))
        self._early = keep

    def _reconcile(self, x: int, host_t: float):
        """08 section 5.5: a TIME anchor names the device index x of the first sample of one DATA block."""
        blk = self._find_block(x)
        if blk is not None and self._accept(x, blk):
            return
        self._early.append((x, host_t, self._u_last))

    # ---------------------------------------------------------------- STREAM
    def feed_stream(self, payload: bytes, host_t: float):
        st = self.stats
        try:
            f = decode_frame(payload)
        except FrameError:
            st.stream_decode_errors += 1
            return
        _, miss = self._seq.push(f.seq)
        st.stream_seq_lost += miss
        if isinstance(f, UnknownFrame):
            st.stream_unknown += 1
            st.stream_frames[f"0x{f.type:02X}"] += 1
            return
        st.stream_frames[FRAME_TYPE_NAMES[f.type]] += 1
        if isinstance(f, TimeFrame):
            x = unroll_near(f.emg_index, self._x_ref)
            self._x_ref = max(self._x_ref, x)
            self.anchors.add(x, f)
            if self.emg_source == "legacy":
                floor = host_t - self.seconds(x)
                self._time_floor = floor if self._time_floor is None else min(self._time_floor, floor)
                self._reconcile(x, host_t)
        elif isinstance(f, AccFrame):
            self._on_acc(f, host_t)
        elif isinstance(f, EmgFrame):
            self._on_emg_v2(f, host_t)
        elif isinstance(f, StatusFrame):
            st.last_status = f
        elif isinstance(f, EventFrame):
            x = unroll_near(f.emg_index, self._x_ref)
            st.events.append((x + f.emg_frac / 65536.0, f, host_t))
        if self.emg_source == "legacy":
            self._expire_pending(host_t)

    def _on_acc(self, f: AccFrame, host_t: float):
        st = self.stats
        st.acc_frames += 1
        for name in f.flag_names():
            st.acc_flags[name] += 1
        base = unroll_near(f.emg_index, self._x_ref)
        imu = unroll_near(f.imu_index, self._acc_ref)
        if self._acc_next is not None and imu != self._acc_next:
            if imu > self._acc_next:
                st.acc_gaps += 1
                st.acc_missing += imu - self._acc_next
            else:
                st.acc_backward += 1
        self._acc_next = imu + f.n
        self._acc_ref = imu + f.n
        mgs = f.samples_mg()
        for k, (raw, mg) in enumerate(zip(f.samples, mgs)):
            self._acc_out.append(AccSample(x=f.position(k, base), imu_index=imu + k, raw=raw, mg=mg, fs_g=f.fs_g,
                                           flags=f.flags, host_t=host_t))
        st.acc_samples += f.n

    def _on_emg_v2(self, f: EmgFrame, host_t: float):
        st = self.stats
        if self.emg_source != "v2":
            st.emg_ignored_frames += 1
            return
        st.emg_v2_frames += 1
        x0 = unroll_near(f.emg_index, self._x_ref)
        if self._emg_next is not None and x0 != self._emg_next:
            if x0 > self._emg_next:
                st.emg_v2_gaps += 1
                st.emg_v2_missing += x0 - self._emg_next
        self._emg_next = x0 + f.n
        self._x_ref = max(self._x_ref, x0 + f.n - 1)
        st.emg_nch = f.nch
        for k, codes in enumerate(f.samples):
            self._emg_out.append(EmgSample(x=x0 + k, codes=codes, host_t=host_t))
        st.emg_v2_samples += f.n

    # ---------------------------------------------------------------- output
    def pop(self):
        """Samples that are ready (legacy samples appear once their offset is known)."""
        e, a = self._emg_out, self._acc_out
        self._emg_out, self._acc_out = [], []
        return e, a

    def finish(self):
        """Release everything still held back (with the best offset known) and return the remaining samples."""
        while self._pending:
            if self._segs[self._pending[0]["seg"]]["offset"] is None:
                self._guess(self._pending[0]["seg"])
            self._drain()
        self.stats.legacy_anchors_unmatched += len(self._early)
        self._early.clear()
        return self.pop()

    def seconds(self, x: float) -> float:
        """Seconds since START on the band clock (x * the TIME frames' EMG period, nominal before the first anchor)."""
        return self.anchors.seconds(x)


def summarize(dec: BandDecoder, duration_s: float, emg_samples: Sequence[EmgSample] = (),
              acc_samples: Sequence[AccSample] = ()) -> str:
    """Human-readable drop / gap / overrun statistics."""
    st, out = dec.stats, []
    dur = max(duration_s, 1e-9)
    if dec.emg_source == "legacy":
        out.append("=== EMG (legacy DATA) ===")
        out.append(f"  packets={st.legacy_packets} samples={st.legacy_samples} ({st.legacy_samples / dur:.1f}/s, "
                   f"nominal {dec.emg_rate:.0f}) gaps={st.legacy_gaps} missing={st.legacy_missing} "
                   f"dup/reorder={st.legacy_dup_or_reorder} bad_len={st.legacy_bad_len}")
        out.append(f"  timeline: {st.legacy_mapping} (offset={st.legacy_offset}) u8_resyncs={st.legacy_resyncs} "
                   f"slips_fixed_by_TIME={st.legacy_slips_fixed} slips_late={st.legacy_slips_late} "
                   f"offset_mismatch={st.legacy_offset_mismatch}")
        if dec.expect_time:
            segs = dec.legacy_segments()
            out.append(f"  anchors matched={st.legacy_anchors_matched} unmatched={st.legacy_anchors_unmatched}; "
                       f"runs={len(segs)} ({sum(s['state'] == 'time' for s in segs)} TIME-confirmed); "
                       f"samples on unconfirmed offsets={st.legacy_unconfirmed} misplaced(live)={st.legacy_misplaced}")
    else:
        out.append("=== EMG (v2 frames on STREAM) ===")
        out.append(f"  frames={st.emg_v2_frames} samples={st.emg_v2_samples} ({st.emg_v2_samples / dur:.1f}/s) "
                   f"gaps={st.emg_v2_gaps} missing={st.emg_v2_missing}")
    if emg_samples:
        xs = [s.x for s in emg_samples]
        uniq = len(set(xs))
        out.append(f"  decoded: {len(emg_samples)} samples, index {min(xs)}..{max(xs)} "
                   f"({(max(xs) - min(xs) + 1) - uniq} holes on the index axis, "
                   f"{len(xs) - uniq} index collisions)")
    if st.stream_frames or st.stream_decode_errors:
        out.append("=== STREAM ===")
        out.append(f"  frames={dict(st.stream_frames)} decode_errors={st.stream_decode_errors} "
                   f"lost_notifications(seq)={st.stream_seq_lost} unknown_types={st.stream_unknown}")
    if len(dec.anchors):
        out.append("=== TIME anchors ===")
        out.append(f"  anchors={len(dec.anchors)} period={dec.anchors.period_us:.4f} us (TIME emg_period_ns) "
                   f"max_residual={dec.anchors.max_residual_samples():.2f} samples "
                   f"emg_dropped(firmware)={dec.anchors.emg_dropped} discontinuities={dec.anchors.discontinuities}")
    if st.acc_frames:
        out.append("=== ACC ===")
        flags = dict(st.acc_flags)
        out.append(f"  frames={st.acc_frames} samples={st.acc_samples} ({st.acc_samples / dur:.1f}/s) "
                   f"imu_index_gaps={st.acc_gaps} missing={st.acc_missing} backward={st.acc_backward} "
                   f"overruns(OVR)={flags.get('OVR', 0)} i2c_err={flags.get('I2C_ERR', 0)} "
                   f"tx_gap={flags.get('TX_GAP', 0)} clip={flags.get('CLIP', 0)} "
                   f"cfg_changed={flags.get('CFG_CHANGED', 0)}")
        if len(acc_samples) > 10:
            xs = [a.x for a in acc_samples]
            ks = [float(a.imu_index) for a in acc_samples]
            _, per = _linfit(ks, xs)
            mags = sorted(math.sqrt(sum(c * c for c in a.mg)) for a in acc_samples)
            eff = dec.emg_rate / per if per else float("nan")
            out.append(f"  effective ODR from the EMG-anchored fit = {eff:.3f} Hz; |a| median="
                       f"{mags[len(mags) // 2]:.0f} mg (about 1000 at rest); FS +-{acc_samples[-1].fs_g} g")
    if st.events:
        out.append("=== EVENTS ===")
        for x, f, _ in st.events[:20]:
            out.append(f"  x={x:.2f} {f.name} payload={f.payload!r}")
    if st.last_status is not None:
        s = st.last_status
        out.append("=== STATUS (last) ===")
        out.append(f"  flags={s.flag_names()} batt={s.batt_pct}% {s.batt_mv} mV mtu={s.att_mtu} "
                   f"itv={s.conn_interval * 1.25:.2f} ms phy={s.phy} dle={s.ll_tx_octets} emg_dropped={s.emg_dropped} "
                   f"notify_fail={s.notify_fail} imu_overruns={s.imu_overruns} i2c_errors={s.i2c_errors}")
    return "\n".join(out)


# ------------------------------------------------------------------------------------------------
# Synthetic band (tests, demos, the LSL bridge without hardware)
# ------------------------------------------------------------------------------------------------
class SyntheticBand:
    """Generates the notification sequence a band would send after START, with realistic timing.

    Model: EMG sample i is taken at t = i / emg_rate (band clock, seconds since START); IMU sample j at
    tau0 + j / (odr * (1 + imu_odr_error)); frames are queued as the firmware would (DATA every 10 samples,
    TIME right after its DATA block, ACC after each firmware FIFO read); host arrival = host clock (offset,
    ppm drift) of the queue time + latency + exponential jitter, monotonic in queue order.
    `taps_s` puts a spike on EMG CH0 and on ACC X at the same band time (alignment checks).
    `outages` = [(start_s, dur_s)] drops every notification queued in those windows (link outage).
    `watermark=True` writes (index % 4096) into the last EMG channel so tests can check the index mapping.

    Connection-event link model (`conn_interval_s` set; first-light arrival pattern, L-20260925-23):
    the firmware TX task sends at most `event_capacity` notifications per connection event, taken from its
    rings in priority order DATA > EMG v2 > ACC > TIME/EVENT > STATUS (ble_link.cpp take_next), FIFO inside a
    ring, STREAM seq assigned at send time. Rings have the firmware slot counts (pb_config.h) and drop their
    oldest frame when full (a dropped STREAM frame leaves a seq gap). A whole event arrives at the host as one
    burst. With probability `stream_first_p` per event the host dispatches the burst's STREAM notifications
    before its DATA ones (per-characteristic callbacks racing on Windows), so a TIME anchor can reach the
    decoder before the DATA block it anchors. In this mode `outages` are link stalls: no connection events, the
    rings fill and overflow. After notifications(), `delivery_log` lists (host_t, kind, emg_index) in arrival
    order, kind "DATA" (index of the block's first sample), "TIME", "ACC", "STATUS" or "EMG"."""

    def __init__(self, *, v2: bool = True, emg_rate: float = EMG_RATE_DEFAULT, nch: int = 3, profile: str = "D",
                 imu: bool = True, emg_v2: bool = False, imu_odr_error: float = 0.008, taps_s: Sequence[float] = (),
                 outages: Sequence[tuple] = (), watermark: bool = False, latency_s: float = 0.008,
                 jitter_s: float = 0.004, host_offset_s: float = 1000.0, host_ppm: float = 40.0,
                 time_period_s: float = 1.0, t0_us: int = 5_000_000, seed: int = 1,
                 conn_interval_s: Optional[float] = None, event_capacity: int = 6, stream_first_p: float = 0.0):
        self.v2, self.emg_rate, self.nch = v2, float(emg_rate), nch
        self.profile = PROFILES[profile]
        self.imu = imu and v2
        self.emg_v2 = emg_v2 and v2
        self.imu_odr_error = imu_odr_error
        self.taps_s = list(taps_s)
        self.outages = list(outages)
        self.watermark = watermark
        self.latency_s, self.jitter_s = latency_s, jitter_s
        self.host_offset_s, self.host_ppm = host_offset_s, host_ppm
        self.time_period_s = time_period_s
        self.t0_us = t0_us
        self.conn_interval_s = conn_interval_s
        self.event_capacity = max(1, int(event_capacity))
        self.stream_first_p = stream_first_p
        self.delivery_log: list = []
        self.rng = random.Random(seed)
        self.tau0 = 0.0033

    def host_time(self, t_band: float) -> float:
        return self.host_offset_s + t_band * (1.0 + self.host_ppm * 1e-6)

    def _emg_codes(self, i: int) -> tuple:
        t = i / self.emg_rate
        out = []
        for c in range(self.nch):
            v = 2048 + self.rng.gauss(0.0, 12.0) + 150.0 * math.sin(2 * math.pi * 7.0 * t + c)
            if c == 0:
                for tt in self.taps_s:
                    k = i - int(round(tt * self.emg_rate))
                    if 0 <= k < 15:
                        v += 1600.0 * math.exp(-k / 3.0)
            out.append(int(min(4095, max(0, round(v)))))
        if self.watermark:
            out[-1] = i % 4096
        return tuple(out)

    def _acc_raw(self, tau: float, tap_js: set, j: int) -> tuple:
        mg_per = self.profile.mg_per_lsb16
        x_mg = 200.0 * math.sin(2 * math.pi * 0.5 * tau) + self.rng.gauss(0.0, 8.0)
        y_mg = 50.0 + self.rng.gauss(0.0, 8.0)
        z_mg = 1000.0 + self.rng.gauss(0.0, 8.0)
        if j in tap_js:
            x_mg += 3000.0
        full = 32768 * mg_per

        def q(mg):  # 10-bit left-justified: multiples of 64
            raw = int(round(mg / mg_per / 64.0)) * 64
            return max(-32768, min(32704, raw)) if abs(mg) < full else (32704 if mg > 0 else -32768)
        return q(x_mg), q(y_mg), q(z_mg)

    def notifications(self, seconds: float) -> list:
        """[(host_t, uuid, payload)] in queue order for `seconds` of streaming after START."""
        q = []                                     # (queue_time, order, uuid, payload, (kind, emg_index))
        order = 0
        seq = 0
        n_emg = int(seconds * self.emg_rate)
        per_time = max(1, int(round(self.time_period_s * self.emg_rate)))
        emg_n = LEGACY_BLOCK
        for first in range(0, n_emg - emg_n + 1, emg_n):
            samples = [self._emg_codes(i) for i in range(first, first + emg_n)]
            t_ready = (first + emg_n - 1) / self.emg_rate + 0.0005
            if self.emg_v2:
                q.append((t_ready, order, STREAM, EmgFrame(seq, first, samples).encode(), ("EMG", first)))
                seq += 1
            else:
                q.append((t_ready, order, DATA, encode_legacy(first & 0xFF, samples), ("DATA", first)))
            order += 1
            if self.v2 and first % per_time == 0:
                tf = TimeFrame(seq, first, self.t0_us + first * int(round(1e6 / self.emg_rate)),
                               int(round(1e9 / self.emg_rate)), 0, self.nch, flags=TIME_START if first == 0 else 0)
                q.append((t_ready, order, STREAM, tf.encode(), ("TIME", first)))
                seq += 1
                order += 1
            if self.v2 and first % int(self.emg_rate) == 0 and first > 0:
                stf = StatusFrame(seq, 0x07 if self.imu else 0x01, int(first / self.emg_rate * 1000) + 12345, 3990,
                                  87, 2, 247, 12, 251, 0, 0, 0, 0)
                q.append((t_ready, order, STREAM, stf.encode(), ("STATUS", first)))
                seq += 1
                order += 1
        if self.imu:
            odr_true = self.profile.odr_hz * (1.0 + self.imu_odr_error)
            ts = 1.0 / odr_true
            n_imu = int((seconds - self.tau0) / ts)
            tap_js = {int(round((tt - self.tau0) / ts)) for tt in self.taps_s}
            per_q16 = int(round(ts * self.emg_rate * 65536))
            poll = 0.010 if self.profile.odr_hz < 1000 else 0.004
            fn = self.profile.frame_n
            for jf in range(0, n_imu - fn + 1, fn):
                tau_first = self.tau0 + jf * ts
                tau_last = self.tau0 + (jf + fn - 1) * ts
                xpos = tau_first * self.emg_rate
                idx = int(math.floor(xpos))
                frac = int(round((xpos - idx) * 65536))
                if frac >= 65536:
                    idx, frac = idx + 1, frac - 65536
                raws = [self._acc_raw(self.tau0 + (jf + k) * ts, tap_js, jf + k) for k in range(fn)]
                t_read = math.ceil(tau_last / poll) * poll + 0.0003
                q.append((t_read, order, STREAM,
                          AccFrame(0, jf, idx, frac, per_q16, self.profile.cfg, raws,
                                   flags=ACC_CFG_CHANGED if jf == 0 else 0), ("ACC", idx)))
                order += 1
        q.sort(key=lambda r: (r[0], r[1]))
        if self.conn_interval_s:
            return self._deliver_by_connection_events(q)
        out, last_arrival = [], -1e18
        self.delivery_log = []
        seq2 = 0
        for t_queue, _, uuid, payload, tag in q:
            if isinstance(payload, AccFrame):          # STREAM seq follows queue order
                payload.seq = seq2
                payload = payload.encode()
            if uuid == STREAM:
                payload = bytes([payload[0], payload[1]]) + struct.pack("<H", seq2 & 0xFFFF) + payload[4:]
                seq2 += 1
            if any(s <= t_queue < s + d for s, d in self.outages):
                continue
            arrival = self.host_time(t_queue + self.latency_s + self.rng.expovariate(1.0 / self.jitter_s))
            arrival = max(arrival, last_arrival)
            last_arrival = arrival
            out.append((arrival, uuid, payload))
            self.delivery_log.append((arrival,) + tag)
        return out

    # firmware TX rings in take_next() priority order (ble_link.h pb_txq_t) and their slots (pb_config.h)
    _TX_RING = {"DATA": 0, "EMG": 1, "ACC": 3, "TIME": 4, "EVENT": 4, "STATUS": 5}
    _TX_SLOTS = {0: 16, 1: 16, 3: 12, 4: 16, 5: 2}

    def _deliver_by_connection_events(self, q: list) -> list:
        """Connection-event delivery (see the class docstring). `q` is sorted by queue time."""
        ci = float(self.conn_interval_s)
        rings: dict = {r: deque() for r in sorted(self._TX_SLOTS)}
        out, self.delivery_log = [], []
        last_arrival = -1e18
        seq = skip = 0
        i = 0
        k = int(math.ceil(q[0][0] / ci)) if q else 0

        def in_outage(t: float) -> bool:
            return any(s <= t < s + d for s, d in self.outages)

        while i < len(q) or any(rings.values()):
            t_ev = k * ci
            k += 1
            while i < len(q) and q[i][0] <= t_ev:
                t_queue, _, uuid, payload, tag = q[i]
                i += 1
                ring = self._TX_RING[tag[0]]
                if len(rings[ring]) >= self._TX_SLOTS[ring]:
                    old_uuid = rings[ring].popleft()[0]  # ble_tx_push: drop the oldest of this ring
                    skip += old_uuid == STREAM             # a dropped STREAM frame leaves a seq gap
                rings[ring].append((uuid, payload, tag))
            if in_outage(t_ev):
                continue                               # link stall: no connection events
            burst = []
            for r in rings:
                while rings[r] and len(burst) < self.event_capacity:
                    uuid, payload, tag = rings[r].popleft()
                    if isinstance(payload, AccFrame):
                        payload = payload.encode()
                    if uuid == STREAM:
                        seq += skip
                        skip = 0
                        payload = payload[:2] + struct.pack("<H", seq & 0xFFFF) + payload[4:]
                        seq += 1
                    burst.append((uuid, payload, tag))
            if not burst:
                continue
            if self.stream_first_p and self.rng.random() < self.stream_first_p:
                burst = [n for n in burst if n[0] == STREAM] + [n for n in burst if n[0] != STREAM]
            base = self.host_time(t_ev + self.latency_s + self.rng.expovariate(1.0 / self.jitter_s))
            base = max(base, last_arrival)
            for j, (uuid, payload, tag) in enumerate(burst):
                arrival = base + j * 2e-5                # one burst, dispatched back to back
                out.append((arrival, uuid, payload))
                self.delivery_log.append((arrival,) + tag)
            last_arrival = out[-1][0]
        return out

    def anchors_before_their_block(self) -> list:
        """TIME anchors (emg_index) that reached the host before the DATA block they anchor (last delivery)."""
        data_pos = {idx: n for n, (_, kind, idx) in enumerate(self.delivery_log) if kind == "DATA"}
        return [idx for n, (_, kind, idx) in enumerate(self.delivery_log)
                if kind == "TIME" and data_pos.get(idx, -1) > n]

    def tap_positions(self) -> list:
        """True EMG-axis positions of the taps."""
        return [t * self.emg_rate for t in self.taps_s]


def iter_decode(notifications: Iterable[tuple], decoder: BandDecoder):
    """Feed (host_t, uuid, payload) tuples and return (emg_samples, acc_samples) after finish()."""
    emg, acc = [], []
    for host_t, uuid, payload in notifications:
        decoder.feed(uuid, payload, host_t)
        e, a = decoder.pop()
        emg += e
        acc += a
    e, a = decoder.finish()
    return emg + e, acc + a
