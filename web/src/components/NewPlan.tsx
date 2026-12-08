import { useEffect, useRef, useState } from 'react'
import '../newplan.css'
import '../who.css'
import { Loader2, ArrowLeft, FileText, X } from 'lucide-react'
import { api, newRepoCheck, type IntakePlanner, type IntakeRepo, type RepoCheck } from '../api'
import { Modal } from './Modals'
import { DRAFT_TIME, DRAFT_WORD, REFINE_WORD, answerText, elapsedSecs, fromNotesLabel, ideasGate, notesShown, repoNameProblem, secs, summaryLine, togglePick } from '../intake-form'
import { buildOutline, summarise, whoCountsLine } from '../intake-outline'
import { classifyFailure } from '../proposals'
import {
  applyReviewName, askQuestions, backToForm, dismissRefineError, errorDetails, isExists, newRepoName, retryDraft, sortOf, plainError, planName, planPath, repoPath, resetNP, setNP,
  resume, skipQuestions, startOver, startRefine, submitAnswers, toggleNote, updateAnswer, useNP, type NP,
} from '../newplan-store'
import { OutlineView } from './NewPlanOutline'

/** New plan from a goal. Four steps (Ideas, Questions, Drafting, Review); all state and both background jobs live in
 *  newplan-store.ts at module scope, so closing the panel loses nothing and cancels nothing. */
export default function NewPlan({ onReady, onClose }: {
  onReady: (plan: string, proposalId: string) => void
  onClose: () => void
}) {
  const s = useNP()
  useEffect(() => { resume() }, [])
  const title = s.step === 'ideas' ? 'New plan' : s.step === 'questions' ? (s.round === 2 ? 'A couple more' : 'A few questions') : s.step === 'drafting' ? 'Drafting the plan' : 'Review the draft'
  const stepNo = { ideas: 1, questions: 2, drafting: 3, review: 4 }[s.step]
  return (
    <Modal title={title} testid="new-plan" onClose={onClose} wide
      actions={<span className="np-step dim" data-testid="new-plan-step" data-step={s.step}>Step {stepNo} of 4</span>}>
      <div className="np" data-step={s.step}>
        {s.step === 'ideas' && <Ideas s={s} onReady={onReady} />}
        {s.step === 'questions' && <Questions s={s} />}
        {s.step === 'drafting' && <Drafting s={s} onReady={onReady} />}
        {s.step === 'review' && <Review s={s} onReady={onReady} />}
      </div>
    </Modal>
  )
}

const Safe = () => <p className="np-safe dim" data-testid="new-plan-safe">Nothing is sent to workers until you switch it on.</p>

