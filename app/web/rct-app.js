/*
 * rct-app.js · Entry point of the dashboard: login, views, data source of the cards.
 * All data comes from the JSON API of the logger (rct_web.py).
 * Login with the inverter serial number (cookie); the server only returns data of this inverter, without ?serial=.
 *   POST /api/login {serial, pin}, /api/me           login or additional account; active inverter + accounts (401 = not logged in)
 *   POST /api/switch {serial}                         make another logged-in account active
 *   POST /api/logout {serial} or {all: true}          log out one account or all
 *   POST /api/pin {serial, old, new}                  change the own PIN (new cookie, other logins invalid)
 *   /api/latest                      {counter: {value, unit, ts}} – live values and counter readings
 *   /api/energy/daily?from=&to=      {total counter: [{start, change (kWh), partial}]}
 *   /api/series?keys=…&from=&to=     {value: [[ms, value], ...]} – minute values for the balance
 *   /api/series/days?from=&to=       ["YYYY-MM-DD", ...] – days with history (jump from the statistics into the balance)
 *   /api/archive                     monthly/yearly values from the inverter archive (format of the statistics card)
 *   /api/battery                     [["YYYY-MM-DD", SoH 0..1, charge cycles], ...] – battery ageing (system view)
 *   /api/battery/usage               [[Monday, usage 0..1, Ø low, Ø high, days, calibration days, delivered kWh, [[usage, kWh of the phase, kind] × Mon..Sun]], ...] – battery usage (system view)
 *   /api/export                      ZIP with Years.csv, Months.csv, Days.csv (always English; gear → download data)
 * Views by URL hash: #fluss (energy flow), #bilanz (balance), #statistik (statistics), #technik (system). The German
 * names are kept as stable identifiers for existing bookmarks.
 */
const v=new URL(import.meta.url).search,load=f=>import(new URL(f+v,import.meta.url));
const [{rctTiles,RCT_TILE_CSS,RCT_COLORS,RCT_PANEL,rctDayKey,rctPower,rctUsageHeatmap,t,tServer,translatePage,LANG,LOCALE}]=await Promise.all([load('./rct-shared.js'),load('./rct-energy-compare.js'),load('./rct-flow.js'),load('./rct-history.js')]);

const LIVE_REFRESH_MS=1000;  // live values: from the memory of the logger, no extra load on the inverter

// card configuration (series, names, colours); entity = total counter in the DB.
const SERIES=[
  {entity:'pv_total',name:'PV',color:'#cc1017',key:'pv',archive_entity:'wr:pv_total',
    annual_counter:{entities:[{entity:'pv_a_year'},{entity:'pv_b_year'}]}},
  {entity:'load_total',name:t('Consumption'),color:'#555555',key:'consumption',archive_entity:'wr:load_total',
    annual_counter:{entities:[{entity:'load_year'}]}},
  {entity:'grid_load_total',name:t('Grid import'),color:'#35b8ce',key:'import',archive_entity:'wr:grid_load_total',
    annual_counter:{entities:[{entity:'grid_load_year'}]}},
  {entity:'grid_feed_total',name:t('Feed-in'),color:'#00a21a',key:'export',archive_entity:'wr:grid_feed_total',
    annual_counter:{entities:[{entity:'grid_feed_year'}],absolute:true}}
];
// archive_entity: daily values from the inverter archive (precedence over own daily values); months/years via portal_data_url
const SELF_CONSUMPTION={consumption_entity:'load_total',grid_import_entity:'grid_load_total',name:t('Self-supply'),color:'#e8cf00',archive_entity:'wr:self_consumption',
  annual_counter:{entities:[{entity:'load_year'},{entity:'grid_load_year',factor:-1}]}};
const PV_SPLIT={a_entity:'pv_a_total',b_entity:'pv_b_total'};
// balance (rct-history): entity = measurement in the DB, role determines the role.
// The card computes consumption itself from PV + battery + grid; string A only for the split A/B.
const BALANCE_SERIES=[
  {entity:'pv_power',role:'pv',name:'PV'},
  {entity:'pv_a_power',role:'a',name:'A'},
  {entity:'battery_power',role:'battery',name:t('Battery')},
  {entity:'grid_power',role:'grid',name:t('Grid')},
  {entity:'soc',soc:true,name:'SOC'}
];

// live values for the moving end of the balance: {entity: [ms, value]} from /api/latest (no own query).
// PV total is not there (the DB derives it from A + B), SOC is 0..1 (the balance shows percent).
function balanceLive(latest){
  const at=e=>e&&e.value!==null&&e.value!==undefined&&e.ts?[Date.parse(e.ts),Number(e.value)]:null,out={};
  for(const s of BALANCE_SERIES){
    if(s.entity==='pv_power'){
      const a=at(latest.pv_a_power),b=at(latest.pv_b_power);
      if(a&&b)out.pv_power=[Math.max(a[0],b[0]),a[1]+b[1]];
    }else{const p=at(latest[s.entity]);if(p)out[s.entity]=s.soc?[p[0],p[1]*100]:p;}
  }
  return out;
}

const $=s=>document.querySelector(s);
// 401 = login expired/missing -> login screen
// With a time limit: after the phone wakes up, requests can otherwise hang forever and the display would stand still with old
// values, without a warning.
const FETCH_TIMEOUT_MS=30000,LIVE_TIMEOUT_MS=10000;
const getJSON=async(url,timeout=FETCH_TIMEOUT_MS)=>{const r=await fetch(url,{cache:'no-cache',signal:AbortSignal.timeout?.(timeout)});if(r.status===401){showLogin();throw new Error('not logged in');}
  if(!r.ok)throw new Error(`${url}: HTTP ${r.status}`);checkAccount(r);return r.json();};
