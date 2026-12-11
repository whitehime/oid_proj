// Konwerter biurowy - logika interfejsu. Bez zewnetrznych bibliotek.
// Wszystkie dane wyswietlane przez textContent (brak wstrzykiwania HTML).
"use strict";

const CSRF = document.querySelector('meta[name="csrf"]')?.content || "";

function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) e.setAttribute(k, v);
  }
  for (const c of children) if (c != null) e.append(c);
  return e;
}

function fmtSize(b) {
  if (b < 1024) return b + " B";
  if (b < 1048576) return (b / 1024).toFixed(0) + " KB";
  return (b / 1048576).toFixed(1).replace(".", ",") + " MB";
}

const STATUS = { oczekuje: "W kolejce", przetwarzanie: "Przetwarzanie", gotowe: "Gotowe", blad: "Błąd", anulowane: "Anulowano" };

async function api(url, opts = {}) {
  const r = await fetch(url, { credentials: "same-origin", ...opts,
    headers: { "X-CSRF-Token": CSRF, ...(opts.headers || {}) } });
  if (r.status === 401) { location.href = "/logowanie"; throw new Error("Sesja wygasła"); }
  let data = {};
  try { data = await r.json(); } catch (_) { /* brak JSON */ }
  if (!r.ok) throw new Error(data.blad || ("Błąd serwera (" + r.status + ")"));
  return data;
}

// ---------- widok zadania (wspolny dla strony narzedzia i listy) ----------
function plural(n, one, few, many) {
  const d = n % 10, h = n % 100;
  return n === 1 ? one : (d >= 2 && d <= 4 && !(h >= 12 && h <= 14)) ? few : many;
}

// Informacja, gdzie trafil plik. Przegladarka nie zdradza stronie sciezki na dysku ani nie pozwala
// otworzyc folderu - pokazujemy wiec, jak go znalezc (Ctrl+J), a w Chrome/Edge przez HTTPS mozna
// tez wybrac folder samemu ("Zapisz w wybranym folderze...").
function downloadNote(box, text) {
  let note = box.querySelector(".dl-note");
  if (!note) { note = el("div", { class: "dl-note", role: "status" }); box.append(note); }
  note.replaceChildren(...text);
}

function afterDownload(box, name) {
  downloadNote(box, [
    el("strong", { text: "📥 Pobieranie rozpoczęte: " + name }),
    el("div", { text: "Plik trafia do folderu Pobrane (Downloads) na Twoim komputerze – zwykle C:\\Users\\<login>\\Downloads." }),
    el("div", {}, "Aby go otworzyć lub pokazać w folderze: naciśnij ", el("kbd", { text: "Ctrl" }), "+", el("kbd", { text: "J" }),
      " i kliknij „Pokaż w folderze”."),
  ]);
}

async function saveAs(url, name, box) {
  let handle;
  try { handle = await window.showSaveFilePicker({ suggestedName: name }); }
  catch (e) { return; }  // anulowano wybor
  try {
    const r = await fetch(url, { credentials: "same-origin" });
    if (!r.ok) throw new Error("Nie udało się pobrać pliku (" + r.status + ").");
    const w = await handle.createWritable();
    await r.body.pipeTo(w);
    downloadNote(box, [el("strong", { text: "✓ Zapisano plik „" + handle.name + "” w folderze, który wybrano." })]);
  } catch (e) {
    downloadNote(box, [el("span", { class: "err", text: e.message })]);
  }
}

