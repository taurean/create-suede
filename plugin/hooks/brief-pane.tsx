import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { ShownBrief } from '../types'
import { parseBrief } from './brief'

const PANE = 'brief'
const TOOL = 'show_brief'
const COMMAND = 'suede:brief'
// Docked, a pane gets at most 45% of the terminal: 64 is that share at 144 columns.
const DOCK_COLUMNS = 64
const shown = atom({ plugin: 'suede', key: 'brief' } as const, null, { shape: 'brief-1' })

type Shown = { slug: string; waits?: string } | { error: string }

async function showBrief($: EngineInterface, path: string): Promise<Shown> {
  if (path.split('/').at(-2) !== 'briefs') {
    return { error: `${path} is not a file in a briefs/ folder` }
  }
  let text: string
  try {
    text = await $.fs.read(path)
  } catch (error) {
    return { error: `cannot read ${path}: ${String(error).split('\n')[0]}` }
  }
  const slug = (path.split('/').pop() ?? path).replace(/\.md$/, '')
  const open = parseBrief(text).card ? [] : ['Goal']
  await update($, shown, (): ShownBrief => ({ slug, text, open }))
  const placed = await $.ui.open({ id: PANE, title: slug, columns: DOCK_COLUMNS })

  return placed.isPlaced ? { slug } : { slug, waits: placed.reason }
}

function answer(result: Shown): string {
  if ('error' in result) return result.error
  return result.waits === undefined
    ? `The ${result.slug} brief is open beside the chat.`
    : `The ${result.slug} brief pane is open but not drawn: ${result.waits}`
}

function toggle(open: string[], title: string): string[] {
  return open.includes(title) ? open.filter(one => one !== title) : [...open, title]
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    await $.tool.register({
      name: TOOL,
      description:
        'Opens a Suede brief in a pane beside the chat: its Approve card first, every other section collapsed. ' +
        'Call it before asking the user to approve an R0 brief, and again after revising it.',
      inputSchema: {
        type: 'object',
        properties: { path: { type: 'string', description: 'The brief, a Markdown file under a briefs/ folder' } },
        required: ['path'],
      },
      isReadOnly: true,
    })

    return next(e)
  })

  on('tool.run', { tool: `mcp__suede__${TOOL}` }, async ($, e) => {
    const result = await showBrief($, String(e.path))

    return 'error' in result ? { deny: answer(result) } : { result: answer(result) }
  })

  on('command.run', { command: COMMAND }, async ($, e) => ({
    text: answer(await showBrief($, e.args.trim())),
  }))

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text, Button, Markdown } = $.ui.resolve(e)
    const brief = await read($, shown)
    if (!brief) return <Text dimColor>No brief loaded.</Text>
    const { card, sections } = parseBrief(brief.text)

    return (
      <Box flexDirection="column">
        {card ? <Markdown text={card.body} /> : <Text>No Approve card</Text>}
        {sections.flatMap(section => [
          <Button
            key={section.title}
            label={`${section.title} · ${section.count}`}
            onPress={() => update($, shown, now => now && { ...now, open: toggle(now.open, section.title) })}
          />,
          brief.open.includes(section.title) && <Markdown text={section.body} />,
        ])}
      </Box>
    )
  })
}
