'use strict';
const token=document.querySelector('meta[name="ui-token"]').content;
const $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
const notice=$('#notice');let timer;
let settingsSnapshot='';
function markSettingsDirty(){const warning=$('#settings-change-warning');if(warning)warning.hidden=false;}
function show(message,type='success'){notice.textContent=message;notice.className=`notice ${type}`;notice.hidden=false;clearTimeout(timer);timer=setTimeout(()=>notice.hidden=true,9000);window.scrollTo({top:0,behavior:'smooth'});}
async function api(path,data){const opts={headers:{'X-UI-Token':token}};if(data!==undefined){opts.method='POST';opts.headers['Content-Type']='application/json';opts.body=JSON.stringify(data);}let res;try{res=await fetch(path,opts);}catch(e){throw new Error('Cannot reach the local UI server. Is the terminal still open?');}let json=await res.json();if(!res.ok)throw new Error(json.error||'Request failed');return json;}
async function action(path,data){try{const result=await api(path,data);show(result.message);await update();return result;}catch(e){show(e.message,'error');return null;}}
$$('.nav').forEach(btn=>btn.addEventListener('click',()=>{$$('.nav').forEach(b=>b.classList.remove('active'));$$('.panel').forEach(p=>p.classList.remove('active'));btn.classList.add('active');$('#'+btn.dataset.panel).classList.add('active');notice.hidden=true;window.scrollTo(0,0);}));
function serviceStatus(id,running){let el=$(id);el.textContent=running?'Running':'Stopped';el.className='badge'+(running?' running':'');}
function text(tag,value,cls){let e=document.createElement(tag);e.textContent=value;if(cls)e.className=cls;return e;}
async function update(){try{const s=await api('/api/state');serviceStatus('#sim-status',s.simulator);serviceStatus('#converter-status',s.converter);const liveUrl=s.live_map_url||'';const frame=$('#live-map-frame'),open=$('#live-map-open');if(liveUrl){if(frame.src!==liveUrl)frame.src=liveUrl;open.href=liveUrl;open.hidden=false;}else{frame.removeAttribute('src');open.hidden=true;}$('#sim-start').disabled=s.simulator;$('#sim-stop').disabled=!s.simulator;$('#converter-start').disabled=s.converter;$('#converter-stop').disabled=!s.converter;const count=Number(s.process_count||0);$('#process-count').textContent=`${count} running`;$('#process-count').className='badge'+(count?' running':'');const list=$('#process-list');list.replaceChildren();$('#terminate-processes').disabled=!count;if(!count){list.textContent='No managed processes running.';list.className='process-list empty';}else{list.className='process-list';for(const p of s.processes){const row=document.createElement('div');row.className='process-row';row.append(text('strong',p.role==='converter'?'Converter':'SCADA tester'),text('span',`PID ${p.pid} · ${p.name}`));const button=text('button','Terminate','secondary');button.type='button';button.onclick=()=>action('/api/processes/terminate',{pid:p.pid});row.append(button);list.append(row);} }$('#logs').textContent=s.logs.length?s.logs.join('\n'):'No activity yet.';
let ack=$('#ack-content'), amrs=$('#amrs');ack.replaceChildren();amrs.replaceChildren();if(!s.simulator){ack.textContent='Start the simulator to see the response.';amrs.textContent='Start the simulator to see values.';amrs.className='amrs empty';return;}amrs.className='amrs';let row=document.createElement('div');row.className='ack-value';row.append(text('b',String(s.ack[0])),text('span','ACK command ID · 40051'));ack.append(row);if(s.command[0]===0 && s.ack[0]===0){ack.append(text('div','No command sent yet.'));}else{if(s.ack[0]!==s.command[0])ack.append(text('div',`Waiting for command ${s.command[0]} ACK; the result below is for command ${s.ack[0]}.`));ack.append(text('div',`Result ${s.ack[1]} · ${s.ack_text}`));}for(const a of s.amrs){let box=document.createElement('div');box.className='amr-card';box.append(text('h3',`AMR ${a.id}`),text('p',`Status ${a.status}: ${a.status_text}`),text('p',`Battery ${a.battery}%`),text('p',`Command ${a.command}`),text('p',`Progress ${a.progress}: ${a.progress_text}`),text('p',`Signal ${a.signal_addr}: ${a.signal}`));amrs.append(box);}}catch(e){serviceStatus('#sim-status',false);serviceStatus('#converter-status',false);$('#logs').textContent='Local UI connection lost. Check the terminal window.';}}
$('#sim-start').onclick=()=>action('/api/sim/start',{});
$('#start-both').onclick=()=>action('/api/start/both',{});
$('#sim-stop').onclick=()=>action('/api/sim/stop',{});
$('#converter-start').onclick=()=>action('/api/converter/start',{});
$('#converter-stop').onclick=()=>action('/api/converter/stop',{});
$('#terminate-processes').onclick=()=>action('/api/processes/terminate',{});
$('#command-form').onsubmit=async e=>{e.preventDefault();let form=new FormData(e.target);let values=Array.from({length:11},(_,i)=>form.get('c'+i));if(!confirm(`Send simulated command ${values[0]}?\nType: ${values[1]}\nPickup L: ${values[2]}\nDestination L: ${values[6]}\nAMR: ${values[10]}\n\nThis can create a DFleet task if the converter is connected.`))return;await action('/api/command',{values});};
$('#signal-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),amr=f.get('amr'),signal=f.get('signal');if(confirm(`Write simulated signal ${signal} to AMR ${amr}? This may allow a connected task to continue.`))await action('/api/signal',{amr,signal});};
const converterKeys=['MODBUS_HOST','MODBUS_PORT','DFLEET_HOST','DFLEET_TOKEN','WEBHOOK_HOST','WEBHOOK_PORT','WEBHOOK_ALLOWED_HOSTS','WEBHOOK_TOKEN','LOCATION_MAP_NAME','LIVE_MAP_URL','AMR_1_UUID','AMR_2_UUID','AMR_3_UUID','AMR_4_UUID'];const testerKeys=['SCADA_TESTER_HOST','SCADA_TESTER_PORT'];
function ensureLocationMapOption(name){
  if(!name)return;
  const select=$('#LOCATION_MAP_SELECT');
  if(!select)return;
  if(![...select.options].some(option=>option.value===name)){
    select.append(new Option(name,name));
  }
}
async function loadSettings(){try{let s=await api('/api/settings'),f=$('#settings-form');if(s.converter.LOCATION_MAP_NAME)ensureLocationMapOption(s.converter.LOCATION_MAP_NAME);for(const [k,v] of Object.entries({...s.converter,...s.tester}))if(f.elements[k])f.elements[k].value=v;for(const [k,v] of Object.entries(s.secret_set))$('#'+k+'_status').textContent=v?'(saved; hidden)':'(not set)';let el=$('#overrides');el.hidden=!s.overrides.length;el.textContent='System environment overrides .env for: '+s.overrides.join(', ');syncLocationMapName();settingsSnapshot=JSON.stringify(settingsData());$('#settings-change-warning').hidden=true;}catch(e){show(e.message,'error');}}
function refreshSettingsDirty(){markSettingsDirty();}
$('#settings-form').addEventListener('input',refreshSettingsDirty);
$('#settings-form').addEventListener('change',refreshSettingsDirty);
$('#settings-form').addEventListener('keyup',refreshSettingsDirty);
$('#settings-form').onsubmit=async e=>{e.preventDefault();await action('/api/settings',settingsData());};
function settingsData(){let f=$('#settings-form'),converter={},tester={};converterKeys.forEach(k=>converter[k]=f.elements[k].value);testerKeys.forEach(k=>tester[k]=f.elements[k].value);return {converter,tester};}
$('#save-restart-converter').onclick=()=>action('/api/settings/restart',settingsData()).then(result=>{if(result){settingsSnapshot=JSON.stringify(settingsData());$('#settings-change-warning').hidden=true;loadSettings();}});
function syncLocationMapName(){
  const select=$('#LOCATION_MAP_SELECT');
  const text=$('#LOCATION_MAP_NAME_TEXT');
  if(select&&text) text.value=select.value;
}
$('#LOCATION_MAP_SELECT').onchange=syncLocationMapName;
$('#fetch-location-maps').onclick=async()=>{
  const button=$('#fetch-location-maps');
  button.disabled=true;
  button.textContent='Fetching…';
  try{
    const data=await api('/api/lookup');
    const select=$('#LOCATION_MAP_SELECT');
    const current=select.value;
    select.replaceChildren();
    const maps=data.maps.filter(map=>map.type==='lookup_int_Station');
    if(!maps.length){
      select.append(new Option('No lookup_int_Station table found',''));
    }else{
      for(const map of maps) select.append(new Option(`${map.name} (${map.rows.length} rows)`,map.name));
    }
    if(current&&!([...select.options].some(option=>option.value===current))){
      select.append(new Option(current,current));
    }
    if([...select.options].some(option=>option.value===current)) select.value=current;
    syncLocationMapName();
    show(`${maps.length} integer station lookup tables loaded.`);
  }catch(e){show(e.message,'error');}
  finally{button.disabled=false;button.textContent='Fetch live lookup tables';}
};
$('#fetch-amr-agvs').onclick=async()=>{
  const button=$('#fetch-amr-agvs');
  button.disabled=true;
  button.textContent='Fetching…';
  try{
    const data=await api('/api/agvs');
    const list=$('#amr-agv-picker-list');
    list.replaceChildren();
    list.className='amr-agv-pickers';
    for(let amr=1;amr<=4;amr++){
      const label=document.createElement('label');
      label.textContent=`AMR ${amr} live AGV`;
      const select=document.createElement('select');
      select.append(new Option(`Select AGV for AMR ${amr}`,''));
      for(const agv of data.agvs){
        select.append(new Option(`${agv.name || 'Unnamed'} · ${agv.status || 'Unknown'} · ${agv.uuid}`,agv.uuid));
      }
      select.value=$('#settings-form').elements[`AMR_${amr}_UUID`].value;
      select.onchange=()=>{$('#settings-form').elements[`AMR_${amr}_UUID`].value=select.value;};
      label.append(select);
      list.append(label);
    }
    show(`${data.agvs.length} DFleet AGVs loaded.`);
  }catch(e){show(e.message,'error');}
  finally{button.disabled=false;button.textContent='Fetch live DFleet AGVs';}
};
function addRow(k='',v=''){let tr=document.createElement('tr'),a=document.createElement('td'),b=document.createElement('td'),c=document.createElement('td');let key=document.createElement('input');key.type='number';key.min='0';key.max='65535';key.value=k;key.setAttribute('aria-label','SCADA location key');let val=document.createElement('input');val.type='text';val.value=v;val.setAttribute('aria-label','DFleet station name');let del=text('button','Remove','remove');del.type='button';del.onclick=()=>tr.remove();a.append(key);b.append(val);c.append(del);tr.append(a,b,c);$('#draft-rows').append(tr);}
function draftRows(){return [...$('#draft-rows').rows].map(r=>({key:r.cells[0].firstChild.value,value:r.cells[1].firstChild.value}));}
$('#add-row').onclick=()=>addRow();
$('#save-draft').onclick=()=>action('/api/draft',{rows:draftRows()});
$('#copy-draft').onclick=async()=>{let rows=draftRows().map(r=>`${r.key}\t${r.value}`).join('\n');try{await navigator.clipboard.writeText(rows);show('Draft rows copied. They are not applied to DFleet.');}catch(e){show('Could not access the clipboard. Open location_draft.csv after saving instead.','error');}};
$('#lookup-refresh').onclick=async()=>{let button=$('#lookup-refresh');button.disabled=true;button.textContent='Fetching…';try{let data=await api('/api/lookup'),container=$('#maps');container.replaceChildren();if(!data.maps.length){container.textContent='No lookup maps returned by DFleet.';return;}for(const map of data.maps){let el=document.createElement('div');el.className='map';el.append(text('strong',map.name),text('p',`${map.type} · ${map.rows.length} rows`));let pre=document.createElement('pre');pre.textContent=map.rows.map(r=>`${r.key}  →  ${r.value}`).join('\n')||'No entries';el.append(pre);if(map.name==='Location Map'&&map.type==='lookup_int_Station'){let b=text('button','Copy map into draft','secondary');b.type='button';b.onclick=()=>{if(confirm('Replace the current unsaved draft with the fetched Location Map? This will not change DFleet.')){$('#draft-rows').replaceChildren();map.rows.forEach(r=>addRow(r.key,r.value));show('Map copied to the local draft. It is not saved or applied.');}};el.append(b);}container.append(el);}show('Active DFleet maps loaded (read-only).');}catch(e){show(e.message,'error');}finally{button.disabled=false;button.textContent='Fetch active maps';}};
(async()=>{await loadSettings();try{let d=await api('/api/draft');d.rows.forEach(r=>addRow(r.key,r.value));}catch(e){show(e.message,'error');}await update();setInterval(update,2500);})();
