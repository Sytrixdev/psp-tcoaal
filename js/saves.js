import { strFromU8, strToU8, unzlibSync, zlibSync } from "../vendor/fflate.js";
import { compressToBase64, decompressFromBase64 } from "./lzstring.js";

const ASSET_SIG = "TCOAAL";

function sha256Hex(str) {
  const bytes = strToU8(str);
  const K = new Uint32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
  ]);
  const H = new Uint32Array([
    0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
  ]);
  const l = bytes.length;
  const bitLenHi = Math.floor((l * 8) / 0x100000000);
  const bitLenLo = (l * 8) >>> 0;
  const paddedLen = Math.ceil((l + 9) / 64) * 64;
  const padded = new Uint8Array(paddedLen);
  padded.set(bytes);
  padded[l] = 0x80;
  const dv = new DataView(padded.buffer);
  dv.setUint32(paddedLen - 8, bitLenHi, false);
  dv.setUint32(paddedLen - 4, bitLenLo, false);

  const W = new Uint32Array(64);
  const ror = (x, n) => (x >>> n) | (x << (32 - n));
  for (let off = 0; off < paddedLen; off += 64) {
    for (let i = 0; i < 16; i++) W[i] = dv.getUint32(off + i * 4, false);
    for (let i = 16; i < 64; i++) {
      const s0 = ror(W[i - 15], 7) ^ ror(W[i - 15], 18) ^ (W[i - 15] >>> 3);
      const s1 = ror(W[i - 2], 17) ^ ror(W[i - 2], 19) ^ (W[i - 2] >>> 10);
      W[i] = (W[i - 16] + s0 + W[i - 7] + s1) >>> 0;
    }
    let [a, b, c, d, e, f, g, h] = H;
    for (let i = 0; i < 64; i++) {
      const S1 = ror(e, 6) ^ ror(e, 11) ^ ror(e, 25);
      const ch = (e & f) ^ (~e & g);
      const temp1 = (h + S1 + ch + K[i] + W[i]) >>> 0;
      const S0 = ror(a, 2) ^ ror(a, 13) ^ ror(a, 22);
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const temp2 = (S0 + maj) >>> 0;
      h = g; g = f; f = e; e = (d + temp1) >>> 0;
      d = c; c = b; b = a; a = (temp1 + temp2) >>> 0;
    }
    H[0] = (H[0] + a) >>> 0; H[1] = (H[1] + b) >>> 0;
    H[2] = (H[2] + c) >>> 0; H[3] = (H[3] + d) >>> 0;
    H[4] = (H[4] + e) >>> 0; H[5] = (H[5] + f) >>> 0;
    H[6] = (H[6] + g) >>> 0; H[7] = (H[7] + h) >>> 0;
  }
  return Array.from(H, (x) => x.toString(16).padStart(8, "0")).join("");
}

function hashPath(rel) {
  const parts = rel.replace(/\\/g, "/").split("/");
  const last = parts[parts.length - 1];
  let hashed = sha256Hex(parts.join("/")).slice(0, 16);
  if (last.toUpperCase().includes("[BUST]")) hashed += "[BUST]";
  if (last.startsWith("!")) hashed = "!" + hashed;
  parts[parts.length - 1] = hashed;
  return parts.join("/");
}

function decryptAsset(buf, url) {
  if (buf.length < 7 || strFromU8(buf.subarray(0, 6)) !== ASSET_SIG) return buf;
  let count = buf[6];
  const body = buf.subarray(7);
  if (count === 0) count = body.length;
  let base = url.replace(/\\/g, "/").split("/").pop();
  const dot = base.lastIndexOf(".");
  if (dot > 0) base = base.slice(0, dot);
  let mask = 0;
  for (const ch of base.toUpperCase()) mask = ((mask << 1) ^ ch.charCodeAt(0)) | 0;
  let key = ((mask + 1) % 256 + 256) % 256;
  const out = new Uint8Array(body);
  const n = Math.min(count, body.length);
  for (let i = 0; i < n; i++) {
    const b = body[i];
    out[i] = b ^ key;
    key = ((key << 1) ^ b) & 255;
  }
  return out;
}

class GameData {
  constructor(gameFiles) {
    this.mapByRel = new Map();
    for (const f of gameFiles) {
      if (!f.blob) continue;
      const norm = f.path.replace(/\\/g, "/");
      const low = norm.toLowerCase();
      const idx = low.lastIndexOf("/www/");
      const rel = idx >= 0 ? norm.slice(idx + 5) : (low.startsWith("www/") ? norm.slice(4) : norm);
      this.mapByRel.set(rel, f.blob);
    }
    this.jsonCache = new Map();
  }

  async readJson(rel) {
    if (this.jsonCache.has(rel)) return this.jsonCache.get(rel);
    let stored = null;
    if (this.mapByRel.has(rel)) stored = rel;
    else {
      const dot = rel.lastIndexOf(".");
      const stem = dot > rel.lastIndexOf("/") ? rel.slice(0, dot) : rel;
      if (this.mapByRel.has(stem)) stored = stem;
      else {
        const hashed = hashPath(rel);
        if (this.mapByRel.has(hashed)) stored = hashed;
      }
    }
    if (!stored) {
      this.jsonCache.set(rel, null);
      return null;
    }
    const raw = new Uint8Array(await this.mapByRel.get(stored).arrayBuffer());
    const dec = decryptAsset(raw, stored);
    const parsed = JSON.parse(strFromU8(dec));
    this.jsonCache.set(rel, parsed);
    return parsed;
  }

  async getMap(mid) {
    if (mid <= 0) return null;
    return this.readJson(`data/Map${String(mid).padStart(3, "0")}.json`);
  }

  async getCommonEvents() {
    return (await this.readJson("data/CommonEvents.json")) || [];
  }

  async getSystem() {
    return (await this.readJson("data/System.json")) || {};
  }

  async getActors() {
    return (await this.readJson("data/Actors.json")) || [];
  }

  async mapLayers(mid) {
    const m = await this.getMap(mid);
    if (!m || !m.note) return ["", ""];
    const tag = (n) => {
      const mt = m.note.match(new RegExp(`<${n}:([^>]*)>`));
      return mt ? mt[1] : "";
    };
    return [tag("ground"), tag("par")];
  }
}

function adler32(bytes) {
  let a = 1;
  let b = 0;
  for (let i = 0; i < bytes.length; i++) {
    a = (a + bytes[i]) % 65521;
    b = (b + a) % 65521;
  }
  return ((b << 16) | a) >>> 0;
}

function packTsav(raw) {
  const comp = zlibSync(raw, { level: 3 });
  const out = new Uint8Array(12 + comp.length);
  out.set([84, 83, 65, 86], 0); // TSAV
  const dv = new DataView(out.buffer);
  dv.setUint32(4, raw.length >>> 0, true);
  dv.setUint32(8, adler32(raw), true);
  out.set(comp, 12);
  return out;
}

function unpackTsav(blob) {
  if (blob.length < 12 || blob[0] !== 84 || blob[1] !== 83 || blob[2] !== 65 || blob[3] !== 86) {
    throw new Error("Invalid TSAV save header");
  }
  const dv = new DataView(blob.buffer, blob.byteOffset, blob.byteLength);
  const rawLen = dv.getUint32(4, true);
  const checksum = dv.getUint32(8, true);
  const raw = unzlibSync(blob.subarray(12));
  if (raw.length !== rawLen || adler32(raw) !== checksum) {
    throw new Error("TSAV checksum or size mismatch");
  }
  return raw;
}

