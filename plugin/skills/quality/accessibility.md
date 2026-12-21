# Accessibility checks

Target WCAG 2.2 AA. Run the project's automated checker (axe or equivalent) and fix everything it reports; then do the checks it cannot do:

- **Keyboard only.** Every action is reachable and operable. Focus order follows the visual order. Focus is always visible. No traps; overlays return focus to what opened them, and Escape closes them.
- **Semantics first.** Native elements (`button`, `a`, `label`, `dialog`, headings in order) before ARIA. ARIA only where no native element fits, and then with the full pattern: role, state, and keyboard behavior.
- **Names.** Every control and image has an accessible name that matches its visible label. Decorative images are hidden from assistive technology.
- **Forms.** Every input has a programmatic label. Errors are tied to their field and announced. Required and invalid states are exposed, not just colored.
- **Contrast.** Text 4.5:1, large text and UI components 3:1, in every theme and state including disabled-looking but active controls. Information is never carried by color alone.
- **Targets.** At least 24 by 24 CSS pixels, with spacing.
- **Dynamic changes.** Status messages reach a screen reader (live region or focus move) without stealing focus unnecessarily.
- **Zoom and reflow.** Usable at 200% zoom and 320px width.

Evidence to attach: the checker's summary line, and a one-line note that the keyboard pass was done and what it covered.
