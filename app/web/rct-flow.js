/*
 * rct-flow.js · Karte rct-flow: aktueller Leistungsfluss (Kreise für PV, Netz, Speicher, Haus).
 * Ab 1000 W in kW, Speicher-Ladestand mit 1 Nachkommastelle, Speicherfarbe folgt der Flussrichtung,
 * Verbrauch = gemessener Hausverbrauch.
 *
 * Farbkonzept: Farbe zeigt nur, welche Energie gerade fließt (PV orange, Bezug blau, Einspeisung lila,
 * Entladen türkis, Laden rosa), sonst grau. Für alle Kreise gleich: Ring und Symbol in Zustandsfarbe
 * (Haus: Ring nach Herkunft, Symbol in Farbe der größten Quelle), Werte immer in Textfarbe, Beschriftungen grau.
 * Linien in der Farbe ihres Flusses, ruhend grau. Ab ON_W (gerundet, wie angezeigt) wird ein Fluss farbig: Quellkreis,
 * Linie und Zielkreis (Haus: Ring-Anteil) gemeinsam. PV, Netz und Speicher sind zusätzlich farbig, sobald ihr eigener
 * angezeigter Wert ON_W erreicht, auch wenn er sich auf mehrere kleinere Flüsse verteilt. Mit Hysterese (IDLE_W), damit z. B. das Netz bei Nulleinspeisung nicht ständig die Farbe wechselt.
 *
 * Daten: card.values = {pv_a_power, pv_b_power, grid_power, battery_power, load_power, soc} (W bzw. 0..1).
 * Vorzeichen wie vom Wechselrichter: Netz + = Bezug / − = Einspeisung, Speicher + = Entladen / − = Laden.
 */
const {RCT_COLORS,RCT_PANEL,rctEscape,rctPower}=await import(new URL('./rct-shared.js'+new URL(import.meta.url).search,import.meta.url));

const ON_W=10,IDLE_W=5;     // Hysterese: farbig/aktiv ab ON_W, wieder ruhend (grau, keine Punkte) erst unter IDLE_W
// Punkt-Tempo absolut nach Leistung: 0 W = langsamste, ab MAX_FLOW_W schnellste Runde (nicht relativ zum
// Gesamtfluss, sonst rast ein einzelner kleiner Fluss nachts mit Höchsttempo)
const MAX_FLOW_W=8000,DUR_SLOW=6,DUR_FAST=0.75;
// Farben (Speicher: batOut = Entladen, batIn = Laden)
const COLOR={solar:RCT_COLORS.solar,gridIn:RCT_COLORS.imported,gridOut:RCT_COLORS.exported,
  batOut:RCT_COLORS.batteryOut,batIn:RCT_COLORS.batteryIn};

