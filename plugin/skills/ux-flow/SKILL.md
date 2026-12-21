---
name: ux-flow
description: How to design a flow a person walks through, across screens, before it is built. Load when planning or building a new flow, or a change to the steps of an existing one.
---

A flow is designed before it is built. Its scenarios come from the design, not the other way round.

1. Name the person, the job they came to do, and every way they arrive: first visit, returning with data, a deep link, a notification, coming back after leaving halfway.
2. Write each step as: what they see, the decision they make, the action, the feedback, and the way back if it goes wrong.
3. Remove every step and decision the system could make for them, or default sensibly.
4. Decide what survives leaving halfway, and where each error lands them.
5. Check the flow against Nielsen's ten heuristics. Name each one it breaks, and fix it or record why it stays.
6. When more than one shape is plausible (one page or a wizard, inline or a dialog), sketch two or three that differ in shape, not styling, and let the user pick. Do not build all of them.

The brief's scenarios are the main path, then each arrival, each way back, and leaving halfway.
