#!/usr/bin/env python3
"""Convert PC RPG Maker MV saves (.rpgsave) for The Coffin of Andy and Leyley into PSP port (.sav) format."""

import argparse
import json
import os
import pathlib
import re
import struct
import subprocess
import sys
import zlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from tcoaal.game import Game


class VbinVal:
    __slots__ = ("kind", "val")

    def __init__(self, kind, val=None):
        self.kind = kind
        self.val = val


def v_null():
    return VbinVal("null")


def v_bool(b):
    return VbinVal("bool", bool(b))


def v_int(i):
    return VbinVal("int", int(i))


def v_real(d):
    return VbinVal("num", float(d))


def v_str(s):
    return VbinVal("str", str(s) if s is not None else "")


def v_bytes(b):
    return VbinVal("bytes", bytes(b))


def v_arr(items):
    return VbinVal("arr", list(items))


def v_obj(pairs):
    return VbinVal("obj", list(pairs))


def encode_varint(n):
    out = bytearray()
    while n >= 0x80:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def encode_vbin(root):
    strings = []
    str_idx = {}
    body = bytearray()

    def intern(s):
        idx = str_idx.get(s)
        if idx is None:
            idx = len(strings)
            strings.append(s)
            str_idx[s] = idx
        return idx

    def emit(node):
        k = node.kind
        if k == "null":
            body.append(0)
        elif k == "bool":
            body.append(2 if node.val else 1)
        elif k == "int":
            body.append(3)
            iv = int(node.val)
            if iv < -2147483648:
                iv = -2147483648
            elif iv > 2147483647:
                iv = 2147483647
            u = iv & 0xFFFFFFFF
            z = ((u << 1) & 0xFFFFFFFF) ^ (0xFFFFFFFF if iv < 0 else 0)
            body.extend(encode_varint(z))
        elif k == "num":
            body.append(4)
            body.extend(struct.pack("<d", float(node.val)))
        elif k == "str":
            body.append(5)
            body.extend(encode_varint(intern(node.val)))
        elif k == "bytes":
            body.append(8)
            b = node.val
            body.extend(encode_varint(len(b)))
            body.extend(b)
        elif k == "arr":
            body.append(6)
            body.extend(encode_varint(len(node.val)))
            for item in node.val:
                emit(item)
        elif k == "obj":
            body.append(7)
            body.extend(encode_varint(len(node.val)))
            for key, val in node.val:
                body.extend(encode_varint(intern(key)))
                emit(val)
        else:
            raise ValueError(f"Unknown VbinVal kind: {k}")

    emit(root)
    table = bytearray()
    table.extend(encode_varint(len(strings)))
    for s in strings:
        sb = s.encode("utf-8")
        table.extend(encode_varint(len(sb)))
        table.extend(sb)
        table.append(0)
    return b"VBIN\x01\x00\x00\x00" + struct.pack("<I", len(table)) + bytes(table) + bytes(body)


def pack_tsav(raw):
    comp = zlib.compress(raw, 3)
    checksum = zlib.adler32(raw) & 0xFFFFFFFF
    return b"TSAV" + struct.pack("<II", len(raw), checksum) + comp


def unpack_tsav(blob):
    if len(blob) < 12 or blob[:4] != b"TSAV":
        raise ValueError("Not a TSAV file")
    raw_len, checksum = struct.unpack("<II", blob[4:12])
    raw = zlib.decompress(blob[12:])
    if len(raw) != raw_len or (zlib.adler32(raw) & 0xFFFFFFFF) != checksum:
        raise ValueError("TSAV size or checksum mismatch")
    return raw


def decode_varint(buf, pos):
    val = 0
    shift = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    raise ValueError("Truncated varint in VBIN")


def decode_vbin(data):
    if len(data) < 12 or data[:4] != b"VBIN":
        raise ValueError("Not a VBIN stream")
    table_len = struct.unpack_from("<I", data, 8)[0]
    pos = 12
    count, pos = decode_varint(data, pos)
    strings = []
    for _ in range(count):
        slen, pos = decode_varint(data, pos)
        s = data[pos : pos + slen].decode("utf-8", errors="replace")
        pos += slen + 1
        strings.append(s)
    if pos != 12 + table_len:
        raise ValueError("Corrupt VBIN string table")

    def parse(p):
        tag = data[p]
        p += 1
        if tag == 0:
            return None, p
        if tag == 1:
            return False, p
        if tag == 2:
            return True, p
        if tag == 3:
            z, p = decode_varint(data, p)
            val = (z >> 1) ^ -(z & 1)
            return val, p
        if tag == 4:
            val = struct.unpack_from("<d", data, p)[0]
            return val, p + 8
        if tag == 5:
            idx, p = decode_varint(data, p)
            return strings[idx], p
        if tag == 8:
            blen, p = decode_varint(data, p)
            return bytes(data[p : p + blen]), p + blen
        if tag == 6:
            cnt, p = decode_varint(data, p)
            arr = []
            for _ in range(cnt):
                item, p = parse(p)
                arr.append(item)
            return arr, p
        if tag == 7:
            cnt, p = decode_varint(data, p)
            obj = {}
            for _ in range(cnt):
                kidx, p = decode_varint(data, p)
                val, p = parse(p)
                obj[strings[kidx]] = val
            return obj, p
        raise ValueError(f"Unknown VBIN tag {tag}")

    root, _ = parse(pos)
    return root


NODE_DECODER_JS = r"""
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const [, lzPath, saveDir] = process.argv;
const ctx = {};
vm.runInNewContext(fs.readFileSync(lzPath, "utf8"), ctx);

function resolveJsonEx(raw) {
    const json = JSON.parse(raw);
    const circular = [];
    function link(val) {
        if (!val || typeof val !== "object") return val;
        if (Array.isArray(val)) {
            for (let i = 0; i < val.length; i++) val[i] = link(val[i]);
            return val;
        }
        if (val["@r"] !== undefined) return val;
        if (val["@c"] !== undefined) circular[val["@c"]] = val;
        if (val["@a"]) {
            const arr = val["@a"];
            circular[val["@c"]] = arr;
            for (let i = 0; i < arr.length; i++) arr[i] = link(arr[i]);
            return arr;
        }
        for (const k of Object.keys(val)) {
            if (k === "@c" || k === "@") continue;
            val[k] = link(val[k]);
        }
        return val;
    }
    function deref(val, seen = new Set()) {
        if (!val || typeof val !== "object") return val;
        if (val["@r"] !== undefined) return circular[val["@r"]];
        if (seen.has(val)) return val;
        seen.add(val);
        if (Array.isArray(val)) {
            for (let i = 0; i < val.length; i++) val[i] = deref(val[i], seen);
            return val;
        }
        for (const k of Object.keys(val)) {
            if (k === "@c" || k === "@") continue;
            val[k] = deref(val[k], seen);
        }
        return val;
    }
    return deref(link(json));
}

const out = {};
for (const fn of fs.readdirSync(saveDir)) {
    if (!fn.endsWith(".rpgsave")) continue;
    const raw = fs.readFileSync(path.join(saveDir, fn), "utf8");
    const dec = ctx.LZString.decompressFromBase64(raw);
    if (!dec) continue;
    out[fn] = resolveJsonEx(dec);
}
process.stdout.write(JSON.stringify(out));
"""


def decode_pc_saves(game_root, save_dir):
    lz_path = pathlib.Path(game_root) / "js/libs/lz-string.js"
    raw = subprocess.check_output(["node", "-e", NODE_DECODER_JS, str(lz_path), str(save_dir)], text=True)
    return json.loads(raw)


def clean_dict(d):
    if not isinstance(d, dict):
        return {}
    return {k: v for k, v in d.items() if k not in ("@c", "@")}


def convert_track(t):
    if not isinstance(t, dict):
        t = {}
    return v_obj([
        ("name", v_str(t.get("name") or "")),
        ("vol", v_int(t.get("volume", 90) if t.get("volume") is not None else 90)),
        ("pitch", v_int(t.get("pitch", 100) if t.get("pitch") is not None else 100)),
        ("pan", v_int(t.get("pan", 0) if t.get("pan") is not None else 0)),
        ("pos", v_real(t.get("pos", 0) or 0)),
    ])


