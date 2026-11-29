/*
 * Radio de la página.
 *  - Emisoras integradas: música ORIGINAL compuesta en vivo con Web Audio
 *    (batería, bajo, acordes y melodías generados con osciladores y ruido).
 *  - «Mis emisoras»: cada visitante puede crear las suyas con canciones de
 *    su propio equipo. Esos archivos se guardan SOLO en su navegador
 *    (IndexedDB) y nunca se suben a ningún servidor.
 *  - Filtro: el visitante elige qué emisoras escuchar; «Mezclar» salta
 *    entre las elegidas al acabar cada canción.
 */
(() => {
  "use strict";

  // ---------- Utilidades ----------
  const mtof = (m) => 440 * Math.pow(2, (m - 69) / 12);
  function rng(seed) { // mulberry32
    return () => {
      seed |= 0; seed = (seed + 0x6d2b79f5) | 0;
      let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  const pick = (r, arr) => arr[Math.floor(r() * arr.length)];
  const store = {
    get(k, d) { try { const v = localStorage.getItem("radio." + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem("radio." + k, JSON.stringify(v)); } catch { /* sin almacenamiento */ } },
  };

  // ---------- IndexedDB (canciones propias del visitante, solo locales) ----------
  function idbOpen() {
    return new Promise((res, rej) => {
      if (!window.indexedDB) return rej(new Error("sin IndexedDB"));
      const rq = indexedDB.open("pageRadio", 1);
      rq.onupgradeneeded = () => rq.result.createObjectStore("stations", { keyPath: "id" });
      rq.onsuccess = () => res(rq.result);
      rq.onerror = () => rej(rq.error);
    });
  }
  async function idbAll() {
    try {
      const db = await idbOpen();
      return await new Promise((res, rej) => {
        const q = db.transaction("stations").objectStore("stations").getAll();
        q.onsuccess = () => res(q.result || []); q.onerror = () => rej(q.error);
      });
    } catch { return []; }
  }
  async function idbWrite(fn) {
    try {
      const db = await idbOpen();
      await new Promise((res, rej) => {
        const tx = db.transaction("stations", "readwrite");
        fn(tx.objectStore("stations"));
        tx.oncomplete = res; tx.onerror = () => rej(tx.error); tx.onabort = () => rej(tx.error);
      });
      return true;
    } catch { return false; }
  }

  // ---------- Emisoras integradas (todo original) ----------
  const MIN = [0, 3, 7], MAJ = [0, 4, 7], MAJ7 = [0, 4, 7, 11], MIN7 = [0, 3, 7, 10], DOM7 = [0, 4, 7, 10];
  const BUILTIN = [
    {
      id: "neon", name: "Neón 104.5", genre: "Synthwave de atardecer", color: "#ff2e88", style: "synth", bpm: 100,
      titles: ["Atardecer en Neón", "Autopista Rosa", "Palmeras Digitales", "Faros de Medianoche", "Cromo y Coral", "Última Ola", "Cielo Magenta", "Kilómetro 80"],
      progs: [[[45, MIN], [41, MAJ], [48, MAJ], [43, MAJ]], [[45, MIN], [43, MAJ], [41, MAJ], [43, MAJ]], [[50, MIN], [46, MAJ], [41, MAJ], [48, MAJ]], [[40, MIN], [48, MAJ], [43, MAJ], [50, MAJ]]],
      scale: [0, 2, 3, 5, 7, 8, 10],
    },
    {
      id: "marea", name: "Marea 98.7", genre: "Ritmo latino tropical", color: "#19e3d1", style: "latin", bpm: 94,
      titles: ["Brisa de Malecón", "Calle Coral", "Sol de Medianoche", "Marea Alta", "Baila en la Arena", "Noche Tropical", "Coco y Limón", "Puerto Azul"],
      progs: [[[38, MIN], [46, MAJ], [41, MAJ], [36, MAJ]], [[45, MIN], [41, MAJ], [36, MAJ], [43, MAJ]], [[40, MIN], [36, MAJ], [43, MAJ], [38, MAJ]]],
      scale: [0, 3, 5, 7, 10],
    },
    {
      id: "bahia", name: "Bahía 91.3", genre: "Chill de playa", color: "#ffd166", style: "chill", bpm: 78,
      titles: ["Hamaca al Sol", "Agua Salada", "Siesta en la Bahía", "Atardecer Lento", "Arena Tibia", "Velero Blanco", "Brisa Suave", "Muelle 9"],
      progs: [[[41, MAJ7], [40, MIN7], [38, MIN7], [36, MAJ7]], [[45, MIN7], [38, MIN7], [43, DOM7], [36, MAJ7]], [[38, MIN7], [43, DOM7], [36, MAJ7], [45, MIN7]]],
      scale: [0, 2, 4, 7, 9],
    },
    {
      id: "turbo", name: "Turbo 107.1", genre: "Electro a toda velocidad", color: "#8a3dff", style: "turbo", bpm: 124,
      titles: ["Persecución Nocturna", "Turbo Rosa", "Línea Recta", "Velocímetro", "Huida en el Puerto", "Luces de Freno", "Carril Rápido", "Motor Caliente"],
      progs: [[[45, MIN], [43, MAJ], [41, MAJ], [40, MIN]], [[38, MIN], [41, MAJ], [36, MAJ], [43, MAJ]], [[40, MIN], [36, MAJ], [38, MAJ], [43, MAJ]]],
      scale: [0, 2, 3, 5, 7, 8, 10],
    },
  ];
  const CUSTOM_COLORS = ["#ff9a3d", "#2ee59d", "#ff6b9e", "#6ec3ff", "#c58bff"];

  let stations = BUILTIN.slice();
  const byId = (id) => stations.find((s) => s.id === id);

  // ---------- Estado ----------
  let current = store.get("current", "neon");
  let enabled = new Set(store.get("enabled", BUILTIN.map((s) => s.id)));
  let shuffle = store.get("shuffle", false);
  let volume = store.get("vol", 0.6);
  let playing = false, ducked = false, switching = false;

  // ---------- Motor de audio ----------
  let ctx, out, musicBus, verbSend, delaySend, delayNode, analyser, noiseBuf, player, mediaSrc, playerUrl;
  let timer = null, nextTime = 0, step = 0, bar = 0, song = null, lastFile = -1;

  function buildGraph() {
    ctx = new (window.AudioContext || window.webkitAudioContext)();
    out = ctx.createGain(); out.gain.value = 0;
    const comp = ctx.createDynamicsCompressor();
    comp.threshold.value = -14; comp.ratio.value = 4; comp.attack.value = 0.005; comp.release.value = 0.2;
    analyser = ctx.createAnalyser(); analyser.fftSize = 128; analyser.smoothingTimeConstant = 0.78;
    musicBus = ctx.createGain(); musicBus.gain.value = 0.9;
    musicBus.connect(comp); comp.connect(out); out.connect(analyser); analyser.connect(ctx.destination);

    const len = ctx.sampleRate * 2.2, ir = ctx.createBuffer(2, len, ctx.sampleRate);
    for (let c = 0; c < 2; c++) {
      const d = ir.getChannelData(c);
      for (let i = 0; i < len; i++) d[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / len, 3);
    }
    const verb = ctx.createConvolver(); verb.buffer = ir;
    verbSend = ctx.createGain(); verbSend.gain.value = 0.32;
    verbSend.connect(verb); verb.connect(comp);

    delayNode = ctx.createDelay(1.5);
    const fb = ctx.createGain(), dOut = ctx.createGain();
    fb.gain.value = 0.38; dOut.gain.value = 0.32;
    delaySend = ctx.createGain();
    delaySend.connect(delayNode); delayNode.connect(fb); fb.connect(delayNode); delayNode.connect(dOut); dOut.connect(comp);

    noiseBuf = ctx.createBuffer(1, ctx.sampleRate, ctx.sampleRate);
    const nd = noiseBuf.getChannelData(0);
    for (let i = 0; i < nd.length; i++) nd[i] = Math.random() * 2 - 1;

    // Reproductor para las canciones propias (pasa por el volumen y el ecualizador)
    player = new Audio();
    player.preload = "auto";
    mediaSrc = ctx.createMediaElementSource(player);
    mediaSrc.connect(out);
    player.addEventListener("ended", onSongEnd);
    player.addEventListener("error", () => { if (playing && byId(current)?.custom) setTimeout(onSongEnd, 300); });
  }

  function env(g, t, peak, attack, decay, hold = 0) {
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(peak, t + attack);
    if (hold) g.gain.setValueAtTime(peak, t + attack + hold);
    g.gain.exponentialRampToValueAtTime(0.0001, t + attack + hold + decay);
  }
  function noise(t, dur) {
    const s = ctx.createBufferSource(); s.buffer = noiseBuf;
    s.start(t, Math.random() * 0.5); s.stop(t + dur + 0.05);
    return s;
  }
  function route(node, verb = 0, echo = 0) {
    node.connect(musicBus);
    if (verb) { const g = ctx.createGain(); g.gain.value = verb; node.connect(g); g.connect(verbSend); }
    if (echo) { const g = ctx.createGain(); g.gain.value = echo; node.connect(g); g.connect(delaySend); }
  }

  // ---------- Instrumentos ----------
  function kick(t, v = 1) {
    const o = ctx.createOscillator(), g = ctx.createGain();
    o.type = "sine";
    o.frequency.setValueAtTime(155, t); o.frequency.exponentialRampToValueAtTime(42, t + 0.13);
    env(g, t, 0.95 * v, 0.003, 0.32);
    o.connect(g); route(g); o.start(t); o.stop(t + 0.4);
  }
  function snare(t, v = 1) {
    const n = noise(t, 0.25), hp = ctx.createBiquadFilter(), g = ctx.createGain();
    hp.type = "highpass"; hp.frequency.value = 1400;
    env(g, t, 0.42 * v, 0.002, 0.2);
    n.connect(hp); hp.connect(g); route(g, 0.55);
    const o = ctx.createOscillator(), og = ctx.createGain();
    o.type = "triangle"; o.frequency.setValueAtTime(200, t); o.frequency.exponentialRampToValueAtTime(140, t + 0.08);
    env(og, t, 0.3 * v, 0.002, 0.1);
    o.connect(og); route(og); o.start(t); o.stop(t + 0.15);
  }
  function clap(t, v = 1) {
    const bp = ctx.createBiquadFilter(), g = ctx.createGain();
    bp.type = "bandpass"; bp.frequency.value = 1300; bp.Q.value = 0.9;
    g.gain.setValueAtTime(0.0001, t);
    [0, 0.011, 0.022].forEach((o) => { g.gain.setValueAtTime(0.5 * v, t + o); g.gain.exponentialRampToValueAtTime(0.05, t + o + 0.009); });
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.2);
    const n = noise(t, 0.22); n.connect(bp); bp.connect(g); route(g, 0.4);
  }
  function hat(t, v = 1, open = false) {
    const n = noise(t, open ? 0.3 : 0.06), hp = ctx.createBiquadFilter(), g = ctx.createGain();
    hp.type = "highpass"; hp.frequency.value = 7500;
    env(g, t, 0.16 * v, 0.001, open ? 0.22 : 0.035);
    n.connect(hp); hp.connect(g); route(g, 0.1);
  }
  function shaker(t, v = 1) {
    const n = noise(t, 0.08), bp = ctx.createBiquadFilter(), g = ctx.createGain();
    bp.type = "bandpass"; bp.frequency.value = 6000; bp.Q.value = 1.5;
    env(g, t, 0.09 * v, 0.012, 0.05);
    n.connect(bp); bp.connect(g); route(g);
  }
  function rim(t, v = 1) {
    const o = ctx.createOscillator(), bp = ctx.createBiquadFilter(), g = ctx.createGain();
    o.type = "square"; o.frequency.value = 1700;
    bp.type = "bandpass"; bp.frequency.value = 1900; bp.Q.value = 4;
    env(g, t, 0.28 * v, 0.001, 0.045);
    o.connect(bp); bp.connect(g); route(g, 0.3); o.start(t); o.stop(t + 0.08);
    const n = noise(t, 0.12), hp = ctx.createBiquadFilter(), ng = ctx.createGain();
    hp.type = "highpass"; hp.frequency.value = 2500; env(ng, t, 0.22 * v, 0.001, 0.09);
    n.connect(hp); hp.connect(ng); route(ng, 0.35);
  }
  function crackle(t) { // chasquido de vinilo
    const n = noise(t, 0.02), hp = ctx.createBiquadFilter(), g = ctx.createGain();
    hp.type = "highpass"; hp.frequency.value = 3000;
    env(g, t, 0.05 + Math.random() * 0.05, 0.001, 0.012);
    n.connect(hp); hp.connect(g); route(g);
  }
  function bassSynth(t, midi, dur, v = 1) {
    const o = ctx.createOscillator(), f = ctx.createBiquadFilter(), g = ctx.createGain();
    o.type = "sawtooth"; o.frequency.value = mtof(midi);
    f.type = "lowpass"; f.Q.value = 6;
    f.frequency.setValueAtTime(1400, t); f.frequency.exponentialRampToValueAtTime(220, t + 0.16);
    env(g, t, 0.36 * v, 0.005, Math.max(0.08, dur - 0.02));
    o.connect(f); f.connect(g); route(g); o.start(t); o.stop(t + dur + 0.05);
  }
  let shaperCurve = null;
  function bass808(t, midi, dur, v = 1, glideFrom = null, drive = 2.2) {
    const o = ctx.createOscillator(), sh = ctx.createWaveShaper(), g = ctx.createGain();
    o.type = "sine";
    if (glideFrom != null) { o.frequency.setValueAtTime(mtof(glideFrom), t); o.frequency.exponentialRampToValueAtTime(mtof(midi), t + 0.07); }
    else o.frequency.value = mtof(midi);
    if (!shaperCurve) { shaperCurve = new Float32Array(256); for (let i = 0; i < 256; i++) shaperCurve[i] = Math.tanh(drive * (i / 128 - 1)); }
    sh.curve = shaperCurve;
    env(g, t, 0.55 * v, 0.004, dur);
    o.connect(sh); sh.connect(g); route(g); o.start(t); o.stop(t + dur + 0.1);
  }
  function pad(t, notes, dur, v = 1) {
    const f = ctx.createBiquadFilter(), g = ctx.createGain();
    f.type = "lowpass"; f.frequency.setValueAtTime(700, t); f.frequency.linearRampToValueAtTime(1700, t + dur * 0.6);
    g.gain.setValueAtTime(0.0001, t);
    g.gain.linearRampToValueAtTime(0.07 * v, t + 0.45);
    g.gain.setValueAtTime(0.07 * v, t + dur - 0.3);
    g.gain.linearRampToValueAtTime(0.0001, t + dur + 0.25);
    f.connect(g); route(g, 0.6);
    notes.forEach((m) => [-8, 8].forEach((cents) => {
      const o = ctx.createOscillator(); o.type = "sawtooth"; o.frequency.value = mtof(m); o.detune.value = cents;
      o.connect(f); o.start(t); o.stop(t + dur + 0.3);
    }));
  }
  function pluck(t, midi, v = 1, type = "square", echo = 0.35) {
    const o = ctx.createOscillator(), f = ctx.createBiquadFilter(), g = ctx.createGain();
    o.type = type; o.frequency.value = mtof(midi);
    f.type = "lowpass"; f.frequency.setValueAtTime(3200, t); f.frequency.exponentialRampToValueAtTime(500, t + 0.18);
    env(g, t, 0.1 * v, 0.003, 0.22);
    o.connect(f); f.connect(g); route(g, 0.25, echo); o.start(t); o.stop(t + 0.3);
  }
  function marimba(t, midi, v = 1) {
    [[1, 0.17], [4, 0.04]].forEach(([mul, amp]) => {
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.type = "sine"; o.frequency.value = mtof(midi) * mul;
      env(g, t, amp * v, 0.002, mul === 1 ? 0.42 : 0.08);
      o.connect(g); route(g, 0.3, 0.18); o.start(t); o.stop(t + 0.5);
    });
  }
  function keys(t, midi, dur, v = 1) { // piano eléctrico suave
    const g = ctx.createGain(), f = ctx.createBiquadFilter();
    f.type = "lowpass"; f.frequency.value = 2400;
    env(g, t, 0.075 * v, 0.008, dur);
    f.connect(g); route(g, 0.4, 0.12);
    [["sine", 1, 1], ["triangle", 2, 0.25]].forEach(([type, mul, amp]) => {
      const o = ctx.createOscillator(), og = ctx.createGain();
      o.type = type; o.frequency.value = mtof(midi) * mul; og.gain.value = amp;
      o.connect(og); og.connect(f); o.start(t); o.stop(t + dur + 0.1);
    });
  }
  function staticBurst(dur = 0.55) {
    const t = ctx.currentTime, n = noise(t, dur), bp = ctx.createBiquadFilter(), g = ctx.createGain();
    bp.type = "bandpass"; bp.Q.value = 0.7;
    bp.frequency.setValueAtTime(600, t); bp.frequency.exponentialRampToValueAtTime(4200, t + dur * 0.5); bp.frequency.exponentialRampToValueAtTime(1200, t + dur);
    g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(0.22 * Math.max(0.2, volume), t + 0.04);
    g.gain.setValueAtTime(0.22 * Math.max(0.2, volume), t + dur - 0.12); g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    n.connect(bp); bp.connect(g); g.connect(ctx.destination);
  }

  // ---------- Composición (emisoras integradas) ----------
  function newSong() {
    const st = byId(current);
    const r = rng((Math.random() * 1e9) | 0);
    const prog = pick(r, st.progs);
    const shift = pick(r, [0, 0, 2, -2, 3]);
    const density = { synth: 0.42, latin: 0.5, chill: 0.3, turbo: 0.45 }[st.style];
    const motif = Array.from({ length: 16 }, () => (r() < density ? pick(r, st.scale) + 12 * pick(r, [0, 0, 1]) : null));
    song = { st, r, prog: prog.map(([root, q]) => [root + shift, q]), motif, title: pick(r, st.titles), bars: 16 };
    bar = 0;
    renderNow();
  }

  function scheduleStep(t, s) {
    const { st, prog, motif, r } = song;
    const [root, q] = prog[Math.floor(bar / 2) % prog.length];
    const part = bar < 2 ? "intro" : bar >= 12 && bar < 14 ? "break" : "full";
    const sp = 60 / st.bpm / 4;
    const m = motif[(bar % 2) * 8 + Math.floor(s / 2)];

    if (st.style === "synth") {
      if (part === "full" && s % 4 === 0) kick(t);
      if (part !== "intro" && (s === 4 || s === 12)) { snare(t); clap(t, 0.6); }
      if (s % 2 === 1) hat(t, part === "intro" ? 0.5 : 0.8);
      if (s % 4 === 2 && part === "full") hat(t, 0.7, true);
      if (s === 0 && bar % 2 === 0) pad(t, q.map((x) => root + 24 + x).concat(root + 36), sp * 32);
      if (part !== "intro" && s % 2 === 0) bassSynth(t, root + (s % 4 === 2 ? 12 : 0), sp * 1.8);
      if (part === "full") { const arp = [0, q[1], 7, 12, 7, q[1], 12, 19]; pluck(t, root + 36 + arp[s % arp.length], 0.85, "square", 0.3); }
      if (s % 2 === 0 && m != null && bar >= 4 && part !== "break" && r() > 0.12) pluck(t, root + 48 + m, 1.1, "sawtooth", 0.45);
    } else if (st.style === "latin") {
      if (part !== "intro" && s % 4 === 0) kick(t, 0.9);
      if (part !== "intro" && (s === 3 || s === 6 || s === 11 || s === 14)) rim(t, s === 6 || s === 14 ? 1 : 0.8);
      shaker(t, s % 2 === 0 ? 0.9 : 0.55);
      if (s % 4 === 2) hat(t, 0.55);
      if (part !== "break") {
        if (s === 0) bass808(t, root, sp * 5);
        if (s === 6) bass808(t, root, sp * 2, 0.9);
        if (s === 8) bass808(t, root + 7, sp * 3, 0.9, root);
        if (s === 11) bass808(t, root + 12, sp * 3, 0.85);
      }
      if (s === 2 || s === 10) q.forEach((x) => pluck(t, root + 36 + x, 0.75, "triangle", 0.15));
      if (s === 0 && bar % 2 === 0) pad(t, q.map((x) => root + 24 + x), sp * 32, 0.6);
      if (s % 2 === 0 && m != null && part !== "intro" && r() > 0.1) marimba(t, root + 48 + m);
    } else if (st.style === "chill") {
      const swing = s % 2 === 1 ? sp * 0.18 : 0;
      if (part !== "intro" && (s === 0 || s === 10)) kick(t, 0.7);
      if (part !== "intro" && (s === 4 || s === 12)) { rim(t, 0.55); snare(t, 0.25); }
      hat(t + swing, s % 2 === 0 ? 0.35 : 0.2);
      if (part !== "break" && part !== "intro") {
        if (s === 0) bass808(t, root, sp * 6, 0.5);
        if (s === 7) bass808(t, root + 7, sp * 3, 0.42);
        if (s === 10) bass808(t, root, sp * 4, 0.45);
      }
      if (s === 0 || (s === 8 && bar % 2 === 1)) q.forEach((x) => keys(t, root + 36 + x, sp * 7, 0.9));
      if (s % 4 === 0 && m != null && part === "full" && r() > 0.25) keys(t + swing, root + 48 + m, sp * 3, 1.3);
      if (r() < 0.22) crackle(t + r() * sp);
    } else if (st.style === "turbo") {
      if (part !== "intro" && s % 4 === 0) kick(t, 1);
      if (part !== "intro" && (s === 4 || s === 12)) clap(t, 0.9);
      if (s % 4 === 2) hat(t, 0.8, true);
      else hat(t, s % 2 === 1 ? 0.45 : 0.3);
      if (part !== "break") {
        if (s % 4 === 2) bassSynth(t, root + 12, sp * 1.4, 1);
        if (s % 4 === 0 && part !== "intro") bassSynth(t, root, sp * 0.8, 0.6);
      }
      if (s === 0 && bar % 4 === 0) pad(t, q.map((x) => root + 24 + x), sp * 64, 0.5);
      if (part === "full") { const arp = [0, 7, 12, q[1] + 12, 19, 12, 7, q[1]]; pluck(t, root + 36 + arp[s % 8], 0.75, "sawtooth", 0.25); }
      if (s % 2 === 0 && m != null && bar >= 4 && part !== "break" && r() > 0.15) pluck(t, root + 48 + m, 1.2, "square", 0.4);
    }
  }

  function scheduler() {
    const sp = 60 / song.st.bpm / 4;
    while (nextTime < ctx.currentTime + 0.14) {
      scheduleStep(nextTime, step);
      nextTime += sp;
      step = (step + 1) % 16;
      if (step === 0) {
        bar++;
        if (bar >= song.bars) {
          if (wantsRotate()) { clearInterval(timer); timer = null; rotate(); return; }
          newSong();
        }
      }
    }
  }

  function startClock() {
    if (!song || song.st !== byId(current)) newSong();
    delayNode.delayTime.value = (60 / byId(current).bpm) * 0.75;
    nextTime = ctx.currentTime + 0.08; step = 0;
    clearInterval(timer); timer = setInterval(scheduler, 25);
  }

  // ---------- Canciones propias ----------
  const cleanName = (n) => n.replace(/\.[a-z0-9]{2,5}$/i, "").replace(/[_]+/g, " ").trim() || "Canción";
  function playCustom(st) {
    if (!st.files.length) { song = { title: "Sin canciones" }; renderNow(); return; }
    let i = Math.floor(Math.random() * st.files.length);
    if (st.files.length > 1 && i === lastFile) i = (i + 1) % st.files.length;
    lastFile = i;
    const f = st.files[i];
    if (playerUrl) URL.revokeObjectURL(playerUrl);
    playerUrl = URL.createObjectURL(f.blob);
    player.src = playerUrl;
    player.play().catch(() => {});
    song = { title: cleanName(f.name), custom: true };
    renderNow();
  }
  function onSongEnd() {
    if (!playing) return;
    if (wantsRotate()) rotate();
    else if (byId(current)?.custom) playCustom(byId(current));
  }

  // ---------- Control de reproducción ----------
  function stopCurrent() {
    clearInterval(timer); timer = null;
    if (player) player.pause();
  }
  function startCurrent() {
    const st = byId(current);
    if (!st) return;
    if (st.custom) playCustom(st);
    else startClock();
  }
  const enabledList = () => stations.filter((s) => enabled.has(s.id));
  const wantsRotate = () => shuffle && enabledList().length > 1;
  function rotate() {
    const others = enabledList().filter((s) => s.id !== current);
    if (others.length) tune(others[Math.floor(Math.random() * others.length)].id, true);
  }

  function targetVol() { return playing ? volume * (ducked ? 0.18 : 1) : 0; }
  function applyVol(time = 0.4) {
    if (!ctx) return;
    out.gain.cancelScheduledValues(ctx.currentTime);
    out.gain.setTargetAtTime(Math.max(0.0001, targetVol()), ctx.currentTime, time / 3);
  }

  async function togglePlay() {
    if (!ctx) buildGraph();
    if (ctx.state === "suspended") await ctx.resume();
    playing = !playing;
    if (playing) {
      if (!enabled.has(current)) current = enabledList()[0].id;
      const st = byId(current);
      if (st.custom && player.src && song && song.custom) player.play().catch(() => {});
      else startCurrent();
      staticBurst(0.35);
      window.dispatchEvent(new Event("pageradio:play")); // p. ej. pausa Spotify
    } else {
      setTimeout(() => { if (!playing) stopCurrent(); }, 600);
    }
    applyVol(playing ? 1.2 : 0.4);
    renderNow();
  }

  function tune(id, auto = false) {
    if ((id === current && !auto) || switching || !byId(id)) return;
    store.set("current", id);
    if (!playing) { current = id; song = null; renderAll(); return; }
    switching = true;
    out.gain.cancelScheduledValues(ctx.currentTime);
    out.gain.setTargetAtTime(0.0001, ctx.currentTime, 0.05);
    staticBurst(0.6);
    setTimeout(() => {
      stopCurrent();
      current = id; song = null; lastFile = -1;
      startCurrent(); applyVol(0.6); switching = false; renderAll();
    }, 450);
  }

  // ---------- Interfaz ----------
  const $ = (id) => document.getElementById(id);
  const ui = {
    box: $("radio"), play: $("radio-play"), icon: $("radio-icon"), freq: $("radio-freq"), track: $("radio-track"),
    min: $("radio-min"), vol: $("radio-vol"), viz: $("radio-viz"), list: $("radio-stations"),
    filterBtn: $("radio-filter-btn"), filter: $("radio-filter"), filterList: $("radio-filter-list"), shuffle: $("radio-shuffle"),
    newName: $("radio-new-name"), newFiles: $("radio-new-files"), newFilesLbl: $("radio-new-files-lbl"), create: $("radio-new-create"), msg: $("radio-msg"),
  };
  if (!ui.box) return;
  const ICON_PLAY = '<path d="M8 5v14l11-7z"/>', ICON_PAUSE = '<path d="M6 5h4v14H6zM14 5h4v14h-4z"/>';
  const el = (tag, props = {}, kids = []) => { const n = document.createElement(tag); Object.assign(n, props); kids.forEach((k) => n.append(k)); return n; };
  const saveEnabled = () => store.set("enabled", [...enabled]);
  let msgTimer = null;
  function say(text) { ui.msg.textContent = text; clearTimeout(msgTimer); msgTimer = setTimeout(() => { ui.msg.textContent = ""; }, 4000); }

  function renderNow() {
    const st = byId(current) || stations[0];
    ui.freq.textContent = playing ? st.name : "Radio apagada";
    ui.track.textContent = playing && song ? `Ahora suena: ${song.title}` : `Pulsa ▶ para sintonizar ${st.name}`;
    ui.icon.innerHTML = playing ? ICON_PAUSE : ICON_PLAY;
    ui.play.setAttribute("aria-label", playing ? "Apagar la radio" : "Encender la radio");
    ui.box.style.setProperty("--st", st.color);
  }

  function renderStations() {
    ui.list.replaceChildren(...enabledList().map((st) => {
      const b = el("button", { type: "button", className: "radio-st" + (st.id === current ? " on" : "") }, [
        el("b", { textContent: st.name }),
        el("small", { textContent: st.custom ? `Tus canciones · ${st.files.length}` : st.genre }),
      ]);
      b.style.setProperty("--st", st.color);
      b.setAttribute("aria-pressed", String(st.id === current));
      b.addEventListener("click", () => tune(st.id));
      return b;
    }));
  }

  function renderFilter() {
    ui.filterList.replaceChildren(...stations.map((st) => {
      const cb = el("input", { type: "checkbox", checked: enabled.has(st.id) });
      cb.addEventListener("change", () => {
        if (!cb.checked && enabled.size === 1) { cb.checked = true; say("Deja al menos una emisora activada."); return; }
        if (cb.checked) enabled.add(st.id); else enabled.delete(st.id);
        saveEnabled();
        if (!enabled.has(current)) tune(enabledList()[0].id);
        renderAll();
      });
      const row = el("div", { className: "radio-frow" }, [
        el("label", {}, [cb, el("span", { className: "radio-dot" }), el("span", { textContent: st.name }), el("small", { textContent: st.custom ? ` · ${st.files.length} canciones` : ` · ${st.genre}` })]),
      ]);
      row.style.setProperty("--st", st.color);
      const only = el("button", { type: "button", className: "radio-only", textContent: "Solo esta", title: `Escuchar solo ${st.name}` });
      only.addEventListener("click", () => {
        enabled = new Set([st.id]); saveEnabled();
        tune(st.id); renderAll(); say(`Ahora solo suena ${st.name}.`);
      });
      row.append(only);
      if (st.custom) {
        const del = el("button", { type: "button", className: "radio-del", textContent: "✕", title: `Borrar ${st.name}` });
        del.setAttribute("aria-label", `Borrar la emisora ${st.name}`);
        del.addEventListener("click", async () => {
          if (!confirm(`¿Borrar la emisora «${st.name}»? Sus canciones solo se borran de este navegador.`)) return;
          await idbWrite((os) => os.delete(st.id));
          stations = stations.filter((s) => s.id !== st.id);
          enabled.delete(st.id);
          if (!enabled.size) enabled.add(BUILTIN[0].id);
          saveEnabled();
          if (current === st.id) tune(enabledList()[0].id, true);
          renderAll(); say(`Emisora «${st.name}» borrada.`);
        });
        row.append(del);
      }
      return row;
    }));
    ui.shuffle.checked = shuffle;
  }

  function renderAll() { renderNow(); renderStations(); renderFilter(); }

  // Eventos
  ui.play.addEventListener("click", togglePlay);
  ui.vol.value = Math.round(volume * 100);
  ui.vol.addEventListener("input", () => { volume = ui.vol.value / 100; store.set("vol", volume); applyVol(0.1); });
  ui.shuffle.addEventListener("change", () => {
    shuffle = ui.shuffle.checked; store.set("shuffle", shuffle);
    say(shuffle ? (enabledList().length > 1 ? "Mezclando: cambia de emisora al acabar cada canción." : "Activa más de una emisora para mezclar.") : "Mezcla desactivada.");
  });
  ui.filterBtn.addEventListener("click", () => {
    const open = ui.filter.hidden;
    ui.filter.hidden = !open;
    ui.filterBtn.setAttribute("aria-expanded", String(open));
  });
  ui.newFiles.addEventListener("change", () => {
    const n = [...ui.newFiles.files].filter((f) => f.type.startsWith("audio/") || /\.(mp3|ogg|wav|m4a|aac|flac|opus|webm)$/i.test(f.name)).length;
    ui.newFilesLbl.textContent = n ? `${n} canción(es) elegida(s)` : "Elegir canciones de tu PC";
  });
  ui.create.addEventListener("click", async () => {
    const files = [...ui.newFiles.files].filter((f) => f.type.startsWith("audio/") || /\.(mp3|ogg|wav|m4a|aac|flac|opus|webm)$/i.test(f.name)).slice(0, 300);
    if (!files.length) { say("Elige al menos una canción (mp3, ogg, wav, m4a…)."); return; }
    const name = (ui.newName.value.trim() || "Mi emisora").slice(0, 28);
    const customCount = stations.filter((s) => s.custom).length;
    const st = { id: "c" + Date.now(), name, custom: true, color: CUSTOM_COLORS[customCount % CUSTOM_COLORS.length], files: files.map((f) => ({ name: f.name, blob: f })) };
    const saved = await idbWrite((os) => os.put(st));
    stations.push(st); enabled.add(st.id); saveEnabled();
    ui.newName.value = ""; ui.newFiles.value = ""; ui.newFilesLbl.textContent = "Elegir canciones de tu PC";
    renderAll();
    say(saved ? `Emisora «${name}» creada con ${files.length} canción(es). Se queda guardada en este navegador.` : `Emisora «${name}» creada solo para esta visita (tu navegador no permite guardarla).`);
    tune(st.id);
  });
  const setMin = (m) => {
    ui.box.classList.toggle("min", m);
    ui.min.textContent = m ? "▴" : "▾";
    ui.min.setAttribute("aria-expanded", String(!m));
    ui.min.setAttribute("aria-label", m ? "Abrir la radio" : "Minimizar la radio");
  };
  setMin(store.get("min", window.innerWidth < 640));
  ui.min.addEventListener("click", () => { const m = !ui.box.classList.contains("min"); setMin(m); store.set("min", m); });

  // Arranque: limpia el filtro y carga las emisoras propias guardadas
  function normalize() {
    enabled = new Set([...enabled].filter((id) => byId(id)));
    if (!enabled.size) BUILTIN.forEach((s) => enabled.add(s.id));
    if (!byId(current) || !enabled.has(current)) current = enabledList()[0].id;
  }
  normalize(); renderAll();
  idbAll().then((saved) => {
    saved.filter((s) => s && s.id && Array.isArray(s.files)).forEach((s) => stations.push({ ...s, custom: true }));
    enabled = new Set(store.get("enabled", BUILTIN.map((s) => s.id)));
    normalize(); renderAll();
  });

  // Ecualizador animado
  const c2d = ui.viz.getContext("2d");
  let bins = null;
  function draw(now) {
    const W = ui.viz.width, H = ui.viz.height, N = 28, gap = 4, bw = (W - gap * (N - 1)) / N;
    c2d.clearRect(0, 0, W, H);
    if (analyser && playing) { bins = bins || new Uint8Array(analyser.frequencyBinCount); analyser.getByteFrequencyData(bins); }
    const grad = c2d.createLinearGradient(0, H, 0, 0);
    grad.addColorStop(0, (byId(current) || stations[0]).color);
    grad.addColorStop(1, "#ffd166");
    c2d.fillStyle = grad;
    for (let i = 0; i < N; i++) {
      const v = analyser && playing
        ? bins[Math.min(bins.length - 1, Math.floor(Math.pow(i / N, 1.6) * bins.length * 0.85) + 1)] / 255
        : 0.06 + 0.04 * Math.sin(now / 600 + i * 0.5);
      const h = Math.max(3, v * H);
      c2d.globalAlpha = playing ? 1 : 0.4;
      c2d.fillRect(i * (bw + gap), H - h, bw, h);
    }
    requestAnimationFrame(draw);
  }
  requestAnimationFrame(draw);

  window.PageRadio = {
    duck(on) { ducked = on; applyVol(0.5); },
    stop() { if (playing) togglePlay(); },
    get playing() { return playing; },
    get current() { return current; },
  };
})();
