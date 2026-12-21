export type ShownBrief = { slug: string; text: string; open: string[] }

declare module 'claude-code' {
  interface PluginState {
    suede: { brief: Shaped<ShownBrief | null> }
  }
}