def list_matches(cmd_list, ref_list):
    if not isinstance(cmd_list, list) or not isinstance(ref_list, list):
        return False
    if len(cmd_list) != len(ref_list):
        return False
    for a, b in zip(cmd_list, ref_list):
        if (a or {}).get("code") != (b or {}).get("code"):
            return False
        if (a or {}).get("indent") != (b or {}).get("indent"):
            return False
    return True


def make_list_ref(kind=0, mid=0, eid=0, page=0, common=0):
    return v_arr([v_int(kind), v_int(mid), v_int(eid), v_int(page), v_int(common)])


class GameDataLookup:
    def __init__(self, game):
        self.game = game
        self.maps = {}
        self.common_events = game.json("data/CommonEvents.json")
        self.system = game.json("data/System.json")

    def get_map(self, mid):
        if mid <= 0:
            return None
        if mid not in self.maps:
            path = f"data/Map{mid:03d}.json"
            self.maps[mid] = self.game.json(path) if self.game.exists(path) else None
        return self.maps[mid]

    def map_layers(self, mid):
        m = self.get_map(mid)
        if not m:
            return "", ""
        note = m.get("note") or ""
        def tag(name):
            mt = re.search(rf"<{name}:([^>]*)>", note)
            return mt.group(1) if mt else ""
        return tag("ground"), tag("par")

    def resolve_list_ref(self, interp_dict):
        if not isinstance(interp_dict, dict):
            return 0, 0, 0, 0, 0
        lst = interp_dict.get("_list")
        if not isinstance(lst, list):
            return 0, 0, 0, 0, 0
        mid = int(interp_dict.get("_mapId") or 0)
        eid = int(interp_dict.get("_eventId") or 0)
        if mid > 0 and eid > 0:
            m = self.get_map(mid)
            if m:
                evs = m.get("events") or []
                if eid < len(evs) and evs[eid]:
                    for pi, pg in enumerate(evs[eid].get("pages") or []):
                        if list_matches(lst, pg.get("list")):
                            return 1, mid, eid, pi, 0
        for ce in self.common_events:
            if ce and list_matches(lst, ce.get("list")):
                return 2, 0, 0, 0, int(ce.get("id") or 0)
        return 0, 0, 0, 0, 0


def convert_interpreter(d, lookup):
    if not isinstance(d, dict):
        return v_null()
    kind, r_map, r_ev, r_page, r_com = lookup.resolve_list_ref(d)
    running = isinstance(d.get("_list"), list) and kind != 0
    wait_mode_map = {"": 0, "message": 1, "transfer": 2, "scroll": 3, "route": 4, "animation": 5, "balloon": 6, "gather": 7, "camera": 8, "bust": 9}
    wm = wait_mode_map.get(d.get("_waitMode") or "", 0)
    br = []
    for k_str, val in clean_dict(d.get("_branch")).items():
        try:
            ind = int(k_str)
        except ValueError:
            continue
        if isinstance(val, bool):
            br.append(v_arr([v_int(ind), v_int(2), v_int(1 if val else 0)]))
        elif isinstance(val, (int, float)):
            br.append(v_arr([v_int(ind), v_int(1), v_int(int(val))]))
    comments = []
    if isinstance(d.get("_comments"), list):
        comments = [v_str(c) for c in d["_comments"]]
    elif isinstance(d.get("_comments"), str) and d["_comments"]:
        comments = [v_str(d["_comments"])]
    child = convert_interpreter(d.get("_childInterpreter"), lookup) if d.get("_childInterpreter") else v_null()
    return v_obj([
        ("depth", v_int(d.get("_depth") or 0)),
        ("map", v_int(d.get("_mapId") or 0)),
        ("event", v_int(d.get("_eventId") or 0)),
        ("running", v_bool(running)),
        ("ref", make_list_ref(kind, r_map, r_ev, r_page, r_com)),
        ("index", v_int(d.get("_index") or 0)),
        ("wait", v_int(d.get("_waitCount") or 0)),
        ("mode", v_int(wm)),
        ("char", v_int(0)),
        ("indent", v_int(d.get("_indent") or 0)),
        ("branch", v_arr(br)),
        ("comments", v_arr(comments)),
        ("child", child),
    ])


def convert_base_fields(c):
    return [
        ("x", v_int(c.get("_x") or 0)),
        ("y", v_int(c.get("_y") or 0)),
        ("rx", v_real(c.get("_realX", c.get("_x") or 0))),
        ("ry", v_real(c.get("_realY", c.get("_y") or 0))),
        ("speed", v_real(c.get("_moveSpeed", 4) or 4)),
        ("freq", v_int(c.get("_moveFrequency", 6) or 6)),
        ("opacity", v_int(c.get("_opacity", 255) if c.get("_opacity") is not None else 255)),
        ("blend", v_int(c.get("_blendMode") or 0)),
        ("dir", v_int(c.get("_direction") or 2)),
        ("pattern", v_int(c.get("_pattern") if c.get("_pattern") is not None else 1)),
        ("priority", v_int(c.get("_priorityType") if c.get("_priorityType") is not None else 1)),
        ("tile", v_int(c.get("_tileId") or 0)),
        ("cname", v_str(c.get("_characterName") or "")),
        ("cindex", v_int(c.get("_characterIndex") or 0)),
        ("object", v_bool(c.get("_isObjectCharacter"))),
        ("walk", v_bool(c.get("_walkAnime"))),
        ("step", v_bool(c.get("_stepAnime"))),
        ("dfix", v_bool(c.get("_directionFix"))),
        ("through", v_bool(c.get("_through"))),
        ("transparent", v_bool(c.get("_transparent"))),
        ("bush", v_int(c.get("_bushDepth") or 0)),
        ("anim", v_int(c.get("_animationId") or 0)),
        ("balloon", v_int(c.get("_balloonId") or 0)),
        ("animcount", v_real(c.get("_animationCount") or 0)),
        ("stop", v_int(c.get("_stopCount") or 0)),
        ("jump", v_int(c.get("_jumpCount") or 0)),
        ("peak", v_int(c.get("_jumpPeak") or 0)),
        ("moved", v_bool(c.get("_movementSuccess", True))),
        ("z", v_int(c.get("_zOverride") or 0)),
        ("hasz", v_bool(c.get("_hasZOverride") or False)),
    ]


def convert_character_fields(c, lookup):
    fields = convert_base_fields(c)
    fields.extend([
        ("forcing", v_bool(False)),
        ("route", v_null()),
        ("routeidx", v_int(c.get("_moveRouteIndex") or 0)),
        ("oroute", v_null()),
        ("oroutecidx", v_int(c.get("_originalMoveRouteIndex") or 0)),
        ("routewait", v_int(c.get("_waitCount") or 0)),
    ])
    return fields


def convert_event(e, lookup):
    fields = convert_character_fields(e, lookup)
    mid = int(e.get("_mapId") or 0)
    eid = int(e.get("_eventId") or 0)
    save_loc = False
    if mid > 0 and eid > 0:
        m = lookup.get_map(mid)
        if m and eid < len(m.get("events", [])) and m["events"][eid]:
            note = (m["events"][eid].get("note") or "").lower()
            save_loc = "<save event location>" in note or "<save event locations>" in note
    fields.extend([
        ("id", v_int(eid)),
        ("mtype", v_int(e.get("_moveType") or 0)),
        ("trigger", v_int(e.get("_trigger") if e.get("_trigger") is not None else -1)),
        ("starting", v_bool(e.get("_starting"))),
        ("erased", v_bool(e.get("_erased"))),
        ("page", v_int(e.get("_pageIndex") if e.get("_pageIndex") is not None else -1)),
        ("opattern", v_int(e.get("_originalPattern") if e.get("_originalPattern") is not None else 1)),
        ("odir", v_int(e.get("_originalDirection") or 2)),
        ("prelock", v_int(e.get("_prelockDirection") or 0)),
        ("locked", v_bool(e.get("_locked"))),
        ("hbw", v_int(e.get("_hitboxWidth") or 1)),
        ("hbh", v_int(e.get("_hitboxHeight") or 1)),
        ("saveloc", v_bool(save_loc)),
        ("hassd", v_bool(False)),
        ("sdir", v_int(2)),
        ("interp", convert_interpreter(e.get("_interpreter"), lookup) if e.get("_interpreter") else v_null()),
    ])
    return v_obj(fields)