const postJSON=(url,data)=>fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
// Every response names the inverter it comes from. If it is not the one of this page (account switched in another tab or
// logged out there), the page reloads instead of mixing values of two systems.
let account=null;
function checkAccount(r){
  const s=r.headers.get('X-RCT-Serial');
  if(account&&s&&s!==account){location.reload();throw new Error('account switched');}
}

// data source for the cards: latest is updated in place regularly.
// Cache of the data source: identical requests running at the same time (autarky and statistics at start) go to the
// server only once. Finished periods (end more than CACHE_SETTLE_MS ago) stay in memory so paging back draws at once;
// running periods are fetched again every time.
const CACHE_SETTLE_MS=10*60000,CACHE_MAX=24;
function makeCache(){
  const map=new Map();
  return (url,final)=>{
    let p=map.get(url);
    if(p){map.delete(url);map.set(url,p);return p;}  // most recently used to the back
    p=getJSON(url);map.set(url,p);
    // do not keep errors and running periods (running ones only while the request is in flight)
    p.then(()=>{if(!final)map.delete(url);},()=>map.delete(url));
    while(map.size>CACHE_MAX)map.delete(map.keys().next().value);
    return p;
  };
}

function makeSource(serial){
  const fetchDaily=makeCache(),fetchSeries=makeCache(),fetchDays=makeCache();
  const seriesUrl=(start,end,keys)=>
    `/api/series?keys=${encodeURIComponent(keys.join(','))}&from=${new Date(start).toISOString()}&to=${new Date(end).toISOString()}`;
  const src={serial,latest:{},
    async daily(start,end,ids){
      // end is exclusive (statistics logic): last day = day before end
      const last=new Date(new Date(end).getTime()-1),from=rctDayKey(new Date(start)),to=rctDayKey(last);
      const dayEnd=new Date(last.getFullYear(),last.getMonth(),last.getDate()+1);
      const data=await fetchDaily(`/api/energy/daily?from=${from}&to=${to}`,Date.now()-dayEnd>CACHE_SETTLE_MS);
      return Object.fromEntries(ids.map(id=>[id,data[id]||[]]));
    },
    // days with history as a set of day keys; end exclusive. Never cache: gaps are filled later.
    async days(start,end){
      return new Set(await fetchDays(`/api/series/days?from=${rctDayKey(new Date(start))}&to=${rctDayKey(new Date(new Date(end).getTime()-1))}`,false));
    },
    async series(start,end,keys){
      const data=await fetchSeries(seriesUrl(start,end,keys),Date.now()-new Date(end)>CACHE_SETTLE_MS);
      // preload the previous day in the background (most common next step in the balance) if this day had data
      const s=new Date(start);
      if(s.getHours()===0&&s.getMinutes()===0&&Object.values(data).some(a=>a.length)){
        const prev=new Date(s.getFullYear(),s.getMonth(),s.getDate()-1);
        setTimeout(()=>fetchSeries(seriesUrl(prev,s,keys),true).catch(()=>{}),300);
      }
      // the inverter stores the state of charge as 0..1, the card shows percent (copy: the cache stays unchanged)
      return data.soc?{...data,soc:data.soc.map(([t,v])=>[t,v===null?null:v*100])}:data;
    }};
  return src;
}

// system view: per component a heading + tiles,
// 2 tiles per row, on a PC up to 4 columns side by side, on a phone stacked.
const ICON={
  inverter:'M4 4h16v12H4zM8 20h8M12 16v4M7 8l3 3-3 3M12 13h5',
  alert:'M12 3l10 18H2zM12 10v5M12 18v.5',
  check:'M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18M7.5 12.5l3 3 6-6',
  thermo:'M10 4a2 2 0 0 1 4 0v10a4 4 0 1 1-4 0zM12 9v8',
  battery:'M7 6h10v15H7zM10 3h4v3M10 11h4M10 15h4',
  cycle:'M4 12a8 8 0 0 1 14-5.3M20 12a8 8 0 0 1-14 5.3M18 3v4h-4M6 21v-4h4',
  heart:'M12 20s-7-4.5-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.5-7 10-7 10z',
  calendar:'M4 6h16v14H4zM4 10h16M8 3v5M16 3v5',
  home:'M3 11l9-7 9 7M6 9.5V20h12V9.5',
  sine:'M2 12c2.5-8 5.5-8 8 0s5.5 8 8 0c1-3 2-4.5 4-5'
};
const C={orange:'var(--energy-solar-color, #ff9800)',teal:'var(--energy-battery-out-color, #4db6ac)',
  green:'var(--success-color, #43a047)',red:'var(--error-color, #db4437)',grey:'var(--secondary-text-color, #727272)'};
