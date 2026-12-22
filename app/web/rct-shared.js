/*
 * rct-shared.js · Gemeinsame Bausteine aller RCT-Karten (Farben, Kasten-Layout, Gesten, Helfer).
 */
// Farb-Variablen kommen aus index.html (helles/dunkles Schema); die Werte hinter dem Komma sind Rückfallfarben.
export const RCT_COLORS={
  solar:'var(--energy-solar-color, #ff9800)',
  stringA:'color-mix(in srgb, var(--energy-solar-color, #ff9800) 75%, white)',
  imported:'var(--energy-grid-consumption-color, #488fc2)',
  exported:'var(--energy-grid-return-color, #8353d1)',
  batteryIn:'var(--energy-battery-in-color, #b35472)',
  batteryOut:'var(--energy-battery-out-color, #4db6ac)',
  home:'color-mix(in srgb, var(--primary-text-color, #eeeeee) 75%, var(--card-background-color, #202020))',
  own:'color-mix(in srgb, var(--energy-solar-color, #ff9800) 60%, var(--energy-non-fossil-color, #0f9d58))',
  autarky:'var(--energy-non-fossil-color, #0f9d58)'
};
// Solarpanel (PV-Strings A/B) für Energiefluss und Technik: SVG-Inhalt im Feld RCT_PANEL.w × RCT_PANEL.h, Farbe = currentColor.
// Perspektivisch gekipptes Modul mit 3 × 3 Zellen (nach rechts unten dunkler = Lichtreflex) auf einem Ständer.
// left = linke Modulkante [oben, unten], mit der der Energiefluss den Abstand zum PV-Kreis berechnet.
export const RCT_PANEL=(()=>{
  const w=32,h=24,top=2,bottom=18,xt=7.5,xb=2,n=3,gap=.045,r=v=>+v.toFixed(2);
  const pt=(u,v)=>{const l=xt+(xb-xt)*v;return `${r(l+(w-2*l)*u)},${r(top+(bottom-top)*v)}`;};   // u, v: 0..1 im Modul
  const quad=(u0,v0,u1,v1)=>`M${pt(u0,v0)}L${pt(u1,v0)}L${pt(u1,v1)}L${pt(u0,v1)}Z`;
  let cells='';
  for(let row=0;row<n;row++)for(let col=0;col<n;col++)
    cells+=`<path d="${quad(col/n+gap,row/n+gap,(col+1)/n-gap,(row+1)/n-gap)}" opacity="${r(1-(row+col)*.13)}"/>`;
  return {w,h,left:[[xt,top],[xb,bottom]],svg:
    `<g fill="currentColor" stroke="none">${cells}</g>`+
    `<path d="${quad(0,0,1,1)}M16,${bottom}V22M11,22H21" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"/>`};
})();
// Diagrammhöhen (px) der Bilanz (rct-history). wide = Kartenbreite ≥ 600px (PC), narrow = Handy. balance = Leistungsbox, soc = SOC-Box.
export const RCT_CHART_H={balance:{wide:330,narrow:251},soc:{wide:119,narrow:77}};
// Gemeinsame Kacheln unter allen Diagrammen. Oben die Auswahl (gefüllt; der Strich in der Überschrift
// wiederholt die Auswahlmarke im Diagramm), mit Abstand darunter die Summe (ohne Füllung). Schriftgrößen sind in beiden gleich.
// Beide Blöcke zeigen dieselben Kacheln in derselben Reihenfolge, damit gleiche Werte untereinander stehen.
// Kompakt: Name links und Wert rechts in einer Zeile (.trow). Ist die Kachel dafür zu schmal (eigene
// Container-Abfrage „rcttile“), steht der Wert wie früher unter dem Namen.
// Die Container sind benannt, weil jede Kachel selbst Container ist und unbenannte Abfragen sonst die Kachel statt des Blocks messen.
export const RCT_TILE_CSS=`
  .tileset{container:rcttiles/inline-size;color:var(--primary-text-color)}
  .tileset[hidden]{display:none}
  .thead{display:flex;align-items:center;flex-wrap:wrap;gap:2px 8px;margin:8px 4px 4px;font-size:14px;line-height:1.3;font-weight:600}
  .thead>i{width:22px;height:3px;border-radius:2px;flex:none;background:var(--primary-color,#03a9f4)}
  .thead small{font-size:12px;font-weight:400;color:var(--secondary-text-color)}
  .thead.total{margin-top:12px;color:var(--secondary-text-color)}
  .tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(110px,1fr));gap:5px}
  .tiles.five{grid-template-columns:repeat(5,minmax(0,1fr))}
  .tile{container:rcttile/inline-size;position:relative;box-sizing:border-box;min-width:0;padding:5px 9px 5px 14px;border:1px solid var(--divider-color);border-radius:12px;background:var(--card-background-color);font-size:12px;line-height:1.3;font-variant-numeric:tabular-nums}
  .tile:before{content:"";position:absolute;left:5px;top:6px;bottom:6px;width:3px;border-radius:3px;background:var(--tile-color)}
  .tile .trow{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;column-gap:6px}
  .tile strong{flex:none;font-size:15px;font-weight:600;white-space:nowrap}
  .tile small{display:block;font-size:11px;color:var(--secondary-text-color)}
  /* Kein min-width:0 im Flex-Fall: passt der Name samt Zusatz nicht neben den Wert, bricht der Wert um, statt den Namen zu kürzen */
  .tile .tname{flex:1 1 auto;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
  .tile .tname small{display:inline;font-size:inherit}
  .tile small.strings{font-size:12px}
  .tile small.prev{display:flex;flex-wrap:wrap;justify-content:space-between;column-gap:6px;font-size:12px}
  .tile small.prev span{white-space:nowrap}
  .tile small.prev b{font-weight:600;white-space:nowrap;color:var(--primary-text-color)}
  /* Schmale Kachel (z. B. drei nebeneinander auf dem Handy): Wert unter den Namen */
  @container rcttile (max-width:150px){
    .tile .trow{display:block}
    .tile strong{display:block;margin-top:1px}
  }
  .tiles.selected .tile{background:color-mix(in srgb,var(--tile-color) 16%,var(--card-background-color));border-color:color-mix(in srgb,var(--tile-color) 45%,var(--divider-color))}
  .tiles.total .tile{color:var(--secondary-text-color)}
  .tiles.total strong{color:var(--primary-text-color)}
  /* Handy: gerade Anzahl zweispaltig, fünf Kacheln als 2 + 3, damit keine Lücke bleibt */
  @container rcttiles (max-width:560px){
    .tiles.even{grid-template-columns:repeat(2,minmax(0,1fr))}
    .tiles.five{grid-template-columns:repeat(6,minmax(0,1fr))}
    .tiles.five .tile{grid-column:span 2}
    .tiles.five .tile:nth-child(-n+2){grid-column:span 3}
    /* Zweite Zeile mit Flussrichtung im Namen: erste und zweite Kachel breiter, SOC schmaler */
    .tiles.five.flow{grid-template-columns:repeat(24,minmax(0,1fr))}
    .tiles.five.flow .tile{grid-column:span 9;padding-right:3px}
    .tiles.five.flow .tile:nth-child(-n+2){grid-column:span 12}
    .tiles.five.flow .tile:last-child{grid-column:span 6}
    .tile strong{font-size:14px}
  }`;
