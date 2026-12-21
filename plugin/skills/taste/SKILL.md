---
name: taste
description: Turn the user's design and writing corrections from a session into rules in the project's DESIGN.md, so the next agent does not repeat the mistake. Run when the user asks, or after a session in which they corrected visible work.
disable-model-invocation: true
---

Every correction is taste the agent did not have. Unwritten, it is corrected again next session.

1. Find the corrections: what the user said, edited, reverted, or picked over an alternative. Skip bugs and one-off content.
2. Keep only what a fresh agent building a different screen in this repo would also get wrong.
3. Write each as a rule at the level of the class, not the instance: "raised surfaces use a shadow, never a border", not "the pricing card has a shadow". Use this repo's values and tokens, and "always" or "never".
4. Give its why in the user's words. If they gave none, propose one marked *inferred*.
5. If a code check could catch it (a banned value, a raw color instead of a token), propose the check too.
6. Show the list and stop. Write only what the user approves.

Rules go in `DESIGN.md` at the repository root, under Voice, Writing, Visual, Interaction, or Motion. Every rule traces to something the user said or did; never add your own taste. If `CLAUDE.md` does not point to `DESIGN.md`, propose the line: `Before building or changing anything a person sees, read DESIGN.md.`
