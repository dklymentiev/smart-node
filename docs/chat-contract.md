# Studio chat contract

Status: in force since 1.15.0.
Scope: a Studio chat with one person, the chat's own agent, and colleagues called into it with @name.
Code and tests are checked against this document. Where the current code does not yet hold a rule, the rule names the defect that closes it (D1 to D9).

## 1. Words

- **Message**: one row on `sn_core.messages` for the desk. The node records every message; the Studio draws only what the node recorded.
- **Turn**: one run of an agent for one person message (the chat agent), or for one call (a colleague).
- **Outcome**: the row that ends a turn. It is one of: answer, silence, stopped, error, cancelled, not delivered.
- **Live line**: the one-line indicator under an agent's avatar and name while its turn runs.

## 2. Invariants

1. Every person message gets exactly one outcome in the chat. The outcome is one of the six kinds in section 1. Silence counts: it is recorded, and it is not drawn (D1, D6).
2. No message is lost, none is shown twice, and messages are shown in the order the node recorded them (D1, D6, D7).
3. "Working" is shown only while the node reports work for that agent in that chat. When the work ends, the indicator ends within 15 s even if an event is lost (D7: colleague bubbles).
4. The live line appears within 2 s of the turn starting.
5. One question to a colleague costs at most 2 agent turns: the colleague's answer, and the asker going on (D4, D5).
6. Authorship comes from the record (`author`, `answered_by`), never from the text. Text from one agent reaches another agent only fenced and escaped (D3).
7. A completed turn is never drawn as an error (D2).

## 3. States the person sees

### 3.1 The person's message

| State | Trigger | Looks like | Next |
|---|---|---|---|
| Sending | Send pressed | the bubble at once, composer cleared | Sent, or Not sent |
| Sent | the node accepted it (HTTP 2xx, under 1 s) | one tick under the bubble, "Sent" in its tooltip | Read |
| Read | an agent was given it, recorded once at that moment in `sn_core.message_reads` by core-api: the chat agent when the gateway hands it its turn (a message waiting behind a running turn stays "Sent") or when its answer is written; a colleague when its wake takes the call, or when it answers or closes a call it found within a wake already running, for the person's messages the call's card showed. A wake that failed takes back the reads of the calls it left unanswered. "Not delivered", a turn that died and a message taken back are never read, also when a later turn is answered. History gives `read_by` (names) and `read_at` (name to the first time it was given the message); `chat.message_read` / `chat.message_unread` tell open pages to look again | two ticks; tooltip "Read by Milo 12:13, Theo 12:14", a click lists the same in a popover | final |
| Queued | another turn of the chat agent is running | the agent's bubble says "Queued, answered after the current turn", with a cross to cancel | Working, or Cancelled |
| Not sent | Studio could not reach the node | the text goes back into the composer, with a note why | the person sends again |

### 3.2 The chat agent's turn

| State | Trigger | Looks like | Next |
|---|---|---|---|
| Thinking | turn started (`agent.turn_started`, live push) | avatar, name, "Thinking", seconds after 10 s | any state below |
| Using a tool | live push with an action | the tool in words ("Reading the warehouse stock") | Thinking, Writing |
| Thinking: ... | live push with the model's thought | the last line of the thought | Writing |
| Writing the answer | text is streaming | "Writing the answer" and the text so far | Answer |
| Compacting context | the node is handing the context over | "Compacting context" | Thinking (the message is then answered, D1) |
| Stopping | the person pressed Stop | "Stopping" | Stopped |
| Reconnecting | the live socket dropped | "Reconnecting" | the state the node reports after reconnect |
| The node is not answering | no answer from the node for 5 s | muted, "No sign of life since 14:05" | the node's state once it answers |

Outcomes of the chat agent's turn:

| Outcome | Looks like |
|---|---|
| Answer | the text, signed with the agent's avatar and name |
| Silence (`NO_REPLY`) | nothing in the chat; the message still shows two ticks (D7: a fast NO_REPLY is drawn as text today) |
| Stopped | what was written before the stop, then "Stopped by you" |
| Error | one calm line with the reason (model busy, limit reached, the chat is too long, the agent could not finish), and "Try again" |
| Cancelled | the queued message is removed with its bubble |
| Not delivered | "This message was not delivered: <reason>." under the person's message, and "Send again" (D1; the delivery guard, section 6) |

### 3.3 A colleague called with @name

| State | Trigger | Looks like | Next |
|---|---|---|---|
| Called | an @name of an agent of this node, in the person's message or an agent's answer | the @name is a link; the colleague is added to the readers when it takes the call | Waiting |
| Waiting to start | the colleague is free but has not started | its own bubble: "Waiting for Theo to start" | Working |
| Busy elsewhere | the colleague is in another turn | "Busy with another task; this is next" | Working |
| Working | the colleague's turn runs | the same live line as the chat agent, under the colleague's avatar | Answer, Silence, Stopped, Error |
| Silence | the colleague answers `NO_REPLY` | one muted line: "Theo saw the message and did not reply" | final |
| Stopped | Stop on the colleague's bubble | "Stopped by you" | final (D7: "Stopping" can stick today) |
| Could not start | the Runner could not wake the colleague (agent.wake_failed; agent.broken when it gave up) | "Theo could not start: the model provider is not answering. Next try at 21:46" (no time after it gave up) | Working, or final |

