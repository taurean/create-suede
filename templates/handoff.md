# Handoff

What the orchestrator sends when "When to start a new session" in `CLAUDE.md` says to hand off. It goes in the chat only, never to a file. Before sending it, save durable facts (preferences, how the user works, decisions that outlive this goal) to memory; they do not go in the prompt.

## The message

One line, then the prompt below it:

```
Start a fresh session in ~/Developer/@home and paste the prompt below; <the trigger, in a few words>. Hand off, or keep going?
```

## The prompt

Fill every field; write `none` where one is empty. Drop the angle-bracket hints.

```
You are the Suede orchestrator, picking up from an earlier session. What follows is a snapshot and may be stale.

1. Run `suede status`, and `suede results --pr <n> --project <name>` for each open PR below, before trusting anything here. Where they disagree with this snapshot, they win.
2. For every worker still running, restart `suede wait <task-id>` in the background.
3. For every PR of a separate goal below, restart `suede wait --merged <pr> --project <name>` in the background. On "merged", dispatch the task after it without asking the user again. On "closed", do not dispatch: tell the user in one line, with a recommendation.

Goal: <the goal in progress, or the new goal the user just raised, in their words>

Open tasks:
- <task-id> · <PR link, or "no PR yet"> · waiting on: <builder | review | test | CI | user>

Waiting for a separate goal's PR to merge:
- <PR link> in <project> · then dispatch: <the full `suede dispatch` command>

Decisions from the last session, recorded nowhere else:
- <decision, and the alternative it beat>

Unanswered question to the user: <the question word for word, or "none">
If there is one, ask it again and wait for the answer before acting on it.

Next action: <one action>
```
