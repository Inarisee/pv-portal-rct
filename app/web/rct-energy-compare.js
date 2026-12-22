/*
 * rct-energy-compare.js · Karten rct-energy-compare (Balken) und rct-autarky.
 *  - Datenquelle: card.source = {latest, daily(start, end, ids)} (siehe rct-app.js).
 *    latest: {zähler: {value, unit}} aus /api/latest; daily: {zähler: [{start, change}]} in kWh aus /api/energy/daily.
 *  - `entity` in der Konfiguration ist der Name eines Gesamtzählers in der DB (z. B. pv_total, load_total),
 *    Jahres-/Monatszähler entstehen daraus durch Ersetzen von _total (pv_a_total -> pv_a_year).
 *  - Archiv: portal_data_url liefert Tages-/Monats-/Jahreswerte aus dem WR-Archiv
 *    (/api/archive, gleiches Format wie die frühere Portal-Datei); Tageswerte über archive_entity.
 *  - drill: true in der Konfiguration erlaubt den Sprung vom Balken in die nächste Ebene (Alle Jahre → Jahr → Monat → Tag).
 *    Der Tag meldet sich als Ereignis „rct-open-day“ {date, from}; die Seite öffnet dann die Bilanz (rct-app.js).
 *  - compare_previous: true in der Konfiguration zeigt in den Kacheln den Vorjahreswert und die Abweichung in %
 *    (Jahr: Monate und Jahressumme, Alle Jahre: Jahre).
 */
// Gemeinsame Bausteine mit demselben ?v=… laden wie diese Datei, damit der Cache-Buster aus index.html
// auch für importierte Dateien gilt (ein statisches import hätte keinen Versionsparameter).
const {RCT_COLORS,RCT_TILE_CSS,rctTiles,rctPinch,rctDoubleTap,rctEscape,rctDayKey,rctDateForKey,rctSyncScroll,rctMenu,RCT_UP_CSS}=await import(new URL('./rct-shared.js'+new URL(import.meta.url).search,import.meta.url));

