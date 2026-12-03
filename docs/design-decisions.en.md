# Ulpiscuit V1 Design Decisions

[完整中文决策记录](decisions.md) · English summary · [Project home](../README.en.md)

These decisions record the design and the scope agreed at the initial handoff. See the replay for what the prototype has subsequently demonstrated. [Five-area replay](memory-replay.en.md).

| Decision | Design and open questions |
| --- | --- |
| D1. Local workspace | Each folder holds one persona and its five memory areas for one user. Reopening the folder resumes access to that state. Permanent deletion requires the user's confirmation. Memory inheritance when switching models and retention policy are still open. |
| D2. Conversation handoff | Measure time from the last committed reply to arrival of the next new message. An interval of exactly 13 hours stays in the same segment. A longer interval starts archival and a new segment. The handoff summary may contain up to 130 visible characters. Earlier summaries in the same segment have a 1,300-token budget. |
| D3. Event importance | Two different user turns with explicit evidence for the same event qualify it for retention. The user must explicitly describe significant life impact for a major memory. Record unknown causes or outcomes as unknown. Habit thresholds remain open. |
| D4. Memory decay | The design calls for compressing the older half every three months, trimming the oldest 10% at the capacity line, and returning recalled memories to recent storage. Calendar conventions, units, rounding, and production capacity remain open. |
| D5. Retrieval and corrections | Use an event to find exact linked notes. A dedicated model call selects memories before the draft and determines where to record new information. Policies for candidate limits, clarification, and which derived records need updating after corrections remain open. |
| D6. Personality and behavior | One clear interaction can change a context-specific rule. A proposal to revise personality draws on independent evidence and reviews related behavior rules at the same time. Adoption and activation remain open. |
| D7. Host and models | The prototype uses a local web interface, Python, and SQLite. The offline stub is the default. Live model evaluation depends on the selected service, version, and test scope. |

## D6 Personality and Behavior

When a user says the agent cut them off with advice, keep a traceable record of the user's feedback and the original reply. Compare two next turns from the same starting point. When the user wants to finish their story, the agent gives them space. When the user asks to practice, it helps directly. This can happen while the original self-description is still in effect.

When independent interactions favor both listening and practical help, show the old personality clause, the new proposal, the related behavior rules, and evidence supporting or limiting the change. Repeating or retrieving the same interaction does not create new evidence. The two-turn threshold in D3 governs event retention and does not determine when personality may change.

Once adoption is defined, a further acceptance test can start from identical workspaces with and without those later experiences and compare how they respond to a new topic. Inspect which clauses and source turns informed each reply and whether the agent continues giving advice when explicitly asked.

## Handoff acceptance example

Say the user provided a pottery course number `007` and a full signup URL, then said they wanted to check their weekend availability before enrolling. Each exact note points to the first user turn. At 13 hours and one second after the last committed reply, the next user message triggers an archive batch for the old segment. The new turn uses the handoff summary. A later query can retrieve the entire URL through the original course event. A vague remark about weekend availability alone supplies no second explicit mention of that course.
