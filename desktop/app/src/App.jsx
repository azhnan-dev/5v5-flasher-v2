import React, { useEffect, useRef, useState } from 'react'
import { api } from './lib/api.js'

function Badge({ status, text }) {
  const s = (status || '').toLowerCase()
  let cls = 'badge'
  if (['ok','success','up','connected','ready'].some(x=>s.includes(x))) cls += ' ok'
  else if (['warn','warning','stopped','dry'].some(x=>s.includes(x))) cls += ' warn'
  else if (['fail','error','down','disconnected'].some(x=>s.includes(x))) cls += ' err'
  return <span className={cls}>{text || status || '-'}</span>
}

function usePoll(fn, ms, enabled=true) {
  useEffect(() => {
    if (!enabled) return
    let alive = true
    const run = async () => { try { await fn() } catch {} }
    run()
    const t = setInterval(() => { if (alive) run() }, ms)
    return () => { alive = false; clearInterval(t) }
  }, [ms, enabled])
}

function LogBox({ lines }) {
  const ref = useRef(null)
  useEffect(() => { if (ref.current) ref.current.scrollTop = ref.current.scrollHeight }, [lines])
  return (
    <div className="logbox" ref={ref}>
      {lines.map((l, i) => (
        <div key={i} className={`logline ${l.level ? 'log-'+l.level : ''}`}>
          <span className="muted">[{l.ts || ''}]</span> {l.level ? `[${l.level}] ` : ''}{l.message}
        </div>
      ))}
      {!lines.length && <div className="muted">Belum ada log.</div>}
    </div>
  )
}

function NetworkPanel({ compact=false }) {
  const [data, setData] = useState(null)
  const [err, setErr] = useState(null)
  const load = async () => { try { setData(await api.network()); setErr(null) } catch(e){ setErr(e.message) } }
  usePoll(load, 5000, true)
  return (
    <div className="card">
      <div className="toolbar"><h3>Koneksi Jaringan / Ethernet</h3><button className="secondary" onClick={load}>Refresh</button></div>
      {err && <div className="error-text">Gagal memuat: {err}</div>}
      {!data && !err && <div className="muted">Memuat...</div>}
      {data && (
        <>
          <div className="row" style={{marginBottom:8}}>
            <Badge status={data.ethernet_connected ? 'ok':'error'} text={data.ethernet_connected ? 'Ethernet terhubung' : 'Ethernet tidak terhubung'} />
            <Badge status={data.any_modem_subnet_ip ? 'ok':'warning'} text={data.any_modem_subnet_ip ? 'IP subnet modem ada' : 'Tidak ada IP subnet modem'} />
            <Badge status={data.modem_network_ready ? 'ok':'warning'} text={data.modem_network_ready ? 'Siap ke modem' : 'Belum siap ke modem'} />
            {data.modem_hosts_detected?.length ? <Badge status="ok" text={`Modem: ${data.modem_hosts_detected.join(', ')}`} /> : null}
          </div>
          {!data.modem_network_ready && <div className="banner yellow small">Pastikan kabel LAN/USB-LAN terhubung dan PC punya IP 192.168.18.x / 192.168.100.x.</div>}
          {!compact && (
            <table>
              <thead><tr><th>Interface</th><th>Jenis</th><th>Link</th><th>IP</th><th>Speed</th><th>Subnet Modem</th></tr></thead>
              <tbody>
                {(data.interfaces||[]).map(it => (
                  <tr key={it.name}>
                    <td>{it.name}{it.mac ? <div className="small muted">{it.mac}</div>:null}</td>
                    <td>{it.kind}</td>
                    <td><Badge status={it.is_up?'ok':'error'} text={it.is_up?'up':'down'} /></td>
                    <td>{(it.ipv4&&it.ipv4.length)? it.ipv4.join(', ') : <span className="muted">-</span>}</td>
                    <td>{it.speed_mbps ? `${it.speed_mbps} Mbps` : <span className="muted">-</span>}</td>
                    <td><Badge status={it.has_modem_subnet_ip?'ok':'-'} text={it.has_modem_subnet_ip?'ya':'tidak'} /></td>
                  </tr>
                ))}
                {(!data.interfaces || !data.interfaces.length) && <tr><td colSpan="6" className="muted">Tidak ada interface terdeteksi.</td></tr>}
              </tbody>
            </table>
          )}
        </>
      )}
    </div>
  )
}

