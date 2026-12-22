#!/usr/bin/env python3
"""Local-only browser UI for the original Cipla SCADA converter.
No writes are made to DFleet lookup maps; the lookup editor is a draft.
"""
import csv, io, json, os, secrets, socket, subprocess, sys, threading, time, webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from dotenv import dotenv_values, set_key
import requests
import psutil

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'scada_tester'))
from modbus_server import ModbusServer
from register_map import build_groups, ACK_RESULTS, AMR_STATUSES, PROGRESS

TOKEN = secrets.token_urlsafe(32)
ENV = ROOT / '.env'
TEST_ENV = ROOT / 'scada_tester' / '.env'
DRAFT = ROOT / 'location_draft.csv'
ENV_DEFAULTS = {
    'MODBUS_HOST':'127.0.0.1',
    'MODBUS_PORT':'8502',
    'DFLEET_HOST':'http://localhost',
    'DFLEET_TOKEN':'',
    'WEBHOOK_HOST':'0.0.0.0',
    'WEBHOOK_PORT':'8080',
    'WEBHOOK_ALLOWED_HOSTS':'127.0.0.1,::1',
    'WEBHOOK_TOKEN':'',
    'LOCATION_MAP_NAME':'Location Map',
    'LIVE_MAP_URL':'http://localhost:8080/embed/live-map?mapId=scada-testing&cx=-1.2000000000000455&cy=-2.400000000000091&scale=35.28409090909091',
    'AMR_1_UUID':'00000000-0000-0000-0001-000000000000',
    'AMR_2_UUID':'00000000-0000-0000-0002-000000000000',
    'AMR_3_UUID':'00000000-0000-0000-0003-000000000000',
    'AMR_4_UUID':'00000000-0000-0000-0004-000000000000',
}
TEST_DEFAULTS = {'SCADA_TESTER_HOST':'127.0.0.1','SCADA_TESTER_PORT':'8502'}
SECRET_FIELDS = {'DFLEET_TOKEN','WEBHOOK_TOKEN'}
server = None
process = None
loglines = deque(maxlen=500)
lock = threading.RLock()
http_server = None
CONVERTER_LOCK = ROOT / '.converter.lock'

