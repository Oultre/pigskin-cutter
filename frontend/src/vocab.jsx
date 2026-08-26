// Suggested values for the charting fields, fetched once per screen.
//
// Closed fields (down, hash, play type, personnel, result) get buttons. That is
// not just faster — tendencies only count a snap as run or pass when play_type
// reads exactly that, so a typed "rush" used to disappear from a coach's own
// percentages. A button cannot be misspelled.
//
// Open fields (formation, play name, coverage) get a text box with autocomplete,
// offering this library's own words first. The engine decides which is which;
// see cutup/vocab.py.
import { useEffect, useState } from 'react'
import { getVocab } from './api.js'

// Order the charting panels show fields in, with their labels.
export const CHART_FIELDS = [
  ['down', 'Down'],
  ['distance', 'Distance'],
  ['hash', 'Hash'],
  ['personnel', 'Personnel'],
  ['off_form', 'Formation'],
  ['off_play', 'Play'],
  ['play_type', 'Play Type'],
  ['result', 'Result'],
  ['gain', 'Gain'],
]

// Free-number fields: no suggestions make sense for these.
export const NUMERIC = new Set(['distance', 'gain'])

/** Load every field's suggestions in one request. Returns {} until it lands. */
export function useVocab() {
  const [vocab, setVocab] = useState({})
  useEffect(() => {
    let live = true
    getVocab().then((v) => { if (live) setVocab(v || {}) }).catch(() => {})
    return () => { live = false }
  }, [])
  return vocab
}

/** A <datalist> of the suggestions for one field, plus the id to point at it. */
export function Suggest({ field, vocab }) {
  const v = vocab[field]
  if (!v || !v.values || !v.values.length) return null
  return (
    <datalist id={'vocab-' + field}>
      {v.values.map((x) => <option key={x} value={x} />)}
    </datalist>
  )
}

export const isClosed = (field, vocab) => Boolean(vocab[field] && vocab[field].closed)
export const choicesFor = (field, vocab) => (vocab[field] && vocab[field].values) || []
