---
name: quality
description: The quality bar for Suede work, with concrete checks for front-end design, accessibility, performance, UX, and code and ops architecture. Load when building or reviewing anything a person will see or anything structural; read only the reference that matches the change.
---

Quality here means the thing is right for the people who use it and the people who maintain it, for years. It does not mean more code, more options, more tests, or handling for cases that cannot happen. When a check below would add volume without making the result better for someone, skip it and say so.

Read only what applies:

- Anything rendered in a browser or app: [visual-design.md](visual-design.md), [micro-ux.md](micro-ux.md), [writing.md](writing.md) and [accessibility.md](accessibility.md)
- Anything on a hot path, a page load, or a large data set: [performance.md](performance.md)
- New modules, data models, services, CI, or deploy changes: [architecture.md](architecture.md)

## Evidence, not assertion

"I checked accessibility" is not evidence. Evidence is the tool output, the screenshot, the measured number, or the described run: what you did, what you saw.

For anything interactive, drive the real thing. Start the app, walk each real-world scenario from the brief as a user would, including the unhappy ones, and capture screenshots at the states that matter. An agent walking the flow finds what scripted checks miss: the confusing label, the layout that breaks with real content, the dead end after an error.

## Longevity

- Would someone new to this code understand it in one read? If not, simplify before documenting.
- Does it depend on something likely to be gone in two years? Prefer the platform and the standard library.
- Is there one obvious place to change this behavior later?
