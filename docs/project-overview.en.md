# About Ulpiscuit

[简体中文](项目简介.md) · English · [Project home](../README.en.md)

A local, five-area memory framework for companion agents. It preserves experiences and exact notes, uses feedback to shape future replies, and proposes personality revisions based on multiple experiences.

What happens the next time a user speaks after telling an agent, “As soon as you started giving advice, I couldn't go on”?

Ulpiscuit keeps the latest exchange in a short-term window and gradually summarizes earlier experiences into long-term memory. Details that need to be exact, such as a reference number or link, go into notes that can be retrieved by event. Two other areas hold the agent's self-understanding and the ways it has learned to respond. Each turn uses a separate model call to select relevant memories and plan new records. Before the draft is shown, a checker uses the behavior rules that apply to the current request.

One offline replay follows the user who says they hadn't finished talking about an interview. When they say they have more to tell, the checked reply gives them room to continue. When they explicitly ask to practice an interview question, it gives them one. In another replay, the system asks which of two pottery classes the user means, then retrieves the full link for the right one. [Turn-by-turn replay](memory-replay.en.md).

The prototype runs offline on Windows with Python 3.14 and requires no API key. Independent experiences in the demo can support a proposal to revise personality and behavior rules, with the original supporting and limiting evidence available for inspection. Behavior with a real model in unfamiliar conversations remains to be evaluated. [Quick start](../README.en.md#quick-start) · [Developer essay](why-a-whole-life.en.md).