// Kreise (Mitte, Radius) und Verbindungen wie power-flow-card-plus: PV oben, Netz links, Haus rechts, Speicher unten
const R=40,N={solar:{x:200,y:62},grid:{x:58,y:188},home:{x:342,y:188},bat:{x:200,y:314}};
// Bögen nach innen gekrümmt: senkrecht aus PV bzw. Speicher (um GAP seitlich versetzt), abgerundete Ecke
// (Radius BEND), dann waagrecht in Netz bzw. Haus (um GAP über/unter der Mitte, neben der Linie Netz→Haus)
const GAP=12,BEND=40,EDGE=Math.sqrt(R*R-GAP*GAP);   // EDGE: Abstand Mitte→Kreisrand bei Versatz GAP
const bend=(from,to,sx,sy)=>{   // sx: −1 links/+1 rechts, sy: +1 von oben nach unten/−1 von unten nach oben
  const x=from.x+sx*GAP,y=to.y-sy*GAP,r=v=>+v.toFixed(1);
  return `M${r(x)},${r(from.y+sy*EDGE)} L${r(x)},${r(y-sy*BEND)} Q${r(x)},${r(y)} ${r(x+sx*BEND)},${r(y)} L${r(to.x-sx*EDGE)},${r(y)}`;
};
const PATH={
  solarHome:bend(N.solar,N.home,1,1),
  solarGrid:bend(N.solar,N.grid,-1,1),
  solarBat:`M${N.solar.x},${N.solar.y+R} L${N.bat.x},${N.bat.y-R}`,
  gridHome:`M${N.grid.x+R},${N.grid.y} L${N.home.x-R},${N.home.y}`,
  batHome:bend(N.bat,N.home,1,-1),
  batGrid:bend(N.bat,N.grid,-1,-1)
};
// Einfache Symbole (24×24, um den Mittelpunkt gezeichnet)
const ICON={
  solar:'<circle cx="12" cy="12" r="4.5"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M4.9 19.1L7 17M17 7l2.1-2.1"/>',
  grid:'<path d="M8 22L12 3l4 19M9.2 16h5.6M10 12h4M5 7h14M7 7l-2 4M17 7l2 4"/>',
  home:'<path d="M3 11.5L12 4l9 7.5M5.5 9.5V20h13V9.5M10 20v-6h4v6"/>',
  bat:'<rect x="6" y="5" width="12" height="17" rx="2"/><path d="M10 2.5h4"/>'
};
// Strings A/B zurückhaltend rechts dicht am PV-Kreis (freie Fläche über dem Haus), A oben, B unten, ohne Linie:
// Solarpanel (RCT_PANEL, wie in der Technik-Ansicht), Buchstabe darin, rechts daneben klein die Leistung.
// x (linker Rand des Panels) so, dass die schräge linke Kante überall mindestens STR.gap vom Kreis entfernt ist: beide gleich weit weg
// scale: hier größer als in der Technik-Ansicht, damit der Buchstabe Platz hat
const STR={scale:.918,gap:9,ya:N.solar.y-20,yb:N.solar.y+20};
STR.x=y=>{
  const [[tx,ty],[bx,by]]=RCT_PANEL.left.map(p=>p.map(v=>v*STR.scale)),y0=y-RCT_PANEL.h*STR.scale/2-N.solar.y;
  const dist=x=>{   // Abstand Kreismitte → linke Modulkante
    const ax=x+tx-N.solar.x,ay=y0+ty,dx=bx-tx,dy=by-ty,t=Math.max(0,Math.min(1,-(ax*dx+ay*dy)/(dx*dx+dy*dy)));
    return Math.hypot(ax+t*dx,ay+t*dy);
  };
  let x=N.solar.x;while(x<N.solar.x+R-bx||dist(x)<R+STR.gap)x+=.5;
  return x;
};

