import { expect, test } from 'claude-code/testing'
import type { On } from 'claude-code'

import { FIXTURE } from './fixture'
import { layOut } from './layout'

const TOOL = 'mcp__suede__show_brief'
const PATH = '/home/briefs/parcel-shelf-label-printer.md'
const R1_PATH = '/home/briefs/parcel-shelf-desk-wording.md'
const R1_BRIEF = `# desk-wording

Tier: R1 · Size: S · Estimate: about 6 minutes

## Goal

The desk page names the shelves it lists.

## Done means

- The desk page's first line names the shelves.
- \`make test\` passes.
`
const ROWS = 24
type Seat = { isPlaced: true } | { isPlaced: false; reason: string }
const SECTIONS = [
  'Goal · 1',
  'Done means · 8',
  'Real-world scenarios · 13',
  'Out of scope · 6',
  'Evidence to return · 4',
  'Context · 8',
]

// A docked pane is at most 45% of the terminal's columns, less its frame.
function dockBody(terminalColumns: number): number {
  return Math.min(64, Math.floor(terminalColumns * 0.45)) - 2
}

function pane(bodyColumns: number) {
  return {
    plugin: 'suede',
    component: 'Pane',
    requestId: 'brief',
    props: {
      title: 'parcel-shelf-label-printer',
      isFocused: false,
      bodyColumns,
      placement: 'dock',
      scroll: { offset: 0, bodyRows: ROWS },
      view: {},
    },
  } as const
}

function engine(on: On, files: Map<string, string>, seat: Seat = { isPlaced: true }) {
  const opened: { id: string; title?: string }[] = []
  on('tool.register', (_, e) => ({ value: { tool: `mcp__suede__${e.name}` } }))
  on('command.register', (_, e) => ({ value: { command: e.name } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('ui.open', (_, e) => {
    opened.push({ id: e.id, title: e.title })
    return { value: seat }
  })
  on('fs.read', (_, e) => {
    const text = files.get(e.path)
    if (text === undefined) throw new Error(`ENOENT: no such file or directory, open '${e.path}'`)
    return { value: text }
  })
  return opened
}

test('the card and every collapsed header fit 24 docked rows at 110 and 144 columns, words whole', async ($, on) => {
  engine(on, new Map([[PATH, FIXTURE]]))
  await $.session.start({ cwd: '/home', surface: 'terminal', isInteractive: true })
  await $.tool.run({ tool: TOOL, tool_use_id: 't1', path: PATH })

  for (const columns of [110, 144]) {
    const width = dockBody(columns)
    const ui = await $.ui.mount({ ...pane(width), surface: 'terminal' })
    const laid = layOut(await ui.drawn(), width)

    expect(laid.rows[0]).toStartWith('- Changes: The front desk')
    expect(laid.rows.slice(-SECTIONS.length)).toEqual(SECTIONS.map(label => `[ ${label} ]`))
    expect(laid.rows.length, `at ${columns} columns:\n${laid.rows.join('\n')}`).toBeLessThanOrEqual(ROWS)
    expect(laid.splitWords).toEqual([])
    expect(laid.rows.every(row => row.length <= width)).toBe(true)
    await ui.unmount()
  }
})

test('a section opens on a press and closes on the next, the card staying first', async ($, on) => {
  engine(on, new Map([[PATH, FIXTURE]]))
  await $.session.start({ cwd: '/home', surface: 'terminal', isInteractive: true })
  await $.tool.run({ tool: TOOL, tool_use_id: 't1', path: PATH })

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...pane(dockBody(144)), surface })
    const scenario = /next `list` shows the label as/

    await ui.press({ key: 'Real-world scenarios' })
    expect(await ui.find({ type: 'Markdown', text: scenario })).toBeDefined()
    const open = layOut(await ui.drawn(), dockBody(144))
    expect(open.rows[0]).toStartWith('- Changes: The front desk')
    expect(open.splitWords).toEqual([])

    await ui.press({ key: 'Real-world scenarios' })
    expect(await ui.find({ type: 'Markdown', text: scenario })).toBeUndefined()
    expect((await ui.findAll({ type: 'Markdown' })).length).toBe(1)
    await ui.unmount()
  }
})

test('a brief without a card says so on one line and shows Goal open', async ($, on) => {
  engine(on, new Map([[R1_PATH, R1_BRIEF]]))
  const ran = await $.tool.run({ tool: TOOL, tool_use_id: 't1', path: R1_PATH })
  expect(ran.deny).toBeUndefined()

  const ui = await $.ui.mount({ ...pane(dockBody(144)), surface: 'terminal' })
  const laid = layOut(await ui.drawn(), dockBody(144))

  expect(laid.rows).toEqual([
    'No Approve card',
    '[ Goal · 1 ]',
    "The desk page names the shelves it lists.",
    '[ Done means · 2 ]',
  ])
  await ui.unmount()
})

test('a missing brief or a path outside briefs/ gets a one-line error naming it and no pane', async ($, on) => {
  const opened = engine(on, new Map([
    ['/home/notes/plan.md', R1_BRIEF],
    ['/home/briefs/../notes/plan.md', R1_BRIEF],
  ]))

  for (const path of ['/home/briefs/no-such-brief.md', '/home/notes/plan.md', '/home/briefs/../notes/plan.md']) {
    const ran = await $.tool.run({ tool: TOOL, tool_use_id: 't1', path })
    expect(ran.deny).toContain(path)
    expect(ran.deny).not.toContain('\n')
  }
  expect(opened).toEqual([])
})

test('a second call for a revised brief reuses the pane and shows the new text', async ($, on) => {
  const files = new Map([[PATH, FIXTURE]])
  const opened = engine(on, files)
  await $.tool.run({ tool: TOOL, tool_use_id: 't1', path: PATH })
  files.set(PATH, FIXTURE.replace('- Recommend: approve.', '- Recommend: approve once the paper width is in.'))
  await $.tool.run({ tool: TOOL, tool_use_id: 't2', path: PATH })

  expect(opened).toEqual([
    { id: 'brief', title: 'parcel-shelf-label-printer' },
    { id: 'brief', title: 'parcel-shelf-label-printer' },
  ])
  const ui = await $.ui.mount({ ...pane(dockBody(144)), surface: 'terminal' })
  expect((await ui.find({ type: 'Markdown' }))?.text).toContain('approve once the paper width is in')
  await ui.unmount()
})

test('on a terminal too narrow to seat the pane the tool says it is not drawn and why', async ($, on) => {
  engine(on, new Map([[PATH, FIXTURE]]), { isPlaced: false, reason: 'the terminal is under 110 columns' })
  const ran = await $.tool.run({ tool: TOOL, tool_use_id: 't1', path: PATH })

  expect(ran.result).toContain('not drawn: the terminal is under 110 columns')
})

test('/suede:brief opens the same pane as the tool', async ($, on) => {
  const opened = engine(on, new Map([[PATH, FIXTURE]]))
  await $.command.run({
    command: 'suede:brief',
    args: PATH,
    origin: { kind: 'composer' },
    presentation: { isFullscreen: true, columns: 144 },
  })

  expect(opened).toEqual([{ id: 'brief', title: 'parcel-shelf-label-printer' }])
})

test('a session that only loads the plugin opens nothing', async ($, on) => {
  const opened = engine(on, new Map([[PATH, FIXTURE]]))
  await $.session.start({ cwd: '/home', surface: 'terminal', isInteractive: true })

  expect(opened).toEqual([])
})