def converter_lock_pid():
    try:
        pid=int(CONVERTER_LOCK.read_text(encoding='ascii').strip())
        proc=psutil.Process(pid)
        cmdline=[str(arg).lower().replace('\\','/') for arg in (proc.cmdline() or [])]
        if any(arg.endswith('/scada.py') or arg=='scada.py' or arg.endswith('.pex') for arg in cmdline):
            return pid
    except (OSError, ValueError, psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        pass
    try:
        CONVERTER_LOCK.unlink(missing_ok=True)
    except OSError:
        pass
    return None

def acquire_converter_lock(pid):
    CONVERTER_LOCK.write_text(str(pid),encoding='ascii')

def settings():
    result = dict(ENV_DEFAULTS); result.update({k:v for k,v in dotenv_values(ENV).items() if k in result and v is not None})
    test = dict(TEST_DEFAULTS); test.update({k:v for k,v in dotenv_values(TEST_ENV).items() if k in test and v is not None})
    return result, test

def ui_settings():
    env, test = settings()
    # Never send tokens back to the browser.
    configured = {k:bool(env.get(k)) for k in SECRET_FIELDS}
    for k in SECRET_FIELDS: env[k] = ''
    amr_override_keys=['LOCATION_MAP_NAME','LIVE_MAP_URL']+[f'AMR_{amr}_UUID' for amr in range(1,5)]
    return {'converter':env, 'tester':test, 'secret_set':configured,
            'overrides':[k for k in list(ENV_DEFAULTS) + list(TEST_DEFAULTS) + amr_override_keys if k in os.environ]}

def save_settings(data):
    env, test = data.get('converter', {}), data.get('tester', {})
    for key, val in {**env,**test}.items():
        if not isinstance(val,str) or '\n' in val or '\r' in val or '\x00' in val: raise ValueError('Values must be single-line text.')
    for key in ('MODBUS_PORT','WEBHOOK_PORT'):
        if key in env and not 1 <= int(env[key]) <= 65535: raise ValueError(key + ' must be between 1 and 65535')
    if 'SCADA_TESTER_PORT' in test and not 1 <= int(test['SCADA_TESTER_PORT']) <= 65535: raise ValueError('Tester port must be between 1 and 65535')
    if 'DFLEET_HOST' in env and urlsplit(env['DFLEET_HOST']).scheme not in ('http','https'): raise ValueError('DFleet URL must start with http:// or https://')
    live_map_url = str(env.get('LIVE_MAP_URL','')).strip()
    if live_map_url:
        live_map_parts=urlsplit(live_map_url)
        if live_map_parts.scheme not in ('http','https') or not live_map_parts.hostname or live_map_parts.username or live_map_parts.password:
            raise ValueError('Live map URL must be a valid http:// or https:// URL.')
    location_map_name = str(env.get('LOCATION_MAP_NAME','')).strip()
    if not location_map_name:
        raise ValueError('Location lookup table name is required.')
    amr_uuids = [str(env.get(f'AMR_{amr}_UUID','')).strip() for amr in range(1,5)]
    if any(not uuid for uuid in amr_uuids):
        raise ValueError('All four AMR AGV UUID fields are required.')
    if len(set(amr_uuids)) != 4:
        raise ValueError('Each AMR must use a unique DFleet AGV UUID.')
    for path, values, allowed in [(ENV,env,ENV_DEFAULTS),(TEST_ENV,test,TEST_DEFAULTS)]:
        path.parent.mkdir(exist_ok=True)
        if not path.exists(): path.touch(mode=0o600)
        for k, v in values.items():
            if k in allowed and (k not in SECRET_FIELDS or v != ''): set_key(str(path),k,v,quote_mode='always')
    return {'message':'Saved. Restart the affected service for changes to take effect. Blank token fields keep existing tokens.'}

def save_settings_and_restart(data):
    save_result = save_settings(data)
    restart_result = restart_converter()
    return {
        'message':
        'Settings saved and converter restarted automatically.'
    }

def start_sim():
    global server
    with lock:
        if server: raise ValueError('Simulator is already running.')
        _, test = settings()
        host = os.environ.get('SCADA_TESTER_HOST', test['SCADA_TESTER_HOST'])
        port = int(os.environ.get('SCADA_TESTER_PORT',test['SCADA_TESTER_PORT']))
        s=ModbusServer(host,port); s.start(); server=s
        loglines.append(f'Simulator listening on {host}:{port}. Registers reset to zero.')
        return {'message':'Simulator started. Its registers start at zero.'}

def start_both():
    with lock:
        simulator_started = server is not None
        external_converters = [
            item for item in managed_scada_processes()
            if item['role'] == 'converter'
        ]
        converter_started = (
            (process is not None and process.poll() is None)
            or bool(external_converters)
        )
        if not simulator_started:
            start_sim_result = start_sim()
        else:
            start_sim_result = {'message':'Simulator is already running.'}
        if not converter_started:
            try:
                start_converter_result = start_converter()
            except ValueError as error:
                return {'message':start_sim_result['message']+' '+str(error)}
        else:
            start_converter_result = {'message':'Converter is already running.'}
        return {
            'message':
            start_sim_result['message']+' '+start_converter_result['message']
        }

def stop_sim():
    global server
    with lock:
        if not server: raise ValueError('Simulator is not running.')
        if process and process.poll() is None: raise ValueError('Stop the converter first before stopping the simulator.')
        server.stop(); server=None; loglines.append('Simulator stopped; its values were discarded.')
        return {'message':'Simulator stopped; simulated values were discarded.'}

def read_logs(p):
    for line in iter(p.stdout.readline, ''):
        loglines.append(line.rstrip()[:2000])
    p.stdout.close(); loglines.append(f'Converter exited (code {p.wait()}).')

def start_converter():
    global process
    with lock:
        if process and process.poll() is None: raise ValueError('Converter is already running.')
        locked_pid=converter_lock_pid()
        if locked_pid:
            raise ValueError(
                f'A converter is already running (PID {locked_pid}). '
                'Use the running instance or stop it before starting another.'
            )
        external = [
            item for item in managed_scada_processes()
            if item['role'] == 'converter'
        ]
        if external:
            raise ValueError(
                'A converter is already running '
                f'(PID {", ".join(str(item["pid"]) for item in external)}). '
                'Use the running instance or stop it before starting another.'
            )
        # Explicit user confirmation in frontend; no simulator or connection is started automatically.
        process = subprocess.Popen([sys.executable,'-u',str(ROOT/'scada.py')],cwd=str(ROOT),stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,errors='replace',bufsize=1)
        acquire_converter_lock(process.pid)
        threading.Thread(target=read_logs,args=(process,),daemon=True).start()
        loglines.append('Started original scada.py. Process running does not guarantee connection or readiness.')
        return {'message':'Converter process started. Check the log for connection and readiness.'}

def stop_converter():
    global process
    with lock:
        if not process or process.poll() is not None:
            managed = [
                item for item in managed_scada_processes()
                if item['role']=='converter'
            ]
            if len(managed) != 1:
                if managed:
                    raise ValueError(
                        'Multiple converter processes are running. '
                        'Use each row individual termination in Process Monitor.'
                    )
                process = None
                raise ValueError('Converter is not running.')
            target_pid = managed[0]['pid']
        else:
            target_pid = process.pid
        try:
            child = psutil.Process(target_pid)
            child.terminate()
            try:
                child.wait(timeout=5)
            except psutil.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            process = None
            raise ValueError('Converter is not running.')
        process = None
        try:
            CONVERTER_LOCK.unlink(missing_ok=True)
        except OSError:
            pass
        return {'message':'Converter process stopped.'}

def restart_converter():
    global process
    with lock:
        converters = [
            item for item in managed_scada_processes()
            if item['role'] == 'converter'
        ]
        terminated = 0
        for item in converters:
            try:
                child = psutil.Process(item['pid'])
                child.terminate()
                try:
                    child.wait(timeout=5)
                except psutil.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
                terminated += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        try:
            locked_pid=converter_lock_pid()
            if locked_pid is not None and any(
                item['pid']==locked_pid for item in matches
            ):
                CONVERTER_LOCK.unlink(missing_ok=True)
        except OSError:
            pass
        process = None
        try:
            CONVERTER_LOCK.unlink(missing_ok=True)
        except OSError:
            pass
        loglines.append(
            f'Restarting converter; stopped {terminated} existing instance(s).'
        )
        return start_converter()

def managed_scada_processes():
    processes = []
    for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
        if proc.pid == os.getpid():
            continue
        try:
            cmdline = proc.info.get('cmdline') or []
            args = [str(arg).lower().replace('\\', '/') for arg in cmdline]
            role = None
            if any(arg.endswith('/scada_tester/scada_tester.py') or arg.endswith('scada_tester.py') for arg in args):
                role = 'tester'
            elif (
                any(arg.endswith('/scada.py') or arg == 'scada.py' or arg.endswith('.pex') for arg in args)
                and not any(arg.endswith('ui_backend.py') for arg in args)
            ):
                role = 'converter'
            if role:
                processes.append({
                    'pid': proc.pid,
                    'role': role,
                    'name': proc.info.get('name') or 'unknown',
                })
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return sorted(processes, key=lambda item: (item['role'], item['pid']))

def terminate_managed_processes(pid=None):
    matches = [
        item for item in managed_scada_processes()
        if item['role'] in ('converter', 'tester')
    ]
    if pid is not None:
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            raise ValueError('Invalid process PID.')
        matches = [item for item in matches if item['pid'] == pid]
        if not matches:
            raise ValueError('The process is no longer running or is not a managed SCADA process.')

    terminated = []
    for item in matches:
        try:
            proc = psutil.Process(item['pid'])
            if proc.pid != item['pid']:
                continue
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except psutil.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            terminated.append(item)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    if process and process.pid in [item['pid'] for item in matches]:
        globals()['process'] = None
    if pid is not None:
        try:
            locked_pid=converter_lock_pid()
            if locked_pid == pid:
                CONVERTER_LOCK.unlink(missing_ok=True)
        except OSError:
            pass
    if terminated:
        roles = ', '.join(sorted(set(item['role'] for item in terminated)))
        loglines.append(f'Terminated background SCADA process(es): {roles} ({len(terminated)} process(es)).')
    else:
        raise ValueError('No matching processes could be terminated.')
    return {'message':f'Terminated {len(terminated)} background SCADA process(es).'}

def state():
    with lock:
        managed = managed_scada_processes()
        managed_count = len(managed)
        running=(
            bool(process and process.poll() is None)
            or any(item['role']=='converter' for item in managed)
        )
        env,_=settings()
        live_map_url=os.environ.get('LIVE_MAP_URL',env['LIVE_MAP_URL']).strip()
        data={
            'simulator':bool(server),
            'converter':running,
            'logs':list(loglines)[-80:],
            'live_map_url':live_map_url,
            'processes':managed,
            'process_count':managed_count,
            'converter_process_count':sum(1 for item in managed if item['role']=='converter'),
            'tester_process_count':sum(1 for item in managed if item['role']=='tester'),
        }
        if not server: return data
        regs=dict(enumerate(server.read(40001,451),40001))
        data['command']=[regs[a] for a in range(40001,40012)]
        data['ack']=[regs[40051], regs[40052]]
        data['ack_text']=ACK_RESULTS.get(regs[40052], 'Unknown result')
        data['amrs']=[]
        for n in range(1,5):
            b=40001+100*n; raw=regs[b+22]; progress=raw-65536 if raw>=32768 else raw; sig=regs[b+50]; sig=sig-65536 if sig>=32768 else sig
            data['amrs'].append({'id':n,'status':regs[b],'status_text':AMR_STATUSES.get(regs[b], 'Unknown'), 'battery':regs[b+1], 'command':regs[b+21], 'progress':progress,'progress_text':PROGRESS.get(progress,'Unknown'),'signal':sig,'signal_addr':b+50})
        return data

def uint(value,label):
    if isinstance(value,bool): raise ValueError(label+' must be a whole number')
    try: n=int(str(value))
    except (ValueError, TypeError): raise ValueError(label+' must be a whole number')
    if not 0<=n<=65535: raise ValueError(label+' must be between 0 and 65535')
    return n

def send_command(data):
    with lock:
        if not server: raise ValueError('Start the UI simulator first.')
        vals=[uint(x,'Command field') for x in data.get('values',[])]
        if len(vals)!=11: raise ValueError('All 11 command fields are required.')
        if vals[0]==0: raise ValueError('Command ID must be non-zero.')
        if vals[1] not in (1,2,3): raise ValueError('Choose command type 1, 2 or 3.')
        if vals[10] not in (0,1,2,3,4): raise ValueError('AMR must be 0–4.')
        cur=server.read(40001,1)[0]; ack=server.read(40051,1)[0]
        if cur != ack: raise ValueError(f'Command {cur} is not yet acknowledged (ACK ID {ack}); wait before sending another.')
        if vals[0]==cur: raise ValueError('Use a new Command ID; reusing the current ID does not trigger a new command.')
        # Body in one write, command ID LAST, matching original tester.
        server.write(40002,vals[1:]); server.write(40001,[vals[0]])
        loglines.append(f'Simulated command {vals[0]} sent: type {vals[1]}, pickup {vals[2]}, destination {vals[6]}, AMR {vals[10]}.')
        return {'message':'Command written to the simulator; 40001 was written last. Wait for ACK.'}

def send_signal(data):
    with lock:
        if not server: raise ValueError('Start the UI simulator first.')
        amr=uint(data.get('amr'),'AMR'); signal=uint(data.get('signal'),'Signal')
        if amr not in (1,2,3,4) or signal not in (0,2,3,4,5): raise ValueError('Choose a valid AMR and signal.')
        addr=40051+amr*100; server.write(addr,[signal]); loglines.append(f'Simulated AMR {amr} signal {signal} written to {addr}.')
        return {'message':f'Signal {signal} written to simulated register {addr}.'}

def load_draft():
    if not DRAFT.exists(): return []
    with DRAFT.open(newline='',encoding='utf-8-sig') as f: return [{'key':r.get('key',''),'value':r.get('value','')} for r in csv.DictReader(f)]

def save_draft(data):
    rows=data.get('rows',[])
    if not isinstance(rows,list) or len(rows)>2000: raise ValueError('Draft must contain at most 2,000 rows.')
    seen=set(); clean=[]
    for r in rows:
        k=uint(r.get('key'),'Location key'); v=str(r.get('value','')).strip()
        if not v or '\n' in v or len(v)>300: raise ValueError('Each station name must be nonempty, single-line and at most 300 characters.')
        if k in seen: raise ValueError(f'Duplicate key: {k}')
        seen.add(k); clean.append((k,v))
    with DRAFT.open('w',newline='',encoding='utf-8') as f:
        w=csv.writer(f); w.writerow(('key','value')); w.writerows(clean)
    return {'message':'Local draft saved. This does NOT change DFleet or the converter lookup.'}

def fetch_lookup():
    env,_=settings()
    host=os.environ.get('DFLEET_HOST',env['DFLEET_HOST']).rstrip('/')
    token=os.environ.get('DFLEET_TOKEN',env['DFLEET_TOKEN'])
    parts=urlsplit(host)
    if parts.scheme not in ('http','https') or not parts.hostname or parts.username or parts.password: raise ValueError('Invalid DFleet URL in settings.')
    response=requests.get(host+'/api/v3/global-params/active',headers={'Authorization':'Token '+token},timeout=8,allow_redirects=False)
    response.raise_for_status(); params=response.json().get('results',[])
    maps=[]
    for p in params:
        if str(p.get('type','')).startswith('lookup_'):
            default=p.get('default',{})
            if not isinstance(default,dict): continue
            maps.append({'name':str(p.get('name','')),'type':str(p.get('type','')),'rows':[{'key':str(x.get('key','')),'value':str(x.get('value',''))} for x in default.values() if isinstance(x,dict)]})
    return {'maps':maps}

def fetch_agvs():
    env,_=settings()
    host=os.environ.get('DFLEET_HOST',env['DFLEET_HOST']).rstrip('/')
    token=os.environ.get('DFLEET_TOKEN',env['DFLEET_TOKEN'])
    parts=urlsplit(host)
    if parts.scheme not in ('http','https') or not parts.hostname or parts.username or parts.password:
        raise ValueError('Invalid DFleet URL in settings.')
    response=requests.get(
        host+'/api/v3/agvs',
        headers={'Authorization':'Token '+token},
        timeout=8,
        allow_redirects=False,
    )
    response.raise_for_status()
    payload=response.json()
    rows=payload.get('results',[]) if isinstance(payload,dict) else payload
    return {
        'agvs':[
            {
                'uuid':str(row.get('uuid','')),
                'name':str(row.get('name','')),
                'status':str(row.get('status','')),
            }
            for row in (rows if isinstance(rows,list) else [])
            if row.get('uuid')
        ]
    }

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def allowed(self):
        # Only access through the loopback host selected by this process.
        return self.headers.get('Host') == f'127.0.0.1:{self.server.server_port}'
    def out(self,code,obj,ctype='application/json; charset=utf-8'):
        payload=(json.dumps(obj,ensure_ascii=False).encode() if ctype.startswith('application/json') else obj)
        self.send_response(code); self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(payload))); self.send_header('Cache-Control','no-store'); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-src 'self' http://127.0.0.1:* http://localhost:* https:; base-uri 'none'; frame-ancestors 'none'"); self.end_headers(); self.wfile.write(payload)
    def do_GET(self):
        if not self.allowed(): return self.out(403,{'error':'Invalid host'})
        path=urlsplit(self.path).path
        if path in ('/','/app.js','/style.css'):
            file={'/':'index.html','/app.js':'app.js','/style.css':'style.css'}[path]
            body=(ROOT/'ui'/file).read_bytes()
            if path=='/': body=body.replace(b'__CSRF_TOKEN__',TOKEN.encode())
            return self.out(200,body,{'/':'text/html; charset=utf-8','/app.js':'text/javascript; charset=utf-8','/style.css':'text/css; charset=utf-8'}[path])
        if self.headers.get('X-UI-Token')!=TOKEN: return self.out(403,{'error':'Unauthorized'})
        try:
            obj={'/api/state':state,'/api/settings':ui_settings,'/api/draft':lambda:{'rows':load_draft()},'/api/lookup':fetch_lookup,'/api/agvs':fetch_agvs}.get(path)
            if not obj:return self.out(404,{'error':'Not found'})
            return self.out(200,obj())
        except Exception as e: return self.out(400,{'error':safe_error(e)})
    def do_POST(self):
        if not self.allowed() or self.headers.get('X-UI-Token')!=TOKEN: return self.out(403,{'error':'Unauthorized'})
        origin=self.headers.get('Origin')
        if origin and origin != f'http://127.0.0.1:{self.server.server_port}': return self.out(403,{'error':'Invalid origin'})
        if self.headers.get('Content-Type','').split(';')[0] != 'application/json': return self.out(415,{'error':'JSON required'})
        try:
            length=int(self.headers.get('Content-Length','0'))
            if length>1024*1024: raise ValueError('Request too large')
            data=json.loads(self.rfile.read(length) or b'{}')
            actions={'/api/settings':lambda:save_settings(data),'/api/settings/restart':lambda:save_settings_and_restart(data),'/api/start/both':start_both,'/api/sim/start':start_sim,'/api/sim/stop':stop_sim,'/api/converter/start':start_converter,'/api/converter/stop':stop_converter,'/api/converter/restart':restart_converter,'/api/processes/terminate':lambda:terminate_managed_processes(data.get('pid')),'/api/command':lambda:send_command(data),'/api/signal':lambda:send_signal(data),'/api/draft':lambda:save_draft(data)}
            action=actions.get(urlsplit(self.path).path)
            if not action: return self.out(404,{'error':'Not found'})
            return self.out(200,action())
        except Exception as e:return self.out(400,{'error':safe_error(e)})

def safe_error(e):
    # requests exceptions can contain URLs; don't include credentials or response body.
    if isinstance(e,requests.RequestException): return 'DFleet request failed. Check address, token, connection, and API permissions.'
    return str(e)[:500]

def main():
    global http_server
    port=int(os.environ.get('SCADA_UI_PORT','18765'))
    http_server=ThreadingHTTPServer(('127.0.0.1',port),Handler)
    url=f'http://127.0.0.1:{http_server.server_port}/'
    print('SCADA local UI:',url,flush=True); print('Keep this window open. Press Ctrl+C to stop.',flush=True)
    if os.environ.get('SCADA_UI_NO_BROWSER')!='1': threading.Timer(0.7,lambda:webbrowser.open(url)).start()
    try:http_server.serve_forever()
    except KeyboardInterrupt:pass
    finally:
        if process and process.poll() is None:
            process.terminate()
            try: process.wait(timeout=5)
            except subprocess.TimeoutExpired: process.kill()
        if server: server.stop()
        http_server.server_close()

if __name__=='__main__': main()