const num=(e,f)=>e&&e.value!==null&&e.value!==undefined?f(Number(e.value)):null;
const fix=(d,u)=>v=>v.toLocaleString(LOCALE,{maximumFractionDigits:d,minimumFractionDigits:d})+u;
const temp=fix(1,' °C'),watt=v=>(Math.round(v)<0?'−':'')+rctPower(v);
const tile=(key,name,icon,color,f)=>l=>({name,icon,color,value:num(l[key],f)});
const TECH=[
  {title:t('Inverter'),icon:'inverter',tiles:[faultTile,
    tile('temp_core',t('Core temperature'),'thermo',C.grey,temp),
    tile('temp_heatsink',t('Heat sink'),'thermo',C.grey,temp),
    tile('temp_bat_stage',t('Battery power stage'),'thermo',C.grey,temp)]},
  {id:'battery',title:t('Battery'),icon:'battery',tiles:[
    tile('soc',t('State of charge'),'battery',C.teal,v=>(v*100).toLocaleString(LOCALE,{maximumFractionDigits:0})+' %'),
    tile('battery_cycles',t('Charge cycles'),'cycle',C.teal,v=>Math.round(v).toLocaleString(LOCALE)),
    tile('battery_soh',t('State of health (SoH)'),'heart',C.teal,v=>(v*100).toLocaleString(LOCALE,{maximumFractionDigits:1})+' %'),
    effTile,
    tile('battery_stored',t('Total charged'),'battery',C.teal,kwh),
    tile('battery_used',t('Total discharged'),'battery',C.teal,kwh),
    calibTile]},
  {title:t('Photovoltaics'),icon:'panel',tiles:[
    tile('pv_a_power','String A','panel',C.orange,watt),
    tile('pv_b_power','String B','panel',C.orange,watt)]},
  {title:t('Consumption per phase'),icon:'home',tiles:[
    tile('load_l1','Phase L1','sine',C.grey,watt),
    tile('load_l2','Phase L2','sine',C.grey,watt),
    tile('load_l3','Phase L3','sine',C.grey,watt)]}
];
// fault bit fields fault[0..3].flt: 0 = no fault; otherwise the set bits as "field.bit" (meaning as in the RCT app)
const faultWords=l=>[0,1,2,3].map(i=>l['fault_'+i]),faultVal=w=>w?Number(w.value)>>>0:0;
function faultTile(l){
  const words=faultWords(l),base={name:t('Fault status'),full:true};
  if(words.every(w=>!w))return {...base,icon:'check',color:C.grey,value:null};
  const bits=[];
  words.forEach((w,i)=>{for(let b=0;b<32;b++)if(faultVal(w)&(2**b))bits.push(`${i+1}.${b}`);});
  if(!bits.length)return {...base,icon:'check',color:C.green,value:t('No fault')};
  return {...base,icon:'alert',color:C.red,value:(bits.length===1?t('1 fault'):t('{n} faults',{n:bits.length}))+' · Bit '+bits.join(', '),
    note:words.map((w,i)=>`${t('Field {n}',{n:i+1})}: 0x${faultVal(w).toString(16).toUpperCase().padStart(8,'0')}`).join(' · ')};
}
// symbol "System" in the header: with a red exclamation mark on a fault (index.html), visible in every view
function markFault(l){
  const a=$('nav a[href="#technik"]'),on=faultWords(l).some(w=>faultVal(w)!==0);
  if(a.classList.contains('fault')===on)return;
  a.classList.toggle('fault',on);
  a.title=on?t('System: inverter fault'):t('System');a.setAttribute('aria-label',a.title);
}
// total counters of the battery (Wh since commissioning), whole kWh, from 10 MWh in MWh
function kwh(v){return v>=1e7?fix(1,' MWh')(v/1e6):fix(0,' kWh')(v/1e3);}
// efficiency = total discharged / total charged (both since commissioning, measured at the battery). The current state of
// charge is missing from the discharged energy, but after a few hundred cycles that no longer matters.
function effTile(l){
  const s=num(l.battery_stored,v=>v),u=num(l.battery_used,v=>v);
  return {name:t('Efficiency'),icon:'cycle',color:C.teal,value:s>0&&u!==null?fix(1,' %')(u/s*100):null};
}
// next battery calibration: point in time in inverter local time, encoded as Unix time (as in the energy archive)
function calibTile(l){
  const e=l.bat_next_calib,base={name:t('Next calibration'),icon:'calendar',color:C.teal,full:true};
  if(!e||!e.value)return {...base,value:null};
  const d=new Date(Number(e.value)*1000),day=Date.UTC(d.getUTCFullYear(),d.getUTCMonth(),d.getUTCDate());
  const now=new Date(),n=Math.round((day-Date.UTC(now.getFullYear(),now.getMonth(),now.getDate()))/864e5);
  const rel=n===0?t('today'):n===1?t('tomorrow'):n>1?t('in {n} days',{n}):t('{n} days ago',{n:-n});
  return {...base,value:`${d.toLocaleDateString(LOCALE,{timeZone:'UTC',day:'2-digit',month:'2-digit'})} (${rel})`,
    note:num(l.bat_calib_interval,v=>t('Calibration every {n} days',{n:Math.round(v)}))};
}
// battery ageing: small SoH chart below "Battery" (one value per day, /api/battery). Fixed scale from 70 %, so half a
// percent does not look like a crash; only with smaller values does it reach lower. Tapping or hovering shows day, SoH and
// charge cycles. Only from BAT_MIN_DAYS, before that there would be just one point to see.
const BAT_MIN_DAYS=30,BAT_RELOAD_MS=3600e3,BAT_RETRY_MS=60e3,BAT_GAP_DAYS=7;
let bat=[],batNext=0,batSel=null,batHTML='';  // bat: [{t (day number), soh (%), cycles}]; batSel: index in bat
async function loadBattery(){
  if(Date.now()<batNext)return;
  batNext=Date.now()+BAT_RETRY_MS;
  try{
    const rows=await getJSON('/api/battery'),sel=bat[batSel]?.t;
    bat=rows.map(([d,soh,cycles])=>({t:Date.parse(d)/864e5,soh:soh*100,cycles}));
    batSel=bat.findIndex(p=>p.t===sel);if(batSel<0)batSel=null;
    batNext=Date.now()+BAT_RELOAD_MS;
    drawBattery();
  }catch(e){}  // next attempt after BAT_RETRY_MS
}
function batteryChart(){
  if(!bat.length||bat.at(-1).t-bat[0].t<BAT_MIN_DAYS)return '';
  const a=bat[0].t,b=bat.at(-1).t,low=Math.min(70,Math.floor(Math.min(...bat.map(p=>p.soh))/10)*10);
  const x=t=>(t-a)/(b-a)*100,y=s=>(100-s)/(100-low)*100,r=n=>n.toFixed(2);
  const date=(day,o)=>new Date(day*864e5).toLocaleDateString(LOCALE,{timeZone:'UTC',...o}),my={month:'2-digit',year:'numeric'};
  // gaps (inverter offline for longer) interrupt the line; "L" to the same point also makes a single day visible
  const path=bat.map((p,i)=>(i&&p.t-bat[i-1].t<=BAT_GAP_DAYS?'L':`M${r(x(p.t))} ${r(y(p.soh))}L`)+`${r(x(p.t))} ${r(y(p.soh))}`).join('');
  // time axis: year changes if at least two are in the range, otherwise start and end
  const y0=new Date(a*864e5).getUTCFullYear()+1,y1=new Date(b*864e5).getUTCFullYear(),step=Math.ceil((y1-y0+1)/6),ticks=[];
  for(let j=y0;j<=y1;j+=step)ticks.push([x(Date.UTC(j,0,1)/864e5),j]);
  const years=y1>y0,p=bat[batSel],pct=v=>v.toLocaleString(LOCALE,{maximumFractionDigits:1})+' %';
  const info=p?`${date(p.t,{day:'2-digit',month:'2-digit',year:'numeric'})}: ${pct(p.soh)}`+
    (p.cycles===null?'':', '+t('{n} cycles',{n:p.cycles.toLocaleString(LOCALE)})):t('since {d}',{d:date(a,my)});
  return `<div class="bat"><div class="bhead"><b>${t('Battery ageing')}</b><span>${info}</span></div>`+
    `<div class="bplot"><div class="by"><span>100 %</span><span>${low} %</span></div><div class="barea" role="img" `+
    `aria-label="${t('Battery health from {a} to {b}: {x} to {y}',{a:date(a,my),b:date(b,my),x:pct(bat[0].soh),y:pct(bat.at(-1).soh)})}">`+
    `<svg viewBox="0 0 100 100" preserveAspectRatio="none">`+(years?ticks.map(([q])=>`<path class="bgrid" d="M${r(q)} 0V100"/>`).join(''):'')+
    `<path class="bgrid" d="M0 0H100M0 100H100"/><path class="bline" d="${path}"/></svg>`+
    (p?`<i class="bdot" style="left:${r(x(p.t))}%;top:${r(y(p.soh))}%"></i>`:'')+`</div></div>`+
    `<div class="bx">${years?ticks.filter(([q])=>q>4&&q<96).map(([q,j])=>`<span style="left:${r(q)}%">${j}</span>`).join('')
      :`<span class="bfirst">${date(a,my)}</span><span class="blast">${date(b,my)}</span>`}</div></div>`;
}
function drawBattery(){batHTML=batteryChart()+rctUsageHeatmap(use,rctDayKey(new Date()),useSel,useYear,useLeg,useHelp);if(src)renderTech(src.latest);}
// battery usage: heatmap per week below the battery ageing (/api/battery/usage, same cycle as /api/battery).
// Tapping or hovering a field shows the week in the head, the "?" the explanation; ‹ › chooses the year.
let use=[],useNext=0,useSel=null,useYear=null,useLeg=null,useHelp=false;  // useSel: Monday of the chosen week; useYear null = most recent year; useLeg: legend field
async function loadUsage(){
  if(Date.now()<useNext)return;
  useNext=Date.now()+BAT_RETRY_MS;
  try{use=await getJSON('/api/battery/usage');useNext=Date.now()+BAT_RELOAD_MS;drawBattery();}
  catch(e){}  // next attempt after BAT_RETRY_MS
}
function pickUsage(e){
  if(e.target.closest?.('.uyears'))return;  // otherwise pointerdown would rebuild the button before the click
  const c=e.target.closest?.('.ucells [data-w]'),l=e.target.closest?.('.ulegend [data-l]');
  // the week stays chosen while the pointer is in the tile (otherwise it would get lost on the way to the days below)
  const sel=c?c.dataset.w:e.target.closest?.('.use')?useSel:null,leg=l?Number(l.dataset.l):null,help=!!e.target.closest?.('.uhelp');
  if(e.type==='pointermove'&&!c&&!l&&e.target.closest?.('.ucells,.ulegend'))return;  // gaps between fields
  if(sel!==useSel||leg!==useLeg||help!==useHelp){useSel=sel;useLeg=leg;useHelp=help;drawBattery();}
}
// events on #tech instead of the tile: the tiles are rebuilt with every new measurement.
function pickBattery(e){
  const area=e.target.closest?.('.barea');let sel=null;
  if(area&&bat.length){
    const box=area.getBoundingClientRect(),t=bat[0].t+(e.clientX-box.left)/box.width*(bat.at(-1).t-bat[0].t);
    sel=bat.reduce((m,p,i)=>Math.abs(p.t-t)<Math.abs(bat[m].t-t)?i:m,0);
  }
  if(sel!==batSel){batSel=sel;drawBattery();}
}
$('#tech').addEventListener('pointerdown',pickBattery);
$('#tech').addEventListener('pointermove',pickBattery);
$('#tech').addEventListener('pointerleave',e=>{if(e.pointerType==='mouse'){pickBattery({target:document.body});pickUsage({target:document.body});}});
$('#tech').addEventListener('pointerdown',pickUsage);
$('#tech').addEventListener('pointermove',pickUsage);
$('#tech').addEventListener('click',e=>{const b=e.target.closest?.('[data-uyear]');if(b&&!b.disabled){useYear=Number(b.dataset.uyear);useSel=null;drawBattery();}});
const TECH_CSS=`
  #tech{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,300px),1fr));gap:16px 16px;max-width:1440px;margin:0 auto;align-items:start}
  @media (min-width:1300px){#tech{grid-template-columns:repeat(4,minmax(0,1fr))}}
  .tsec{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;min-width:0}
  .tsec h2{grid-column:1/-1;display:flex;align-items:center;gap:8px;margin:4px 4px 0;font-size:16px;font-weight:500;line-height:28px}
  .tsec h2 svg{width:20px;height:20px;color:var(--secondary-text-color)}
  .htile{display:flex;align-items:center;gap:10px;min-width:0;padding:10px;box-sizing:border-box;min-height:56px;
    background:var(--card-background-color);border:1px solid var(--divider-color);border-radius:12px}
  .htile.full{grid-column:1/-1}
  .htile i{flex:none;display:grid;place-items:center;width:36px;height:36px;border-radius:50%;color:var(--c);
    background:color-mix(in srgb,var(--c) 20%,transparent)}
  .htile i svg{width:20px;height:20px}
  .htile i svg.panel{width:28px;height:21px}
  .tsec h2 svg.panel{width:24px;height:18px}
  .htile div{min-width:0}
  .htile b,.htile span{display:block;overflow-wrap:anywhere}
  .htile b{font-size:14px;font-weight:500;line-height:20px}
  .htile span{font-size:12px;line-height:16px;color:var(--primary-text-color);font-variant-numeric:tabular-nums}
  .bat{grid-column:1/-1;min-width:0;padding:10px;box-sizing:border-box;font-size:12px;line-height:16px;font-variant-numeric:tabular-nums;
    background:var(--card-background-color);border:1px solid var(--divider-color);border-radius:12px}
  .bhead{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:baseline;gap:0 8px;margin-bottom:8px}
  .bhead b{font-size:14px;font-weight:500;line-height:20px}
  .bplot{display:flex;gap:6px;height:64px}
  .by{flex:none;width:36px;display:flex;flex-direction:column;justify-content:space-between;text-align:right;margin:-8px 0}
  .by,.bx{color:var(--secondary-text-color)}
  .barea{position:relative;flex:1;min-width:0;cursor:crosshair;touch-action:pan-y}
  .barea svg{display:block;width:100%;height:100%;overflow:visible}
  .barea path{fill:none;vector-effect:non-scaling-stroke}
  .bgrid{stroke:var(--divider-color);stroke-width:1}
  .bline{stroke:var(--energy-battery-out-color, #4db6ac);stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
  .bdot{position:absolute;width:8px;height:8px;margin:-4px 0 0 -4px;border-radius:50%;pointer-events:none;
    background:var(--energy-battery-out-color, #4db6ac);box-shadow:0 0 0 2px var(--card-background-color)}
  .bx{position:relative;height:16px;margin:6px 0 0 42px}
  .bx span{position:absolute;transform:translateX(-50%)}
  .bx .bfirst{left:0;transform:none}
  .bx .blast{right:0;transform:none}
  .uyears{display:flex;align-items:center;gap:4px}
  .uyears b{min-width:36px;text-align:center}
  .uyears button{width:28px;height:28px;padding:0;border:1px solid var(--divider-color);border-radius:8px;cursor:pointer;
    background:transparent;color:var(--primary-text-color);font:inherit;font-size:16px;line-height:1}
  .uyears button:disabled{opacity:.35;cursor:default}
  .uinfo{height:16px;margin:-4px 0 4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .uq,.ulegend{color:var(--secondary-text-color)}
  .ucells{display:grid;grid-template-columns:20px repeat(14,minmax(0,1fr));gap:2px;align-items:center;touch-action:pan-y}
  .ucells i{position:relative;height:22px;display:grid;place-items:center;font-size:10px;font-style:normal;line-height:1}
  .utip{position:absolute;bottom:100%;left:50%;transform:translateX(-50%);margin-bottom:5px;padding:3px 6px;border-radius:4px;
    white-space:nowrap;font-size:11px;font-weight:500;pointer-events:none;z-index:2;
    background:var(--primary-text-color);color:var(--card-background-color)}
  .utip.low{bottom:auto;top:100%;margin:5px 0 0}  /* Q1: below the field, otherwise it covers the head */
  .ucells .u4,.ucells .u5{color:#fff}
  .ucells i,.ulegend i{border-radius:3px}
  .ulegend i{height:12px}
  .ucells i[data-w]{cursor:pointer}
  .u0{background:color-mix(in srgb,var(--secondary-text-color) 22%,transparent)}
  .u1{background:color-mix(in srgb,var(--rct-use) 20%,var(--card-background-color))}
  .u2{background:color-mix(in srgb,var(--rct-use) 40%,var(--card-background-color))}
  .u3{background:color-mix(in srgb,var(--rct-use) 60%,var(--card-background-color))}
  .u4{background:color-mix(in srgb,var(--rct-use) 80%,var(--card-background-color))}
  .u5{background:var(--rct-use)}
  .use{--rct-use:#2e9d3a;position:relative}
  .uhelp{box-sizing:border-box;width:20px;height:20px;min-height:0;margin-left:6px;padding:0;border:1px solid var(--divider-color);
    border-radius:6px;background:transparent;color:var(--secondary-text-color);font:inherit;font-size:12px;font-weight:600;line-height:18px;
    cursor:help;vertical-align:1px}  /* min-height: otherwise the global button height (30 px) applies and it becomes an oval */
  .uhelp.on{background:var(--divider-color);color:var(--primary-text-color)}
  .ubody{position:relative}
  .uhelpbox b{display:block;margin-bottom:4px;font-weight:600}
  .uhelpbox{position:absolute;left:0;right:0;top:-4px;z-index:3;padding:6px 8px;border-radius:6px;font-size:12px;line-height:16px;
    pointer-events:none;background:var(--primary-text-color);color:var(--card-background-color);box-shadow:0 4px 14px rgba(0,0,0,.25)}
  .ue{background:color-mix(in srgb,var(--divider-color) 40%,transparent)}
  .un{background:repeating-linear-gradient(45deg,var(--divider-color) 0 2px,transparent 2px 4px)}
  .ur{box-shadow:inset 0 0 0 1px var(--secondary-text-color)}
  .us{box-shadow:0 0 0 2px var(--primary-text-color);position:relative;z-index:1}
  .ulegend{position:relative;display:flex;align-items:center;gap:2px;margin-top:8px;flex-wrap:wrap}
  .utip.lg{left:0;transform:none}  /* above the legend, left-aligned: also fits narrow cards */
  .ulegend i{width:12px}
  .ulegend span{margin:0 4px}
  .ulegend span:first-of-type{margin-left:0}  /* not first-child: the label may come before it */
  .ulegend i{cursor:pointer}
  .udays{display:grid;grid-template-columns:28px repeat(7,minmax(0,1fr));gap:2px 3px;align-items:center;text-align:center;margin-top:10px}
  .udays span{font-size:11px;white-space:nowrap;overflow:hidden}
  .udays .ul{text-align:left;color:var(--secondary-text-color)}
  .udays i{height:22px;display:grid;place-items:center;font-size:10px;font-style:normal;line-height:1;border-radius:3px}
  .udays .u4,.udays .u5{color:#fff}
`;
// 'panel' = shared solar panel from rct-shared.js (as in the energy flow), otherwise a line symbol from ICON
const svg=k=>k==='panel'?`<svg class="panel" viewBox="0 0 ${RCT_PANEL.w} ${RCT_PANEL.h}">${RCT_PANEL.svg}</svg>`:`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${ICON[k]}"/></svg>`;
// only rebuild if the view is visible and something has changed (the live tick comes every second):
// otherwise tooltips and selection would keep getting lost. showView() catches up on drawing when switching.
let techHTML='';
function renderTech(latest){
  if(!latest||$('#tech').closest('[data-view]').hidden)return;
  loadBattery();loadUsage();
  const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  const html=`<style>${TECH_CSS}</style>`+TECH.map(sec=>`<div class="tsec"><h2>${svg(sec.icon)}${esc(sec.title)}</h2>`+
    sec.tiles.map(f=>{const t=f(latest);return `<div class="htile${t.full?' full':''}" style="--c:${t.color}" title="${esc(t.note)}">`+
      `<i>${svg(t.icon)}</i><div><b>${esc(t.name)}</b><span>${esc(t.value??'–')}</span></div></div>`;}).join('')+(sec.id==='battery'?batHTML:'')+'</div>').join('');
  if(html===techHTML)return;
  techHTML=html;$('#tech').innerHTML=html;
}

