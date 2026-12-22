/*
 * rct-i18n.js · Language of the dashboard: English (default) or German, chosen by the browser language.
 *  - ?lang=de or ?lang=en in the address overrides the browser language (tests, screenshots).
 *  - t('English text', {name: value}) returns the German text from DE for German browsers, otherwise the English one;
 *    {name} placeholders are filled in both languages. Keys are always plain string literals (tests/web_test.py checks
 *    that every key used in app/web/*.js has a German entry).
 *  - LOCALE formats numbers and dates (German: 1.234,5 and 24.12.2026; English: the English browser locale or en-GB).
 *  - tServer() translates the error messages of the server (rct_web.py, always English), also with numbers in them.
 *  - translatePage() translates the static texts of index.html (texts, title, aria-label, placeholder).
 * Another language: add a dictionary like DE and choose it in LANG.
 */
const param=new URLSearchParams(location.search).get('lang');
const browser=(navigator.languages&&navigator.languages[0])||navigator.language||'en';
export const LANG=(param||browser).toLowerCase().startsWith('de')?'de':'en';
export const LOCALE=LANG==='de'?'de-DE':/^en\b/i.test(browser)?browser:'en-GB';

const DE={
  // index.html (static texts, translated by translatePage)
  'Energy flow':'Energiefluss','Balance':'Bilanz','Statistics':'Statistik','System':'Technik','Settings':'Einstellungen',
  'Add account':'Konto hinzufügen','Download data':'Daten herunterladen','Change password':'Passwort ändern',
  'Log out':'Abmelden','Log out all':'Alle abmelden','Log in':'Anmelden',
  'Serial number of the inverter (RCT Power app → device, or type plate) and the password you received from the operator of the logger.':
    'Seriennummer des Wechselrichters (RCT Power App → Gerät, oder Typenschild) und das Passwort, das du vom Betreiber des Loggers bekommen hast.',
  'Serial number':'Seriennummer','Password':'Passwort',
  'At least 6 characters. Afterwards all other logins for this inverter are logged out.':
    'Mindestens 6 Zeichen. Danach sind alle anderen Anmeldungen für diesen Wechselrichter abgemeldet.',
  'Current password':'Bisheriges Passwort','New password':'Neues Passwort','Repeat new password':'Neues Passwort wiederholen',
  'Cancel':'Abbrechen','Save':'Speichern','Add':'Hinzufügen',
  'Serial number and password of another inverter. Afterwards you can switch in the settings.':
    'Seriennummer und Passwort eines weiteren Wechselrichters. Danach lässt sich in den Einstellungen wechseln.',

  // shared names of the series and views
  'Consumption':'Verbrauch','Grid import':'Netzbezug','Feed-in':'Einspeisung','Self-supply':'Eigenversorgung',
  'Grid':'Netz','Battery':'Speicher','Import':'Bezug','Charging':'Laden','Discharging':'Entladen',
  'State of charge':'Ladestand','Inverter':'Wechselrichter','Today':'Heute','Choose date':'Datum auswählen',
  'Week':'Woche','Month':'Monat','Year':'Jahr','All years':'Alle Jahre','Previous year':'Vorjahr','Next year':'Jahr vor',
  'Total {d}':'Gesamt {d}','{a}/{b} days':'{a}/{b} Tage',

  // rct-app.js: login, settings, live status
  'No connection to the logger':'Keine Verbindung zum Logger','Login failed (HTTP {s})':'Anmeldung fehlgeschlagen (HTTP {s})',
  'The new passwords do not match.':'Die neuen Passwörter stimmen nicht überein.',
  'The new password needs at least 6 characters.':'Das neue Passwort braucht mindestens 6 Zeichen.',
  'Password changed.':'Passwort geändert.','Change failed (HTTP {s})':'Ändern fehlgeschlagen (HTTP {s})',
  'No connection, try again':'Keine Verbindung, erneut versuchen','No connection, log out again':'Keine Verbindung, erneut abmelden',
  'Creating …':'Wird erstellt …','PV-Energy':'PV-Energie','Failed, try again':'Fehlgeschlagen, erneut versuchen',
  'no values yet':'noch keine Werte','values outdated':'Werte veraltet','Last values: ':'Letzte Werte: ',

  // rct-app.js: system view
  'Core temperature':'Kern\u00adtemperatur','Heat sink':'Kühlkörper','Battery power stage':'Speicher-Leistungs\u00adteil',
  'Charge cycles':'Ladezyklen','State of health (SoH)':'Zustand (SoH)','Total charged':'Geladen gesamt',
  'Total discharged':'Entladen gesamt','Photovoltaics':'Photovoltaik','Consumption per phase':'Verbrauch je Phase',
  'Fault status':'Fehlerstatus','No fault':'Kein Fehler','1 fault':'1 Fehler','{n} faults':'{n} Fehler','Field {n}':'Feld {n}',
  'System: inverter fault':'Technik: Fehler am Wechselrichter','Efficiency':'Wirkungs\u00adgrad',
  'Next calibration':'Nächste Kalibrierung','today':'heute','tomorrow':'morgen','in {n} days':'in {n} Tagen',
  '{n} days ago':'vor {n} Tagen','Calibration every {n} days':'Kalibrierung alle {n} Tage',
  '{n} cycles':'{n} Zyklen','since {d}':'seit {d}','Battery ageing':'Batterie\u00adalterung',
  'Battery health from {a} to {b}: {x} to {y}':'Zustand der Batterie von {a} bis {b}: {x} auf {y}',

  // rct-shared.js: battery usage
  'Ø 0 % per day: idle, always full or empty':'Ø 0 % je Tag: stand still, immer voll oder leer',
  'Ø under 20 % charged and discharged per day':'Ø unter 20 % je Tag geladen und entladen',
  'Ø 20–39 % charged and discharged per day':'Ø 20–39 % je Tag geladen und entladen',
  'Ø 40–59 % charged and discharged per day':'Ø 40–59 % je Tag geladen und entladen',
  'Ø 60–79 % charged and discharged per day':'Ø 60–79 % je Tag geladen und entladen',
  'Ø 80–100 % per day: almost daily completely empty and full':'Ø 80–100 % je Tag: fast täglich ganz leer und voll',
  'For each day it counts how far the battery was discharged again after charging, also overnight: from the highest state of charge of the day to the lowest before the next charge, measured on the usable range from 7 % (empty) to 97 % (full). Example: 52 % → 7 % in the morning gives 50 %. A field shows the average of the days of that week. 100 % = completely full and then completely empty once every day, 0 % = not charged or not discharged. Calibrations (C) do not count. Below are the days of the week with the kWh the battery delivered (hatched = too few values). The most recent day is provisional until the next charge.':
    'Je Tag zählt, wie weit der Speicher nach dem Laden wieder entladen wurde, auch über Nacht: vom höchsten Ladestand des Tages bis zum tiefsten vor dem nächsten Laden, gemessen am nutzbaren Bereich von 7 % (leer) bis 97 % (voll). Beispiel: 52 % → am Morgen 7 % ergibt 50 %. Ein Feld zeigt den Durchschnitt der Tage dieser Woche. 100 % = jeden Tag einmal ganz voll und danach ganz leer, 0 % = nicht geladen oder nicht entladen. Kalibrierungen (K) zählen nicht. Darunter die Tage der Woche mit den kWh, die der Speicher dabei geliefert hat (schraffiert = zu wenig Werte). Der jüngste Tag ist vorläufig, bis wieder geladen wird.',
  'Estimates how well the battery was used. The greener, the better the whole capacity was used.':
    'Schätzt ab, wie gut der Speicher genutzt wurde. Je grüner, desto besser wurde die gesamte Kapazität genutzt.',
  'no data':'keine Daten','only incomplete days':'nur unvollständige Tage','Ø {p} used per day':'Ø je Tag {p} genutzt',
  ' · {kwh} delivered':' · {kwh} geliefert',' (running)':' (läuft)',
  'January–March':'Januar–März','April–June':'April–Juni','July–September':'Juli–September','October–December':'Oktober–Dezember',
  'Week {n}':'KW {n}','Battery usage':'Speicher\u00adnutzung','How it is calculated:':'So wird gerechnet:',
  'Battery usage per week {y}':'Speichernutzung je Woche {y}','C':'K',

  // rct-flow.js
  'Current power flow':'Aktueller Leistungsfluss','Power flow':'Leistungsfluss',

  // rct-history.js: balance
  'History could not be loaded: ':'Verlauf konnte nicht geladen werden: ',
  '{d} could not be loaded. Please try again.':'{d} konnte nicht geladen werden. Bitte erneut versuchen.',
  'until now':'bis jetzt','Power and battery state of charge of the selected day':'Leistungen und Speicherladestand des ausgewählten Tages',
  'Balance · kW':'Bilanz · kW','Battery · state of charge in %':'Speicher · Ladestand in %',
  'Back to statistics: {name}':'Zurück zur Statistik: {name}','Previous day':'Vorheriger Tag','Next day':'Nächster Tag',
  'Now · {t}':'Jetzt · {t} Uhr','No data yet today':'Heute noch keine Daten','No current data since {t}':'Keine aktuellen Daten seit {t} Uhr',
  '{d}, {t}':'{d}, {t} Uhr','Tap the chart':'Diagramm antippen',

  // rct-energy-compare.js: statistics and autarky
  'All available years':'Alle verfügbaren Jahre','Back to {name}':'Zurück zu {name}','Previous period':'Vorheriger Zeitraum',
  'Next period':'Nächster Zeitraum','Chart, horizontally scrollable':'Diagramm, horizontal scrollbar',
  'Energy comparison in kWh':'Energievergleich in kWh','inverter archive':'WR-Archiv',
  'Monthly value from the inverter archive':'Monatswert aus dem WR-Archiv','Current month until today':'Laufender Monat bis heute',
  ' · only available days':' · nur vorhandene Tage','Yearly value from the inverter archive':'Jahreswert aus dem WR-Archiv',
  'Current yearly counter: consumption minus grid import':'Aktueller Jahreszähler: Verbrauch minus Netzbezug',
  'Current RCT yearly counter':'Aktueller RCT-Jahreszähler','Previous year until {d}':'Vorjahr bis {d}','Year {y}':'Jahr {y}',
  'Open year':'Jahr öffnen','Bars per month':'Balken je Monat','Open month':'Monat öffnen','Bars per day':'Balken je Tag',
  'Open daily chart':'Tagesverlauf öffnen','Balance and battery over the day':'Bilanz und Speicher im Tagesgang',
  'No history stored':'Kein Verlauf gespeichert','Open week':'Woche öffnen','One level up':'Eine Ebene höher',
  'Loading data …':'Daten werden geladen …','Loading energy values …':'Energiewerte werden geladen …',
  'Archive data could not be loaded: ':'Archivdaten konnten nicht geladen werden: ',
  'Energy values could not be loaded: ':'Energiewerte konnten nicht geladen werden: ',
  'Autarky':'Autarkie','Self-consumption rate':'Eigenverbrauchsquote','PV used in the system':'PV im System genutzt','PV yield':'PV-Ertrag',
};

