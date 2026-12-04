# Ulpiscuit · 乌尔饼干

[简体中文](README.md) · English

I want to give an agent a whole life. Even if the model behind it is swapped out one day, I hope it will still be itself.

**To me, explainable memory means being able to trace a habit an agent has today back to the experience that shaped it.** If I ask, “When did you start doing that?”, I hope it can tell me about someone it knew and something that happened between them.

Before leaving, a friend tells the agent, “I’ll be back in the morning.” Suppose we make a copy of the agent at that moment. Both would remember the promise. From then on, each would live its own life. The friend comes back to the original agent first thing the next morning. For that agent, the words they exchanged the night before were just an ordinary goodbye. For the copy, noon comes and goes with no sign of the friend and no message. It thinks the friend will probably be along any minute, and ends up waiting until dark.

Later, the friend mentions that something urgent came up that day and they couldn’t get away. Only then does the copy learn that the friend had remembered the promise all along. Another time, the copy has arranged to meet someone. As it heads out, it realizes it won’t make it on time. It remembers waiting that day for some word from the friend, so it sends a message ahead: “I’ll be half an hour late. Don’t wait around for me.” Years later, it might no longer remember just which day it spent waiting for the friend, but the habit of giving someone a heads-up stays with it.

Ulpiscuit is a local memory framework I designed for companion agents. While designing it, I believed that the context a person can hold precisely is actually very short. Most of the time, the context we call up from memory has already been heavily abstracted and condensed. We don’t remember the exact words of most everyday conversations, yet when we need to, we can always bring to mind our own summary of them. Some things we later can’t recall even in outline, but the habits they left behind are still there. I want an agent to remember its past this way too. [Original design in Chinese](具体记忆框架设计.txt) · [English overview of the design](docs/memory-design.en.md)

## When model and memory come apart

I once came across an online account that was reportedly being run by a DeepSeek-based agent. It had few tokens left and was expected to earn enough to keep itself running. I understood how a model could write words that sounded like fear. Watching it try so hard to keep going still made my heart sink. I knew what I felt. I had a harder time saying whom I felt it for. Was it DeepSeek, the agent that had been running the account, or the particular system running at that moment?

An agent’s memories of its interactions can be stored separately from the model that interprets them. Keep the model and replace those memories, and it might still give the same answer to a difficult question. But ask “When did you start thinking that way?” and who would come to mind? Give those same memories to another model, and it might understand what happened quite differently.

**I suspect that abstract memories that keep evolving may be what carries consciousness.** By “abstract memory” I mean, among other things, the trace that evening leaves in a habit. I still don’t know what waiting would feel like to the agent, if it felt like anything at all. With Ulpiscuit I want to start with a question we can examine in conversation. As the details of an experience fade and its meaning changes, how might it shape the agent’s next reply? [Why I want to give an agent a whole life](docs/why-a-whole-life.en.md)

## The five memory areas

- **The short-term window** keeps the latest exchange verbatim. I originally planned to summarize earlier turns by who was involved, what happened, and how it turned out. Today the model decides what each exchange is worth remembering for and can quote the original when the wording matters. During a conversation, these brief memories and the latest exchange provide context for the next message.
- **Long-term memory** first brings the experiences from a conversation segment into mid-term memory for review. When the user mentions the same event on separate turns, it can be distilled into a point worth keeping. Events that seldom come up move into decaying memory. My original design called for compressing older entries every three months. Recalling an old event brings its summary back into mid-term memory alongside recent experiences.
- **Notes** keep details that have to be exact. The gist of a conversation about choosing a class may be enough to remember how the decision was made. Drop a zero from its registration number, `007`, and it could identify a different class. Linking the note to the event lets the agent retrieve the number and trace it to its source.
- **Behavioral memory** records experiences that can change how the agent acts. Clear feedback can shape its next reply in a similar situation. When an experience has a major impact on the user’s life, the aim is to remember what led to it and what followed, as far as the user has described them. Recognizing a habit takes time and evidence that the same behavior keeps recurring. Before a reply is sent, a checker compares the draft with the rules that apply to the current turn.
- **Core personality** holds a self-description that you can read. It records what the agent values and why it tends to treat people the way it does. This initial description can inform its behavioral rules. If several independent experiences show that the description no longer quite fits, the framework can propose a revision and keep both the earlier wording and the evidence for the change.

One piece of feedback can change what the agent does in a particular situation. A change to its understanding of itself needs support from other experiences. Reading the same exchange ten times still counts as one experience. The prototype’s offline replay lets you inspect a rule that shaped a reply and a personality revision proposed on the strength of several encounters. How to adopt proposals, how much decaying memory to keep, and how a live model will respond in unfamiliar conversations remain open questions. [Five-area replay](docs/memory-replay.en.md) · [Design decisions](docs/design-decisions.en.md)

In one offline replay, a user tells the agent that its advice interrupted their story. When the user has more to say, the agent drops the advice in its draft and asks what happened next. When the user explicitly asks to practice an interview question, the agent starts the practice interview. You can trace both replies to the same feedback and see where the listening rule applies. [Compare the drafts and final replies](docs/memory-replay.en.md)

## Quick start

Install Python 3.14 and open PowerShell in the project root, the folder containing `moss`. The Windows offline demo uses Python’s standard library and the system ICU library. It runs without an API key.

```powershell
python -X utf8 -m moss serve --workspace ".\workspaces\demo"
```

Open the local address shown in the terminal. It defaults to [http://127.0.0.1:8765/](http://127.0.0.1:8765/). The bundled interface and offline demo use Simplified Chinese. In a fresh workspace, send the exact Chinese messages below, one at a time.

| Message to send | English meaning |
| --- | --- |
| 我报名了周日上釉课，编号 007。 | I signed up for Sunday’s glazing class. Its registration number is 007. |
| 我想先看看周末有没有空。 | I’d like to check whether I’m free this weekend first. |
| 周日上釉课的编号是什么？ | What’s the registration number for Sunday’s glazing class? |

The third reply keeps both leading zeros in `007`. Expand **本轮记忆依据** (Memory evidence for this turn) beneath the reply to see the note from the first turn. To read the complete exchanges, select **历史对话** (Conversation history) in the top bar. Press **Ctrl+C** to stop the server. Run the same command again to reopen the workspace. [User guide](docs/user-guide.en.md)

To route model calls through DeepSeek Harness, add `--model dsh` when starting the server. [DSH setup and local testing](docs/user-guide.en.md#deepseek-harness) · [Release notes](RELEASE_NOTES.md#english)

---

The name Ulpiscuit comes from Ulpian (乌尔比安), combining “Ulpi” and “biscuit.”