def convert_world_dict(d, lookup, full=True):
    sys_d = d.get("system") or {}
    wt = sys_d.get("_windowTone") or [0, 0, 0, 0]
    locs = []
    for k_str, val in clean_dict(sys_d.get("_savedEventLocations")).items():
        parts = k_str.split(",")
        if len(parts) == 2 and isinstance(val, list) and len(val) >= 2:
            m_id, e_id = int(parts[0]), int(parts[1])
            packed = ((m_id & 0xFFFFFFFF) << 16) | (e_id & 0xFFFF)
            locs.append(v_arr([
                v_real(float(packed)),
                v_int(val[0]),
                v_int(val[1]),
                v_int(val[2] if len(val) > 2 else 2),
            ]))
    frames_on_save = float(sys_d.get("_framesOnSave") or 0)
    played = float(sys_d.get("_secondsPlayed") if sys_d.get("_secondsPlayed") is not None else frames_on_save / 60.0)
    system_node = v_obj([
        ("saveon", v_bool(sys_d.get("_saveEnabled", True))),
        ("menuon", v_bool(sys_d.get("_menuEnabled", True))),
        ("encounteron", v_bool(sys_d.get("_encounterEnabled", True))),
        ("formationon", v_bool(sys_d.get("_formationEnabled", True))),
        ("savecount", v_int(sys_d.get("_saveCount") or 0)),
        ("played", v_real(played)),
        ("version", v_int(sys_d.get("_versionId") or lookup.system.get("versionId") or 0)),
        ("framesonsave", v_real(frames_on_save)),
        ("windowtone", v_arr([v_int(wt[i] if i < len(wt) else 0) for i in range(4)])),
        ("savedbgm", convert_track(sys_d.get("_savedBgm"))),
        ("walkingbgm", convert_track(sys_d.get("_walkingBgm"))),
        ("bgmonsave", convert_track(sys_d.get("_bgmOnSave"))),
        ("bgsonsave", convert_track(sys_d.get("_bgsOnSave"))),
        ("locations", v_arr(locs)),
    ])

    scr = d.get("screen") or {}
    tone = scr.get("_tone") or [0, 0, 0, 0]
    ttone = scr.get("_toneTarget") or [0, 0, 0, 0]
    flash = scr.get("_flashColor") or [0, 0, 0, 0]
    pics = []
    for idx, p in enumerate(scr.get("_pictures") or []):
        if not isinstance(p, dict) or idx <= 0:
            continue
        pt = p.get("_tone") or [0, 0, 0, 0]
        ptt = p.get("_toneTarget") or [0, 0, 0, 0]
        pics.append(v_obj([
            ("id", v_int(idx)),
            ("name", v_str(p.get("_name") or "")),
            ("origin", v_int(p.get("_origin") or 0)),
            ("x", v_real(p.get("_x") or 0)),
            ("y", v_real(p.get("_y") or 0)),
            ("sx", v_real(p.get("_scaleX") if p.get("_scaleX") is not None else 100)),
            ("sy", v_real(p.get("_scaleY") if p.get("_scaleY") is not None else 100)),
            ("opacity", v_real(p.get("_opacity") if p.get("_opacity") is not None else 255)),
            ("blend", v_int(p.get("_blendMode") or 0)),
            ("tx", v_real(p.get("_targetX") or 0)),
            ("ty", v_real(p.get("_targetY") or 0)),
            ("tsx", v_real(p.get("_targetScaleX") if p.get("_targetScaleX") is not None else 100)),
            ("tsy", v_real(p.get("_targetScaleY") if p.get("_targetScaleY") is not None else 100)),
            ("topacity", v_real(p.get("_targetOpacity") if p.get("_targetOpacity") is not None else 255)),
            ("duration", v_int(p.get("_duration") or 0)),
            ("hastone", v_bool(p.get("_tone") is not None)),
            ("tone", v_arr([v_real(pt[i]) for i in range(4)])),
            ("tonetarget", v_arr([v_real(ptt[i]) for i in range(4)])),
            ("toneduration", v_int(p.get("_toneDuration") or 0)),
            ("angle", v_real(p.get("_angle") or 0)),
            ("rotation", v_real(p.get("_rotationSpeed") or 0)),
        ]))
    screen_node = v_obj([
        ("brightness", v_real(scr.get("_brightness") if scr.get("_brightness") is not None else 255)),
        ("fadeout", v_int(scr.get("_fadeOutDuration") or 0)),
        ("fadein", v_int(scr.get("_fadeInDuration") or 0)),
        ("tone", v_arr([v_real(tone[i]) for i in range(4)])),
        ("tonetarget", v_arr([v_real(ttone[i]) for i in range(4)])),
        ("toneduration", v_int(scr.get("_toneDuration") or 0)),
        ("flash", v_arr([v_real(flash[i]) for i in range(4)])),
        ("flashduration", v_int(scr.get("_flashDuration") or 0)),
        ("shakepower", v_real(scr.get("_shakePower") or 0)),
        ("shakespeed", v_real(scr.get("_shakeSpeed") or 0)),
        ("shakeduration", v_int(scr.get("_shakeDuration") or 0)),
        ("shakedir", v_int(scr.get("_shakeDirection") if scr.get("_shakeDirection") is not None else 1)),
        ("shake", v_real(scr.get("_shake") or 0)),
        ("pictures", v_arr(pics)),
    ])

    tmr = d.get("timer") or {}
    timer_node = v_obj([
        ("frames", v_int(tmr.get("_frames") or 0)),
        ("working", v_bool(tmr.get("_working"))),
    ])

    sw_raw = (d.get("switches") or {}).get("_data") or []
    sw_bytes = bytearray(max(1001, len(sw_raw)))
    for i, val in enumerate(sw_raw):
        if val:
            sw_bytes[i] = 1
    switches_node = v_obj([
        ("data", v_bytes(sw_bytes)),
        ("hasbackup", v_bool(False)),
        ("backup", v_bytes(b"")),
    ])

    var_raw = (d.get("variables") or {}).get("_data") or []
    var_cnt = max(1001, len(var_raw))
    var_bytes = bytearray(var_cnt * 4)
    for i, val in enumerate(var_raw):
        if val is None or isinstance(val, bool):
            iv = 1 if val is True else 0
        elif isinstance(val, (int, float)):
            iv = int(val)
        else:
            iv = 0
        struct.pack_into("<i", var_bytes, i * 4, max(-2147483648, min(2147483647, iv)))
    variables_node = v_obj([
        ("data", v_bytes(var_bytes)),
        ("hasbackup", v_bool(False)),
        ("backup", v_bytes(b"")),
    ])

    ss_list = []
    for k_str, val in clean_dict((d.get("selfSwitches") or {}).get("_data")).items():
        if not val:
            continue
        parts = k_str.split(",")
        if len(parts) == 3:
            m_id, e_id, ch = int(parts[0]), int(parts[1]), parts[2].upper()
            lidx = ord(ch[0]) - ord("A") if ch and "A" <= ch[0] <= "D" else 0
            key = ((m_id & 0xFFFF) << 16) | ((e_id & 0x3FFF) << 2) | (lidx & 3)
            ss_list.append(v_real(float(key)))
    ss_node = v_arr(ss_list)

    ac_list = []
    for a in (d.get("actors") or {}).get("_data") or []:
        if not isinstance(a, dict):
            continue
        ac_list.append(v_obj([
            ("id", v_int(a.get("_actorId") or 0)),
            ("name", v_str(a.get("_name") or "")),
            ("nickname", v_str(a.get("_nickname") or "")),
            ("cname", v_str(a.get("_characterName") or "")),
            ("cindex", v_int(a.get("_characterIndex") or 0)),
            ("fname", v_str(a.get("_faceName") or "")),
            ("findex", v_int(a.get("_faceIndex") or 0)),
        ]))
    actors_node = v_arr(ac_list)

    pt = d.get("party") or {}
    pt_items = []
    for k_str, qty in clean_dict(pt.get("_items")).items():
        if qty:
            pt_items.append(v_arr([v_int(int(k_str)), v_int(qty)]))
    party_node = v_obj([
        ("actors", v_arr([v_int(aid) for aid in (pt.get("_actors") or [])])),
        ("items", v_arr(pt_items)),
        ("gold", v_int(pt.get("_gold") or 0)),
        ("steps", v_int(pt.get("_steps") or 0)),
        ("lastitem", v_int((pt.get("_lastItem") or {}).get("_itemId") or 0)),
    ])

    mp = d.get("map") or {}
    mid = int(mp.get("_mapId") or 0)
    ground_l, par_l = lookup.map_layers(mid)
    evs_out = []
    for e in mp.get("_events") or []:
        if isinstance(e, dict):
            evs_out.append(convert_event(e, lookup))
    ces_out = []
    for ce in mp.get("_commonEvents") or []:
        if not isinstance(ce, dict):
            continue
        ces_out.append(v_obj([
            ("id", v_int(ce.get("_commonEventId") or 0)),
            ("interp", convert_interpreter(ce.get("_interpreter"), lookup) if ce.get("_interpreter") else v_null()),
        ]))
    cam_node = v_obj([
        ("focusing", v_bool(False)),
        ("event", v_int(0)),
        ("fixed", v_bool(False)),
        ("nx", v_real(0)),
        ("ny", v_real(0)),
        ("sx", v_real(0)),
        ("sy", v_real(0)),
        ("duration", v_int(0)),
    ])
    map_node = v_obj([
        ("id", v_int(mid)),
        ("dx", v_real(mp.get("_displayX") or 0)),
        ("dy", v_real(mp.get("_displayY") or 0)),
        ("namedisplay", v_bool(mp.get("_nameDisplay", True))),
        ("scrolldir", v_int(mp.get("_scrollDirection") or 2)),
        ("scrollrest", v_real(mp.get("_scrollRest") or 0)),
        ("scrollspeed", v_int(mp.get("_scrollSpeed") or 4)),
        ("pname", v_str(mp.get("_parallaxName") or "")),
        ("pzero", v_bool(mp.get("_parallaxZero"))),
        ("ploopx", v_bool(mp.get("_parallaxLoopX"))),
        ("ploopy", v_bool(mp.get("_parallaxLoopY"))),
        ("psx", v_int(mp.get("_parallaxSx") or 0)),
        ("psy", v_int(mp.get("_parallaxSy") or 0)),
        ("px", v_real(mp.get("_parallaxX") or 0)),
        ("py", v_real(mp.get("_parallaxY") or 0)),
        ("refresh", v_bool(mp.get("_needsRefresh"))),
        ("ground", v_str(ground_l)),
        ("par", v_str(par_l)),
        ("camera", cam_node),
        ("events", v_arr(evs_out)),
        ("commons", v_arr(ces_out)),
        ("interp", convert_interpreter(mp.get("_interpreter"), lookup)),
    ])

    pl = d.get("player") or {}
    fols = pl.get("_followers") or {}
    fol_list = []
    for idx, f in enumerate(fols.get("_data") or []):
        if not isinstance(f, dict):
            continue
        ff = convert_character_fields(f, lookup)
        ff.append(("member", v_int(f.get("_memberIndex") or (idx + 1))))
        fol_list.append(v_obj(ff))
    pl_fields = convert_character_fields(pl, lookup)
    pl_fields.extend([
        ("dashing", v_bool(pl.get("_dashing"))),
        ("reload", v_bool(pl.get("_needsMapReload"))),
        ("transferring", v_bool(pl.get("_transferring"))),
        ("nmap", v_int(pl.get("_newMapId") or 0)),
        ("nx", v_int(pl.get("_newX") or 0)),
        ("ny", v_int(pl.get("_newY") or 0)),
        ("ndir", v_int(pl.get("_newDirection") or 0)),
        ("fade", v_int(pl.get("_fadeType") or 0)),
        ("fvisible", v_bool(fols.get("_visible", True))),
        ("fgathering", v_bool(fols.get("_gathering"))),
        ("followers", v_arr(fol_list)),
    ])
    player_node = v_obj(pl_fields)

    pockets = []
    for p_name, p_items in clean_dict(d.get("invStorage")).items():
        items_arr = []
        for k_str, qty in clean_dict(p_items).items():
            if qty:
                items_arr.append(v_arr([v_int(int(k_str)), v_int(qty)]))
        pockets.append(v_obj([("name", v_str(p_name)), ("items", v_arr(items_arr))]))
    inv_node = v_obj([
        ("current", v_str(d.get("invCurrent") or "")),
        ("pockets", v_arr(pockets)),
    ])

    root_fields = [
        ("system", system_node),
        ("screen", screen_node),
        ("timer", timer_node),
        ("switches", switches_node),
        ("variables", variables_node),
        ("selfswitches", ss_node),
        ("actors", actors_node),
        ("party", party_node),
        ("map", map_node),
        ("player", player_node),
        ("format", v_str("Format 1.0")),
        ("inventory", inv_node),
        ("chain", v_arr([])),
    ]
    if full:
        meta_arr = [v_arr([v_str(k), v_bool(v)]) for k, v in clean_dict(d.get("metaVars")).items()]
        snaps_arr = []
        for s_name, s_val in clean_dict(d.get("snapshots")).items():
            if isinstance(s_val, dict):
                s_bytes = encode_vbin(convert_world_dict(s_val, lookup, full=False))
                snaps_arr.append(v_obj([("name", v_str(s_name)), ("data", v_bytes(s_bytes))]))
        root_fields.append(("meta", v_arr(meta_arr)))
        root_fields.append(("snapshots", v_arr(snaps_arr)))

    return v_obj(root_fields)


