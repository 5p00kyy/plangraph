import { Fragment, type ReactNode } from 'react'

function inline(s: string, key: string): ReactNode[] {
  const out: ReactNode[] = []
  const re = /(`[^`]+`)|(\*\*[^*]+\*\*)|(\[\[[^\]]+\]\])/g
  let last = 0, m: RegExpExecArray | null, i = 0
  while ((m = re.exec(s))) {
    if (m.index > last) out.push(s.slice(last, m.index))
    const t = m[0]
    if (t.startsWith('`')) out.push(<code key={key + i++}>{t.slice(1, -1)}</code>)
    else if (t.startsWith('**')) out.push(<strong key={key + i++}>{t.slice(2, -2)}</strong>)
    else out.push(<span key={key + i++} className="wikilink">{t.slice(2, -2)}</span>)
    last = m.index + t.length
  }
  if (last < s.length) out.push(s.slice(last))
  return out
}

/** Small markdown subset renderer: headings, lists, rules, fences, inline code/bold. Enough for briefs and specs. */
export default function Markdown({ text }: { text: string }) {
  const lines = text.split('\n')
  const blocks: ReactNode[] = []
  let i = 0, k = 0
  while (i < lines.length) {
    const l = lines[i]
    if (l.startsWith('```')) {
      const buf: string[] = []
      i++
      while (i < lines.length && !lines[i].startsWith('```')) buf.push(lines[i++])
      i++
      blocks.push(<pre key={k++}><code>{buf.join('\n')}</code></pre>)
      continue
    }
    const h = l.match(/^(#{1,4})\s+(.*)/)
    if (h) { const Tag = (`h${h[1].length}`) as 'h1'; blocks.push(<Tag key={k++}>{inline(h[2], 'h' + k)}</Tag>); i++; continue }
    if (/^---+$/.test(l.trim())) { blocks.push(<hr key={k++} />); i++; continue }
    if (/^\s*[-*]\s/.test(l) || /^\s*- \[[ x]\]/.test(l)) {
      const items: ReactNode[] = []
      while (i < lines.length && /^\s*[-*]\s/.test(lines[i])) {
        const raw = lines[i].replace(/^\s*[-*]\s/, '')
        const cb = raw.match(/^\[([ x])\]\s(.*)/)
        items.push(<li key={i}>{cb ? <><input type="checkbox" disabled checked={cb[1] === 'x'} readOnly /> {inline(cb[2], 'l' + i)}</> : inline(raw, 'l' + i)}</li>)
        i++
      }
      blocks.push(<ul key={k++}>{items}</ul>)
      continue
    }
    if (/^\s*\d+[.)]\s/.test(l)) {
      const items: ReactNode[] = []
      const start = parseInt(l.trim(), 10) || 1
      while (i < lines.length && /^\s*\d+[.)]\s/.test(lines[i])) {
        let raw = lines[i].replace(/^\s*\d+[.)]\s/, '')
        i++
        // a continuation line (indented, not itself a list item) belongs to this item
        while (i < lines.length && lines[i].trim() && /^\s{2,}\S/.test(lines[i]) && !/^\s*([-*]|\d+[.)])\s/.test(lines[i])) raw += ' ' + lines[i++].trim()
        items.push(<li key={i}>{inline(raw, 'o' + i)}</li>)
      }
      blocks.push(<ol key={k++} start={start}>{items}</ol>)
      continue
    }
    if (!l.trim()) { i++; continue }
    const para: string[] = []
    while (i < lines.length && lines[i].trim() && !/^(#{1,4}\s|```|\s*[-*]\s|\s*\d+[.)]\s|---+$)/.test(lines[i])) para.push(lines[i++])
    blocks.push(<p key={k++}>{para.map((p, j) => <Fragment key={j}>{j > 0 && ' '}{inline(p, 'p' + k + j)}</Fragment>)}</p>)
  }
  return <div className="md">{blocks}</div>
}
