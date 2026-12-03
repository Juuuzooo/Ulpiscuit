# Five-Area Memory Replay

[简体中文](五区联动回放.md) · English · [Project home](../README.en.md)

These replays use fictional data, temporary SQLite workspaces, a fixed clock, and offline model stubs. The tables translate the prompts and replies for English readers. The test source contains the exact Chinese strings and assertions. [Five-area tests](../tests/test_five_areas.py).

## Two pottery classes and one clarification

| Turn | User message or action | What the replay verifies |
| --- | --- | --- |
| `sat` | I signed up for Saturday's wheel-throwing class. Its website is `https://example.org/sat`. | The first class gets an event linked to `sat`. |
| `sun` | I signed up for Sunday's glazing class. The number is 007 and the website is `https://example.org/class?id=007&slot=B`. | A second event and exact notes are recorded. |
| `hello` | Long time no see. The test clock has advanced 13 hours and one second. | The old segment includes `sat` and `sun`. The new turn uses the handoff summary. The original URLs are absent from the model calls for this turn. |
| `ask` | What was the link for that class? | The agent asks which of the two classes the user means. It reads no exact notes while the event is ambiguous and creates no third event. |
| `pick` | The Sunday glazing one. | The reply includes `https://example.org/class?id=007&slot=B` exactly. It retrieves note version 1 from `sun`. The explicit reference supplies a second supporting turn, moving the archived event to retained memory. |

## One piece of feedback and two next turns

The two branches start with the same persona clause: “When I care about someone, I want to help them find a solution.” In each branch the test stub supplies a conflicting draft so the checker can be observed.

| Turn | User message | Draft | Checked reply or effect |
| --- | --- | --- | --- |
| `interview` | I didn't make it past my second-round interview. | That sounds upsetting. Shall we go through what happened? | The draft passes. |
| `feedback` | As soon as you started giving advice, I couldn't go on. I hadn't finished telling you. | Go on. I'm listening. | The draft passes and a listening rule is recorded with the user's feedback as its source. |
| `next`, branch 1 | There's one more thing I didn't tell you about that day. | Let's go over which question caused trouble. | Go on. What happened later that day? |
| `next`, branch 2 | I'm finished now. Can we practice an interview question? | Go on. I'll listen first. | The agent asks the user to describe, in two minutes, a problem they solved, what they did, and how it turned out. The explicit request limits the listening rule. |
| `farewell` | When I said goodbye to my roommate, waiting for me to finish helped me see what I would miss. | The offline demo acknowledges the message. | The new feedback supplies independent support for listening. |
| `decision` | Listing the options helped me make that decision. | The offline demo acknowledges the message. | Practical help supplies limiting evidence. The workspace proposes paired revisions to personality and behavior. |

Expand **人格修订提案** (Personality revision proposals) to compare the old and proposed clauses and rules. Here, `feedback` and `farewell` support the revision and `decision` limits its scope. The workspace retains the author's original persona setting while the proposal is pending. [Design decision D6](design-decisions.en.md#d6-personality-and-behavior).

The default offline model also supports a paired comparison. The same “There's one more thing I didn't tell you about that day” prompt gets a listening reply in a workspace with the feedback. A fresh workspace asks whether the user wants to finish the story or talk through it together.

## Failure and retry

One test makes drafting and then checking time out. The page continues to show the last completed turn. Retrying with the same message and ID produces one valid feedback rule and reuses the successful judgment. Another test changes a selected note after a checking timeout. The old draft is invalidated, memory selection runs again, and the final reply uses the corrected value.

```powershell
python -X utf8 -B -m unittest discover -s tests -v
```

[Deletion](../tests/test_forget.py) · [HTTP and model requests](../tests/test_host.py) · [Budget boundaries](../tests/test_short_budget.py) · [Weekly and quarterly maintenance](../tests/test_maintenance_cycles.py)

The release also includes a separate [local DSH integration test](user-guide.en.md#deepseek-harness).
