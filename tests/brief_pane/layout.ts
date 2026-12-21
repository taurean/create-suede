// The test kit hands back the tree a pane hook drew, never the terminal's paint.
// This lays that tree out the way the terminal draws it: a Box's children one
// under another, Text and Markdown wrapped at spaces, a Button as `[ label ]`,
// a list item's continuation rows indented under its text.

export type Laid = { rows: string[]; splitWords: string[] }

type Node = { type: string; props: Record<string, unknown>; children: unknown[] }

export function layOut(tree: unknown, columns: number): Laid {
  const laid: Laid = { rows: [], splitWords: [] }
  draw(tree, columns, laid)
  return laid
}

function draw(node: unknown, columns: number, laid: Laid): void {
  if (node === null || node === undefined || node === false) return
  if (typeof node === 'string') {
    wrap(node, '', '', columns, laid)
    return
  }
  const { type, props, children } = node as Node
  if (type === 'Markdown') {
    markdown(String(props.text), columns, laid)
  } else if (type === 'Button') {
    wrap(`[ ${String(props.label)} ]`, '', '', columns, laid)
  } else if (type === 'Text') {
    wrap(children.filter(child => typeof child === 'string').join(''), '', '', columns, laid)
  } else {
    for (const child of children) draw(child, columns, laid)
  }
}

function markdown(text: string, columns: number, laid: Laid): void {
  for (const line of text.split('\n')) {
    const item = /^(\s*)([-*]|\d+\.) (.*)$/.exec(line)
    if (item) {
      const [, indent, mark, rest] = item as unknown as [string, string, string, string]
      const bullet = `${indent}${mark === '*' ? '-' : mark} `
      wrap(rest, bullet, ' '.repeat(bullet.length), columns, laid)
    } else {
      wrap(line.replace(/^#+ /, ''), '', '', columns, laid)
    }
  }
}

function wrap(text: string, first: string, rest: string, columns: number, laid: Laid): void {
  let row = first
  let lead = first
  for (const word of text.split(' ').filter(word => word !== '')) {
    const gap = row === lead ? '' : ' '
    if (row.length + gap.length + word.length <= columns) {
      row += gap + word
      continue
    }
    if (row !== lead) {
      laid.rows.push(row)
      lead = rest
      row = rest
    }
    let piece = word
    while (row.length + piece.length > columns) {
      laid.splitWords.push(word)
      const room = columns - row.length
      laid.rows.push(row + piece.slice(0, room))
      piece = piece.slice(room)
      lead = rest
      row = rest
    }
    row += piece
  }
  laid.rows.push(row)
}