// Error messages of the server (rct_web.py); {n} etc. stand for numbers.
const SERVER_DE={
  'Wrong serial number or password.':'Seriennummer oder Passwort falsch.',
  'Password is correct, but the inverter has not connected yet.':'Passwort stimmt, aber der Wechselrichter hat sich noch nicht verbunden.',
  'At most {n} accounts per browser.':'Höchstens {n} Konten je Browser.',
  'Not logged in for this inverter.':'Für diesen Wechselrichter nicht angemeldet.',
  'Another account has become active in the meantime. Please reload the page.':'Inzwischen ist ein anderes Konto aktiv. Bitte die Seite neu laden.',
  'Current password is wrong.':'Bisheriges Passwort falsch.',
  'The new password must have {a} to {b} characters.':'Das neue Passwort muss {a} bis {b} Zeichen haben.',
  'Too many failed attempts, please try again in {n} min.':'Zu viele Fehlversuche, bitte in {n} min erneut.',
};

const fill=(text,vars)=>vars?text.replace(/\{(\w+)\}/g,(m,k)=>k in vars?vars[k]:m):text;
export function t(text,vars){return fill(LANG==='de'&&Object.hasOwn(DE,text)?DE[text]:text,vars);}

export function tServer(message){
  if(LANG!=='de'||typeof message!=='string')return message;
  for(const [en,de] of Object.entries(SERVER_DE)){
    const names=[],pattern=en.replace(/[.*+?^$()|[\]\\]/g,'\\$&').replace(/\{(\w+)\}/g,(m,k)=>{names.push(k);return '(\\d+)';});
    const m=message.match(new RegExp('^'+pattern+'$'));
    if(m)return fill(de,Object.fromEntries(names.map((k,i)=>[k,m[i+1]])));
  }
  return message;
}

export function translatePage(root=document.body){
  document.documentElement.lang=LANG;
  if(LANG==='en')return;
  const walk=document.createTreeWalker(root,NodeFilter.SHOW_TEXT);
  for(let node=walk.nextNode();node;node=walk.nextNode()){
    const text=node.nodeValue.replace(/\s+/g,' ').trim();
    if(text&&Object.hasOwn(DE,text))node.nodeValue=DE[text];
  }
  for(const el of root.querySelectorAll('[title],[aria-label],[placeholder]'))
    for(const name of ['title','aria-label','placeholder']){
      const value=el.getAttribute(name);
      if(value&&Object.hasOwn(DE,value))el.setAttribute(name,DE[value]);
    }
}