let src=null,cards=[],liveTimer=null,liveBusy=false,balanceCard=null,compareCard=null;

// only one request at a time: on a slow connection (phone) a response takes longer than the tick, otherwise requests
// would run in parallel and an older response could overwrite a newer one.
async function refreshLive(){
  if(!src||liveBusy)return;
  liveBusy=true;
  try{
    const latest=await getJSON('/api/latest',LIVE_TIMEOUT_MS);
    // replace in place: the cards read src.latest on their next load
    for(const k of Object.keys(src.latest))delete src.latest[k];
    Object.assign(src.latest,latest);
    const vals=Object.fromEntries(Object.entries(latest).map(([k,e])=>[k,e.value]));
    $('rct-flow').values=vals;
    renderTech(latest);
    markFault(latest);
    balanceCard?.pushLive(balanceLive(latest));
    const ts=Object.values(latest).map(e=>e.ts).filter(Boolean).sort().pop();
    // no clock in the header; only a warning if there are no or outdated values (> 5 min)
    const old=ts&&Date.now()-new Date(ts)>5*60000;
    $('#updated').textContent=!ts?t('no values yet'):old?t('values outdated'):'';
    if(old)$('#updated').title=t('Last values: ')+new Date(ts).toLocaleString(LOCALE);
  }catch(e){if(!$('#login').hidden)return;$('#updated').textContent=t('No connection to the logger');}
  finally{liveBusy=false;}
}