class RctFlow extends HTMLElement {
  set values(v){this._v=v||{};this._render();}
  connectedCallback(){this._root||=this.attachShadow({mode:'open'});this._render();}
  static fmt(w){return rctPower(w);}
  // Aufteilung der Flüsse wie power-flow-card-plus (ohne Netz→Speicher-Laden, das der RCT-Speicher hier nicht macht):
  // PV deckt zuerst Einspeisung und Laden, der Rest geht ins Haus; Netz und Speicher decken den Rest des Hauses.
  // Speicher↔Netz höchstens so viel, wie die Quelle liefert (Messwerte sind nicht zeitgleich): kein Fluss ohne Quelle.
  static flows(pv,grid,bat){
    const imp=Math.max(0,grid),exp=Math.max(0,-grid),chg=Math.max(0,-bat),dis=Math.max(0,bat);
    const solarGrid=Math.min(exp,pv),batGrid=Math.min(dis,exp-solarGrid);
    const solarBat=Math.min(chg,pv-solarGrid),gridBat=Math.min(imp,chg-solarBat);
    return {solarGrid,solarBat,solarHome:Math.max(0,pv-solarGrid-solarBat),
      gridHome:Math.max(0,imp-gridBat),gridBat,batGrid,batHome:Math.max(0,dis-batGrid),imp,exp,chg,dis};
  }
  _render(){
    if(!this._root)return;
    const v=this._v||{},num=k=>v[k]===null||v[k]===undefined||!Number.isFinite(Number(v[k]))?NaN:Number(v[k]);
    const pvA=num('pv_a_power'),pvB=num('pv_b_power'),pv=Math.max(0,(pvA||0)+(pvB||0)),grid=num('grid_power'),bat=num('battery_power'),load=num('load_power'),soc=num('soc');
    const f=RctFlow.flows(pv,grid||0,bat||0),esc=rctEscape;
    // Aktiv-Zustand je Fluss (und PV-String) mit Hysterese, über die Aktualisierungen hinweg gemerkt
    const on=this._on||={};
    const act=(key,w)=>(on[key]=Number.isFinite(w)&&Math.round(w)>=(on[key]?IDLE_W:ON_W));
    for(const key of ['solarHome','solarGrid','solarBat','gridHome','gridBat','batHome','batGrid','imp','exp','chg','dis'])act(key,f[key]);
    act('pv',pv);
    const IDLE='var(--secondary-text-color)';
    // Linie + bewegter Punkt; je mehr Leistung, desto schneller (DUR_SLOW … DUR_FAST Sekunden je Durchlauf)
    const line=(key,path,watt,color,reverse)=>{
      const active=on[key],dur=(DUR_SLOW-(DUR_SLOW-DUR_FAST)*Math.min(1,watt/MAX_FLOW_W)).toFixed(2);
      if(!active)return `<path d="${path}" fill="none" stroke="${IDLE}" stroke-width="1.5" opacity=".35"/>`;
      return `<path d="${path}" fill="none" stroke="${color}" stroke-width="1.5"/>`+
        `<circle r="3.5" fill="${color}"><animateMotion dur="${dur}s" repeatCount="indefinite" calcMode="linear" ${reverse?'keyPoints="1;0" keyTimes="0;1"':''} path="${path}"/></circle>`;
    };
    const icon=(name,x,y,color)=>`<g transform="translate(${x-12},${y-12})" fill="none" stroke="${color}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">${ICON[name]}</g>`;
    const text=(x,y,t,o={})=>`<text x="${x}" y="${y}" text-anchor="${o.anchor||'middle'}" font-size="${o.size||13}" ${o.bold?'font-weight="600"':''} fill="${o.color||'var(--primary-text-color)'}">${esc(t)}</text>`;
    const circle=(n,color,extra='')=>`<circle cx="${n.x}" cy="${n.y}" r="${R}" fill="var(--card-background-color)" stroke="${color}" stroke-width="2" ${extra}/>`;

    // Haus-Ring nach Herkunft eingefärbt (PV, Speicher, Netz), wie power-flow-card-plus; Symbol in Farbe der größten Quelle
    const C=2*Math.PI*R,homeParts=[['solarHome',COLOR.solar],['batHome',COLOR.batOut],['gridHome',COLOR.gridIn]].filter(p=>on[p[0]]).map(([key,c])=>[f[key],c]);
    const homeSum=homeParts.reduce((s,p)=>s+p[0],0),homeOn=homeParts.length>0;
    const homeColor=homeOn?homeParts.reduce((a,b)=>b[0]>a[0]?b:a)[1]:IDLE;
    let off=0;const homeRing=homeOn?homeParts.map(([w,c])=>{const len=C*w/homeSum,seg=`<circle cx="${N.home.x}" cy="${N.home.y}" r="${R}" fill="none" stroke="${c}" stroke-width="2" stroke-dasharray="${len} ${C-len}" stroke-dashoffset="${-off}" transform="rotate(-90 ${N.home.x} ${N.home.y})"/>`;off+=len;return seg;}).join(''):'';

    // Netz und Speicher gleich dargestellt: genau ein Wert, Pfeil in Flussrichtung (wie die Linien), Farbe nach
    // Richtung. Der Pfeil steht immer, sobald überhaupt Leistung fließt (ab 1 W, auch kleine Werte wie 5 W
    // Bezug); nur die Farbe bleibt unter der Schwelle grau. Netz links vom Haus: Bezug →, Einspeisung ←.
    // Speicher unter dem Haus: Entladen ↑, Laden ↓.
    const state=(active,w,posArrow,posColor,negArrow,negColor)=>{
      if(!Number.isFinite(w))return {arrow:'',color:IDLE,w:NaN};
      const a=Math.abs(w),arrow=Math.round(a)<1?'':(w>0?posArrow:negArrow)+' ';
      return {arrow,color:active?(w>0?posColor:negColor):IDLE,w:a};
    };
    const gs=state(on.imp||on.exp||on.gridHome||on.gridBat||on.solarGrid||on.batGrid,grid,'→',COLOR.gridIn,'←',COLOR.gridOut);      // grid_power: Bezug positiv
    const bs=state(on.chg||on.dis||on.batHome||on.batGrid||on.solarBat||on.gridBat,bat,'↑',COLOR.batOut,'↓',COLOR.batIn);         // battery_power: Entladen positiv
    const pvOn=on.pv||on.solarHome||on.solarGrid||on.solarBat,pvColor=pvOn?COLOR.solar:IDLE;
    // String auf Höhe y; Farbe nur bei Leistung (Schwelle wie überall) und farbigem PV-Kreis
    const string=(key,name,w,y)=>{
      const color=act(key,w)&&pvOn?COLOR.solar:IDLE,x=STR.x(y),k=STR.scale,w2=RCT_PANEL.w*k/2,h2=RCT_PANEL.h*k/2;
      return `<g transform="translate(${x},${y-h2}) scale(${k})" style="color:${color}">${RCT_PANEL.svg}</g>`+
        // Buchstabe mittig im Modul, zurückhaltend in Panelfarbe; Rand in Kartenfarbe trennt ihn von den Zellen
        `<g stroke="var(--card-background-color)" stroke-width="2.5" stroke-linejoin="round" paint-order="stroke">${text(x+w2,y+1.7,name,{size:10,bold:1,color})}</g>`+
        text(x+2*w2+5,y+4,RctFlow.fmt(Math.max(0,w)),{size:12,color:'var(--secondary-text-color)',anchor:'start'});
    };
    const socText=Number.isFinite(soc)?(soc*100).toLocaleString('de-DE',{minimumFractionDigits:1,maximumFractionDigits:1})+' %':'–';
    const svg=
      line('solarHome',PATH.solarHome,f.solarHome,COLOR.solar)+line('solarGrid',PATH.solarGrid,f.solarGrid,COLOR.gridOut)+
      line('solarBat',PATH.solarBat,f.solarBat,COLOR.batIn)+
      line('gridHome',PATH.gridHome,f.gridHome,COLOR.gridIn)+line('batHome',PATH.batHome,f.batHome,COLOR.batOut)+
      // Speicher→Netz läuft vom Speicher zum Netz, Netz→Speicher (falls je) umgekehrt
      (f.gridBat>0?line('gridBat',PATH.batGrid,f.gridBat,COLOR.gridIn,true):line('batGrid',PATH.batGrid,f.batGrid,COLOR.gridOut))+
      // PV
      text(N.solar.x,N.solar.y-R-8,'PV (DC)',{size:12,color:'var(--secondary-text-color)'})+
      string('pvA','A',pvA,STR.ya)+string('pvB','B',pvB,STR.yb)+
      circle(N.solar,pvColor)+icon('solar',N.solar.x,N.solar.y-11,pvColor)+text(N.solar.x,N.solar.y+16,RctFlow.fmt(pv),{bold:1})+
      // Netz: Bezug (→) oder Einspeisung (←)
      circle(N.grid,gs.color)+icon('grid',N.grid.x,N.grid.y-11,gs.color)+
      text(N.grid.x,N.grid.y+16,gs.arrow+RctFlow.fmt(gs.w),{bold:1})+
      text(N.grid.x,N.grid.y+R+16,'Netz',{size:12,color:'var(--secondary-text-color)'})+
      // Verbrauch (gemessen)
      circle(N.home,homeRing?'var(--divider-color)':IDLE)+homeRing+icon('home',N.home.x,N.home.y-11,homeColor)+
      text(N.home.x,N.home.y+16,RctFlow.fmt(load),{bold:1})+
      text(N.home.x,N.home.y+R+16,'Verbrauch',{size:12,color:'var(--secondary-text-color)'})+
      // Speicher: Ladestand, Symbol, Entladen (↑) oder Laden (↓)
      circle(N.bat,bs.color)+text(N.bat.x,N.bat.y-17,socText,{size:12})+icon('bat',N.bat.x,N.bat.y+1,bs.color)+
      text(N.bat.x,N.bat.y+27,bs.arrow+RctFlow.fmt(bs.w),{size:12,bold:1})+
      text(N.bat.x,N.bat.y+R+16,'Speicher',{size:12,color:'var(--secondary-text-color)'});

    // Nur den SVG-Inhalt tauschen und nur bei Änderung: das <svg> bleibt, seine Animationsuhr läuft weiter,
    // die Punkte springen bei den häufigen Aktualisierungen also nicht an den Anfang zurück.
    if(svg===this._svg)return;
    this._svg=svg;
    const el=this._root.querySelector('svg');
    if(el){el.innerHTML=svg;return;}
    this._root.innerHTML=`<style>
      :host{display:block}
      .box{background:var(--card-background-color);border:1px solid var(--divider-color);border-radius:12px;padding:8px 8px 4px;color:var(--primary-text-color)}
      h2{font-size:16px;font-weight:400;margin:6px 8px 2px}
      svg{display:block;width:100%;max-width:440px;height:auto;margin:auto;font-family:inherit}
    </style><div class="box"><h2>Aktueller Leistungsfluss</h2>
      <svg viewBox="0 0 400 380" role="img" aria-label="Leistungsfluss">${svg}</svg></div>`;
  }
}
if(!customElements.get('rct-flow'))customElements.define('rct-flow',RctFlow);