// VBIN tagged node helpers: ["null"|"bool"|"int"|"num"|"str"|"bytes"|"arr"|"obj", val]
const vNull = () => ({ k: "null" });
const vBool = (v) => ({ k: "bool", v: Boolean(v) });
const vInt = (v) => ({ k: "int", v: (v | 0) });
const vReal = (v) => ({ k: "num", v: Number(v || 0) });
const vStr = (v) => ({ k: "str", v: v == null ? "" : String(v) });
const vBytes = (v) => ({ k: "bytes", v: v instanceof Uint8Array ? v : new Uint8Array(v) });
const vArr = (v) => ({ k: "arr", v });
const vObj = (pairs) => ({ k: "obj", v: pairs });

function pushVarint(out, n) {
  let v = n >= 0 ? n : (n >>> 0);
  while (v >= 0x80) {
    out.push((v % 128) | 0x80);
    v = Math.floor(v / 128);
  }
  out.push(v);
}

function encodeVbin(root) {
  const strings = [];
  const strIdx = new Map();
  const body = [];

  const intern = (s) => {
    let idx = strIdx.get(s);
    if (idx === undefined) {
      idx = strings.length;
      strings.push(s);
      strIdx.set(s, idx);
    }
    return idx;
  };

  const fbuf = new ArrayBuffer(8);
  const fdv = new DataView(fbuf);
  const fu8 = new Uint8Array(fbuf);

  const emit = (node) => {
    switch (node.k) {
      case "null": body.push(0); break;
      case "bool": body.push(node.v ? 2 : 1); break;
      case "int": {
        body.push(3);
        const iv = node.v | 0;
        const z = (((iv >>> 0) << 1) ^ (iv < 0 ? 0xffffffff : 0)) >>> 0;
        pushVarint(body, z);
        break;
      }
      case "num": {
        body.push(4);
        fdv.setFloat64(0, node.v, true);
        for (let i = 0; i < 8; i++) body.push(fu8[i]);
        break;
      }
      case "str":
        body.push(5);
        pushVarint(body, intern(node.v));
        break;
      case "bytes":
        body.push(8);
        pushVarint(body, node.v.length);
        for (let i = 0; i < node.v.length; i++) body.push(node.v[i]);
        break;
      case "arr":
        body.push(6);
        pushVarint(body, node.v.length);
        for (const item of node.v) emit(item);
        break;
      case "obj":
        body.push(7);
        pushVarint(body, node.v.length);
        for (const [key, val] of node.v) {
          pushVarint(body, intern(key));
          emit(val);
        }
        break;
    }
  };

  emit(root);
  const table = [];
  pushVarint(table, strings.length);
  for (const s of strings) {
    const sb = strToU8(s);
    pushVarint(table, sb.length);
    for (let i = 0; i < sb.length; i++) table.push(sb[i]);
    table.push(0);
  }
  const out = new Uint8Array(12 + table.length + body.length);
  out.set([86, 66, 73, 78, 1, 0, 0, 0], 0); // VBIN v1
  new DataView(out.buffer).setUint32(8, table.length >>> 0, true);
  out.set(table, 12);
  out.set(body, 12 + table.length);
  return out;
}

function decodeVbin(data) {
  if (data.length < 12 || data[0] !== 86 || data[1] !== 66 || data[2] !== 73 || data[3] !== 78) {
    throw new Error("Invalid VBIN data");
  }
  const dv = new DataView(data.buffer, data.byteOffset, data.byteLength);
  const tableLen = dv.getUint32(8, true);
  let pos = 12;
  const readVarint = () => {
    let val = 0;
    let mul = 1;
    while (pos < data.length) {
      const b = data[pos++];
      val += (b & 0x7f) * mul;
      if (!(b & 0x80)) return val;
      mul *= 128;
    }
    throw new Error("Truncated VBIN varint");
  };
  const count = readVarint();
  const strings = [];
  for (let i = 0; i < count; i++) {
    const slen = readVarint();
    strings.push(strFromU8(data.subarray(pos, pos + slen)));
    pos += slen + 1;
  }
  if (pos !== 12 + tableLen) throw new Error("Corrupt VBIN string table");

  const parse = () => {
    const tag = data[pos++];
    switch (tag) {
      case 0: return null;
      case 1: return false;
      case 2: return true;
      case 3: {
        const z = readVarint() >>> 0;
        return ((z >>> 1) ^ -(z & 1)) | 0;
      }
      case 4: {
        const val = dv.getFloat64(pos, true);
        pos += 8;
        return val;
      }
      case 5: return strings[readVarint()];
      case 8: {
        const blen = readVarint();
        const slice = data.slice(pos, pos + blen);
        pos += blen;
        return slice;
      }
      case 6: {
        const cnt = readVarint();
        const arr = new Array(cnt);
        for (let i = 0; i < cnt; i++) arr[i] = parse();
        return arr;
      }
      case 7: {
        const cnt = readVarint();
        const obj = {};
        for (let i = 0; i < cnt; i++) {
          const k = strings[readVarint()];
          obj[k] = parse();
        }
        return obj;
      }
      default:
        throw new Error(`Unknown VBIN tag ${tag}`);
    }
  };
  return parse();
}

function resolveJsonEx(raw) {
  const json = JSON.parse(raw);
  const circular = [];
  const link = (val) => {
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
  };
  const deref = (val, seen = new Set()) => {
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
  };
  return deref(link(json));
}

function encodeJsonEx(val) {
  let cid = 0;
  const walk = (x) => {
    if (x === null || x === undefined) return null;
    const t = typeof x;
    if (t === "boolean" || t === "number" || t === "string") return x;
    const id = cid++;
    if (Array.isArray(x)) return { "@c": id, "@a": x.map(walk) };
    const out = {};
    for (const [k, v] of Object.entries(x)) out[k] = k === "@" ? v : walk(v);
    out["@c"] = id;
    return out;
  };
  return walk(val);
}

const cleanEntries = (obj) =>
  !obj || typeof obj !== "object" ? [] : Object.entries(obj).filter(([k]) => k !== "@c" && k !== "@");

const listMatches = (aList, bList) => {
  if (!Array.isArray(aList) || !Array.isArray(bList) || aList.length !== bList.length) return false;
  for (let i = 0; i < aList.length; i++) {
    if ((aList[i]?.code) !== (bList[i]?.code) || (aList[i]?.indent) !== (bList[i]?.indent)) return false;
  }
  return true;
};

async function resolveListRef(interp, data) {
  if (!interp || !Array.isArray(interp._list)) return [0, 0, 0, 0, 0];
  const lst = interp._list;
  const mid = Number(interp._mapId || 0);
  const eid = Number(interp._eventId || 0);
  if (mid > 0 && eid > 0) {
    const m = await data.getMap(mid);
    const pages = m?.events?.[eid]?.pages || [];
    for (let pi = 0; pi < pages.length; pi++) {
      if (listMatches(lst, pages[pi]?.list)) return [1, mid, eid, pi, 0];
    }
  }
  const commons = await data.getCommonEvents();
  for (const ce of commons) {
    if (ce && listMatches(lst, ce.list)) return [2, 0, 0, 0, Number(ce.id || 0)];
  }
  return [0, 0, 0, 0, 0];
}