def convert_info(inf):
    if not isinstance(inf, dict):
        return v_null()
    chars = []
    for c in inf.get("characters") or []:
        if isinstance(c, list) and len(c) >= 2:
            chars.append(v_arr([v_str(c[0]), v_int(c[1])]))
    return v_obj([
        ("title", v_str(inf.get("title") or "The Coffin of Andy and Leyley")),
        ("characters", v_arr(chars)),
        ("playtime", v_str(inf.get("playtime") or "00:00:00")),
        ("timestamp", v_real(inf.get("timestamp") or 0)),
    ])


NODE_ENCODER_JS = r"""
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const [, lzPath, outDir] = process.argv;
const ctx = {};
vm.runInNewContext(fs.readFileSync(lzPath, "utf8"), ctx);
const payload = JSON.parse(fs.readFileSync(0, "utf8"));
fs.mkdirSync(outDir, { recursive: true });
for (const [fn, obj] of Object.entries(payload)) {
    const raw = JSON.stringify(obj);
    const comp = ctx.LZString.compressToBase64(raw);
    fs.writeFileSync(path.join(outDir, fn), comp, "utf8");
}
"""


def encode_pc_saves(game_root, out_dir, files_dict):
    lz_path = pathlib.Path(game_root) / "js/libs/lz-string.js"
    subprocess.run(
        ["node", "-e", NODE_ENCODER_JS, str(lz_path), str(out_dir)],
        input=json.dumps(files_dict),
        text=True,
        check=True,
    )


def encode_jsonex(val):
    counter = [0]

    def walk(x):
        if x is None or isinstance(x, (bool, int, float, str)):
            return x
        cid = counter[0]
        counter[0] += 1
        if isinstance(x, list):
            return {"@c": cid, "@a": [walk(item) for item in x]}
        if isinstance(x, dict):
            out = {}
            for k, v in x.items():
                out[k] = v if k == "@" else walk(v)
            out["@c"] = cid
            return out
        raise TypeError(f"Unsupported type in JsonEx: {type(x)}")

    return walk(val)


def convert_track_to_pc(t, null_if_empty=False):
    if not isinstance(t, dict) or (null_if_empty and not t.get("name")):
        return None
    return {
        "name": t.get("name") or "",
        "volume": int(t.get("vol", 90)),
        "pitch": int(t.get("pitch", 100)),
        "pan": int(t.get("pan", 0)),
        "pos": float(t.get("pos", 0) or 0),
    }