// no white focus ring around the chart: the chart frame (.scroller) is focusable for the keyboard but has no focus style of
// its own in the card; on tap the browser drew its default ring. The rule is attached as an adoptedStyleSheet to the shadow
// root and so survives every redraw.
const NO_FOCUS_RING=(()=>{try{const sh=new CSSStyleSheet();sh.replaceSync('.scroller:focus,.wrap:focus,svg:focus{outline:none}');return sh;}catch(e){return null;}})();
function noFocusRing(card){
  if(NO_FOCUS_RING&&card.shadowRoot)card.shadowRoot.adoptedStyleSheets=[...card.shadowRoot.adoptedStyleSheets,NO_FOCUS_RING];
}

async function startDashboard(serial){
  src=makeSource(serial);
  await refreshLive();
  // rebuild the cards so they load with the new source
  for(const [sel,type,cfg] of [['#autarky','rct-autarky',{default_period:'week'}],
                               ['#compare','rct-energy-compare',{default_period:'week',pv_split:PV_SPLIT,drill:true,compare_previous:true}],
                               ['#balance','rct-history',{series:BALANCE_SERIES,
                                 day_tiles:day=>customElements.get('rct-energy-compare').dayTiles(src,day,{series:SERIES,self_consumption:SELF_CONSUMPTION,pv_split:PV_SPLIT})}]]){
    const el=document.createElement(type);
    el.setConfig(type==='rct-history'?cfg:{...cfg,series:SERIES,self_consumption:SELF_CONSUMPTION,
      portal_data_url:'/api/archive'});
    $(sel).replaceChildren(el);
    if(type==='rct-history')balanceCard=el;
    // jump from the daily bar of the statistics into the balance and back. Switch the view first (hidden, the card has no
    // width); the change is in the browser history, so the browser's "back" also leads to the statistics.
    if(cfg.drill){
      compareCard=el;
      el.addEventListener('rct-open-day',e=>{location.hash='#bilanz';showView();balanceCard.openDay(e.detail.date,e.detail.from);});
    }
    el.addEventListener('rct-back',e=>{location.hash='#statistik';showView();compareCard.show(e.detail.period,e.detail.date,e.detail.date);});
    noFocusRing(el);
    el.source=src;
  }
  clearInterval(liveTimer);liveTimer=setInterval(()=>{if(!document.hidden)refreshLive();},LIVE_REFRESH_MS);
}
// tab visible again: update at once instead of waiting for the next tick
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&src&&$('#login').hidden)refreshLive();});

