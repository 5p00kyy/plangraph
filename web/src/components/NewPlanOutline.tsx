import { useState } from 'react'
import { ChevronRight } from 'lucide-react'
import type { Outline, OutlineTask } from '../intake-outline'
import { WHO_HINT, WHO_LABEL } from '../who'
import { doneWhen } from '../vocab'

const SIZE_TIP: Record<string, string> = { S: 'Small: one sitting', M: 'Medium: a good chunk', L: 'Large: probably two tasks' }

function Task({ t }: { t: OutlineTask }) {
  const [open, setOpen] = useState(false)
  const more = !!(t.desc || t.needs.length || t.done)
  return (
    <li className="np-task" data-testid="outline-task">
      <button type="button" className="np-task-h" aria-expanded={open} disabled={!more} onClick={() => setOpen(!open)}>
        <ChevronRight size={12} className={'np-chev' + (open ? ' open' : '')} aria-hidden />
        <span className="np-task-t">{t.title}</span>
        <span className={'who-chip w-' + t.who} data-testid="outline-who" data-who={t.who} title={WHO_HINT[t.who]}>{WHO_LABEL[t.who]}</span>
        {t.size && <span className="np-size" title={SIZE_TIP[t.size] ?? ''}>{t.size}</span>}
      </button>
      {open && (more || t.done) && (
        <div className="np-task-b">
          {t.desc && <p>{t.desc}</p>}
          {t.done && <p className="np-done" data-testid="outline-done">{doneWhen(t.done)}</p>}
          {t.needs.length > 0 && <p className="dim">After: {t.needs.join(', ')}</p>}
        </div>
      )}
    </li>
  )
}

/** The draft as sections > tasks, with the decisions only the owner can make listed first. */
export function OutlineView({ outline }: { outline: Outline }) {
  return (
    <>
      {outline.decisions.length > 0 && (
        <section className="np-sec decisions" data-testid="outline-decisions">
          <h4>Decisions for you <span className="np-count">{outline.decisions.length === 1 ? '1 decision' : `${outline.decisions.length} decisions`}</span></h4>
          <ul>
            {outline.decisions.map((d) => (
              <li key={d.id} className="np-dec" data-testid="outline-decision">
                <b>{d.title}</b>
                {d.question && d.question !== d.title && <p className="dim">{d.question}</p>}
                {d.options.length > 0 && <ul className="np-opts">{d.options.map((o) => <li key={o}>{o}</li>)}</ul>}
              </li>
            ))}
          </ul>
        </section>
      )}
      {outline.sections.map((sec, i) => (
        <section key={sec.id} className="np-sec" data-testid="outline-section">
          <h4><span className="np-num">{i + 1}</span> {sec.title} <span className="np-count">{sec.tasks.length === 1 ? '1 task' : `${sec.tasks.length} tasks`}</span></h4>
          <ul>{sec.tasks.map((t) => <Task key={t.id} t={t} />)}</ul>
        </section>
      ))}
      {!outline.sections.length && !outline.decisions.length && <p className="dim">The draft is empty.</p>}
    </>
  )
}
