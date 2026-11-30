# Studio chat contract

Status: draft for owner approval (task 590 follow-up, 2026-11-27).
Scope: a Studio chat with one person, the chat's own agent, and colleagues called into it with @name.
Code and tests are checked against this document. Where the current code does not yet hold a rule, the rule names the defect that closes it (D1 to D9, see the task 590 review).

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
| Sent | the node accepted it (HTTP 2xx, under 1 s) | "Sent" under the bubble | Read |
| Read | an agent took it: the chat agent by its answer, a colleague by taking its call | "Read by Milo, Theo" | final |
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
| Silence (`NO_REPLY`) | nothing in the chat; the message still shows "Read by" (D7: a fast NO_REPLY is drawn as text today) |
| Stopped | what was written before the stop, then "Stopped by you" |
| Error | one calm line with the reason (model busy, limit reached, the chat is too long, the agent could not finish), and "Try again" |
| Cancelled | the queued message is removed with its bubble |
| Not delivered | "This message was not delivered: <reason>." under the person's message, and "Send again" (D1; the delivery guard, section 6) |

### 3.3 A colleague called with @name

| State | Trigger | Looks like | Next |
|---|---|---|---|
| Called | an @name of an agent of this node, in the person's message or an agent's answer | the @name is a link; the colleague is added to "Read by" when it takes the call | Waiting |
| Waiting to start | the colleague is free but has not started | its own bubble: "Waiting for Theo to start" | Working |
| Busy elsewhere | the colleague is in another turn | "Busy with another task; this is next" | Working |
| Working | the colleague's turn runs | the same live line as the chat agent, under the colleague's avatar | Answer, Silence, Stopped, Error |
| Silence | the colleague answers `NO_REPLY` | one muted line: "Theo saw the message and did not reply" | final |
| Stopped | Stop on the colleague's bubble | "Stopped by you" | final (D7: "Stopping" can stick today) |

The colleague's answer is drawn in the chat under its own name. The agent that asked is woken once by that answer and goes on (invariant 5).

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
- **Release gate.** `tests/run-source.sh` runs `tests/chat-group-590.test.sh`, which runs the chat tests of Studio, brin, gateway and core-api. A part whose tools are missing on the machine is reported as "cannot run here", with the missing modules named; it is never counted as a pass.
- **Tests per rule.** Each defect fix (D1 to D9) has a test that fails on the code before it and passes after.

Not yet in place:

- **End-to-end scenarios on a stand** (real gateway, brin, core-api and Studio, a deterministic stub instead of the model): a message during compacting, two messages in a row, a colleague answering first, Stop of the agent and of a colleague, a socket drop, an empty answer and NO_REPLY, a repeated call, a slow core-api. Until they exist, the tests above are unit and component tests, and a test that only reads the source is not evidence of behaviour.
- **A merge-request pipeline in GitLab** that runs the gate and blocks a red merge. It needs a runner with the component environments.