An agent brings a colleague into the chat only with a supervisor's or the owner's permission. A question it asks with send_message is internal mail (owner, 2026-12-23): the chat shows that the colleague works, never the question or the answer; the asker is woken by the answer and goes on in the chat. Every later turn in the chat is told how the agent's own questions stand (whom, when, waiting or answered), never what the colleague wrote.

The colleague's answer to an @name call is drawn in the chat under its own name. The agent that asked is woken once by that answer and goes on (invariant 5).

### 3.4 Objects and approvals in a chat

An agent shows something instead of describing it by putting a block ```` ```sn-object ```` with one JSON object in its message. The Studio draws it; the agent never sends markup.

| Type | Agent gives | The chat shows |
|---|---|---|
| table | `columns`, `rows` | a table, 50 rows at most and "and N more rows"; every cell as text |
| video | `url` | a YouTube video in a no-cookie frame; a video of the node played in place; any other address a link card |
| page | `url`, `title` | a Google Docs/Sheets/Slides/Drive file as its preview; any other page a link card |
| image | `url` | a picture of the node itself (under `/api/` or `/avatars/`); any other address a link card (it would learn who opened the chat); a path on the node's disk a note that the picture was not published. A file of the agent's own is published with the HITL companion's `show_picture`, which stores it among the chat's files and returns the block |
| task | `id` | a card read from the planner with the viewer's rights: title, stage; one waiting for approval opens its approval page |
| approval | `request_id` | a card read from the node: title, who asks, deadline, state; it opens its approval page |

Only the id of a task or an approval comes from the agent; title, text and state never do. Anything that does not parse stays the code it was. A card changes by itself when the node says the approval changed (`approval.changed`).

An approval has one page, `/approvals/<id>` (a HITL request id or a task number), reached from the left menu "Approvals" (cards of everything waiting for the person, with a live count), from a card in a chat, and from the link an agent sends to Telegram (`ask_human` gives the agent this page). A task is approved or rejected there (a rejection needs a reason); a HITL request is signed on the decide page with the person's passkey. The agent that asked is woken with the answer: a HITL answer is collected within about 10 s (the bridge asks every 5 s, the delivery pass runs every 5 s), a task decision at once.

## 4. Failure cases

| What fails | What the person sees | Rule |
|---|---|---|
| The node is down when sending | text back in the composer, "Could not reach the node" | no message is recorded, nothing to answer |
| The session is retired by a context handoff while the message waits | the message is answered in the new session; if that fails, "not delivered" | D1 |
| The answer write times out but commits | one person message, one answer | D6: writes carry an idempotency key |
| The model fails (limit, overload, too long) | the calm line from 3.2, "Try again" | the raw API line stays in the event log |
| The live socket drops | "Reconnecting", then the node's state | the page reads the state again on reopen |
| An event is lost | the indicator still ends | the 15 s reconcile covers the chat agent and colleagues (D7) |
| A colleague is disabled | the asker is told the colleague is unavailable, not "you already called" | D4 |
| A second question to the same colleague before the person writes again | it reaches the colleague, or the asker is told plainly that it did not | D4 |

## 5. Timing

| What | Limit |
|---|---|
| Send accepted | under 1 s (`wait_seconds=1`), the answer comes later on the live events |
| Live line after the turn starts | 2 s |
| Live line changes | at least every few seconds while the agent works |
| "The node is not answering" | after 5 s without an answer from the node |
| A lost "working" ends | within 15 s (reconcile) |
| A dead socket is reopened | after 70 s without a tick (the server ticks every 25 s) |
| Not delivered | at most 2 minutes after the message, when it has no outcome and no live turn (the delivery guard, section 6) |

## 6. How this is checked

What holds today, and what does not yet. This section says which is which; it
is updated when that changes.

In place:

- **Delivery guard** (core-api `delivery_guard.py`, every 30 s). A person message with no outcome, older than 2 minutes, whose chat the gateway does not report at work, gets "not delivered" in the chat, once. It reads only the bus, so a restart of the gateway or brin loses nothing. A pass that cannot read the gateway marks nothing.
- **Daily numbers on the node.** Once a day the guard writes `chat.daily_numbers` to the event log: messages, messages with no outcome, "not delivered", duplicate person messages, and the time from a message to its turn's start (median and worst). The target for no outcome and duplicates is zero.
- **Release gate.** `tests/run-source.sh` runs `tests/chat-group.test.sh`, which runs the chat tests of Studio, brin, gateway and core-api. A part whose tools are missing on the machine is reported as "cannot run here", with the missing modules named; it is never counted as a pass.
- **Tests per rule.** Each defect fix (D1 to D9) has a test that fails on the code before it and passes after.

Not yet in place:

- **End-to-end scenarios on a stand** (real gateway, brin, core-api and Studio, a deterministic stub instead of the model): a message during compacting, two messages in a row, a colleague answering first, Stop of the agent and of a colleague, a socket drop, an empty answer and NO_REPLY, a repeated call, a slow core-api. Until they exist, the tests above are unit and component tests, and a test that only reads the source is not evidence of behaviour.
- **A merge-request pipeline in GitLab** that runs the gate and blocks a red merge. It needs a runner with the component environments.
