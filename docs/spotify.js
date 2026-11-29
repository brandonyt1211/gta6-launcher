/*
 * Zona Spotify: reproduce playlists de GTA VI con el reproductor OFICIAL
 * de Spotify (iFrame API). La página no aloja ninguna canción: todo lo
 * sirve Spotify. El reproductor solo se carga cuando el visitante lo pide.
 */
(() => {
  "use strict";

  const PLAYLISTS = [
    { uri: "spotify:playlist:37i9dQZF1DXbPiTvBXRA4K", name: "Cocoteo FM", note: "Reguetón y música latina", tag: "Oficial Spotify", color: "#ff2e88" },
    { uri: "spotify:playlist:37i9dQZF1DWW3zGGXBB1qW", name: "Flash FM", note: "Pop de los 80", tag: "Oficial Spotify", color: "#ffd166" },
    { uri: "spotify:playlist:37i9dQZF1DXcGCMmxwmtXk", name: "AfroBank FM", note: "Afrobeats", tag: "Oficial Spotify", color: "#2ee59d" },
    { uri: "spotify:playlist:37i9dQZF1DXcsfnAtkn9GL", name: "Dirty South Classics", note: "Rap del sur", tag: "Oficial Spotify", color: "#ff9a3d" },
    { uri: "spotify:playlist:37i9dQZF1DX6wHAaQgEaql", name: "Back Country Radio", note: "Country", tag: "Oficial Spotify", color: "#c58bff" },
    { uri: "spotify:playlist:37i9dQZF1DWSl1fPFVnb1Q", name: "Circoloco Records Radio", note: "Electrónica", tag: "Oficial Spotify", color: "#19e3d1" },
    { uri: "spotify:album:2O7j5mKjiyJRLNUo4RZKzs", name: "GTA VI: The Album", note: "Deluxe · 57 canciones", tag: "Álbum oficial", color: "#ff6b9e" },
    { uri: "spotify:playlist:37i9dQZF1DX6RSJAsEDz7H", name: "Grand Theft Auto Official Playlist", note: "80 canciones", tag: "Spotify", color: "#6ec3ff" },
    { uri: "spotify:playlist:6cCe3zV0ydtAVOKwqzVGsP", name: "Todas las emisoras", note: "Incluye La Ola y más", tag: "Hecha por fans", color: "#9b86b3" },
  ];

  const $ = (id) => document.getElementById(id);
  const ui = {
    chips: $("sp-chips"), slot: $("sp-slot"), start: $("sp-start"), form: $("sp-form"), input: $("sp-input"),
    now: $("sp-now"), msg: $("sp-msg"), placeholder: $("sp-placeholder"),
  };
  if (!ui.chips) return;
  const store = {
    get(k, d) { try { const v = localStorage.getItem("spotify." + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem("spotify." + k, JSON.stringify(v)); } catch { /* sin almacenamiento */ } },
  };

  let current = store.get("uri", PLAYLISTS[0].uri);
  let controller = null, apiLoading = false, pendingUri = null, spPlaying = false;

  // ---------- Enlaces pegados por el visitante ----------
  function parseSpotify(text) {
    const t = (text || "").trim();
    let m = t.match(/^spotify:(playlist|album|track|artist|show|episode):([A-Za-z0-9]{22})$/);
    if (m) return `spotify:${m[1]}:${m[2]}`;
    m = t.match(/open\.spotify\.com\/(?:intl-[a-z-]+\/)?(?:embed\/)?(playlist|album|track|artist|show|episode)\/([A-Za-z0-9]{22})/);
    return m ? `spotify:${m[1]}:${m[2]}` : null;
  }

  function say(text, ok = true) {
    ui.msg.textContent = text;
    ui.msg.classList.toggle("bad", !ok);
  }

  // ---------- Chips de emisoras (filtro: eliges una y solo suena esa) ----------
  function renderChips() {
    ui.chips.replaceChildren(...PLAYLISTS.map((p) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "sp-chip" + (p.uri === current ? " on" : "");
      b.style.setProperty("--c", p.color);
      b.setAttribute("aria-pressed", String(p.uri === current));
      const name = document.createElement("b"); name.textContent = p.name;
      const note = document.createElement("small"); note.textContent = p.note;
      const tag = document.createElement("span"); tag.className = "sp-tag"; tag.textContent = p.tag;
      b.append(tag, name, note);
      b.addEventListener("click", () => select(p.uri));
      return b;
    }));
    const p = PLAYLISTS.find((x) => x.uri === current);
    ui.now.textContent = p ? `Emisora elegida: ${p.name}` : "Emisora elegida: tu enlace de Spotify";
  }

  function select(uri) {
    current = uri;
    store.set("uri", uri);
    renderChips();
    if (controller) controller.loadUri(uri);
    else loadPlayer(uri);
    say("");
  }

  // ---------- Reproductor oficial de Spotify (iFrame API) ----------
  function loadPlayer(uri) {
    pendingUri = uri;
    if (apiLoading) return;
    apiLoading = true;
    store.set("enabled", true);
    ui.placeholder.hidden = true;
    ui.slot.hidden = false;
    window.onSpotifyIframeApiReady = (IFrameAPI) => {
      const host = document.createElement("div");
      ui.slot.replaceChildren(host);
      IFrameAPI.createController(host, { uri: pendingUri, width: "100%", height: 380 }, (ctrl) => {
        controller = ctrl;
        ctrl.addListener("playback_update", (e) => {
          const playingNow = e && e.data && e.data.isPaused === false;
          if (playingNow && !spPlaying && window.PageRadio && window.PageRadio.playing) window.PageRadio.stop();
          spPlaying = playingNow;
        });
        if (pendingUri !== current) ctrl.loadUri(current);
      });
    };
    const s = document.createElement("script");
    s.src = "https://open.spotify.com/embed/iframe-api/v1";
    s.async = true;
    s.onerror = () => {
      apiLoading = false;
      ui.placeholder.hidden = false; ui.slot.hidden = true;
      say("No se pudo cargar Spotify. Revisa tu conexión o si un bloqueador lo impide.", false);
    };
    document.head.append(s);
  }

  // Si se enciende la radio de la página, pausa Spotify
  window.addEventListener("pageradio:play", () => { if (controller && spPlaying) controller.pause(); });

  ui.start.addEventListener("click", () => loadPlayer(current));
  ui.form.addEventListener("submit", (e) => {
    e.preventDefault();
    const uri = parseSpotify(ui.input.value);
    if (!uri) { say("Pega un enlace de Spotify válido, por ejemplo https://open.spotify.com/playlist/…", false); return; }
    ui.input.value = "";
    select(uri);
    say("¡Listo! Sonando tu enlace de Spotify.");
  });

  renderChips();
  // Si el visitante ya activó Spotify en otra visita, se carga al acercarse a la sección
  if (store.get("enabled", false)) {
    new IntersectionObserver((en, obs) => {
      if (en.some((x) => x.isIntersecting)) { loadPlayer(current); obs.disconnect(); }
    }, { rootMargin: "300px" }).observe(document.getElementById("spotify"));
  }
})();