def make_empty_action_result():
    return {
        "used": False,
        "missed": False,
        "evaded": False,
        "physical": False,
        "drain": False,
        "critical": False,
        "success": False,
        "hpAffected": False,
        "hpDamage": 0,
        "mpDamage": 0,
        "tpDamage": 0,
        "addedStates": [],
        "removedStates": [],
        "addedBuffs": [],
        "addedDebuffs": [],
        "removedBuffs": [],
        "@": "Game_ActionResult",
    }


def make_game_item(data_class="", item_id=0):
    return {"_dataClass": data_class, "_itemId": int(item_id), "@": "Game_Item"}


def make_default_route():
    return {"list": [{"code": 0, "parameters": []}], "repeat": True, "skippable": False, "wait": False}


def make_default_vehicles():
    return [
        {
            "_x": 0, "_y": 0, "_realX": 0, "_realY": 0, "_moveSpeed": 4, "_moveFrequency": 6,
            "_opacity": 255, "_blendMode": 0, "_direction": 4, "_pattern": 1, "_priorityType": 1,
            "_tileId": 0, "_characterName": "", "_characterIndex": 0, "_isObjectCharacter": None,
            "_walkAnime": False, "_stepAnime": False, "_directionFix": False, "_through": False,
            "_transparent": True, "_bushDepth": 0, "_animationId": 0, "_balloonId": 0,
            "_animationPlaying": False, "_balloonPlaying": False, "_animationCount": 0,
            "_stopCount": 0, "_jumpCount": 0, "_jumpPeak": 0, "_movementSuccess": True,
            "_moveRouteForcing": False, "_moveRoute": None, "_moveRouteIndex": 0,
            "_originalMoveRoute": None, "_originalMoveRouteIndex": 0, "_waitCount": 0,
            "_type": "boat", "_mapId": 0, "_altitude": 0, "_driving": False, "_bgm": None,
            "@": "Game_Vehicle",
        },
        {
            "_x": 0, "_y": 0, "_realX": 0, "_realY": 0, "_moveSpeed": 5, "_moveFrequency": 6,
            "_opacity": 255, "_blendMode": 0, "_direction": 4, "_pattern": 1, "_priorityType": 1,
            "_tileId": 0, "_characterName": "", "_characterIndex": 1, "_isObjectCharacter": None,
            "_walkAnime": False, "_stepAnime": False, "_directionFix": False, "_through": False,
            "_transparent": True, "_bushDepth": 0, "_animationId": 0, "_balloonId": 0,
            "_animationPlaying": False, "_balloonPlaying": False, "_animationCount": 0,
            "_stopCount": 0, "_jumpCount": 0, "_jumpPeak": 0, "_movementSuccess": True,
            "_moveRouteForcing": False, "_moveRoute": None, "_moveRouteIndex": 0,
            "_originalMoveRoute": None, "_originalMoveRouteIndex": 0, "_waitCount": 0,
            "_type": "ship", "_mapId": 0, "_altitude": 0, "_driving": False, "_bgm": None,
            "@": "Game_Vehicle",
        },
        {
            "_x": 0, "_y": 0, "_realX": 0, "_realY": 0, "_moveSpeed": 6, "_moveFrequency": 6,
            "_opacity": 255, "_blendMode": 0, "_direction": 4, "_pattern": 1, "_priorityType": 0,
            "_tileId": 0, "_characterName": "", "_characterIndex": 3, "_isObjectCharacter": None,
            "_walkAnime": False, "_stepAnime": False, "_directionFix": False, "_through": False,
            "_transparent": True, "_bushDepth": 0, "_animationId": 0, "_balloonId": 0,
            "_animationPlaying": False, "_balloonPlaying": False, "_animationCount": 0,
            "_stopCount": 0, "_jumpCount": 0, "_jumpPeak": 0, "_movementSuccess": True,
            "_moveRouteForcing": False, "_moveRoute": None, "_moveRouteIndex": 0,
            "_originalMoveRoute": None, "_originalMoveRouteIndex": 0, "_waitCount": 0,
            "_type": "airship", "_mapId": 0, "_altitude": 0, "_driving": False, "_bgm": None,
            "@": "Game_Vehicle",
        },
    ]


def convert_interpreter_to_pc(d, lookup):
    if not isinstance(d, dict):
        return None
    wait_mode_rev = {
        0: "", 1: "message", 2: "transfer", 3: "scroll", 4: "route",
        5: "animation", 6: "balloon", 7: "gather", 8: "camera", 9: "bust",
    }
    ref = d.get("ref") or [0, 0, 0, 0, 0]
    cmd_list = None
    if d.get("running") and isinstance(ref, list) and len(ref) >= 5:
        kind, r_map, r_ev, r_page, r_com = [int(v) for v in ref[:5]]
        if kind == 1:
            m = lookup.get_map(r_map)
            evs = (m or {}).get("events") or []
            if 0 <= r_ev < len(evs) and evs[r_ev]:
                pages = evs[r_ev].get("pages") or []
                if 0 <= r_page < len(pages) and pages[r_page]:
                    cmd_list = pages[r_page].get("list")
        elif kind == 2:
            if 0 <= r_com < len(lookup.common_events) and lookup.common_events[r_com]:
                cmd_list = lookup.common_events[r_com].get("list")
    br = {}
    for entry in d.get("branch") or []:
        if isinstance(entry, list) and len(entry) >= 3:
            ind, btype, bval = int(entry[0]), int(entry[1]), int(entry[2])
            br[str(ind)] = (bval != 0) if btype == 2 else bval
    comments = d.get("comments") or []
    return {
        "_depth": int(d.get("depth") or 0),
        "_mapId": int(d.get("map") or 0),
        "_eventId": int(d.get("event") or 0),
        "_list": cmd_list,
        "_index": int(d.get("index") or 0),
        "_waitCount": int(d.get("wait") or 0),
        "_waitMode": wait_mode_rev.get(int(d.get("mode") or 0), ""),
        "_comments": comments[0] if len(comments) == 1 else (comments if comments else ""),
        "_character": None,
        "_childInterpreter": convert_interpreter_to_pc(d.get("child"), lookup) if d.get("child") else None,
        "_branch": br,
        "_params": [],
        "_indent": int(d.get("indent") or 0),
        "_frameCount": 0,
        "_freezeChecker": 0,
        "@": "Game_Interpreter",
    }


def convert_base_fields_to_pc(c):
    return {
        "_x": int(c.get("x") or 0),
        "_y": int(c.get("y") or 0),
        "_realX": float(c.get("rx", c.get("x") or 0)),
        "_realY": float(c.get("ry", c.get("y") or 0)),
        "_moveSpeed": float(c.get("speed", 4) or 4),
        "_moveFrequency": int(c.get("freq", 6) or 6),
        "_opacity": int(c.get("opacity", 255)),
        "_blendMode": int(c.get("blend") or 0),
        "_direction": int(c.get("dir") or 2),
        "_pattern": int(c.get("pattern", 1)),
        "_priorityType": int(c.get("priority", 1)),
        "_tileId": int(c.get("tile") or 0),
        "_characterName": c.get("cname") or "",
        "_characterIndex": int(c.get("cindex") or 0),
        "_isObjectCharacter": bool(c["object"]) if c.get("object") else None,
        "_walkAnime": bool(c.get("walk")),
        "_stepAnime": bool(c.get("step")),
        "_directionFix": bool(c.get("dfix")),
        "_through": bool(c.get("through")),
        "_transparent": bool(c.get("transparent")),
        "_bushDepth": int(c.get("bush") or 0),
        "_animationId": int(c.get("anim") or 0),
        "_balloonId": int(c.get("balloon") or 0),
        "_animationPlaying": False,
        "_balloonPlaying": False,
        "_animationCount": float(c.get("animcount") or 0),
        "_stopCount": int(c.get("stop") or 0),
        "_jumpCount": int(c.get("jump") or 0),
        "_jumpPeak": int(c.get("peak") or 0),
        "_movementSuccess": bool(c.get("moved", True)),
        "_moveRouteForcing": False,
        "_moveRoute": make_default_route(),
        "_moveRouteIndex": int(c.get("routeidx") or 0),
        "_originalMoveRoute": None,
        "_originalMoveRouteIndex": int(c.get("oroutecidx") or 0),
        "_waitCount": int(c.get("routewait") or 0),
    }


