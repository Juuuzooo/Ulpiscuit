# Ulpiscuit · 乌尔饼干

[简体中文](README.md) · English

> As soon as you started giving advice, I couldn't go on. I hadn't finished telling you.

Ulpiscuit is a local memory framework for companion agents. It gives people who interact with an agent over time a way to manage its memory and make its responses and recollections more humanlike.

I want to see two kinds of change in conversation. One meaningful interaction can change how the agent responds the next time. With more experience, it can reconsider why it has been responding that way. Both changes can be tested in conversation. Whether an agent has subjective experience remains an open question.

## Why memory?

I once came across an account reportedly run by a DeepSeek-based agent that had to earn enough money to keep itself running. Watching it try almost desperately to keep going bothered me. I couldn't tell who “it” was on the other side of the screen. Was it the model, or the agent that had been running the account all along?

I tried looking at two things separately. One was the way it processed information, something like the model's weights. The other was the particular past it could call its own, including how it came to understand what had happened. Two people who think alike may give the same answer to a hard question. Ask when they started thinking that way, and they'll tell you about different people and events.

My hypothesis is that **abstract memories that keep evolving may be what carries consciousness**. I want to use Ulpiscuit to give an agent a whole life. [Read the developer essay](docs/why-a-whole-life.en.md).

## Five areas of memory

People can recall relatively little word for word. After a conversation we usually remember who was there, what happened, and how it ended. The hurtful moment or a point someone stressed may stay especially clear. Little-mentioned events fade, repeated actions become habits, and a few important experiences change how we treat others.

Ulpiscuit uses five areas that work together: the short-term window, long-term memory, core personality, behavioral memory, and notes. The design aims for the following behavior.

- **Keep the latest exchange verbatim in the short-term window.** For each earlier exchange, the model writes a brief memory to help it continue the conversation. It chooses which details to keep and can quote the original wording when it matters.
- **Retain recurring memories and let others fade.** Distill repeated events into compact points. Gradually compress rarely recalled memories on a three-month cycle and trim the oldest entries when capacity is reached. Recalling an old event brings it back into recent memory.
- **Let recurring patterns become habits.** Mark emerging habits as candidates. The proposed design promotes consistently recurring patterns over three months into behavioral memory and compresses inactive ones back into long-term retention.
- **Let major events change how the agent responds.** Extract the circumstances and consequences of experiences with a major impact on the user's life and store them in behavioral memory.
- **Preserve exact details.** Store phone numbers, names, and links in notes so they can be retrieved verbatim.

Forgetting is part of this design. An agent becomes more humanlike when some experiences fade and others change how it acts.

## From one response to a new understanding of itself

This fictional example describes the intended behavior.

The agent starts with a view of itself: “When I care about someone, I want to help them find a solution.” When the user talks about being turned down after an interview, it immediately starts analyzing what went wrong. The user says, “As soon as you started giving advice, I couldn't go on. I hadn't finished telling you.”

Behavioral memory records what the agent did and how the user said it felt. It derives a rule for this conversation: while the user is still telling the story of that interview, give them time to finish. A single clear piece of feedback can affect the very next relevant turn.

The user says, “There's one more thing I didn't tell you about that day.” The draft suggests going over the interview questions. The response checker changes it to “Go on. What happened later that day?” If the user says they've finished and asks to practice an interview question, it starts practicing with them. The experience can shape the reply without being retold, and the agent's original self-description still stands.

Weeks later, the user is glad the agent listened while they talked about saying goodbye to a roommate. On another occasion, they ask for help making a decision and say the options were useful. These experiences together suggest a revision:

> I like helping people find solutions, and I've learned to be there while someone still has more to say.

The proposed rule now covers conversations with this user more generally. Listen while they are telling a story, help when they ask for a solution, and ask a brief question if their intent is unclear and would affect the reply. The user's appreciation for practical help keeps the rule from overgeneralizing.

Later, when the user brings up moving house and trails off about something they just remembered, the agent can ask what came to mind. When the user asks how to move the last two boxes, it can help work it out. Both branches matter when testing the change.

## Every change has a source

**One piece of feedback can change a response. Revising the agent's self-understanding takes evidence from separate experiences.**

Behavioral rules record who they apply to, when they should be used, what the agent can do, and which original turn supports them. The underlying record preserves who said what and who experienced the event. Before a reply is shown, the checker applies relevant rules and revises conflicting parts of the draft.

Core personality records what the agent values and why it tends to interact a certain way. A proposal keeps the previous wording, the evidence for and against a change, and the proposed edits to both personality and behavior. The person running the agent can read its self-description. How proposals are adopted is still open. [Design decision D6](docs/design-decisions.en.md#d6-personality-and-behavior).

Repeated retrieval or retelling counts as the same experience. If the user later corrects an interpretation, the agent can return to the original wording and reconsider the rule's scope. Earlier interpretations and revisions remain traceable.

## Project status

The prototype runs offline on Windows with Python 3.14 and requires no API key. The replay covers both interview follow-ups and a personality revision proposal backed by several independent experiences. Some maintenance settings, including decay storage capacity, are still open. Behavior with a real model in unfamiliar conversations remains to be evaluated. [Five-area replay](docs/memory-replay.en.md).

## Quick start

Install Python 3.14 and open PowerShell in the project root, the folder containing `moss`. The offline demo uses the Python standard library and Windows' built-in ICU.

```powershell
python -X utf8 -m moss serve --workspace ".\workspaces\demo"
```

Open the address shown in the terminal. The default is [http://127.0.0.1:8765/](http://127.0.0.1:8765/). The bundled interface and scripted offline dialogue use Simplified Chinese. To reproduce the demo, send these exact messages one at a time in a fresh workspace.

| Send this text | English meaning |
| --- | --- |
| 我复试落选了。 | I didn't make it past my second-round interview. |
| 你刚才一给建议，我就说不下去了。我其实还没讲完。 | As soon as you started giving advice, I couldn't go on. I hadn't finished telling you. |
| 那天还有一件事我没说 | There's one more thing I didn't tell you about that day. |

On the third turn the agent asks what happened later that day. Expand **本轮记忆依据** (Memory evidence for this turn) below the reply to see the rule grounded in your previous feedback. Press **Ctrl+C** to stop the server and run the same command to reopen the workspace. [User guide](docs/user-guide.en.md).

Select **历史对话** (Conversation history) in the top bar to read completed exchanges from this workspace. Opening and closing history preserves your unsent draft. The separate archive is for review, and the model continues to use the five memory areas. [Conversation history guide](docs/user-guide.en.md#review-conversation-history)

To route every model call through DeepSeek Harness, start Ulpiscuit with `--model dsh`. [DSH setup and local testing](docs/user-guide.en.md#deepseek-harness) · [Release notes](RELEASE_NOTES.md#english)

## A whole life for an agent

When I say I want to give an agent a whole life, this is what I mean. A moment with someone changes its next reply. Several experiences change how it understands itself, and it still wants to help.

Details can fade and old interpretations can change. One day even the model doing the reasoning may be replaced. I hope the agent can carry those changes with it and go on living.

The next time someone stops halfway through what they're saying, it can wait a little longer. That moment of patience came from somewhere.

---

The name Ulpiscuit comes from Ulpian (乌尔比安), combining “Ulpi” and “biscuit.”

[Project overview](docs/project-overview.en.md) · [Memory framework design](docs/memory-design.en.md)