function showView(){
  // #vergleich = old name of the statistics view (bookmarks)
  let name=location.hash==='#vergleich'?'statistik':location.hash.slice(1);
  if(![...document.querySelectorAll('[data-view]')].some(e=>e.dataset.view===name))name='fluss';  // empty or unknown
  document.querySelectorAll('[data-view]').forEach(e=>e.hidden=e.dataset.view!==name);
  document.querySelectorAll('nav a').forEach(a=>{const on=a.hash==='#'+name;a.classList.toggle('active',on);on?a.setAttribute('aria-current','page'):a.removeAttribute('aria-current');});
  if(src)renderTech(src.latest);  // not drawn in the background: catch up at once when switching
}

// login screen: serial number of the own inverter and PIN (approval list on the server, see README).
function showLogin(){
  if(!$('#login').hidden)return;  // already open: otherwise the cursor would jump back to the first field in the middle of typing
  clearInterval(liveTimer);
  $('#login').hidden=false;document.body.classList.add('locked');$('#updated').textContent='';$('#who').textContent='';$('#account').textContent='';
  const form=$('#login form'),input=$('#login input[name=serial]'),pin=$('#login input[name=pin]'),msg=$('#login .msg');
  input.focus();
  form.onsubmit=async e=>{
    e.preventDefault();msg.textContent='';form.querySelector('button').disabled=true;
    try{
      const r=await postJSON('/api/login',{serial:input.value,pin:pin.value});
      if(r.ok){location.reload();return;}
      msg.textContent=tServer((await r.json().catch(()=>({}))).error)||t('Login failed (HTTP {s})',{s:r.status});
    }catch(err){msg.textContent=t('No connection to the logger');}
    form.querySelector('button').disabled=false;pin.value='';pin.focus();
  };
}

