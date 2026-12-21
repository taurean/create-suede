export type Section = { title: string; body: string; count: number }
export type Brief = { card: Section | undefined; sections: Section[] }

const CARD = 'Approve'
const LIST_ITEM = /^([-*]|\d+\.) /

export function parseBrief(text: string): Brief {
  const sections: Section[] = []
  let title: string | undefined
  let lines: string[] = []
  for (const line of text.split('\n')) {
    if (!line.startsWith('## ')) {
      lines.push(line)
      continue
    }
    if (title !== undefined) sections.push(section(title, lines))
    title = line.slice(3).trim()
    lines = []
  }
  if (title !== undefined) sections.push(section(title, lines))

  return {
    card: sections.find(one => one.title === CARD),
    sections: sections.filter(one => one.title !== CARD),
  }
}

function section(title: string, lines: string[]): Section {
  const body = lines.join('\n').trim()
  const items = lines.filter(line => LIST_ITEM.test(line)).length
  const paragraphs = body === '' ? 0 : body.split(/\n\s*\n/).length

  return { title, body, count: items > 0 ? items : paragraphs }
}
