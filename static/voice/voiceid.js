/* Vaani's voice check, run on the device.
   It tells the account owner's voice from other voices, such as a TV or people nearby.
   - The model: WeSpeaker ResNet34 (trained on VoxCeleb, CC BY 4.0) turns a few seconds of speech into 256 numbers, a
     voiceprint. Two recordings of one person point the same way.
   - It runs in the browser with onnxruntime-web, so no audio and no voiceprint leaves the phone.
   - It decides who may start a conversation hands-free. It is not a password: a recording of the owner could pass, so
     every payment still needs the PIN or the fingerprint. */
(function (G) {
"use strict";
const SR = 16000, FL = 400, FS = 160, NFFT = 512, NB = 80, EPS = 1.1920928955078125e-07;
const HERE = ((G.document && document.currentScript && document.currentScript.src) || "").replace(/[^/]*$/, "") || "/static/voice/";
const V = {
  THRESHOLD: 0.45,    // cosine between a new recording and the voiceprint, when teaching gave none of its own. In tests the
                      // same voice scored 0.68 to 0.94 and other voices 0.15 to 0.36
  MIN_SPEECH: 0.35,   // seconds of speech needed to judge a voice (a lone "Hey Vaani" is about 0.45)
  MAX_SPEECH: 6,      // seconds used at most, to keep the check quick on a phone
  model: HERE + "wespeaker-resnet34-LM.onnx",
};

/* ---- 80 filterbank features, computed as WeSpeaker does (Kaldi fbank: 25 ms frames every 10 ms, Hamming window,
   16-bit sample scale, mean removed over the recording) ---- */
const WIN = new Float64Array(FL).map((_, i) => 0.54 - 0.46 * Math.cos(2 * Math.PI * i / (FL - 1)));
const mel = f => 1127 * Math.log(1 + f / 700);
const BANK = (() => {
  const lo = mel(20), hi = mel(SR / 2), d = (hi - lo) / (NB + 1), out = [];
  for (let b = 0; b < NB; b++) {
    const l = lo + b * d, c = l + d, r = c + d, w = []; let first = -1;
    for (let i = 0; i < NFFT / 2; i++) {
      const m = mel(i * SR / NFFT);
      if (m > l && m < r) { if (first < 0) first = i; w.push(m <= c ? (m - l) / (c - l) : (r - m) / (r - c)); }
    }
    out.push({ first, w: Float64Array.from(w) });
  }
  return out;
})();
const BITS = Math.log2(NFFT);
const REV = new Uint16Array(NFFT).map((_, i) => { let r = 0; for (let b = 0; b < BITS; b++) r |= ((i >> b) & 1) << (BITS - 1 - b); return r; });
const WR = new Float64Array(NFFT / 2).map((_, i) => Math.cos(2 * Math.PI * i / NFFT));
const WI = new Float64Array(NFFT / 2).map((_, i) => -Math.sin(2 * Math.PI * i / NFFT));
function fft(re, im) {
  for (let i = 0; i < NFFT; i++) { const j = REV[i]; if (j > i) { let t = re[i]; re[i] = re[j]; re[j] = t; t = im[i]; im[i] = im[j]; im[j] = t; } }
  for (let size = 2; size <= NFFT; size <<= 1) {
    const half = size >> 1, step = NFFT / size;
    for (let s = 0; s < NFFT; s += size) for (let k = 0; k < half; k++) {
      const a = s + k, b = a + half, wr = WR[k * step], wi = WI[k * step];
      const tr = re[b] * wr - im[b] * wi, ti = re[b] * wi + im[b] * wr;
      re[b] = re[a] - tr; im[b] = im[a] - ti; re[a] += tr; im[a] += ti;
    }
  }
}
function fbank(pcm) {   // Float32Array at 16 kHz, -1..1 -> {data: frames x 80, frames}
  const n = pcm.length < FL ? 0 : 1 + Math.floor((pcm.length - FL) / FS), out = new Float32Array(n * NB);
  const re = new Float64Array(NFFT), im = new Float64Array(NFFT), fr = new Float64Array(FL), pw = new Float64Array(NFFT / 2 + 1);
  for (let t = 0; t < n; t++) {
    let mean = 0;
    for (let i = 0; i < FL; i++) { fr[i] = pcm[t * FS + i] * 32768; mean += fr[i]; }
    mean /= FL; for (let i = 0; i < FL; i++) fr[i] -= mean;
    for (let i = FL - 1; i > 0; i--) fr[i] -= 0.97 * fr[i - 1];
    fr[0] -= 0.97 * fr[0];
    re.fill(0); im.fill(0);
    for (let i = 0; i < FL; i++) re[i] = fr[i] * WIN[i];
    fft(re, im);
    for (let k = 0; k <= NFFT / 2; k++) pw[k] = re[k] * re[k] + im[k] * im[k];
    for (let b = 0; b < NB; b++) {
      const { first, w } = BANK[b]; let e = 0;
      for (let j = 0; j < w.length; j++) e += w[j] * pw[first + j];
      out[t * NB + b] = Math.log(Math.max(e, EPS));
    }
  }
  for (let b = 0; b < NB; b++) {
    let m = 0; for (let t = 0; t < n; t++) m += out[t * NB + b];
    m /= n || 1; for (let t = 0; t < n; t++) out[t * NB + b] -= m;
  }
  return { data: out, frames: n };
}

/* ---- keep only the speech: 20 ms pieces clearly louder than the room, with a little margin around them ---- */
function speech(pcm) {
  const F = 320, n = Math.floor(pcm.length / F);
  if (!n) return { pcm: new Float32Array(0), secs: 0 };
  const e = new Float32Array(n);
  for (let t = 0; t < n; t++) { let s = 0; for (let i = 0; i < F; i++) { const v = pcm[t * F + i]; s += v * v; } e[t] = Math.sqrt(s / F); }
  const sorted = Float32Array.from(e).sort(), room = sorted[Math.floor(n * 0.1)], peak = sorted[Math.min(n - 1, Math.floor(n * 0.98))];
  const thr = Math.max(0.003, room * 2.5, peak * 0.08), keep = new Uint8Array(n);
  let voiced = 0;
  for (let t = 0; t < n; t++) if (e[t] > thr) { voiced++; for (let k = Math.max(0, t - 3); k <= Math.min(n - 1, t + 3); k++) keep[k] = 1; }
  let len = 0; for (let t = 0; t < n; t++) len += keep[t];
  const out = new Float32Array(len * F); let o = 0;
  for (let t = 0; t < n; t++) if (keep[t]) { out.set(pcm.subarray(t * F, t * F + F), o); o += F; }
  return { pcm: out, secs: voiced * F / SR };
}

/* ---- the model ---- */
let SESS = null, LOADING = null;
function loadOrt() {
  if (G.ort) return Promise.resolve(G.ort);
  return new Promise((ok, no) => {
    const s = document.createElement("script"); s.src = HERE + "ort.wasm.min.js";
    s.onload = () => { G.ort.env.wasm.wasmPaths = HERE; G.ort.env.wasm.numThreads = 1; ok(G.ort); };
    s.onerror = () => no(new Error("The voice checker could not be loaded."));
    document.head.appendChild(s);
  });
}
function ready(model) {   // model: a URL or the file's bytes. Loaded once, then the browser keeps it.
  if (SESS) return Promise.resolve(SESS);
  if (!LOADING) LOADING = loadOrt()
    .then(ort => ort.InferenceSession.create(model || V.model, { executionProviders: ["wasm"], graphOptimizationLevel: "all" }))
    .then(s => (SESS = s))
    .catch(e => { LOADING = null; throw e; });
  return LOADING;
}
const unit = v => { let n = 0; for (const x of v) n += x * x; n = Math.sqrt(n) || 1; return Float32Array.from(v, x => x / n); };
const cos = (a, b) => { let s = 0; for (let i = 0; i < a.length; i++) s += a[i] * b[i]; return s; };   // both of length 1
async function embed(pcm) {   // speech at 16 kHz -> a voiceprint of length 1, or null if too short
  const s = await ready(), f = fbank(pcm.length > V.MAX_SPEECH * SR ? pcm.subarray(0, V.MAX_SPEECH * SR) : pcm);
  if (f.frames < 30) return null;
  const r = await s.run({ [s.inputNames[0]]: new G.ort.Tensor("float32", f.data, [1, f.frames, NB]) });
  return unit(r[s.outputNames[s.outputNames.length - 1]].data);
}
function makePrint(list) {   // several voiceprints of one person -> their average direction
  const m = new Float32Array(list[0].length);
  for (const e of list) for (let i = 0; i < m.length; i++) m[i] += e[i];
  return unit(m);
}
async function check(pcm, print, thr = V.THRESHOLD) {   // {ok, score, secs}; short: too little speech to judge
  const sp = speech(pcm);
  if (sp.secs < V.MIN_SPEECH) return { ok: false, short: true, secs: sp.secs, score: null };
  const e = await embed(sp.pcm);
  if (!e) return { ok: false, short: true, secs: sp.secs, score: null };
  const score = cos(e, print);
  return { ok: score >= thr, score, secs: sp.secs };
}

/* ---- microphone audio at 16 kHz ---- */
function resample(x, rate) {   // windowed-sinc, used when the browser cannot resample for us
  const r = SR / rate, n = Math.floor(x.length * r), out = new Float32Array(n), cut = Math.min(1, r) * 0.95, W = 16;
  for (let i = 0; i < n; i++) {
    const c = i / r, c0 = Math.floor(c); let s = 0, ws = 0;
    for (let k = c0 - W + 1; k <= c0 + W; k++) {
      if (k < 0 || k >= x.length) continue;
      const d = c - k, a = Math.PI * d * cut, w = (d === 0 ? 1 : Math.sin(a) / a) * (0.5 + 0.5 * Math.cos(Math.PI * d / W));
      s += x[k] * w; ws += w;
    }
    out[i] = ws ? s / ws : 0;
  }
  return out;
}
async function to16k(chunks, rate) {
  const len = chunks.reduce((a, c) => a + c.length, 0), all = new Float32Array(len);
  let o = 0; for (const c of chunks) { all.set(c, o); o += c.length; }
  if (!len || rate === SR) return all;
  const OAC = G.OfflineAudioContext || G.webkitOfflineAudioContext;
  if (OAC) try {
    const oc = new OAC(1, Math.ceil(len * SR / rate), SR), b = oc.createBuffer(1, len, rate), s = oc.createBufferSource();
    b.copyToChannel(all, 0); s.buffer = b; s.connect(oc.destination); s.start();
    return Float32Array.from((await oc.startRendering()).getChannelData(0));
  } catch (e) { /* fall through */ }
  return resample(all, rate);
}
const WORKLET = `registerProcessor("vaani-tap", class extends AudioWorkletProcessor {
  constructor() { super(); this.b = new Float32Array(2048); this.n = 0; }
  process(inputs) {
    const c = inputs[0] && inputs[0][0]; if (!c) return true;
    for (let i = 0; i < c.length; i++) { this.b[this.n++] = c[i]; if (this.n === 2048) { this.port.postMessage(this.b.slice(0)); this.n = 0; } }
    return true;
  }
});`;
/* Listens alongside the browser's speech recognition and keeps the last few seconds, so that once the words are
   recognised, the voice that said them can be checked. Or records on its own (teaching Vaani a voice). */
class Tap {
  constructor(keep = 12) { this.keep = keep; this.chunks = []; this.rate = 48000; }
  async open(stream) {
    this.own = !stream;
    this.stream = stream || await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    const C = G.AudioContext || G.webkitAudioContext; this.ctx = new C(); this.rate = this.ctx.sampleRate;
    const src = this.ctx.createMediaStreamSource(this.stream), mute = this.ctx.createGain(), add = d => {
      const now = performance.now(); this.chunks.push({ t: now, d });
      while (this.chunks.length && this.chunks[0].t < now - this.keep * 1000) this.chunks.shift();
    };
    mute.gain.value = 0;
    try {   // an audio worklet hands over the samples in blocks of 2048 (about 40 ms)
      await this.ctx.audioWorklet.addModule(URL.createObjectURL(new Blob([WORKLET], { type: "text/javascript" })));
      this.node = new AudioWorkletNode(this.ctx, "vaani-tap"); this.node.port.onmessage = e => add(e.data);
    } catch (e) {   // older browsers
      this.node = this.ctx.createScriptProcessor(4096, 1, 1);
      this.node.onaudioprocess = ev => add(Float32Array.from(ev.inputBuffer.getChannelData(0)));
    }
    src.connect(this.node); this.node.connect(mute); mute.connect(this.ctx.destination);
    if (this.ctx.state !== "running") await this.ctx.resume().catch(() => {});
    return this;
  }
  get running() { return !!this.ctx && this.ctx.state === "running"; }
  level(ms = 1000) {   // loudness of the last moment: 0 when the browser gives this tap only silence
    const now = performance.now(); let s = 0, n = 0;
    for (const c of this.chunks) if (c.t > now - ms) for (const v of c.d) { s += v * v; n++; }
    return n ? Math.sqrt(s / n) : 0;
  }
  since(t0, t1 = performance.now()) {
    const dur = c => c.d.length / this.rate * 1000;
    return to16k(this.chunks.filter(c => c.t >= t0 && c.t - dur(c) <= t1).map(c => c.d), this.rate);
  }
  close() {
    try { if (this.node) { this.node.onaudioprocess = null; if (this.node.port) this.node.port.onmessage = null; } if (this.ctx) this.ctx.close(); } catch (e) { /* already closed */ }
    if (this.own && this.stream) this.stream.getTracks().forEach(t => t.stop());
    this.chunks = []; this.ctx = null;
  }
}
/* Record one sentence: from the first sound until a pause, at most `max` seconds; nothing heard for `wait` ms ends it.
   The first 400 ms measure the room, so "a sound" means clearly louder than this room (a fan, a TV), not a fixed level.
   `signal` (an AbortSignal) stops it at once. The samples come back with `.peak`, the loudest moment: 0 means the
   microphone gave pure silence (usually another app or the browser's own speech recognition still holds it). */
async function recordSentence({ max = 8, pause = 1200, wait = 7000, onLevel, signal } = {}) {
  if (signal && signal.aborted) return Object.assign(new Float32Array(0), { peak: 0 });
  const tap = await new Tap(max + 2).open(), t0 = performance.now();
  let peak = 0;
  try {
    let heard = 0, last = 0, floor = 0;
    await new Promise(res => {
      let iv = null;
      const done = () => { clearInterval(iv); if (signal) signal.removeEventListener("abort", done); res(); };
      if (signal) { if (signal.aborted) return res(); signal.addEventListener("abort", done); }
      iv = setInterval(() => {
        const now = performance.now(), l = tap.level(150); if (onLevel) onLevel(l); peak = Math.max(peak, l);
        if (now - t0 < 400) { floor = Math.max(floor, l); return; }
        const thr = Math.min(0.05, Math.max(0.012, floor * 2.5));
        if (l > thr) { if (!heard) heard = now; last = now; }
        if ((heard && now - last > pause) || now - t0 > max * 1000 || (!heard && now - t0 > wait)) done();
      }, 100);
    });
    const pcm = signal && signal.aborted ? new Float32Array(0) : await tap.since(t0);
    return Object.assign(pcm, { peak });
  } finally { tap.close(); }
}

G.VoiceID = { V, SR, ready, fbank, speech, embed, cos, unit, makePrint, check, to16k, resample, Tap, recordSentence };
})(typeof window !== "undefined" ? window : globalThis);