// change the PIN (dialog): current PIN + new PIN twice; the server sets a new cookie.
function setupPinDialog(){
  const box=$('#pinbox'),form=box.querySelector('form'),msg=box.querySelector('.msg'),save=form.querySelector('button[type=submit]');
  const f=n=>form.querySelector(`input[name=${n}]`);
  $('#pinbtn').onclick=()=>{$('#settings').open=false;form.reset();msg.textContent='';msg.style.color='';save.disabled=false;box.showModal();f('old').focus();};
  form.querySelector('button[value=cancel]').onclick=()=>box.close();
  form.onsubmit=async e=>{
    e.preventDefault();msg.style.color='';
    if(f('new').value!==f('new2').value){msg.textContent=t('The new passwords do not match.');f('new2').focus();return;}
    if(f('new').value.trim().length<6){msg.textContent=t('The new password needs at least 6 characters.');f('new').focus();return;}
    msg.textContent='';save.disabled=true;
    try{
      const r=await postJSON('/api/pin',{serial:account,old:f('old').value,new:f('new').value});
      if(r.status===401){box.close();showLogin();return;}
      if(r.ok){msg.style.color='var(--primary-color)';msg.textContent=t('Password changed.');setTimeout(()=>box.close(),1200);return;}
      msg.textContent=tServer((await r.json().catch(()=>({}))).error)||t('Change failed (HTTP {s})',{s:r.status});
    }catch(err){msg.textContent=t('No connection to the logger');}
    save.disabled=false;
  };
}