/* RCT calendar comparison with fixed-pixel SVG bars; no chart-library sizing. */
class RctEnergyCompare extends HTMLElement {
  static periods = ["week", "month", "year", "all"];
  static portalKeys = ["portal_years", "portal_months", "portal_string_years", "portal_string_months", "portal_string_days"];
  static _portalCache = new Map();
  static fetchPortal(url) {
    const cache = RctEnergyCompare._portalCache, hit = cache.get(url);
    if (hit && Date.now() - hit.time < 300000) return hit.promise;
    const promise = fetch(url, {cache: "no-cache", signal: AbortSignal.timeout?.(30000)}).then(r => {
      if (r.status === 401) window.dispatchEvent(new Event("rct-unauthorized"));
      if (!r.ok) throw new Error(`${url}: HTTP ${r.status}`);
      return r.json();
    }).then(data => {
      if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error(`${url}: kein JSON-Objekt`);
      return data;
    });
    cache.set(url, {time: Date.now(), promise});
    promise.catch(() => { if (cache.get(url)?.promise === promise) cache.delete(url); });
    return promise;
  }
  // Vergleich mit dem Vorjahr: nur in den Ansichten Jahr und Alle Jahre
  _comparing() { return !!this._config?.compare_previous && (this._period === "year" || this._period === "all"); }
  // Wert des Monats (month 0..11) in Jahr year als Vergleich für das Folgejahr; null, wenn kein fairer Vergleich möglich ist.
  // Läuft derselbe Monat im Folgejahr gerade, zählen nur die Tage bis zum heutigen Datum (alle müssen vorhanden sein).
  // Der Monat der Inbetriebnahme zählt nur, wenn er vollständig ist. days: Tageswerte der Reihe.
  static previousMonth(key, days, months, year, month, now) {
    const running = year + 1 === now.getFullYear();
    if (running && month > now.getMonth()) return null;
    const length = new Date(year, month + 1, 0).getDate();
    const limit = running && month === now.getMonth() ? Math.min(now.getDate(), length) : length;
    const rows = days.filter(r => { const d = new Date(r.start); return d.getFullYear() === year && d.getMonth() === month && d.getDate() <= limit; });
    const complete = rows.length === limit, sum = () => rows.reduce((s, r) => s + Number(r.change), 0);
    if (limit < length) return complete ? sum() : null;
    const label = `${year}-${String(month + 1).padStart(2, "0")}`, stored = months?.[label]?.[key];
    if (!complete && label === Object.keys(months || {}).sort()[0]) return null;
    if (stored !== undefined && stored !== null && Number.isFinite(Number(stored))) return Number(stored);
    return complete ? sum() : null;
  }
  // Wert des Jahres year als Vergleich für das Folgejahr: im laufenden Folgejahr bis zum heutigen Datum, sonst das ganze
  // Jahr; null, wenn ein Monat fehlt (z. B. Jahr der Inbetriebnahme).
  static previousYear(key, days, months, years, year, now) {
    const running = year + 1 === now.getFullYear();
    let total = 0;
    for (let m = 0; m <= (running ? now.getMonth() : 11); m++) {
      const value = RctEnergyCompare.previousMonth(key, days, months, year, m, now);
      if (value === null) return null;
      total += value;
    }
    const stored = years?.[year]?.[key];
    return !running && stored !== undefined && stored !== null && Number.isFinite(Number(stored)) ? Number(stored) : total;
  }
  // Abweichung zum Vorjahr als Text („+8 %“); leer ohne Vergleichswert
  static deltaText(value, previous) {
    if (!Number.isFinite(value) || !Number.isFinite(previous) || previous <= 0) return "";
    const p = Math.round((value / previous - 1) * 100);
    return `${p > 0 ? "+" : p < 0 ? "−" : "±"}${Math.abs(p).toLocaleString("de-DE")} %`;
  }
  // Vergleichszeile einer Kachel (rctTiles: previous); null in Ansichten ohne Vergleich
  _previousLine(value, previous) {
    if (!this._comparing()) return null;
    return {text: `Vorjahr ${Number.isFinite(previous) ? this._format(previous) : "–"}`, delta: RctEnergyCompare.deltaText(value, previous)};
  }
  static range(period, anchor) {
    const start = new Date(anchor.getFullYear(), anchor.getMonth(), anchor.getDate());
    if (period === "week") start.setDate(start.getDate() - (start.getDay() + 6) % 7);
    if (period === "month") start.setDate(1);
    if (period === "year" || period === "all") start.setMonth(0, 1);
    const end = new Date(start);
    if (period === "week") end.setDate(end.getDate() + 7);
    if (period === "month") end.setMonth(end.getMonth() + 1);
    if (period === "year" || period === "all") end.setFullYear(end.getFullYear() + 1);
    return {start, end};
  }
  setConfig(config) {
    if (!Array.isArray(config.series) || !config.series.length) throw new Error("series fehlt");
    this._config = config;
    this._barZoom = 1; // Multiplikator zur responsiven Einpassung
    this._period = RctEnergyCompare.periods.includes(config.default_period) ? config.default_period : "week";
    this._anchor = new Date();
    if (!this._root) { this._root = this.attachShadow({mode: "open"}); if (config.drill) this._bindDrill(); }
    this._render();
  }
  // Datenquelle setzen; lädt das Diagramm, falls noch keins da ist.
  set source(src) {
    this._src = src;
    if (!this._hasChart && this._root) this._loadData(this._root.querySelector(".chart"), this._generation);
  }
  connectedCallback() {
    if(typeof ResizeObserver!=='undefined'){
      // Versteckt (Ansicht gewechselt, Breite 0) nicht zeichnen. Beim Wiederzeigen hat der Browser die Scrollposition
      // vergessen: gemerkten Ausschnitt (_barView) wiederherstellen, auch nach neuer Breite.
      this._resizeObserver ||= new ResizeObserver(()=>{const width=this.clientWidth;if(!width){this._barHidden=true;return;}if(width!==this._barWidth){this._barWidth=width;this._drawBars();}this._restoreBarView();this._barHidden=false;});
      this._resizeObserver.observe(this);
    }
    this._day = new Date().toDateString();
    this._lastYearsRefresh = Date.now();
    this._timer ||= setInterval(() => this._refresh(), 30000);
    // Zurück in den Tab bzw. in die Ansicht: Überfälliges gleich nachholen statt bis zum nächsten Takt zu warten
    if (!this._onShow) {
      this._onShow = () => setTimeout(() => this._refresh(), 0);
      document.addEventListener("visibilitychange", this._onShow); window.addEventListener("hashchange", this._onShow);
    }
  }
  disconnectedCallback() {
    clearInterval(this._timer); this._timer = null; this._resizeObserver?.disconnect();
    if (this._onShow) { document.removeEventListener("visibilitychange", this._onShow); window.removeEventListener("hashchange", this._onShow); this._onShow = null; }
  }
  // Stilles Aktualisieren (alle 5 min, bei Tageswechsel, nach einem Fehler bald). Nur sichtbar: Ein Tab im Hintergrund soll
  // die Datenbank nicht beschäftigen. Nicht bei offenem Datumsfeld: Neuzeichnen würde die Eingabe abbrechen.
  _refresh() {
    const day = new Date().toDateString(), newDay = day !== this._day;
    if (!newDay && Date.now() - this._lastYearsRefresh <= (this._failed ? 25000 : 300000)) return;
    if (document.hidden || this.offsetParent === null || this._root?.querySelector(".label input")) return;
    this._lastYearsRefresh = Date.now();
    this._day = day;
    if (this._current) this._anchor = new Date();
    // Auswahl und Ausschnitt behalten; nach einem Tageswechsel gilt wieder der neueste Balken
    const selected = newDay ? null : this._selGroup, view = newDay ? undefined : this._barView;
    this._render();
    this._selGroup = selected; this._barView = view;
  }
  _move(direction) {
    const {start} = RctEnergyCompare.range(this._period, this._anchor);
    if (this._period === "week") start.setDate(start.getDate() + direction * 7);
    if (this._period === "month") start.setMonth(start.getMonth() + direction);
    if (this._period === "year") start.setFullYear(start.getFullYear() + direction);
    this._anchor = start;
    this._render();
  }
  _pickDate(label) {
    if (!label || label.querySelector("input") || this._period === "all") return;
    const period = this._period, pad = n => String(n).padStart(2, "0");
    const {start} = RctEnergyCompare.range(period, this._anchor);
    const now = new Date(), input = document.createElement("input");
    input.setAttribute("aria-label", "Datum auswählen");
    if (period === "week") { input.type = "date"; input.value = rctDayKey(start); input.max = rctDayKey(now); }
    else if (period === "month") { input.type = "month"; input.value = `${start.getFullYear()}-${pad(start.getMonth() + 1)}`; input.max = `${now.getFullYear()}-${pad(now.getMonth() + 1)}`; }
    else { input.type = "number"; input.value = String(start.getFullYear()); input.min = "1970"; input.max = String(now.getFullYear()); input.step = "1"; }
    input.style.cssText = "font:inherit;color:var(--primary-text-color);background:transparent;border:1px solid var(--divider-color);border-radius:9px;padding:4px 9px;max-width:100%;box-sizing:border-box";
    let done = false, timer = null;
    const commit = () => {
      if (done) return; done = true; clearTimeout(timer);
      const v = input.value; let date = null;
      if (period === "week" && /^\d{4}-\d{2}-\d{2}$/.test(v)) date = rctDateForKey(v);
      else if (period === "month" && /^\d{4}-\d{2}$/.test(v)) date = new Date(Number(v.slice(0, 4)), Number(v.slice(5, 7)) - 1, 1);
      else if (period === "year" && /^\d{4}$/.test(v)) date = new Date(Number(v), 0, 1);
      if (date && !isNaN(date) && date.getFullYear() >= 1970 && date <= now) this._anchor = date;
      this._render();
    };
    // Datum/Monat: kurz warten, damit manuelles Tippen nicht nach der ersten Ziffer abgeschlossen wird.
    if (period !== "year") input.onchange = () => { clearTimeout(timer); timer = setTimeout(commit, 700); };
    input.onblur = commit;
    input.onkeydown = e => {
      if (e.key === "Enter") { e.preventDefault(); commit(); }
      else if (e.key === "Escape") { done = true; clearTimeout(timer); this._render(); }
      e.stopPropagation();
    };
    label.textContent = ""; label.append(input); input.focus();
    try { input.showPicker?.(); } catch (e) {}
  }
  _render() {
    if (!this._root || !this._config) return;
    const now = new Date();
    const {start, end} = RctEnergyCompare.range(this._period, this._anchor);
    const currentStart = RctEnergyCompare.range(this._period, now).start;
    this._current = start.getTime() === currentStart.getTime();
    const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const format = new Intl.DateTimeFormat("de-DE", {day:"2-digit", month:"2-digit", year:"numeric"});
    const last = new Date(end); last.setDate(last.getDate() - 1);
    const label = this._period === "all" ? "Alle verfügbaren Jahre" : this._period === "week" ? `${format.format(start)} – ${format.format(last)}`
      : this._period === "month" ? new Intl.DateTimeFormat("de-DE", {month:"long", year:"numeric"}).format(start)
      : String(start.getFullYear());
    this._label = label;
    // Bisher Gezeichnetes merken: bleibt stehen, bis die neuen Werte da sind (laufende Zeiträume werden
    // jedes Mal frisch geholt, sonst blinkt die Karte beim Blättern kurz leer bzw. mit der Ladeanzeige)
    const old=this._hasChart&&this._root.querySelector(".chart");
    const stale=old&&old.childNodes.length?{chart:old.innerHTML,css:old.style.cssText,
      yaxis:this._root.querySelector(".sbox .yaxis")?.outerHTML||"",summary:this._root.querySelector(".summary")?.outerHTML||""}:null;
    const parent=this._drilled&&this._parent();
    const up=parent?`<button class="up" aria-label="Zurück zu ${rctEscape(parent.name)}">‹ ${rctEscape(parent.name)}</button>`:"";
    this._want=null;this._hasChart = false;this._plotState=null;this._selGroup=null;
    this._root.innerHTML = `<style>
      :host{display:block;min-width:0;max-width:100%}
      .scroller{background:var(--card-background-color);display:block;direction:ltr;text-align:left;overflow-x:hidden;overflow-y:hidden;box-sizing:border-box;width:100%;min-width:0;scrollbar-gutter:auto;overscroll-behavior-x:contain;-webkit-overflow-scrolling:touch;max-width:100%;border-radius:12px;border:1px solid var(--divider-color)}
      .chart{display:block;min-height:420px;margin:0;text-align:left;width:max-content;max-width:none}
      .energy-bar:focus{outline:none}
      .group-mark{fill:var(--primary-color,#03a9f4);opacity:0}
      .group-mark.is-active{opacity:1}
      ${RCT_TILE_CSS}
      ${RCT_UP_CSS}
      .controls .left{display:flex;align-items:center;gap:4px 10px;flex-wrap:wrap}
      .mark-icon{fill:none;stroke:var(--text-primary-color,#fff);stroke-width:2;stroke-linecap:round;stroke-linejoin:round;pointer-events:none}
      .mark-hit{fill:transparent;cursor:pointer;outline:none}
      .mark-hit:focus-visible{stroke:var(--primary-color,#03a9f4);stroke-width:2}
      .group-band{fill:transparent}
      .group-band.is-active{fill:var(--primary-color,#03a9f4);fill-opacity:.1}
      .group-label.is-active{font-weight:700;fill:var(--primary-color,#03a9f4)}
      .chart.stale{opacity:.55;pointer-events:none;transition:opacity .2s}
      .chart svg{-webkit-user-select:none;user-select:none;-webkit-touch-callout:none;display:block;max-width:none!important;flex:none;margin:0}
      .controls{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:4px 10px;padding:5px;background:var(--card-background-color);border:1px solid var(--divider-color);border-radius:12px;margin:5px 0;color:var(--primary-text-color)}
      .controls button{min-height:24px;padding:2px 7px;font-size:12px}
      .controls .label{font-size:12px}
      .periods,.navigation{display:flex;gap:4px;align-items:center;justify-content:center;flex-wrap:wrap}
      .navigation{margin-top:0;min-width:0}
      .date-nav{flex-wrap:nowrap}
      .label.pickable{cursor:pointer;border-radius:6px}
      .label.pickable:hover{text-decoration:underline}
      .label.pickable:focus-visible{outline:2px solid var(--primary-color);outline-offset:2px}
      button{font:inherit;padding:4px 9px;border-radius:9px;border:1px solid var(--divider-color);background:transparent;color:var(--primary-text-color);cursor:pointer;min-height:30px}
      button:active{transform:scale(.95);background:var(--primary-color);color:var(--text-primary-color,#fff)}
      button:focus-visible{outline:2px solid var(--primary-color);outline-offset:2px}
      button.active{background:var(--primary-color);color:var(--text-primary-color,#fff)}
      button:disabled{opacity:.35;cursor:default}
      .label{flex:1;text-align:center;min-width:110px;font-size:13px;font-weight:400}
    </style><div class="controls"><div class="left">${up}<div class="periods"></div></div><div class="navigation date-nav"><button class="prev" aria-label="Vorheriger Zeitraum">◀</button><span class="label"></span><button class="next" aria-label="Nächster Zeitraum">▶</button><button class="current">Heute</button></div></div>`+
    `<div class="sbox" style="position:relative"><div class="scroller" tabindex="0" aria-label="Diagramm, horizontal scrollbar"><div class="chart"></div></div></div>`+
    `<div class="detail tileset" aria-live="polite" hidden></div>`+
    `<div class="summary tileset"></div>`;
    const names = {week:"Woche",month:"Monat",year:"Jahr",all:"Alle Jahre"};
    for (const period of RctEnergyCompare.periods) {
      const b = document.createElement("button");
      b.textContent = names[period]; b.className = period === this._period ? "active" : "";
      b.setAttribute("aria-pressed", String(period === this._period));
      b.onclick = () => { this._drilled = false; this._period = period; this._anchor = new Date(); this._render(); };
      this._root.querySelector(".periods").append(b);
    }
    const labelEl = this._root.querySelector(".label");
    labelEl.textContent = label;
    if (this._period !== "all") {
      labelEl.classList.add("pickable"); labelEl.title = "Datum auswählen"; labelEl.tabIndex = 0; labelEl.setAttribute("role", "button");
      labelEl.onclick = () => this._pickDate(labelEl);
      labelEl.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); this._pickDate(labelEl); } };
    }
    this._root.querySelector(".prev").onclick = () => this._move(-1);
    this._root.querySelector(".next").onclick = () => this._move(1);
    this._root.querySelector(".next").disabled = this._period === "all" || start >= currentStart;
    this._root.querySelector(".prev").disabled = this._period === "all";
    this._root.querySelector(".current").classList.toggle("active", this._current);
    this._root.querySelector(".current").onclick = () => {this._anchor = new Date();this._render();};
    const mount = this._root.querySelector(".chart");
    const generation = this._generation = (this._generation || 0) + 1;
    if(stale){
      mount.innerHTML=stale.chart;mount.style.cssText=stale.css;mount.dataset.stale="1";
      if(stale.yaxis)this._root.querySelector(".sbox").insertAdjacentHTML("beforeend",stale.yaxis);
      if(stale.summary)this._root.querySelector(".summary").outerHTML=stale.summary;
      // erst bei spürbarer Wartezeit abblenden, damit Zwischengespeichertes ohne Flackern wechselt
      setTimeout(()=>{if(generation===this._generation&&mount.dataset.stale)mount.classList.add("stale");},250);
    }
    // Mausrad: zoomt das Balkendiagramm um die Stelle unter dem Mauszeiger (am Rand der Stufen scrollt die Seite normal; Umschalt+Rad = seitlich schieben)
    const wheelScroller=this._root.querySelector(".scroller");
    wheelScroller.addEventListener("wheel",e=>{
      if(!e.deltaY||e.shiftKey||!this._plotState||this._rings)return;
      const base=this._wheelB?this._wheelB.z:(this._barZoom??1),next=Math.max(Math.min(1,base),Math.min(3,base*Math.exp(-Math.max(-120,Math.min(120,e.deltaY))*.002)));
      if(Math.abs(next-base)<1e-3)return;
      e.preventDefault();
      const mount=this._root.querySelector(".chart"),mx=e.clientX-wheelScroller.getBoundingClientRect().left;
      if(!this._wheelB)this._wheelB={x:wheelScroller.scrollLeft+mx,w:mount.offsetWidth};
      Object.assign(this._wheelB,{z:next,mx});
      if(this._wheelRaf)return;
      this._wheelRaf=requestAnimationFrame(()=>{
        const w=this._wheelB;this._wheelRaf=null;this._wheelB=null;if(!w||!this._plotState)return;
        this._barZoom=Math.round(w.z*1000)/1000;this._drawBars();
        const nw=this._root.querySelector(".chart").offsetWidth;
        // Breite = 80 px fester Rand + zoomabhängiger Teil; der Inhalt beginnt 64 px vom linken Rand
        wheelScroller.scrollLeft=Math.max(0,64+(w.x-64)*((nw-80)/Math.max(1,w.w-80))-w.mx);
      });
    },{passive:false});
    // Bis die neuen Balken stehen, keinen Ausschnitt merken (_barHold): Der Scroller steht vorübergehend auf 0
    this._root.querySelector(".scroller").scrollLeft = 0;this._barView=undefined;this._barHold=true;
    wheelScroller.addEventListener("scroll",()=>this._saveBarView(),{passive:true});
    this._loadData(mount,generation);
  }
  // Mitte des sichtbaren Ausschnitts als Balkenposition (Gruppe, mit Nachkomma), unabhängig von Zoom und Breite
  _barGeo(){const sc=this._root?.querySelector(".scroller"),svg=sc?.querySelector(".chart svg"),gw=Number(svg?.dataset.gw);
    return sc&&sc.clientWidth>0&&gw>0?{sc,gw,left:Number(svg.dataset.left)||0}:null;}
  _saveBarView(){const g=!this._barHold&&!this._barHidden&&this._barGeo();if(g)this._barView=(g.sc.scrollLeft+(g.left+g.sc.clientWidth)/2-g.left)/g.gw;}
  _restoreBarView(){const g=this._barGeo();if(g&&this._barView!==undefined)g.sc.scrollLeft=g.left+this._barView*g.gw-(g.left+g.sc.clientWidth)/2;}
  static barScale(naturalWidth,availableWidth,period,fixed=80){
    return Math.max(0.01,(availableWidth-fixed)/Math.max(1,naturalWidth-fixed));
  }
  _drawBars(){
    const d=this._plotState,mount=this._root?.querySelector('.chart');if(!d||!mount)return;
    const natural=RctEnergyCompare.plotMarkup(d.rows,d.boundaries,d.end,d.period,false);
    const available=this._root.querySelector('.scroller').clientWidth||this.clientWidth||natural.width;
    const desired=RctEnergyCompare.barScale(natural.width,available,d.period,natural.left+16)*(this._barZoom??1);
    // Mindestens 6 px je Balken, sonst seitlich scrollen; fehlt nur wenig, lieber etwas schmaler als ein angeschnittener Rand
    const least=6/(d.period==="month"?6.426:d.period==="week"?11.016:9.18),scale=desired>=least*.85?desired:least;
    const plot=scale===1?natural:RctEnergyCompare.plotMarkup(d.rows,d.boundaries,d.end,d.period,false,scale);
    mount.style.minWidth='0';mount.style.width=plot.width+'px';mount.innerHTML=plot.svg;
    // y-Achse bleibt beim seitlichen Schieben stehen (eigene Ebene, die am linken Rand klebt)
    const sbox=this._root.querySelector('.sbox');let yax=sbox.querySelector('.yaxis');
    if(!yax){yax=document.createElement('div');yax.className='yaxis';yax.style.cssText='position:absolute;left:1px;top:1px;z-index:2;overflow:visible;pointer-events:none';sbox.appendChild(yax);}
    // Rechts 5px Innenabstand wie in Verlauf/Bilanz: fester Streifen in Kartenfarbe; 12px breit mit Rundung
    // des Rahmens, aber nur die rechten 5px gefüllt, damit die Ecke exakt passt.
    if(!sbox.querySelector('.rpad')){const rp=document.createElement('div');rp.className='rpad';rp.style.cssText='position:absolute;right:1px;top:1px;bottom:1px;width:12px;z-index:2;pointer-events:none;border-radius:0 11px 11px 0;background:linear-gradient(to right,transparent 7px,var(--card-background-color) 7px)';sbox.appendChild(rp);}
    yax.style.width=plot.left+'px';yax.style.height=plot.height+'px';
    yax.innerHTML=`<svg xmlns="http://www.w3.org/2000/svg" width="${plot.left}" height="${plot.height}" style="display:block;position:absolute;left:0;top:0;max-width:none"><path d="M11,0H${plot.left}V${plot.height}H11A11,11 0 0 1 0,${plot.height-11}V11A11,11 0 0 1 11,0Z" fill="var(--card-background-color, #ffffff)"/><g font-family="Arial,sans-serif" fill="var(--primary-text-color, #888888)" font-size="13">${plot.axis}</g></svg>`;
    this._bindBarInteraction(mount);const overflow=rctSyncScroll(this._root.querySelector('.scroller')),barSvg=mount.querySelector('svg');if(barSvg)barSvg.style.touchAction=overflow?'pan-x pan-y':'pan-y';
  }
  static metricColor(series){
    return {pv:RCT_COLORS.solar,consumption:RCT_COLORS.home,import:RCT_COLORS.imported,export:RCT_COLORS.exported,self_consumption:RCT_COLORS.own}[series.key]||series.color;
  }
  static validRows(rows) {
    return (rows || []).filter(r=>r.change !== null && r.change !== undefined && Number.isFinite(Number(r.change)));
  }
  static ownUse(consumption, imported) {
    const imports = new Map(RctEnergyCompare.validRows(imported).map(r=>[r.start,r]));
    return RctEnergyCompare.validRows(consumption).filter(r=>imports.has(r.start)).map(r=>({
      start:r.start,end:r.end,change:Math.max(0,Number(r.change)-Number(imports.get(r.start).change))
    }));
  }
  static plotMarkup(rows,boundaries,end,period,dark,scale=1) {
    const esc=rctEscape;
    // Rand unten je Zeitraum nur so groß wie die Beschriftung: Woche 2 Zeilen, Monat schräg, Jahr ggf. "x/y Tage", Gesamt 1 Zeile
    let left=64;const top=24,plotHeight=360,bottom=period==="month"?60:period==="week"?58:period==="year"?56:40;
    const barWidth=(period==="month"?6.426:period==="week"?11.016:9.18)*scale,barGap=0,groupGap=10.584*scale;
    const clusterWidth=rows.length*barWidth+Math.max(0,rows.length-1)*barGap;
    const groupWidth=clusterWidth+groupGap;
    let width=left+boundaries.length*groupWidth+16;const height=top+plotHeight+bottom;
    const fg="var(--primary-text-color, #888888)",bg="transparent",line="var(--primary-text-color, #888888)";
    const values=rows.flatMap(s=>s.rows.map(r=>Number(r.change)));
    let lo=Math.min(0,...values),hi=Math.max(0,...values);
    if(hi===lo)hi=1;
    const raw=(hi-lo)/5,power=10**Math.floor(Math.log10(raw));
    const step=[1,2,5,10].map(n=>n*power).find(n=>n>=raw)||10*power;
    // Achsenenden nicht auf ganze Schritte, sondern fein (zwei signifikante Stellen, z. B. 23 statt 25 kWh)
    // runden, damit die Diagrammhöhe maximal genutzt wird – analog zu den 100-W-Enden in rctAxis.
    const unit=10**Math.floor(Math.log10(Math.max(Math.abs(lo),Math.abs(hi))))/10;
    lo=Math.floor(lo/unit+1e-9)*unit;hi=Math.ceil(hi/unit-1e-9)*unit;
    // Teilstriche auf runden Schritten; die Enden zusätzlich, sofern sie nicht zu dicht an einem Teilstrich liegen.
    const ticks=[];for(let v=Math.ceil(lo/step)*step;v<=hi+step/1e6;v+=step)ticks.push(Math.abs(v)<step/1e6?0:v);
    for(const e of [lo,hi])if(ticks.every(v=>Math.abs(v-e)>=step*.4))ticks.push(e);
    const y=v=>top+(hi-v)/(hi-lo)*plotHeight;
    const fmt=new Intl.NumberFormat("de-DE",{maximumFractionDigits:2});
    const mwh=Math.max(...ticks.map(Math.abs))>=1000,unitLabel=mwh?"MWh":"kWh",af=v=>fmt.format(mwh?v/1000:v);
    const tw=t=>{try{const c=RctEnergyCompare._twc||(RctEnergyCompare._twc=document.createElement("canvas").getContext("2d"));c.font="13px Arial,sans-serif";return c.measureText(t).width;}catch(e){return t.length*7.3;}};
    // Zahl endet 9px vor der Achse, links 7px Luft; die Einheit oben links (ab x=5) muss ebenfalls hineinpassen
    left=Math.ceil(Math.max(tw(unitLabel)-8,...ticks.map(v=>tw(af(v)))))+16;width=left+boundaries.length*groupWidth+16;
    let svg=`<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" style="width:${width}px;height:${height}px;max-width:none" role="img" aria-label="Energievergleich in kWh" data-left="${left}" data-gw="${groupWidth}" data-n="${boundaries.length}"><rect width="${width}" height="${height}" fill="${bg}"/><g font-family="Arial,sans-serif" fill="${fg}" font-size="13"><text x="5" y="13">${unitLabel}</text>`;
    let axis=`<text x="5" y="13">${unitLabel}</text>`;
    for(const v of ticks){const yy=y(v);svg+=`<line x1="${left}" y1="${yy}" x2="${width-16}" y2="${yy}" stroke="${line}" stroke-opacity="${Math.abs(v)<step/100?0.65:0.16}"/><text x="${left-9}" y="${yy+4}" text-anchor="end">${esc(af(v))}</text>`;axis+=`<text x="${left-9}" y="${yy+4}" text-anchor="end">${esc(af(v))}</text>`;}
    const maps=rows.map(s=>new Map(s.rows.map(r=>[Number(r.start),r])));
    boundaries.forEach((x,i)=>{
      const gx=left+i*groupWidth;
      if(i%2===0)svg+=`<rect x="${gx}" y="${top}" width="${groupWidth}" height="${plotHeight}" fill="${fg}" fill-opacity="0.045"/>`;

      svg+=`<rect class="group-band" data-group="${i}" x="${gx}" y="${top}" width="${groupWidth}" height="${plotHeight}"/>`;
      // Auswahlmarke: kleiner Strich direkt unter der Nulllinie der gewählten Gruppe
      svg+=`<rect class="group-mark" data-group="${i}" x="${gx+groupWidth*.15}" y="${top+plotHeight+4}" width="${groupWidth*.7}" height="3" rx="1.5"/>`;
      let present=false;
      rows.forEach((s,j)=>{
        if(!maps[j].has(x))return;
        present=true;const point=maps[j].get(x),value=Number(point.change),xx=gx+groupGap/2+j*(barWidth+barGap),yy=Math.min(y(value),y(0)),hh=Math.abs(y(value)-y(0));
        const date=new Date(x);
        const dateLabel=period==="all"?String(date.getFullYear()):new Intl.DateTimeFormat("de-DE",period==="year"?{month:"long",year:"numeric"}:{day:"2-digit",month:"2-digit",year:"numeric"}).format(date);
        const ab=Number.isFinite(point.splitRatio)?`\nString A: ${fmt.format(value*point.splitRatio)} kWh\nString B: ${fmt.format(value*(1-point.splitRatio))} kWh`:"";
        const tip=`${dateLabel}\n${s.name}: ${fmt.format(value)} kWh${Number.isFinite(point.previous)?`\nVorjahr: ${fmt.format(point.previous)} kWh ${RctEnergyCompare.deltaText(value,point.previous)}`:""}${ab}${point.note?"\n"+point.note:""}`;
        let fill=esc(RctEnergyCompare.metricColor(s)||s.color||'#888888');
        if(Number.isFinite(point.splitRatio)&&value>0){
          const id=`pv-split-${i}-${j}`,boundary=(1-Math.max(0,Math.min(1,point.splitRatio)))*100;
          svg+=`<defs><linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="${boundary}%" stop-color="${fill}"/><stop offset="${boundary}%" stop-color="${esc(RCT_COLORS.stringA)}"/></linearGradient></defs>`;
          fill=`url(#${id})`;
        }
        svg+=`<rect class="energy-bar" data-group="${i}" tabindex="0" role="img" aria-label="${esc(tip)}" x="${xx}" y="${yy}" width="${barWidth}" height="${Math.max(value===0?0:1,hh)}" fill="${fill}" stroke="none" rx="0"/>`;
      });
      const date=new Date(x),label=period==="all"?String(date.getFullYear()):new Intl.DateTimeFormat("de-DE",period==="year"?{month:"short"}:period==="week"?{weekday:"short"}:{day:"2-digit",month:"2-digit"}).format(date);
      const center=gx+groupWidth/2;
      svg+=`<text class="group-label" data-group="${i}" x="${center}" y="${top+plotHeight+30}" text-anchor="${period==="month"?"end":"middle"}" font-size="11" font-weight="400" ${period==="month"?`transform="rotate(-45 ${center} ${top+plotHeight+30})"`:""}>${esc(label)}</text>`;
      if(period==="week")svg+=`<text class="group-label" data-group="${i}" x="${center}" y="${top+plotHeight+50}" text-anchor="middle">${esc(new Intl.DateTimeFormat("de-DE",{day:"2-digit",month:"2-digit"}).format(date))}</text>`;
      if(period==="year" && present){
        const points=maps.map(m=>m.get(x)).filter(Boolean);
        const partial=points.filter(p=>p.partial);
        if(partial.length){const p=partial[0];svg+=`<text x="${center}" y="${top+plotHeight+49}" text-anchor="middle" fill-opacity="0.75" font-size="11">${p.days}/${p.expected} Tage</text>`;}
      }

    });
    svg+="</g></svg>";
    return {svg,width,height,barWidth,groupWidth,axis,left};
  }
  static mergeDays(live, archive) {
    const byDay = new Map();
    for (const [list,source] of [[live,"Logger"],[archive,"WR-Archiv"]]) {
      for (const row of RctEnergyCompare.validRows(list)) {
        const key=rctDayKey(row.start);
        byDay.set(key,{...row,start:rctDateForKey(key).getTime(),source});
      }
    }
    return [...byDay.values()].sort((a,b)=>a.start-b.start);
  }
  // Kacheln (rctTiles) mit der Tagesenergie eines Tages für die Bilanz: gleiche Reihen, Farben und Werte wie die Statistik.
  // config wie setConfig (series, self_consumption, pv_split); Tag ohne Werte: Kacheln mit „–“.
  static async dayTiles(src, day, config) {
    const start=new Date(day.getFullYear(),day.getMonth(),day.getDate()),end=new Date(day.getFullYear(),day.getMonth(),day.getDate()+1);
    const own=config.self_consumption,split=config.pv_split,wr=id=>"wr:"+id;
    const ids=[...config.series,...(own?[own]:[])].flatMap(s=>[s.entity,s.archive_entity]);
    if(own)ids.push(own.consumption_entity,own.grid_import_entity);
    if(split)for(const id of [split.a_entity,split.b_entity])ids.push(id,wr(id));
    const data=await src.daily(start,end,[...new Set(ids.filter(Boolean))]);
    const value=(live,archive)=>{const r=RctEnergyCompare.mergeDays(live,archive).find(r=>r.start===start.getTime());return r?Number(r.change):NaN;};
    const fmt=v=>v.toLocaleString("de-DE",{maximumFractionDigits:2});
    const tile=(s,v)=>({name:s.name,color:RctEnergyCompare.metricColor(s),value:Number.isFinite(v)?fmt(v)+" kWh":null});
    const items=config.series.map(s=>{
      const v=value(data[s.entity],data[s.archive_entity]),it=tile(s,v);
      if(s.key==="pv"&&split){
        // Aufteilung nur, wenn A + B zum PV-Wert passt (Toleranz wie in der Statistik); eigene Werte vor dem WR-Archiv
        const pair=[id=>id,wr].map(f=>[value(data[f(split.a_entity)]),value(data[f(split.b_entity)])])
          .find(([a,b])=>a>=0&&b>=0&&a+b>0&&Math.abs(a+b-v)<=Math.max(.03,v*.05));
        it.strings=pair?`A ${fmt(v*pair[0]/(pair[0]+pair[1]))} · B ${fmt(v*pair[1]/(pair[0]+pair[1]))} kWh`:"\u00a0";
      }
      return it;
    });
    if(own)items.push(tile({...own,key:"self_consumption"},value(RctEnergyCompare.ownUse(data[own.consumption_entity],data[own.grid_import_entity]),data[own.archive_entity])));
    return items;
  }
  static aggregateDays(rows, start, end, grain, now) {
    const groups=new Map();
    for(const row of rows){
      const d=new Date(row.start);
      if(d<start || d>=end || d>now)continue;
      const bucket=grain==="year"?new Date(d.getFullYear(),0,1):grain==="month"?new Date(d.getFullYear(),d.getMonth(),1):new Date(d.getFullYear(),d.getMonth(),d.getDate());
      const key=bucket.getTime();
      if(!groups.has(key))groups.set(key,{start:key,change:0,days:0,sources:new Set()});
      const group=groups.get(key);group.change+=Number(row.change);group.days++;group.sources.add(row.source);
    }
    return [...groups.values()].map(g=>{
      const d=new Date(g.start),next=new Date(d);
      if(grain==="year")next.setFullYear(next.getFullYear()+1);
      else if(grain==="month")next.setMonth(next.getMonth()+1);
      else next.setDate(next.getDate()+1);
      let expected=0;const cursor=new Date(d);
      while(cursor<next && cursor<=now){expected++;cursor.setDate(cursor.getDate()+1);}
      return {...g,expected,partial:g.days<expected,note:`${[...g.sources].join(" + ")} · ${g.days}/${expected} Tage`};
    }).sort((a,b)=>a.start-b.start);
  }
  static monthlyRows(series, months, start, end) {
    const groups=new Map(series.rows.map(r=>[r.start,r]));
    for(const [month,values] of Object.entries(months||{})){
      const [year,m]=month.split("-").map(Number),date=new Date(year,m-1,1),value=values[series.key];
      if(date<start||date>=end||value===undefined||value===null||!Number.isFinite(Number(value)))continue;
      groups.set(date.getTime(),{start:date.getTime(),change:Number(value),partial:false,note:values.note||"Monatswert aus dem WR-Archiv"});
    }
    return [...groups.values()].sort((a,b)=>a.start-b.start);
  }
  // Laufender Monat: Der Archivwert reicht nur bis zum letzten Archiv-Abruf, heute fehlt darin. Deshalb gilt der Monatszähler
  // des WR, ohne ihn das Größere aus Archiv und Summe der Tage. Ergebnis: months mit ersetztem laufendem Monat (Kopie).
  static currentMonth(months, merged, src, now) {
    const since=new Date(now.getFullYear(),now.getMonth(),1),key=`${now.getFullYear()}-${String(now.getMonth()+1).padStart(2,"0")}`;
    const archive=months?.[key]||{},values={...archive};
    for(const s of merged){
      const stored=Number(archive[s.key]??NaN),spec=s.annual_counter;
      const counter=spec?RctEnergyCompare.annualCounter(src,{...spec,entities:spec.entities.map(e=>({...e,entity:e.entity.replace(/_year$/,"_month")}))},since):null;
      const days=s.rows.filter(r=>r.start>=+since&&r.start<=+now);
      const best=counter!==null&&!(counter<stored-.05)?counter
        :Math.max(...[stored,days.length?days.reduce((sum,r)=>sum+Number(r.change),0):NaN].filter(Number.isFinite));
      if(Number.isFinite(best))values[s.key]=best;
    }
    return Object.keys(values).length?{...months,[key]:{...values,note:"Laufender Monat bis heute"}}:months;
  }
  // Summe der Zählerstände (kWh) aus src.latest; null, wenn einer fehlt, die Einheit unbekannt ist oder der Stand aus der
  // Zeit vor `since` stammt (WR seit dem letzten Monats-/Jahreswechsel nicht verbunden).
  static annualCounter(src, spec, since=null) {
    if(!spec?.entities?.length)return null;
    let total=0;
    for(const item of spec.entities){
      const state=src?.latest?.[item.entity];
      if(!state || state.value===null || state.value===undefined)return null;
      if(since && state.ts && Date.parse(state.ts)<+since)return null;
      const value=Number(state.value),unit=state.unit;
      const factor={Wh:0.001,kWh:1,MWh:1000}[unit];
      if(!Number.isFinite(value)||factor===undefined)return null;
      total+=value*factor*(item.factor??1);
    }
    total=spec.absolute?Math.abs(total):total;
    return total>=0?total:null;
  }
  static annualRows(series, years, src, now) {
    const y=now.getFullYear(), byYear=new Map();
    for(const row of series.rows){
      const year=new Date(row.start).getFullYear();
      byYear.set(year,{...row,note:row.note+" · nur vorhandene Tage"});
    }
    for(const [year,values] of Object.entries(years||{})){
      const value=values[series.key];
      if(Number(year)>y || value===undefined || value===null || !Number.isFinite(Number(value)))continue;
      byYear.set(Number(year),{start:new Date(Number(year),0,1).getTime(),change:Number(value),
        note:Number(year)===y?"Jahreswert aus dem WR-Archiv":"Jahreswert aus dem WR-Archiv"});
    }
    const current=RctEnergyCompare.annualCounter(src,series.annual_counter,new Date(y,0,1));
    const portal=years?.[y]?.[series.key];
    // Reject counters lower than the portal checkpoint (e.g. reset/partial meter).
    if(current!==null && (portal===undefined || current>=Number(portal))){
      byYear.set(y,{start:new Date(y,0,1).getTime(),change:current,
        note:series.key==="self_consumption"?"Aktueller Jahreszähler: Verbrauch minus Netzbezug":"Aktueller RCT-Jahreszähler"});
    }
    return [...byYear.values()].sort((a,b)=>a.start-b.start);
  }
  static stringSummary(pv,summary,split,src,period,start,now){
    if(!split||!summary?.rows?.length)return null;
    const expected=summary.rows.reduce((v,p)=>v+Number(p.change),0);
    let a=null,b=null;
    if(pv?.rows?.length&&pv.rows.every(p=>Number(p.change)===0||Number.isFinite(p.splitRatio))){
      a=pv.rows.reduce((v,p)=>v+Number(p.change)*(p.splitRatio||0),0);
      b=pv.rows.reduce((v,p)=>v+Number(p.change)*(1-(p.splitRatio||0)),0);
    }
    if(start.getFullYear()===now.getFullYear()&&(period==='year'||period==='month'&&start.getMonth()===now.getMonth())){
      const suffix=period==='year'?'year':'month';
      const read=id=>typeof id==='string'?RctEnergyCompare.annualCounter(src,{entities:[{entity:id.replace(/_total$/,'_'+suffix)}]},new Date(now.getFullYear(),period==='year'?0:now.getMonth(),1)):null;
      const ca=read(split.a_entity),cb=read(split.b_entity);
      if(ca!==null&&cb!==null){a=ca;b=cb;}
    }
    return a!==null&&b!==null&&Number.isFinite(expected)&&Math.abs(a+b-expected)<=Math.max(.03,expected*.05)?{a,b}:null;
  }
  // Hinweis, dass ein laufender Zeitraum nur bis zum heutigen Datum verglichen wird
  _untilToday() { return `Vorjahr bis ${new Intl.DateTimeFormat("de-DE", {day: "2-digit", month: "2-digit"}).format(new Date())}`; }
  // Kachelwerte: Alle Jahre ohne, sonst mit bis zu zwei Nachkommastellen
  _format(value) { return new Intl.NumberFormat("de-DE", {maximumFractionDigits: this._period === "all" ? 0 : 2}).format(value); }
  // Zusatzzeile der PV-Kachel; ohne gültige Aufteilung ein Platzhalter, damit die Kachelhöhe beim Wechseln gleich bleibt
  _stringLine(series, a, b) {
    if (series.key !== "pv" || !this._config.pv_split) return null;
    return Number.isFinite(a) && Number.isFinite(b) ? `A ${this._format(a)} · B ${this._format(b)} kWh` : "\u00a0";
  }
  _renderSummary(rows) {
    // ohne Werte NaN statt 0: sonst stünde neben „–“ eine Abweichung von −100 %
    const sum = s => s.rows.length ? s.rows.reduce((total, r) => total + Number(r.change), 0) : NaN;
    this._root.querySelector(".summary").innerHTML = rctTiles("total", `Gesamt ${this._label}`, rows.some(s => Number.isFinite(s.previousTotal)) && this._current ? this._untilToday() : "", rows.map(s => ({
      name: s.name, color: RctEnergyCompare.metricColor(s),
      value: s.rows.length ? this._format(sum(s)) + " kWh" : null,
      previous: this._period === "all" ? null : this._previousLine(sum(s), s.previousTotal),
      strings: this._stringLine(s, s.stringTotals?.a, s.stringTotals?.b)
    })));
  }
  // Index des neuesten Balkens mit Werten (Startauswahl); null ohne Daten
  _newestGroup() {
    const d = this._plotState;
    if (!d) return null;
    const starts = new Set(d.rows.flatMap(s => s.rows.map(r => Number(r.start))));
    const i = d.boundaries.findLastIndex(x => starts.has(x));
    return i < 0 ? null : i;
  }
  // Gewählten Balken in die Mitte holen (Handy: Jahr und Monat sind breiter als die Karte)
  _scrollToSelection() {
    const scroller = this._root.querySelector(".scroller"), svg = scroller.querySelector(".chart svg");
    const i = this._selGroup ?? 0, gw = Number(svg?.dataset.gw) || 0, left = Number(svg?.dataset.left) || 0;
    scroller.scrollLeft = svg ? left + (i + .5) * gw - (left + scroller.clientWidth) / 2 : 0;
  }
  _groupTitle(start) {
    const date = new Date(start);
    if (this._period === "all") return `Jahr ${date.getFullYear()}`;
    return new Intl.DateTimeFormat("de-DE", this._period === "year" ? {month: "long", year: "numeric"}
      : {weekday: "long", day: "2-digit", month: "2-digit", year: "numeric"}).format(date);
  }
  _detailHTML(i) {
    const d = this._plotState, x = d?.boundaries?.[i];
    if (x === undefined) return "";
    const points = d.rows.map(s => s.rows.find(r => Number(r.start) === x));
    const partial = points.find(p => p?.partial && p.days !== undefined);
    const target = this._config.drill ? this._target(i) : null;
    const now = Date.now(), until = now >= x && now < (d.boundaries[i + 1] ?? d.end) && points.some(p => Number.isFinite(p?.previous));
    const hint = [target && !target.run ? target.sub : partial ? `${partial.days}/${partial.expected} Tage` : "", until ? this._untilToday() : ""];
    return rctTiles("selected", this._groupTitle(x), hint.filter(Boolean).join(" · "), d.rows.map((s, j) => {
      const p = points[j], v = Number(p?.change);
      return {name: s.name, color: RctEnergyCompare.metricColor(s) || "#888888", note: p?.note,
        value: p ? this._format(v) + " kWh" : null, previous: this._previousLine(v, p?.previous),
        strings: this._stringLine(s, v * p?.splitRatio, v * (1 - p?.splitRatio))};
    }));
  }
  // --- Sprung ins Detail (config.drill) ---
  // Nächste Ebene zu Balken i; null ohne Werte. run fehlt, wenn es für den Tag keinen Verlauf gibt.
  _target(i) {
    const d = this._plotState, x = d?.boundaries?.[i];
    if (x === undefined || !d.rows.some(s => s.rows.some(r => Number(r.start) === x))) return null;
    const date = new Date(x), title = this._groupTitle(x);
    if (d.period === "all") return {date, title, text: "Jahr öffnen", sub: "Balken je Monat", run: () => this.show("year", date)};
    if (d.period === "year") return {date, title, text: "Monat öffnen", sub: "Balken je Tag", run: () => this.show("month", date)};
    const has = !d.days || d.days.has(rctDayKey(x)); // Auskunft fehlt (Fehler beim Laden): Sprung trotzdem anbieten
    return {date, title, text: "Tagesverlauf öffnen", sub: has ? "Bilanz und Speicher im Tagesgang" : "Kein Verlauf gespeichert",
      run: has ? () => this.dispatchEvent(new CustomEvent("rct-open-day", {detail: {date, from: d.period}})) : null};
  }
  // Nächsthöhere Ebene des gezeigten Zeitraums
  _parent() {
    const a = this._anchor;
    return {week: {period: "month", name: new Intl.DateTimeFormat("de-DE", {month: "long", year: "numeric"}).format(a)},
      month: {period: "year", name: String(a.getFullYear())}, year: {period: "all", name: "Alle Jahre"}}[this._period];
  }
  // Zeitraum öffnen; want (Date) wählt darin den passenden Balken aus
  show(period, date, want = null) {
    this._period = period; this._anchor = new Date(date); this._drilled = period !== "all"; this._barZoom = 1;
    this._render(); this._want = want && +want;
  }
  // Rücksprung entfernen; der gezeigte Zeitraum bleibt
  clearBack() { this._drilled = false; this._root?.querySelector(".up")?.remove(); }
  // Eine Ebene höher: ausgewählt ist der Balken, aus dem man kam bzw. zu dem man geblättert hat
  _goUp() {
    const p = this._parent(), {start} = RctEnergyCompare.range(this._period, this._anchor);
    if (p) this.show(p.period, start, start);
  }
  _openMenu(i, x, y) {
    const t = this._target(i), p = this._parent();
    if (!t) return;
    this._selGroup = i; this._applyGroup(this._root.querySelector(".chart svg"));
    const items = [t];
    if (this._period === "month") {
      const {start, end} = RctEnergyCompare.range("week", t.date), last = new Date(end); last.setDate(last.getDate() - 1);
      const dm = d => new Intl.DateTimeFormat("de-DE", {day: "2-digit", month: "2-digit"}).format(d);
      items.push({text: "Woche öffnen", sub: `${dm(start)} – ${dm(last)}`, run: () => this.show("week", t.date, t.date)});
    }
    // Aus der Woche in den Monat des gewählten Tages (eine Woche kann über zwei Monate gehen)
    if (p) items.push(this._period === "week"
      ? {text: "Monat öffnen", sub: new Intl.DateTimeFormat("de-DE", {month: "long", year: "numeric"}).format(t.date), run: () => this.show("month", t.date, t.date)}
      : {text: "Eine Ebene höher", sub: p.name, run: () => this._goUp()});
    rctMenu(x, y, t.title, items);
  }
  _groupAt(e) {
    const svg = this._root.querySelector(".chart svg"); if (!svg) return null;
    const i = Math.floor((e.clientX - svg.getBoundingClientRect().left - Number(svg.dataset.left)) / Number(svg.dataset.gw));
    return i >= 0 && i < Number(svg.dataset.n) ? i : null;
  }
  // Bedienung; hängt einmal am Shadow-Root und übersteht so jedes Neuzeichnen.
  //   Maus:   Klick auf Marke oder Balken springt, Rechtsklick öffnet das Menü
  //   Finger: Tippen wählt aus, Tippen auf die Marke springt, gedrückt halten öffnet das Menü
  _bindDrill() {
    const root = this._root, HOLD_MS = 500, SLOP = 10;
    let touch = false, hold = null, held = false, before = false, x0 = 0, y0 = 0;
    const inChart = e => e.target.closest?.(".chart svg");
    root.addEventListener("pointerdown", e => {
      clearTimeout(hold); held = false; touch = e.pointerType === "touch";
      if (!inChart(e)) return;
      const i = this._groupAt(e); before = i === this._selGroup; // schon vor dem Tippen ausgewählt?
      if (!touch || !e.isPrimary) return;
      x0 = e.clientX; y0 = e.clientY;
      hold = setTimeout(() => { held = true; try { navigator.vibrate?.(12); } catch (err) {} this._openMenu(i, x0, y0); }, HOLD_MS);
    }, true);
    root.addEventListener("pointermove", e => {
      if (Math.hypot(e.clientX - x0, e.clientY - y0) > SLOP) clearTimeout(hold);
      const svg = inChart(e); if (svg) svg.style.cursor = this._target(this._groupAt(e))?.run ? "pointer" : "";
    });
    for (const n of ["pointerup", "pointercancel"]) root.addEventListener(n, () => clearTimeout(hold));
    root.addEventListener("contextmenu", e => {
      if (!inChart(e)) return;
      e.preventDefault(); clearTimeout(hold); held = touch;
      this._openMenu(this._groupAt(e) ?? this._selGroup, e.clientX, e.clientY);
    });
    root.addEventListener("click", e => {
      if (e.target.closest(".up")) { this._goUp(); return; }
      // Zweiter Klick eines Doppelklicks: träfe sonst schon den Balken der nächsten Ebene
      if (!inChart(e) || held || e.detail > 1) return;
      if (e.target.closest(".mark-hit") ? before || !touch : !touch) this._target(this._groupAt(e) ?? this._selGroup)?.run?.();
    });
    root.addEventListener("keydown", e => {
      if ((e.key === "Enter" || e.key === " ") && e.target.matches?.(".energy-bar, .mark-hit")) {
        e.preventDefault(); this._target(Number(e.target.dataset.group))?.run?.();
      }
    });
  }
  // Auswahlmarke: mit Ziel 14 px hoch samt Symbol (Pfeil = nächste Ebene, Kurve = Bilanz des Tages), sonst dünner Strich.
  // Die Trefferfläche reicht über die Beschriftung, damit die Marke selbst schlank bleiben kann.
  _drawMark(svg) {
    svg.querySelectorAll(".mark-icon, .mark-hit").forEach(e => e.remove());
    const i = this._selGroup, set = (el, o) => { for (const [k, v] of Object.entries(o)) el.setAttribute(k, v); return el; };
    svg.querySelectorAll(".group-mark").forEach(m => set(m, {height: 3, rx: 1.5}));
    const mark = svg.querySelector(`.group-mark[data-group="${i}"]`), t = this._target(i);
    if (!mark || !t?.run) return;
    const gw = Number(svg.dataset.gw), cx = Number(svg.dataset.left) + (i + .5) * gw, y = Number(mark.getAttribute("y"));
    const w = Math.min(gw - 2, Math.max(26, gw * .7)), hit = Math.max(gw, 44), el = n => document.createElementNS("http://www.w3.org/2000/svg", n);
    set(mark, {x: cx - w / 2, width: w, height: 14, rx: 7});
    const day = this._period === "week" || this._period === "month";
    svg.append(
      set(el("path"), {class: "mark-icon", transform: `translate(${cx},${y + 7})`, d: day ? "M-8,3.5C-4,3.5 -3.5,-3.5 0,-3.5S4,3.5 8,3.5" : "M-4.5,-2L0,2.5L4.5,-2"}),
      set(el("rect"), {class: "mark-hit", "data-group": i, x: cx - hit / 2, y: y - 4, width: hit, height: 44, rx: 8, tabindex: 0, role: "button", "aria-label": `${t.title}: ${t.text}`}));
  }
  _applyGroup(svg) {
    if (this._want != null) { // nach einem Sprung nach oben: diesen Balken auswählen
      const want = this._plotState.boundaries.indexOf(this._want); this._want = null;
      if (want >= 0) this._selGroup = want;
    }
    this._selGroup ??= this._newestGroup();
    const i = this._selGroup, panel = this._root.querySelector(".detail"), has = i !== null;
    svg.classList.toggle("is-highlighted", has);
    svg.querySelectorAll(".energy-bar, .group-band, .group-label, .group-mark").forEach(b => b.classList.toggle("is-active", has && Number(b.dataset.group) === i));
    if (panel) { panel.innerHTML = this._detailHTML(i); panel.hidden = !has; }
    if (this._config.drill) this._drawMark(svg);
  }
  _bindBarInteraction(mount) {
    const svg = mount.querySelector("svg");
    if (!svg) return;
    const select = i => { if (this._selGroup === i) return; this._selGroup = i; this._applyGroup(svg); };
    const pick = e => {
      const box = svg.getBoundingClientRect(), left = Number(svg.dataset.left), gw = Number(svg.dataset.gw), n = Number(svg.dataset.n);
      const i = Math.floor((e.clientX - box.left - left) / gw);
      if (i >= 0 && i < n) select(i);
    };
    rctPinch(svg,{
      base:()=>{if(!this._plotState||this._rings)return null;const z=this._barZoom??1;return {z,min:Math.min(1,z),max:3};},
      start:x=>{const sc=this._root.querySelector(".scroller");return {ox:sc.scrollLeft+x-sc.getBoundingClientRect().left,x0:x,w:mount.offsetWidth};},
      preview:(k,x,c)=>{svg.style.transformOrigin=c.ox+"px 0";svg.style.transform=`translateX(${x-c.x0}px) scaleX(${k})`;},
      commit:(next,x,c,z0)=>{
        svg.style.transform="";if(Math.abs(next-z0)<z0*.01)return;
        const sc=this._root.querySelector(".scroller");
        this._barZoom=Math.round(next*1000)/1000;this._drawBars();
        const nw=this._root.querySelector(".chart").offsetWidth;
        const L0=Number(svg.dataset.left)||64;sc.scrollLeft=Math.max(0,L0+(c.ox-L0)*((nw-L0-16)/Math.max(1,c.w-L0-16))-(x-sc.getBoundingClientRect().left));
      }
    });
    rctDoubleTap(svg,()=>{if(this._rings||(this._barZoom??1)===1)return;this._barZoom=1;this._drawBars();});
    svg.addEventListener("pointerdown", pick);
    svg.addEventListener("pointermove", pick);
    svg.addEventListener("focusin", e => { const bar = e.target.closest?.(".energy-bar"); if (bar) select(Number(bar.dataset.group)); });
    svg.addEventListener("keydown", e => { if (e.key === "Escape") select(null); });
    this._applyGroup(svg);
  }
  async _loadPortal() {
    const url = this._config.portal_data_url, shared = url ? await RctEnergyCompare.fetchPortal(url) : {}, portal = {};
    for (const key of RctEnergyCompare.portalKeys) {
      const value = this._config[key] !== undefined ? this._config[key] : shared[key];
      if (value !== undefined) portal[key] = value;
    }
    return portal;
  }
  // Stehengebliebenes Bild des vorigen Zeitraums freigeben (Inhalt ersetzt der Aufrufer im selben Schritt)
  _unstale(mount, dropAxis) {
    if (!mount.dataset.stale) return;
    delete mount.dataset.stale; mount.classList.remove("stale");
    if (dropAxis) this._root.querySelector(".sbox .yaxis")?.remove();
  }
  async _loadData(mount, generation) {
    if (!this._src || !mount || generation !== this._generation) {
      if (mount && !this._src) mount.textContent = "Daten werden geladen …";
      return;
    }
    if (this._dataLoading === generation) return;
    this._dataLoading = generation; this._failed = false;
    if (!mount.dataset.stale) mount.textContent = "Energiewerte werden geladen …";
    let portal;
    try { portal = await this._loadPortal(); }
    catch (error) { if (generation === this._generation) { this._failed = true; this._unstale(mount, true); mount.textContent = `Archivdaten konnten nicht geladen werden: ${error.message || String(error)}`; } return; }
    if (generation !== this._generation) return;
    const period=this._period,all=period==="all",now=new Date();
    let {start,end}=RctEnergyCompare.range(period,this._anchor);
    const own=this._config.self_consumption;
    const sources=this._config.series;
    const ids=new Set(sources.map(s=>s.entity));
    for(const s of sources)if(s.archive_entity)ids.add(s.archive_entity);
    if(own){ids.add(own.consumption_entity);ids.add(own.grid_import_entity);if(own.archive_entity)ids.add(own.archive_entity);}
    const split=this._config.pv_split;
    if(split){ids.add(split.a_entity);ids.add(split.b_entity);}
    const years=portal.portal_years||{};
    try {
      // Always merge at day level before grouping by month/year. A portal day wins an overlap.
      // Tage mit Verlauf (Sprung in die Bilanz); scheitert nur diese Auskunft, bleibt das Diagramm davon unberührt
      const daysLoading=this._config.drill&&(period==="week"||period==="month")
        ?this._src.days(start,new Date(Math.min(end.getTime(),now.getTime()))).catch(()=>null):null;
      // Tageswerte des Vorjahres für den Vergleich; scheitert nur diese Abfrage, fehlt nur der Vergleich
      const comparing=this._comparing(),olderLoading=comparing&&!all
        ?this._src.daily(new Date(start.getFullYear()-1,0,1),start,[...ids]).catch(()=>null):null;
      const data=await this._src.daily(all?new Date(Math.min(now.getFullYear(),...Object.keys(years).map(Number)),0,1).toISOString():start,new Date(Math.min(end.getTime(),now.getTime())),[...ids]),days=await daysLoading,older=await olderLoading;
      if(generation!==this._generation)return;
      this._unstale(mount,false);
      const mergeSeries=data=>{
        const list=sources.map(s=>({...s,rows:RctEnergyCompare.mergeDays(data[s.entity],data[s.archive_entity])}));
        if(own)list.push({...own,key:"self_consumption",entity:own.consumption_entity,
          name:own.name||"Eigenversorgung",color:own.color||"#e8cf00",
          rows:RctEnergyCompare.mergeDays(RctEnergyCompare.ownUse(data[own.consumption_entity],data[own.grid_import_entity]),data[own.archive_entity])});
        return list;
      };
      const merged=mergeSeries(data);
      portal.portal_months=RctEnergyCompare.currentMonth(portal.portal_months,merged,this._src,now);
      const grain=all?"year":period==="year"?"month":"day";
      let rows=merged.map(s=>({...s,rows:RctEnergyCompare.aggregateDays(s.rows,start,end,grain,now)}));
      if(period==="year")rows=rows.map(s=>({...s,rows:RctEnergyCompare.monthlyRows(s,portal.portal_months,start,end)}));
      const annual=merged.map(s=>({...s,rows:RctEnergyCompare.annualRows({...s,rows:RctEnergyCompare.aggregateDays(s.rows,
        all?new Date(1970,0,1):start,end,"year",now)},years,this._src,now)}));
      if(all){
        rows=annual;
        const available=rows.flatMap(s=>s.rows.map(r=>new Date(r.start).getFullYear()));
        if(available.length){const firstYear=Math.min(...available);start=new Date(firstYear,0,1);end=new Date(now.getFullYear()+1,0,1);
          this._label=`${firstYear} – ${now.getFullYear()}`;this._root.querySelector(".label").textContent=this._label;}
      }
      // "Alle Jahre": use the configured historical annual A/B totals.
      // Current-year RCT counters take precedence when they match the PV bar.
      // Store the validated split on each PV row so the chart AND summary
      // use exactly the same values (no double counting).
      if(split && all){
        const pv=rows.find(s=>s.key==="pv");
        const historic=portal.portal_string_years||{};
        const readYear=id=>typeof id==="string"
          ? RctEnergyCompare.annualCounter(this._src,{entities:[{entity:id.replace(/_total$/,"_year")}]})
          : null;
        const currentA=readYear(split.a_entity),currentB=readYear(split.b_entity);
        const plausible=(a,b,total)=>Number.isFinite(a)&&Number.isFinite(b)&&
          a>=0&&b>=0&&a+b>0&&Number.isFinite(total)&&total>0&&
          Math.abs(a+b-total)<=Math.max(.03,total*.05);
        if(pv)for(const p of pv.rows){
          const year=new Date(p.start).getFullYear();
          const stored=historic[year];
          const curA=year===now.getFullYear()?currentA:null;
          const curB=year===now.getFullYear()?currentB:null;
          const archiveA=stored?.a===undefined?NaN:Number(stored.a);
          const archiveB=stored?.b===undefined?NaN:Number(stored.b);
          if(plausible(curA,curB,Number(p.change))){
            p.splitRatio=curA/(curA+curB);
          }else if(plausible(archiveA,archiveB,Number(p.change))){
            p.splitRatio=archiveA/(archiveA+archiveB);
          }
        }
      }
      if(split && !all){
        const aa=RctEnergyCompare.aggregateDays(RctEnergyCompare.mergeDays(data[split.a_entity],[]),start,end,grain,now);
        const bb=RctEnergyCompare.aggregateDays(RctEnergyCompare.mergeDays(data[split.b_entity],[]),start,end,grain,now);
        const pv=rows.find(s=>s.key==="pv");
        if(pv)for(const p of pv.rows){
          const a=aa.find(a=>a.start===p.start),b=bb.find(b=>b.start===p.start);
          if(a && b && a.days===p.days && b.days===p.days && a.change>=0 && b.change>=0 && a.change+b.change>0 && Math.abs(a.change+b.change-p.change)<=Math.max(.03,p.change*.05))
            p.splitRatio=a.change/(a.change+b.change);
          // Exact daily string readings from the inverter archive (no monthly-ratio estimation).
          // Only fill days that have no valid split from the logger's own daily values, and verify against
          // the actual PV daily bar with the shared 5% tolerance.
          if((period==="week" || period==="month") && !Number.isFinite(p.splitRatio)){
            const key=rctDayKey(p.start);
            const historicDay=portal.portal_string_days?.[key];
            if(historicDay){
              const av=Number(historicDay.a),bv=Number(historicDay.b);
              if(Number.isFinite(av)&&Number.isFinite(bv)&&av>=0&&bv>=0&&av+bv>0&&
                 Math.abs(av+bv-Number(p.change))<=Math.max(.03,Number(p.change)*.05))
                p.splitRatio=av/(av+bv);
            }
          }
          // Historical monthly archive values: use recorded A/B instead of requiring
          // complete own daily values. Keep the displayed PV total unchanged.
          if(period==="year" && !Number.isFinite(p.splitRatio)){
            const d=new Date(p.start);
            const key=`${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,"0")}`;
            const historic=portal.portal_string_months?.[key];
            const av=Number(historic?.a),bv=Number(historic?.b);
            if(historic && Number.isFinite(av) && Number.isFinite(bv) && av>=0 && bv>=0 &&
               av+bv>0 && Math.abs(av+bv-p.change)<=Math.max(.03,p.change*.05))
              p.splitRatio=av/(av+bv);
          }
        }
      }
      // For the current month's bar in the year view, use the same validated
      // RCT monthly A/B counters as the summary boxes. Portal totals remain
      // authoritative: never scale partial string readings to historical PV.
      if(split && period==="year" && start.getFullYear()===now.getFullYear()){
        const pv=rows.find(s=>s.key==="pv");
        const monthStart=new Date(now.getFullYear(),now.getMonth(),1).getTime();
        const currentMonth=pv?.rows.find(p=>p.start===monthStart);
        if(currentMonth && currentMonth.change>0){
          const read=id=>typeof id==="string"
            ? RctEnergyCompare.annualCounter(this._src,{entities:[{entity:id.replace(/_total$/,"_month")}]})
            : null;
          const a=read(split.a_entity),b=read(split.b_entity);
          if(a!==null && b!==null && a>=0 && b>=0 && a+b>0 &&
             Math.abs(a+b-currentMonth.change)<=Math.max(.03,currentMonth.change*.05)){
            currentMonth.splitRatio=a/(a+b);
          }
        }
      }
      const selectedYear=start.getFullYear();
      let summary=period==="year"?annual.map(s=>({...s,rows:s.rows.filter(r=>new Date(r.start).getFullYear()===selectedYear)})):rows;
      if(period==="month"){
        const key=`${start.getFullYear()}-${String(start.getMonth()+1).padStart(2,"0")}`;
        if(portal.portal_months?.[key]){
          summary=rows.map(s=>({...s,rows:RctEnergyCompare.monthlyRows({...s,rows:[]},portal.portal_months,start,end)}));
        }
      }
      if(comparing&&(all||older)){
        const past=new Map((all?merged:mergeSeries(older)).map(s=>[s.key,s.rows]));
        const previous=(key,date)=>all?RctEnergyCompare.previousYear(key,past.get(key),portal.portal_months,years,date.getFullYear()-1,now)
          :RctEnergyCompare.previousMonth(key,past.get(key),portal.portal_months,date.getFullYear()-1,date.getMonth(),now);
        rows=rows.map(s=>({...s,rows:s.rows.map(r=>({...r,previous:previous(s.key,new Date(r.start))??undefined}))}));
        // Jahressumme gegen das Vorjahr; über alle Jahre gibt es keine Vergleichssumme
        summary=all?rows:summary.map(s=>({...s,previousTotal:RctEnergyCompare.previousYear(s.key,past.get(s.key),portal.portal_months,years,selectedYear-1,now)??undefined}));
      }
      const pvSummary=summary.find(s=>s.key==='pv');
      if(pvSummary){
        pvSummary.stringTotals=RctEnergyCompare.stringSummary(rows.find(s=>s.key==='pv'),pvSummary,split,this._src,period,start,now);
        if(split && period==="month" && !pvSummary.stringTotals){
          const key=`${start.getFullYear()}-${String(start.getMonth()+1).padStart(2,"0")}`;
          const historic=portal.portal_string_months?.[key];
          const av=Number(historic?.a),bv=Number(historic?.b);
          const total=pvSummary.rows.reduce((sum,r)=>sum+Number(r.change),0);
          if(historic && Number.isFinite(av) && Number.isFinite(bv) && av>=0 && bv>=0 &&
             av+bv>0 && Math.abs(av+bv-total)<=Math.max(.03,total*.05))
            pvSummary.stringTotals={a:av,b:bv};
        }
      }
      this._renderSummary(summary);
      if(!rows.some(s=>s.rows.length)){mount.textContent="";this._root.querySelector(".sbox .yaxis")?.remove();this._hasChart=true;return;}
      const boundaries=[],cursor=new Date(start);
      while(cursor<end && boundaries.length<500){boundaries.push(cursor.getTime());
        if(all)cursor.setFullYear(cursor.getFullYear()+1);
        else if(period==="year")cursor.setMonth(cursor.getMonth()+1);
        else cursor.setDate(cursor.getDate()+1);}
      if(this.localName!=='rct-autarky'){
        this._plotState={rows,boundaries,end:end.getTime(),period,days};this._drawBars();
      }
      this._hasChart=true;this._barHold=false;if(this._barView!==undefined)this._restoreBarView();else this._scrollToSelection();
    }catch(error){if(generation===this._generation){this._barHold=false;this._failed=true;this._unstale(mount,true);mount.textContent=`Energiewerte konnten nicht geladen werden: ${error.message||error.code||String(error)}`;}}
  }

}
if (!customElements.get("rct-energy-compare")) customElements.define("rct-energy-compare", RctEnergyCompare);