const trackToPsp = (t) =>
  vObj([
    ["name", vStr(t?.name || "")],
    ["vol", vInt(t?.volume ?? 90)],
    ["pitch", vInt(t?.pitch ?? 100)],
    ["pan", vInt(t?.pan ?? 0)],
    ["pos", vReal(t?.pos || 0)],
  ]);

const WAIT_MODES = { "": 0, message: 1, transfer: 2, scroll: 3, route: 4, animation: 5, balloon: 6, gather: 7, camera: 8, bust: 9 };
const WAIT_MODES_REV = Object.fromEntries(Object.entries(WAIT_MODES).map(([k, v]) => [v, k]));

async function interpToPsp(d, data) {
  if (!d || typeof d !== "object") return vNull();
  const [kind, rMap, rEv, rPage, rCom] = await resolveListRef(d, data);
  const running = Array.isArray(d._list) && kind !== 0;
  const br = [];
  for (const [kStr, val] of cleanEntries(d._branch)) {
    const ind = Number.parseInt(kStr, 10);
    if (Number.isNaN(ind)) continue;
    if (typeof val === "boolean") br.push(vArr([vInt(ind), vInt(2), vInt(val ? 1 : 0)]));
    else if (typeof val === "number") br.push(vArr([vInt(ind), vInt(1), vInt(val)]));
  }
  const comments = Array.isArray(d._comments)
    ? d._comments.map(vStr)
    : (typeof d._comments === "string" && d._comments ? [vStr(d._comments)] : []);
  const child = d._childInterpreter ? await interpToPsp(d._childInterpreter, data) : vNull();
  return vObj([
    ["depth", vInt(d._depth || 0)],
    ["map", vInt(d._mapId || 0)],
    ["event", vInt(d._eventId || 0)],
    ["running", vBool(running)],
    ["ref", vArr([vInt(kind), vInt(rMap), vInt(rEv), vInt(rPage), vInt(rCom)])],
    ["index", vInt(d._index || 0)],
    ["wait", vInt(d._waitCount || 0)],
    ["mode", vInt(WAIT_MODES[d._waitMode || ""] || 0)],
    ["char", vInt(0)],
    ["indent", vInt(d._indent || 0)],
    ["branch", vArr(br)],
    ["comments", vArr(comments)],
    ["child", child],
  ]);
}

function baseFieldsToPsp(c) {
  return [
    ["x", vInt(c._x || 0)],
    ["y", vInt(c._y || 0)],
    ["rx", vReal(c._realX ?? (c._x || 0))],
    ["ry", vReal(c._realY ?? (c._y || 0))],
    ["speed", vReal(c._moveSpeed ?? 4)],
    ["freq", vInt(c._moveFrequency ?? 6)],
    ["opacity", vInt(c._opacity ?? 255)],
    ["blend", vInt(c._blendMode || 0)],
    ["dir", vInt(c._direction || 2)],
    ["pattern", vInt(c._pattern ?? 1)],
    ["priority", vInt(c._priorityType ?? 1)],
    ["tile", vInt(c._tileId || 0)],
    ["cname", vStr(c._characterName || "")],
    ["cindex", vInt(c._characterIndex || 0)],
    ["object", vBool(c._isObjectCharacter)],
    ["walk", vBool(c._walkAnime)],
    ["step", vBool(c._stepAnime)],
    ["dfix", vBool(c._directionFix)],
    ["through", vBool(c._through)],
    ["transparent", vBool(c._transparent)],
    ["bush", vInt(c._bushDepth || 0)],
    ["anim", vInt(c._animationId || 0)],
    ["balloon", vInt(c._balloonId || 0)],
    ["animcount", vReal(c._animationCount || 0)],
    ["stop", vInt(c._stopCount || 0)],
    ["jump", vInt(c._jumpCount || 0)],
    ["peak", vInt(c._jumpPeak || 0)],
    ["moved", vBool(c._movementSuccess ?? true)],
    ["z", vInt(c._zOverride || 0)],
    ["hasz", vBool(c._hasZOverride)],
  ];
}

function charFieldsToPsp(c) {
  return [
    ...baseFieldsToPsp(c),
    ["forcing", vBool(false)],
    ["route", vNull()],
    ["routeidx", vInt(c._moveRouteIndex || 0)],
    ["oroute", vNull()],
    ["oroutecidx", vInt(c._originalMoveRouteIndex || 0)],
    ["routewait", vInt(c._waitCount || 0)],
  ];
}

