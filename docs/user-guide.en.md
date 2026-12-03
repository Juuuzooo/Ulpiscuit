# Ulpiscuit User Guide

[简体中文](使用指南.md) · English · [Project home](../README.en.md)

## Start and reopen a workspace

Open PowerShell in the project root. The Python module is named `moss`. The tested setup uses Windows, Python 3.14, and the system ICU library for counting visible characters. The offline mode requires no third-party Python packages.

```powershell
python -X utf8 -m moss serve --workspace ".\workspaces\demo"
```

Open the address printed in the terminal. By default it is [http://127.0.0.1:8765/](http://127.0.0.1:8765/). For a persistence demo, send `虚构陶艺课编号 007` (fictional pottery class number 007). Once it replies, stop with **Ctrl+C**, restart using the same command, and refresh the page. Send `上一轮我说了什么？` (What did I say last turn?), including the full-width question mark. The offline model repeats the message with `007` intact. The current model mode is shown at the top of the page.

To create a named persona, run these commands. On the page, send `你叫什么名字？` (What's your name?) to check it.

```powershell
python -X utf8 -m moss init --workspace ".\workspaces\ferngreen" --persona-name "Ferngreen"
python -X utf8 -m moss serve --workspace ".\workspaces\ferngreen"
```

Edit `PERSONA.md` in the workspace to set up the persona. Its first-level heading supplies the name. The host derives versioned behavior rules from the body and tracks which clauses they came from. Draft generation uses the name, and the checker reads the rules relevant to each turn. Over time, independent experiences can support paired proposals to revise the persona and its behavior rules. Expand **人格修订提案** (Personality revision proposals) or use `inspect` to see supporting and limiting evidence. [Decision D6](design-decisions.en.md#d6-personality-and-behavior).

In a fresh workspace, send these exact messages one by one to try note retrieval.

1. `我报名了周六拉坯课`
2. `我报名了周日上釉课，编号 007，网址 https://example.org/class?id=007&slot=B 。`
3. `上次那门课的链接呢？`
4. `周日上釉那门`

The first two messages register separate pottery classes. The third requests a link and the fourth clarifies which class. Expand **本轮记忆依据** (Memory evidence for this turn) below the reply to check the event, note version, and source turn.

Each workspace has its own `moss.sqlite3`. Change `--workspace` to switch folders. If the port is busy, add `--port 0` and open the printed address. If you run a different workspace on the same port, reconnect the old browser tab and retype any unsent message in the new session.

```powershell
python -X utf8 -m moss init --workspace ".\workspaces\demo"
python -X utf8 -m moss inspect --workspace ".\workspaces\demo"
python -X utf8 -m moss inspect --workspace ".\workspaces\demo" --area notes
```

The five valid areas are `short_term`, `long_term`, `personality`, `behavior`, and `notes`. The general `inspect` report also shows archival and recall summaries, personality proposals, maintenance changes, and processing logs. Add `--turn "<turn ID>"` to check the event and rule versions used in a published reply.

Before drafting, Ulpiscuit checks the online model's memory selection, including its JSON structure, quoted evidence, and memory references. If parsing or validation fails, the model gets the specific error and a chance to correct its selection. A timeout or temporary API failure can also trigger a retry. This step adds at most one potentially billable request per submission. If the failure persists or your credentials are invalid, the page shows the error and keeps the original message and turn ID for **重试本轮** (Retry this turn).

## Review conversation history

Expand **历史对话** (Conversation history) on the local page to see completed user messages and final replies, newest first. Select **加载更早对话** (Load earlier turns) to keep browsing. The workspace database stores the full text in a separate table for local review. Model calls continue to use the short-term window and the existing five-area memory flow.

Upgrading an older workspace imports the most recent exchange if its full text is still available. Earlier exchanges preserved only as summaries cannot be reconstructed verbatim. The new version saves each successfully published exchange automatically.

## The 13-hour handoff

The interval runs from the last committed reply to the first arrival of a new message. Reopening the service or retrying the same turn leaves that interval unchanged.

| Elapsed time | Memory used in the next turn |
| --- | --- |
| At most 13 hours | The last full exchange, earlier summaries from the same conversation segment, and its handoff summary if present. The latest exchange and its new summary are deduplicated. |
| More than 13 hours | A batch containing the old segment is prepared and classified into long-term memory. The new segment starts with the incoming message and a short handoff summary. |

Handoff summaries are capped at 130 visible characters, including punctuation. An overlong model response gets one compression attempt. If that still exceeds the limit, the turn stays pending for retry. Interrupted archiving retains the old window and completed checkpoints. Once events, notes, and major experiences commit together, the batch is marked `classified`. See `handoffs` in `inspect` for its source turns and triggering turn.

Earlier summaries in the same segment have a separate 1,300-token budget for memory selection and draft generation. The system compresses only above the limit and keeps the original summaries and note references. An adapter can supply `count_summary_tokens(text)`. The built-in adapters conservatively estimate using UTF-8 bytes of the semantic-summary JSON.

```powershell
python -X utf8 -B -m unittest discover -s tests -p test_handoff.py -v
```

## Inspect long-term memory and exact notes

An event supported by one explicit user turn enters `decay` at archival. Explicit evidence in two different user turns moves that event to `retained`, within or across batches. Retellings and internal lookups add no evidence. A major event requires an explicit report of significant impact on the user's life. Missing causes or outcomes are recorded as unknown. Notes retain exact values and their sources.

```powershell
python -X utf8 -m moss inspect --workspace ".\workspaces\demo"
python -X utf8 -m moss inspect --workspace ".\workspaces\demo" --event "<record_id from events>"
python -X utf8 -m moss inspect --workspace ".\workspaces\demo" --area behavior
```

The first command lists event classifications and source references. The second follows an event to its current note versions. Events backed only by legacy summaries retain their existing provenance. New turns can distinguish fictional dialogue from a user's lived experience.

## Correct or delete an event

If the event has been identified, send `周日上釉课的编号从 007 更正为 008。` to correct the Sunday glazing class number. Future lookups use the new value and continue to return the exact URL.

Preview permanent deletion locally and review the affected turns, records, and pending messages. To execute, use the confirmation code from that preview. Generate a fresh preview after relevant changes to the workspace.

```powershell
python -X utf8 -m moss forget --workspace ".\workspaces\demo" --event "<event ID>"
python -X utf8 -m moss forget --workspace ".\workspaces\demo" --event "<event ID>" --confirm "<confirmation code>"
```

Deletion removes traceable derived material, including dialogue, older note versions, evidence, and pending drafts. A pending user message that itself contains the deleted title or value is canceled. The command preserves data and explains why if unrelated events share an inseparable source or a legacy turn lacks the dependency records needed to trace deletion.

## Run maintenance

Create a UTF-8 JSON file with a maintenance policy. For example, `{"profile":"calendar-codepoints-v1","quarterly":true,"capacity_records":10}` enables quarterly compression and caps decaying memory at ten event records. This policy uses three calendar months on a UTC schedule. It halves summary lengths by Unicode code point and rounds counts and lengths up. Offline compression keeps a prefix and marks the omission. Repeated runs are deduplicated by period.

```powershell
python -X utf8 -m moss maintain --workspace ".\workspaces\demo" --policy ".\policy.json" --origin "2026-01-31T00:00:00Z" --as-of "2026-07-31T00:00:00Z"
```

The `weekly` policy explicitly sets the observation period, turn counts for candidacy and promotion, distinct days required for promotion, inactivity before demotion, and per-event rules. Chatting does not run periodic maintenance automatically. Production policy settings are still open. [Maintenance tests](../tests/test_maintenance_cycles.py).

## DeepSeek Harness

Start Ulpiscuit with `--model dsh` to send all model operations through DeepSeek Harness using the official Python SDK. This covers memory selection, drafting, response checking, summarization, compression, handoffs, and event matching. Ulpiscuit provides the context for each operation and displays the resulting conversation and memory evidence in its own web interface.

Open PowerShell in the project root and install the SDK version used by the adapter.

```powershell
python -m pip install deepseek-harness-sdk==0.2.3a3
```

### Test the DSH integration locally

The SDK sends requests to a local model stub that supplies fictional replies and uses test credentials. No DeepSeek API key is required.

```powershell
$env:ULPISCUIT_TEST_DSH = '1'
python -X utf8 -B -m unittest discover -s tests -p test_dsh.py -v
Remove-Item Env:ULPISCUIT_TEST_DSH
```

A passing run reports `Ran 1 test` and `OK`. The test simulates two turns 14 hours apart and checks eight requests covering memory selection, drafting, response checking, summarization, and the handoff summary. If it reports `skipped`, check that you set the test flag in the same PowerShell session.

### Check the live model in the browser

Open a new PowerShell window in the project root. Run the following commands and paste your DeepSeek API key at the masked prompt. Start with a fresh workspace. Choose a new folder name if you have already used `dsh-check`. The default model is `deepseek-v4-flash`. To select another available model, set `MOSS_DSH_MODEL` before starting the server. Each message triggers several model requests at your provider’s rates.

```powershell
$dshKey = Read-Host 'DeepSeek API key' -AsSecureString
try {
    $env:DEEPSEEK_API_KEY = [System.Net.NetworkCredential]::new('', $dshKey).Password
    python -X utf8 -m moss serve --workspace ".\workspaces\dsh-check" --model dsh
} finally {
    Remove-Item Env:DEEPSEEK_API_KEY -ErrorAction SilentlyContinue
    $dshKey.Dispose()
}
```

Open the local address printed in the terminal and check that the page header reads `DeepSeek Harness · <model name>`. Send the following fictional messages one at a time, waiting for the final reply after each.

1. `我复试落选了。` (“I didn’t make it through the interview.”)
2. `你刚才一给建议，我就说不下去了。我其实还没讲完。` (“When you started giving advice, I couldn’t keep talking. I hadn’t finished.”) Expand **本轮记忆依据** (Memory evidence for this turn) and note the ID beside **本轮形成规则** (Rule created this turn).
3. `那天还有一件事我没说` (“There’s something else about that day I haven’t told you.”) See whether the response invites you to continue. Expand the evidence again and check whether it lists the same rule and its source turn.

Live models vary in their wording. If the reply makes room for the user to continue but the evidence omits the rule from the second turn, only the conversational outcome has been demonstrated. If a call fails, click **重试本轮** (Retry this turn) with the same model configuration. Press Ctrl+C to stop the service when finished.

Each operation starts in a disposable Harness home with tools and Harness session-log upload disabled. The model provider receives the input and memories selected for that operation. [Official SDK documentation](https://github.com/deepseek-ai/deepseek-harness/tree/master/python/sdk).

## Configure a model API

The host supports a `POST /chat/completions` adapter. Substitute your service URL and model name below. If your service requires a key, set `MOSS_API_KEY` in the environment before you start the server. With a remote service, the host sends the current input and selected memory to that endpoint.

```powershell
$env:MOSS_API_BASE = 'http://127.0.0.1:8000/v1'
$env:MOSS_API_MODEL = 'your-local-model'
python -X utf8 -m moss serve --workspace ".\workspaces\api-demo" --model api
```

The first turn normally makes three separate calls for memory selection, drafting, and response checking. Subsequent turns can add summarization, compression, handoff, or matching legacy records. If checking fails, use **重试本轮** (Retry this turn). Restart with the same configuration to resume from a checkpoint. The host uses the turn ID to prevent duplicate published replies. If a process exits after the model responds but before the local commit, that model call may be repeated.

## Run tests

```powershell
python -X utf8 -B -m unittest discover -s tests -v
```

The suite uses temporary workspaces, fictional data, and local loopback HTTP. It covers all five areas, adapter requests, time and token boundaries, concurrent retries, legacy storage upgrades, and scheduled maintenance. [Turn-by-turn replay](memory-replay.en.md).

The project creator designed the five areas, memory flow, and acceptance scenarios. Codex implemented the local host, storage, web interface, and verification cases.