// ---------------------------------------------------------------------------------------------- 1 · ideas
function Ideas({ s, onReady }: { s: NP; onReady: (plan: string, proposalId: string) => void }) {
  const [repos, setRepos] = useState<IntakeRepo[]>([])
  const [adv, setAdv] = useState(!!s.repoHost)
  const [profiles, setProfiles] = useState<string[] | null>(null)   // the planner profiles that exist in Hermes; null until known
  useEffect(() => { let on = true; api.newProfiles().then((r) => { if (on) setProfiles(r.profiles) }).catch(() => { /* an older server: offer both */ }); return () => { on = false } }, [])
  const [showNotes, setShowNotes] = useState(!!s.notes)
  useEffect(() => { let on = true; api.newRepos().then((r) => { if (on) setRepos(r) }).catch(() => { /* an older server: type a path */ }); return () => { on = false } }, [])
  const name = planName(s), path = planPath(s), gate = ideasGate(s.ideas, s.repoSel, s.repoOther, newRepoName(s))
  const busy = !!s.asking
  // what the server says about the repo the owner typed or named: it exists, it is free to create, or neither
  const typed = s.repoSel === '__other' ? s.repoOther.trim() : s.repoSel === '__new' ? newRepoName(s) : ''
  const [check, setCheck] = useState<RepoCheck | null>(null)
  useEffect(() => {
    setCheck(null)
    if (!typed || (s.repoSel === '__new' && repoNameProblem(typed))) return
    let on = true
    const t = setTimeout(() => { void newRepoCheck(typed).then((c) => { if (on) setCheck(c) }) }, 350)
    return () => { on = false; clearTimeout(t) }
  }, [typed, s.repoSel])
  const clash = s.repoSel === '__new' && !!check?.exists && !check.empty_scaffold
  const missing = s.repoSel === '__other' && !!check && !check.exists

  return (
    <form onSubmit={(e) => { e.preventDefault(); void askQuestions() }}>
      <div className="np-field">
        <label htmlFor="np-ideas">Throw your ideas in</label>
        <textarea id="np-ideas" data-testid="new-plan-goal" rows={8} value={s.ideas} autoFocus
          placeholder="Bullets, rambling, links, half-thoughts: all fine. What do you want, who is it for, what worries you?"
          onChange={(e) => setNP({ ideas: e.target.value, error: null })} />
      </div>

      <div className="np-field">
        <label htmlFor="np-name">Plan name</label>
        <input id="np-name" className="input" data-testid="new-plan-name" type="text" value={s.name} placeholder={name || 'Taken from your first line'}
          onChange={(e) => setNP({ name: e.target.value, error: null })} />
        <div className="np-path">
          <span className="dim">It will be created at</span>
          {path
            ? <input className="input mono" data-testid="new-plan-path" type="text" aria-label="Plan path in the vault" value={s.path || path}
                onChange={(e) => setNP({ path: e.target.value, error: null })} />
            : <code className="dim" data-testid="new-plan-path-empty">Projects/&lt;name&gt;/Plan.md</code>}
        </div>
      </div>

      <div className="np-field">
        <label htmlFor="np-repo">Is there a code repo? <span className="dim">(optional)</span></label>
        <select id="np-repo" data-testid="new-plan-repo" className="input" value={s.repoSel} onChange={(e) => setNP({ repoSel: e.target.value, error: null })}>
          <option value="">No repo</option>
          {repos.map((r) => <option key={r.path} value={r.path}>{r.name} · {r.last_commit_age}</option>)}
          <option value="__new">New repo (create it for me)</option>
          <option value="__other">Other path…</option>
        </select>
        {s.repoSel === '__new' && (
          <>
            <input className="input mono" data-testid="new-plan-repo-new" type="text" value={s.repoNew} placeholder={newRepoName(s) || 'folder-name'}
              aria-label="New repo folder name" onChange={(e) => setNP({ repoNew: e.target.value, error: null })} />
            <p className={'hint np-repo-note' + (clash || repoNameProblem(newRepoName(s)) ? ' bad' : '')} data-testid="new-plan-repo-note">
              {repoNameProblem(newRepoName(s)) ? repoNameProblem(newRepoName(s))
                : clash ? `${check!.path} already exists. Pick another name, or choose it as an existing repo.`
                : `Created for you${check?.path ? ' at ' + check.path : ' under your projects folder'}, with git set up and a README, when you start the draft.`}
            </p>
          </>
        )}
        {s.repoSel === '__other' && (
          <input className="input" data-testid="new-plan-repo-other" type="text" value={s.repoOther} placeholder="/path/to/the/repo on this machine"
            aria-label="Repo path" onChange={(e) => setNP({ repoOther: e.target.value })} />
        )}
        {missing && (
          <p className="warn np-repo-note" data-testid="new-plan-repo-missing" role="status">
            That folder does not exist yet.{' '}
            {check!.creatable
              ? <button type="button" className="link" data-testid="new-plan-repo-create" onClick={() => setNP({ repoSel: '__new', repoNew: check!.path.split('/').pop() || '', repoOther: '', error: null })}>Create this folder</button>
              : <span className="dim">{check!.why || 'Create it first, or choose New repo to have one made under your projects folder.'}</span>}
          </p>
        )}
      </div>

      <label className="np-check" data-testid="new-plan-projects-label">
        <input type="checkbox" data-testid="new-plan-projects" checked={s.includeProjects} onChange={(e) => setNP({ includeProjects: e.target.checked })} />
        Also read my other project notes <span className="dim">(otherwise only a project your ideas name is read)</span>
      </label>
      <div className="np-more">
        <button type="button" className="link" data-testid="new-plan-notes-toggle" aria-expanded={showNotes} onClick={() => setShowNotes(!showNotes)}>
          {showNotes ? 'Hide notes' : 'Use these notes…'}
        </button>
        <button type="button" className="link" data-testid="new-plan-advanced" aria-expanded={adv} onClick={() => setAdv(!adv)}>
          {adv ? 'Hide advanced' : 'Advanced'}
        </button>
      </div>
      {showNotes && (
        <div className="np-field">
          <label htmlFor="np-notes">Vault notes to read first <span className="dim">(optional, one path per line)</span></label>
          <textarea id="np-notes" className="input mono" data-testid="new-plan-notes" rows={2} value={s.notes} placeholder="Notes/Project ideas.md"
            onChange={(e) => setNP({ notes: e.target.value, error: null })} />
        </div>
      )}
      {adv && (
        <div className="np-field">
          <label htmlFor="np-planner">Planner model</label>
          <select id="np-planner" className="input" data-testid="new-plan-planner" value={s.planner}
            onChange={(e) => setNP({ planner: e.target.value as IntakePlanner })}>
            <option value="">{`Automatic: ${DRAFT_TIME}`}</option>
            {(profiles === null || profiles.includes('planner')) && <option value="planner">Planner profile (planner)</option>}
            {(profiles === null || profiles.includes('reviewer')) && <option value="reviewer">Reviewer profile (reviewer)</option>}
          </select>
          <label htmlFor="np-host">Repo host <span className="dim">(only when the repo lives on another machine)</span></label>
          <input id="np-host" className="input" data-testid="new-plan-repo-host" type="text" value={s.repoHost} placeholder="the host or clone URL"
            onChange={(e) => setNP({ repoHost: e.target.value })} />
        </div>
      )}

      {s.error && (
        <p className="bad np-err" data-testid="new-plan-form-error" role="alert">
          {plainError(s.error, path)}
          {isExists(s.error) && <> <button type="button" className="link" data-testid="new-plan-form-open" onClick={() => onReady(path, '')}>Open that plan</button></>}
        </p>
      )}
      <div className="np-actions">
        <button className="btn primary" data-testid="new-plan-start" type="submit" disabled={busy || !!gate || clash}>
          {busy ? <><Loader2 size={14} className="spin" aria-hidden /> Reading your ideas and notes…</> : 'Next: a few questions'}
        </button>
        {!busy && gate && <span className="dim np-hint" data-testid="new-plan-gate">{gate}</span>}
      </div>
      <Safe />
    </form>
  )
}

