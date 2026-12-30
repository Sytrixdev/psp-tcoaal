// Compact LZ-String Base64 codec (standard LZ-String algorithm, MIT).
const KEY_STR = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=";
const REV_DICT = new Map();
for (let i = 0; i < KEY_STR.length; i++) REV_DICT.set(KEY_STR[i], i);

export function compressToBase64(input) {
  if (input == null) return "";
  const res = compress(input, 6, (a) => KEY_STR.charAt(a));
  switch (res.length % 4) {
    case 0: return res;
    case 1: return res + "===";
    case 2: return res + "==";
    case 3: return res + "=";
  }
}

export function decompressFromBase64(input) {
  if (input == null || input === "") return null;
  return decompress(input.length, 32, (idx) => REV_DICT.get(input.charAt(idx)));
}

function compress(uncompressed, bitsPerChar, getCharFromInt) {
  const dict = new Map();
  const dictToCreate = new Set();
  let c = "";
  let wc = "";
  let w = "";
  let enlargeIn = 2;
  let dictSize = 3;
  let numBits = 2;
  const data = [];
  let dataVal = 0;
  let dataPos = 0;

  const writeBit = (bit) => {
    dataVal = (dataVal << 1) | bit;
    if (dataPos === bitsPerChar - 1) {
      data.push(getCharFromInt(dataVal));
      dataVal = 0;
      dataPos = 0;
    } else {
      dataPos++;
    }
  };

  const writeBits = (nBits, val) => {
    for (let i = 0; i < nBits; i++) {
      writeBit(val & 1);
      val >>= 1;
    }
  };

  const writeCode = (sym) => {
    if (dictToCreate.has(sym)) {
      const code = sym.charCodeAt(0);
      if (code < 256) {
        writeBits(numBits, 0);
        writeBits(8, code);
      } else {
        writeBits(numBits, 1);
        writeBits(16, code);
      }
      if (--enlargeIn === 0) enlargeIn = Math.pow(2, numBits++);
      dictToCreate.delete(sym);
    } else {
      writeBits(numBits, dict.get(sym));
    }
    if (--enlargeIn === 0) enlargeIn = Math.pow(2, numBits++);
  };

  for (let ii = 0; ii < uncompressed.length; ii++) {
    c = uncompressed.charAt(ii);
    if (!dict.has(c)) {
      dict.set(c, dictSize++);
      dictToCreate.add(c);
    }
    wc = w + c;
    if (dict.has(wc)) {
      w = wc;
    } else {
      writeCode(w);
      dict.set(wc, dictSize++);
      w = String(c);
    }
  }
  if (w !== "") writeCode(w);

  writeBits(numBits, 2);
  while (true) {
    dataVal <<= 1;
    if (dataPos === bitsPerChar - 1) {
      data.push(getCharFromInt(dataVal));
      break;
    }
    dataPos++;
  }
  return data.join("");
}

function decompress(length, resetValue, getNextValue) {
  const dict = [0, 1, 2];
  const data = { val: getNextValue(0), position: resetValue, index: 1 };
  let enlargeIn = 4;
  let dictSize = 4;
  let numBits = 3;
  let entry = "";
  const result = [];

  const readBits = (maxpower) => {
    let bits = 0;
    let power = 1;
    while (power !== maxpower) {
      const resb = data.val & data.position;
      data.position >>= 1;
      if (data.position === 0) {
        data.position = resetValue;
        data.val = getNextValue(data.index++);
      }
      bits |= (resb > 0 ? 1 : 0) * power;
      power <<= 1;
    }
    return bits;
  };

  const next = readBits(4);
  let ch;
  if (next === 0) ch = String.fromCharCode(readBits(256));
  else if (next === 1) ch = String.fromCharCode(readBits(65536));
  else if (next === 2) return "";
  dict[3] = ch;
  let w = ch;
  result.push(ch);

  while (true) {
    if (data.index > length) return "";
    let c = readBits(Math.pow(2, numBits));
    if (c === 0) {
      dict[dictSize++] = String.fromCharCode(readBits(256));
      c = dictSize - 1;
      enlargeIn--;
    } else if (c === 1) {
      dict[dictSize++] = String.fromCharCode(readBits(65536));
      c = dictSize - 1;
      enlargeIn--;
    } else if (c === 2) {
      return result.join("");
    }
    if (enlargeIn === 0) enlargeIn = Math.pow(2, numBits++);

    if (c < dict.length && dict[c] !== undefined) entry = dict[c];
    else if (c === dictSize) entry = w + w.charAt(0);
    else return null;

    result.push(entry);
    dict[dictSize++] = w + entry.charAt(0);
    enlargeIn--;
    w = entry;
    if (enlargeIn === 0) enlargeIn = Math.pow(2, numBits++);
  }
}