// accounts of this browser: list for switching (from two), log in another account, log out. After every switch the page
// reloads so nothing of the previous inverter remains; the view (#…) stays.
function setupAccounts(me){
  const list=me.accounts||[],many=list.length>1,label=a=>a.description||t('Inverter');
  const act=async(btn,url,data,failed)=>{
    btn.disabled=true;
    try{const r=await postJSON(url,data);if(!r.ok&&r.status!==401&&r.status!==403)throw new Error(`HTTP ${r.status}`);location.reload();}
    catch(e){btn.disabled=false;failed();}
  };
  $('#account').textContent=many?label(me):'';
  $('#who').hidden=many;$('#accounts').hidden=!many;
  if(many)$('#accounts').replaceChildren(...list.map(a=>{
    const btn=document.createElement('button'),name=document.createElement('b'),sn=document.createElement('span');
    name.textContent=label(a);sn.textContent='S/N '+a.serial;btn.append(name,sn);
    if(a.serial===me.serial){btn.setAttribute('aria-current','true');btn.onclick=()=>{$('#settings').open=false;};}
    else btn.onclick=()=>act(btn,'/api/switch',{serial:a.serial},()=>{sn.textContent=t('No connection, try again');});
    return btn;
  }));
  const out=$('#logout'),all=$('#logoutall'),failed=btn=>()=>{btn.textContent=t('No connection, log out again');};
  all.hidden=!many;
  out.onclick=()=>act(out,'/api/logout',{serial:me.serial},failed(out));
  all.onclick=()=>act(all,'/api/logout',{all:true},failed(all));
  const box=$('#accbox'),form=box.querySelector('form'),msg=box.querySelector('.msg'),save=form.querySelector('button[type=submit]');
  const f=n=>form.querySelector(`input[name=${n}]`);
  $('#addaccount').onclick=()=>{$('#settings').open=false;form.reset();msg.textContent='';save.disabled=false;box.showModal();f('serial').focus();};
  form.querySelector('button[value=cancel]').onclick=()=>box.close();
  form.onsubmit=async e=>{
    e.preventDefault();msg.textContent='';save.disabled=true;
    try{
      const r=await postJSON('/api/login',{serial:f('serial').value,pin:f('pin').value});
      if(r.ok){location.reload();return;}
      msg.textContent=tServer((await r.json().catch(()=>({}))).error)||t('Login failed (HTTP {s})',{s:r.status});
    }catch(err){msg.textContent=t('No connection to the logger');}
    save.disabled=false;f('pin').value='';f('pin').focus();
  };
}

// all yearly, monthly and daily values as a ZIP with three CSV files (English, comma separated)
function setupExport(){
  const btn=$('#export'),label=btn.textContent;
  btn.onclick=async()=>{
    btn.disabled=true;btn.textContent=t('Creating …');
    let text=label;
    try{
      const r=await fetch('/api/export');
      if(r.status===401){showLogin();return;}
      if(!r.ok)throw new Error(`HTTP ${r.status}`);
      checkAccount(r);
      const url=URL.createObjectURL(await r.blob()),a=document.createElement('a');
      a.href=url;a.download=`${t('PV-Energy')}-${rctDayKey(new Date())}.zip`;a.click();
      setTimeout(()=>URL.revokeObjectURL(url),60000);
      $('#settings').open=false;
    }catch(err){text=t('Failed, try again');}
    finally{btn.disabled=false;btn.textContent=text;}
  };
}

async function main(){
  translatePage();  // static texts of index.html (English in the file) in the language of the browser
  window.addEventListener('hashchange',showView);showView();
  // view chosen via the header: the path through the levels has ended, no back button any more (balance and statistics)
  $('nav').addEventListener('click',e=>{if(e.target.closest('a')){balanceCard?.clearBack();compareCard?.clearBack();}});
  // cards with their own fetch (statistics: /api/archive) report an expired login via an event
  window.addEventListener('rct-unauthorized',()=>{if($('#login').hidden)showLogin();});
  let me;
  while(!me){
    try{me=await getJSON('/api/me');}
    catch(e){
      if(!$('#login').hidden)return;  // 401 -> showLogin() is already open
      $('#updated').textContent=t('No connection to the logger');  // e.g. restart of the container: keep trying
      await new Promise(r=>setTimeout(r,3000));
    }
  }
  $('#updated').textContent='';
  if(!me?.serial){showLogin();return;}
  account=me.serial;
  // device name and below it the serial number are in the settings menu (not in the header)
  const name=document.createElement('b'),sn=document.createElement('span');
  name.textContent=me.description||t('Inverter');sn.textContent='S/N '+me.serial;
  $('#who').replaceChildren(name,sn);
  $('#settings').hidden=false;
  // close the menu on a click outside or Esc
  document.addEventListener('click',e=>{if(!$('#settings').contains(e.target))$('#settings').open=false;});
  document.addEventListener('keydown',e=>{if(e.key==='Escape')$('#settings').open=false;});
  setupExport();
  setupPinDialog();
  setupAccounts(me);
  await startDashboard(me.serial);
}
main();