function renderJob(job, container, { onDelete, openPreview = false, big = false } = {}) {
  container.replaceChildren();
  container.classList.toggle("done", job.status === "gotowe");
  container.classList.toggle("failed", job.status === "blad");
  const head = el("div", { class: "job-head" },
    el("span", { class: "title", text: job.narzedzie }),
    el("span", { class: "status " + job.status, text: STATUS[job.status] || job.status }),
    el("span", { class: "meta", text: job.utworzono }),
    el("span", { class: "spacer" }));
  if (job.status === "oczekuje" || job.status === "przetwarzanie") {
    head.append(el("button", { class: "btn btn-outline btn-sm", type: "button", text: "✕ Anuluj",
      onclick: () => api(`/api/zadania/${job.id}/anuluj`, { method: "POST" }).catch(e => alert(e.message)) }));
  } else {
    head.append(el("button", { class: "btn btn-danger btn-sm", type: "button", text: "🗑 Usuń pliki teraz",
      onclick: async () => {
        if (!confirm("Trwale usunąć pliki tego zadania z serwera?")) return;
        try { await api(`/api/zadania/${job.id}/usun`, { method: "POST" }); onDelete && onDelete(); }
        catch (e) { alert(e.message); }
      } }));
  }
  container.append(head);

  if (job.status === "oczekuje" || job.status === "przetwarzanie") {
    const fill = el("div");
    fill.style.width = job.postep + "%";  // CSSOM - zgodne z CSP (bez stylow inline)
    container.append(el("div", { class: "working" }, el("span", { class: "spinner", "aria-hidden": "true" }),
        el("span", { text: (job.status === "oczekuje" ? "Czeka w kolejce… " : "Przetwarzanie… ") + job.postep + "%" })),
      el("div", { class: "bar" }, fill),
      el("div", { class: "fine", text: job.komunikat }));
  }
  if (big && job.status === "gotowe") {
    const n = job.wyniki.filter(w => w.nazwa !== "wszystkie_pliki.zip").length;
    container.append(el("div", { class: "banner ok", role: "status" },
      el("span", { class: "banner-ico", text: "✓" }),
      el("div", {}, el("strong", { text: "Gotowe!" }),
        el("div", { text: n ? `${n} ${plural(n, "plik jest gotowy", "pliki są gotowe", "plików jest gotowych")} do pobrania.`
                            : "Zakończono." }))));
  } else if (big && job.status === "blad") {
    container.append(el("div", { class: "banner err", role: "alert" },
      el("span", { class: "banner-ico", text: "!" }),
      el("div", {}, el("strong", { text: "Nie udało się przetworzyć plików" }), el("div", { text: "Szczegóły poniżej." }))));
  }

  if (job.wyniki && job.wyniki.length && job.status === "gotowe") {
    const box = el("div", { class: "downloads-box" });
    const url = w => `/api/zadania/${job.id}/pobierz/${w.nr}`;
    const zip = job.wyniki.find(w => w.nazwa === "wszystkie_pliki.zip");
    const main = zip || (job.wyniki.length === 1 ? job.wyniki[0] : null);
    const rest = job.wyniki.filter(w => w !== main);
    const canPick = typeof window.showSaveFilePicker === "function";
    if (main) {
      const name = main === zip ? "wszystkie_pliki.zip" : main.nazwa;
      box.append(el("div", { class: "dl-main-row" },
        el("a", { class: "dl-main", href: url(main), download: name, onclick: () => afterDownload(box, name) },
          el("span", { class: "dl-ico", text: "⬇" }),
          el("span", {}, el("strong", { text: main === zip ? "Pobierz wszystko (ZIP)" : "Pobierz plik" }),
            el("span", { class: "dl-sub", text: (main === zip ? "" : main.nazwa + " · ") + fmtSize(main.rozmiar) }))),
        canPick ? el("button", { class: "btn btn-outline", type: "button", text: "📁 Zapisz w wybranym folderze…",
          onclick: () => saveAs(url(main), name, box) }) : null));
    }
    if (rest.length) {
      if (main) box.append(el("div", { class: "fine dl-or", text: "albo pobierz pojedyncze pliki:" }));
      const lst = el("div", { class: "downloads" });
      for (const w of rest) {
        lst.append(el("a", { class: "dl" + (main ? "" : " strong"), href: url(w), download: w.nazwa,
            onclick: () => afterDownload(box, w.nazwa) },
          el("span", { text: "⬇ " + w.nazwa }), el("span", { class: "size", text: fmtSize(w.rozmiar) })));
      }
      box.append(lst);
    }
    container.append(box);
  }
  if (job.blad) container.append(el("div", { class: "alert error", text: job.blad }));
  // przy wielu plikach komunikaty zwijamy, zeby nie zaslanialy wyniku
  const infos = (job.informacje || []).map(m => el("div", { class: "alert info", text: m }));
  // ostrzezenia OCR zawsze na wierzchu - nigdy nie chowamy ich w szczegolach
  const isOcr = m => m.startsWith("OCR:");
  container.append(...(job.ostrzezenia || []).filter(isOcr).map(m => el("div", { class: "alert warn ocr", text: "⚠ " + m })));
  const warns = (job.ostrzezenia || []).filter(m => !isOcr(m)).map(m => el("div", { class: "alert warn", text: "⚠ " + m }));
  if (infos.length + warns.length > 4) {
    const det = el("details", { class: "msgs" },
      el("summary", { text: `Szczegóły przetwarzania (${infos.length} ${plural(infos.length, "informacja", "informacje", "informacji")}` +
        (warns.length ? `, ${warns.length} ${plural(warns.length, "ostrzeżenie", "ostrzeżenia", "ostrzeżeń")})` : ")") }));
    det.append(...warns, ...infos);
    if (warns.length) det.classList.add("has-warn");
    container.append(det);
  } else {
    container.append(...infos, ...warns);
  }
  if (job.podglady && job.podglady.length) {
    const pv = el("details", { class: "previews" }, el("summary", { text: "Podgląd danych (pierwsze wiersze)" }));
    if (openPreview && job.status === "gotowe" && job.podglady.length <= 3) pv.open = true;
    for (const p of job.podglady) {
      const table = el("table", { class: "grid" });
      table.append(el("thead", {}, el("tr", {}, ...p.kolumny.map(c => el("th", { text: c })))));
      const tb = el("tbody");
      const bad = new Set((p.niepewne || []).map(x => x.join(",")));
      p.wiersze.forEach((r, i) => tb.append(el("tr", {}, ...r.map((v, j) => el("td", { text: v, title: v, class: bad.has(i + "," + j) ? "unsure" : "" })))));
      table.append(tb);
      pv.append(el("h4", { text: p.tytul }), el("div", { class: "table-wrap" }, table));
    }
    container.append(pv);
  }
}

