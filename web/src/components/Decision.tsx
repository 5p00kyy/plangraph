import { useEffect, useState } from 'react'
import type { Op, PNode } from '../types'
import { Check } from 'lucide-react'
import { Section } from './ui'
import { humanWords, withTimes } from '../human'

type EditFn = (label: string, ops: Op[], opts?: { instant?: boolean; inverse?: Op[]; closeSheet?: string }) => void

/** A question for the owner: the question itself (read-only), the options as buttons, a separate answer, and Decide. */
/** Words with clock times held on one line ("07:00" never breaks into "07" / "00"). */
function Words({ text }: { text: string }) {
  return <>{withTimes(text).map((p, i) => (p.nowrap ? <span key={i} className="nw">{p.t}</span> : p.t))}</>
}

/** `titleOf` turns a node id into its title, so an option that names one never shows the raw id. */
export default function Decision({ n, edit, titleOf, code = true }: { n: PNode; edit: EditFn; titleOf?: (id: string) => string | null; code?: boolean }) {
  const say = (t: string) => humanWords(t, titleOf)
  const [ans, setAns] = useState(n.answer)
  useEffect(() => { setAns(n.answer) }, [n.answer])
  const answered = n.eff === 'done' && !!n.answer
  const text = ans.trim()
  const unchanged = answered && text === n.answer
  const decide = () => {
    if (!text || unchanged) return
    const undoStatus: Op = n.status === 'idea' && !n.fields.status ? { op: 'set', node: n.id, field: 'status', value: null } : { op: 'status', node: n.id, value: n.status }
    edit(`${answered ? 'Changed the answer to' : 'Answered'} “${n.title}”: ${text.length > 60 ? text.slice(0, 57) + '…' : text}`,
      [{ op: 'set', node: n.id, field: 'answer', value: text }, { op: 'status', node: n.id, value: 'done' }],
      { inverse: [{ op: 'set', node: n.id, field: 'answer', value: n.answer || null }, undoStatus], ...(answered ? {} : { closeSheet: n.id }) })
  }
  return (
    <>
      <Section title={answered ? 'Question (answered)' : 'Question'}>
        <div className="dq" data-testid="decision-question">{n.desc.trim() || 'No question written yet. Add it under Details.'}</div>
      </Section>
      <Section title={n.options.length ? 'Options' : 'Your answer'}>
        {n.options.length > 0 && (
          <div className="opts" role="group" aria-label="Options">
            {n.options.map((o) => {
              const on = text === o.text || text === say(o.text)
              return (
                <button key={o.text} className={'opt' + (on ? ' on' : '')} aria-pressed={on} data-testid="decision-option"
                  onClick={() => setAns(say(o.text))}>
                  <span className="opt-ck" aria-hidden>{on && <Check size={14} strokeWidth={3} />}</span>
                  <b><Words text={say(o.label)} /></b>{o.detail && <span><Words text={say(o.detail)} /></span>}
                  {on && <i className="sr-only"> (selected)</i>}
                </button>
              )
            })}
          </div>
        )}
        <label className="ans-l" htmlFor={'ans-' + n.id}>Your answer</label>
        <textarea id={'ans-' + n.id} className="notes answer" rows={3} value={ans} onChange={(e) => setAns(e.target.value)} data-testid="decision-answer"
          placeholder={n.options.length ? 'Pick an option above, or write your own answer here' : 'Write your answer'}
          onKeyDown={(e) => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); decide() } }} />
        <div className="row gap dq-act">
          <button className="btn primary" disabled={!text || unchanged} onClick={decide} data-testid="decide">{answered ? 'Change answer' : 'Decide'}</button>
          <span className="hint grow">{answered ? (code ? 'Saved in the plan. Workers get this answer in their instructions.' : 'Saved in the plan.') : (code ? 'Saves your answer in the plan and marks this done. You see what it unblocks before anything is written.' : 'Saves your answer in the plan and marks this done.')}</span>
        </div>
      </Section>
    </>
  )
}