async function worldToPsp(d, data, full = true) {
  const sys = d.system || {};
  const sysJson = await data.getSystem();
  const wt = sys._windowTone || [0, 0, 0, 0];
  const locs = [];
  for (const [kStr, val] of cleanEntries(sys._savedEventLocations)) {
    const parts = kStr.split(",");
    if (parts.length === 2 && Array.isArray(val) && val.length >= 2) {
      const mId = Number.parseInt(parts[0], 10);
      const eId = Number.parseInt(parts[1], 10);
      const packed = mId * 65536 + (eId & 0xffff);
      locs.push(vArr([vReal(packed), vInt(val[0]), vInt(val[1]), vInt(val.length > 2 ? val[2] : 2)]));
    }
  }
  const framesOnSave = Number(sys._framesOnSave || 0);
  const played = sys._secondsPlayed ?? framesOnSave / 60.0;
  const systemNode = vObj([
    ["saveon", vBool(sys._saveEnabled ?? true)],
    ["menuon", vBool(sys._menuEnabled ?? true)],
    ["encounteron", vBool(sys._encounterEnabled ?? true)],
    ["formationon", vBool(sys._formationEnabled ?? true)],
    ["savecount", vInt(sys._saveCount || 0)],
    ["played", vReal(played)],
    ["version", vInt(sys._versionId || sysJson.versionId || 0)],
    ["framesonsave", vReal(framesOnSave)],
    ["windowtone", vArr([0, 1, 2, 3].map((i) => vInt(i < wt.length ? wt[i] : 0)))],
    ["savedbgm", trackToPsp(sys._savedBgm)],
    ["walkingbgm", trackToPsp(sys._walkingBgm)],
    ["bgmonsave", trackToPsp(sys._bgmOnSave)],
    ["bgsonsave", trackToPsp(sys._bgsOnSave)],
    ["locations", vArr(locs)],
  ]);

  const scr = d.screen || {};
  const tone = scr._tone || [0, 0, 0, 0];
  const ttone = scr._toneTarget || [0, 0, 0, 0];
  const flash = scr._flashColor || [0, 0, 0, 0];
  const pics = [];
  for (const [idx, p] of (scr._pictures || []).entries()) {
    if (!p || typeof p !== "object" || idx <= 0) continue;
    const pt = p._tone || [0, 0, 0, 0];
    const ptt = p._toneTarget || [0, 0, 0, 0];
    pics.push(vObj([
      ["id", vInt(idx)],
      ["name", vStr(p._name || "")],
      ["origin", vInt(p._origin || 0)],
      ["x", vReal(p._x || 0)],
      ["y", vReal(p._y || 0)],
      ["sx", vReal(p._scaleX ?? 100)],
      ["sy", vReal(p._scaleY ?? 100)],
      ["opacity", vReal(p._opacity ?? 255)],
      ["blend", vInt(p._blendMode || 0)],
      ["tx", vReal(p._targetX || 0)],
      ["ty", vReal(p._targetY || 0)],
      ["tsx", vReal(p._targetScaleX ?? 100)],
      ["tsy", vReal(p._targetScaleY ?? 100)],
      ["topacity", vReal(p._targetOpacity ?? 255)],
      ["duration", vInt(p._duration || 0)],
      ["hastone", vBool(Boolean(p._tone))],
      ["tone", vArr([0, 1, 2, 3].map((i) => vReal(pt[i])))],
      ["tonetarget", vArr([0, 1, 2, 3].map((i) => vReal(ptt[i])))],
      ["toneduration", vInt(p._toneDuration || 0)],
      ["angle", vReal(p._angle || 0)],
      ["rotation", vReal(p._rotationSpeed || 0)],
    ]));
  }
  const screenNode = vObj([
    ["brightness", vReal(scr._brightness ?? 255)],
    ["fadeout", vInt(scr._fadeOutDuration || 0)],
    ["fadein", vInt(scr._fadeInDuration || 0)],
    ["tone", vArr([0, 1, 2, 3].map((i) => vReal(tone[i])))],
    ["tonetarget", vArr([0, 1, 2, 3].map((i) => vReal(ttone[i])))],
    ["toneduration", vInt(scr._toneDuration || 0)],
    ["flash", vArr([0, 1, 2, 3].map((i) => vReal(flash[i])))],
    ["flashduration", vInt(scr._flashDuration || 0)],
    ["shakepower", vReal(scr._shakePower || 0)],
    ["shakespeed", vReal(scr._shakeSpeed || 0)],
    ["shakeduration", vInt(scr._shakeDuration || 0)],
    ["shakedir", vInt(scr._shakeDirection ?? 1)],
    ["shake", vReal(scr._shake || 0)],
    ["pictures", vArr(pics)],
  ]);

  const tmr = d.timer || {};
  const timerNode = vObj([["frames", vInt(tmr._frames || 0)], ["working", vBool(tmr._working)]]);

  const swRaw = d.switches?._data || [];
  const swBytes = new Uint8Array(Math.max(1001, swRaw.length));
  for (let i = 0; i < swRaw.length; i++) if (swRaw[i]) swBytes[i] = 1;
  const switchesNode = vObj([["data", vBytes(swBytes)], ["hasbackup", vBool(false)], ["backup", vBytes(new Uint8Array(0))]]);

  const varRaw = d.variables?._data || [];
  const varCnt = Math.max(1001, varRaw.length);
  const varBytes = new Uint8Array(varCnt * 4);
  const varDv = new DataView(varBytes.buffer);
  for (let i = 0; i < varRaw.length; i++) {
    const val = varRaw[i];
    const iv = typeof val === "boolean" ? (val ? 1 : 0) : (typeof val === "number" ? Math.max(-2147483648, Math.min(2147483647, Math.trunc(val))) : 0);
    varDv.setInt32(i * 4, iv, true);
  }
  const variablesNode = vObj([["data", vBytes(varBytes)], ["hasbackup", vBool(false)], ["backup", vBytes(new Uint8Array(0))]]);

  const ssList = [];
  for (const [kStr, val] of cleanEntries(d.selfSwitches?._data)) {
    if (!val) continue;
    const parts = kStr.split(",");
    if (parts.length === 3) {
      const mId = Number.parseInt(parts[0], 10);
      const eId = Number.parseInt(parts[1], 10);
      const ch = parts[2].toUpperCase();
      const lidx = ch >= "A" && ch <= "D" ? ch.charCodeAt(0) - 65 : 0;
      const key = (mId & 0xffff) * 65536 + ((eId & 0x3fff) << 2) + (lidx & 3);
      ssList.push(vReal(key));
    }
  }
  const ssNode = vArr(ssList);

  const actorsList = [];
  for (const a of d.actors?._data || []) {
    if (!a || typeof a !== "object") continue;
    actorsList.push(vObj([
      ["id", vInt(a._actorId || 0)],
      ["name", vStr(a._name || "")],
      ["nickname", vStr(a._nickname || "")],
      ["cname", vStr(a._characterName || "")],
      ["cindex", vInt(a._characterIndex || 0)],
      ["fname", vStr(a._faceName || "")],
      ["findex", vInt(a._faceIndex || 0)],
    ]));
  }

  const pt = d.party || {};
  const ptItems = [];
  for (const [kStr, qty] of cleanEntries(pt._items)) {
    if (qty) ptItems.push(vArr([vInt(Number.parseInt(kStr, 10)), vInt(qty)]));
  }
  const partyNode = vObj([
    ["actors", vArr((pt._actors || []).map(vInt))],
    ["items", vArr(ptItems)],
    ["gold", vInt(pt._gold || 0)],
    ["steps", vInt(pt._steps || 0)],
    ["lastitem", vInt(pt._lastItem?._itemId || 0)],
  ]);

  const mp = d.map || {};
  const mid = Number(mp._mapId || 0);
  const [groundL, parL] = await data.mapLayers(mid);
  const mJson = await data.getMap(mid);
  const evsOut = [];
  for (const e of mp._events || []) {
    if (!e || typeof e !== "object") continue;
    const eid = Number(e._eventId || 0);
    const note = (mJson?.events?.[eid]?.note || "").toLowerCase();
    const saveLoc = note.includes("<save event location>") || note.includes("<save event locations>");
    evsOut.push(vObj([
      ...charFieldsToPsp(e),
      ["id", vInt(eid)],
      ["mtype", vInt(e._moveType || 0)],
      ["trigger", vInt(e._trigger ?? -1)],
      ["starting", vBool(e._starting)],
      ["erased", vBool(e._erased)],
      ["page", vInt(e._pageIndex ?? -1)],
      ["opattern", vInt(e._originalPattern ?? 1)],
      ["odir", vInt(e._originalDirection || 2)],
      ["prelock", vInt(e._prelockDirection || 0)],
      ["locked", vBool(e._locked)],
      ["hbw", vInt(e._hitboxWidth || 1)],
      ["hbh", vInt(e._hitboxHeight || 1)],
      ["saveloc", vBool(saveLoc)],
      ["hassd", vBool(false)],
      ["sdir", vInt(2)],
      ["interp", e._interpreter ? await interpToPsp(e._interpreter, data) : vNull()],
    ]));
  }
  const cesOut = [];
  for (const ce of mp._commonEvents || []) {
    if (!ce || typeof ce !== "object") continue;
    cesOut.push(vObj([
      ["id", vInt(ce._commonEventId || 0)],
      ["interp", ce._interpreter ? await interpToPsp(ce._interpreter, data) : vNull()],
    ]));
  }
  const camNode = vObj([
    ["focusing", vBool(false)], ["event", vInt(0)], ["fixed", vBool(false)],
    ["nx", vReal(0)], ["ny", vReal(0)], ["sx", vReal(0)], ["sy", vReal(0)], ["duration", vInt(0)],
  ]);
  const mapNode = vObj([
    ["id", vInt(mid)],
    ["dx", vReal(mp._displayX || 0)],
    ["dy", vReal(mp._displayY || 0)],
    ["namedisplay", vBool(mp._nameDisplay ?? true)],
    ["scrolldir", vInt(mp._scrollDirection || 2)],
    ["scrollrest", vReal(mp._scrollRest || 0)],
    ["scrollspeed", vInt(mp._scrollSpeed || 4)],
    ["pname", vStr(mp._parallaxName || "")],
    ["pzero", vBool(mp._parallaxZero)],
    ["ploopx", vBool(mp._parallaxLoopX)],
    ["ploopy", vBool(mp._parallaxLoopY)],
    ["psx", vInt(mp._parallaxSx || 0)],
    ["psy", vInt(mp._parallaxSy || 0)],
    ["px", vReal(mp._parallaxX || 0)],
    ["py", vReal(mp._parallaxY || 0)],
    ["refresh", vBool(mp._needsRefresh)],
    ["ground", vStr(groundL)],
    ["par", vStr(parL)],
    ["camera", camNode],
    ["events", vArr(evsOut)],
    ["commons", vArr(cesOut)],
    ["interp", await interpToPsp(mp._interpreter, data)],
  ]);

  const pl = d.player || {};
  const fols = pl._followers || {};
  const folList = [];
  for (const [idx, f] of (fols._data || []).entries()) {
    if (!f || typeof f !== "object") continue;
    folList.push(vObj([...charFieldsToPsp(f), ["member", vInt(f._memberIndex || idx + 1)]]));
  }
  const playerNode = vObj([
    ...charFieldsToPsp(pl),
    ["dashing", vBool(pl._dashing)],
    ["reload", vBool(pl._needsMapReload)],
    ["transferring", vBool(pl._transferring)],
    ["nmap", vInt(pl._newMapId || 0)],
    ["nx", vInt(pl._newX || 0)],
    ["ny", vInt(pl._newY || 0)],
    ["ndir", vInt(pl._newDirection || 0)],
    ["fade", vInt(pl._fadeType || 0)],
    ["fvisible", vBool(fols._visible ?? true)],
    ["fgathering", vBool(fols._gathering)],
    ["followers", vArr(folList)],
  ]);

  const pockets = [];
  for (const [pName, pItems] of cleanEntries(d.invStorage)) {
    const itemsArr = [];
    for (const [kStr, qty] of cleanEntries(pItems)) {
      if (qty) itemsArr.push(vArr([vInt(Number.parseInt(kStr, 10)), vInt(qty)]));
    }
    pockets.push(vObj([["name", vStr(pName)], ["items", vArr(itemsArr)]]));
  }
  const invNode = vObj([["current", vStr(d.invCurrent || "")], ["pockets", vArr(pockets)]]);

  const rootFields = [
    ["system", systemNode],
    ["screen", screenNode],
    ["timer", timerNode],
    ["switches", switchesNode],
    ["variables", variablesNode],
    ["selfswitches", ssNode],
    ["actors", vArr(actorsList)],
    ["party", partyNode],
    ["map", mapNode],
    ["player", playerNode],
    ["format", vStr("Format 1.0")],
    ["inventory", invNode],
    ["chain", vArr([])],
  ];
  if (full) {
    const metaArr = cleanEntries(d.metaVars).map(([k, v]) => vArr([vStr(k), vBool(v)]));
    const snapsArr = [];
    for (const [sName, sVal] of cleanEntries(d.snapshots)) {
      if (sVal && typeof sVal === "object") {
        snapsArr.push(vObj([["name", vStr(sName)], ["data", vBytes(encodeVbin(await worldToPsp(sVal, data, false)))]]));
      }
    }
    rootFields.push(["meta", vArr(metaArr)], ["snapshots", vArr(snapsArr)]);
  }
  return vObj(rootFields);
}

