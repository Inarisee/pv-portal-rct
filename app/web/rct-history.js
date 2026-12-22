/*
 * rct-history.js · Tagesdiagramm „Bilanz“ mit Ladestand.
 *  - Datenquelle: card.source.series(start, end, keys) -> {key: [[ms, wert], ...]} (rct-app.js).
 *  - Reihen werden über `role` erkannt (pv, a, grid, battery) bzw. soc: true;
 *    `entity` ist der Schlüssel des Werts in der DB (z. B. pv_power, grid_power).
 *  - config.day_tiles(tag) -> Promise mit den Kacheln (rctTiles) der Tagesenergie, unter der Legende (optional).
 */
// Gemeinsame Bausteine mit demselben ?v=… laden wie diese Datei, damit der Cache-Buster aus index.html
// auch für importierte Dateien gilt (ein statisches import hätte keinen Versionsparameter).
const {RCT_COLORS,RCT_CHART_H,RCT_TILE_CSS,rctTiles,rctPinch,rctDoubleTap,rctEscape,rctDayKey,rctDateForKey,rctSyncScroll,rctAxis,rctAxisBreak,rctPower,RCT_UP_CSS}=await import(new URL('./rct-shared.js'+new URL(import.meta.url).search,import.meta.url));

class RctHistory extends HTMLElement {
  // Kommt länger als GAP_MS kein neuer Wert, ist das eine Lücke: Der letzte Wert gilt dann nur noch HOLD_MS (so lang wie
  // ein Wert des 5-min-Verlaufs), danach bleibt das Diagramm leer. Normal kommt mindestens alle 5 min ein Wert.
  static GAP_MS=900000;static HOLD_MS=300000;
  static historyPoints(states,start,end){
    const points=states.map(s=>{
      const t=+new Date(s.last_changed||s.last_updated);
      const text=s.state==null?'':String(s.state).trim();
      return [t,text!==''&&Number.isFinite(Number(text))?Number(text):null];
    }).filter(p=>Number.isFinite(p[0])&&p[0]<=end).sort((a,b)=>a[0]-b[0]);
    // The last value before midnight is carried to the range start.
    const before=points.filter(p=>p[0]<=start).pop();
    const output=points.filter(p=>p[0]>start);
    if(before)output.unshift([start,before[1]]);
    // Bridge only bounded short unavailable intervals; never extrapolate a missing tail.
    for(let i=0;i<output.length;i++){
      if(output[i][1]!==null || i===0 || output[i-1][1]===null)continue;
      let j=i;while(j<output.length && output[j][1]===null)j++;
      if(j<output.length && output[j][0]-output[i][0]<=1200000){
        const begin=[output[i][0],output[i-1][1]],recovered=[output[j][0],output[j][1],true];
        output.splice(i,j-i+1,begin,recovered);i++;
      }
    }
    // Lücken (auch bis zum Ende) leer lassen statt den letzten Wert fortzuschreiben; p[2] = oben überbrückt
    const out=[];
    output.forEach((p,i)=>{
      out.push(p);
      const next=output[i+1],until=next?next[0]:end;
      if(p[1]===null||next?.[2])return;
      if(until-p[0]>RctHistory.GAP_MS)out.push([p[0]+RctHistory.HOLD_MS,null]);
      else if(!next&&p[0]<end)out.push([end,p[1]]);
    });
    return out;
  }
  // Datenausfall am laufenden Tag erkennen. Ergebnis: null (alles aktuell) oder {since, silent}:
  // since = Beginn des Ausfalls (null = schon vor Tagesbeginn), silent = von keinem Sensor kommen mehr Werte.
  // Zwei Anzeichen, weil bei einer Störung nicht jeder Sensor „unavailable“ meldet, manche bleiben einfach stehen:
  //   1. seit über 10 min kein neuer Wert von irgendeinem Sensor (normal kommt etwa alle 30 s einer)
  //   2. PV, Speicher oder Netz haben gerade keinen Wert
  static staleInfo(data,raw,start,now){
    let newest=null;
    for(const states of raw)for(const s of states){
      const t=+new Date(s.last_changed||s.last_updated);
      if(t>start&&t<=now&&s.state!==''&&Number.isFinite(Number(s.state)))newest=Math.max(newest??t,t);
    }
    if(newest===null||now-newest>600000)return {since:newest,silent:true};
    let since=Infinity;
    for(const s of data){
      if(s.pvRole!=='total'&&s.role!=='battery'&&s.role!=='grid')continue;
      let i=s.points.length;while(i>0&&s.points[i-1][1]===null)i--;
      if(i<s.points.length||!i)since=Math.min(since,i<s.points.length?s.points[i][0]:start);
    }
    return since===Infinity?null:{since:since>start?since:null,silent:false};
  }
  static valueAt(series,time,cutoff){
    if(!series || time>cutoff)return null;
    let prev=null;
    for(const p of series.points){
      if(p[0]>time){
        if(p[2]&&prev&&prev[1]!==null)return prev[1]+(p[1]-prev[1])*(time-prev[0])/(p[0]-prev[0]);
        break;
      }prev=p;
    }
    return prev?prev[1]:null;
  }
  setConfig(config){
    const series=config.series.map(s=>({...s}));
    // PV gesamt und String A über die Rolle (role: 'pv' / 'a'); String B = Gesamt − A
    const pv=series.find(s=>s.role==='pv');
    if(pv){pv.pvRole='total';pv.name=pv.name||'PV';const a=series.find(s=>s.role==='a');if(a)a.pvRole='a';}
    this.config={...config,series};this.day ||=new Date();this.hiddenSeries=new Set();if(!this.shadowRoot)this.attachShadow({mode:'open'});this._load();}
  // Tag aus der Statistik öffnen; from = Zeitraum dort ('week'/'month', null = kein Rücksprung-Knopf).
  // Der Knopf meldet „rct-back“ {period, date} mit dem inzwischen gezeigten Tag (rct-app.js).
  openDay(date,from){this.from=from;this.day=new Date(date);this._selTime=null;this._load();}
  // Rücksprung entfernen, ohne neu zu zeichnen: Die Ansicht kann verborgen sein (Breite 0)
  clearBack(){
    this.from=null;
    const up=this.shadowRoot?.querySelector('.up');
    if(up){up.closest('.controls').style.justifyContent='';up.remove();}
  }
  // Datenquelle setzen
  set source(src){this._src=src;if(!this.data&&!this.busy)this._load();}
  // Aktualisierung ohne zusätzliche Last am WR (alles aus dem Logger):
  //  - Minutenwerte: alle DELTA_MS nur das Neue nachladen (Fenster DELTA_OVERLAP_MS zurück, damit verspätet
  //    gespeicherte Werte und abgeleitete Reihen wie PV = A + B vollständig ankommen), alle FULL_MS den ganzen Tag
  //    (der Logger füllt Lücken später aus dem 5-min-Verlauf des WR auf, auch weiter zurück).
  //  - Live-Ende: pushLive() bekommt die Live-Werte, die die Seite ohnehin jede Sekunde holt, und hängt sie hinter
  //    den letzten Minutenwert; der nächste Minutenwert ersetzt sie.
  //  - Gezeichnet wird höchstens alle TICK_MS, nur sichtbar und nicht während einer Bedienung (Antippen, Zoomen, Datum).
  static TICK_MS=5000;static DELTA_MS=60000;static DELTA_OVERLAP_MS=300000;static FULL_MS=900000;static UI_QUIET_MS=2000;static TAIL_MAX=5000;
  connectedCallback(){
    this.timer ||=setInterval(()=>this._tick(),RctHistory.TICK_MS);
    // Zurück in den Tab bzw. in die Ansicht Bilanz: gleich aktualisieren statt bis zum nächsten Takt zu warten
    if(!this._onShow){this._onShow=()=>setTimeout(()=>this._tick(),0);document.addEventListener('visibilitychange',this._onShow);window.addEventListener('hashchange',this._onShow);}
    // Versteckt (Ansicht gewechselt, Breite 0) nicht zeichnen. Beim Wiederzeigen hat der Browser die Scrollposition
    // vergessen: gezoomt neu zeichnen, damit draw() den gemerkten Ausschnitt (_viewOff) wiederherstellt.
    if(typeof ResizeObserver!=='undefined'){this.resizeObserver ||=new ResizeObserver(()=>{const width=this.clientWidth;if(!width||!this.data)return;
      if(width!==this._drawWidth||this.autoZoom===false){this._drawWidth=width;if(this._dirty)this._prepare();this.draw();}});this.resizeObserver.observe(this);}
  }
  disconnectedCallback(){clearInterval(this.timer);this.timer=null;this.resizeObserver?.disconnect();
    if(this._onShow){document.removeEventListener('visibilitychange',this._onShow);window.removeEventListener('hashchange',this._onShow);this._onShow=null;}}
  _visible(){return !document.hidden&&this.isConnected&&this.offsetParent!==null;}
  _isLiveDay(){return this.start!==undefined&&rctDayKey(this.start)===rctDayKey(new Date());}
  // Bedienung läuft: Neuzeichnen würde Finger/Zoom/Datumsfeld unterbrechen (draw ersetzt das ganze Diagramm)
  // _touching mit Zeitgrenze: Ein verlorenes touchend (Element ersetzt) blockiert sonst das Neuzeichnen für immer
  _interacting(){return (this._touching&&Date.now()-(this._lastUI||0)<10000)||Date.now()-(this._lastUI||0)<RctHistory.UI_QUIET_MS||!!this.shadowRoot?.querySelector('.label input');}
  _tick(){
    if(!this._src||!this.config||this.busy||!this._visible())return;
    if(!this.data){this._load();return;}  // erstes Laden fehlgeschlagen: erneut versuchen
    // Mitternacht: wer „heute“ ansah, sieht auch danach „heute“
    if(this._followToday&&rctDayKey(this.day)!==rctDayKey(new Date())){this.day=new Date();this._selTime=null;this._load();return;}
    if(!this._isLiveDay())return;
    const now=Date.now();
    if(now-(this._fullAt||0)>=RctHistory.FULL_MS){this._load(true);return;}
    if(now-(this._deltaAt||0)>=RctHistory.DELTA_MS){this._loadDelta();return;}
    this._redrawLive();
  }
  _redrawLive(){if(!this._dirty||!this._visible()||this._interacting())return;this._prepare();this.draw();}
  // Live-Werte {entity: [ms, wert]} (rct-app.js, jede Sekunde): nur für den heutigen Tag, nur hinter dem letzten Minutenwert
  pushLive(points){
    if(!this._raw||!this._isLiveDay())return;
    for(const [k,p] of Object.entries(points||{})){
      if(!(k in this._raw)||!p||!Number.isFinite(p[0])||p[0]<=this.start||p[0]>Date.now()+60000)continue;
      const raw=this._raw[k],tail=this._tail[k] ||=[],last=Math.max(raw.length?raw[raw.length-1][0]:-Infinity,tail.length?tail[tail.length-1][0]:-Infinity);
      if(p[0]<=last)continue;
      tail.push([p[0],p[1]]);if(tail.length>RctHistory.TAIL_MAX)tail.splice(0,tail.length-RctHistory.TAIL_MAX);
      this._dirty=true;
    }
  }
  // Ganzer Tag (Tageswechsel, Blättern, alle FULL_MS). background: im Takt, nicht vom Nutzer ausgelöst
  async _load(background){
    if(!this._src||!this.config)return;this.busy=true;const generation=this.generation=(this.generation||0)+1;
    const start=new Date(this.day.getFullYear(),this.day.getMonth(),this.day.getDate()),end=new Date(start);end.setDate(end.getDate()+1);const queryEnd=new Date(Math.min(+end,Date.now()));
    try{
      const keys=this.config.series.map(s=>s.entity);
      const series=await this._src.series(start,queryEnd,keys);
      if(generation!==this.generation)return;
      const sameDay=this.start===+start;this._loadError='';
      this.start=+start;this.end=+end;this._followToday=rctDayKey(start)===rctDayKey(new Date());
      this._raw=Object.fromEntries(keys.map(k=>[k,(series[k]||[]).slice()]));
      if(!sameDay)this._tail={};
      this._trimTail();this._fullAt=this._deltaAt=Date.now();this._fetchedTo=+queryEnd;this._loadTotals();
      this._prepare();
      if(background&&(!this._visible()||this._interacting()))return;  // zeichnet der nächste Takt bzw. die Rückkehr
      this.draw();
    }catch(e){
      if(generation!==this.generation)return;
      if(!this.data)this.shadowRoot.textContent='Verlauf konnte nicht geladen werden: '+(e.message||String(e));
      else if(!background){  // beim angezeigten Tag bleiben, sonst zählten weitere Klicks vom nicht geladenen Tag aus
        this._loadError=`${this.day.toLocaleDateString('de-DE')} konnte nicht geladen werden. Bitte erneut versuchen.`;
        this.day=new Date(this.start);this.draw();
      }
    }finally{if(generation===this.generation)this.busy=false;}
  }
  // Tagesenergie des gezeigten Tages, unabhängig vom Diagramm: Scheitert die Abfrage, bleiben die bisherigen Werte stehen
  async _loadTotals(){
    if(!this.config.day_tiles)return;
    const start=this.start,request=this._totalsRequest=(this._totalsRequest||0)+1;
    if(this._totals&&this._totals.start!==start)  // neuer Tag: bis zur Antwort leere Kacheln, damit die Höhe gleich bleibt
      this._totals={start,items:this._totals.items.map(it=>({...it,value:null,strings:it.strings&&'\u00a0'}))};
    try{
      const items=await this.config.day_tiles(new Date(start));
      if(request!==this._totalsRequest||start!==this.start)return;
      this._totals={start,items};
      const el=this.shadowRoot.querySelector('.daytotal');if(el)el.innerHTML=this._totalsHTML();
    }catch(e){/* nächster Versuch mit dem nächsten Abruf */}
  }
  _totalsHTML(){
    if(!this._totals)return '';
    return rctTiles('total',`Gesamt ${new Date(this.start).toLocaleDateString('de-DE')}`,this._isLiveDay()?'bis jetzt':'',this._totals.items);
  }
  // Nur das Neue seit dem letzten Abruf (heute): ersetzt je Reihe alles ab dem ersten neuen Wert
  async _loadDelta(){
    const generation=this.generation,start=this.start,keys=this.config.series.map(s=>s.entity);
    const from=new Date(Math.max(start,(this._fetchedTo||start)-RctHistory.DELTA_OVERLAP_MS)),to=new Date(Math.min(this.end,Date.now()));
    this._deltaAt=Date.now();this.busy=true;this._loadTotals();
    try{
      const series=await this._src.series(from,to,keys);
      if(generation!==this.generation||start!==this.start)return;
      for(const k of keys){
        const add=series[k]||[];if(!add.length)continue;
        const first=add[0][0];this._raw[k]=this._raw[k].filter(p=>p[0]<first).concat(add);
      }
      this._fetchedTo=+to;this._trimTail();this._dirty=true;this._loadError='';
    }catch(e){/* nächster Versuch im nächsten Takt; die Anzeige bleibt */}
    finally{if(generation===this.generation)this.busy=false;}
    this._redrawLive();
  }
  // Live-Werte, die ein Minutenwert schon abdeckt, verwerfen
  _trimTail(){
    for(const k of Object.keys(this._tail||{})){
      const raw=this._raw[k]||[],last=raw.length?raw[raw.length-1][0]:-Infinity;
      this._tail[k]=this._tail[k].filter(p=>p[0]>last);
    }
  }
  // Rohdaten (Minutenwerte + Live-Ende) für die Darstellung aufbereiten
  _prepare(){
    const start=this.start,end=this.end,queryEnd=Math.min(end,Date.now()),keys=this.config.series.map(s=>s.entity);
    // Messreihen [[ms, wert], ...] in das Zustandsformat übersetzen, das historyPoints/staleInfo erwarten
    const result=keys.map(k=>[...(this._raw[k]||[]),...((this._tail||{})[k]||[])].map(([t,v])=>({entity_id:k,state:v===null?'':String(v),last_changed:t})));
    this.rawHistory=result;this.cutoff=queryEnd;
    this.data=this.config.series.map(s=>({...s,points:RctHistory.historyPoints(result.find(a=>a[0]?.entity_id===s.entity)||[],start,queryEnd)}));
    this._stale=this.cutoff<this.end?RctHistory.staleInfo(this.data,result,this.start,this.cutoff):null;
    // Kommt gar nichts mehr, endet die Darstellung am letzten echten Wert statt ihn bis jetzt fortzuschreiben.
    if(this._stale?.silent)this.cutoff=this._stale.since??this.start;
    // Auto-fit only the time span with actual measurements; the underlying day remains 00–24 h.
    const loadedDay=rctDayKey(start);if(this._loadedDay!==loadedDay){this._loadedDay=loadedDay;this.autoZoom=true;this._centerOff=undefined;this._anchor=undefined;}
    if(this.autoZoom!==false){this.zoom=1;this.domainEnd=this._fitEnd();}
    this._dirty=false;
  }
  _fitEnd(){
    // Ignore the carried-forward midnight state; it is not a new measurement.
    const last=this.data.reduce((latest,s)=>{
      for(let i=s.points.length-1;i>=0;i--){
        const p=s.points[i];
        if(p[1]!==null && p[0]>this.start)return Math.max(latest,p[0]);
      }
      return latest;
    },this.start);
    return Math.min(this.end,this.start+Math.max(7200000,Math.min(last,this.end)-this.start));
  }
  static resample(points,start,stop,step){
    // Zeitgewichtetes Mittel je Intervall; Intervalle ohne ausreichende Messung bleiben leer (null).
    const n=Math.max(1,Math.ceil((stop-start)/step)),sum=new Array(n).fill(0),w=new Array(n).fill(0);
    for(let k=0;k<points.length;k++){
      const v=points[k][1];if(v===null)continue;
      let a=Math.max(points[k][0],start);const b=Math.min(k+1<points.length?points[k+1][0]:stop,stop);
      if(b<=a)continue;
      let i=Math.floor((a-start)/step);
      while(a<b&&i<n){const e=Math.min(b,start+(i+1)*step);sum[i]+=v*(e-a);w[i]+=e-a;a=e;i++;}
    }
    return {n,vals:sum.map((s,i)=>{const len=Math.min(step,stop-(start+i*step));return len>0&&w[i]>=len*.3?s/w[i]:null;})};
  }
  draw(){
    // Mitte des sichtbaren Ausschnitts (Zeit seit Tagesbeginn, _viewOff, laufend beim Scrollen gemerkt), damit
    // Zoom/Neuzeichnen den Bereich beibehält. Nicht aus scrollLeft lesen: Nach dem Verstecken der Ansicht steht es auf 0.
    if(this._centerOff===undefined&&this.autoZoom===false&&this._viewOff!==undefined)this._centerOff=this._viewOff;
    const esc=rctEscape,zoom=this.zoom||1,fit=this.autoZoom!==false;
    const cw=Math.max(160,Math.floor(this.clientWidth||360)),W=cw*zoom,wide=cw>=600;
    const R=wide?16:10;let L=wide?54:40,pw=W-L-R;
    const dEnd=fit?(this.domainEnd||this.end):this.end,span=Math.max(60000,dEnd-this.start);
    const lim=Math.min(this.end,this.cutoff||this.end,dEnd);
    const x=t=>L+(t-this.start)/span*pw;
    this._geo={L,pw,span};
    const MAXZ=60,step=Math.max(1,Math.round(Math.min(4,1.6/(pw/(span/60000)))*60))*1000;
    const kindOf=s=>s.soc?'soc':s.pvRole==='total'?'pv':s.pvRole==='a'?'a':['battery','grid','home'].includes(s.role)?s.role:'other';
    const rs=this.data.map(s=>({s,kind:kindOf(s),...RctHistory.resample(s.points,this.start,lim,step)}));
    const n=rs.length?rs[0].n:1;
    const R_=k=>rs.find(r=>r.kind===k),rPV=R_('pv'),rA=(x=>x&&x.vals.some(v=>v!==null)?x:undefined)(R_('a')),rB=R_('battery'),rG=R_('grid'),rS=R_('soc');
    const zeros=new Array(n).fill(0);
    const fg='var(--primary-text-color, #888888)',sec='var(--secondary-text-color, #888888)',bg='var(--card-background-color, #ffffff)';
    const C={pv:RCT_COLORS.solar,a:RCT_COLORS.stringA,b:'color-mix(in srgb, var(--energy-solar-color, #ff9800) 78%, black)',gp:RCT_COLORS.imported,gn:RCT_COLORS.exported,bp:RCT_COLORS.batteryOut,bn:RCT_COLORS.batteryIn};
    // Bilanz: oben Herkunft (PV, Speicher entladen, Netzbezug), unten Verwendung
    // außer Haus (Speicher laden, Einspeisung). Nur Messwerte, keine Zuordnung. Hausverbrauch = oben − unten (Linie).
    const bal=(()=>{
      const pv=rPV?rPV.vals:zeros,bt=rB?rB.vals:zeros,gd=rG?rG.vals:zeros,o={pv:[],bout:[],gin:[],chg:[],exp:[],home:[]};
      for(let i=0;i<n;i++){
        if(pv[i]===null||bt[i]===null||gd[i]===null){for(const k in o)o[k].push(null);continue;}
        const p=Math.max(0,pv[i]),bo=Math.max(0,bt[i]),gi=Math.max(0,gd[i]),chg=Math.max(0,-bt[i]),exp=Math.max(0,-gd[i]);
        o.pv.push(p);o.bout.push(bo);o.gin.push(gi);o.chg.push(chg);o.exp.push(exp);o.home.push(Math.max(0,p+bo+gi-chg-exp));
      }
      return o;
    })();
    const addv=(a,b)=>a.map((v,i)=>v===null||b[i]===null?null:v+b[i]),negv=a=>a.map(v=>v===null?null:-v);
    // Achsenbruch für hohe Spitzen: Bruchstelle nach PV-Leistung und Speicher-Laden (mind. 5 kW, oder cap_kw); nur bei
    // deutlicher Überschreitung (>1,5x) wird der Bereich darüber gestaucht. Speicher-Entladen zählt bewusst nicht: hohe
    // Entladung speist selbst eine Lastspitze (z. B. Wallbox) und würde die Bruchstelle sonst so anheben, dass er nie greift.
    const arrMax=a=>a.reduce((m,v)=>v!==null&&v>m?v:m,0);
    const cfgCap=Number(this.config.cap_kw)*1000,capW=cfgCap>0?cfgCap:Math.max(5000,Math.ceil(1.25*Math.max(rPV?arrMax(rPV.vals):0,rB?arrMax(rB.vals.map(v=>v===null?null:-v)):0)/100)*100);
    const breakAt=a=>arrMax(a)>capW*(cfgCap>0?1:1.5)?capW:undefined;
    // Abstände so, dass die Box-Rahmen (siehe frames) oben/unten genug Luft zu den Achsenzahlen lassen
    const P=[];let yc=8;
    const addP=(h,ax)=>{const pos=ax.pos||(v=>(ax.hi-Math.max(ax.lo,Math.min(v,ax.hi)))/(ax.hi-ax.lo)),p={y0:yc,h,ax,y:v=>p.y0+pos(v)*h};yc+=h+20;P.push(p);return p;};
    const h3=RCT_CHART_H.soc[wide?'wide':'narrow'],hb=RCT_CHART_H.balance[wide?'wide':'narrow'];
    let p3=null;
    const stackTop=addv(addv(bal.pv,bal.bout),bal.gin),stackBot=negv(addv(bal.chg,bal.exp));
    const pb=addP(hb,rctAxis([...stackTop,...stackBot].filter(v=>v!==null),true,breakAt(stackTop)));
    if(rS)p3=addP(h3,{lo:0,hi:100,ticks:[0,50,100]});
    // Linker Rand nur so breit wie die längste Achsenzahl (Zahl endet 6px vor der Achse, links 4/8px Luft)
    {const c=RctHistory._twc||(RctHistory._twc=document.createElement('canvas').getContext('2d'));c.font='11px Arial,sans-serif';
      const lab=(p,v)=>p===p3?String(v):(v/1000).toLocaleString('de-DE',{maximumFractionDigits:1}).replace('-','−');
      L=Math.ceil(Math.max(0,...P.flatMap(p=>p.ax.ticks.map(v=>c.measureText(lab(p,v)).width))))+(wide?14:10);pw=W-L-R;this._geo={L,pw,span};}
    const lastP=P[P.length-1]||{y0:6,h:100};
    const bottom=lastP.y0+lastP.h,H=bottom+26;
    const X=i=>Math.min(W-R,x(i===0?this.start:i===n-1?lim:this.start+(i+.5)*step));
    const runs=a=>{const r=[];let s=-1;for(let i=0;i<=n;i++){const ok=i<n&&a[i]!==null;if(ok&&s<0)s=i;else if(!ok&&s>=0){r.push([s,i-1]);s=-1;}}return r;};
    const f1=v=>v.toFixed(1);
    const line=(a,p)=>runs(a).map(([s,e])=>{let d='';for(let i=s;i<=e;i++)d+=(i===s?'M':'L')+f1(X(i))+','+f1(p.y(a[i]));return d;}).join('');
    const band=(lo,up,p)=>runs(up).map(([s,e])=>{let d='';for(let i=s;i<=e;i++)d+=(i===s?'M':'L')+f1(X(i))+','+f1(p.y(up[i]));for(let i=e;i>=s;i--)d+='L'+f1(X(i))+','+f1(p.y(lo?lo[i]:0));return d+'Z';}).join('');
    const hidden=k=>this.hiddenSeries.has(k),grp=(k,body)=>`<g data-k="${esc(k)}" style="display:${hidden(k)?'none':'inline'}">${body}</g>`;
    const kw=v=>(v/1000).toLocaleString('de-DE',{maximumFractionDigits:1}).replace('-','−');
    const socLast=rS?[...rS.s.points].reverse().find(p=>p[1]!==null):null;
    const socNow=socLast&&!this._stale?` (${socLast[1].toLocaleString('de-DE',{maximumFractionDigits:1})} %)`:'';
    const title=(p,t,color)=>`<text x="${L+4}" y="${p.y0+12}" font-size="11" fill="${color||sec}" paint-order="stroke" stroke="${bg}" stroke-width="3" stroke-linejoin="round">${esc(t)}</text>`;
    // Jedes Teil-Diagramm (z. B. Bilanz | SOC) als eigene Box wie im Balkendiagramm (Bedienleiste/Detail-Panel):
    // 12px Radius, 1px Rahmen in Trennlinienfarbe, dazwischen 5px Seitenhintergrund. Im festen Overlay (volle Breite).
    const pgBg='var(--primary-background-color, #000000)',GAP=5,RR=12;
    const boxes=P.map((p,i)=>({t:i===0?0:(P[i-1].y0+P[i-1].h+p.y0)/2+GAP/2,b:i===P.length-1?H:(p.y0+p.h+P[i+1].y0)/2-GAP/2}));
    // Breite immer 100 % der echten Box (nicht fest berechnet), damit beim Scrollen/Zoomen nichts rechts herausragt.
    // Rahmen: 2px-Strich, auf die Box zugeschnitten -> 1px innen sichtbar.
    const bxR=o=>`y="${o.t}" width="100%" height="${o.b-o.t}" rx="${RR}"`;
    const frames=`<svg xmlns="http://www.w3.org/2000/svg" width="100%" height="${H}" style="display:block;position:absolute;left:0;top:0">`+
      `<defs><mask id="bxm" maskUnits="userSpaceOnUse" x="0" y="0" width="100%" height="100%"><rect width="100%" height="100%" fill="#fff"/>${boxes.map(o=>`<rect ${bxR(o)} fill="#000"/>`).join('')}`+
      `</mask>${boxes.map((o,i)=>`<clipPath id="bxc${i}"><rect ${bxR(o)}/></clipPath>`).join('')}`+
      `</defs><rect width="100%" height="100%" fill="${pgBg}" mask="url(#bxm)"/>${boxes.map((o,i)=>`<rect ${bxR(o)} fill="none" stroke="var(--divider-color)" stroke-width="2" clip-path="url(#bxc${i})"/>`).join('')}`+
      `</svg>`;
    let ov='';
    let svg=`<svg class="plot" xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" style="max-width:none;width:${W}px" role="img" aria-label="Leistungen und Speicherladestand des ausgewählten Tages"><g font-size="11" font-family="Arial,sans-serif">`;
    // Nacht = Zeit ohne PV-Erzeugung
    if(rPV){
      const on=rPV.vals.map((v,i)=>v!==null&&v>=10?i:-1).filter(i=>i>=0);
      if(on.length){const x0=X(on[0]),x1=X(on[on.length-1]);
        svg+=`<rect x="${L}" y="${P[0].y0}" width="${Math.max(0,x0-L)}" height="${bottom-P[0].y0}" fill="${fg}" opacity=".05"/><rect x="${x1}" y="${P[0].y0}" width="${Math.max(0,W-R-x1)}" height="${bottom-P[0].y0}" fill="${fg}" opacity=".05"/>`;}
    }
    // Zeitachse: runde Stunden, Abstand nach verfügbarer Breite
    const pxH=pw/(span/3600000),tickMs=[60e3,120e3,300e3,600e3,900e3,1800e3,3600e3,7200e3,10800e3,21600e3,43200e3].find(m=>m/3600000*pxH>=54)||43200e3,tickX=[];
    for(let t=this.start;t<=dEnd+1;t+=tickMs)tickX.push(t);
    for(const p of P){
      svg+=tickX.map(t=>`<line x1="${x(t)}" x2="${x(t)}" y1="${p.y0}" y2="${p.y0+p.h}" stroke="${fg}" opacity=".07"/>`).join('');
      svg+=p.ax.ticks.map(v=>{const yy=p.y(v);return `<line x1="${L}" x2="${W-R}" y1="${yy}" y2="${yy}" stroke="${fg}" opacity="${v===0?.4:.12}"/>`;}).join('');
      if(p.ax.brk)svg+=rctAxisBreak(p.ax,p.y,L,W-R,fg);
      ov+=p.ax.ticks.map(v=>{const yy=p.y(v);return `<text x="${L-6}" y="${yy+4}" text-anchor="end" fill="${p===p3?RCT_COLORS.batteryOut:sec}">${p===p3?v:kw(v)}</text>`;}).join('');
    }
    svg+=tickX.map(t=>{const xx=x(t),a=xx<L+14?'start':xx>W-16?'end':'middle';return `<text x="${xx}" y="${bottom+16}" text-anchor="${a}" fill="${sec}">${new Date(t).toLocaleTimeString('de-DE',{hour:'2-digit',minute:'2-digit'})}</text>`;}).join('');
    {
      ov+=title(pb,'Bilanz · kW');
      const s1=bal.pv,s2=addv(s1,bal.bout),s3=stackTop,n1=negv(bal.chg);
      // PV: String A als Teilmenge unten, Rest (String B) darüber
      const sA=rA?s1.map((p,i)=>p===null?null:Math.min(p,Math.max(0,rA.vals[i]??0))):null;
      svg+=grp('bil:pv',sA?`<path d="${band(null,sA,pb)}" fill="${C.a}"/><path d="${band(sA,s1,pb)}" fill="${C.pv}"/>`:`<path d="${band(null,s1,pb)}" fill="${C.pv}"/>`)+
        grp('bil:bout',`<path d="${band(s1,s2,pb)}" fill="${C.bp}"/>`)+
        grp('bil:gin',`<path d="${band(s2,s3,pb)}" fill="${C.gp}"/>`)+
        grp('bil:chg',`<path d="${band(n1,zeros,pb)}" fill="${C.bn}"/>`)+
        grp('bil:exp',`<path d="${band(stackBot,n1,pb)}" fill="${C.gn}"/>`)+
        grp('bil:home',`<path d="${line(bal.home,pb)}" fill="none" stroke="${fg}" stroke-width="1.5" stroke-linejoin="round"/>`);
    }
    if(p3){
      ov+=title(p3,'Speicher · Ladestand in %'+socNow,RCT_COLORS.batteryOut);
      svg+=grp(rS.s.entity,`<path d="${band(null,rS.vals,p3)}" fill="${C.bp}" fill-opacity=".45"/><path d="${line(rS.vals,p3)}" fill="none" stroke="${C.bp}" stroke-width="1.5" stroke-linejoin="round"/>`);
      const sm=Number(this.config.soc_min);
      if(Number.isFinite(sm)&&sm>0)svg+=`<line x1="${L}" x2="${W-R}" y1="${p3.y(sm)}" y2="${p3.y(sm)}" stroke="${C.bn}" stroke-dasharray="3 3" opacity=".8"/>`;
    }
    svg+=`<line class="cursor" x1="0" x2="0" y1="${P[0]?P[0].y0:0}" y2="${bottom}" stroke="var(--primary-color, #03a9f4)" stroke-width="2" visibility="hidden"/></g></svg>`;
    const backName=this.from==='month'?new Date(this.start).toLocaleDateString('de-DE',{month:'long',year:'numeric'}):'Woche';
    const back=this.from?`<button class="up" aria-label="Zurück zur Statistik: ${esc(backName)}">‹ ${esc(backName)}</button>`:'';
    this.shadowRoot.innerHTML=`<style>
      :host{display:block;min-width:0;max-width:100%}
      .wrap{overflow-x:hidden;overflow-y:hidden;box-sizing:border-box;width:100%;min-width:0;scrollbar-gutter:auto;max-width:100%;background:var(--card-background-color);border-radius:12px}
      button{font:inherit;font-size:13px;color:var(--primary-text-color);background:transparent;border:1px solid var(--divider-color);border-radius:8px;padding:8px 12px;cursor:pointer;transition:background-color .12s,transform .12s}
      button:active{transform:scale(.95);background:var(--primary-color);color:var(--text-primary-color,#fff)}
      button:focus-visible{outline:2px solid var(--primary-color);outline-offset:2px}
      button.selected{background:var(--primary-color);color:var(--text-primary-color,#fff)}
      button:disabled{opacity:.4;cursor:default}
      .controls{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:4px 10px;padding:5px;background:var(--card-background-color);border:1px solid var(--divider-color);border-radius:12px;margin:5px 0;color:var(--primary-text-color)}
      .navigation{display:flex;gap:4px;align-items:center;min-width:0}
      .label{flex:1;text-align:center;min-width:110px;font-size:13px;font-weight:400;cursor:pointer;border-radius:6px}
      .label:hover{text-decoration:underline}
      .label:focus-visible{outline:2px solid var(--primary-color);outline-offset:2px}
      .controls button{font:inherit;font-size:12px;padding:2px 7px;border-radius:9px;min-height:24px}
      .controls .label{font-size:12px}
      .err{margin:5px 4px;font-size:13px;color:var(--error-color)}
      ${RCT_TILE_CSS}
      ${RCT_UP_CSS}
      svg{display:block;touch-action:auto;-webkit-user-select:none;user-select:none;-webkit-touch-callout:none}
      svg.plot{touch-action:pan-x pan-y}
    </style>`+
      `<div class="controls"${this.from?' style="justify-content:flex-start"':""}>${back}<div class="navigation"><button class="prevday" aria-label="Vorheriger Tag">◀</button><span class="label" role="button" tabindex="0" title="Datum auswählen">${new Date(this.start).toLocaleDateString("de-DE")}</span><button class="nextday" aria-label="Nächster Tag">▶</button><button class="today">Heute</button></div></div>`+
      (this._loadError?`<div class="err" role="alert">${esc(this._loadError)}</div>`:'')+
      `<div class="wbox" style="position:relative">`+
      `<div class="yaxis" style="position:absolute;left:0;top:0;z-index:2;width:${cw}px;height:${H}px;overflow:visible;pointer-events:none"><svg xmlns="http://www.w3.org/2000/svg" width="${cw}" height="${H}" style="display:block;position:absolute;left:0;top:0;max-width:none"><rect x="0" y="0" width="${L}" height="${H}" fill="${bg}"/><g font-size="11" font-family="Arial,sans-serif">${ov}</g></svg></div>`+
      `<div class="frames" style="position:absolute;left:0;right:0;top:0;z-index:3;height:${H}px;pointer-events:none"><div style="position:absolute;right:0;top:0;bottom:0;width:6px;background:${bg}"></div>${frames}</div>`+
      `<div class="wrap">${svg}</div></div>`+
      `<div class="legend tileset" aria-live="polite"></div>`+
      (this.config.day_tiles?`<div class="daytotal tileset">${this._totalsHTML()}</div>`:'');
    const wrapEl=this.shadowRoot.querySelector('.wrap'),backEl=this.shadowRoot.querySelector('.up');
    if(backEl)backEl.onclick=()=>this.dispatchEvent(new CustomEvent('rct-back',{detail:{period:this.from,date:new Date(this.start)}}));
    rctSyncScroll(wrapEl);
    if(!fit&&this._anchor)wrapEl.scrollLeft=Math.max(0,x(this.start+this._anchor.off)-this._anchor.px);
    else if(!fit&&this._centerOff!==undefined&&this._centerOff!==null)wrapEl.scrollLeft=Math.max(0,x(this.start+this._centerOff)-wrapEl.clientWidth/2);
    this._centerOff=undefined;this._anchor=undefined;
    const saveView=()=>{if(!fit&&wrapEl.clientWidth>0)this._viewOff=span*((wrapEl.scrollLeft+wrapEl.clientWidth/2-L)/pw);};
    if(fit)this._viewOff=undefined;else saveView();
    wrapEl.addEventListener('scroll',saveView,{passive:true});
    // Mausrad: zoomt um die Zeit unter dem Mauszeiger (am Rand der Zoomstufen scrollt die Seite normal weiter; Umschalt+Rad = seitlich schieben)
    // Bedienung merken: Das Live-Neuzeichnen wartet, bis UI_QUIET_MS Ruhe ist (siehe _interacting)
    const ui=()=>{this._lastUI=Date.now();};
    wrapEl.addEventListener('scroll',ui,{passive:true});
    wrapEl.addEventListener('wheel',ui,{passive:true});
    wrapEl.addEventListener('wheel',e=>{
      if(!e.deltaY||e.shiftKey)return;
      if(fit&&e.deltaY>0&&!this._wheel)return;
      const base=this._wheel?this._wheel.next:(this.zoom||1),next=Math.max(1,Math.min(MAXZ,base*Math.exp(-Math.max(-120,Math.min(120,e.deltaY))*.002)));
      if(Math.abs(next-base)<1e-3)return;
      e.preventDefault();
      const sv=wrapEl.querySelector('svg.plot').getBoundingClientRect(),xx=(e.clientX-sv.left)*W/sv.width;
      this._wheel={next,t:this.start+(xx-L)/pw*span,mx:e.clientX-wrapEl.getBoundingClientRect().left};
      if(this._wheelRaf)return;
      this._wheelRaf=requestAnimationFrame(()=>{
        const w=this._wheel;this._wheelRaf=null;this._wheel=null;if(!w)return;
        this.autoZoom=false;this.zoom=w.next;this._anchor={off:w.t-this.start,px:w.mx};this.draw();
      });
    },{passive:false});
    const fitView=()=>{if(fit)return;this._centerOff=null;this.autoZoom=true;this.zoom=1;this.domainEnd=this._fitEnd();this.draw();};
    const dayStr=rctDayKey(this.start),maxStr=rctDayKey(new Date());
    const dayLabel=this.shadowRoot.querySelector('.label');
    const pickDay=()=>{
      if(dayLabel.querySelector('input'))return;
      const input=document.createElement('input');input.type='date';input.value=dayStr;input.max=maxStr;input.setAttribute('aria-label','Datum auswählen');
      input.style.cssText='font:inherit;color:var(--primary-text-color);background:transparent;border:1px solid var(--divider-color);border-radius:9px;padding:4px 9px;max-width:100%;box-sizing:border-box';
      let done=false,timer=null;
      // Kurz warten, damit manuelles Tippen nicht nach der ersten Ziffer abgeschlossen wird.
      const commit=()=>{if(done)return;done=true;clearTimeout(timer);if(input.value && input.value<=maxStr && input.value!==dayStr){this.day=rctDateForKey(input.value);this._selTime=null;this._load();}else this.draw();};
      input.onchange=()=>{clearTimeout(timer);timer=setTimeout(commit,700);};input.onblur=commit;
      input.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();commit();}else if(e.key==='Escape'){done=true;clearTimeout(timer);this.draw();}e.stopPropagation();};
      dayLabel.textContent='';dayLabel.append(input);input.focus();try{input.showPicker?.();}catch(e){}
    };
    dayLabel.onclick=pickDay;dayLabel.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();pickDay();}};
    this.shadowRoot.querySelector('.prevday').onclick=()=>{this.day.setDate(this.day.getDate()-1);this._selTime=null;this._load();};
    this.shadowRoot.querySelector('.nextday').disabled=dayStr>=maxStr;this.shadowRoot.querySelector('.today').classList.toggle('selected',dayStr===maxStr);
    this.shadowRoot.querySelector('.nextday').onclick=()=>{if(rctDayKey(this.day)<maxStr){this.day.setDate(this.day.getDate()+1);this._selTime=null;this._load();}};
    this.shadowRoot.querySelector('.today').onclick=()=>{this.day=new Date();this._selTime=null;this._load();};
    const plot=this.shadowRoot.querySelector('svg.plot'),cursor=this.shadowRoot.querySelector('.cursor'),legend=this.shadowRoot.querySelector('.legend');
    const isToday=dayStr===maxStr,stale=isToday?this._stale:null,liveT=Math.min(this.end,this.cutoff||this.end),selMax=Math.min(dEnd,liveT);
    const hhmm=t=>new Date(t).toLocaleTimeString('de-DE',{hour:'2-digit',minute:'2-digit'});
    const fk=rctPower;
    // Kachelfarbe nach Flussrichtung (v > 0: Quelle, v < 0: Senke); grau ohne Wert oder gerundet 0 W. Keine höhere
    // Schwelle: Das Diagramm zeichnet auch wenige Watt, die Legende muss dazu passen.
    const idleW=v=>v===null||v===undefined||Math.round(Math.abs(v))<1;
    const flow=(v,source,sink)=>idleW(v)?'var(--secondary-text-color)':v>0?source:sink;
    // Ohne A/B-Werte ein Platzhalter, damit die Kachelhöhe gleich bleibt
    const strings=(a,b)=>a===null||b===null?" ":`A ${a} · B ${b}`;
    // Werte: ohne Auswahl der aktuelle Rohwert, mit Auswahl der dargestellte Intervallmittelwert.
    const sample=time=>{
      const idx=time===null?0:Math.min(n-1,Math.max(0,Math.floor((time-this.start)/step))),o={};
      for(const r of rs)o[r.kind==='other'?r.s.entity:r.kind]=time===null?RctHistory.valueAt(r.s,liveT,liveT):r.vals[idx];
      return o;
    };
    const legendItems=time=>{
      const o=sample(time),show=time!==null||(isToday&&!stale),out=[];
      const val=(v,f)=>show&&v!==null&&v!==undefined?f(v):null;
      {
        const pv=rPV?o.pv:0,bt=rB?o.battery:0,gd=rG?o.grid:0,ok=[pv,bt,gd].every(v=>v!==null&&v!==undefined);
        const vP=ok?Math.max(0,pv):null,vB=ok?Math.max(0,bt):null,vG=ok?Math.max(0,gd):null,chg=ok?Math.max(0,-bt):null,exp=ok?Math.max(0,-gd):null;
        const top=ok?vP+vB+vG:0,home=ok?Math.max(0,top-chg-exp):null;
        if(rA){
          const av=vP===null||o.a===null||o.a===undefined?null:Math.max(0,Math.min(o.a,vP)),bv=av===null?null:Math.max(0,vP-av);
          out.push({name:'PV',color:C.pv,t:val(vP,fk),strings:strings(val(av,fk),val(bv,fk))});
        }else out.push({name:'PV',color:C.pv,t:val(vP,fk),strings:strings(null,null)});
        // Speicher und Netz: Betrag ohne Vorzeichen, die Flussrichtung steht hinter dem Namen.
        const net=(name,src,snk,srcColor,snkColor,srcName,snkName)=>{
          const v=ok&&show?src-snk:null,idle=idleW(v);
          return {name,color:flow(v,srcColor,snkColor),state:idle?'':v>0?srcName:snkName,t:v===null?null:idle?'0 W':fk(Math.abs(v))};
        };
        // Reihenfolge wie in der Statistik: PV, Verbrauch, Netz, Speicher.
        out.push({name:'Verbrauch',color:RCT_COLORS.home,t:val(home,fk)},
          net('Netz',vG,exp,C.gp,C.gn,'Bezug','Einspeisung'),
          net('Speicher',vB,chg,C.bp,C.bn,'Entladen','Laden'));
        if(rS)out.push({name:'Ladestand',color:C.bp,t:val(o.soc,v=>v.toLocaleString('de-DE',{maximumFractionDigits:1})+' %')});
        return out;
      }
    };
    const liveTitle=!stale?`Jetzt · ${hhmm(liveT)} Uhr`:stale.since===null?'Heute noch keine Daten':`Keine aktuellen Daten seit ${hhmm(stale.since)} Uhr`;
    const legendHTML=time=>{
      const avg=`Ø ${step<60000?step/1000+' s':(step/60000).toLocaleString('de-DE',{maximumFractionDigits:1})+' min'}`;
      const title=time===null?liveTitle:`${new Date(this.start).toLocaleDateString('de-DE',{weekday:'long',day:'2-digit',month:'2-digit',year:'numeric'})}, ${hhmm(time)} Uhr`;
      return rctTiles('selected',title,time!==null?avg:stale?'':'Diagramm antippen',
        legendItems(time).map(it=>({...it,value:it.t})),'flow');
    };
    const applySel=()=>{
      // Ohne eigene Auswahl gilt der neueste Zeitpunkt: heute der Livewert („Jetzt“, time=null), sonst das Ende der
      // Messung. _selTime bleibt dabei leer, damit „Jetzt“ mit jeder Aktualisierung mitläuft.
      const own=this._selTime!=null&&this._selTime>=this.start&&this._selTime<=dEnd;
      const t=own?this._selTime:isToday?null:selMax-1,xx=x(t??selMax);
      // Bei einem Ausfall ist kein Zeitpunkt ausgewählt, daher auch keine Marke
      cursor.setAttribute('x1',xx);cursor.setAttribute('x2',xx);cursor.setAttribute('visibility',t===null&&stale?'hidden':'visible');legend.innerHTML=legendHTML(t);
    };
    const setTime=t=>{this._selTime=Math.max(this.start,Math.min(selMax,t));applySel();};
    const at=e=>{const rect=plot.getBoundingClientRect(),xx=Math.max(L,Math.min(W-R,(e.clientX-rect.left)*W/rect.width));setTime(this.start+(xx-L)/pw*span);};
    // Gesten auf dem Diagramm (Touch):
    //   Wischen            -> gehört dem Browser (Seite scrollen, gezoomtes Diagramm schieben)
    //   Tippen             -> Cursor setzen
    //   gedrückt halten    -> Cursor-Modus: danach führt der Finger den Cursor, ohne zu scrollen
    // Maus/Stift: Cursor folgt dem Zeiger.
    const HOLD_MS=300,SLOP=8;
    let hold=null,scrubbing=false,sx=0,sy=0,lastTouch=0;
    const stop=()=>{clearTimeout(hold);hold=null;if(scrubbing){scrubbing=false;cursor.setAttribute('stroke-width','2');this._noClickUntil=Date.now()+500;}};
    plot.addEventListener('touchstart',e=>{
      lastTouch=Date.now();this._touching=true;ui();
      if(e.touches.length!==1){stop();return;}
      const t=e.touches[0];sx=t.clientX;sy=t.clientY;clearTimeout(hold);
      hold=setTimeout(()=>{hold=null;scrubbing=true;cursor.setAttribute('stroke-width','3');try{navigator.vibrate?.(12);}catch(err){}at({clientX:sx});},HOLD_MS);
    },{passive:true});
    plot.addEventListener('touchmove',e=>{
      const t=e.touches[0];if(!t)return;
      if(scrubbing){if(e.cancelable)e.preventDefault();at(t);return;}
      if(hold&&Math.hypot(t.clientX-sx,t.clientY-sy)>SLOP){clearTimeout(hold);hold=null;}
    },{passive:false});
    const touchEnd=e=>{stop();ui();if(!e.touches.length)this._touching=false;};
    plot.addEventListener('touchend',touchEnd);plot.addEventListener('touchcancel',touchEnd);
    rctPinch(plot,{
      base:()=>({z:zoom,min:1,max:MAXZ}),
      start:x=>{const sv=plot.getBoundingClientRect();return {ox:x-sv.left,x0:x,t:this.start+((x-sv.left)*W/sv.width-L)/pw*span};},
      preview:(k,x,c)=>{plot.style.transformOrigin=c.ox+'px 0';plot.style.transform=`translateX(${x-c.x0}px) scaleX(${k})`;},
      commit:(next,x,c,z0)=>{
        plot.style.transform='';if(Math.abs(next-z0)<z0*.01)return;
        this._noClickUntil=Date.now()+600;this.autoZoom=false;this.zoom=next;
        this._anchor={off:c.t-this.start,px:x-wrapEl.getBoundingClientRect().left};this.draw();
      }
    });
    rctDoubleTap(plot,fitView);
    plot.addEventListener('contextmenu',e=>{if(Date.now()-lastTouch<1500)e.preventDefault();});
    plot.addEventListener('click',e=>{if(Date.now()<(this._noClickUntil||0))return;at(e);});
    plot.addEventListener('pointermove',e=>{if(e.pointerType!=='touch'){ui();at(e);}});
    plot.addEventListener('pointerdown',ui);
    applySel();
  }
}
if(!customElements.get('rct-history'))customElements.define('rct-history',RctHistory);