// ------------------------------------------------------------------------------------------- 2 · questions
function Questions({ s }: { s: NP }) {
  const asking = s.asking?.what === 'followup'
  const some = s.questions.some((q) => answerText(s.qstate[q.id]))
  return (
    <div data-testid="new-plan-questions">
      <p className="np-lead" data-testid="new-plan-lead">{s.round === 2
        ? 'A couple more: your answers left these open.'
        : s.questions.some((q) => q.prefill?.answer) ? 'Some answers are filled in from your notes. Fix any that are wrong. Tap a suggestion or write your own; skip any you like.'
          : 'These would change the plan the most. Tap a suggestion or write your own; skip any you like.'}</p>
      {s.round === 1 && <NotesUsed s={s} />}
      <ol className="np-qs">
        {s.questions.map((q) => {
          const a = s.qstate[q.id]
          const from = s.round === 1 ? fromNotesLabel(q.prefill, a) : ''
          return (
            <li key={q.id} className="np-q" data-testid={`new-plan-q-${q.id}`}>
              <p className="np-qt">{q.q}</p>
              {from && <p className="np-from" data-testid="new-plan-from-notes"><FileText size={12} aria-hidden /> {from}</p>}
              {q.suggestions.length > 0 && (
                <div className="np-sugs">
                  {q.suggestions.map((sg) => (
                    <button key={sg} type="button" aria-pressed={!!a?.picks.includes(sg)} className={'np-chip sm' + (a?.picks.includes(sg) ? ' on' : '')}
                      data-testid="new-plan-suggestion" onClick={() => updateAnswer(q.id, (cur) => togglePick(cur, sg))}>{sg}</button>
                  ))}
                </div>
              )}
              <textarea className="input" rows={2} aria-label={`Your answer: ${q.q}`} data-testid="new-plan-answer" value={a?.text ?? ''} placeholder="Or say it in your own words"
                onChange={(e) => updateAnswer(q.id, (cur) => ({ picks: cur?.picks ?? [], text: e.target.value }))} />
            </li>
          )
        })}
      </ol>
      {s.error && <p className="bad np-err" role="alert">{s.error}</p>}
      <Safe />
      <div className="np-actions np-foot">
        <button className="btn ghost" type="button" data-testid="new-plan-back" disabled={asking} onClick={() => setNP({ step: 'ideas', error: null })}><ArrowLeft size={13} aria-hidden /> Back</button>
        <span className="grow" />
        <button className="btn" type="button" data-testid="new-plan-skip" disabled={asking} onClick={() => void skipQuestions()}>Skip questions</button>
        <button className="btn primary" type="button" data-testid="new-plan-draft" disabled={asking} onClick={() => void submitAnswers()}>
          {asking ? <><Loader2 size={14} className="spin" aria-hidden /> Checking your answers…</> : s.round === 2 ? 'Draft the plan' : some ? 'Continue' : 'Draft the plan'}
        </button>
      </div>
    </div>
  )
}