const infoToPsp = (inf) => {
  if (!inf || typeof inf !== "object") return vNull();
  const chars = (inf.characters || []).filter((c) => Array.isArray(c) && c.length >= 2).map((c) => vArr([vStr(c[0]), vInt(c[1])]));
  return vObj([
    ["title", vStr(inf.title || "The Coffin of Andy and Leyley")],
    ["characters", vArr(chars)],
    ["playtime", vStr(inf.playtime || "00:00:00")],
    ["timestamp", vReal(inf.timestamp || 0)],
  ]);
};

export async function convertPcToPsp(gameFiles, saveFiles) {
  const data = new GameData(gameFiles);
  const decoded = new Map();
  for (const f of saveFiles) {
    const base = f.path.split("/").pop();
    if (!/\.rpgsave$/i.test(base)) continue;
    const raw = await f.blob.text();
    const text = decompressFromBase64(raw.trim());
    if (text) decoded.set(base.toLowerCase(), resolveJsonEx(text));
  }

  const out = {};
  const convertedSlots = new Set();
  const convertedAutos = [];

  for (const [fn, payload] of decoded.entries()) {
    if (fn === "global.rpgsave") continue;
    const mFile = fn.match(/^file(\d+)\.rpgsave$/i);
    const mAuto = fn.match(/^auto(\d+)\.rpgsave$/i);
    let outName = null;
    if (mFile) {
      const slot = Number.parseInt(mFile[1], 10);
      if (slot < 1 || slot > 50) continue;
      outName = `file${slot}.sav`;
      convertedSlots.add(slot);
    } else if (mAuto) {
      outName = `auto${mAuto[1]}.sav`;
      convertedAutos.push({ origFn: fn, savFn: outName, num: Number.parseInt(mAuto[1], 10) });
    }
    if (!outName) continue;
    out[outName] = packTsav(encodeVbin(await worldToPsp(payload, data, true)));
  }

  const gRaw = decoded.get("global.rpgsave");
  const gMeta = Array.isArray(gRaw) && gRaw[0] && typeof gRaw[0] === "object" ? gRaw[0] : {};
  const tags = (gMeta.tags || []).map((t) => String(t).toLowerCase());
  if (tags.includes("visionroom") && !tags.includes("vision_room")) tags.push("vision_room");
  const achvs = (gMeta.steamAchvs || []).map((a) => String(a).toLowerCase());
  const pcAutos = gMeta.autoSaves || {};

  const autosOut = convertedAutos
    .sort((a, b) => b.num - a.num)
    .slice(0, 5)
    .map((a) => {
      const inf = pcAutos[a.origFn];
      return vObj([
        ["file", vStr(a.savFn)],
        ["info", inf ? infoToPsp(inf) : vObj([["title", vStr("The Coffin of Andy and Leyley")], ["characters", vArr([])], ["playtime", vStr("")], ["timestamp", vReal(a.num)]])],
      ]);
    });

  const slotsOut = [vNull()];
  for (let slot = 1; slot <= 50; slot++) {
    const inf = Array.isArray(gRaw) && slot < gRaw.length ? gRaw[slot] : null;
    if (convertedSlots.has(slot)) {
      slotsOut.push(inf ? infoToPsp(inf) : vObj([["title", vStr("The Coffin of Andy and Leyley")], ["characters", vArr([])], ["playtime", vStr("")], ["timestamp", vReal(0)]]));
    } else {
      slotsOut.push(vNull());
    }
  }

  const globalNode = vObj([
    ["tags", vArr(tags.map(vStr))],
    ["achievements", vArr(achvs.map(vStr))],
    ["autosaves", vArr(autosOut)],
    ["slots", vArr(slotsOut)],
  ]);
  out["global.sav"] = packTsav(encodeVbin(globalNode));
  return { files: out, slots: convertedSlots.size, autosaves: autosOut.length };
}

