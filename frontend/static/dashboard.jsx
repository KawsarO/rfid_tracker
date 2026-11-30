// dashboard.jsx — Config-driven dashboard. Every zone, reader, gate, scanner and
// printer shown here comes from GET /api/facility; nothing is site-specific.
const {useState, useEffect, useRef, useContext, createContext} = React;

const API = window.location.origin;
const WS  = (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws/live';
const KEY_STORE = 'rfid_api_key';

/* ── HTTP helpers (send X-API-Key when one is saved) ───────────── */
const authHeaders = () => {
  const k = localStorage.getItem(KEY_STORE);
  return k ? {'X-API-Key': k} : {};
};
async function call(method, url, body) {
  const r = await fetch(API + url, {
    method,
    headers: {'Content-Type': 'application/json', ...authHeaders()},
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const d = data.detail;
    throw new Error(Array.isArray(d) ? d.map(x => x.msg).join('; ') : (d || `HTTP ${r.status}`));
  }
  return data;
}
const get  = url => call('GET', url);
const post = (url, body) => call('POST', url, body);

function useApi(url, interval = 5000) {
  const [data, setData] = useState(null);
  useEffect(() => {
    let alive = true;
    const load = () => get(url).then(d => alive && setData(d)).catch(() => {});
    load();
    const t = setInterval(load, interval);
    return () => { alive = false; clearInterval(t); };
  }, [url]);
  return data;
}

/* ── Live state: one WebSocket for the whole app ───────────────── */
const Live = createContext({tags: {}, activity: [], connected: false});
const Facility = createContext(null);

function useLiveFeed() {
  const [tags, setTags] = useState({});
  const [activity, setActivity] = useState([]);
  const [connected, setConnected] = useState(false);
  useEffect(() => {
    let ws, timer, closed = false;
    const connect = () => {
      ws = new WebSocket(WS);
      ws.onopen = () => setConnected(true);
      ws.onclose = () => { setConnected(false); if (!closed) timer = setTimeout(connect, 3000); };
      ws.onmessage = e => {
        const msg = JSON.parse(e.data);
        if (msg.type === 'tag_reads') {
          // Each reader sends its own batch: merge by EPC instead of replacing.
          setTags(prev => { const next = {...prev}; msg.data.forEach(t => { next[t.epc] = {...next[t.epc], ...t}; }); return next; });
        } else if (msg.type === 'activity') {
          setActivity(prev => [...msg.data.slice().reverse(), ...prev].slice(0, 200));
        }
      };
    };
    connect();
    return () => { closed = true; clearTimeout(timer); ws && ws.close(); };
  }, []);
  return {tags, activity, connected};
}

/* ── Formatting ────────────────────────────────────────────────── */
const rssiColor = r => r > -65 ? 'var(--green)' : r > -75 ? 'var(--amber)' : 'var(--red)';
const rssiPct   = r => Math.max(5, Math.min(100, ((r + 100) / 45) * 100));
const fmtTime   = ts => ts ? new Date(ts).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', second: '2-digit'}) : '—';
const fmtDate   = ts => ts ? new Date(ts).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'}) : '—';
const fmtEpc    = e => e ? e.match(/.{1,4}/g).join(' ') : '—';
const ago = ts => {
  if (!ts) return '—';
  const s = Math.max(0, Math.floor((Date.now() - new Date(ts).getTime()) / 1000));
  return s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m` : s < 86400 ? `${Math.floor(s / 3600)}h` : `${Math.floor(s / 86400)}d`;
};
const KIND_BADGE = {
  gate_in: 'badge-green', gate_out: 'badge-blue', gate_pass: 'badge-teal', gate_alert: 'badge-red',
  scan: 'badge-purple', check_in: 'badge-green', check_out: 'badge-amber', print: 'badge-gray',
};

function useZoneColor() {
  const fac = useContext(Facility);
  return zone => fac?.zones.find(z => z.name === zone)?.color || '#8fa3c0';
}

/* ── Small components ──────────────────────────────────────────── */
function RSSIBar({rssi}) {
  if (rssi == null) return <span className="ts">—</span>;
  return (
    <div className="rssi-wrap">
      <span className="rssi-val" style={{color: rssiColor(rssi)}}>{rssi.toFixed(1)} dBm</span>
      <div className="rssi-bar"><div className="rssi-fill" style={{width: rssiPct(rssi) + '%'}}/></div>
    </div>
  );
}

function ZoneBadge({zone}) {
  const c = useZoneColor()(zone);
  return <span className="badge" style={{color: c, background: c + '22', border: `1px solid ${c}55`}}>{zone || 'Unknown'}</span>;
}

function StatCard({label, value, sub, color = 'var(--accent)'}) {
  return (
    <div className="stat-card" style={{'--accent-color': color}}>
      <div className="stat-label">{label}</div>
      <div className="stat-val" style={{color}}>{value ?? '—'}</div>
      {sub && <div className="stat-sub">{sub}</div>}
    </div>
  );
}

function Section({title, children}) {
  return <div className="fade-in"><div className="section-hdr"><h2>{title}</h2><div className="section-line"/></div>{children}</div>;
}

function Field({label, children}) {
  return <div style={{marginBottom: 12}}><label className="form-lbl">{label}</label>{children}</div>;
}

function Result({msg}) {
  if (!msg) return null;
  const ok = !msg.startsWith('✗');
  return (
    <div style={{marginTop: 12, padding: 10, background: 'var(--bg2)', borderRadius: 5, fontSize: 12, whiteSpace: 'pre-wrap',
                 color: ok ? 'var(--green)' : 'var(--red)', border: '1px solid var(--border)'}} role="status">{msg}</div>
  );
}

function ActivityFeed({items, limit = 30}) {
  if (!items.length) return <div className="empty">No activity yet</div>;
  return (
    <div style={{maxHeight: 420, overflowY: 'auto'}}>
      {items.slice(0, limit).map(a => (
        <div key={a.id} className="log-line">
          <span className="log-ts">{fmtTime(a.timestamp)}</span>
          <span className={`badge badge-sm ${KIND_BADGE[a.kind] || 'badge-gray'}`} style={{marginRight: 8, fontSize: 9}}>{a.kind.replace('_', ' ')}</span>
          <span style={{color: 'var(--text2)'}}>{a.detail || a.barcode || a.epc}{a.actor ? ` — ${a.actor}` : ''}</span>
        </div>
      ))}
    </div>
  );
}

/* ── Floor map (SVG built from zones/readers/gates in the config) ── */
function FloorMap({tags, height = 520, onSelect}) {
  const fac = useContext(Facility);
  const zoneColor = useZoneColor();
  const {width: W, height: H, background} = fac.map;
  const centroid = poly => poly.reduce(([sx, sy], [x, y]) => [sx + x / poly.length, sy + y / poly.length], [0, 0]);
  const readerById = Object.fromEntries(fac.readers.map(r => [r.id, r]));
  const grid = [];
  for (let x = 0; x <= W; x += 50) grid.push(<line key={'x' + x} x1={x} y1={0} x2={x} y2={H}/>);
  for (let y = 0; y <= H; y += 50) grid.push(<line key={'y' + y} x1={0} y1={y} x2={W} y2={y}/>);

  return (
    <svg viewBox={`0 0 ${W} ${H}`} style={{width: '100%', height, background: 'var(--bg0)', borderRadius: 6}} role="img"
         aria-label={`${fac.facility.name} floor map`}>
      {background
        ? <image href={background} x="0" y="0" width={W} height={H} preserveAspectRatio="none" opacity="0.6"/>
        : <g stroke="var(--border)" strokeWidth="0.5" opacity="0.5">{grid}</g>}
      {fac.zones.map(z => {
        const [cx, cy] = centroid(z.polygon);
        return (
          <g key={z.id}>
            <polygon points={z.polygon.map(p => p.join(',')).join(' ')} fill={z.color + '26'} stroke={z.color} strokeWidth="2"/>
            <text x={cx} y={cy} textAnchor="middle" fill={z.color} fontSize="18" fontWeight="700" opacity="0.85">{z.name}</text>
          </g>
        );
      })}
      {fac.readers.map(r => (
        <g key={r.id}>
          <circle cx={r.x} cy={r.y} r={r.radius} fill="none" stroke="var(--text3)" strokeDasharray="4 4" opacity="0.5"/>
          <rect x={r.x - 6} y={r.y - 6} width="12" height="12" fill="var(--text2)"><title>{r.name} ({r.type})</title></rect>
        </g>
      ))}
      {fac.gates.map(g => {
        const r = readerById[g.reader];
        if (!r) return null;
        return (
          <g key={g.id}>
            <rect x={r.x - 34} y={r.y - 9} width="68" height="18" rx="4" fill="var(--bg2)" stroke="var(--amber)"/>
            <text x={r.x} y={r.y + 4} textAnchor="middle" fill="var(--amber)" fontSize="11" fontWeight="700">{g.name}</text>
          </g>
        );
      })}
      {Object.values(tags).map(t => (
        <circle key={t.epc} cx={t.x} cy={t.y} r="7" fill={zoneColor(t.zone)} stroke="#fff" strokeWidth="1.5"
                style={{cursor: onSelect ? 'pointer' : 'default'}} onClick={() => onSelect && onSelect(t)}>
          <title>{(t.asset_name || t.epc) + ` — ${t.zone} (${t.distance || '?'})`}</title>
        </circle>
      ))}
    </svg>
  );
}

function TagTable({tags}) {
  const rows = Object.values(tags).sort((a, b) => (b.timestamp || '').localeCompare(a.timestamp || ''));
  if (!rows.length) return <div className="empty">No tags seen yet</div>;
  return (
    <table>
      <thead><tr><th>EPC</th><th>Zone</th><th>In zone</th><th>Reader</th><th>RSSI</th><th>Distance</th><th>Last seen</th></tr></thead>
      <tbody>
        {rows.map(t => (
          <tr key={t.epc}>
            <td><span className="epc">{fmtEpc(t.epc)}</span>{t.asset_name && <div style={{fontSize: 11, color: 'var(--text3)'}}>{t.asset_name}</div>}</td>
            <td><ZoneBadge zone={t.zone}/></td>
            <td className="ts">{ago(t.zone_since)}</td>
            <td style={{fontSize: 11, color: 'var(--text3)'}}>{t.reader_name}</td>
            <td><RSSIBar rssi={t.rssi_dbm}/></td>
            <td><span className="badge badge-teal">{t.distance || '—'}</span></td>
            <td className="ts">{ago(t.timestamp)} ago</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/* ── Pages ─────────────────────────────────────────────────────── */
function LiveDashboard() {
  const {tags, activity} = useContext(Live);
  const fac = useContext(Facility);
  const stats = useApi('/stats', 5000);
  const counts = Object.fromEntries((stats?.zones || []).map(z => [z.zone, z.tag_count]));
  return (
    <Section title="Live">
      <div className="stat-grid">
        <StatCard label="Active tags" value={stats?.active_tags} sub="seen recently" color="var(--green)"/>
        <StatCard label="Registered assets" value={stats?.total_assets} sub={`${stats?.checked_out ?? 0} checked out`}/>
        <StatCard label="Readers online" value={stats && `${stats.active_readers}/${stats.configured_readers}`} color="var(--purple)"/>
        <StatCard label="Gate alerts today" value={stats?.alerts_today} color="var(--red)"/>
      </div>
      <div className="g3" style={{gridTemplateColumns: 'repeat(auto-fill,minmax(160px,1fr))', marginBottom: 14}}>
        {fac.zones.map(z => (
          <div key={z.id} className="zone-mini" style={{'--z-color': z.color}}>
            <div className="zone-mini-name">{z.name}</div>
            <div className="zone-mini-count" style={{color: z.color}}>{counts[z.name] || 0}</div>
            <div className="zone-mini-lbl">tags in zone</div>
          </div>
        ))}
      </div>
      <div className="g2">
        <div className="card"><div className="card-hdr"><div className="card-title">Map</div></div><FloorMap tags={tags} height={360}/></div>
        <div className="card"><div className="card-hdr"><div className="card-title">Activity</div></div><ActivityFeed items={activity}/></div>
      </div>
      <div className="card" style={{marginTop: 14}}>
        <div className="card-hdr"><div className="card-title">Tags</div><span className="ts">{Object.keys(tags).length} seen</span></div>
        <TagTable tags={tags}/>
      </div>
    </Section>
  );
}

function MapPage() {
  const {tags} = useContext(Live);
  const [sel, setSel] = useState(null);
  return (
    <Section title="Floor map">
      <div className="card"><FloorMap tags={tags} height={600} onSelect={setSel}/></div>
      {sel && (
        <div className="card" style={{marginTop: 14}}>
          <div className="card-title">{sel.asset_name || fmtEpc(sel.epc)}</div>
          <div style={{fontSize: 12, marginTop: 8}}>
            <ZoneBadge zone={sel.zone}/> via {sel.reader_name} · {sel.distance} · in zone {ago(sel.zone_since)} · seen {ago(sel.timestamp)} ago
          </div>
        </div>
      )}
    </Section>
  );
}

function AssetActions({code, onDone}) {
  const fac = useContext(Facility);
  const [actor, setActor] = useState('');
  const [msg, setMsg] = useState('');
  const run = (label, p) => p.then(r => { setMsg(`✓ ${label}`); onDone && onDone(r); }).catch(e => setMsg(`✗ ${e.message}`));
  return (
    <div>
      <Field label="Person (for check-out)"><input value={actor} onChange={e => setActor(e.target.value)} placeholder="Name or badge ID"/></Field>
      <div style={{display: 'flex', gap: 8, flexWrap: 'wrap'}}>
        <button className="btn btn-primary" onClick={() => run('Checked out', post('/check-out', {code, actor: actor || null}))}>Check out</button>
        <button className="btn btn-success" onClick={() => run('Checked in', post('/check-in', {code, actor: actor || null}))}>Check in</button>
        {fac.printers.length > 0 &&
          <button className="btn" onClick={() => run('Label sent', post('/print', {code}))}>Print label</button>}
      </div>
      <Result msg={msg}/>
    </div>
  );
}

function AssetSearch() {
  const [q, setQ] = useState('');
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');
  const all = useApi('/locations', 5000);

  const search = async (code = q) => {
    code = code.trim().replace(/\s/g, '');
    if (!code) return;
    setError(''); setResult(null);
    try {
      const asset = await get(`/lookup/${encodeURIComponent(code)}`);
      setResult(await get(`/assets/${asset.epc}`));
    } catch {
      try { setResult(await get(`/assets/${encodeURIComponent(code)}`)); }
      catch { setError('Not found. Register the tag first.'); }
    }
  };
  const ql = q.toLowerCase();
  const filtered = (all || []).filter(r => !q || r.epc?.toLowerCase().includes(ql) || r.asset_name?.toLowerCase().includes(ql) || r.barcode?.toLowerCase().includes(ql));

  return (
    <Section title="Assets">
      <div className="search-row" style={{marginBottom: 16}}>
        <input aria-label="Search" placeholder="EPC, barcode or name…" value={q} style={{maxWidth: 400}}
               onChange={e => { setQ(e.target.value); setError(''); setResult(null); }} onKeyDown={e => e.key === 'Enter' && search()}/>
        <button className="btn btn-primary" onClick={() => search()}>Search</button>
      </div>
      {error && <div style={{color: 'var(--red)', marginBottom: 12, fontSize: 12}}>{error}</div>}
      {result ? (
        <div className="g2">
          <div className="card">
            <div className="card-title" style={{marginBottom: 12}}>Asset</div>
            {Object.entries(result.asset).filter(([, v]) => v).map(([k, v]) => (
              <div key={k} style={{display: 'flex', justifyContent: 'space-between', padding: '5px 0', borderBottom: '1px solid var(--bg2)', fontSize: 12}}>
                <span style={{color: 'var(--text3)', textTransform: 'capitalize'}}>{k.replace(/_/g, ' ')}</span>
                <span className={k === 'epc' ? 'epc' : ''}>{String(v)}</span>
              </div>
            ))}
            {result.asset.epc && <div style={{marginTop: 14}}><AssetActions code={result.asset.epc} onDone={() => search(result.asset.epc)}/></div>}
          </div>
          <div className="card">
            <div className="card-title" style={{marginBottom: 12}}>Location & history</div>
            {result.location.zone && <div style={{marginBottom: 10}}><ZoneBadge zone={result.location.zone}/> <span className="ts">for {ago(result.location.zone_since)}</span></div>}
            {result.history.slice(0, 10).map(h => (
              <div key={h.id} style={{fontSize: 12, padding: '3px 0'}}>{fmtDate(h.timestamp)} — {h.from_zone || 'first seen'} → {h.to_zone}</div>
            ))}
            <div style={{marginTop: 10}}><ActivityFeed items={result.activity} limit={10}/></div>
          </div>
        </div>
      ) : (
        <div className="card">
          <div className="card-hdr"><div className="card-title">All tags</div><span className="ts">{filtered.length} results</span></div>
          <table>
            <thead><tr><th>EPC</th><th>Name</th><th>Barcode</th><th>Status</th><th>Zone</th><th>Last seen</th></tr></thead>
            <tbody>
              {filtered.map(r => (
                <tr key={r.epc} style={{cursor: 'pointer'}} onClick={() => { setQ(r.epc); search(r.epc); }}>
                  <td><span className="epc">{fmtEpc(r.epc)}</span></td>
                  <td>{r.asset_name || <span style={{color: 'var(--text3)'}}>Unregistered</span>}</td>
                  <td>{r.barcode || '—'}</td>
                  <td>{r.status ? <span className={`badge ${r.status === 'checked_out' ? 'badge-amber' : 'badge-green'}`}>{r.status.replace('_', ' ')}</span> : '—'}</td>
                  <td><ZoneBadge zone={r.zone}/></td>
                  <td className="ts">{ago(r.last_seen)} ago</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}

function ScanPage() {
  const {activity} = useContext(Live);
  const [code, setCode] = useState('');
  const [action, setAction] = useState('lookup');
  const [actor, setActor] = useState('');
  const [msg, setMsg] = useState('');
  const box = useRef(null);
  useEffect(() => box.current && box.current.focus(), []);

  const submit = async () => {
    const c = code.trim();
    if (!c) return;
    setCode('');
    try {
      const r = await post('/scans', {code: c, action, actor: actor || null, scanner_id: 'scanner-ui'});
      const a = r.asset;
      setMsg(r.found ? `✓ ${a.asset_name || a.epc} — ${a.status?.replace('_', ' ') || ''}${a.location ? ` · ${a.location.zone}` : ''}` : `✗ Unknown code "${c}"`);
    } catch (e) { setMsg(`✗ ${e.message}`); }
    box.current && box.current.focus();
  };

  return (
    <Section title="Scan">
      <div className="card" style={{maxWidth: 620}}>
        <div style={{fontSize: 11, color: 'var(--text3)', marginBottom: 16}}>
          USB barcode/QR scanners type into the box below and press Enter. Other systems can POST to <code>/scans</code>.
        </div>
        <Field label="Action">
          <select value={action} onChange={e => setAction(e.target.value)}>
            <option value="lookup">Look up</option><option value="check_out">Check out</option><option value="check_in">Check in</option>
          </select>
        </Field>
        {action !== 'lookup' && <Field label="Person"><input value={actor} onChange={e => setActor(e.target.value)} placeholder="Name or badge ID"/></Field>}
        <Field label="Barcode / EPC">
          <input ref={box} value={code} onChange={e => setCode(e.target.value)} onKeyDown={e => e.key === 'Enter' && submit()}
                 placeholder="Scan or type, then Enter" style={{fontSize: 18}}/>
        </Field>
        <Result msg={msg}/>
      </div>
      <div className="card" style={{marginTop: 14}}>
        <div className="card-title" style={{marginBottom: 10}}>Recent scans & custody</div>
        <ActivityFeed items={activity.filter(a => ['scan', 'check_in', 'check_out'].includes(a.kind))}/>
      </div>
    </Section>
  );
}

function RegisterAsset() {
  const empty = {epc: '', barcode: '', asset_name: '', part_number: '', owner: '', lot_number: '', description: ''};
  const [form, setForm] = useState(empty);
  const [msg, setMsg] = useState('');
  const set = (k, v) => setForm(f => ({...f, [k]: v}));
  const submit = () => {
    const body = Object.fromEntries(Object.entries(form).map(([k, v]) => [k, v.trim() || null]));
    body.epc = form.epc.replace(/\s/g, '').toUpperCase();
    post('/register-asset', body).then(() => { setMsg('✓ Asset registered'); setForm(empty); }).catch(e => setMsg(`✗ ${e.message}`));
  };
  const fields = [
    ['epc', 'EPC (hex) *', 'E28011700000000000000001'],
    ['barcode', 'Barcode / QR value', 'e.g. ASSET-0001'],
    ['asset_name', 'Asset name', 'e.g. Pallet jack 3'],
    ['part_number', 'Part number', 'e.g. PN-1001'],
    ['owner', 'Owner / department', 'e.g. Operations'],
    ['lot_number', 'Lot / work order', 'e.g. WO-0001'],
    ['description', 'Description', 'Optional notes'],
  ];
  return (
    <Section title="Register asset">
      <div className="card" style={{maxWidth: 540}}>
        {fields.map(([k, label, ph]) => (
          <Field key={k} label={label}><input placeholder={ph} value={form[k]} onChange={e => set(k, e.target.value)}/></Field>
        ))}
        <button className="btn btn-primary" onClick={submit}>Register</button>
        <Result msg={msg}/>
      </div>
    </Section>
  );
}

function PrintPage() {
  const fac = useContext(Facility);
  const [code, setCode] = useState('');
  const [printer, setPrinter] = useState(fac.printers[0]?.id || '');
  const [copies, setCopies] = useState(1);
  const [msg, setMsg] = useState('');
  const [zpl, setZpl] = useState('');
  const submit = () =>
    post('/print', {code: code.trim(), printer_id: printer || null, copies: Number(copies)})
      .then(r => { setZpl(r.zpl); setMsg(r.success ? `✓ Sent to ${r.printer_id}${r.dry_run ? ' (dry run)' : ''}${r.file ? `\n${r.file}` : ''}` : `✗ ${r.error}`); })
      .catch(e => { setZpl(''); setMsg(`✗ ${e.message}`); });
  if (!fac.printers.length) return <Section title="Print labels"><div className="empty">No printers configured in facility_config.json</div></Section>;
  return (
    <Section title="Print labels">
      <div className="g2">
        <div className="card">
          <Field label="Barcode or EPC"><input value={code} onChange={e => setCode(e.target.value)} placeholder="ASSET-0001 or EPC"/></Field>
          <Field label="Printer">
            <select value={printer} onChange={e => setPrinter(e.target.value)}>
              {fac.printers.map(p => <option key={p.id} value={p.id}>{p.name} ({p.type})</option>)}
            </select>
          </Field>
          <Field label="Copies"><input type="number" min="1" max="100" value={copies} onChange={e => setCopies(e.target.value)}/></Field>
          <button className="btn btn-primary" onClick={submit}>Print</button>
          <Result msg={msg}/>
        </div>
        <div className="card">
          <div className="card-title" style={{marginBottom: 10}}>ZPL sent</div>
          <pre style={{fontSize: 11, color: 'var(--text2)', whiteSpace: 'pre-wrap'}}>{zpl || '—'}</pre>
        </div>
      </div>
    </Section>
  );
}

function TagWriter() {
  const fac = useContext(Facility);
  const [epc, setEpc] = useState('');
  const [data, setData] = useState('');
  const [reader, setReader] = useState('');
  const [msg, setMsg] = useState('');
  const clean = () => epc.replace(/\s/g, '').toUpperCase();
  const write = () => post('/write-tag', {epc: clean(), user_memory: data, reader_id: reader || null})
    .then(r => setMsg(r.success ? `✓ Written via ${r.reader_id}` : `✗ Write failed: ${r.error || 'reader reported an error'}`))
    .catch(e => setMsg(`✗ ${e.message}`));
  const read = () => get(`/read-tag-memory?epc=${clean()}&length=16${reader ? `&reader_id=${reader}` : ''}`)
    .then(r => setMsg(r.success ? `✓ "${r.text}"  raw [${r.data}]` : `✗ Read failed: ${r.error}`))
    .catch(e => setMsg(`✗ ${e.message}`));
  return (
    <Section title="Tag writer">
      <div className="card" style={{maxWidth: 540}}>
        <Field label="Target EPC *"><input placeholder="E28011700000000000000001" value={epc} onChange={e => setEpc(e.target.value)}/></Field>
        <Field label="Data (ASCII, up to 64 chars)"><input placeholder="e.g. WO-0001" value={data} onChange={e => setData(e.target.value)}/></Field>
        <Field label="Reader">
          <select value={reader} onChange={e => setReader(e.target.value)}>
            <option value="">Auto (last reader that saw the tag)</option>
            {fac.readers.map(r => <option key={r.id} value={r.id}>{r.name}</option>)}
          </select>
        </Field>
        <div style={{display: 'flex', gap: 8}}>
          <button className="btn btn-primary" onClick={write}>Write & verify</button>
          <button className="btn btn-success" onClick={read}>Read memory</button>
        </div>
        <Result msg={msg}/>
      </div>
    </Section>
  );
}

function GatesPage() {
  const {activity} = useContext(Live);
  const gates = useApi('/gates', 5000) || [];
  return (
    <Section title="Gates">
      <div className="g3" style={{marginBottom: 14}}>
        {gates.map(g => (
          <div key={g.id} className="card">
            <div style={{display: 'flex', justifyContent: 'space-between'}}>
              <div className="card-title">{g.name}</div>
              <span className="badge badge-blue">{g.direction}</span>
            </div>
            <div className="ts" style={{marginTop: 6}}>reader {g.reader}{g.antenna ? ` / ${g.antenna}` : ''}{g.alert_unless_checked_out ? ' · alerts if not checked out' : ''}</div>
            <div style={{fontSize: 12, marginTop: 8}}>{g.last_event ? `${g.last_event.detail} (${ago(g.last_event.timestamp)} ago)` : 'No passes yet'}</div>
          </div>
        ))}
      </div>
      <div className="card"><div className="card-title" style={{marginBottom: 10}}>Gate events</div>
        <ActivityFeed items={activity.filter(a => a.kind.startsWith('gate_'))} limit={100}/></div>
    </Section>
  );
}

function History() {
  const hist = useApi('/history?hours=24', 10000) || [];
  const perf = useApi('/reports/reader-performance', 10000) || [];
  return (
    <Section title="History & reports">
      <div className="card" style={{marginBottom: 14}}>
        <div className="card-hdr"><div className="card-title">Zone transitions — last 24h</div><span className="ts">{hist.length} movements</span></div>
        <table>
          <thead><tr><th>EPC</th><th>From</th><th>To</th><th>RSSI</th><th>Time</th></tr></thead>
          <tbody>
            {hist.slice(0, 60).map(r => (
              <tr key={r.id}>
                <td><span className="epc">{fmtEpc(r.epc)}</span></td>
                <td style={{fontSize: 11, color: 'var(--text3)'}}>{r.from_zone || 'first seen'}</td>
                <td><ZoneBadge zone={r.to_zone}/></td>
                <td>{r.rssi_dbm?.toFixed(1)} dBm</td>
                <td className="ts">{fmtDate(r.timestamp)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="card">
        <div className="card-title" style={{marginBottom: 12}}>Reader performance — last 24h</div>
        <table>
          <thead><tr><th>Reader</th><th>Reads</th><th>Unique tags</th><th>Avg RSSI</th><th>Min</th><th>Max</th></tr></thead>
          <tbody>
            {perf.map(r => (
              <tr key={r.reader_id}>
                <td style={{fontFamily: 'monospace', fontSize: 11}}>{r.reader_id}</td>
                <td>{r.total_reads?.toLocaleString()}</td>
                <td>{r.unique_tags}</td>
                <td><RSSIBar rssi={r.avg_rssi}/></td>
                <td style={{fontSize: 11, color: 'var(--red)'}}>{r.min_rssi?.toFixed(1)}</td>
                <td style={{fontSize: 11, color: 'var(--green)'}}>{r.max_rssi?.toFixed(1)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Section>
  );
}

function SystemHealth() {
  const readers = useApi('/readers', 5000) || [];
  const events = useApi('/events?limit=100', 10000) || [];
  return (
    <Section title="System">
      <div className="g3" style={{marginBottom: 14}}>
        {readers.map(r => (
          <div key={r.id} style={{background: 'var(--bg1)', border: '1px solid var(--border)', borderRadius: 7, padding: 14, opacity: r.active ? 1 : 0.5}}>
            <div style={{display: 'flex', justifyContent: 'space-between', marginBottom: 8}}>
              <div><div style={{fontWeight: 700, fontSize: 13}}>{r.name}</div><div className="ts">{r.id} · {r.type}</div></div>
              <span className={`badge ${!r.active ? 'badge-gray' : r.online ? 'badge-green' : 'badge-red'}`}>{!r.active ? 'Disabled' : r.online ? 'Online' : 'Offline'}</span>
            </div>
            <div className="ts">Zone: {r.zone} · heartbeat {ago(r.last_seen)} ago</div>
          </div>
        ))}
      </div>
      <div className="card">
        <div className="card-title" style={{marginBottom: 10}}>System event log</div>
        <div style={{maxHeight: 400, overflowY: 'auto'}}>
          {events.map(e => (
            <div key={e.id} className="log-line">
              <span className="log-ts">{fmtTime(e.timestamp)}</span>
              <span className="log-src">{e.source || 'system'}</span>
              <span className={`badge badge-sm ${e.level === 'ERROR' ? 'badge-red' : e.level === 'WARN' ? 'badge-amber' : 'badge-green'}`} style={{marginRight: 8, fontSize: 9}}>{e.level}</span>
              <span style={{color: 'var(--text2)'}}>{e.message}</span>
            </div>
          ))}
          {!events.length && <div className="empty">No events recorded</div>}
        </div>
      </div>
    </Section>
  );
}

const PAGES = [
  {id: 'live', label: 'Live', comp: LiveDashboard},
  {id: 'map', label: 'Map', comp: MapPage},
  {id: 'gates', label: 'Gates', comp: GatesPage},
  {id: 'scan', label: 'Scan', comp: ScanPage},
  {id: 'assets', label: 'Assets', comp: AssetSearch},
  {id: 'register', label: 'Register', comp: RegisterAsset},
  {id: 'print', label: 'Print', comp: PrintPage},
  {id: 'write', label: 'Tag writer', comp: TagWriter},
  {id: 'history', label: 'History', comp: History},
  {id: 'system', label: 'System', comp: SystemHealth},
];

function ApiKeyBox() {
  const [key, setKey] = useState(localStorage.getItem(KEY_STORE) || '');
  const save = v => { setKey(v); v ? localStorage.setItem(KEY_STORE, v) : localStorage.removeItem(KEY_STORE); };
  return <input type="password" aria-label="API key" placeholder="API key" value={key} onChange={e => save(e.target.value)}
                style={{width: 140, padding: '4px 8px', fontSize: 11}}/>;
}

function App() {
  const live = useLiveFeed();
  const [fac, setFac] = useState(null);
  const [err, setErr] = useState('');
  const [page, setPage] = useState(location.hash.slice(1) || 'live');
  useEffect(() => { get('/api/facility').then(f => { setFac(f); document.title = `${f.facility.name} — RFID Tracker`; }).catch(e => setErr(e.message)); }, []);
  useEffect(() => { location.hash = page; }, [page]);
  useEffect(() => {  // keep Back/Forward and typed #links in sync with the open tab
    const onHash = () => setPage(location.hash.slice(1) || 'live');
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);
  if (err) return <div className="main"><div className="empty">Cannot load /api/facility: {err}</div></div>;
  if (!fac) return <div className="main"><div className="empty">Loading…</div></div>;
  const Page = PAGES.find(p => p.id === page)?.comp || LiveDashboard;
  return (
    <Facility.Provider value={fac}>
      <Live.Provider value={live}>
        <nav className="nav">
          <div className="nav-brand"><div className="nav-brand-dot"/>{fac.facility.name}</div>
          {PAGES.map(p => (
            <button key={p.id} className={`nav-tab${page === p.id ? ' active' : ''}`} onClick={() => setPage(p.id)}>{p.label}</button>
          ))}
          <a href="/facility-map" target="_blank" className="nav-tab" style={{textDecoration: 'none'}}>Full-screen map</a>
          <div className="nav-spacer"/>
          {fac.auth_required && <ApiKeyBox/>}
          <div style={{display: 'flex', alignItems: 'center', gap: 6, fontSize: 11, marginLeft: 10, color: live.connected ? 'var(--green)' : 'var(--text3)'}}>
            <div className={`pulse${live.connected ? ' on' : ''}`} style={live.connected ? {} : {background: 'var(--text3)'}}/>
            {live.connected ? 'LIVE' : 'RECONNECTING'}
          </div>
        </nav>
        <div className="main"><Page/></div>
      </Live.Provider>
    </Facility.Provider>
  );
}

ReactDOM.createRoot(document.getElementById('root')).render(<App/>);
