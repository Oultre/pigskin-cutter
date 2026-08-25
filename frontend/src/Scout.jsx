import React, { useEffect, useMemo, useState } from 'react'
import { getScoutSheet, getTendencies, exportScout, patchPlay } from './api.js'

// The scouting room: the same plays the rest of the app cuts, read as a sheet and
// as tendencies. Nothing here creates plays -- it's the reporting side of the tag
// pass, the importers and alignment.

const DIMENSIONS = [
  ['down', 'Down'],
  ['distance', 'Distance'],
  ['hash', 'Hash'],
  ['off_form', 'Formation'],
  ['personnel', 'Personnel'],
  ['quarter', 'Quarter'],
  ['possession', 'Possession'],
]

// Columns a coach edits in place. The rest are read-only facts (times, source).
const EDITABLE = new Set([
  'down', 'distance', 'hash', 'personnel', 'off_form', 'play_type', 'result',
  'gain', 'yard_line', 'yard_side', 'possession', 'quarter', 'notes',
])

function secs(v) {
  if (v == null || v === '') return ''
  const n = Number(v)
  if (Number.isNaN(n)) return String(v)
  return `${Math.floor(n / 60)}:${String(Math.floor(n % 60)).padStart(2, '0')}`
}

// -- tendency dashboard ----------------------------------------------------

function Bar({ bucket }) {
  const { run_pct: run, pass_pct: pass } = bucket
  return (
    <div className="tend-row">
      <div className="tend-label">{bucket.value}</div>
      <div className="tend-bar" title={`${bucket.run} run / ${bucket.pass} pass`}>
        {run > 0 && <div className="tend-run" style={{ width: run + '%' }}>{run >= 12 ? run + '%' : ''}</div>}
        {pass > 0 && <div className="tend-pass" style={{ width: pass + '%' }}>{pass >= 12 ? pass + '%' : ''}</div>}
      </div>
      <div className="tend-n">{bucket.total}</div>
    </div>
  )
}

function Tendencies({ film }) {
  const [dim, setDim] = useState('down')
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let live = true
    setBusy(true); setError('')
    getTendencies(dim, film)
      .then((d) => { if (live) setData(d) })
      .catch((e) => { if (live) { setError(e.message); setData(null) } })
      .finally(() => { if (live) setBusy(false) })
    return () => { live = false }
  }, [dim, film])

  return (
    <div>
      <div className="presets" style={{ marginBottom: 12 }}>
        {DIMENSIONS.map(([k, label]) => (
          <span key={k} className={'chip' + (dim === k ? ' on' : '')} onClick={() => setDim(k)}>{label}</span>
        ))}
      </div>
      {error && <div className="error" style={{ maxWidth: 720 }}>{error}</div>}
      {busy && !data && <div className="hint2">Reading your logs…</div>}

      {data && data.plays === 0 && (
        <div className="hint2" style={{ maxWidth: 640 }}>
          Nothing to read yet. Tendencies come from plays tagged <b>run</b> or <b>pass</b> — tag a
          game by hand, or import a play-by-play, and they'll fill in here.
        </div>
      )}

      {data && data.plays > 0 && (
        <>
          <div className="tend-overall">
            <div><b>{data.plays}</b> scrimmage plays</div>
            <div className="tend-bar big">
              <div className="tend-run" style={{ width: data.run_pct + '%' }}>{data.run_pct}% run</div>
              <div className="tend-pass" style={{ width: data.pass_pct + '%' }}>{data.pass_pct}% pass</div>
            </div>
          </div>
          <div className="tend-table">
            <div className="tend-row head">
              <div className="tend-label">{(DIMENSIONS.find((d) => d[0] === dim) || [])[1]}</div>
              <div className="tend-bar-head">run / pass</div>
              <div className="tend-n">plays</div>
            </div>
            {data.buckets.map((b) => <Bar key={b.value} bucket={b} />)}
          </div>
          <div className="hint2" style={{ marginTop: 10 }}>
            Kicks, punts and penalties are left out — they say nothing about what an offense likes to call.
          </div>
        </>
      )}
    </div>
  )
}

// -- scout sheet -----------------------------------------------------------