// --- PSP -> PC ---

const trackToPc = (t, nullIfEmpty = false) => {
  if (!t || typeof t !== "object" || (nullIfEmpty && !t.name)) return null;
  return { name: t.name || "", volume: t.vol ?? 90, pitch: t.pitch ?? 100, pan: t.pan ?? 0, pos: Number(t.pos || 0) };
};

const defaultRoute = () => ({ list: [{ code: 0, parameters: [] }], repeat: true, skippable: false, wait: false });

const makeVehicles = () => [
  ["boat", 4, 0, 1], ["ship", 5, 1, 1], ["airship", 6, 3, 0],
].map(([type, speed, cindex, prio]) => ({
  _x: 0, _y: 0, _realX: 0, _realY: 0, _moveSpeed: speed, _moveFrequency: 6, _opacity: 255, _blendMode: 0,
  _direction: 4, _pattern: 1, _priorityType: prio, _tileId: 0, _characterName: "", _characterIndex: cindex,
  _isObjectCharacter: null, _walkAnime: false, _stepAnime: false, _directionFix: false, _through: false,
  _transparent: true, _bushDepth: 0, _animationId: 0, _balloonId: 0, _animationPlaying: false,
  _balloonPlaying: false, _animationCount: 0, _stopCount: 0, _jumpCount: 0, _jumpPeak: 0,
  _movementSuccess: true, _moveRouteForcing: false, _moveRoute: null, _moveRouteIndex: 0,
  _originalMoveRoute: null, _originalMoveRouteIndex: 0, _waitCount: 0,
  _type: type, _mapId: 0, _altitude: 0, _driving: false, _bgm: null, "@": "Game_Vehicle",
}));

async function interpToPc(d, data) {
  if (!d || typeof d !== "object") return null;
  const ref = Array.isArray(d.ref) ? d.ref : [0, 0, 0, 0, 0];
  let cmdList = null;
  if (d.running && ref.length >= 5) {
    const [kind, rMap, rEv, rPage, rCom] = ref.map(Number);
    if (kind === 1) {
      const m = await data.getMap(rMap);
      cmdList = m?.events?.[rEv]?.pages?.[rPage]?.list || null;
    } else if (kind === 2) {
      const commons = await data.getCommonEvents();
      cmdList = commons?.[rCom]?.list || null;
    }
  }
  const br = {};
  for (const entry of d.branch || []) {
    if (Array.isArray(entry) && entry.length >= 3) {
      br[String(entry[0])] = entry[1] === 2 ? entry[2] !== 0 : entry[2];
    }
  }
  const comments = d.comments || [];
  return {
    _depth: d.depth || 0, _mapId: d.map || 0, _eventId: d.event || 0, _list: cmdList,
    _index: d.index || 0, _waitCount: d.wait || 0, _waitMode: WAIT_MODES_REV[d.mode || 0] || "",
    _comments: comments.length === 1 ? comments[0] : (comments.length ? comments : ""),
    _character: null, _childInterpreter: d.child ? await interpToPc(d.child, data) : null,
    _branch: br, _params: [], _indent: d.indent || 0, _frameCount: 0, _freezeChecker: 0, "@": "Game_Interpreter",
  };
}

function baseFieldsToPc(c) {
  return {
    _x: c.x || 0, _y: c.y || 0, _realX: Number(c.rx ?? (c.x || 0)), _realY: Number(c.ry ?? (c.y || 0)),
    _moveSpeed: Number(c.speed ?? 4), _moveFrequency: c.freq ?? 6, _opacity: c.opacity ?? 255, _blendMode: c.blend || 0,
    _direction: c.dir || 2, _pattern: c.pattern ?? 1, _priorityType: c.priority ?? 1, _tileId: c.tile || 0,
    _characterName: c.cname || "", _characterIndex: c.cindex || 0, _isObjectCharacter: c.object ? true : null,
    _walkAnime: Boolean(c.walk), _stepAnime: Boolean(c.step), _directionFix: Boolean(c.dfix),
    _through: Boolean(c.through), _transparent: Boolean(c.transparent), _bushDepth: c.bush || 0,
    _animationId: c.anim || 0, _balloonId: c.balloon || 0, _animationPlaying: false, _balloonPlaying: false,
    _animationCount: Number(c.animcount || 0), _stopCount: c.stop || 0, _jumpCount: c.jump || 0, _jumpPeak: c.peak || 0,
    _movementSuccess: c.moved ?? true, _moveRouteForcing: false, _moveRoute: defaultRoute(),
    _moveRouteIndex: c.routeidx || 0, _originalMoveRoute: null, _originalMoveRouteIndex: c.oroutecidx || 0,
    _waitCount: c.routewait || 0,
  };
}