def convert_event_to_pc(e, mid, lookup):
    out = convert_base_fields_to_pc(e)
    eid = int(e.get("id") or 0)
    page = int(e.get("page", -1))
    m = lookup.get_map(mid)
    if m and 0 <= eid < len(m.get("events") or []) and m["events"][eid]:
        pages = m["events"][eid].get("pages") or []
        if 0 <= page < len(pages) and pages[page] and pages[page].get("moveRoute"):
            out["_moveRoute"] = pages[page]["moveRoute"]
    out.update({
        "_moveType": int(e.get("mtype") or 0),
        "_trigger": int(e.get("trigger", -1)),
        "_starting": bool(e.get("starting")),
        "_erased": bool(e.get("erased")),
        "_pageIndex": page,
        "_originalPattern": int(e.get("opattern", 1)),
        "_originalDirection": int(e.get("odir") or 2),
        "_prelockDirection": int(e.get("prelock") or 0),
        "_locked": bool(e.get("locked")),
        "_mapId": mid,
        "_eventId": eid,
        "_interpreter": convert_interpreter_to_pc(e.get("interp"), lookup) if e.get("interp") else None,
        "_hitboxX": 0,
        "_canClearHitboxX": True,
        "_hitboxY": 0,
        "_canClearHitboxY": True,
        "_hitboxWidth": int(e.get("hbw") or 1),
        "_canClearHitboxWidth": True,
        "_hitboxHeight": int(e.get("hbh") or 1),
        "_canClearHitboxHeight": True,
        "@": "Game_Event",
    })
    return out