// Kachelblock als HTML. kind: 'selected' (Auswahl) oder 'total' (Summe); title/hint: Überschrift und blasser Zusatz.
// items: {name, state (Zusatz hinter dem Namen, z. B. „Laden“), value, previous ({text, delta}: Vorjahreswert und Abweichung), strings (PV-Aufteilung A/B, größer als sub), sub: [Zusatzzeilen], color, note (Tooltip)}; alles wird maskiert.
// Wechselnde Zusatzzeilen leer als ' ' übergeben, damit die Kachelhöhe gleich bleibt. layout 'flow': siehe CSS.
export function rctTiles(kind,title,hint,items,layout=''){
  const esc=rctEscape;
  const tile=it=>`<div class="tile" title="${esc(it.note)}" style="--tile-color:${esc(it.color)}">`+
    `<div class="trow"><div class="tname">${esc(it.name)}${it.state?` <small>· ${esc(it.state)}</small>`:''}</div><strong>${esc(it.value??'–')}</strong></div>${it.previous?`<small class="prev"><span>${esc(it.previous.text)}</span><b>${esc(it.previous.delta)||'&nbsp;'}</b></small>`:''}${it.strings?`<small class="strings">${esc(it.strings)}</small>`:''}${(it.sub||[]).filter(Boolean).map(s=>`<small>${esc(s)}</small>`).join('')}</div>`;
  return `<div class="thead ${kind}">${kind==='selected'?'<i></i>':''}<span>${esc(title)}</span>${hint?`<small>${esc(hint)}</small>`:''}</div>`+
    `<div class="tiles ${kind}${items.length===5?' five':items.length%2===0?' even':''} ${layout}">${items.map(tile).join('')}</div>`;
}
// Zwei-Finger-Zoom (Spreizen = vergrößern, Zusammenziehen = verkleinern). Während der Geste wird nur eine Vorschau
// (CSS-Skalierung) gezeigt; beim Loslassen wird einmal neu gezeichnet, damit das berührte Element nicht mitten in der Geste ersetzt wird.
export function rctPinch(el,o){
  let p=null;
  const pt=t=>({d:Math.hypot(t[0].clientX-t[1].clientX,t[0].clientY-t[1].clientY)||1,x:(t[0].clientX+t[1].clientX)/2});
  el.addEventListener('touchstart',e=>{
    if(e.touches.length!==2||p)return;
    const q=pt(e.touches),b=o.base();if(!b)return;
    p={d0:q.d,z0:b.z,min:b.min,max:b.max,next:b.z,x:q.x,c:o.start(q.x)};
  },{passive:true});
  el.addEventListener('touchmove',e=>{
    if(!p||e.touches.length<2)return;
    if(e.cancelable)e.preventDefault();
    const q=pt(e.touches);p.next=Math.max(p.min,Math.min(p.max,p.z0*q.d/p.d0));p.x=q.x;
    o.preview(p.next/p.z0,q.x,p.c);
  },{passive:false});
  const end=e=>{if(!p||e.touches.length>=2)return;const r=p;p=null;o.commit(r.next,r.x,r.c,r.z0);};
  el.addEventListener('touchend',end);el.addEventListener('touchcancel',end);
}
// Doppeltippen (Touch) bzw. Doppelklick (Maus) = Einpassen. Eigene Touch-Erkennung, weil mobile Browser dblclick nicht zuverlässig liefern;
// Wischen, Gedrückthalten und Zwei-Finger-Gesten zählen nicht als Tipp.
export function rctDoubleTap(el,fn){
  let last=0,lx=0,ly=0,sx=0,sy=0,t0=0,moved=false,multi=false;
  el.addEventListener('touchstart',e=>{if(e.touches.length>1){multi=true;return;}const t=e.touches[0];sx=t.clientX;sy=t.clientY;t0=Date.now();moved=false;},{passive:true});
  el.addEventListener('touchmove',e=>{const t=e.touches[0];if(t&&Math.hypot(t.clientX-sx,t.clientY-sy)>10)moved=true;},{passive:true});
  el.addEventListener('touchend',e=>{
    if(e.touches.length)return;
    const now=Date.now();
    if(multi||moved||now-t0>300){multi=false;last=0;return;}
    if(now-last<350&&Math.hypot(sx-lx,sy-ly)<30){last=0;if(e.cancelable)e.preventDefault();fn();}
    else{last=now;lx=sx;ly=sy;}
  });
  el.addEventListener('dblclick',e=>{e.preventDefault();fn();});
}
// Text für innerHTML/SVG maskieren.
export function rctEscape(value) {
  return String(value??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
// Leistung für alle Ansichten gleich: unter 1000 W ganze Watt, darüber kW mit zwei Stellen (ab 10 kW einer). Betrag, ohne Vorzeichen.
export function rctPower(w){
  if(w===null||w===undefined||!Number.isFinite(Number(w)))return '–';
  const a=Math.abs(w),d=a>=9995?1:2;
  return Math.round(a)>=1000?(a/1000).toLocaleString('de-DE',{minimumFractionDigits:d,maximumFractionDigits:d})+' kW':Math.round(a)+' W';
}
// Speichernutzung (Technik): Heatmap mit einem Feld je ISO-Woche, eine Zeile je Jahr. weeks aus /api/battery/usage:
// [[Montag „JJJJ-MM-TT“, Nutzung 0..1 oder null, Ø Tief, Ø Hoch, gültige Tage, Kalibriertage, geliefert kWh oder null], ...]; today und sel (gewählte
// Woche) als Montag bzw. Tag „JJJJ-MM-TT“. Nutzung je Tag aus der Phase vom Ladehoch bis zum nächsten Ladehoch (über Nacht);
// 1 = an jedem Tag einmal bis voll (97 %) geladen und danach bis leer (7 %) entladen, siehe rct_store.record_soc_phases.
const D_MS=864e5,dow=t=>(new Date(t).getUTCDay()+6)%7;  // Mo = 0
const isoDay=t=>new Date(t).toISOString().slice(0,10);
export function rctIsoWeek(day){const t=Date.parse(day)-dow(Date.parse(day))*D_MS+3*D_MS,y=new Date(t).getUTCFullYear();
  return [y,Math.floor((t-Date.UTC(y,0,1))/(7*D_MS))+1];}  // [Jahr, KW] nach dem Donnerstag der Woche
export function rctMonday(day){const t=Date.parse(day);return isoDay(t-dow(t)*D_MS);}
// Farbstufe: 0 = gar nicht genutzt, 1..5 = je angefangene 20 %, null = kein Wert
export function rctUsageLevel(v){return v===null||v===undefined?null:v<=0?0:Math.min(5,Math.floor(v*5)+1);}
// year = gezeigtes ISO-Jahr (null = das jüngste). Kopf mit einer festen Zeile (notfalls gekürzt), damit die Karte beim
// Wählen nicht springt. legend = Index des überfahrenen Legendenfelds: Ein Schild über der Legende erklärt die Farbe.
// help: „?“ am Titel überfahren/angetippt, dann erklärt ein Kasten die Rechnung (USE_HELP).
// Die gewählte Woche trägt ein Schild „KW n“. Kein title: Die Technik-Ansicht wird laufend neu aufgebaut, Browser-Tooltips erschienen nie.
// Werte sind Wochenmittel der Phasen (Hoch minus Tief), nicht der SoC selbst: Die Texte sagen das ausdrücklich.
const USE_LEGEND=[['u0','Ø 0 % je Tag: stand still, immer voll oder leer'],['u1','Ø unter 20 % je Tag geladen und entladen'],
  ['u2','Ø 20–39 % je Tag geladen und entladen'],['u3','Ø 40–59 % je Tag geladen und entladen'],
  ['u4','Ø 60–79 % je Tag geladen und entladen'],['u5','Ø 80–100 % je Tag: fast täglich ganz leer und voll']];
const USE_HELP='Je Tag zählt, wie weit der Speicher nach dem Laden wieder entladen wurde, auch über Nacht: vom höchsten Ladestand '+
  'des Tages bis zum tiefsten vor dem nächsten Laden, gemessen am nutzbaren Bereich von 7 % (leer) bis 97 % (voll). '+
  'Beispiel: 52 % → am Morgen 7 % ergibt 50 %. Ein Feld zeigt den Durchschnitt der Tage dieser Woche. '+
  '100 % = jeden Tag einmal ganz voll und danach ganz leer, 0 % = nicht geladen oder nicht entladen. Kalibrierungen (K) zählen nicht. '+
  'Darunter die Tage der Woche mit den kWh, die der Speicher dabei geliefert hat (schraffiert = zu wenig Werte). Der jüngste Tag ist vorläufig, bis wieder geladen wird.';
// Fett oben im Erklärkasten: wozu die Kachel da ist (Vorgabe des Nutzers: nur dort, nicht immer sichtbar)
const USE_DESC='Schätzt ab, wie gut der Speicher genutzt wurde. Je grüner, desto besser wurde die gesamte Kapazität genutzt.';
export function rctUsageHeatmap(weeks,today,sel,year=null,legend=null,help=false){
  if(!weeks.length)return '';
  const pct=v=>Math.round(v*100)+' %',kwh=v=>v.toLocaleString('de-DE',{minimumFractionDigits:1,maximumFractionDigits:1})+' kWh',now=rctMonday(today),by=new Map(weeks.map(w=>[w[0],w]));
  const y0=rctIsoWeek(weeks[0][0])[0],y1=Math.max(rctIsoWeek(weeks.at(-1)[0])[0],rctIsoWeek(now)[0]);
  const y=Math.min(y1,Math.max(y0,year??y1));
  // Kopf: Werte der Woche ohne KW (die zeigt der Tooltip des Felds)
  // kWh auch ohne gültigen Tag (Lücken im SoC-Verlauf, nur Kalibriertage): Der Zähler gilt trotzdem
  const info=(day,w)=>(!w?'keine Daten':(w[1]===null?'nur unvollständige Tage':`Ø je Tag ${pct(w[1])} genutzt`)+
    (w[6]==null?'':` · ${kwh(w[6])} geliefert`))+(day===now?' (läuft)':'');
  // 4 Zeilen = Quartale: KW 1–13, 14–26, 27–39, 40–52 (53); Zahl im Feld = Nutzung in %
  const j4=Date.UTC(y,0,4),first=j4-dow(j4)*D_MS,n=rctIsoWeek(`${y}-12-28`)[1];
  let cells='';
  for(let q=0;q<4;q++){
    cells+=`<span class="uq" title="${['Januar–März','April–Juni','Juli–September','Oktober–Dezember'][q]}">Q${q+1}</span>`;
    for(let k=q*13;k<q*13+14;k++){
      const day=isoDay(first+k*7*D_MS);
      if(k>=(q<3?q*13+13:n)||day>now){cells+='<i></i>';continue;}
      const w=by.get(day),lv=rctUsageLevel(w?.[1]);
      const cls=(lv!==null?'u'+lv:w?'un':'ue')+(day===now?' ur':'')+(day===sel?' us':'');
      cells+=`<i class="${cls}" data-w="${day}">${lv===null?'':Math.round(w[1]*100)}`+
        (day===sel?`<b class="utip${q?'':' low'}">KW ${rctIsoWeek(day)[1]}</b>`:'')+'</i>';
    }
  }
  const last=[...weeks].reverse().find(w=>w[1]!==null&&rctIsoWeek(w[0])[0]===y);
  const head=sel&&rctIsoWeek(sel)[0]===y?info(sel,by.get(sel)):'';  // ohne gewählte Woche leer (Zeile bleibt)
  // Tage der Woche darunter, immer sichtbar (Karte springt nicht): gewählte Woche, sonst die laufende bzw. die letzte des Jahrs
  const wk=sel&&rctIsoWeek(sel)[0]===y?sel:rctIsoWeek(now)[0]===y?now:[...weeks].reverse().find(w=>rctIsoWeek(w[0])[0]===y)?.[0];
  const days=wk?rctUsageDays(wk,by.get(wk),today):'';
  const btn=(to,txt,label)=>`<button type="button" data-uyear="${to}" aria-label="${label}"${to<y0||to>y1?' disabled':''}>${txt}</button>`;
  return `<div class="bat use"><div class="bhead"><b>Speicher\u00adnutzung<button type="button" class="uhelp${help?' on':''}" aria-label="${USE_DESC} So wird gerechnet: ${USE_HELP}">?</button></b>`+
    `<span class="uyears">${btn(y-1,'‹','Jahr zurück')}<b>${y}</b>${btn(y+1,'›','Jahr vor')}</span></div>`+
    // ubody: Bezug für den Erklärkasten, er liegt über dem Diagramm direkt unter dem Kopf (die Karte springt nicht)
    `<div class="ubody">`+(help?`<div class="uhelpbox"><b>${USE_DESC}</b>${USE_HELP}</div>`:'')+`<div class="uinfo">${head}</div>`+
    `<div class="ucells" role="img" aria-label="Speichernutzung je Woche ${y}${last?`, KW ${rctIsoWeek(last[0])[1]}: `+info(last[0],last):''}">${cells}</div>`+days+
    `<div class="ulegend">${USE_LEGEND[legend]?`<b class="utip lg">${USE_LEGEND[legend][1]}</b>`:''}<span>0 %</span>${USE_LEGEND.map(([c],i)=>`<i class="${c}${i===legend?' us':''}" data-l="${i}"></i>`).join('')}<span>100 %</span></div></div></div>`;
}
// Tage Mo..So einer Woche (w[7] aus /api/battery/usage: [Nutzung oder null, geliefert kWh der Phase oder null, Art]) als Kästchen
// wie in der Heatmap, darunter die gelieferten kWh. Art „teil“ schraffiert, „kal“ (Kalibrierladung) mit K, „offen“ (Phase läuft
// noch) mit dem vorläufigen Wert, ohne Wert und ohne SoC leer, Zukunft ohne Feld.
export function rctUsageDays(monday,w,today){
  const t=Date.parse(monday);
  let top='<span></span>',mid='<span class="ul">%</span>',bot='<span class="ul">kWh</span>';
  for(let i=0;i<7;i++){
    const day=isoDay(t+i*D_MS),[u,e,k]=w?.[7]?.[i]??[null,null,null],lv=k==='ok'||k==='offen'?rctUsageLevel(u):null;
    top+=`<span>${['Mo','Di','Mi','Do','Fr','Sa','So'][i]} ${+day.slice(8)}.</span>`;
    if(day>today){mid+='<i></i>';bot+='<span></span>';continue;}
    const cls=(lv!==null?'u'+lv:k==='teil'?'un':'ue')+(day===today?' ur':'');
    mid+=`<i class="${cls}">${lv!==null?Math.round(u*100):k==='kal'?'K':''}</i>`;
    bot+=`<span>${e==null?'–':e.toLocaleString('de-DE',{minimumFractionDigits:1,maximumFractionDigits:1})}</span>`;
  }
  return `<div class="udays">${top}${mid}${bot}</div>`;
}
// Rücksprung-Knopf („‹ 2026“) in den Bedienleisten von Statistik und Bilanz.
export const RCT_UP_CSS=`.controls .up{flex:none;font-size:12px;padding:2px 9px 2px 6px;min-height:24px;border-radius:9px;white-space:nowrap;border:1px solid color-mix(in srgb,var(--primary-color,#03a9f4) 45%,transparent);background:color-mix(in srgb,var(--primary-color,#03a9f4) 13%,transparent)}
  /* Handy: Knöpfe der Bedienleiste höher, damit sie sich besser treffen lassen */
  @media (max-width:759px){.controls button:not(#_){min-height:34px;padding-left:9px;padding-right:9px}}`;
// Kontextmenü (Rechtsklick bzw. gedrückt halten) an der Stelle x/y. items: {text, sub, run}; ohne run nicht wählbar.
// Hängt am body (eigenes Shadow-DOM), damit es das Neuzeichnen der Karten übersteht und nicht abgeschnitten wird.
let rctMenuEl=null;
export function rctCloseMenu(){if(rctMenuEl)rctMenuEl.hidden=true;}
export function rctMenu(x,y,title,items){
  if(!rctMenuEl){
    rctMenuEl=document.createElement('div');rctMenuEl.style.cssText='position:fixed;z-index:50';rctMenuEl.hidden=true;
    const root=rctMenuEl.attachShadow({mode:'open'});
    root.innerHTML=`<style>
      [role=menu]{box-sizing:border-box;width:240px;padding:5px;background:var(--card-background-color);color:var(--primary-text-color);border:1px solid var(--divider-color);border-radius:12px;box-shadow:0 6px 22px rgba(0,0,0,.28);font-size:14px;-webkit-user-select:none;user-select:none}
      .title{padding:5px 10px 6px;font-weight:600}
      button{display:block;width:100%;min-height:44px;padding:5px 10px;font:inherit;color:inherit;text-align:left;border:0;border-radius:8px;background:none;cursor:pointer}
      button:hover:enabled,button:focus-visible{background:color-mix(in srgb,var(--primary-color) 16%,transparent);outline:none}
      button:disabled{color:var(--secondary-text-color);cursor:default}
      b,span{display:block}b{font-weight:500}span{font-size:12px;color:var(--secondary-text-color)}
    </style><div role="menu"></div>`;
    document.body.append(rctMenuEl);
    document.addEventListener('pointerdown',e=>{if(!e.composedPath().includes(rctMenuEl))rctCloseMenu();},true);
    for(const n of ['scroll','resize','hashchange'])window.addEventListener(n,rctCloseMenu,true);
    rctMenuEl.addEventListener('contextmenu',e=>e.preventDefault());
    rctMenuEl.addEventListener('keydown',e=>{
      if(e.key==='Escape'||e.key==='Tab')rctCloseMenu();
      if(e.key!=='ArrowDown'&&e.key!=='ArrowUp')return;
      e.preventDefault();const b=[...root.querySelectorAll('button:enabled')];
      b[(b.indexOf(root.activeElement)+(e.key==='ArrowDown'?1:-1)+b.length)%b.length]?.focus();
    });
  }
  const menu=rctMenuEl.shadowRoot.querySelector('[role=menu]');
  menu.setAttribute('aria-label',title);
  menu.innerHTML=`<div class="title">${rctEscape(title)}</div>`+items.map(it=>`<button role="menuitem"${it.run?'':' disabled'}><b>${rctEscape(it.text)}</b><span>${rctEscape(it.sub)}</span></button>`).join('');
  menu.querySelectorAll('button').forEach((b,i)=>{b.onclick=()=>{rctCloseMenu();items[i].run();};});
  rctMenuEl.hidden=false;
  rctMenuEl.style.left=Math.max(6,Math.min(x+4,innerWidth-rctMenuEl.offsetWidth-6))+'px';
  rctMenuEl.style.top=Math.max(6,Math.min(y+4,innerHeight-rctMenuEl.offsetHeight-6))+'px';
  menu.querySelector('button:enabled')?.focus({preventScroll:true});
}
// Lokaler Tagesschlüssel „JJJJ-MM-TT“ zu einem Zeitpunkt.
export function rctDayKey(value) {
  const d = new Date(value);
  return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,"0")}-${String(d.getDate()).padStart(2,"0")}`;
}
// Umkehrung von rctDayKey: Tagesschlüssel → lokales Datum 00:00.
export function rctDateForKey(key) { const [y,m,d]=key.split("-").map(Number); return new Date(y,m-1,d); }
// Horizontales Scrollen nur zulassen, wenn der Inhalt breiter als der Container ist. Gibt zurück, ob er überläuft.
export function rctSyncScroll(container){
  if(!container)return;
  const overflow=container.scrollWidth-container.clientWidth>1;
  container.style.overflowX=overflow?'auto':'hidden';
  container.style.overflowY='hidden';
  if(!overflow)container.scrollLeft=0;
  return overflow;
}
// Anteil der Diagrammhöhe, den der gestauchte Bereich oberhalb eines Achsenbruchs einnimmt.
export const RCT_AXIS_BREAK_FRAC=.3;
// Runde Teilstriche zwischen a und b (~parts Abschnitte). Enden in force werden immer beschriftet und
// verdrängen zu nahe Teilstriche; die übrigen Enden nur, wenn sie nicht zu nah an einem Teilstrich liegen.
function rctTicks(a,b,parts,force){
  const raw=(b-a)/parts,step=[100,200,500,1000,2000,5000,10000].find(s=>s>=raw)||10000;
  let ticks=[];for(let v=Math.ceil(a/step)*step;v<=b;v+=step)ticks.push(v||0);
  for(const e of [a,b]){
    if(force.includes(e))ticks=ticks.filter(v=>v===e||Math.abs(v-e)>=step*.5);
    if(!ticks.includes(e)&&(force.includes(e)||ticks.every(v=>Math.abs(v-e)>=step*.4)))ticks.push(e);
  }
  return {step,ticks};
}
// y-Achse für Leistungsdiagramme (W). Enden ohne Zusatzpuffer auf die nächsten 100 W über Max/unter Min
// gerundet, damit die Diagrammhöhe maximal genutzt wird; Beschriftung auf runden Schritten.
// breakAt (W, optional): Achsenbruch. Bis breakAt linear im unteren Teil der Höhe, darüber bis zum Maximum
// gestaucht in die oberen RCT_AXIS_BREAK_FRAC. So bleibt der Alltag gut lesbar, und einzelne hohe Spitzen
// (Wallbox, Herd) werden trotzdem ganz gezeigt statt abgeschnitten.
// Ergebnis: pos(v) = Lage von v als Anteil der Höhe von oben (0 = oben, 1 = unten); brk = Bruchstelle oder null.
export function rctAxis(values,signed,breakAt){
  let min=0,max=0;for(const v of values)if(Number.isFinite(v)){min=Math.min(min,v);max=Math.max(max,v);}
  const hi=Math.max(100,Math.ceil(max/100)*100),lo=signed&&min<0?Math.floor(min/100)*100:0;
  const brk=breakAt>lo&&breakAt<hi?breakAt:null;
  if(brk===null){
    const {ticks}=rctTicks(lo,hi,4,[]);
    return {lo,hi,ticks,brk,pos:v=>(hi-Math.max(lo,Math.min(v,hi)))/(hi-lo)};
  }
  const F=RCT_AXIS_BREAK_FRAC,lower=rctTicks(lo,brk,4,[brk]).ticks,upper=rctTicks(brk,hi,2,[brk,hi]).ticks;
  const pos=v=>{
    v=Math.max(lo,Math.min(v,hi));
    return v>=brk?(hi-v)/(hi-brk)*F:F+(brk-v)/(brk-lo)*(1-F);
  };
  return {lo,hi,ticks:[...new Set([...lower,...upper])],brk,pos};
}
// Kennzeichnung eines Achsenbruchs im SVG: gestauchter Bereich leicht hinterlegt, Bruchstelle als
// gestrichelte Linie und Doppelstrich an der y-Achse. y = Pixel-Lage eines Werts, x0/x1 = Plotbreite.
export function rctAxisBreak(ax,y,x0,x1,color){
  if(ax.brk===null)return '';
  const yt=y(ax.hi),yb=y(ax.brk);
  return `<rect x="${x0}" y="${yt}" width="${x1-x0}" height="${Math.max(0,yb-yt)}" fill="${color}" opacity=".05"/>`+
    `<line x1="${x0}" x2="${x1}" y1="${yb}" y2="${yb}" stroke="${color}" opacity=".35" stroke-dasharray="3 3"/>`+
    `<path d="M${x0-5},${yb+2}l7,-5M${x0-5},${yb+6}l7,-5" stroke="${color}" stroke-width="1.2" opacity=".7" fill="none"/>`;
}
