#!/usr/bin/env python3
"""
band_cli.py - command-line tool for the Predict EMG armband (Band Protocol v2; legacy firmware works too).

  python tools/band/band_cli.py scan [--seconds 8]
  python tools/band/band_cli.py info [--address 98:A3:16:86:EE:92]
  python tools/band/band_cli.py stream --seconds 30 --imu-profile D --csv out/run1
        -> out/run1_emg.csv, out/run1_imu.csv (+ out/run1_meta.json, out/run1_raw.csv unless --no-raw),
           drop/gap/overrun stats on stdout
  python tools/band/band_cli.py cmd "IMU PROFILE D" "STATUS"
  python tools/band/band_cli.py decode --raw out/run1_raw.csv --csv out/run1b      (offline re-decode)
  python tools/band/band_cli.py stream --synthetic --seconds 10 --csv out/sim     (no hardware needed)

CSV timeline (both files share it):
  emg_index / emg_pos : position on the EMG acquisition-index axis (v2 index; the unrolled legacy counter mapped
                        through TIME anchors; on legacy-only firmware simply the unrolled u8 counter)
  t_s                 : seconds since START on the band clock = index x the TIME frames' EMG period
  host_s              : host arrival time of the carrying notification (seconds since the first notification)

Nothing here pairs/bonds, changes OS settings or flashes anything. The only writes to the band are the ASCII
commands of the spec: CMD verbs (v2) or START/STOP/WHORU/STATUS on CONTROL (legacy).
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import os
import platform
import sys
import time
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bandv2 as b  # noqa: E402

NAME_PREFIX = "NPG"


class BandError(RuntimeError):
    pass


# ------------------------------------------------------------------------------------------------
# BLE link
# ------------------------------------------------------------------------------------------------
def _client_kwargs() -> dict:
    # Windows caches GATT tables; always discover uncached (08 section 7 row 11).
    return {"winrt": {"use_cached_services": False}} if platform.system() == "Windows" else {}


async def find_device(address: Optional[str], timeout: float = 10.0):
    from bleak import BleakScanner
    if address:
        return await BleakScanner.find_device_by_address(address, timeout=timeout)
    return await BleakScanner.find_device_by_filter(
        lambda d, ad: (ad.local_name or d.name or "").upper().startswith(NAME_PREFIX) or
        b.SERVICE in [u.lower() for u in (ad.service_uuids or [])], timeout=timeout)


class WinLink:
    """Windows 11: read / request connection parameters through WinRT (optional; mirrors band_v2_probe.py)."""

    def __init__(self, address: str):
        self.address, self.dev, self.req = address, None, None

    async def open(self) -> bool:
        if platform.system() != "Windows":
            return False
        try:
            from winrt.windows.devices.bluetooth import BluetoothLEDevice
            self.dev = await BluetoothLEDevice.from_bluetooth_address_async(int(self.address.replace(":", ""), 16))
            return self.dev is not None
        except Exception as e:  # noqa: BLE001
            print(f"[winrt] unavailable: {e}")
            return False

    def snapshot(self) -> Optional[dict]:
        if not self.dev:
            return None
        try:
            p = self.dev.get_connection_parameters()
            return dict(interval_ms=p.connection_interval * 1.25, latency=p.connection_latency,
                        timeout_ms=p.link_timeout * 10)
        except Exception as e:  # noqa: BLE001
            return dict(error=str(e))

    def request(self, which: str) -> Optional[str]:
        if not self.dev:
            return None
        from winrt.windows.devices.bluetooth import BluetoothLEPreferredConnectionParameters as P
        preset = {"throughput": P.throughput_optimized, "balanced": P.balanced, "power": P.power_optimized}[which]
        self.req = self.dev.request_preferred_connection_parameters(preset)  # keep alive: closing cancels it
        return str(self.req.status)

    def close(self):
        for o in (self.req, self.dev):
            try:
                if o:
                    o.close()
            except Exception:  # noqa: BLE001
                pass


class Recorder:
    """Collects (perf_counter, uuid, bytes) from notification callbacks (kept cheap on purpose)."""

    def __init__(self):
        self.rows: list = []

    def add(self, uuid: str, data) -> None:
        self.rows.append((time.perf_counter(), uuid, bytes(data)))

    def callback(self, uuid: str):
        return lambda _sender, data: self.add(uuid, data)


class BandLink:
    """One BLE connection to the band: discovery, INFO, CMD request/response, legacy CONTROL read-back."""

    def __init__(self, address: Optional[str] = None, scan_timeout: float = 10.0, recorder: Optional[Recorder] = None,
                 legacy_only: bool = False):
        self.address_req, self.scan_timeout, self.recorder = address, scan_timeout, recorder
        self.legacy_only = legacy_only
        self.client = None
        self.chars: dict = {}
        self.v2 = False
        self.address = self.name = None
        self._cmd_q: Optional[asyncio.Queue] = None
        self._cmd_on = False
        self._tag = 0

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *exc):
        await self.disconnect()

    async def connect(self):
        from bleak import BleakClient
        dev = await find_device(self.address_req, self.scan_timeout)
        if dev is None:
            raise BandError("no NPG band found (advertising? already connected to a phone or the desktop app?)")
        self.address, self.name = dev.address, dev.name
        self.client = BleakClient(dev, timeout=30.0, **_client_kwargs())
        t = time.perf_counter()
        await self.client.connect()
        self.connect_s = time.perf_counter() - t
        svc = self.client.services.get_service(b.SERVICE)
        if svc is None:
            await self.client.disconnect()
            raise BandError("connected, but the band service 4fafc201-... is missing")
        self.service = svc
        self.chars = {c.uuid.lower(): c for c in svc.characteristics}
        missing = [b.UUID_NAMES[u] for u in (b.DATA, b.CONTROL, b.BATTERY) if u not in self.chars]
        if missing:
            raise BandError(f"legacy characteristics missing: {missing}")
        self.v2 = (b.STREAM in self.chars and b.CMD in self.chars) and not self.legacy_only
        self._cmd_q = asyncio.Queue()

    async def disconnect(self):
        if self.client is not None:
            try:
                await self.client.disconnect()
            except Exception:  # noqa: BLE001
                pass

    @property
    def mtu(self) -> int:
        try:
            return int(self.client.mtu_size)
        except Exception:  # noqa: BLE001
            return 0

    def describe(self) -> str:
        lines = [f"Device {self.address} name={self.name!r} connected in {self.connect_s:.2f} s, ATT MTU {self.mtu}",
                 "Characteristics in the band service:"]
        for c in self.service.characteristics:
            lines.append(f"  handle=0x{c.handle:04X} {b.UUID_NAMES.get(c.uuid.lower(), c.uuid):8s} "
                         f"props={','.join(c.properties)}")
        lines.append("Protocol: " + ("v2 (STREAM + CMD present)" if self.v2 else
                                     "legacy only (DATA/CONTROL/BATTERY)" + (" [forced]" if self.legacy_only else "")))
        return "\n".join(lines)

    async def read_info(self) -> Optional[b.Info]:
        if b.INFO not in self.chars or self.legacy_only:
            return None
        try:
            return b.Info.decode(bytes(await self.client.read_gatt_char(b.INFO)))
        except Exception as e:  # noqa: BLE001
            print(f"INFO read/decode failed: {e}")
            return None

    async def subscribe(self, uuid: str, callback=None) -> bool:
        cb = callback or (self.recorder.callback(uuid) if self.recorder else (lambda _s, _d: None))
        try:
            await self.client.start_notify(uuid, cb)
            return True
        except Exception as e:  # noqa: BLE001
            print(f"  notify on {b.UUID_NAMES.get(uuid, uuid)} not enabled: {e}")
            return False

    def _on_cmd(self, _sender, data):
        data = bytes(data)
        if self.recorder:
            self.recorder.add(b.CMD, data)
        self._cmd_q.put_nowait(data)

    async def enable_cmd(self):
        if not self._cmd_on:
            await self.client.start_notify(b.CMD, self._on_cmd)
            self._cmd_on = True

    async def command(self, text: str, timeout: float = 1.5) -> Optional[b.Reply]:
        """Send one v2 command (tagged) and wait for its reply; one command in flight at a time."""
        if not self.v2:
            raise BandError("CMD is not available on this firmware (legacy)")
        await self.enable_cmd()
        while not self._cmd_q.empty():
            self._cmd_q.get_nowait()
        text = text.strip()
        if text.startswith("#"):
            tag, body = int(text.split()[0][1:]), text.split(None, 1)[1] if " " in text else ""
        else:
            self._tag = self._tag % 9999 + 1
            tag, body = self._tag, text
            text = f"#{tag} {text}"
        verb = (body.split() or [""])[0].upper()
        await self.client.write_gatt_char(b.CMD, b.check_command(text), response=True)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            try:
                data = await asyncio.wait_for(self._cmd_q.get(), remaining)
            except asyncio.TimeoutError:
                return None
            rep = b.parse_reply(data)
            if rep is not None and (rep.tag == tag or (rep.tag is None and rep.verb == verb)):
                return rep

    async def control(self, text: str, delay: float = 0.2) -> Optional[str]:
        """Legacy CONTROL command. It has no CCCD, so the reply is fetched by READ (08 section 4.8)."""
        await self.client.write_gatt_char(b.CONTROL, text.strip().upper().encode("ascii"), response=True)
        await asyncio.sleep(delay)
        try:
            return bytes(await self.client.read_gatt_char(b.CONTROL)).decode("ascii", "replace").strip("\x00 \r\n")
        except Exception:  # noqa: BLE001
            return None

    async def read_battery(self) -> Optional[int]:
        try:
            v = bytes(await self.client.read_gatt_char(b.BATTERY))
            return v[0] if v else None
        except Exception:  # noqa: BLE001
            return None


def _show(rep: Optional[b.Reply], text: str) -> Optional[b.Reply]:
    print(f"CMD {text!r} -> {rep.raw if rep else 'no reply (timeout)'}")
    return rep


# ------------------------------------------------------------------------------------------------
# Decode + CSV
# ------------------------------------------------------------------------------------------------
def decode_rows(rows, emg_rate: float, emg_source: str, expect_time: bool):
    # Offline: the whole recording is known, so legacy blocks wait for their TIME anchor (or the end) instead of
    # being released on a guessed offset after 2.5 s (holdback) that a later anchor could still correct.
    dec = b.BandDecoder(emg_rate=emg_rate, emg_source=emg_source, expect_time=expect_time, holdback_s=math.inf)
    emg, acc = b.iter_decode(rows, dec)
    return dec, emg, acc


def index_collisions(emg) -> int:
    """EMG samples that share an index with an earlier one (0 unless the timeline mapping is wrong)."""
    return len(emg) - len({s.x for s in emg})


def write_csvs(prefix: str, dec: b.BandDecoder, emg, acc, t_ref: float, meta: Optional[dict] = None):
    d = os.path.dirname(os.path.abspath(prefix))
    os.makedirs(d, exist_ok=True)
    emg_path, imu_path, meta_path = f"{prefix}_emg.csv", f"{prefix}_imu.csv", f"{prefix}_meta.json"
    nch = max((len(s.codes) for s in emg), default=dec.stats.emg_nch or 3)
    n_emg = 0
    # Every decoded sample is written once. Two samples on one index would mean a mapping error: both rows
    # are kept (never silently dropped, the first-light bug L-20260925-23) and counted in the meta.
    with open(emg_path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["emg_index", "t_s"] + [f"ch{i}" for i in range(nch)] + ["host_s"])
        for s in sorted(emg, key=lambda s: (s.x, s.host_t)):
            w.writerow([s.x, f"{dec.seconds(s.x):.6f}", *s.codes, f"{s.host_t - t_ref:.6f}"])
            n_emg += 1
    with open(imu_path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["emg_pos", "t_s", "imu_index", "ax_raw", "ay_raw", "az_raw", "ax_mg", "ay_mg", "az_mg", "fs_g",
                    "flags", "host_s"])
        for a in acc:
            w.writerow([f"{a.x:.5f}", f"{dec.seconds(a.x):.6f}", a.imu_index, *a.raw, *(f"{v:.2f}" for v in a.mg),
                        a.fs_g, a.flags, f"{a.host_t - t_ref:.6f}"])
    m = dict(meta or {})
    st = dec.stats
    m.update(emg_csv=os.path.basename(emg_path), imu_csv=os.path.basename(imu_path), emg_rows=n_emg,
             imu_rows=len(acc), emg_index_collisions=index_collisions(emg), emg_rate_nominal=dec.emg_rate,
             emg_source=dec.emg_source, legacy_mapping=st.legacy_mapping, legacy_offset=st.legacy_offset,
             time_anchors=len(dec.anchors), emg_period_us_fit=dec.anchors.period_us,
             emg_period_ppm_vs_nominal=dec.anchors.ppm_vs_nominal,
             timeline="emg_index/emg_pos = EMG acquisition index; t_s = index x TIME EMG period (s since START); "
                      "host_s = notification arrival (s since first notification)")
    if dec.emg_source == "legacy":
        m.update(legacy_received_samples=st.legacy_samples, legacy_missing=st.legacy_missing,
                 legacy_anchors_matched=st.legacy_anchors_matched,
                 legacy_anchors_unmatched=st.legacy_anchors_unmatched,
                 legacy_unconfirmed_samples=st.legacy_unconfirmed,
                 legacy_segments=[dict(s, host_first=round(s["host_first"] - t_ref, 6),
                                       host_last=round(s["host_last"] - t_ref, 6)) for s in dec.legacy_segments()],
                 legacy_segments_note="runs of DATA blocks between arrival pauses; state time = offset fixed by a "
                                      "TIME anchor, guess = block phase + arrival clock (+-1280 possible after a "
                                      "stall > ~2 s), counter = no anchor (unrolled u8 counter)")
    with open(meta_path, "w", encoding="utf-8") as fh:
        json.dump(m, fh, indent=2, default=str)
    return emg_path, imu_path, meta_path, n_emg


def write_raw(path: str, rows, t_ref: float):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["t_s", "char", "len", "hex"])
        for t, u, data in rows:
            w.writerow([f"{t - t_ref:.6f}", b.UUID_NAMES.get(u, u), len(data), data.hex()])


def read_raw(path: str):
    inv = {v: k for k, v in b.UUID_NAMES.items()}
    rows = []
    with open(path, newline="") as fh:
        for r in csv.DictReader(fh):
            rows.append((float(r["t_s"]), inv.get(r["char"], r["char"]), bytes.fromhex(r["hex"])))
    return rows


def finish_stream(args, rows, emg_rate: float, emg_source: str, expect_time: bool, duration: float,
                  meta: dict) -> int:
    rows = [r for r in rows if r[1] in (b.DATA, b.STREAM, b.BATTERY)]
    if not rows:
        print("No notifications recorded.")
        return 1
    t_ref = rows[0][0]
    dec, emg, acc = decode_rows(rows, emg_rate, emg_source, expect_time)
    print()
    print(b.summarize(dec, duration, emg, acc))
    if getattr(args, "raw", None):
        write_raw(args.raw, rows, t_ref)
        print(f"raw notification log -> {args.raw}")
    if args.csv:
        emg_path, imu_path, meta_path, n_emg = write_csvs(args.csv, dec, emg, acc, t_ref, meta)
        print(f"CSV -> {emg_path} ({n_emg} rows), {imu_path} ({len(acc)} rows"
              + (", legacy firmware: no IMU" if not acc and not expect_time else "") + f"), {meta_path}")
    st = dec.stats
    collisions = index_collisions(emg)
    if collisions:
        print(f"WARNING: {collisions} EMG samples share an index with another sample (timeline mapping error); "
              "all rows were written - see the meta legacy_segments")
    bad = st.legacy_bad_len + st.stream_decode_errors + st.legacy_offset_mismatch + collisions
    return 1 if bad else 0


def default_raw_path(args) -> None:
    """`stream --csv P` also keeps the raw notification log P_raw.csv (unless --no-raw), so any recording can be
    re-decoded later (`decode --raw`); first light could not be, because no raw log was kept."""
    if args.csv and not args.raw and not getattr(args, "no_raw", False):
        args.raw = f"{args.csv}_raw.csv"


# ------------------------------------------------------------------------------------------------
# Subcommands
# ------------------------------------------------------------------------------------------------
async def cmd_scan(args) -> int:
    from bleak import BleakScanner
    found = await BleakScanner.discover(timeout=args.seconds, return_adv=True)
    n = 0
    for addr, (dev, adv) in sorted(found.items(), key=lambda kv: -(kv[1][1].rssi or -999)):
        name = adv.local_name or dev.name or ""
        uu = [u.lower() for u in (adv.service_uuids or [])]
        if name.upper().startswith(NAME_PREFIX) or b.SERVICE in uu or args.all:
            n += 1
            print(f"{addr}  {name:24s} rssi={adv.rssi:4d}  band_service={'yes' if b.SERVICE in uu else 'no'}")
    if not n:
        print("No NPG band advertising (switch on; disconnect it from phones / the desktop app).")
    return 0 if n else 2


async def cmd_info(args) -> int:
    async with BandLink(args.address, legacy_only=args.old_app) as link:
        print(link.describe())
        print(f"BATTERY: {await link.read_battery()} %")
        print(f"CONTROL WHORU -> {await link.control('WHORU')!r}   STATUS -> {await link.control('STATUS')!r}"
              "   (expect 'NPG-LITE', 'STOPPED')")
        if link.v2:
            info = await link.read_info()
            if info:
                print("INFO:")
                print(b.format_info(info))
            else:
                print("INFO: not readable")
            for c in ("INFO", "VERSION", "STATUS", "HELP"):
                _show(await link.command(c), c)
        else:
            print("Legacy firmware (protocol 1): no INFO/CMD/STREAM, so no IMU (the apps hide the IMU UI).")
    return 0


async def cmd_cmd(args) -> int:
    async with BandLink(args.address, legacy_only=args.control) as link:
        for text in args.commands:
            if link.v2:
                _show(await link.command(text, timeout=args.timeout), text)
            else:
                if text.strip().upper() not in ("START", "STOP", "WHORU", "STATUS"):
                    print(f"CONTROL only accepts START/STOP/WHORU/STATUS; sending {text!r} anyway")
                print(f"CONTROL {text!r} -> read-back {await link.control(text)!r}")
    return 0


async def cmd_stream(args) -> int:
    if args.synthetic:
        return stream_synthetic(args)
    default_raw_path(args)
    rec = Recorder()
    meta = dict(tool="band_cli.py stream", started=time.strftime("%Y-%m-%dT%H:%M:%S"), args=vars(args))
    async with BandLink(args.address, recorder=rec, legacy_only=args.old_app) as link:
        print(link.describe())
        meta.update(address=link.address, name=link.name, att_mtu=link.mtu, protocol="v2" if link.v2 else "legacy")
        info = await link.read_info() if link.v2 else None
        emg_rate = float(info.emg_rate) if info and info.emg_rate else b.EMG_RATE_DEFAULT
        if info:
            print("INFO:")
            print(b.format_info(info))
            meta["info"] = info.to_dict()
        use_v2_emg = bool(args.emg_v2 and link.v2)
        if args.emg_v2 and not link.v2:
            print("--emg-v2 ignored: legacy firmware")
        winlink = WinLink(link.address)
        # 08 section 10: enable CCCDs one at a time, CMD -> STREAM -> BATTERY -> DATA
        if link.v2:
            await link.enable_cmd()
            await link.subscribe(b.STREAM)
        await link.subscribe(b.BATTERY)
        if not use_v2_emg:
            await link.subscribe(b.DATA)
        try:
            if link.v2:
                if args.conn:
                    _show(await link.command(f"CONN {args.conn.upper()}"), f"CONN {args.conn.upper()}")
                if args.imu:
                    text = f"IMU ON {args.imu}"
                elif args.imu_profile and args.imu_profile.upper() not in ("OFF", "NONE"):
                    p = args.imu_profile.upper()
                    if p not in b.PROFILES:
                        raise BandError(f"unknown IMU profile {p} (S, D, I, M)")
                    if b.PROFILES[p].experimental:
                        print("Profile M is experimental (MMG); consider --conn FAST / --request throughput")
                    text = f"IMU PROFILE {p}"
                else:
                    text = None
                if text:
                    rep = _show(await link.command(text), text)
                    if rep is None or not rep.ok:
                        print("  IMU not enabled; streaming EMG only")
                if use_v2_emg:
                    _show(await link.command("EMG V2 ON"), "EMG V2 ON")
                _show(await link.command("STOP"), "STOP")
            else:
                if args.imu or (args.imu_profile and args.imu_profile.upper() not in ("OFF", "NONE")):
                    print("Legacy firmware: IMU not available, streaming EMG only")
                await link.control("STOP")
            if args.request and await winlink.open():
                await asyncio.sleep(1.0)
                print(f"Windows connection-parameter request '{args.request}': {winlink.request(args.request)}")
            await asyncio.sleep(0.1)
            t_start = time.perf_counter()
            if link.v2:
                _show(await link.command("START"), "START")
            else:
                print(f"CONTROL START -> {await link.control('START')!r}")
            print(f"Streaming for {args.seconds:g} s ...")
            t_end = t_start + args.seconds
            last = t_start
            while time.perf_counter() < t_end:
                await asyncio.sleep(min(0.5, max(0.0, t_end - time.perf_counter())))
                if time.perf_counter() - last >= 5.0:
                    last = time.perf_counter()
                    n = {k: sum(1 for r in rec.rows if r[1] == k) for k in (b.DATA, b.STREAM)}
                    print(f"  t={last - t_start:5.1f} s  DATA={n[b.DATA]} STREAM={n[b.STREAM]}"
                          + (f"  link={winlink.snapshot()}" if winlink.dev else ""))
            duration = time.perf_counter() - t_start
            if link.v2:
                _show(await link.command("STOP"), "STOP")
                _show(await link.command("STATUS"), "STATUS")
            else:
                print(f"CONTROL STOP -> {await link.control('STOP')!r}")
        finally:
            winlink.close()
    return finish_stream(args, rec.rows, emg_rate, "v2" if use_v2_emg else "legacy", link.v2, duration, meta)


def stream_synthetic(args) -> int:
    default_raw_path(args)
    p = (args.imu_profile or "D").upper()
    v2 = not args.old_app
    band = b.SyntheticBand(v2=v2, profile=p if p in b.PROFILES else "D",
                           imu=p not in ("OFF", "NONE"), emg_v2=bool(args.emg_v2 and v2), taps_s=(1.0,))
    rows = band.notifications(args.seconds)
    print(f"Synthetic band: {len(rows)} notifications for {args.seconds:g} s (protocol {'v2' if v2 else 'legacy'})")
    meta = dict(tool="band_cli.py stream --synthetic", args=vars(args), protocol="v2" if v2 else "legacy",
                synthetic=True)
    return finish_stream(args, rows, band.emg_rate, "v2" if band.emg_v2 else "legacy", v2, args.seconds, meta)


def cmd_decode(args) -> int:
    source = args.raw
    rows = read_raw(source)
    args.raw = None                       # do not write the raw log back out
    has_stream = any(u == b.STREAM for _, u, _ in rows)
    has_emg_v2 = any(u == b.STREAM and p[:1] == bytes([b.FT_EMG]) for _, u, p in rows)
    dur = rows[-1][0] - rows[0][0] if rows else 0.0
    return finish_stream(args, rows, args.emg_rate, "v2" if has_emg_v2 else "legacy", has_stream, dur,
                         dict(tool="band_cli.py decode", source=source))


# ------------------------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="sub", required=True)

    s = sub.add_parser("scan", help="list advertising bands")
    s.add_argument("--seconds", type=float, default=8.0)
    s.add_argument("--all", action="store_true", help="list every BLE device")

    for name, hlp in (("info", "connect, print GATT table, INFO, battery, identity"),
                      ("cmd", "send raw command(s): CMD on v2 firmware, CONTROL on legacy")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("--address")
        if name == "info":
            p.add_argument("--old-app", action="store_true", help="ignore v2 characteristics (legacy view)")
        else:
            p.add_argument("commands", nargs="+", help='e.g. "IMU PROFILE D" "STATUS"')
            p.add_argument("--control", action="store_true", help="force the legacy CONTROL characteristic")
            p.add_argument("--timeout", type=float, default=1.5)

    p = sub.add_parser("stream", help="record EMG (+ IMU on v2) to CSV and print drop/gap/overrun stats")
    p.add_argument("--address")
    p.add_argument("--seconds", type=float, default=15.0)
    p.add_argument("--imu-profile", default="D", help="S, D (default), I, M, or OFF")
    p.add_argument("--imu", help='explicit "IMU ON" arguments instead of a profile, e.g. "200 8 NORMAL 10"')
    p.add_argument("--emg-v2", action="store_true", help="v2: EMG as typed frames on STREAM (EMG V2 ON)")
    p.add_argument("--csv", help="output prefix -> <prefix>_emg.csv, <prefix>_imu.csv, <prefix>_meta.json")
    p.add_argument("--raw", help="raw notification log (CSV) for offline re-decoding (default with --csv: "
                                 "<prefix>_raw.csv)")
    p.add_argument("--no-raw", action="store_true", help="do not write the raw notification log")
    p.add_argument("--conn", choices=["FAST", "BAL", "SLOW", "fast", "bal", "slow"],
                   help="v2: ask the band for a connection interval (CONN verb)")
    p.add_argument("--request", choices=["throughput", "balanced", "power"],
                   help="Windows 11: request connection parameters from the host side (WinRT)")
    p.add_argument("--old-app", action="store_true", help="behave like today's apps (legacy path only)")
    p.add_argument("--synthetic", action="store_true", help="no hardware: use the synthetic band")

    p = sub.add_parser("decode", help="re-decode a raw notification log written with stream --raw")
    p.add_argument("--raw", required=True)
    p.add_argument("--csv")
    p.add_argument("--emg-rate", type=float, default=b.EMG_RATE_DEFAULT)
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.sub == "scan":
            return asyncio.run(cmd_scan(args))
        if args.sub == "info":
            return asyncio.run(cmd_info(args))
        if args.sub == "cmd":
            return asyncio.run(cmd_cmd(args))
        if args.sub == "stream":
            return asyncio.run(cmd_stream(args)) if not args.synthetic else stream_synthetic(args)
        if args.sub == "decode":
            return cmd_decode(args)
    except BandError as e:
        print(f"ERROR: {e}")
        return 2
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