def convert_vbin_world_to_pc(d, lookup, full=True):
    sys_s = d.get("system") or {}
    saved_locs = {}
    for entry in sys_s.get("locations") or []:
        if isinstance(entry, list) and len(entry) >= 4:
            packed = int(entry[0])
            m_id = (packed >> 16) & 0xFFFFFFFF
            e_id = packed & 0xFFFF
            saved_locs[f"{m_id},{e_id}"] = [int(entry[1]), int(entry[2]), int(entry[3])]
    wt = sys_s.get("windowtone")
    wt_out = wt if (isinstance(wt, list) and any(int(v) != 0 for v in wt)) else None
    system_pc = {
        "_saveEnabled": bool(sys_s.get("saveon", True)),
        "_menuEnabled": bool(sys_s.get("menuon", True)),
        "_encounterEnabled": bool(sys_s.get("encounteron", True)),
        "_formationEnabled": bool(sys_s.get("formationon", True)),
        "_battleCount": 0,
        "_winCount": 0,
        "_escapeCount": 0,
        "_saveCount": int(sys_s.get("savecount") or 0),
        "_versionId": int(sys_s.get("version") or lookup.system.get("versionId") or 0),
        "_framesOnSave": int(sys_s.get("framesonsave") or 0),
        "_bgmOnSave": convert_track_to_pc(sys_s.get("bgmonsave"), null_if_empty=False),
        "_bgsOnSave": convert_track_to_pc(sys_s.get("bgsonsave"), null_if_empty=False),
        "_windowTone": wt_out,
        "_battleBgm": None,
        "_victoryMe": None,
        "_defeatMe": None,
        "_savedBgm": convert_track_to_pc(sys_s.get("savedbgm"), null_if_empty=True),
        "_walkingBgm": convert_track_to_pc(sys_s.get("walkingbgm"), null_if_empty=True),
        "_wordWrap": False,
        "_fastForward": True,
        "_msgFontName": "GameFont",
        "_msgFontSize": 28,
        "_msgFontOutline": 4,
        "vnChoices": True,
        "_savedEventLocations": saved_locs,
        "_secondsPlayed": float(sys_s.get("played") or 0),
        "@": "Game_System",
    }

    scr_s = d.get("screen") or {}
    pics_raw = scr_s.get("pictures") or []
    max_pic_id = max([int(p.get("id") or 0) for p in pics_raw] + [101])
    pics_arr = [None] * (max_pic_id + 1)
    for p in pics_raw:
        pid = int(p.get("id") or 0)
        if pid <= 0:
            continue
        pics_arr[pid] = {
            "_name": p.get("name") or "",
            "_origin": int(p.get("origin") or 0),
            "_x": float(p.get("x") or 0),
            "_y": float(p.get("y") or 0),
            "_scaleX": float(p.get("sx", 100)),
            "_scaleY": float(p.get("sy", 100)),
            "_opacity": float(p.get("opacity", 255)),
            "_blendMode": int(p.get("blend") or 0),
            "_targetX": float(p.get("tx") or 0),
            "_targetY": float(p.get("ty") or 0),
            "_targetScaleX": float(p.get("tsx", 100)),
            "_targetScaleY": float(p.get("tsy", 100)),
            "_targetOpacity": float(p.get("topacity", 255)),
            "_duration": int(p.get("duration") or 0),
            "_tone": [float(v) for v in (p.get("tone") or [0, 0, 0, 0])] if p.get("hastone") else None,
            "_toneTarget": [float(v) for v in (p.get("tonetarget") or [0, 0, 0, 0])] if p.get("hastone") else None,
            "_toneDuration": int(p.get("toneduration") or 0),
            "_angle": float(p.get("angle") or 0),
            "_rotationSpeed": float(p.get("rotation") or 0),
            "@": "Game_Picture",
        }
    screen_pc = {
        "_brightness": float(scr_s.get("brightness", 255)),
        "_fadeOutDuration": int(scr_s.get("fadeout") or 0),
        "_fadeInDuration": int(scr_s.get("fadein") or 0),
        "_tone": [float(v) for v in (scr_s.get("tone") or [0, 0, 0, 0])],
        "_toneTarget": [float(v) for v in (scr_s.get("tonetarget") or [0, 0, 0, 0])],
        "_toneDuration": int(scr_s.get("toneduration") or 0),
        "_flashColor": [float(v) for v in (scr_s.get("flash") or [0, 0, 0, 0])],
        "_flashDuration": int(scr_s.get("flashduration") or 0),
        "_shakePower": float(scr_s.get("shakepower") or 0),
        "_shakeSpeed": float(scr_s.get("shakespeed") or 0),
        "_shakeDuration": int(scr_s.get("shakeduration") or 0),
        "_shakeDirection": int(scr_s.get("shakedir", 1)),
        "_shake": float(scr_s.get("shake") or 0),
        "_zoomX": 640,
        "_zoomY": 360,
        "_zoomScale": 1,
        "_zoomScaleTarget": 1,
        "_zoomDuration": 0,
        "_weatherType": "none",
        "_weatherPower": 0,
        "_weatherPowerTarget": 0,
        "_weatherDuration": 0,
        "_pictures": pics_arr,
        "_playerRegionId": 0,
        "_playerZoomInfo": None,
        "_completeZoomIn": 0,
        "_zoomXTarget": 640,
        "_zoomYTarget": 360,
        "_zoomXSpeed": 0,
        "_zoomYSpeed": 0,
        "focusEvent": None,
        "@": "Game_Screen",
    }

    tmr_s = d.get("timer") or {}
    timer_pc = {
        "_frames": int(tmr_s.get("frames") or 0),
        "_working": bool(tmr_s.get("working")),
        "@": "Game_Timer",
    }

    sw_raw = (d.get("switches") or {}).get("data") or b""
    sw_list = [None] + [bool(sw_raw[i]) for i in range(1, len(sw_raw))]
    switches_pc = {"_data": sw_list, "@": "Game_Switches"}

    var_raw = (d.get("variables") or {}).get("data") or b""
    var_cnt = len(var_raw) // 4
    var_list = [None] + [struct.unpack_from("<i", var_raw, i * 4)[0] for i in range(1, var_cnt)]
    variables_pc = {"_data": var_list, "@": "Game_Variables"}

    ss_out = {}
    for k_num in d.get("selfswitches") or []:
        k = int(k_num)
        mid_k = (k >> 16) & 0xFFFF
        eid_k = (k >> 2) & 0x3FFF
        letter = chr(ord("A") + (k & 3))
        ss_out[f"{mid_k},{eid_k},{letter}"] = True
    self_switches_pc = {"_data": ss_out, "@": "Game_SelfSwitches"}

    actors_json = lookup.game.json("data/Actors.json")
    actors_arr = [None] * len(actors_json)
    for a in d.get("actors") or []:
        aid = int(a.get("id") or 0)
        if aid <= 0:
            continue
        if aid >= len(actors_arr):
            actors_arr.extend([None] * (aid + 1 - len(actors_arr)))
        base = actors_json[aid] if aid < len(actors_json) and isinstance(actors_json[aid], dict) else {}
        actors_arr[aid] = {
            "_hp": 450,
            "_mp": 90,
            "_tp": 0,
            "_hidden": False,
            "_paramPlus": [0] * 8,
            "_states": [],
            "_stateTurns": {},
            "_stateSteps": {},
            "_buffs": [0] * 8,
            "_buffTurns": [0] * 8,
            "_actions": [],
            "_speed": 0,
            "_result": make_empty_action_result(),
            "_actionState": "",
            "_lastTargetIndex": 0,
            "_animations": [],
            "_damagePopup": False,
            "_effectType": None,
            "_motionType": None,
            "_weaponImageId": 0,
            "_motionRefresh": False,
            "_selected": False,
            "_actorId": aid,
            "_name": a.get("name") or base.get("name") or "",
            "_nickname": a.get("nickname") or "",
            "_classId": int(base.get("classId") or 1),
            "_level": int(base.get("initialLevel") or 1),
            "_characterName": a.get("cname") or "",
            "_characterIndex": int(a.get("cindex") or 0),
            "_faceName": a.get("fname") or "",
            "_faceIndex": int(a.get("findex") or 0),
            "_battlerName": base.get("battlerName") or "",
            "_exp": {str(int(base.get("classId") or 1)): 0},
            "_skills": [],
            "_equips": [],
            "_actionInputIndex": 0,
            "_lastMenuSkill": make_game_item(),
            "_lastBattleSkill": make_game_item(),
            "_lastCommandSymbol": "",
            "_profile": base.get("profile") or "",
            "@": "Game_Actor",
        }
    actors_pc = {"_data": actors_arr, "@": "Game_Actors"}

    pt_s = d.get("party") or {}
    pt_items = {str(int(it[0])): int(it[1]) for it in (pt_s.get("items") or []) if isinstance(it, list) and len(it) >= 2 and int(it[1]) != 0}
    last_item_id = int(pt_s.get("lastitem") or 0)
    party_pc = {
        "_inBattle": False,
        "_gold": int(pt_s.get("gold") or 0),
        "_steps": int(pt_s.get("steps") or 0),
        "_lastItem": make_game_item("item" if last_item_id > 0 else "", last_item_id),
        "_menuActorId": 0,
        "_targetActorId": 0,
        "_actors": [int(aid) for aid in (pt_s.get("actors") or [])],
        "_items": pt_items,
        "_weapons": {},
        "_armors": {},
        "@": "Game_Party",
    }

    mp_s = d.get("map") or {}
    mid = int(mp_s.get("id") or 0)
    m_json = lookup.get_map(mid)
    ev_raw = mp_s.get("events") or []
    max_eid = max([int(e.get("id") or 0) for e in ev_raw] + [len((m_json or {}).get("events") or [None]) - 1, 0])
    evs_pc = [None] * (max_eid + 1)
    for e in ev_raw:
        eid = int(e.get("id") or 0)
        if eid > 0:
            evs_pc[eid] = convert_event_to_pc(e, mid, lookup)
    ces_pc = []
    for ce in mp_s.get("commons") or []:
        cid = int(ce.get("id") or 0)
        ces_pc.append({
            "_commonEventId": cid,
            "_interpreter": convert_interpreter_to_pc(ce.get("interp"), lookup) if ce.get("interp") else None,
            "@": "Game_CommonEvent",
        })
    map_pc = {
        "_interpreter": convert_interpreter_to_pc(mp_s.get("interp"), lookup),
        "_mapId": mid,
        "_tilesetId": int((m_json or {}).get("tilesetId") or 0),
        "_events": evs_pc,
        "_commonEvents": ces_pc,
        "_vehicles": make_default_vehicles(),
        "_displayX": float(mp_s.get("dx") or 0),
        "_displayY": float(mp_s.get("dy") or 0),
        "_nameDisplay": bool(mp_s.get("namedisplay", True)),
        "_scrollDirection": int(mp_s.get("scrolldir") or 2),
        "_scrollRest": float(mp_s.get("scrollrest") or 0),
        "_scrollSpeed": int(mp_s.get("scrollspeed") or 4),
        "_parallaxName": mp_s.get("pname") or "",
        "_parallaxZero": bool(mp_s.get("pzero")),
        "_parallaxLoopX": bool(mp_s.get("ploopx")),
        "_parallaxLoopY": bool(mp_s.get("ploopy")),
        "_parallaxSx": int(mp_s.get("psx") or 0),
        "_parallaxSy": int(mp_s.get("psy") or 0),
        "_parallaxX": float(mp_s.get("px") or 0),
        "_parallaxY": float(mp_s.get("py") or 0),
        "_battleback1Name": None,
        "_battleback2Name": None,
        "_newDisplayX": float(mp_s.get("dx") or 0),
        "_newDisplayY": float(mp_s.get("dy") or 0),
        "_newParallaxX": float(mp_s.get("px") or 0),
        "_newParallaxY": float(mp_s.get("py") or 0),
        "_scrollDuration": 0,
        "_displayXSpeed": 0,
        "_displayYSpeed": 0,
        "_parallaxXSpeed": 0,
        "_parallaxYSpeed": 0,
        "_needsRefresh": bool(mp_s.get("refresh")),
        "tileEvents": [],
        "@": "Game_Map",
    }

    pl_s = d.get("player") or {}
    fol_out = []
    for idx, f in enumerate(pl_s.get("followers") or []):
        ff = convert_base_fields_to_pc(f)
        ff["_memberIndex"] = int(f.get("member") or (idx + 1))
        ff["_moveRoute"] = None
        ff["@"] = "Game_Follower"
        fol_out.append(ff)
    while len(fol_out) < 3:
        idx = len(fol_out)
        ff = convert_base_fields_to_pc({})
        ff["_through"] = True
        ff["_walkAnime"] = True
        ff["_memberIndex"] = idx + 1
        ff["_moveRoute"] = None
        ff["@"] = "Game_Follower"
        fol_out.append(ff)
    player_pc = convert_base_fields_to_pc(pl_s)
    player_pc.update({
        "_moveRoute": make_default_route(),
        "_vehicleType": "walk",
        "_vehicleGettingOn": False,
        "_vehicleGettingOff": False,
        "_dashing": bool(pl_s.get("dashing")),
        "_needsMapReload": bool(pl_s.get("reload")),
        "_transferring": bool(pl_s.get("transferring")),
        "_newMapId": int(pl_s.get("nmap") or 0),
        "_newX": int(pl_s.get("nx") or 0),
        "_newY": int(pl_s.get("ny") or 0),
        "_newDirection": int(pl_s.get("ndir") or 0),
        "_fadeType": int(pl_s.get("fade") or 0),
        "_encounterCount": 0,
        "_followers": {
            "_visible": bool(pl_s.get("fvisible", True)),
            "_gathering": bool(pl_s.get("fgathering")),
            "_data": fol_out,
            "@": "Game_Followers",
        },
        "@": "Game_Player",
    })

    inv_s = d.get("inventory") or {}
    inv_storage = {}
    for pocket in inv_s.get("pockets") or []:
        pname = pocket.get("name")
        if pname is None:
            continue
        inv_storage[pname] = {str(int(it[0])): int(it[1]) for it in (pocket.get("items") or []) if isinstance(it, list) and len(it) >= 2 and int(it[1]) != 0}

    root = {
        "system": system_pc,
        "screen": screen_pc,
        "timer": timer_pc,
        "switches": switches_pc,
        "variables": variables_pc,
        "selfSwitches": self_switches_pc,
        "actors": actors_pc,
        "party": party_pc,
        "map": map_pc,
        "player": player_pc,
        "format": d.get("format") or "Format 1.0",
        "invStorage": inv_storage,
        "invCurrent": inv_s.get("current") or "",
        "chainData": {},
    }
    if full:
        meta_out = {}
        for item in d.get("meta") or []:
            if isinstance(item, list) and len(item) >= 2:
                meta_out[str(item[0])] = bool(item[1])
        snaps_out = {}
        for s in d.get("snapshots") or []:
            if isinstance(s, dict) and s.get("name") and isinstance(s.get("data"), (bytes, bytearray)):
                snaps_out[s["name"]] = convert_vbin_world_to_pc(decode_vbin(s["data"]), lookup, full=False)
        root["metaVars"] = meta_out
        root["snapshots"] = snaps_out
    return root