/** "Notes I used": what the planner read from the vault before asking, each with a remove button. A removed note is
 *  struck through (with Put back) and is sent as `context_exclude`, so it never reaches the model. Hidden when none. */
function NotesUsed({ s }: { s: NP }) {
  if (!s.context.length) return null
  const kept = notesShown(s.context, s.excluded).length
  return (
    <section className="np-used" data-testid="new-plan-notes-used" aria-label="Notes I used">
      <h4>Notes I used <span className="np-count">{kept}</span></h4>
      <p className="hint np-used-h">These were read to fill in answers. Press × on any you do not want used; it is left out of the plan.</p>
      <ul>
        {s.context.map((c) => {
          const off = s.excluded.includes(c.path)
          return (
            <li key={c.path} className={off ? 'off' : ''} data-testid="new-plan-note">
              <span className="np-note-n" title={c.path}>{c.name}</span>
              <span className="dim np-note-c" data-testid="new-plan-note-why">{c.why ? c.why + ' · ' : ''}{c.chars >= 1000 ? `${(c.chars / 1000).toFixed(1)}k` : c.chars} characters</span>
              {off
                ? <button type="button" className="link" data-testid="new-plan-note-back" onClick={() => toggleNote(c.path)}>Put back</button>
                : <button type="button" className="np-x" data-testid="new-plan-note-x" aria-label={`Do not use ${c.name}`} title="Do not use this note" onClick={() => toggleNote(c.path)}><X size={13} aria-hidden /></button>}
            </li>
          )
        })}
      </ul>
    </section>
  )
}

// -------------------------------------------------------------------------------------------- 3 · drafting
function useElapsed(since: number | undefined, on: boolean): number {
  const [t, setT] = useState(0)
  useEffect(() => {
    if (!on || !since) return
    const f = () => setT(elapsedSecs(since, Date.now()))   // the clock, not a tick count: a throttled tab catches up when it wakes
    f()
    const c = setInterval(f, 1000)
    document.addEventListener('visibilitychange', f)
    return () => { clearInterval(c); document.removeEventListener('visibilitychange', f) }
  }, [since, on])
  return t
}

