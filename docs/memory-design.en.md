# Memory Framework Design

[中文设计原稿](../具体记忆框架设计.txt) · English summary · [Project home](../README.en.md)

Ulpiscuit models five interacting areas of memory for long-running conversations with a companion agent.

| Area | Purpose |
| --- | --- |
| Short-term window | Keep the latest complete exchange and source-linked summaries of earlier turns. Summaries describe who was involved, what happened, what came of it, and what the user emphasized. |
| Long-term memory | Organize archived events into recent, decaying, and retained memory. Recalled memories can return to recent storage. Recurring events can be distilled into compact records and reviewed as candidate habits. |
| Core personality | Keep a readable account of what the agent values and how it understands its approach to others. Independent experiences can support proposed changes to this account and to the rules derived from it. |
| Behavioral memory | Store significant experiences and rules grounded in them. Each rule specifies who it applies to, when it applies, what it permits, and the source turn. A checker uses applicable rules before a reply is published. |
| Notes | Store exact details such as names, reference numbers, and URLs. An event can point to its current note versions so those details can be retrieved verbatim. |

When a new message arrives more than 13 hours after the last committed reply, the old segment is prepared for archival. At most 130 visible characters of handoff summary carry the conversation forward. Within a segment, earlier summaries have a 1,300-token context budget.

The proposed decay policy compresses the older half of decaying memories every three months and trims the oldest 10% at capacity. Recurrent patterns may be promoted to behavioral memory. Exact production thresholds and the policy for adopting personality proposals are still open. [Design decisions](design-decisions.en.md).

One direct piece of feedback can change how the agent responds to the same user in the current situation. A wider change to its self-understanding needs evidence from distinct situations, including evidence that limits the scope of the proposed change. Retrieving or repeating the same memory adds no new evidence. If the user corrects the system's interpretation, the underlying record provides a way to reassess the rule. [Five-area replay](memory-replay.en.md).