def info_to_pc(inf, default_title):
    if not isinstance(inf, dict):
        return None
    chars = []
    for c in inf.get("characters") or []:
        if isinstance(c, list) and len(c) >= 2:
            chars.append([str(c[0]), int(c[1])])
    return {
        "globalId": "RPGMV",
        "title": inf.get("title") or default_title,
        "characters": chars,
        "faces": [],
        "playtime": inf.get("playtime") or "00:00:00",
        "timestamp": int(round(float(inf.get("timestamp") or 0))),
    }


def convert_psp_to_pc(game, lookup, psp_dir, out_dir):
    psp_path = pathlib.Path(psp_dir)
    out_path = pathlib.Path(out_dir)
    existing_pc = {}
    if (out_path / "global.rpgsave").exists():
        existing_pc = decode_pc_saves(game.root, out_dir)
    steam_users = {}
    if isinstance(existing_pc.get("global.rpgsave"), list) and existing_pc["global.rpgsave"]:
        steam_users = existing_pc["global.rpgsave"][0].get("steamUsers") or {}

    default_title = f"The Coffin of Andy and Leyley v{game.version}" if game.version else "The Coffin of Andy and Leyley"
    files_out = {}

    for p in sorted(psp_path.iterdir()):
        if not p.is_file():
            continue
        name = p.name
        if name.lower() in ("global.sav", "config.sav"):
            continue
        m_file = re.fullmatch(r"file(\d+)\.sav", name, re.IGNORECASE)
        m_auto = re.fullmatch(r"auto(\d+)\.sav", name, re.IGNORECASE)
        if m_file:
            out_name = f"file{int(m_file.group(1))}.rpgsave"
        elif m_auto:
            out_name = f"auto{m_auto.group(1)}.rpgsave"
        else:
            continue
        vbin = decode_vbin(unpack_tsav(p.read_bytes()))
        files_out[out_name] = encode_jsonex(convert_vbin_world_to_pc(vbin, lookup, full=True))
        print(f"converted {name} -> {out_name}")

    g_sav = psp_path / "global.sav"
    if g_sav.exists():
        g_vbin = decode_vbin(unpack_tsav(g_sav.read_bytes()))
    else:
        g_vbin = {}
    tags_raw = [str(t) for t in (g_vbin.get("tags") or [])]
    tags_out = []
    for t in tags_raw:
        nt = "visionroom" if t == "vision_room" else t
        if nt not in tags_out:
            tags_out.append(nt)
    achvs = [str(a) for a in (g_vbin.get("achievements") or [])]
    auto_map = {}
    for entry in g_vbin.get("autosaves") or []:
        if not isinstance(entry, dict):
            continue
        fn = entry.get("file") or ""
        m_auto = re.fullmatch(r"auto(\d+)\.sav", fn, re.IGNORECASE)
        if not m_auto:
            continue
        rpg_fn = f"auto{m_auto.group(1)}.rpgsave"
        if rpg_fn in files_out:
            auto_map[rpg_fn] = info_to_pc(entry.get("info"), default_title)

    slots_in = g_vbin.get("slots") or []
    global_pc = [{
        "steamUsers": steam_users,
        "steamAchvs": achvs,
        "autoSaves": auto_map,
        "tags": tags_out,
    }]
    for slot in range(1, 51):
        inf = slots_in[slot] if slot < len(slots_in) else None
        if f"file{slot}.rpgsave" in files_out:
            global_pc.append(info_to_pc(inf, default_title) or {
                "globalId": "RPGMV",
                "title": default_title,
                "characters": [],
                "faces": [],
                "playtime": "00:00:00",
                "timestamp": 0,
            })
        else:
            global_pc.append(None)

    files_out["global.rpgsave"] = global_pc
    encode_pc_saves(game.root, out_path, files_out)
    print(f"wrote global.rpgsave ({len([x for x in global_pc[1:] if x])} slots, {len(auto_map)} autosaves, {len(tags_out)} tags)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--to-pc", action="store_true", help="Convert PSP saves (.sav) back to PC (.rpgsave) format")
    ap.add_argument("--to-psp", action="store_true", help="Convert PC saves (.rpgsave) to PSP (.sav) format (default)")
    ap.add_argument("game_dir")
    ap.add_argument("src_save_dir")
    ap.add_argument("out_save_dir")
    args = ap.parse_args()

    game = Game(args.game_dir)
    lookup = GameDataLookup(game)
    if args.to_pc:
        convert_psp_to_pc(game, lookup, args.src_save_dir, args.out_save_dir)
        return

    saves = decode_pc_saves(game.root, args.src_save_dir)
    out_dir = pathlib.Path(args.out_save_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    converted_slots = set()
    converted_autos = []

    for fn, data in sorted(saves.items()):
        if fn == "global.rpgsave":
            continue
        m_file = re.fullmatch(r"file(\d+)\.rpgsave", fn, re.IGNORECASE)
        m_auto = re.fullmatch(r"auto(\d+)\.rpgsave", fn, re.IGNORECASE)
        if m_file:
            slot = int(m_file.group(1))
            if not (1 <= slot <= 50):
                print(f"skipping {fn} (slot {slot} > 50)")
                continue
            out_name = f"file{slot}.sav"
            converted_slots.add(slot)
        elif m_auto:
            out_name = f"auto{m_auto.group(1)}.sav"
            converted_autos.append((fn, out_name, int(m_auto.group(1))))
        else:
            continue
        vbin = encode_vbin(convert_world_dict(data, lookup, full=True))
        (out_dir / out_name).write_bytes(pack_tsav(vbin))
        print(f"converted {fn} -> {out_name}")

    g_raw = saves.get("global.rpgsave")
    g_meta = g_raw[0] if isinstance(g_raw, list) and g_raw and isinstance(g_raw[0], dict) else {}
    tags = [str(t).lower() for t in (g_meta.get("tags") or [])]
    if "visionroom" in tags and "vision_room" not in tags:
        tags.append("vision_room")
    achvs = [str(a).lower() for a in (g_meta.get("steamAchvs") or [])]

    pc_autos = g_meta.get("autoSaves") or {}
    autos_out = []
    for orig_fn, sav_fn, num in sorted(converted_autos, key=lambda x: x[2], reverse=True)[:5]:
        inf = pc_autos.get(orig_fn)
        autos_out.append(v_obj([
            ("file", v_str(sav_fn)),
            ("info", convert_info(inf) if inf else v_obj([
                ("title", v_str("The Coffin of Andy and Leyley")),
                ("characters", v_arr([])),
                ("playtime", v_str("")),
                ("timestamp", v_real(num)),
            ])),
        ]))

    slots_out = [v_null()]
    for slot in range(1, 51):
        inf = g_raw[slot] if isinstance(g_raw, list) and slot < len(g_raw) else None
        if slot in converted_slots:
            slots_out.append(convert_info(inf) if inf else v_obj([
                ("title", v_str("The Coffin of Andy and Leyley")),
                ("characters", v_arr([])),
                ("playtime", v_str("")),
                ("timestamp", v_real(0)),
            ]))
        else:
            slots_out.append(v_null())

    global_node = v_obj([
        ("tags", v_arr([v_str(t) for t in tags])),
        ("achievements", v_arr([v_str(a) for a in achvs])),
        ("autosaves", v_arr(autos_out)),
        ("slots", v_arr(slots_out)),
    ])
    (out_dir / "global.sav").write_bytes(pack_tsav(encode_vbin(global_node)))
    print(f"wrote global.sav ({len(converted_slots)} slots, {len(autos_out)} autosaves, {len(tags)} tags)")


if __name__ == "__main__":
    main()
