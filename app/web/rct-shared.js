/*
 * rct-shared.js · Shared building blocks of all cards (colours, tile layout, gestures, helpers, language).
 */
// Language (German or English) and its texts; the cards import t, LANG and LOCALE from here.
const {LANG,LOCALE,t,tServer,translatePage}=await import(new URL('./rct-i18n.js'+new URL(import.meta.url).search,import.meta.url));
export {LANG,LOCALE,t,tServer,translatePage};
// Colour variables come from index.html (light/dark scheme); the values after the comma are fallback colours.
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
// Solar panel (PV strings A/B) for energy flow and system view: SVG content in the box RCT_PANEL.w × RCT_PANEL.h, colour = currentColor.
// Module tilted in perspective with 3 × 3 cells (darker towards the bottom right = reflection) on a stand.
// left = left module edge [top, bottom], used by the energy flow to compute the distance to the PV circle.
export const RCT_PANEL=(()=>{
  const w=32,h=24,top=2,bottom=18,xt=7.5,xb=2,n=3,gap=.045,r=v=>+v.toFixed(2);
  const pt=(u,v)=>{const l=xt+(xb-xt)*v;return `${r(l+(w-2*l)*u)},${r(top+(bottom-top)*v)}`;};   // u, v: 0..1 within the module
  const quad=(u0,v0,u1,v1)=>`M${pt(u0,v0)}L${pt(u1,v0)}L${pt(u1,v1)}L${pt(u0,v1)}Z`;
  let cells='';
  for(let row=0;row<n;row++)for(let col=0;col<n;col++)
    cells+=`<path d="${quad(col/n+gap,row/n+gap,(col+1)/n-gap,(row+1)/n-gap)}" opacity="${r(1-(row+col)*.13)}"/>`;
  return {w,h,left:[[xt,top],[xb,bottom]],svg:
    `<g fill="currentColor" stroke="none">${cells}</g>`+
    `<path d="${quad(0,0,1,1)}M16,${bottom}V22M11,22H21" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"/>`};
})();
// Chart heights (px) of the balance (rct-history). wide = card width ≥ 600px (PC), narrow = phone. balance = power box, soc = SOC box.
export const RCT_CHART_H={balance:{wide:330,narrow:251},soc:{wide:119,narrow:77}};
// Shared tiles below all charts. On top the selection (filled; the stroke in the heading repeats the selection mark
// in the chart), below it with some space the total (not filled). Font sizes are the same in both.
// Both blocks show the same tiles in the same order, so equal values are aligned vertically.
// Compact: name on the left and value on the right in one line (.trow). If the tile is too narrow for that (own
// container query "rcttile"), the value goes below the name.
// The containers are named because every tile is a container itself and unnamed queries would measure the tile instead of the block.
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
  /* No min-width:0 in the flex case: if the name with its addition does not fit next to the value, the value wraps instead of shortening the name */
  .tile .tname{flex:1 1 auto;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
  .tile .tname small{display:inline;font-size:inherit}
  .tile small.strings{font-size:12px}
  .tile small.prev{display:flex;flex-wrap:wrap;justify-content:space-between;column-gap:6px;font-size:12px}
  .tile small.prev span{white-space:nowrap}
  .tile small.prev b{font-weight:600;white-space:nowrap;color:var(--primary-text-color)}
  /* Narrow tile (e.g. three side by side on a phone): value below the name */
  @container rcttile (max-width:150px){
    .tile .trow{display:block}
    .tile strong{display:block;margin-top:1px}
  }
  .tiles.selected .tile{background:color-mix(in srgb,var(--tile-color) 16%,var(--card-background-color));border-color:color-mix(in srgb,var(--tile-color) 45%,var(--divider-color))}
  .tiles.total .tile{color:var(--secondary-text-color)}
  .tiles.total strong{color:var(--primary-text-color)}
  /* Phone: even number in two columns, five tiles as 2 + 3 so no gap remains */
  @container rcttiles (max-width:560px){
    .tiles.even{grid-template-columns:repeat(2,minmax(0,1fr))}
    .tiles.five{grid-template-columns:repeat(6,minmax(0,1fr))}
    .tiles.five .tile{grid-column:span 2}
    .tiles.five .tile:nth-child(-n+2){grid-column:span 3}
    /* Second row with flow direction in the name: first and second tile wider, SOC narrower */
    .tiles.five.flow{grid-template-columns:repeat(24,minmax(0,1fr))}
    .tiles.five.flow .tile{grid-column:span 9;padding-right:3px}
    .tiles.five.flow .tile:nth-child(-n+2){grid-column:span 12}
    .tiles.five.flow .tile:last-child{grid-column:span 6}
    .tile strong{font-size:14px}
  }`;
// Tile block as HTML. kind: 'selected' (selection) or 'total' (sum); title/hint: heading and faint addition.
// items: {name, state (addition after the name, e.g. "Charging"), value, previous ({text, delta}: previous year value and deviation), strings (PV split A/B, larger than sub), sub: [extra lines], color, note (tooltip)}; everything is escaped.
// Pass changing extra lines as ' ' when empty so the tile height stays the same. layout 'flow': see CSS.
export function rctTiles(kind,title,hint,items,layout=''){
  const esc=rctEscape;
  const tile=it=>`<div class="tile" title="${esc(it.note)}" style="--tile-color:${esc(it.color)}">`+
    `<div class="trow"><div class="tname">${esc(it.name)}${it.state?` <small>· ${esc(it.state)}</small>`:''}</div><strong>${esc(it.value??'–')}</strong></div>${it.previous?`<small class="prev"><span>${esc(it.previous.text)}</span><b>${esc(it.previous.delta)||'&nbsp;'}</b></small>`:''}${it.strings?`<small class="strings">${esc(it.strings)}</small>`:''}${(it.sub||[]).filter(Boolean).map(s=>`<small>${esc(s)}</small>`).join('')}</div>`;
  return `<div class="thead ${kind}">${kind==='selected'?'<i></i>':''}<span>${esc(title)}</span>${hint?`<small>${esc(hint)}</small>`:''}</div>`+
    `<div class="tiles ${kind}${items.length===5?' five':items.length%2===0?' even':''} ${layout}">${items.map(tile).join('')}</div>`;
}
// Two-finger zoom (spread = zoom in, pinch = zoom out). During the gesture only a preview (CSS scaling) is shown;
// on release it redraws once, so the touched element is not replaced in the middle of the gesture.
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
// Double tap (touch) or double click (mouse) = fit. Own touch detection because mobile browsers do not deliver dblclick reliably;
// swiping, long press and two-finger gestures do not count as a tap.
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
// Escape text for innerHTML/SVG.
export function rctEscape(value) {
  return String(value??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
// Power the same in all views: below 1000 W whole watts, above kW with two decimals (from 10 kW one). Absolute value, without sign.
export function rctPower(w){
  if(w===null||w===undefined||!Number.isFinite(Number(w)))return '–';
  const a=Math.abs(w),d=a>=9995?1:2;
  return Math.round(a)>=1000?(a/1000).toLocaleString(LOCALE,{minimumFractionDigits:d,maximumFractionDigits:d})+' kW':Math.round(a)+' W';
}
// Battery usage (system view): heatmap with one field per ISO week, one row per year. weeks from /api/battery/usage:
// [[Monday "YYYY-MM-DD", usage 0..1 or null, Ø low, Ø high, valid days, calibration days, delivered kWh or null], ...]; today and sel (chosen
// week) as Monday or day "YYYY-MM-DD". Usage per day from the phase from charge peak to the next charge peak (overnight);
// 1 = charged to full (97 %) once every day and then discharged to empty (7 %), see rct_store.record_soc_days.
const D_MS=864e5,dow=t=>(new Date(t).getUTCDay()+6)%7;  // Mon = 0
const isoDay=t=>new Date(t).toISOString().slice(0,10);
export function rctIsoWeek(day){const t=Date.parse(day)-dow(Date.parse(day))*D_MS+3*D_MS,y=new Date(t).getUTCFullYear();
  return [y,Math.floor((t-Date.UTC(y,0,1))/(7*D_MS))+1];}  // [year, week] by the Thursday of the week
export function rctMonday(day){const t=Date.parse(day);return isoDay(t-dow(t)*D_MS);}
// Colour level: 0 = not used at all, 1..5 = per started 20 %, null = no value
export function rctUsageLevel(v){return v===null||v===undefined?null:v<=0?0:Math.min(5,Math.floor(v*5)+1);}
// year = ISO year shown (null = the most recent). Head with one fixed line (shortened if needed) so the card does not
// jump when choosing. legend = index of the hovered legend field: a label above the legend explains the colour.
// help: "?" at the title hovered/tapped, then a box explains the calculation (USE_HELP).
// The chosen week carries a label "Week n". No title: the system view is rebuilt constantly, browser tooltips never appeared.
// Values are weekly means of the phases (high minus low), not the SoC itself: the texts say so explicitly.
const USE_LEGEND=[['u0',t('Ø 0 % per day: idle, always full or empty')],['u1',t('Ø under 20 % charged and discharged per day')],
  ['u2',t('Ø 20–39 % charged and discharged per day')],['u3',t('Ø 40–59 % charged and discharged per day')],
  ['u4',t('Ø 60–79 % charged and discharged per day')],['u5',t('Ø 80–100 % per day: almost daily completely empty and full')]];
const USE_HELP=t('For each day it counts how far the battery was discharged again after charging, also overnight: from the highest state of charge of the day to the lowest before the next charge, measured on the usable range from 7 % (empty) to 97 % (full). Example: 52 % → 7 % in the morning gives 50 %. A field shows the average of the days of that week. 100 % = completely full and then completely empty once every day, 0 % = not charged or not discharged. Calibrations (C) do not count. Below are the days of the week with the kWh the battery delivered (hatched = too few values). The most recent day is provisional until the next charge.');
// Bold at the top of the explanation box: what the tile is for (on purpose only there, not always visible)
const USE_DESC=t('Estimates how well the battery was used. The greener, the better the whole capacity was used.');
export function rctUsageHeatmap(weeks,today,sel,year=null,legend=null,help=false){
  if(!weeks.length)return '';
  const pct=v=>Math.round(v*100)+' %',kwh=v=>v.toLocaleString(LOCALE,{minimumFractionDigits:1,maximumFractionDigits:1})+' kWh',now=rctMonday(today),by=new Map(weeks.map(w=>[w[0],w]));
  const y0=rctIsoWeek(weeks[0][0])[0],y1=Math.max(rctIsoWeek(weeks.at(-1)[0])[0],rctIsoWeek(now)[0]);
  const y=Math.min(y1,Math.max(y0,year??y1));
  // Head: values of the week without week number (shown by the label of the field)
  // kWh also without a valid day (gaps in the SoC history, only calibration days): the counter still applies
  const info=(day,w)=>(!w?t('no data'):(w[1]===null?t('only incomplete days'):t('Ø {p} used per day',{p:pct(w[1])}))+
    (w[6]==null?'':t(' · {kwh} delivered',{kwh:kwh(w[6])})))+(day===now?t(' (running)'):'');
  // 4 rows = quarters: weeks 1–13, 14–26, 27–39, 40–52 (53); number in the field = usage in %
  const j4=Date.UTC(y,0,4),first=j4-dow(j4)*D_MS,n=rctIsoWeek(`${y}-12-28`)[1];
  let cells='';
  for(let q=0;q<4;q++){
    cells+=`<span class="uq" title="${[t('January–March'),t('April–June'),t('July–September'),t('October–December')][q]}">Q${q+1}</span>`;
    for(let k=q*13;k<q*13+14;k++){
      const day=isoDay(first+k*7*D_MS);
      if(k>=(q<3?q*13+13:n)||day>now){cells+='<i></i>';continue;}
      const w=by.get(day),lv=rctUsageLevel(w?.[1]);
      const cls=(lv!==null?'u'+lv:w?'un':'ue')+(day===now?' ur':'')+(day===sel?' us':'');
      cells+=`<i class="${cls}" data-w="${day}">${lv===null?'':Math.round(w[1]*100)}`+
        (day===sel?`<b class="utip${q?'':' low'}">${t('Week {n}',{n:rctIsoWeek(day)[1]})}</b>`:'')+'</i>';
    }
  }
  const last=[...weeks].reverse().find(w=>w[1]!==null&&rctIsoWeek(w[0])[0]===y);
  const head=sel&&rctIsoWeek(sel)[0]===y?info(sel,by.get(sel)):'';  // empty without a chosen week (the line stays)
  // days of the week below, always visible (card does not jump): chosen week, otherwise the current one or the last of the year
  const wk=sel&&rctIsoWeek(sel)[0]===y?sel:rctIsoWeek(now)[0]===y?now:[...weeks].reverse().find(w=>rctIsoWeek(w[0])[0]===y)?.[0];
  const days=wk?rctUsageDays(wk,by.get(wk),today):'';
  const btn=(to,txt,label)=>`<button type="button" data-uyear="${to}" aria-label="${label}"${to<y0||to>y1?' disabled':''}>${txt}</button>`;
  return `<div class="bat use"><div class="bhead"><b>${t('Battery usage')}<button type="button" class="uhelp${help?' on':''}" aria-label="${USE_DESC} ${t('How it is calculated:')} ${USE_HELP}">?</button></b>`+
    `<span class="uyears">${btn(y-1,'‹',t('Previous year'))}<b>${y}</b>${btn(y+1,'›',t('Next year'))}</span></div>`+
    // ubody: reference for the explanation box, which lies over the chart directly below the head (the card does not jump)
    `<div class="ubody">`+(help?`<div class="uhelpbox"><b>${USE_DESC}</b>${USE_HELP}</div>`:'')+`<div class="uinfo">${head}</div>`+
    `<div class="ucells" role="img" aria-label="${t('Battery usage per week {y}',{y})}${last?`, ${t('Week {n}',{n:rctIsoWeek(last[0])[1]})}: `+info(last[0],last):''}">${cells}</div>`+days+
    `<div class="ulegend">${USE_LEGEND[legend]?`<b class="utip lg">${USE_LEGEND[legend][1]}</b>`:''}<span>0 %</span>${USE_LEGEND.map(([c],i)=>`<i class="${c}${i===legend?' us':''}" data-l="${i}"></i>`).join('')}<span>100 %</span></div></div></div>`;
}
// Days Mon..Sun of a week (w[7] from /api/battery/usage: [usage or null, delivered kWh of the phase or null, kind]) as boxes
// like in the heatmap, below them the delivered kWh. Kind "teil" (partial) hatched, "kal" (calibration charge) with C, "offen"
// (phase still running) with the provisional value, without value and without SoC empty, future without a field.
const WEEKDAYS=LANG==='de'?['Mo','Di','Mi','Do','Fr','Sa','So']:['Mo','Tu','We','Th','Fr','Sa','Su'];
export function rctUsageDays(monday,w,today){
  const t0=Date.parse(monday);
  let top='<span></span>',mid='<span class="ul">%</span>',bot='<span class="ul">kWh</span>';
  for(let i=0;i<7;i++){
    const day=isoDay(t0+i*D_MS),[u,e,k]=w?.[7]?.[i]??[null,null,null],lv=k==='ok'||k==='offen'?rctUsageLevel(u):null;
    top+=`<span>${WEEKDAYS[i]} ${+day.slice(8)}${LANG==='de'?'.':''}</span>`;
    if(day>today){mid+='<i></i>';bot+='<span></span>';continue;}
    const cls=(lv!==null?'u'+lv:k==='teil'?'un':'ue')+(day===today?' ur':'');
    mid+=`<i class="${cls}">${lv!==null?Math.round(u*100):k==='kal'?t('C'):''}</i>`;
    bot+=`<span>${e==null?'–':e.toLocaleString(LOCALE,{minimumFractionDigits:1,maximumFractionDigits:1})}</span>`;
  }
  return `<div class="udays">${top}${mid}${bot}</div>`;
}
// Back button ("‹ 2026") in the control bars of statistics and balance.
export const RCT_UP_CSS=`.controls .up{flex:none;font-size:12px;padding:2px 9px 2px 6px;min-height:24px;border-radius:9px;white-space:nowrap;border:1px solid color-mix(in srgb,var(--primary-color,#03a9f4) 45%,transparent);background:color-mix(in srgb,var(--primary-color,#03a9f4) 13%,transparent)}
  /* Phone: control bar buttons taller so they are easier to hit */
  @media (max-width:759px){.controls button:not(#_){min-height:34px;padding-left:9px;padding-right:9px}}`;
// Context menu (right click or long press) at x/y. items: {text, sub, run}; without run not selectable.
// Attached to the body (own shadow DOM) so it survives redrawing the cards and is not clipped.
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
// Local day key "YYYY-MM-DD" for a point in time.
export function rctDayKey(value) {
  const d = new Date(value);
  return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,"0")}-${String(d.getDate()).padStart(2,"0")}`;
}
// Inverse of rctDayKey: day key → local date 00:00.
export function rctDateForKey(key) { const [y,m,d]=key.split("-").map(Number); return new Date(y,m-1,d); }
// Allow horizontal scrolling only if the content is wider than the container. Returns whether it overflows.
export function rctSyncScroll(container){
  if(!container)return;
  const overflow=container.scrollWidth-container.clientWidth>1;
  container.style.overflowX=overflow?'auto':'hidden';
  container.style.overflowY='hidden';
  if(!overflow)container.scrollLeft=0;
  return overflow;
}
// Share of the chart height taken by the compressed range above an axis break.
export const RCT_AXIS_BREAK_FRAC=.3;
// Round ticks between a and b (~parts sections). Ends in force are always labelled and push out ticks that are too
// close; the other ends only if they are not too close to a tick.
function rctTicks(a,b,parts,force){
  const raw=(b-a)/parts,step=[100,200,500,1000,2000,5000,10000].find(s=>s>=raw)||10000;
  let ticks=[];for(let v=Math.ceil(a/step)*step;v<=b;v+=step)ticks.push(v||0);
  for(const e of [a,b]){
    if(force.includes(e))ticks=ticks.filter(v=>v===e||Math.abs(v-e)>=step*.5);
    if(!ticks.includes(e)&&(force.includes(e)||ticks.every(v=>Math.abs(v-e)>=step*.4)))ticks.push(e);
  }
  return {step,ticks};
}
// y axis for power charts (W). Ends rounded without extra padding to the next 100 W above max/below min, so the
// chart height is used fully; labels on round steps.
// breakAt (W, optional): axis break. Up to breakAt linear in the lower part of the height, above it up to the maximum
// compressed into the upper RCT_AXIS_BREAK_FRAC. This keeps everyday values readable while single high peaks
// (wallbox, stove) are still shown in full instead of being clipped.
// Result: pos(v) = position of v as a share of the height from the top (0 = top, 1 = bottom); brk = break point or null.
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
// Marking of an axis break in the SVG: compressed range lightly shaded, break point as a dashed line and a double
// stroke at the y axis. y = pixel position of a value, x0/x1 = plot width.
export function rctAxisBreak(ax,y,x0,x1,color){
  if(ax.brk===null)return '';
  const yt=y(ax.hi),yb=y(ax.brk);
  return `<rect x="${x0}" y="${yt}" width="${x1-x0}" height="${Math.max(0,yb-yt)}" fill="${color}" opacity=".05"/>`+
    `<line x1="${x0}" x2="${x1}" y1="${yb}" y2="${yb}" stroke="${color}" opacity=".35" stroke-dasharray="3 3"/>`+
    `<path d="M${x0-5},${yb+2}l7,-5M${x0-5},${yb+6}l7,-5" stroke="${color}" stroke-width="1.2" opacity=".7" fill="none"/>`;
}