function Drafting({ s, onReady }: { s: NP; onReady: (plan: string, proposalId: string) => void }) {
  const j = s.job
  const running = !j || j.state !== 'failed'
  const elapsed = useElapsed(j?.startedAt ?? s.asking?.startedAt, running)
  if (j && j.state === 'failed') {
    const exists = isExists(j.error)
    return (
      <div data-testid="new-plan-failed">
        <p className="bad" data-testid="new-plan-error" role="alert">{plainError(j.error, j.path)}</p>
        {errorDetails(j.error).length > 0 && (
          <details className="np-details" data-testid="new-plan-error-details">
            <summary>Details ({errorDetails(j.error).length} more)</summary>
            <ul>{errorDetails(j.error).map((x, i) => <li key={i}>{x}</li>)}</ul>
          </details>
        )}
        {exists && <p className="hint">That name is taken. Open the plan to see what it holds, or go back and pick another name.</p>}
        <div className="np-actions np-foot">
          <button className="btn ghost" data-testid="new-plan-retry-form" onClick={() => backToForm(exists)}>Back to the form</button>
          {j.proposalId && <button className="btn" data-testid="new-plan-open-draft" onClick={() => { const p = j.path, id = j.proposalId!; resetNP(); onReady(p, id) }}>Open the draft</button>}
          {exists && <button className="btn" data-testid="new-plan-open" onClick={() => { const p = j.path; resetNP(); onReady(p, '') }}>Open that plan</button>}
          <span className="grow" />
          {!exists && <button className="btn primary" data-testid="new-plan-retry" onClick={() => void retryDraft()}>Retry</button>}
        </div>
      </div>
    )
  }
  const word = DRAFT_WORD[j?.state ?? 'drafting'] ?? 'Working'
  return (
    <div role="status" data-testid="new-plan-progress">
      <div className="row gap np-prog">
        <Loader2 size={18} className="spin" aria-hidden />
        <div>
          <b data-testid="new-plan-state">{word}… {secs(elapsed)}</b>
          <p className="hint">The planner is writing the draft, then it is checked. This takes {DRAFT_TIME}. You can close this: the job keeps going and your form is kept.</p>
        </div>
      </div>
      <ul className="np-recap">
        <li><span className="dim">Name</span> <b>{planName(s)}</b></li>
        <li><span className="dim">Repo</span> <b data-testid="new-plan-sort">{sortOf(s).replace(/^Repo: /, '')}</b></li>
        <li><span className="dim">Answers</span> <b>{s.committed.length || s.questions.length ? 'given' : 'skipped'}</b></li>
      </ul>
      <Safe />
    </div>
  )
}

