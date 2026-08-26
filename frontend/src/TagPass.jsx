import React, { useEffect, useRef, useState } from 'react'
import { streamUrl, chartPlay, deletePlay, getConfig } from './api.js'
import { PAD_LABELS, applyScrub, padKind, scrubRate, useGamepad } from './gamepad.js'
import { NUMERIC, Suggest, choicesFor, isClosed, useVocab } from './vocab.jsx'

function fmt(t) {
  if (t === null || t === undefined) return '—'
  const s = Math.max(0, t)
  const m = Math.floor(s / 60)
  const sec = s % 60
  return `${m}:${sec.toFixed(1).padStart(4, '0')}`
}

// Fields captured per play. down/hash have quick-keys; the rest are typed.
const FIELD_KEYS = ['down', 'distance', 'hash', 'personnel', 'off_form', 'play_type']

export default function TagPass({ films, onTagged }) {
  const vocab = useVocab()
  const [filmId, setFilmId] = useState(films[0]?.id ? String(films[0].id) : '')
  const [markIn, setMarkIn] = useState(null)
  const [markOut, setMarkOut] = useState(null)
  const [fields, setFields] = useState({})
  const [count, setCount] = useState(0)
  const [msg, setMsg] = useState('Pick a film and start marking plays.')
  const [tagFields, setTagFields] = useState(['distance', 'personnel', 'off_form', 'play_type'])
  const [shot, setShot] = useState(null)        // last frame grab {url, name}
  const [filled, setFilled] = useState('')      // what Chart Play worked out
  const [shooting, setShooting] = useState(false)
  const [scrub, setScrub] = useState(0)         // live scrub rate, for the readout
  const scrubRef = useRef(0)
  const setScrubbing = (r) => { scrubRef.current = r; setScrub(r) }

  useEffect(() => {
    getConfig().then((c) => { if (Array.isArray(c.tag_fields) && c.tag_fields.length) setTagFields(c.tag_fields) }).catch(() => {})
  }, [])

  const videoRef = useRef(null)
  const lastIdRef = useRef(null)
  // mirror latest state so the (once-bound) keyboard/gamepad loops read fresh values
  const s = useRef({})
  s.current = { markIn, markOut, fields, filmId }

  const fps = films.find((f) => String(f.id) === String(filmId))?.fps || 30

  const flash = (m) => setMsg(m)
  const setField = (k, v) => setFields((f) => ({ ...f, [k]: v }))
  const seek = (d) => {
    const v = videoRef.current
    if (v) v.currentTime = Math.max(0, Math.min(v.duration || 1e9, v.currentTime + d))
  }
  const togglePlay = () => { const v = videoRef.current; if (v) (v.paused ? v.play() : v.pause()) }
  const doIn = () => { const v = videoRef.current; if (v) { setMarkIn(v.currentTime); flash('in @ ' + fmt(v.currentTime)) } }
  const doOut = () => { const v = videoRef.current; if (v) { setMarkOut(v.currentTime); flash('out @ ' + fmt(v.currentTime)) } }
  const clearMarks = () => { setMarkIn(null); setMarkOut(null); setFields({}); flash('cleared') }
  const bumpDown = (d) => setFields((f) => {
    const nx = Math.min(4, Math.max(1, (Number(f.down) || 0) + d))
    return { ...f, down: String(nx) }
  })

  // Chart Play: one action. Creates the row from the marked in/out, carries the
  // context forward, works out the new down & distance, and grabs the frame —
  // so a coach confirms what was filled in rather than typing it every snap.
  const chart = async () => {
    const { markIn: mi, markOut: mo, fields: fl, filmId: fid } = s.current
    if (!fid) { flash('pick a film first'); return }
    if (mi == null || mo == null || mo <= mi) { flash('need in < out'); return }
    const tags = Object.fromEntries(Object.entries(fl).filter(([, v]) => v !== '' && v != null))
    setShooting(true)
    try {
      const r = await chartPlay({
        film_id: Number(fid), t_start: mi, t_end: mo, tags, snapshot: true,
      })
      lastIdRef.current = r.play.id
      setShot(r.snapshot)
      setFilled(r.filled)
      setCount((c) => c + 1); setMarkIn(null); setMarkOut(null); setFields({})
      const v = videoRef.current; if (v) v.currentTime = mo
      flash(`charted play #${r.play.play_no} — ${r.filled}`)
      onTagged && onTagged()
    } catch (e) { flash(e.message) } finally { setShooting(false) }
  }

  const undo = async () => {
    if (!lastIdRef.current) { flash('nothing to undo'); return }
    try {
      await deletePlay(lastIdRef.current)
      lastIdRef.current = null; setCount((c) => Math.max(0, c - 1)); flash('undid last play')
      onTagged && onTagged()
    } catch (e) { flash(e.message) }
  }

  // keyboard (bound once; handlers read refs / functional setState so stay fresh)
  useEffect(() => {
    // Browsers repeat keydown while a key is held; count the repeats to ramp the
    // step size, and reset the moment the key comes up.
    let held = 0
    const MAX_STEP = 20
    const heldStep = (e) => {
      const base = e.shiftKey ? 5 : 1
      held = e.repeat ? held + 1 : 0
      return Math.min(base * (1 + held * 0.35), MAX_STEP)
    }
    const onUp = (e) => { if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') held = 0 }
    const onKey = (e) => {
      const t = e.target
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT')) return
      const k = e.key
      if (k === ' ') { e.preventDefault(); togglePlay() }
      // Holding an arrow ramps up: a tap still steps 1s, but leaning on it
      // accelerates so you can cross a quarter without hammering the key. No new
      // bindings, so nothing collides with the L/M/R hash keys.
      else if (k === 'ArrowLeft') { e.preventDefault(); seek(-heldStep(e)) }
      else if (k === 'ArrowRight') { e.preventDefault(); seek(heldStep(e)) }
      else if (k === ',') seek(-1 / fps)
      else if (k === '.') seek(1 / fps)
      else if (k === 'i' || k === 'I') doIn()
      else if (k === 'o' || k === 'O') doOut()
      else if (k === '1' || k === '2' || k === '3' || k === '4') setField('down', k)
      else if (k === 'l' || k === 'L') setField('hash', 'L')
      else if (k === 'm' || k === 'M') setField('hash', 'M')
      else if (k === 'r' || k === 'R') setField('hash', 'R')
      else if (k === 'Enter') { e.preventDefault(); chart() }
      else if (k === 'z' || k === 'Z') undo()
      else if (k === 'c' || k === 'C') chart()
      else if (k === 'Escape') clearMarks()
    }
    window.addEventListener('keydown', onKey)
    window.addEventListener('keyup', onUp)
    return () => {
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('keyup', onUp)
    }
  }, [fps])

  // gamepad — same button → action mapping as before, via the shared poller
  const pad = useGamepad({
    A: doIn, B: doOut, X: chart, Y: clearMarks,
    LB: () => seek(-1), RB: () => seek(1),
    RT: chart,
    START: togglePlay, BACK: undo,
    DUP: () => bumpDown(1), DDOWN: () => bumpDown(-1),
    DLEFT: () => seek(-5), DRIGHT: () => seek(5),
  }, (gp, dt) => {
    const rate = scrubRate(gp)
    if (rate && applyScrub(videoRef.current, rate, dt)) setScrubbing(rate)
    else if (!rate && scrubRef.current) setScrubbing(0)
  })

  const pendingDur = (markIn != null && markOut != null) ? Math.max(0, markOut - markIn) : null

  return (
    <div className="tag-view">
      <div className="tag-main">
        <div className="tag-bar">
          <select value={filmId} onChange={(e) => { setFilmId(e.target.value); clearMarks() }}>
            <option value="">select film…</option>
            {films.map((f) => <option key={f.id} value={f.id}>{f.label || f.path}</option>)}
          </select>
          <span className="tag-count">{count} tagged this pass</span>
          <span className={'pad ' + (pad ? 'on' : '')}>{pad ? `🎮 ${PAD_LABELS[padKind(pad)].name} ✓` : '🎮 press a button to connect'}</span>
        </div>
        {filmId
          ? <video key={filmId} ref={videoRef} src={streamUrl(filmId)} controls preload="metadata" />
          : <div className="tag-empty">Select a film to begin.</div>}
        <div className="tag-msg">{msg}</div>
      </div>

      <div className="tag-side">
        <div className="marks">
          <div><span>in</span><b>{fmt(markIn)}</b><button onClick={doIn}>set (I)</button></div>
          <div><span>out</span><b>{fmt(markOut)}</b><button onClick={doOut}>set (O)</button></div>
          <div><span>clip</span><b>{pendingDur != null ? pendingDur.toFixed(1) + 's' : '—'}</b></div>
        </div>

        <div className="chart">
          <div className="frow">
            <label>down</label>
            <div className="downs">
              {[1, 2, 3, 4].map((n) => (
                <button key={n} className={fields.down === String(n) ? 'sel' : ''}
                  onClick={() => setField('down', String(n))}>{n}</button>
              ))}
            </div>
          </div>
          <div className="frow">
            <label>hash</label>
            <div className="downs">
              {['L', 'M', 'R'].map((h) => (
                <button key={h} className={fields.hash === h ? 'sel' : ''}
                  onClick={() => setField('hash', h)}>{h}</button>
              ))}
            </div>
          </div>
          {tagFields.filter((f) => f !== 'down' && f !== 'hash').map((f) => (
            <div className="frow" key={f}>
              <label>{f.replace(/_/g, ' ')}</label>
              {isClosed(f, vocab) ? (
                // Buttons, not a text box: tendencies only count a snap as run or
                // pass on an exact match, so a typed "rush" would vanish from them.
                <div className="downs wrap">
                  {choicesFor(f, vocab).map((c) => (
                    <button key={c} className={fields[f] === c ? 'sel' : ''}
                      onClick={() => setField(f, fields[f] === c ? '' : c)}>{c}</button>
                  ))}
                </div>
              ) : (
                <>
                  <input value={fields[f] || ''} list={NUMERIC.has(f) ? undefined : 'vocab-' + f}
                    onChange={(e) => setField(f, e.target.value)} />
                  {!NUMERIC.has(f) && <Suggest field={f} vocab={vocab} />}
                </>
              )}
            </div>
          ))}
        </div>

        {scrub !== 0 && (
          <div className="scrub-live">
            {scrub < 0 ? '◀◀' : '▶▶'} {Math.abs(scrub) < 1
              ? 'creeping'
              : `${Math.abs(scrub).toFixed(1)}× scrub`}
          </div>
        )}
        <div className="tag-actions">
          <button className="primary" onClick={chart} disabled={shooting}>
            {shooting ? 'Charting…' : 'Chart Play (C or Enter)'}
          </button>
          <button onClick={undo}>Undo (Z)</button>
          <button onClick={clearMarks}>Clear (Esc)</button>
        </div>
        {filled && (
          <div className="filled">
            <b>Filled in for you:</b> {filled}
            <div className="hint2">These are worked out from the last play, so they show as
              guesses until you confirm or change them.</div>
          </div>
        )}
        {shot && (
          <div className="shot">
            <img src={shot.url} alt="frame from the charted play" />
            <div className="hint2">Frame saved to your library’s <b>snapshots</b> folder.</div>
          </div>
        )}

        {pad && (() => {
          const L = PAD_LABELS[padKind(pad)]
          const rows = [
            [L.A, 'Mark start'], [L.B, 'Mark end'],
            [L.X, 'Chart Play'], [L.Y, 'Clear marks'],
            [`${L.LB} / ${L.RB}`, 'Seek 1s'], ['D-pad ← →', 'Seek 5s'],
            ['D-pad ↑ ↓', 'Set down'], [L.RT, 'Chart Play'],
            ['Left stick', 'Scrub — lean for slow, push for fast'],
            [L.LT, 'Hold while scrubbing to fly'],
            [L.START, 'Play / pause'], [L.BACK, 'Undo'],
          ]
          return (
            <div className="pad-legend">
              <div className="pad-legend-head">🎮 {L.name} controller</div>
              <div className="pad-legend-grid">
                {rows.map(([btn, act]) => (
                  <div className="pad-legend-row" key={act}>
                    <span className="pad-btn">{btn}</span>
                    <span className="pad-act">{act}</span>
                  </div>
                ))}
              </div>
            </div>
          )
        })()}

        <details className="legend">
          <summary>Keyboard shortcuts</summary>
          <div>Space play/pause · ←/→ seek 1s (Shift 5s) · ,/. frame</div>
          <div>I mark in · O mark out · 1–4 down · L/M/R hash · C chart play</div>
          <div>Enter or C chart play · Z undo · Esc clear</div>
        </details>
      </div>
    </div>
  )
}
