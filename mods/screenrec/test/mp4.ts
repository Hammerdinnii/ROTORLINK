// What the Screen Recorder's tests read out of its MP4 files, as a player does (ISO/IEC 14496-12).
import assert from "node:assert/strict";

interface Box { type: string; at: number; body: Buffer }

export interface Movie {
  /** the top-level boxes, in order */
  boxes: string[];
  width: number;
  height: number;
  avcC: Buffer;
  /** each picture as stored: NAL units behind their 4-byte lengths */
  samples: Buffer[];
  /** each picture's, in 1/90000 s */
  durations: number[];
  /** picture numbers from 0 that a player may start at */
  keys: number[];
}

/** The boxes in b, which starts at `base` in the file. A size that leaves b is a fault, unless `cut` */
function boxes(b: Buffer, base = 0, cut = false): Box[] {
  const out: Box[] = [];
  for (let at = 0; at < b.length;) {
    let size = at + 8 <= b.length ? b.readUInt32BE(at) : 0, head = 8;
    if (size === 1) { size = Number(b.readBigUInt64BE(at + 8)); head = 16; }
    if (cut && (size < head || at + size > b.length)) break;
    assert.ok(size >= head && at + size <= b.length, `a box of ${size} bytes at ${base + at} of ${base + b.length}`);
    out.push({ type: b.toString("latin1", at + 4, at + 8), at: base + at + head, body: b.subarray(at + head, at + size) });
    at += size;
  }
  return out;
}

function find(b: Box, ...path: string[]): Box {
  for (const type of path) {
    const next = boxes(b.body, b.at).find((x) => x.type === type);
    assert.ok(next, `no ${type} in ${b.type}`);
    b = next;
  }
  return b;
}

const u32s = (b: Buffer, from: number, n: number) => Array.from({ length: n }, (_, i) => b.readUInt32BE(from + 4 * i));

/** cut: the recording never ended (power off), so its last fragment may be half there */
export function readMovie(file: Buffer, cut = false): Movie {
  const top = boxes(file, 0, cut);
  const moov = top.find((b) => b.type === "moov");
  assert.ok(moov, "no moov");
  const stbl = find(moov, "trak", "mdia", "minf", "stbl");
  const stsd = find(stbl, "stsd"), avc1 = boxes(stsd.body.subarray(8), stsd.at + 8)[0]!;
  assert.equal(avc1.type, "avc1");
  const avcC = boxes(avc1.body.subarray(78), avc1.at + 78)[0]!;
  assert.equal(avcC.type, "avcC");
  const m: Movie = { boxes: top.map((b) => b.type), width: avc1.body.readUInt16BE(24), height: avc1.body.readUInt16BE(26), avcC: avcC.body, samples: [], durations: [], keys: [] };

  const stsz = find(stbl, "stsz").body, count = stsz.readUInt32BE(8);
  if (count) {
    const sizes = u32s(stsz, 12, count), stco = find(stbl, "stco").body, stsc = find(stbl, "stsc").body, stts = find(stbl, "stts").body, stss = find(stbl, "stss").body;
    const chunks = u32s(stco, 8, stco.readUInt32BE(4)), runs = u32s(stsc, 8, 3 * stsc.readUInt32BE(4)), times = u32s(stts, 8, 2 * stts.readUInt32BE(4));
    let run = 0;
    chunks.forEach((at, i) => {
      if (run + 3 < runs.length && runs[run + 3] === i + 1) run += 3;
      for (let k = 0; k < runs[run + 1]!; k++) {
        const size = sizes[m.samples.length]!;
        m.samples.push(file.subarray(at, at + size));
        at += size;
      }
    });
    assert.equal(m.samples.length, count, "stsc and stsz count the same pictures");
    for (let i = 0; i < times.length; i += 2) for (let k = 0; k < times[i]!; k++) m.durations.push(times[i + 1]!);
    m.keys = u32s(stss, 8, stss.readUInt32BE(4)).map((n) => n - 1);
    const mdhd = find(moov, "trak", "mdia", "mdhd").body;
    assert.equal(mdhd.readUInt32BE(20), 90000);
    assert.equal(Number(mdhd.readBigUInt64BE(24)), m.durations.reduce((a, b) => a + b, 0), "the track's length");
  } else {
    let time = 0, seq = 0;
    top.forEach((moof, i) => {
      if (moof.type !== "moof" || top[i + 1]?.type !== "mdat") return;
      assert.equal(find(moof, "mfhd").body.readUInt32BE(4), ++seq);
      assert.equal(Number(find(moof, "traf", "tfdt").body.readBigUInt64BE(4)), time, "a fragment starts where the last ended");
      const trun = find(moof, "traf", "trun").body, n = trun.readUInt32BE(4);
      let at = moof.at - 8 + trun.readUInt32BE(8);
      assert.equal(at, top[i + 1]!.at);
      for (let k = 0; k < n; k++) {
        const [duration, size, flags] = u32s(trun, 12 + 12 * k, 3) as [number, number, number];
        if (!(flags & 0x10000)) m.keys.push(m.samples.length);
        m.samples.push(file.subarray(at, at + size));
        m.durations.push(duration);
        at += size; time += duration;
      }
      assert.equal(at, top[i + 1]!.at + top[i + 1]!.body.length, "the fragment holds its pictures and nothing else");
    });
  }
  assert.equal(m.durations.length, m.samples.length, "every picture has a time");
  return m;
}
