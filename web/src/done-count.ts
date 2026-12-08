import type { PlanView, PNode } from './types'

/** The one definition of "how many tasks are done", shared by the header, the plan switcher, the status line and the
 *  lists, and the same as the server's (`summary.leaves` / `summary.done` in plangraph/service.py, which feeds /api/plans):
 *  a task is a leaf that is not the plan's root; it counts as finished when it is done or dropped (nothing left to do).
 *  Two counts used to disagree (header 122/201, switcher 124/203) because one left the dropped tasks out. */
export const isLeafTask = (n: PNode, root: string): boolean => !n.children.length && n.id !== root
export const isFinished = (n: PNode): boolean => n.eff === 'done' || n.eff === 'dropped'

export function doneCount(plan: PlanView): { done: number; total: number } {
  const leaves = plan.nodes.filter((n) => isLeafTask(n, plan.root))
  return { done: leaves.filter(isFinished).length, total: leaves.length }
}

/** "122/201 done" for one plan: the open plan from its own nodes, any other from the /api/plans row. */
export const doneLabel = (c: { done?: number; leaves?: number } | { done: number; total: number } | null | undefined): string => {
  if (!c) return ''
  const total = 'total' in c ? c.total : c.leaves
  return c.done !== undefined && total !== undefined ? `${c.done}/${total} done` : ''
}
