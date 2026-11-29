/*
 * Radio de la página · música ORIGINAL compuesta en vivo con Web Audio.
 * No usa ningún archivo de audio ni canciones de terceros: batería, bajo,
 * acordes y melodías se generan con osciladores y ruido en el navegador.
 */
(() => {
  "use strict";

  // ---------- Utilidades ----------
  const mtof = (m) => 440 * Math.pow(2, (m - 69) / 12);
  function rng(seed) { // mulberry32: aleatorio reproducible por canción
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

  // ---------- Emisoras (todo original) ----------
  const MIN = [0, 3, 7], MAJ = [0, 4, 7];
  const STATIONS = [
    {
      name: "Neón 104.5", style: "synth", bpm: 100,
      titles: ["Atardecer en Neón", "Autopista Rosa", "Palmeras Digitales", "Faros de Medianoche", "Cromo y Coral", "Última Ola", "Cielo Magenta", "Kilómetro 80"],
      progs: [
        [[45, MIN], [41, MAJ], [48, MAJ], [43, MAJ]], // Am F C G
        [[45, MIN], [43, MAJ], [41, MAJ], [43, MAJ]], // Am G F G
        [[50, MIN], [46, MAJ], [41, MAJ], [48, MAJ]], // Dm Bb F C
        [[40, MIN], [48, MAJ], [43, MAJ], [50, MAJ]], // Em C G D
      ],
      scale: [0, 2, 3, 5, 7, 8, 10],
    },
    {
      name: "Marea 98.7", style: "latin", bpm: 94,
      titles: ["Brisa de Malecón", "Calle Coral", "Sol de Medianoche", "Marea Alta", "Baila en la Arena", "Noche Tropical", "Coco y Limón", "Puerto Azul"],
      progs: [
        [[38, MIN], [46, MAJ], [41, MAJ], [36, MAJ]], // Dm Bb F C
        [[45, MIN], [41, MAJ], [36, MAJ], [43, MAJ]], // Am F C G
        [[40, MIN], [36, MAJ], [43, MAJ], [38, MAJ]], // Em C G D
      ],
      scale: [0, 3, 5, 7, 10],
    },
  ];

  // ---------- Motor de audio ----------
  let ctx, out, musicBus, verbSend, delaySend, analyser, noiseBuf;
  let station = store.get("station", 0) % STATIONS.length;
  let volume = store.get("vol", 0.6);
  let playing = false, ducked = false, switching = false;
  let timer = null, nextTime = 0, step = 0, bar = 0, song = null;

  function buildGraph() {
    ctx = new (window.AudioContext || window.webkitAudioContext)();
    out = ctx.createGain(); out.gain.value = 0;
    const comp = ctx.createDynamicsCompressor();
    comp.threshold.value = -14; comp.ratio.value = 4; comp.attack.value = 0.005; comp.release.value = 0.2;
    analyser = ctx.createAnalyser(); analyser.fftSize = 128; analyser.smoothingTimeConstant = 0.78;
    musicBus = ctx.createGain(); musicBus.gain.value = 0.9;
    musicBus.connect(comp); comp.connect(out); out.connect(analyser); analyser.connect(ctx.destination);

    // Reverb con respuesta al impulso generada (ruido que decae)
    const len = ctx.sampleRate * 2.2, ir = ctx.createBuffer(2, len, ctx.sampleRate);
    for (let c = 0; c < 2; c++) {
      const d = ir.getChannelData(c);
      for (let i = 0; i < len; i++) d[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / len, 3);
    }
    const verb = ctx.createConvolver(); verb.buffer = ir;
    verbSend = ctx.createGain(); verbSend.gain.value = 0.32;
    verbSend.connect(verb); verb.connect(comp);

    // Eco con realimentación
    const dl = ctx.createDelay(1.5), fb = ctx.createGain(), dOut = ctx.createGain();
    fb.gain.value = 0.38; dOut.gain.value = 0.32;
    delaySend = ctx.createGain(); delaySend.gain.value = 1;
    delaySend.connect(dl); dl.connect(fb); fb.connect(dl); dl.connect(dOut); dOut.connect(comp);
    delaySend._delay = dl;

    noiseBuf = ctx.createBuffer(1, ctx.sampleRate, ctx.sampleRate);
    const nd = noiseBuf.getChannelData(0);
    for (let i = 0; i < nd.length; i++) nd[i] = Math.random() * 2 - 1;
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
  function bassSynth(t, midi, dur, v = 1) {
    const o = ctx.createOscillator(), f = ctx.createBiquadFilter(), g = ctx.createGain();
    o.type = "sawtooth"; o.frequency.value = mtof(midi);
    f.type = "lowpass"; f.Q.value = 6;
    f.frequency.setValueAtTime(1400, t); f.frequency.exponentialRampToValueAtTime(220, t + 0.16);
    env(g, t, 0.36 * v, 0.005, Math.max(0.08, dur - 0.02));
    o.connect(f); f.connect(g); route(g); o.start(t); o.stop(t + dur + 0.05);
  }
  function bass808(t, midi, dur, v = 1, glideFrom = null) {
    const o = ctx.createOscillator(), sh = ctx.createWaveShaper(), g = ctx.createGain();
    o.type = "sine";
    if (glideFrom != null) { o.frequency.setValueAtTime(mtof(glideFrom), t); o.frequency.exponentialRampToValueAtTime(mtof(midi), t + 0.07); }
    else o.frequency.value = mtof(midi);
    const curve = new Float32Array(256);
    for (let i = 0; i < 256; i++) { const x = i / 128 - 1; curve[i] = Math.tanh(2.2 * x); }
    sh.curve = curve;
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
  function staticBurst(dur = 0.55) { // ruido de dial al cambiar de emisora
    const t = ctx.currentTime, n = noise(t, dur), bp = ctx.createBiquadFilter(), g = ctx.createGain();
    bp.type = "bandpass"; bp.Q.value = 0.7;
    bp.frequency.setValueAtTime(600, t); bp.frequency.exponentialRampToValueAtTime(4200, t + dur * 0.5); bp.frequency.exponentialRampToValueAtTime(1200, t + dur);
    g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(0.22, t + 0.04);
    g.gain.setValueAtTime(0.22, t + dur - 0.12); g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    n.connect(bp); bp.connect(g); g.connect(out);
  }

  // ---------- Composición ----------
  function newSong() {
    const st = STATIONS[station];
    const r = rng((Math.random() * 1e9) | 0);
    const prog = pick(r, st.progs);
    const shift = pick(r, [0, 0, 2, -2, 3]);
    // Melodía de 2 compases que se repite con variaciones
    const motif = Array.from({ length: 16 }, () => (r() < (st.style === "synth" ? 0.42 : 0.5) ? pick(r, st.scale) + 12 * pick(r, [0, 0, 1]) : null));
    song = { st, r, prog: prog.map(([root, q]) => [root + shift, q]), motif, title: pick(r, st.titles), bars: 16 };
    bar = 0;
    updateNowPlaying();
  }

  function scheduleStep(t, s) {
    const { st, prog, motif, r } = song;
    const [root, q] = prog[Math.floor(bar / 2) % prog.length];
    const part = bar < 2 ? "intro" : bar >= 12 && bar < 14 ? "break" : "full";
    const sp = 60 / st.bpm / 4; // duración de una semicorchea

    if (st.style === "synth") {
      if (part !== "intro" && s % 4 === 0 && part !== "break") kick(t);
      if (part !== "intro" && (s === 4 || s === 12)) { snare(t); clap(t, 0.6); }
      if (s % 2 === 1) hat(t, part === "intro" ? 0.5 : 0.8);
      if (s % 4 === 2 && part === "full") hat(t, 0.7, true);
      if (s === 0 && bar % 2 === 0) pad(t, q.map((x) => root + 24 + x).concat(root + 36), sp * 32);
      if (part !== "intro" && s % 2 === 0) bassSynth(t, root + (s % 4 === 2 ? 12 : 0), sp * 1.8);
      if (part === "full") { // arpegio de 16avos
        const arp = [0, q[1], 7, 12, 7, q[1], 12, 19];
        pluck(t, root + 36 + arp[s % arp.length], 0.85, "square", 0.3);
      }
      const m = motif[(bar % 2) * 8 + Math.floor(s / 2)];
      if (s % 2 === 0 && m != null && bar >= 4 && part !== "break" && r() > 0.12) pluck(t, root + 48 + m, 1.1, "sawtooth", 0.45);
    } else {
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
      if (s === 2 || s === 10) q.forEach((x) => pluck(t, root + 36 + x, 0.75, "triangle", 0.15)); // acorde a contratiempo
      if (s === 0 && bar % 2 === 0) pad(t, q.map((x) => root + 24 + x), sp * 32, 0.6);
      const m = motif[(bar % 2) * 8 + Math.floor(s / 2)];
      if (s % 2 === 0 && m != null && part !== "intro" && r() > 0.1) marimba(t, root + 48 + m);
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
        if (bar >= song.bars) newSong();
      }
    }
  }

  function startClock() {
    if (!song || song.st !== STATIONS[station]) newSong();
    delaySend._delay.delayTime.value = (60 / STATIONS[station].bpm) * 0.75; // eco a corchea con puntillo
    nextTime = ctx.currentTime + 0.08; step = 0;
    clearInterval(timer); timer = setInterval(scheduler, 25);
  }

  function targetVol() { return playing ? volume * (ducked ? 0.18 : 1) : 0; }
  function applyVol(time = 0.4) {
    if (!ctx) return;
    out.gain.cancelScheduledValues(ctx.currentTime);
    out.gain.setTargetAtTime(Math.max(0.0001, targetVol()), ctx.currentTime, time / 3);
  }

  // ---------- Interfaz ----------
  const $ = (id) => document.getElementById(id);
  const ui = { box: $("radio"), play: $("radio-play"), icon: $("radio-icon"), freq: $("radio-freq"), track: $("radio-track"), min: $("radio-min"), vol: $("radio-vol"), viz: $("radio-viz") };
  if (!ui.box) return;
  const stBtns = [...ui.box.querySelectorAll(".radio-st")];
  const ICON_PLAY = '<path d="M8 5v14l11-7z"/>', ICON_PAUSE = '<path d="M6 5h4v14H6zM14 5h4v14h-4z"/>';

  function updateNowPlaying() {
    const st = STATIONS[station];
    stBtns.forEach((b, i) => { b.classList.toggle("on", i === station); b.setAttribute("aria-pressed", i === station); });
    ui.freq.textContent = playing ? st.name : "Radio apagada";
    ui.track.textContent = playing && song ? `Ahora suena: ${song.title}` : `Pulsa ▶ para sintonizar ${st.name}`;
  }

  async function togglePlay() {
    if (!ctx) buildGraph();
    if (ctx.state === "suspended") await ctx.resume();
    playing = !playing;
    if (playing) { startClock(); staticBurst(0.35); }
    else setTimeout(() => { if (!playing) clearInterval(timer); }, 600);
    applyVol(playing ? 1.2 : 0.4);
    ui.icon.innerHTML = playing ? ICON_PAUSE : ICON_PLAY;
    ui.play.setAttribute("aria-label", playing ? "Apagar la radio" : "Encender la radio");
    updateNowPlaying();
  }

  function tune(i) {
    if (i === station || switching) return;
    store.set("station", i);
    if (!playing) { station = i; song = null; updateNowPlaying(); return; }
    switching = true;
    out.gain.setTargetAtTime(0.0001, ctx.currentTime, 0.05);
    staticBurst(0.6);
    setTimeout(() => {
      station = i; song = null; startClock(); applyVol(0.6); switching = false; updateNowPlaying();
    }, 450);
  }

  ui.play.addEventListener("click", togglePlay);
  stBtns.forEach((b) => b.addEventListener("click", () => tune(+b.dataset.st)));
  ui.vol.value = Math.round(volume * 100);
  ui.vol.addEventListener("input", () => { volume = ui.vol.value / 100; store.set("vol", volume); applyVol(0.1); });
  const setMin = (m) => {
    ui.box.classList.toggle("min", m);
    ui.min.textContent = m ? "▴" : "▾";
    ui.min.setAttribute("aria-expanded", String(!m));
    ui.min.setAttribute("aria-label", m ? "Abrir la radio" : "Minimizar la radio");
  };
  setMin(store.get("min", window.innerWidth < 640));
  ui.min.addEventListener("click", () => { const m = !ui.box.classList.contains("min"); setMin(m); store.set("min", m); });
  updateNowPlaying();

  // Ecualizador animado
  const c2d = ui.viz.getContext("2d");
  let bins = null;
  function draw(now) {
    const W = ui.viz.width, H = ui.viz.height, N = 28, gap = 4, bw = (W - gap * (N - 1)) / N;
    c2d.clearRect(0, 0, W, H);
    if (analyser && playing) { bins = bins || new Uint8Array(analyser.frequencyBinCount); analyser.getByteFrequencyData(bins); }
    const grad = c2d.createLinearGradient(0, H, 0, 0);
    grad.addColorStop(0, STATIONS[station].style === "synth" ? "#ff2e88" : "#19e3d1");
    grad.addColorStop(1, "#ffd166");
    c2d.fillStyle = grad;
    for (let i = 0; i < N; i++) {
      let v;
      if (analyser && playing) v = bins[Math.min(bins.length - 1, Math.floor(Math.pow(i / N, 1.6) * bins.length * 0.85) + 1)] / 255;
      else v = 0.06 + 0.04 * Math.sin(now / 600 + i * 0.5);
      const h = Math.max(3, v * H);
      c2d.globalAlpha = playing ? 1 : 0.4;
      c2d.fillRect(i * (bw + gap), H - h, bw, h);
    }
    requestAnimationFrame(draw);
  }
  requestAnimationFrame(draw);

  // API para la página (bajar volumen mientras suena el video)
  window.PageRadio = {
    duck(on) { ducked = on; applyVol(0.5); },
    get playing() { return playing; },
  };
})();