// ----------------------------------------------------------------------------------------------- 4 · review
function Review({ s, onReady }: { s: NP; onReady: (plan: string, proposalId: string) => void }) {
  const d = s.draft
  const [busy, setBusy] = useState(false)
  const [fail, setFail] = useState<string | null>(null)
  const refineBox = useRef<HTMLDivElement>(null)
  const run = s.refine
  const refining = !!run && !run.error
  const elapsed = useElapsed(run?.startedAt, refining)
  if (!d) return null
  const p = d.proposal
  const outline = buildOutline(p.ops, !!repoPath(s) || !!((p.intake as { repo?: string } | undefined)?.repo))
  const sum = summarise(p)
  const rounds = p.refinements?.length ?? 0

  const accept = async () => {
    setBusy(true); setFail(null)
    try {
      await api.proposalAccept(d.path, p.id, p.needs_override)
      const path = d.path
      await applyReviewName(path, planName(s), s.reviewName)
      resetNP()
      onReady(path, '')
    } catch (e) {
      const f = classifyFailure(e)
      setFail(f.kind === 'problems' ? 'The draft still has open problems. Refine it, or open it in the plan to accept it with an override.' : f.message)
    } finally { setBusy(false) }
  }
  // "Change something": bring the Refine box into view and put the cursor in it, wherever the owner has scrolled to
  const changeSomething = () => {
    refineBox.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    window.setTimeout(() => refineBox.current?.querySelector('textarea')?.focus({ preventScroll: true }), 250)
  }
  const openAsProposal = () => { const path = d.path, id = p.id; resetNP(); onReady(path, id) }

  return (
    <div data-testid="new-plan-review">
      <div className="np-field np-namefield">
        <label htmlFor="np-review-name">Plan name</label>
        <input id="np-review-name" className="input" data-testid="new-plan-review-name" type="text" value={s.reviewName} maxLength={60}
          onChange={(e) => setNP({ reviewName: e.target.value })} />
      </div>
      <div className="np-sum" data-testid="new-plan-counts">
        <span data-testid="new-plan-summary">{summaryLine(outline.counts)}</span>
        {rounds > 0 && <span className="np-pill">refined ×{rounds}</span>}
      </div>
      <p className="np-sort dim" data-testid="new-plan-sort-review">{sortOf(s)}</p>
      <p className="np-whos" data-testid="new-plan-whos">{whoCountsLine(outline.counts.who)}</p>
      <p className="mono dim np-where">{d.path}</p>

      {(sum.checked || sum.problems.length > 0 || sum.critic.length > 0) && (
        <div className="np-findings" data-testid="new-plan-findings">
          {sum.checked && <p className={sum.checked === 'Checked: clean' ? 'good' : 'warn'}>{sum.checked}</p>}
          {sum.problems.length > 0 && <ul>{sum.problems.map((x) => <li key={x} className="warn">{x}</li>)}</ul>}
          {sum.critic.length > 0 && <p className="dim">The critic looked hard at: {sum.critic.map((c) => c.title).join('; ')}</p>}
        </div>
      )}

      <p className="np-legend dim">The tag on each task says who does it. Size: <b>S</b> a sitting, <b>M</b> a good chunk. Tap a task for its steps.</p>
      <div className={'np-outline' + (refining ? ' busy' : '')} data-testid="new-plan-outline" aria-busy={refining}>
        <OutlineView outline={outline} />
      </div>

      <div className="np-refine" ref={refineBox} data-testid="new-plan-refine-box">
        <label htmlFor="np-refine">Not right yet? Say what to change</label>
        <textarea id="np-refine" className="input" data-testid="new-plan-refine-text" rows={2} value={s.refineText} disabled={refining}
          placeholder='e.g. "merge the two DNS tasks and add a rollback step", "drop the research section", "split install in two"'
          onChange={(e) => setNP({ refineText: e.target.value })} />
        {refining && (
          <p role="status" className="row gap np-prog" data-testid="new-plan-refine-progress">
            <Loader2 size={15} className="spin" aria-hidden />
            <span><b>{REFINE_WORD[run!.state] ?? 'Working'}… {secs(elapsed)}</b> <span className="dim">Your current draft stays until the new one is ready.</span></span>
          </p>
        )}
        {run?.error && (
          <p className="bad np-err" role="alert" data-testid="new-plan-refine-error">
            {plainError(run.error, d.path)} <span className="dim">Your draft above is unchanged.</span>{' '}
            <button type="button" className="link" onClick={dismissRefineError}>Dismiss</button>
          </p>
        )}
        <div className="np-actions">
          <button className={'btn' + (s.refineText.trim() ? ' primary' : '')} type="button" data-testid="new-plan-refine" disabled={refining || !s.refineText.trim()} onClick={() => void startRefine()}>Refine</button>
        </div>
      </div>

      {fail && <p className="bad np-err" role="alert" data-testid="new-plan-accept-error">{fail} <button className="link" type="button" onClick={openAsProposal}>Open it in the plan</button></p>}
      <Safe />
      <div className="np-actions np-foot np-final">
        <button className="btn ghost" type="button" data-testid="new-plan-startover" disabled={busy || refining} onClick={() => void startOver()}>Start over</button>
        <span className="grow" />
        <button className="btn" type="button" data-testid="new-plan-change" disabled={busy} onClick={changeSomething}>Change something</button>
        <button className="btn primary" type="button" data-testid="new-plan-accept" disabled={busy || refining} onClick={() => void accept()}>
          {busy ? 'Adding…' : 'Accept and open plan'}
        </button>
      </div>
    </div>
  )
}