async function worldToPc(d, data, full = true) {
  const sysJson = await data.getSystem();
  const actorsJson = await data.getActors();
  const sysS = d.system || {};
  const savedLocs = {};
  for (const l of sysS.locations || []) {
    if (Array.isArray(l) && l.length >= 4) {
      const packed = Math.trunc(l[0]);
      savedLocs[`${Math.floor(packed / 65536)},${packed & 0xffff}`] = [l[1], l[2], l[3]];
    }
  }
  const wt = sysS.windowtone;
  const systemPc = {
    _saveEnabled: sysS.saveon ?? true, _menuEnabled: sysS.menuon ?? true,
    _encounterEnabled: sysS.encounteron ?? true, _formationEnabled: sysS.formationon ?? true,
    _battleCount: 0, _winCount: 0, _escapeCount: 0, _saveCount: sysS.savecount || 0,
    _versionId: sysS.version || sysJson.versionId || 0, _framesOnSave: Math.trunc(sysS.framesonsave || 0),
    _bgmOnSave: trackToPc(sysS.bgmonsave, false), _bgsOnSave: trackToPc(sysS.bgsonsave, false),
    _windowTone: Array.isArray(wt) && wt.some((v) => v !== 0) ? wt : null,
    _battleBgm: null, _victoryMe: null, _defeatMe: null,
    _savedBgm: trackToPc(sysS.savedbgm, true), _walkingBgm: trackToPc(sysS.walkingbgm, true),
    _wordWrap: false, _fastForward: true, _msgFontName: "GameFont", _msgFontSize: 28, _msgFontOutline: 4,
    vnChoices: true, _savedEventLocations: savedLocs, _secondsPlayed: Number(sysS.played || 0), "@": "Game_System",
  };

  const scrS = d.screen || {};
  const picsRaw = scrS.pictures || [];
  const maxPicId = Math.max(101, ...picsRaw.map((p) => p?.id || 0));
  const picsArr = new Array(maxPicId + 1).fill(null);
  for (const p of picsRaw) {
    if (!p || p.id <= 0) continue;
    picsArr[p.id] = {
      _name: p.name || "", _origin: p.origin || 0, _x: Number(p.x || 0), _y: Number(p.y || 0),
      _scaleX: Number(p.sx ?? 100), _scaleY: Number(p.sy ?? 100), _opacity: Number(p.opacity ?? 255),
      _blendMode: p.blend || 0, _targetX: Number(p.tx || 0), _targetY: Number(p.ty || 0),
      _targetScaleX: Number(p.tsx ?? 100), _targetScaleY: Number(p.tsy ?? 100),
      _targetOpacity: Number(p.topacity ?? 255), _duration: p.duration || 0,
      _tone: p.hastone ? [...(p.tone || [0, 0, 0, 0])] : null,
      _toneTarget: p.hastone ? [...(p.tonetarget || [0, 0, 0, 0])] : null,
      _toneDuration: p.toneduration || 0, _angle: Number(p.angle || 0), _rotationSpeed: Number(p.rotation || 0),
      "@": "Game_Picture",
    };
  }
  const screenPc = {
    _brightness: Number(scrS.brightness ?? 255), _fadeOutDuration: scrS.fadeout || 0, _fadeInDuration: scrS.fadein || 0,
    _tone: [...(scrS.tone || [0, 0, 0, 0])], _toneTarget: [...(scrS.tonetarget || [0, 0, 0, 0])],
    _toneDuration: scrS.toneduration || 0, _flashColor: [...(scrS.flash || [0, 0, 0, 0])],
    _flashDuration: scrS.flashduration || 0, _shakePower: Number(scrS.shakepower || 0),
    _shakeSpeed: Number(scrS.shakespeed || 0), _shakeDuration: scrS.shakeduration || 0,
    _shakeDirection: scrS.shakedir ?? 1, _shake: Number(scrS.shake || 0),
    _zoomX: 640, _zoomY: 360, _zoomScale: 1, _zoomScaleTarget: 1, _zoomDuration: 0,
    _weatherType: "none", _weatherPower: 0, _weatherPowerTarget: 0, _weatherDuration: 0,
    _pictures: picsArr, _playerRegionId: 0, _playerZoomInfo: null, _completeZoomIn: 0,
    _zoomXTarget: 640, _zoomYTarget: 360, _zoomXSpeed: 0, _zoomYSpeed: 0, focusEvent: null, "@": "Game_Screen",
  };

  const tmrS = d.timer || {};
  const timerPc = { _frames: tmrS.frames || 0, _working: Boolean(tmrS.working), "@": "Game_Timer" };

  const swRaw = d.switches?.data || new Uint8Array(0);
  const swList = [null];
  for (let i = 1; i < swRaw.length; i++) swList.push(swRaw[i] !== 0);

  const varRaw = d.variables?.data || new Uint8Array(0);
  const varDv = new DataView(varRaw.buffer, varRaw.byteOffset, varRaw.byteLength);
  const varList = [null];
  for (let i = 1; i < Math.floor(varRaw.length / 4); i++) varList.push(varDv.getInt32(i * 4, true));

  const ssOut = {};
  for (const kNum of d.selfswitches || []) {
    const k = Math.trunc(kNum) >>> 0;
    ssOut[`${(k >>> 16) & 0xffff},${(k >>> 2) & 0x3fff},${String.fromCharCode(65 + (k & 3))}`] = true;
  }

  const actorsArr = new Array(actorsJson.length).fill(null);
  for (const a of d.actors || []) {
    const aid = a.id || 0;
    if (aid <= 0) continue;
    while (actorsArr.length <= aid) actorsArr.push(null);
    const base = actorsJson[aid] || {};
    const classId = base.classId || 1;
    actorsArr[aid] = {
      _hp: 450, _mp: 90, _tp: 0, _hidden: false, _paramPlus: new Array(8).fill(0),
      _states: [], _stateTurns: {}, _stateSteps: {}, _buffs: new Array(8).fill(0), _buffTurns: new Array(8).fill(0),
      _actions: [], _speed: 0, _result: {
        used: false, missed: false, evaded: false, physical: false, drain: false, critical: false, success: false,
        hpAffected: false, hpDamage: 0, mpDamage: 0, tpDamage: 0, addedStates: [], removedStates: [], addedBuffs: [],
        addedDebuffs: [], removedBuffs: [], "@": "Game_ActionResult",
      },
      _actionState: "", _lastTargetIndex: 0, _animations: [], _damagePopup: false, _effectType: null, _motionType: null,
      _weaponImageId: 0, _motionRefresh: false, _selected: false, _actorId: aid, _name: a.name || base.name || "",
      _nickname: a.nickname || "", _classId: classId, _level: base.initialLevel || 1, _characterName: a.cname || "",
      _characterIndex: a.cindex || 0, _faceName: a.fname || "", _faceIndex: a.findex || 0,
      _battlerName: base.battlerName || "", _exp: { [classId]: 0 }, _skills: [], _equips: [], _actionInputIndex: 0,
      _lastMenuSkill: { _dataClass: "", _itemId: 0, "@": "Game_Item" },
      _lastBattleSkill: { _dataClass: "", _itemId: 0, "@": "Game_Item" },
      _lastCommandSymbol: "", _profile: base.profile || "", "@": "Game_Actor",
    };
  }

  const ptS = d.party || {};
  const ptItems = {};
  for (const it of ptS.items || []) if (Array.isArray(it) && it.length >= 2 && it[1] !== 0) ptItems[String(it[0])] = it[1];
  const lastId = ptS.lastitem || 0;
  const partyPc = {
    _inBattle: false, _gold: ptS.gold || 0, _steps: ptS.steps || 0,
    _lastItem: { _dataClass: lastId > 0 ? "item" : "", _itemId: lastId, "@": "Game_Item" },
    _menuActorId: 0, _targetActorId: 0, _actors: [...(ptS.actors || [])], _items: ptItems, _weapons: {}, _armors: {}, "@": "Game_Party",
  };

  const mpS = d.map || {};
  const mid = mpS.id || 0;
  const mJson = await data.getMap(mid);
  const evRaw = mpS.events || [];
  const maxEid = Math.max(0, (mJson?.events?.length || 1) - 1, ...evRaw.map((e) => e?.id || 0));
  const evsPc = new Array(maxEid + 1).fill(null);
  for (const e of evRaw) {
    const eid = e?.id || 0;
    if (eid <= 0) continue;
    const ev = baseFieldsToPc(e);
    const page = e.page ?? -1;
    if (mJson?.events?.[eid]?.pages?.[page]?.moveRoute) ev._moveRoute = mJson.events[eid].pages[page].moveRoute;
    Object.assign(ev, {
      _moveType: e.mtype || 0, _trigger: e.trigger ?? -1, _starting: Boolean(e.starting), _erased: Boolean(e.erased),
      _pageIndex: page, _originalPattern: e.opattern ?? 1, _originalDirection: e.odir || 2, _prelockDirection: e.prelock || 0,
      _locked: Boolean(e.locked), _mapId: mid, _eventId: eid,
      _interpreter: e.interp ? await interpToPc(e.interp, data) : null,
      _hitboxX: 0, _canClearHitboxX: true, _hitboxY: 0, _canClearHitboxY: true,
      _hitboxWidth: e.hbw || 1, _canClearHitboxWidth: true, _hitboxHeight: e.hbh || 1, _canClearHitboxHeight: true,
      "@": "Game_Event",
    });
    evsPc[eid] = ev;
  }
  const cesPc = [];
  for (const ce of mpS.commons || []) {
    cesPc.push({ _commonEventId: ce.id || 0, _interpreter: ce.interp ? await interpToPc(ce.interp, data) : null, "@": "Game_CommonEvent" });
  }
  const mapPc = {
    _interpreter: await interpToPc(mpS.interp, data), _mapId: mid, _tilesetId: mJson?.tilesetId || 0,
    _events: evsPc, _commonEvents: cesPc, _vehicles: makeVehicles(),
    _displayX: Number(mpS.dx || 0), _displayY: Number(mpS.dy || 0), _nameDisplay: mpS.namedisplay ?? true,
    _scrollDirection: mpS.scrolldir || 2, _scrollRest: Number(mpS.scrollrest || 0), _scrollSpeed: mpS.scrollspeed || 4,
    _parallaxName: mpS.pname || "", _parallaxZero: Boolean(mpS.pzero), _parallaxLoopX: Boolean(mpS.ploopx),
    _parallaxLoopY: Boolean(mpS.ploopy), _parallaxSx: mpS.psx || 0, _parallaxSy: mpS.psy || 0,
    _parallaxX: Number(mpS.px || 0), _parallaxY: Number(mpS.py || 0), _battleback1Name: null, _battleback2Name: null,
    _newDisplayX: Number(mpS.dx || 0), _newDisplayY: Number(mpS.dy || 0),
    _newParallaxX: Number(mpS.px || 0), _newParallaxY: Number(mpS.py || 0),
    _scrollDuration: 0, _displayXSpeed: 0, _displayYSpeed: 0, _parallaxXSpeed: 0, _parallaxYSpeed: 0,
    _needsRefresh: Boolean(mpS.refresh), tileEvents: [], "@": "Game_Map",
  };

  const plS = d.player || {};
  const folOut = [];
  for (const [idx, f] of (plS.followers || []).entries()) {
    const ff = baseFieldsToPc(f);
    ff._memberIndex = f.member || idx + 1;
    ff._moveRoute = null;
    ff["@"] = "Game_Follower";
    folOut.push(ff);
  }
  while (folOut.length < 3) {
    const ff = baseFieldsToPc({});
    ff._through = true;
    ff._walkAnime = true;
    ff._memberIndex = folOut.length + 1;
    ff._moveRoute = null;
    ff["@"] = "Game_Follower";
    folOut.push(ff);
  }
  const playerPc = {
    ...baseFieldsToPc(plS),
    _vehicleType: "walk", _vehicleGettingOn: false, _vehicleGettingOff: false,
    _dashing: Boolean(plS.dashing), _needsMapReload: Boolean(plS.reload), _transferring: Boolean(plS.transferring),
    _newMapId: plS.nmap || 0, _newX: plS.nx || 0, _newY: plS.ny || 0, _newDirection: plS.ndir || 0,
    _fadeType: plS.fade || 0, _encounterCount: 0,
    _followers: { _visible: plS.fvisible ?? true, _gathering: Boolean(plS.fgathering), _data: folOut, "@": "Game_Followers" },
    "@": "Game_Player",
  };

  const invStorage = {};
  for (const pocket of d.inventory?.pockets || []) {
    if (pocket?.name == null) continue;
    const pObj = {};
    for (const it of pocket.items || []) if (Array.isArray(it) && it.length >= 2 && it[1] !== 0) pObj[String(it[0])] = it[1];
    invStorage[pocket.name] = pObj;
  }

  const root = {
    system: systemPc, screen: screenPc, timer: timerPc,
    switches: { _data: swList, "@": "Game_Switches" },
    variables: { _data: varList, "@": "Game_Variables" },
    selfSwitches: { _data: ssOut, "@": "Game_SelfSwitches" },
    actors: { _data: actorsArr, "@": "Game_Actors" },
    party: partyPc, map: mapPc, player: playerPc,
    format: d.format || "Format 1.0", invStorage, invCurrent: d.inventory?.current || "", chainData: {},
  };
  if (full) {
    const metaVars = {};
    for (const item of d.meta || []) if (Array.isArray(item) && item.length >= 2) metaVars[String(item[0])] = Boolean(item[1]);
    const snapshots = {};
    for (const s of d.snapshots || []) {
      if (s?.name && s.data instanceof Uint8Array) snapshots[s.name] = await worldToPc(decodeVbin(s.data), data, false);
    }
    root.metaVars = metaVars;
    root.snapshots = snapshots;
  }
  return root;
}