// ---------- strona narzedzia ----------
function initToolPage(form) {
  const input = document.getElementById("file-input");
  const drop = document.getElementById("drop");
  const list = document.getElementById("file-list");
  const submit = document.getElementById("submit");
  const msg = document.getElementById("form-msg");
  const result = document.getElementById("result");
  const ordered = form.dataset.ordered === "1";
  const accept = form.dataset.accept.split(",");
  const maxBytes = parseInt(form.dataset.maxMb, 10) * 1048576;
  const maxFiles = parseInt(form.dataset.maxFiles, 10);
  const fileTools = document.getElementById("file-tools");
  const summary = document.getElementById("summary");
  const action = form.dataset.action || "Przetwórz";
  const dropCount = document.getElementById("drop-count");
  let files = [];

  function renderFiles() {
    list.replaceChildren();
    const n = files.length;
    drop.classList.toggle("has-files", n > 0);
    fileTools.hidden = n === 0;
    if (n) dropCount.textContent = `Załadowano ${n} ${plural(n, "plik", "pliki", "plików")} (${fmtSize(files.reduce((a, f) => a + f.size, 0))}) – gotowe do przetworzenia`;
    submit.textContent = "▶ " + action;
    files.forEach((f, i) => {
      const li = el("li", {}, el("span", { class: "ok-ico small", text: "✓", "aria-hidden": "true" }),
        el("span", { class: "name", text: f.name, title: f.name }),
        el("span", { class: "size", text: fmtSize(f.size) }));
      if (ordered) {
        li.append(el("button", { class: "icon-btn", type: "button", title: "W górę", text: "↑", disabled: i === 0 ? "" : false,
          onclick: () => { [files[i - 1], files[i]] = [files[i], files[i - 1]]; renderFiles(); } }),
          el("button", { class: "icon-btn", type: "button", title: "W dół", text: "↓", disabled: i === files.length - 1 ? "" : false,
          onclick: () => { [files[i + 1], files[i]] = [files[i], files[i + 1]]; renderFiles(); } }));
      }
      li.append(el("button", { class: "icon-btn", type: "button", title: "Usuń z listy", text: "✕",
        onclick: () => { files.splice(i, 1); renderFiles(); } }));
      list.append(li);
    });
    submit.disabled = files.length === 0;
    refreshOptions();
  }

  function addFiles(newFiles) {
    msg.textContent = "";
    for (const f of newFiles) {
      const ext = "." + f.name.split(".").pop().toLowerCase();
      if (!accept.includes(ext)) { msg.textContent = `Pominięto ${f.name} – nieobsługiwany typ pliku.`; continue; }
      if (files.some(x => x.name === f.name && x.size === f.size)) continue;
      files.push(f);
    }
    if (files.length > maxFiles) { files = files.slice(0, maxFiles); msg.textContent = `Maksymalnie ${maxFiles} plików.`; }
    renderFiles();
  }

  drop.addEventListener("click", () => input.click());
  drop.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } });
  input.addEventListener("change", () => { addFiles(input.files); input.value = ""; });
  ["dragenter", "dragover"].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", e => addFiles(e.dataTransfer.files));
  document.getElementById("clear-files").addEventListener("click", () => { files = []; msg.textContent = ""; renderFiles(); });

  // pokazywanie opcji zaleznych (np. separator CSV tylko dla formatu CSV)
  const opts = [...form.querySelectorAll(".opt")];
  const sourceExt = JSON.parse(form.dataset.sourceExt || "{}");
  const detectedBox = document.getElementById("detected");
  const KIND_NAMES = { dbf: "DBF/FoxPro", excel: "Excel", csv: "CSV", pdf: "PDF (tabele)", json: "JSON", skan: "Skan (odczyt OCR)" };
  function detectedKinds() {
    const kinds = new Set();
    for (const f of files) {
      const ext = "." + f.name.split(".").pop().toLowerCase();
      for (const [k, exts] of Object.entries(sourceExt)) if (exts.includes(ext)) kinds.add(k);
      if (ext === ".zip") kinds.add("dbf");
    }
    return kinds;
  }
  function refreshOptions() {
    const srcField = form.elements["source"];
    const kinds = srcField && srcField.value !== "auto" ? new Set([srcField.value]) : detectedKinds();
    if (detectedBox) {
      const auto = srcField && srcField.value === "auto" && kinds.size;
      detectedBox.hidden = !auto;
      if (auto) detectedBox.textContent = "Rozpoznany format: " + [...kinds].map(k => KIND_NAMES[k] || k).join(", ");
    }
    const matches = cond => {
      for (const [name, values] of Object.entries(cond)) {
        if (name === "source") { if (![...kinds].some(k => values.includes(k))) return false; continue; }
        const field = form.elements[name];
        if (!field || !values.includes(field.value)) return false;
      }
      return true;
    };
    // kafelki dostepne tylko w niektorych sytuacjach (np. CSV nie zmiesci kilku tabel w 1 pliku)
    for (const t of form.querySelectorAll(".tile[data-tile-if]")) {
      const ok = matches(JSON.parse(t.dataset.tileIf || "{}"));
      t.hidden = !ok;
      const r = t.querySelector("input");
      if (!ok && r.checked) {
        const first = [...t.parentElement.querySelectorAll(".tile")].find(x => !x.hidden && x !== t);
        if (first) { first.querySelector("input").checked = true; return refreshOptions(); }
      }
    }
    for (const o of opts) o.hidden = !matches(JSON.parse(o.dataset.showIf || "{}"));
    for (const box of form.querySelectorAll(".fmt-opts")) box.hidden = ![...box.querySelectorAll(".opt")].some(o => !o.hidden);
    updateSummary();
  }

  // podsumowanie obok przycisku: "3 pliki → Excel"
  function updateSummary() {
    if (!summary) return;
    const n = files.length;
    if (!n) { summary.textContent = "Najpierw wybierz pliki (krok 1)."; return; }
    const tileName = name => form.querySelector(`.tile input[name="${name}"]:checked`)?.closest(".tile").querySelector(".tile-name").textContent;
    const memo = files.filter(f => /\.(fpt|dbt)$/i.test(f.name)).length;
    const data = n - memo;
    let t = `${data} ${plural(data, "plik", "pliki", "plików")}` + (memo ? ` (+ ${memo} memo)` : "");
    const mode = tileName("result_mode");
    if (mode) t += ` · ${mode.toLowerCase()}`;
    const fmt = tileName("format");
    if (fmt) t += ` → ${fmt}`;
    summary.textContent = t;
  }
  form.addEventListener("change", refreshOptions);
  refreshOptions();

  // wspolne zbieranie opcji (formularz i podglad)
  function collectOptions(fd) {
    for (const o of opts) {
      if (o.hidden) continue;
      for (const f of o.querySelectorAll("input, select")) {
        if (f.type === "checkbox") { if (f.checked) fd.append(f.name, "1"); }
        else if (f.type === "radio") { if (f.checked) fd.append(f.name, f.value); }
        else fd.append(f.name, f.value);
      }
    }
  }

  // ---------- podglad wgranych plikow ----------
  const dlg = document.getElementById("preview-dlg");
  const pvBtn = document.getElementById("preview-btn");
  if (pvBtn && dlg) {
    const pvBody = document.getElementById("pv-body"), pvInfo = document.getElementById("pv-info");
    const pvMsgs = document.getElementById("pv-msgs"), pvTable = document.getElementById("pv-table");
    const pvTableWrap = document.getElementById("pv-table-wrap");
    const pvEnc = document.getElementById("pv-enc"), pvEncWrap = document.getElementById("pv-enc-wrap");
    let data = null;
    dlg.querySelectorAll("[data-close]").forEach(b => b.addEventListener("click", () => dlg.close()));
    dlg.addEventListener("click", e => { if (e.target === dlg) dlg.close(); });  // klik w tlo

    function encField(t) {
      if (t.dbf) return form.elements["encoding"];
      if (t.kodowanie) return form.elements["in_encoding"];
      return null;
    }

    function showTable(i) {
      const t = data.tabele[i];
      pvBody.replaceChildren();
      if (!t) { pvInfo.textContent = "Brak danych do pokazania."; return; }
      const shown = t.wiersze.length;
      const total = t.razem == null ? `co najmniej ${shown}` : t.razem.toLocaleString("pl-PL");
      pvInfo.textContent = `${t.plik}${t.nazwa !== t.plik ? " / " + t.nazwa : ""} · pokazano ${shown} z ${total} ${plural(t.razem ?? shown, "wiersza", "wierszy", "wierszy")} · ${t.kolumny.length} kolumn` +
        (t.kodowanie ? ` · kodowanie: ${t.kodowanie}${t.kodowanie_zrodlo ? " (" + t.kodowanie_zrodlo + ")" : ""}` : "");
      const field = encField(t);
      pvEncWrap.hidden = !field;
      if (field) {
        pvEnc.replaceChildren(...[...field.options].map(o => el("option", { value: o.value, text: o.textContent })));
        pvEnc.value = field.value;
        pvEnc.dataset.field = field.name;
      }
      const table = el("table", { class: "grid" });
      table.append(el("thead", {}, el("tr", {}, el("th", { class: "rn", text: "#" }), ...t.kolumny.map(c => el("th", { text: c, title: c })))));
      const tb = el("tbody");
      const unsure = new Set((t.niepewne || []).map(x => x.join(",")));
      t.wiersze.forEach((r, n) => tb.append(el("tr", {}, el("td", { class: "rn", text: String(n + 1) }),
        ...r.map((v, j) => el("td", { text: v, class: unsure.has(n + "," + j) ? "unsure" : "",
          title: unsure.has(n + "," + j) ? "OCR nie jest pewny tej wartości – sprawdź z oryginałem" : v.length > 40 ? v : null })))));
      table.append(tb);
      pvBody.append(table);
      pvBody.scrollTop = 0; pvBody.scrollLeft = 0;
    }

    async function loadPreview() {
      pvBody.replaceChildren(el("div", { class: "working pad" }, el("span", { class: "spinner" }), el("span", { text: files.some(f => /\.(pdf|png|jpe?g|jfif|tiff?|bmp)$/i.test(f.name))
        ? "Wczytywanie podglądu… (skan: kilka–kilkanaście sekund)" : "Wczytywanie podglądu…" })));
      pvMsgs.replaceChildren(); pvInfo.textContent = ""; pvTableWrap.hidden = true; pvEncWrap.hidden = true;
      if (!dlg.open) dlg.showModal();
      const fd = new FormData();
      fd.append("narzedzie", form.dataset.tool);
      collectOptions(fd);
      for (const f of files) fd.append("pliki", f, f.name);
      try {
        data = await api("/api/podglad", { method: "POST", body: fd });
      } catch (e) {
        pvBody.replaceChildren(el("div", { class: "alert error", text: e.message }));
        return;
      }
      for (const m of data.ostrzezenia || []) pvMsgs.append(el("div", { class: "alert warn", text: "⚠ " + m }));
      pvTable.replaceChildren(...data.tabele.map((t, i) => el("option", { value: String(i),
        text: t.nazwa !== t.plik ? `${t.plik} / ${t.nazwa}` : t.plik })));
      pvTableWrap.hidden = data.tabele.length < 2;
      showTable(0);
    }
    pvTable.addEventListener("change", () => showTable(parseInt(pvTable.value, 10)));
    pvEnc.addEventListener("change", () => {
      // zmiana kodowania w podgladzie ustawia je tez w formularzu (tak zostanie przekonwertowany plik)
      const field = form.elements[pvEnc.dataset.field];
      if (field) { field.value = pvEnc.value; refreshOptions(); }
      const keep = pvTable.value;
      loadPreview().then(() => { if (data && data.tabele[keep]) { pvTable.value = keep; showTable(parseInt(keep, 10)); } });
    });
    pvBtn.addEventListener("click", loadPreview);
  }

  form.addEventListener("submit", async e => {
    e.preventDefault();
    msg.textContent = "";
    const total = files.reduce((a, f) => a + f.size, 0);
    if (total > maxBytes) { msg.textContent = `Pliki są za duże (${fmtSize(total)}).`; return; }
    const fd = new FormData();
    fd.append("narzedzie", form.dataset.tool);
    collectOptions(fd);
    for (const f of files) fd.append("pliki", f, f.name);
    submit.disabled = true;
    submit.textContent = "Wysyłanie…";
    result.hidden = false;
    result.classList.remove("done", "failed");
    result.replaceChildren(el("div", { class: "working" }, el("span", { class: "spinner" }), el("span", { text: "Wysyłanie plików na serwer…" })));
    result.scrollIntoView({ behavior: "smooth", block: "nearest" });
    try {
      const { id } = await api("/api/zadania", { method: "POST", body: fd });
      files = []; renderFiles();
      poll(id);
    } catch (err) {
      result.hidden = true;
      msg.textContent = err.message;
      submit.disabled = files.length === 0;
      submit.textContent = "▶ " + action;
    }
  });

  const baseTitle = document.title;
  async function poll(id) {
    try {
      const job = await api(`/api/zadania/${id}`);
      renderJob(job, result, { onDelete: () => { result.hidden = true; document.title = baseTitle; }, openPreview: true, big: true });
      if (job.status === "oczekuje" || job.status === "przetwarzanie") {
        document.title = `(${job.postep}%) ${baseTitle}`;
        setTimeout(() => poll(id), 800);
      } else {
        // koniec: tytul karty (widoczny tez, gdy uzytkownik jest w innej karcie) + przewiniecie do wyniku
        document.title = (job.status === "gotowe" ? "✓ Gotowe – " : job.status === "blad" ? "✕ Błąd – " : "") + baseTitle;
        result.scrollIntoView({ behavior: "smooth", block: "start" });
        result.classList.add("flash");
        setTimeout(() => result.classList.remove("flash"), 1600);
        const mainDl = result.querySelector(".dl-main, .dl.strong");
        if (mainDl) mainDl.focus({ preventScroll: true });
      }
    } catch (e) {
      result.replaceChildren(el("div", { class: "alert error", text: e.message }));
    }
  }
}

// ---------- lista "Moje pliki" ----------
function initJobsList(section) {
  let lastSig = "";
  async function load() {
    let data;
    try { data = await api("/api/zadania"); } catch (e) { setTimeout(load, 15000); return; }
    // odswiezamy widok tylko przy zmianie - zeby nie znikala np. informacja o pobranym pliku
    const sig = JSON.stringify(data.zadania);
    const busy = data.zadania.some(j => j.status === "oczekuje" || j.status === "przetwarzanie");
    if (sig === lastSig) { setTimeout(load, busy ? 1500 : 15000); return; }
    lastSig = sig;
    section.replaceChildren();
    let active = false;
    for (const job of data.zadania) {
      const box = el("div", { class: "job" });
      renderJob(job, box, { onDelete: () => { box.remove(); lastSig = ""; } });
      section.append(box);
      if (job.status === "oczekuje" || job.status === "przetwarzanie") active = true;
    }
    setTimeout(load, active ? 1500 : 15000);
  }
  load();
}

document.addEventListener("DOMContentLoaded", () => {
  const form = document.getElementById("tool-form");
  if (form) initToolPage(form);
  const jobsSection = document.getElementById("jobs");
  if (jobsSection) initJobsList(jobsSection);
});
