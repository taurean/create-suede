# Performance checks

Measure before and after; do not reason about speed from reading code. If the project has budgets in CI, they are the bar. If not, these are:

Web:

- Largest Contentful Paint under 2.5s, Interaction to Next Paint under 200ms, Cumulative Layout Shift under 0.1, on a mid-range phone profile.
- No new render-blocking resource. Images sized, lazy below the fold, in a modern format. Fonts do not shift layout.
- The JavaScript added by this change is known (bundle diff) and justified. A dependency added for one function is not.

Anywhere:

- No work in a loop that could be done once: queries, network calls, parsing, layout reads.
- Data access is bounded: pagination or limits on anything that grows with usage, and an index behind any new query on a large table.
- Nothing blocks the main thread or the request path that could be deferred.
- Caches have an owner, a key that cannot collide, and an invalidation story. No cache is better than a wrong one.

Do not optimize what the measurement does not show to be slow.

Evidence to attach: the before and after numbers and how they were measured.
