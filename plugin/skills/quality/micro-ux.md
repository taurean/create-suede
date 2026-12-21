# Micro-UX checks

How one control or one moment behaves. If the repository has a `DESIGN.md`, its rules come first.

- Every state exists and was looked at: loading, empty, partial, error, success, disabled, offline where relevant. Render them side by side on a throwaway page with mock data when the app cannot reach them easily, then delete the page.
- The person always knows what happened after an action, within about 100ms: a state change, not only a spinner.
- Feed it the worst case: a long unbroken name, one character, a missing field, zero items, 10,000 items, non-Latin text, emoji.
- Interrupt it: double-click, press Escape halfway, close while it is opening, go back mid-flow. Nothing jumps, restarts, or submits twice. Disabling the control to hide the problem is not a fix.
- Nothing destructive happens without a way back. Prefer undo for frequent, reversible actions; confirm only what cannot be undone.
- Input is never lost: on error, on navigation, on refresh where the platform allows.
- Motion has a purpose. What a person sees many times a day animates briefly or not at all. It respects `prefers-reduced-motion`.
- Hover effects sit inside `@media (hover: hover)`, so they do not stick on touch.

Evidence to attach: a screenshot of each state, and one line per interruption tried and what happened.