const infoToPc = (inf, defaultTitle) => {
  if (!inf || typeof inf !== "object") return null;
  return {
    globalId: "RPGMV",
    title: inf.title || defaultTitle,
    characters: (inf.characters || []).filter((c) => Array.isArray(c) && c.length >= 2).map((c) => [String(c[0]), Number(c[1])]),
    faces: [],
    playtime: inf.playtime || "00:00:00",
    timestamp: Math.round(Number(inf.timestamp || 0)),
  };
};

export async function convertPspToPc(gameFiles, saveFiles) {
  const data = new GameData(gameFiles);
  const sysJson = await data.getSystem();
  const defaultTitle = sysJson.gameTitle || "The Coffin of Andy and Leyley";

  const out = {};
  let gVbin = {};
  let slots = 0;

  for (const f of saveFiles) {
    const base = f.path.split("/").pop();
    const bytes = new Uint8Array(await f.blob.arrayBuffer());
    if (/^global\.sav$/i.test(base)) {
      gVbin = decodeVbin(unpackTsav(bytes));
      continue;
    }
    const mFile = base.match(/^file(\d+)\.sav$/i);
    const mAuto = base.match(/^auto(\d+)\.sav$/i);
    let outName = null;
    if (mFile) {
      outName = `file${Number.parseInt(mFile[1], 10)}.rpgsave`;
      slots++;
    } else if (mAuto) {
      outName = `auto${mAuto[1]}.rpgsave`;
    }
    if (!outName) continue;
    const pcWorld = await worldToPc(decodeVbin(unpackTsav(bytes)), data, true);
    out[outName] = strToU8(compressToBase64(JSON.stringify(encodeJsonEx(pcWorld))));
  }

  const tagsOut = [];
  for (const rawT of gVbin.tags || []) {
    const t = String(rawT) === "vision_room" ? "visionroom" : String(rawT);
    if (!tagsOut.includes(t)) tagsOut.push(t);
  }
  const autoMap = {};
  for (const entry of gVbin.autosaves || []) {
    const mAuto = (entry?.file || "").match(/^auto(\d+)\.sav$/i);
    if (!mAuto) continue;
    const rpgFn = `auto${mAuto[1]}.rpgsave`;
    if (out[rpgFn]) autoMap[rpgFn] = infoToPc(entry.info, defaultTitle);
  }
  const slotsIn = gVbin.slots || [];
  const globalPc = [{ steamUsers: {}, steamAchvs: (gVbin.achievements || []).map(String), autoSaves: autoMap, tags: tagsOut }];
  for (let slot = 1; slot <= 50; slot++) {
    const inf = slot < slotsIn.length ? slotsIn[slot] : null;
    if (out[`file${slot}.rpgsave`]) {
      globalPc.push(infoToPc(inf, defaultTitle) || { globalId: "RPGMV", title: defaultTitle, characters: [], faces: [], playtime: "00:00:00", timestamp: 0 });
    } else {
      globalPc.push(null);
    }
  }
  out["global.rpgsave"] = strToU8(compressToBase64(JSON.stringify(globalPc)));
  return { files: out, slots, autosaves: Object.keys(autoMap).length };
}
