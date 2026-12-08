import { Modal } from './Modals'

/** A short, plain guide: the three questions the app answers, and what is yours versus the machine's. */
export default function Guide({ onClose, auto, sends = auto, code = true }: { onClose: () => void; auto: boolean; sends?: boolean; code?: boolean }) {
  return (
    <Modal title="How this works" onClose={onClose} wide testid="guide">
      <div className="guide">
        <section>
          <h4><span className="g-n">1</span> The top line tells you what to do next</h4>
          <p>Read the line under the plan name (on a phone, the line at the top of This plan). If it is <span className="t-you">purple</span>, something is waiting on you. It counts your <b>problems</b> and your <b>checks</b>, and the Needs you list has each one (on a phone, it is on Home).
            If it is not purple, nothing needs you and you can leave the page alone.</p>
        </section>
        <section>
          <h4><span className="g-n">2</span> Plan: every task and what it waits for</h4>
          <p>The map shows every task and what it waits for. Left to right is order: things on the left come first.
            Open any task to read it, change it, or see why it is waiting. On a phone the same tasks are lists under <b>This plan</b>.</p>
        </section>
        <section>
          <h4><span className="g-n">3</span> {code ? 'Factory: what is happening now' : 'Board: where each task is'}</h4>
          {code
            ? <p>Each task moves across: <b>Planned → Building → Checking → Reviewing → Landed</b>.
              Open a building task to watch its builder live: the files it opens, the commands it runs, its tests.</p>
            : <p>Each task sits in one column: <b>Not started</b>, <b>Waiting</b> for something else, <b>Needs your look</b>, or <b>Done</b>.</p>}
        </section>
        <section>
          <h4><span className="g-n">4</span> Who does what</h4>
          <div className="g-split">
            <div>
              <h5>{code ? 'Your agent and the builders do' : 'Your agent does'}</h5>
              <ul>
                {code ? <>
                  <li><b>Your agent</b> picks up the tasks set to it, when you press <b>Ask your agent to look into this</b></li>
                  <li><b>Builders</b> take the code tasks, one ticket each{sends ? ', round after round, by themselves' : ', when you send them'}</li>
                  <li>checks run on each finished task, then a second model reviews it</li>
                  {auto ? <li>low-risk work lands by itself; weak work is sent back once</li> : <li>you are told what would land before it does</li>}
                </> : <>
                  <li>look something up when you press <b>Ask your agent to look this up</b></li>
                  <li>prepare the steps under <b>Your agent’s turn</b>, then hand them to you</li>
                </>}
              </ul>
            </div>
            <div className="mine">
              <h5>You do</h5>
              <ul>
                <li><b>answer questions</b>: choices only you can make</li>
                <li><b>checks for you</b>: do the thing, then press <b>I did this, mark done</b></li>
                {code && <li><b>stopped tasks</b>: read what was found, then <b>Send back</b> or <b>Overrule and land it</b></li>}
                {code && <li>glance at <b>spot checks</b> if you want; <b>Undo</b> any landed task</li>}
                <li><b>Parked</b> tasks are waiting on a date or a choice. They are listed but never need you yet</li>
              </ul>
            </div>
          </div>
          {code && <p className="hint">Want everything to stop? <b>Stop sending new work</b> (top right) lets running work finish its step and starts nothing new. <b>Stop now</b> also parks what is running. The pill beside them says <b>running</b>, or <b>quiet</b> when nothing has looked at the plan for a long time.</p>}
          <h5 style={{ margin: '10px 0 4px' }}>What the colours mean</h5>
          <ul className="legend-list" data-testid="guide-legend">
            <li><i className="lg-sw lg-you" /> <b>Purple</b>: waiting on you (a check, an answer{code ? ', a stopped task' : ''}).</li>
            <li><i className="lg-sw lg-red" /> <b>Red</b>: a problem{code ? '; something stopped or failed' : ''}.</li>
            <li><i className="lg-sw lg-green" /> <b>Green</b>: done, or a button that moves work forward.</li>
            <li><i className="lg-sw lg-grey" /> <b>Grey</b>: waiting its turn, or parked on purpose.</li>
          </ul>
        </section>
      </div>
    </Modal>
  )
}