function Sheet({ film, flash }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [sort, setSort] = useState({ col: null, dir: 1 })
  const [edit, setEdit] = useState(null)        // {id, col}
  const [saving, setSaving] = useState(false)

  const load = () => {
    setError('')
    getScoutSheet(film).then(setData).catch((e) => setError(e.message))
  }
  useEffect(load, [film])

  const rows = useMemo(() => {
    if (!data) return []
    if (!sort.col) return data.rows
    const c = sort.col
    return [...data.rows].sort((a, b) => {
      const x = a[c] ?? '', y = b[c] ?? ''
      const nx = Number(x), ny = Number(y)
      const both = x !== '' && y !== '' && !Number.isNaN(nx) && !Number.isNaN(ny)
      return (both ? nx - ny : String(x).localeCompare(String(y))) * sort.dir
    })
  }, [data, sort])

  const clickHead = (c) =>
    setSort((s) => (s.col === c ? { col: c, dir: -s.dir } : { col: c, dir: 1 }))

  const commit = async (row, col, value) => {
    setEdit(null)
    if (String(row[col] ?? '') === String(value)) return
    setSaving(true)
    try {
      await patchPlay(row.id, { tags: { [col]: value } })
      setData((d) => ({
        ...d,
        rows: d.rows.map((r) => (r.id === row.id ? { ...r, [col]: value } : r)),
      }))
    } catch (e) { setError(e.message) } finally { setSaving(false) }
  }

  const doExport = async (format) => {
    try {
      const r = await exportScout({ film_id: film || null, format })
      flash(`Wrote ${r.rows} rows to ${r.path}`)
    } catch (e) { setError(e.message) }
  }

  if (error && !data) return <div className="error" style={{ maxWidth: 720 }}>{error}</div>
  if (!data) return <div className="hint2">Loading…</div>
  if (!data.count) {
    return (
      <div className="hint2" style={{ maxWidth: 640 }}>
        No plays yet. Tag a game by hand, import a play-by-play in Data Grab, or run Auto Detect —
        every play you log shows up here.
      </div>
    )
  }

  return (
    <>
      <div className="row" style={{ gap: 8, marginBottom: 10, alignItems: 'center' }}>
        <button className="btn" onClick={() => doExport('csv')}>Export CSV</button>
        <button className="btn" onClick={() => doExport('xlsx')}>Export Excel</button>
        <span className="hint2" style={{ marginLeft: 4 }}>
          {data.count} plays · {data.columns.length} columns · click a cell to edit{saving ? ' · saving…' : ''}
        </span>
      </div>
      {error && <div className="error" style={{ maxWidth: 720 }}>{error}</div>}
      <div className="sheet-wrap">
        <table className="sheet">
          <thead>
            <tr>
              {data.columns.map((c) => (
                <th key={c} onClick={() => clickHead(c)} title="Sort by this column">
                  {c}{sort.col === c ? (sort.dir > 0 ? ' ▲' : ' ▼') : ''}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                {data.columns.map((c) => {
                  const editing = edit && edit.id === r.id && edit.col === c
                  const value = c === 't_start' || c === 't_end' ? secs(r[c]) : (r[c] ?? '')
                  return (
                    <td key={c}
                      className={EDITABLE.has(c) ? 'ed' : ''}
                      onClick={() => EDITABLE.has(c) && !editing && setEdit({ id: r.id, col: c })}>
                      {editing ? (
                        <input autoFocus className="cell-inp" defaultValue={r[c] ?? ''}
                          onBlur={(e) => commit(r, c, e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') e.target.blur()
                            if (e.key === 'Escape') setEdit(null)
                          }} />
                      ) : String(value)}
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  )
}

// -- screen ----------------------------------------------------------------

export default function Scout({ films, filmId, flash, nav }) {
  const [tab, setTab] = useState('sheet')
  const [film, setFilm] = useState(filmId || '')

  return (
    <div className="screen">
      <div className="scr-bar">
        <span className="back" onClick={() => nav('home')}>‹ Home</span>
        <h2>Scout Room <span className="count">· sheet &amp; tendencies</span></h2>
      </div>

      <div className="row" style={{ gap: 10, marginBottom: 14, alignItems: 'center', flexWrap: 'wrap' }}>
        <div className="presets" style={{ margin: 0 }}>
          <span className={'chip' + (tab === 'sheet' ? ' on' : '')} onClick={() => setTab('sheet')}>Scout sheet</span>
          <span className={'chip' + (tab === 'tend' ? ' on' : '')} onClick={() => setTab('tend')}>Tendencies</span>
        </div>
        <select className="inp" style={{ maxWidth: 260 }} value={film} onChange={(e) => setFilm(e.target.value)}>
          <option value="">all films</option>
          {films.map((f) => <option key={f.id} value={f.id}>{f.label || f.path}</option>)}
        </select>
      </div>

      {tab === 'sheet'
        ? <Sheet film={film} flash={flash} />
        : <Tendencies film={film} />}
    </div>
  )
}