function FileInput({ label, value, onChange, filters, hint }) {
  const pick = async () => {
    if (window.desktop?.selectFile) {
      const p = await window.desktop.selectFile({ filters })
      if (p) onChange(p)
    } else {
      const p = prompt('Masukkan path file:', value || '')
      if (p) onChange(p)
    }
  }
  return (
    <div className="field">
      <label>{label}</label>
      <div className="row">
        <input className="full flex1" value={value || ''} onChange={e=>onChange(e.target.value)} placeholder="(kosong = pakai file default dari repo/flasher)" />
        <button className="secondary" onClick={pick}>Pilih</button>
      </div>
      {hint ? <div className="small muted">{hint}</div> : null}
    </div>
  )
}

function useJobRunner() {
  const [jobId, setJobId] = useState(null)
  const [status, setStatus] = useState('idle')
  const [logs, setLogs] = useState([])
  const [result, setResult] = useState(null)
  const esRef = useRef(null)

  const append = (entry) => setLogs(l => [...l.slice(-2000), entry])
  const reset = () => { setLogs([]); setResult(null); setStatus('idle'); setJobId(null) }
  const stopStream = () => { if (esRef.current) { esRef.current.close(); esRef.current = null } }
  useEffect(() => () => stopStream(), [])

  const start = async (action, params={}, type) => {
    stopStream(); reset()
    setStatus('starting')
    try {
      const res = await api.createJob(action, params, type)
      setJobId(res.job_id)
      setStatus('running')
      append({ ts: new Date().toLocaleTimeString(), level: 'INFO', message: `Job dimulai: ${action} (${res.job_id})` })
      const es = new EventSource(api.streamUrl(res.job_id))
      esRef.current = es
      es.onmessage = (ev) => {
        try {
          const data = JSON.parse(ev.data)
          if (data.type === 'log') append({ ts: data.ts?.slice(11,19), level: data.level, message: data.message })
          else if (data.type === 'step') append({ ts: data.ts?.slice(11,19), level: 'STEP', message: `STEP ${data.step}/${data.total} ${data.title||''}` })
          else if (data.type === 'spinner') append({ ts: data.ts?.slice(11,19), level: 'INFO', message: `${data.state==='start'?'…':'✓'} ${data.message}` })
          else if (data.type === 'alert') (data.lines||[]).forEach(m => append({ ts: data.ts?.slice(11,19), level: data.color==='red'?'ERR':data.color==='yellow'?'WARN':'INFO', message: `[${data.title||'INFO'}] ${m}` }))
          else if (data.type === 'result_banner') append({ ts: data.ts?.slice(11,19), level: data.status==='ok'?'OK':'ERR', message: `${data.status==='ok'?'BERHASIL':'GAGAL'} ${data.serial||''} ${data.note||data.extra||''}` })
          else if (data.type === 'run_result') { append({ ts: data.ts?.slice(11,19), level: data.result?.status==='ok'?'OK':data.result?.status==='failed'?'ERR':'WARN', message: `Hasil modem #${data.result?.index||''} SN ${data.result?.serial_short||'?'}: ${data.result?.status} - ${data.result?.note||''}` }) }
          else if (data.type === 'batch_state') append({ ts: data.ts?.slice(11,19), level: 'INFO', message: `Batch: ${data.state}${data.index?` (modem #${data.index})`:''}${data.serial?` SN ${data.serial}`:''}` })
          else if (data.type === 'error') { append({ ts: data.ts?.slice(11,19), level: 'ERR', message: data.message || 'Error' }); setStatus('failed') }
          else if (data.type === 'result') { setResult(data.result) }
          else if (data.type === 'status') { if (data.status) setStatus(data.status) }
          if (data.type === 'end') { if (data.status) setStatus(data.status); stopStream() }
        } catch {}
      }
      es.onerror = () => { /* handled */ }
      return res.job_id
    } catch (e) {
      setStatus('failed')
      append({ ts: new Date().toLocaleTimeString(), level: 'ERR', message: e.message })
      return null
    }
  }

  const stop = async () => { if (jobId) try { await api.stopJob(jobId); append({ts:new Date().toLocaleTimeString(), level:'WARN', message:'Stop diminta...'}) } catch(e){ append({ts:new Date().toLocaleTimeString(), level:'ERR', message:e.message}) } }

  return { jobId, status, logs, result, start, stop, reset }
}

function basename(p) {
  if (!p) return ''
  return String(p).split(/[/\\]/).pop()
}

function BatchPage() {
  const [defaults, setDefaults] = useState({})
  const [host, setHost] = useState('auto')
  const [xml, setXml] = useState('')
  const [bin, setBin] = useState('')
  const [binR020, setBinR020] = useState('')
  const [binR022, setBinR022] = useState('')
  const [once, setOnce] = useState(false)
  const [dryRun, setDryRun] = useState(false)
  const [limit, setLimit] = useState(0)
  const [showAdv, setShowAdv] = useState(false)
  const job = useJobRunner()

  useEffect(() => { api.defaults().then(d => setDefaults(d || {})).catch(()=>{}) }, [])

  const start = () => job.start('batch', {
    ...(host && host !== 'auto' ? { host } : {}),
    ...(xml ? { xml } : {}),
    ...(bin ? { bin } : {}),
    ...(binR020 ? { bin_r020: binR020 } : {}),
    ...(binR022 ? { bin_r022: binR022 } : {}),
    once, dry_run: dryRun, limit: Number(limit) || 0,
  }, 'batch')

  const xmlLabel = xml ? basename(xml) : (defaults.default_xml ? `${basename(defaults.default_xml)} (default repo)` : 'default (auto)')
  const binLabel = bin ? basename(bin) : (defaults.default_bin ? `${basename(defaults.default_bin)} (default repo)` : 'default (auto/cari di flasher)')

  return (
    <div className="grid grid-2">
      <div className="grid" style={{alignContent:'start'}}>
        <NetworkPanel compact />
        <div className="card">
          <h3>Mode Batch (Utama)</h3>
          <div className="small muted" style={{marginBottom:8}}>
            Config & firmware otomatis memakai file bawaan/default dari folder <code>flasher/</code> repo (ikut saat app dibawa ke device lain). Ubah hanya jika perlu di <b>Opsi lanjutan</b>.
          </div>
          <div className="kv" style={{marginBottom:10}}>
            <div>Config</div><div className="small">{xmlLabel}</div>
            <div>Firmware</div><div className="small">{binLabel}</div>
            <div>Host</div><div className="small">{host === 'auto' ? 'auto (192.168.18.1 / 192.168.100.1)' : host}</div>
          </div>

          {dryRun && <div className="banner yellow">DRY-RUN aktif: hanya login + backup, modem tidak diubah.</div>}
          {!dryRun && <div className="banner red small">Mode batch akan MENGUBAH modem (config, flash, equipmode, set EPON). Gunakan Dry-run untuk uji aman.</div>}

          <div className="row" style={{marginTop:8, marginBottom:8}}>
            <label className="inline"><input type="checkbox" checked={dryRun} onChange={e=>setDryRun(e.target.checked)} /> Dry-run (aman)</label>
            <label className="inline"><input type="checkbox" checked={once} onChange={e=>setOnce(e.target.checked)} /> Sekali (1 modem)</label>
            <div className="inline small muted">Limit: <input type="number" value={limit} onChange={e=>setLimit(e.target.value)} style={{width:80, marginLeft:6}} /> <span>(0 = tanpa batas)</span></div>
          </div>

          <div className="row" style={{marginTop:4}}>
            <button onClick={start} disabled={job.status==='running'} style={{padding:'10px 18px'}}>Mulai Batch</button>
            <button className="danger" onClick={job.stop} disabled={job.status!=='running'}>Stop</button>
            <Badge status={job.status} />
            <button className="secondary" onClick={()=>setShowAdv(v=>!v)}>{showAdv ? 'Sembunyikan lanjutan' : 'Opsi lanjutan'}</button>
          </div>

          {showAdv && (
            <div style={{marginTop:12}}>
              <hr className="sep" />
              <div className="section-title">Opsi lanjutan (opsional) — override file bawaan</div>
              <div className="small muted" style={{marginBottom:8}}>Kosongkan untuk memakai file default dari repo/flasher. Ganti hanya jika perlu (mis. XML custom).</div>
              <div className="field" style={{maxWidth:320}}>
                <label>Host (auto/tertentu)</label>
                <input value={host} onChange={e=>setHost(e.target.value)} placeholder="auto" />
              </div>
              <FileInput label="Config XML (override)" value={xml} onChange={setXml} filters={[{name:'XML', extensions:['xml']},{name:'All',extensions:['*']}]} hint={defaults.default_xml ? `Default: ${defaults.default_xml}` : ''} />
              <FileInput label="Firmware default/fallback (override)" value={bin} onChange={setBin} filters={[{name:'BIN', extensions:['bin']},{name:'All',extensions:['*']}]} hint={defaults.default_bin ? `Default: ${defaults.default_bin}` : 'Taruh file .bin di folder flasher/ bila belum ada'} />
              <FileInput label="Firmware R020 (opsional)" value={binR020} onChange={setBinR020} filters={[{name:'BIN', extensions:['bin']}]} />
              <FileInput label="Firmware R022 (opsional)" value={binR022} onChange={setBinR022} filters={[{name:'BIN', extensions:['bin']}]} />
            </div>
          )}

          <div className="small muted" style={{marginTop:10}}>Alur: deteksi → login/identitas → backup → upload config → flash → equipmode → set EPON → verifikasi → minta cabut/colok. Stop kooperatif.</div>
        </div>
      </div>

      <div className="grid" style={{alignContent:'start'}}>
        <div className="card">
          <div className="toolbar"><h3>Log & Status</h3><div className="row"><Badge status={job.status} /><button className="secondary" onClick={job.reset}>Clear</button></div></div>
          {job.jobId && <div className="small muted" style={{marginBottom:6}}>Job: {job.jobId}</div>}
          <LogBox lines={job.logs} />
          {job.result && <><hr className="sep" /><div className="section-title">Ringkasan</div><div className="kv"><div>Diproses</div><div>{job.result.count ?? job.result.processed ?? '-'}</div><div>Status</div><div>{job.result.status}</div><div>Catatan</div><div>{job.result.note||'-'}</div></div></>}
        </div>
      </div>
    </div>
  )
}

function HistoryPage() {
  const [runs, setRuns] = useState([])
  const [q, setQ] = useState('')
  const [status, setStatus] = useState('')
  const [err, setErr] = useState(null)
  const [loading, setLoading] = useState(false)
  const load = async () => {
    setLoading(true)
    try {
      const qs = new URLSearchParams()
      if (q) qs.set('q', q)
      if (status) qs.set('status', status)
      const res = await api.history(qs.toString() ? `?${qs}` : '')
      setRuns(res.runs || [])
      setErr(null)
    } catch(e){ setErr(e.message) } finally { setLoading(false) }
  }
  useEffect(()=>{ load() }, [])
  const openBackup = async (p) => { if (!p) return; if (window.desktop?.showItem) await window.desktop.showItem(p); else alert(p) }
  return (
    <div className="card">
      <div className="toolbar"><h3>Histori</h3><div className="row"><button className="secondary" onClick={load} disabled={loading}>Refresh</button></div></div>
      <div className="row" style={{marginBottom:8}}>
        <input placeholder="Cari SN / model / host / catatan" value={q} onChange={e=>setQ(e.target.value)} style={{minWidth:320}} />
        <select value={status} onChange={e=>setStatus(e.target.value)}>
          <option value="">Semua status</option>
          {['ok','warning','failed','dry-run','stopped','started'].map(s=> <option key={s} value={s}>{s}</option>)}
        </select>
        <button onClick={load}>Filter</button>
      </div>
      {err && <div className="error-text">{err}</div>}
      <div className="small muted" style={{marginBottom:8}}>Histori lokal (SQLite) + kompatibel <code>backup/batch_log.csv</code>. Backup per serial di <code>backup/&lt;SERIAL&gt;/</code>.</div>
      <div style={{overflow:'auto'}}>
        <table>
          <thead><tr><th>Waktu</th><th>SN</th><th>Model</th><th>Host</th><th>SW Awal</th><th>SW Akhir</th><th>Mode</th><th>Status</th><th>Catatan</th><th>Backup</th></tr></thead>
          <tbody>
            {runs.map(r => (
              <tr key={r.id}>
                <td className="small">{r.time||'-'}</td>
                <td>{r.serial_short||r.serial||'-'}</td>
                <td>{r.model||'-'}</td>
                <td>{r.host||'-'}</td>
                <td className="small">{r.software||'-'}</td>
                <td className="small">{r.software_final || r.software_after_flash || '-'}</td>
                <td>{r.upport_mode||'-'}</td>
                <td><Badge status={r.status} /></td>
                <td className="small">{r.note||'-'}</td>
                <td className="small">{r.backup_path ? <button className="secondary" onClick={()=>openBackup(r.backup_path)}>Buka</button> : <span className="muted">-</span>}</td>
              </tr>
            ))}
            {!runs.length && <tr><td colSpan="10" className="muted">Belum ada histori.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function AdvancedPage() {
  const [defaults, setDefaults] = useState({})
  const [health, setHealth] = useState(null)
  const [host, setHost] = useState('auto')
  const [xml, setXml] = useState('')
  const [bin, setBin] = useState('')
  const [mode, setMode] = useState('epon')
  const [err, setErr] = useState(null)
  const job = useJobRunner()

  useEffect(() => { (async()=>{ try{ setHealth(await api.health()); const d = await api.defaults(); setDefaults(d||{});} catch(e){ setErr(e.message)} })() }, [])
  const p = (extra={}) => ({ ...(host!=='auto'?{host}:{ }), ...extra })

  return (
    <div className="grid grid-2">
      <div className="grid" style={{alignContent:'start'}}>
        <div className="card">
          <h3>Info & File Bawaan (Default Repo)</h3>
          {err && <div className="error-text">Backend: {err}</div>}
          <div className="small muted" style={{marginBottom:8}}>Aplikasi memakai file default dari folder <code>flasher/</code> di repo ini, jadi saat dibawa ke device lain file bawaan ikut. Ubah file di menu aksi lanjutan bila perlu.</div>
          <div className="kv">
            <div>Backend</div><div>{health ? <Badge status="ok" text="terhubung" /> : <Badge status="error" text="offline" />}</div>
            <div>Config default</div><div className="small">{defaults.default_xml || '(auto)'}</div>
            <div>Firmware default</div><div className="small">{defaults.default_bin || '(auto/cari di flasher/)'}</div>
            <div>Backup/Histori</div><div className="small">{defaults.backup_root || health?.backup || '-'}</div>
            <div>Host target</div><div>{(defaults.hosts||['192.168.18.1','192.168.100.1']).join(', ')}</div>
          </div>
        </div>

        <div className="card">
          <h3>Aksi Satuan (Lanjutan)</h3>
          <div className="banner yellow small">Aksi di sini dapat mengubah modem. Untuk penggunaan normal, cukup pakai <b>Batch</b>.</div>
          <div className="row" style={{marginBottom:8}}>
            <div className="field" style={{minWidth:220, marginBottom:0}}><label>Host</label><input value={host} onChange={e=>setHost(e.target.value)} /></div>
            <div className="field" style={{minWidth:160, marginBottom:0}}><label>Mode</label>
              <select value={mode} onChange={e=>setMode(e.target.value)}>
                {['epon','gpon','xpon','lan1','lan2','lan3','lan4'].map(m=> <option key={m} value={m}>{m}</option>)}
              </select>
            </div>
            <button onClick={() => job.start('detect', p())} disabled={job.status==='running'}>Detect</button>
          </div>
          <FileInput label="Config XML (opsional, override)" value={xml} onChange={setXml} filters={[{name:'XML', extensions:['xml']}]} />
          <FileInput label="Firmware BIN (opsional, override)" value={bin} onChange={setBin} filters={[{name:'BIN', extensions:['bin']}]} />
          <div className="row" style={{marginTop:8}}>
            <button className="secondary" disabled={job.status==='running'} onClick={()=>job.start('backup', p())}>Backup</button>
            <button className="secondary" disabled={job.status==='running'} onClick={()=>job.start('upload_xml', p({ ...(xml?{xml}:{}) }))}>Upload XML</button>
            <button className="secondary" disabled={job.status==='running'} onClick={()=>job.start('flash_web', p({ ...(bin?{bin}:{}) }))}>Flash Web</button>
            <button className="secondary" disabled={job.status==='running'} onClick={()=>job.start('equipmode', p())}>Equipmode</button>
            <button className="secondary" disabled={job.status==='running'} onClick={()=>job.start('epon', p({mode}))}>Set Mode (telnet)</button>
            <button className="secondary" disabled={job.status==='running'} onClick={()=>job.start('upport_web', p({mode: mode.startsWith('lan')?'lan':mode}))}>Set Mode (web)</button>
            <button className="secondary" disabled={job.status==='running'} onClick={()=>job.start('reboot', p())}>Reboot</button>
          </div>
          {job.result && job.result.devices && (
            <div style={{marginTop:8}}>
              {(job.result.devices||[]).map((d,i)=>(
                <div key={i} className="banner green">
                  <div className="kv"><div>Host</div><div>{d.host}</div><div>Model</div><div>{d.model||'-'}</div><div>Serial</div><div>{d.serial_short||d.serial||'-'}</div><div>Software</div><div>{d.software||'-'}</div><div>Mode</div><div>{d.upport_mode ?? '-'}</div></div>
                </div>
              ))}
              {!job.result.devices.length && <div className="warn-text">Tidak ada modem terdeteksi.</div>}
            </div>
          )}
        </div>
      </div>

      <div className="grid" style={{alignContent:'start'}}>
        <div className="card">
          <div className="toolbar"><h3>Log (Lanjutan)</h3><div className="row"><Badge status={job.status} /><button className="secondary" onClick={job.reset}>Clear</button></div></div>
          {job.jobId && <div className="small muted" style={{marginBottom:6}}>Job: {job.jobId}</div>}
          <LogBox lines={job.logs} />
          {job.result && !job.result.devices && <><hr className="sep" /><pre className="small" style={{whiteSpace:'pre-wrap'}}>{JSON.stringify(job.result, null, 2)}</pre></>}
        </div>
        <div className="card">
          <h3>Catatan</h3>
          <ul className="small muted">
            <li>Mode utama: <b>Batch</b> (colok-cabut). Aksi satuan di sini untuk kebutuhan khusus.</li>
            <li>File config/firmware default diambil dari repo (<code>flasher/</code>) sehingga ikut saat dipindah device.</li>
            <li>Firmware proprietary (.bin) mungkin perlu disediakan terpisah; taruh di <code>flasher/</code> atau pilih di opsi lanjutan.</li>
            <li>Histori & backup tersimpan lokal (SQLite + <code>backup/batch_log.csv</code> + <code>backup/&lt;SERIAL&gt;/</code>).</li>
          </ul>
        </div>
      </div>
    </div>
  )
}

const TABS = [
  { id: 'batch', label: 'Batch', comp: BatchPage },
  { id: 'history', label: 'Histori', comp: HistoryPage },
  { id: 'advanced', label: 'Lanjutan', comp: AdvancedPage },
]

export default function App() {
  const [tab, setTab] = useState('batch')
  const [backendOk, setBackendOk] = useState(null)
  useEffect(() => { api.health().then(()=>setBackendOk(true)).catch(()=>setBackendOk(false)) }, [])
  return (
    <div className="app">
      <div className="topbar">
        <div className="brand">5v5 Flasher Desktop <span className="muted small">(lokal)</span></div>
        <div className="row">
          <span className="small muted">Backend {api.base}</span>
          {backendOk===true && <Badge status="ok" text="online" />}
          {backendOk===false && <Badge status="error" text="offline" />}
        </div>
      </div>
      <div className="nav">
        {TABS.map(t => <button key={t.id} className={tab===t.id?'active':''} onClick={()=>setTab(t.id)}>{t.label}</button>)}
      </div>
      <div className="content">
        {backendOk===false && <div className="banner red">Backend belum terhubung. Jalankan: <code>cd desktop/backend && python -m uvicorn main:app --host 127.0.0.1 --port 8765</code></div>}
        {TABS.map(t => {
          const Comp = t.comp
          return (
            <div key={t.id} style={{ display: tab === t.id ? 'block' : 'none' }}>
              <Comp />
            </div>
          )
        })}
      </div>
    </div>
  )
}
