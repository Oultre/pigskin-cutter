// Shared gamepad plumbing for the Tag Pass and Clip Cutter screens.
//
// The browser reports Xbox and PlayStation pads on the same "standard" mapping,
// so the button *indices* are identical; only the face labels differ. We show
// PlayStation glyphs for a DualSense/DualShock (id reports "DualSense", Sony
// vendor 054c) and Xbox letters for everything else.
import { useEffect, useRef, useState } from 'react'

// Standard-mapping button indices.
export const BTN = { A: 0, B: 1, X: 2, Y: 3, LB: 4, RB: 5, LT: 6, RT: 7, BACK: 8, START: 9, DUP: 12, DDOWN: 13, DLEFT: 14, DRIGHT: 15 }

export const PAD_LABELS = {
  ps:   { A: '✕', B: '○', X: '▢', Y: '△', LB: 'L1', RB: 'R1', LT: 'L2', RT: 'R2', START: 'Options', BACK: 'Create', name: 'PlayStation' },
  xbox: { A: 'A', B: 'B', X: 'X', Y: 'Y', LB: 'LB', RB: 'RB', LT: 'LT', RT: 'RT', START: 'Start',   BACK: 'Back',   name: 'Xbox' },
}

export const padKind = (id) => (id && /dualsense|dualshock|playstation|sony|054c|0ce6|09cc/i.test(id)) ? 'ps' : 'xbox'
export const padLabels = (id) => PAD_LABELS[padKind(id)]

// Variable-speed scrubbing off the left stick.
//
// Fixed 1s/5s jumps are fine for getting near a play and useless for finding the
// exact snap. A stick gives a *rate*: barely off centre creeps frame by frame,
// full deflection flies through a quarter. The response is squared so the slow
// end -- where a coach actually works -- gets most of the stick's travel, and a
// dead zone keeps a resting thumb (or a worn stick) from drifting the film.
export const SCRUB = { dead: 0.18, maxRate: 24, turbo: 3 }

export function scrubRate(gp, { dead, maxRate, turbo } = SCRUB) {
  if (!gp || !gp.axes) return 0
  const x = gp.axes[0] || 0
  const mag = Math.abs(x)
  if (mag < dead) return 0
  const norm = (mag - dead) / (1 - dead)
  const boost = (gp.buttons[BTN.LT] && gp.buttons[BTN.LT].pressed) ? turbo : 1
  return Math.sign(x) * norm * norm * maxRate * boost   // seconds of film per second
}

/** Move a <video> by a scrub rate over `dt` seconds, clamped to the film. */
export function applyScrub(video, rate, dt) {
  if (!video || !rate || !dt) return false
  const dur = Number.isFinite(video.duration) ? video.duration : Infinity
  const next = Math.min(Math.max(video.currentTime + rate * dt, 0), dur)
  if (Math.abs(next - video.currentTime) < 1e-4) return false
  video.currentTime = next
  return true
}

// Poll gamepad 0 and fire a handler on each button's rising edge. `handlers` is
// { <BTN name>: fn }. The latest handlers are read via a ref so callbacks always
// see fresh component state without re-binding the loop. Returns the connected
// pad id (or null) so the caller can show a "connected" indicator and a legend.
export function useGamepad(handlers, onTick) {
  const [pad, setPad] = useState(null)
  const padRef = useRef(null)
  const hRef = useRef(handlers)
  const tRef = useRef(onTick)
  hRef.current = handlers
  tRef.current = onTick
  useEffect(() => {
    let raf
    let last = null
    const prev = {}
    const poll = (now) => {
      // Seconds since the last frame, so a scrub moves at the same speed whether
      // the display runs at 60Hz or 144. Clamped so a backgrounded tab that
      // resumes doesn't jump the film by however long it was hidden.
      const dt = last == null ? 0 : Math.min((now - last) / 1000, 0.1)
      last = now
      const gp = navigator.getGamepads && navigator.getGamepads()[0]
      if (gp) {
        if (padRef.current !== gp.id) { padRef.current = gp.id; setPad(gp.id) }
        const h = hRef.current || {}
        for (const name in BTN) {
          const i = BTN[name]
          const p = !!(gp.buttons[i] && gp.buttons[i].pressed)
          const was = prev[i]; prev[i] = p
          if (p && !was && h[name]) h[name]()
        }
        if (tRef.current) tRef.current(gp, dt)
      } else if (padRef.current) { padRef.current = null; setPad(null) }
      raf = requestAnimationFrame(poll)
    }
    raf = requestAnimationFrame(poll)
    return () => cancelAnimationFrame(raf)
  }, [])
  return pad
}