class RctAutarky extends RctEnergyCompare {
  static ratios(totals){
    const ratio=(part,total)=>Number.isFinite(part)&&Number.isFinite(total)&&total>0&&part>=0&&part<=total?part/total:null;
    const self=Number.isFinite(totals.self_consumption)?totals.self_consumption:totals.consumption-totals.import;
    return {autarky:ratio(self,totals.consumption),own:ratio(totals.pv-totals.export,totals.pv),self};
  }
  _renderSummary(rows){
    const totals=Object.fromEntries(rows.map(s=>[s.key,s.rows.length?s.rows.reduce((sum,r)=>sum+Number(r.change),0):NaN]));
    const ratios=RctAutarky.ratios(totals),fmt=n=>Number.isFinite(n)?n.toLocaleString('de-DE',{maximumFractionDigits:2})+' kWh':'—';
    const ring=(title,value,color,first,second)=>{
      const valid=value!==null,pct=valid?(value*100).toLocaleString('de-DE',{maximumFractionDigits:1})+' %':'—';
      return `<section style="flex:1 1 155px;text-align:center;padding:8px 5px;border:1px solid var(--divider-color);border-radius:12px">`+
        `<h3 style="font-weight:500;margin:0 0 12px">${title}</h3>`+
        `<svg viewBox="0 0 200 200" style="width:min(100%,140px);height:auto;margin:auto" role="img" aria-label="${title}: ${pct}"><circle cx="100" cy="100" r="76" fill="none" stroke="var(--divider-color,#666)" stroke-width="12"/>${valid?`<circle cx="100" cy="100" r="76" fill="none" stroke="${color}" stroke-width="12" pathLength="100" stroke-dasharray="${value*100} 100" transform="rotate(-90 100 100)"/>`:''}`+
        `<text x="100" y="108" text-anchor="middle" fill="var(--primary-text-color)" font-size="25">${pct}</text>`+
        `</svg>`+
        `<div style="font-size:11px;line-height:1.5">${first}<br>${second}</div></section>`;
    };
    this._rings=`<div style="display:flex;gap:8px;flex-wrap:wrap;color:var(--primary-text-color)">${ring('Autarkie',ratios.autarky,RCT_COLORS.autarky,'Eigenversorgung: '+fmt(ratios.self),'Verbrauch: '+fmt(totals.consumption))}${ring('Eigenverbrauchsquote',ratios.own,RCT_COLORS.own,'PV im System genutzt: '+fmt(totals.pv-totals.export),'PV-Ertrag: '+fmt(totals.pv))}</div>`;
    const summary=this._root.querySelector('.summary');summary.innerHTML='';summary.hidden=true;summary.style.display='none';
  }
  async _loadData(mount,generation){await super._loadData(mount,generation);if(generation!==this._generation||!this._rings)return;mount.style.width='100%';mount.style.minHeight='0';mount.innerHTML=this._rings;this._ringsH=mount.offsetHeight;this._root.querySelector('.scroller').style.overflow='visible';}
  // Während des Ladens die zuletzt gezeichnete Ringhöhe halten (sonst gilt min-height 420px der Balkenkarte und der Kasten springt)
  _render(){this._rings=null;super._render();const m=this._root.querySelector('.chart');if(m){m.style.minHeight=(this._ringsH||230)+'px';m.style.width='100%';}}
}
if(!customElements.get('rct-autarky'))customElements.define('rct-autarky',RctAutarky);

