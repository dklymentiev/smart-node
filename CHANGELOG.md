# Changelog

Every node release, newest first. The version is the node release recorded in
`RELEASE`, which is the only number describing the whole; component versions
live in their own changelogs under `companions/`.

A release is not finished until its entry exists here. That is enforced rather
than promised: the release path refuses to cut a release whose version has no
section below, and names the missing version when it stops.

1.14.0 is the first public release. Earlier versions were developed privately
and are not listed here.

## [1.16.1] - 2027-01-02

A small release for nodes that talk to people from outside. Before updating, read
[docs/upgrade/1.16.1.md](docs/upgrade/1.16.1.md).

### Changed

- The owner does not wait behind guests. One process of the node is always kept for a person with an account, and
  such a person goes first when the node is full. Guests wait their turn and get their answer.
- A contact without an account gets the same tools as a guest: no shell and no files. The contact is still known:
  their letters reach the agent and the agent sees their conversation. People with an account keep what they had.
- An HTML document with scripts works in the Studio: a roadmap that opens, a calculator. Its page is locked: it
  cannot read the Studio, use your sign-in or load anything from the network, whoever wrote it, and a page that
  leaves for another address is closed. Documents without scripts are shown as before.
- Folders in the Studio document list carry an open or a closed folder icon.

### Fixed

- An update no longer stops at the web readiness checks on a node whose names open only through a VPN.
- An image made by `provision/build-stand-golden.sh` starts on current LXD.
- The document list in the Studio no longer shows every folder a second time, as an empty document.

## [1.16.0] - 2026-12-29

One agent can now serve many people at once, people from outside included, and each of them sees only their
own conversation. Before updating, read [docs/upgrade/1.16.0.md](docs/upgrade/1.16.0.md).

### New

- Guest links. People from outside talk to one agent by a link, each in a chat of their own, on a page without
  sign-in. Off by default, with limits per link: [docs/guest-links.md](docs/guest-links.md).
- An agent can work on several conversations at once. The number is set per agent (`parallel_wakes`) and is 1
  until you raise it. Each conversation is worked by itself; a task still runs alone.
- Announcements (`/api/announcements`). A fact that agents must know at once, such as "the kitchen is closed",
  is put into every turn while it is true. An internal one is not given to a turn with a guest.
- An agent gets its own mailbox when it is created, if you connect your mail server. The node sets a password
  only on a mailbox it made; a mailbox that was there before is left alone.
- Telegram takes photos and documents. A kind it does not take (sticker, voice, video) gets a short answer.
- An agent can show a picture it made in the chat. Pictures keep their shape, open large on a click and can be
  downloaded.
- Debug mode, one switch in Settings, off by default: an administrator sees under a message why its answer was
  late or did not come.

### Who may do what

- What an agent may do depends on who asked. A request from an administrator, a user, a known contact or a
  stranger gets different tools, whatever the agent itself was granted. A stranger or a guest gets no shell,
  files, desktop or reminders and changes no documents. A request passed between agents keeps the rights of
  whoever started it.
- The database keeps a turn for a guest or an ordinary user to its own conversation. A query that forgets to
  ask whose chat it is finds nothing. The installer creates the database account this needs (`sn_turn`).
- Each agent has a switch, "Accepts strangers". It replaces the node-wide `CONTACT_GATE_INBOUND`, and an update
  keeps what each agent did before.
- The node checks the DKIM signature of incoming mail itself. A letter that names a contact and is not signed by
  that contact's domain is treated as a stranger's.
- An administrator changes the rules of their own tenant only.

### Agents asking each other

- The agent writes its answer and the node delivers it. The agent no longer has to name a message number, call a
  tool or say that it is done, so an answer is not lost when the model forgets to.
- A person's question stays open while the agent asks a colleague. The chat shows "Checking", and Telegram or
  mail gets one short line. When the colleague answers, the agent gets the same question again with that answer.
- What a colleague wrote to the agent is not shown in the person's chat.
- A reminder is the question itself, handed over again, and not a letter about it.
- Nobody waits for a colleague who is stopped or cannot be reached: the agent is told and answers the person.
- An answer closes only the question it answers, and only the agent a letter was sent to can answer or close it.

### Chats

- A chat shows no technical errors. When the node is full, a message waits in line; a model that went silent is
  asked once more; a gateway that restarts is waited for. If an answer really did not come, the person reads
  "Could not answer. Your message is saved." with a button to try again.
- `NO_REPLY`, the word an agent ends its turn with to say nothing, does not reach anybody as a message.
- A tool call that a Flint model wrote out as text is not sent to a person. The model is asked once to make the
  call.
- Many people at once are answered sooner: the chat service read the certificate file again for every call.

### Panel, tasks and running a node

- The AI page shows every connected provider, your own model server too. The Events page and the model calls
  follow the node as it works.
- A task notice says what happened to the task, with its number, and nobody is told about their own action.
- On a freshly installed node agents can be given the memory. It ran, but was missing from the list of tools; an
  update adds it to a node that lacks it.
- An update stops when the backup before it failed. `--no-backup` updates without one.
- An agent is free again soon after a restart of the runner or core-api. It could stay busy for half an hour.
- Changing a tool server keeps every field, and saving two agents at once no longer fails for one of them.
- On a full node the limit of agent processes (`SN_CLI_MAX_PROCS`) holds for background work too.

### Changed for integrations

- Gone: `to_person` and `still_working` of the messaging tools and of `comm.sh`, `comm.sh reply --final`,
  `to_relay` of the inbox, and `inbox_reply` in a turn for a chat.
- `send_message` always writes a new letter. A colleague is answered with `inbox_reply` and the message number.
- In the database `claim_agent` and `release_agent` have new arguments; `claim_wake`, `release_wake` and
  `agent_runtime.wake_scope` are gone.
- `POST /api/notify` delivers the words the caller gives it (`subject`, `text`, `link`, `channels`) and wakes
  nobody; the old shape still works. `POST /api/agents/{slug}/wake` takes `task_id`, `title` and `detail`.

## [1.15.6] - 2026-12-13

- Install: a new node whose domain is its own private VPN zone (the `--name mynode --node-domain mynode.sn.vpn` form from the setup guide) gets its Studio again. The route gate read "the node's name resolves, `studio.<name>` does not" as a definitive no and dropped the Studio route, so the install ended with exit 6, "the Studio does not answer on this node". The host's `/etc/hosts` carries only the bare name, and the host does not ask the node's own DNS, which answers every name in that zone but only on the VPN. A name inside a zone the node's DNS answers is now treated as reachable: every VPN client resolves it, and only they use it.

- AI setup: a model address behind Cloudflare connects. The check that runs when you enter a custom address and key (first-run page and AI Gateway) sent Python's default user agent, which Cloudflare refuses with 403 before the request reaches the model; every Runpod proxy address is behind Cloudflare. The 403 was reported as "the address did not accept the key", so a right key looked wrong. The check now names itself, and a 403 from Cloudflare says a proxy refused the request and the key was not checked.

## [1.15.5] - 2026-12-03

- Studio chat list: only a chat with unread messages has a bold title and its last line in full ink; a read one is plain with a muted line. Every title used to be bold, so every chat looked unread.

- Studio chat: a message sent while the agent is still working on an earlier one no longer hides that work. The picked-up turn was dropped as soon as the page had a turn of its own, a queued one included, so the live bubble vanished while the agent kept working.

- Studio chat: an agent's question asked during a new chat's first turn shows in the open chat as it arrives. The page had no last-seen mark for a chat without stored messages and skipped it until a reload.

- Release gates: every planner read in `tools/release.sh` now fails the gate on an HTTP error. Pointed at the planner's own port, which refuses a read without its key, the scope gate reported "no scope items" and the pending-review gate passed on an empty answer. The usage says to read through core-api's `/api/planner`, the default.

- Security: agents can no longer read the node's model credential. `/etc/smart-node/agent-runtime.env` is now `root:smart-node 0640` (it was readable by every agent account); only the gateway reads it. The relay of agents' model calls has no off switch any more (`MODEL_RELAY` removed), and the agent wrapper refuses to start without the gateway's token.

- Where the gateway sends a provider's API calls is now the node's setting, not
  code. Each provider row in the database carries its address; a fresh node
  gets the vendor's, an update never overwrites it, and the owner changes it on
  the AI Gateway page (a router, a proxy, a local server). The gateway's own
  clients for Anthropic, Google and OpenRouter, the Claude CLI's default
  upstream, the OpenRouter fallback on a rate limit, and Flint's OpenAI and
  OpenRouter upstreams all read it. A provider without an address fails with an
  error that says where to set it.

## [1.15.4] - 2026-12-01

Approvals that show everything waiting for the person, agents that ask from a
chat with pictures, and who is working now in the Studio.

- Approvals lists everything that waits for the person, by one rule shared
  with the Dashboard: tasks to approve, tasks in review where they are the
  reviewer, and tasks somebody handed them that are not started yet. A review
  card has Confirm and Send back; a handed task has Done and Not needed.
  Reviews were shown nowhere before, handed tasks only on the Dashboard.
- An opened task that waits says since when, as its card does; the Dashboard
  Today card keeps its count of tasks waiting for approval.
- An agent can ask a question from a chat, without a task: `ask_human` without
  `task_id` in a chat turn. The question card appears in that chat, and the
  person answers right in the card. The agent that asked, or a colleague called
  into the chat within the last day, gets the answer and goes on in the chat. A question from
  another agent's chat is refused.
- The answer to a chat question is delivered to the asking agent by core-api,
  kept until the agent takes it, whichever screen answered it.
- A question can carry pictures: a picture in the text, or a list of pictures
  to tap and pick one. Pictures sit in a row with the answer buttons under
  them; a decided question shows the picture that was chosen. `ask_human` and
  `check_human` return each picture's address and file, so an agent shows or
  uses a picture without making it again.
- Two rules for every agent: when a step fails twice, ask the person instead
  of working around it (no other tool in place of one that refuses, no reading
  credentials or files that are not its own, nothing that costs money); and a
  choice is asked with the form, shaped to be decided at a glance in one tap,
  never as "reply A, B or C" in text.
- The Studio sidebar shows who works now: "Working" with the faces of the
  agents holding a turn, each opening the chat it works in. On a phone the
  count is on the Agents tab.
- The Studio, Planner and Working sections of the sidebar fold on their name,
  remembered in the browser.
- A picture in a chat message is shown at portrait size, and a question card
  keeps to the chat column.

## [1.15.3] - 2026-12-01

Fixes found while updating a node from 1.15.0 to 1.15.2, and the Studio
changes asked for after 1.15.2.

- In a chat, the chat list under the header opens on a phone too: a tap on the
  agent's name at the top. Its first item is "New chat with <agent>", on a
  phone and on a computer.
- A chat's own menu ("...") in that list opens beside the list, which stays
  open; on a phone just under the row. It used to replace the list and hang
  where the list had been.
- "Mark all read" over the Unread list, with the number of unread messages,
  and "Mark as read" on a chat's menu when it has something unread.
- Chat list: the time and the unread count end at one line in every row; on a
  phone the badge on the Unread chip is no longer cut in half.
- Approvals has two tabs, Waiting and Decided, each with its count. Decided
  cards stood among the waiting ones before.
- A question an agent asked is withdrawn when its task is closed while it
  waits: it leaves Waiting, shows "Withdrawn: task closed", and no agent is
  woken on the closed task. A question answered before the close goes on as
  before.
- Every dropdown in the Studio opens the Studio's own menu, in its theme, with
  a check on the chosen item; the browser drew its own list before. The time of
  a reminder is chosen from a list of quarter hours in the same menu.
- Dashboard: the cards of one row keep one height whatever they hold, and the
  scrollbar of a long list sits off the text.
- System status reads healthy when the database answers. It used to require a
  heartbeat that no node ever sent, so every node read unhealthy, and looking
  for it walked the whole event log: 15-25 s on a large node, long enough to
  fail an update's check. The heartbeat script and the status field are gone.
- Installing core-api no longer takes ownership of the tools other components
  keep root-owned under `/srv/tools`. An update where core-api changed and
  communication did not stopped at communication's check ("agent CLI owned by
  root"); communication's contract update now also lays its CLI again, which
  repairs a node an earlier update left that way.
- One portrait was removed from the avatar library.

## [1.15.2] - 2026-11-30

Everything after 1.15.0 is in this release; there is no 1.15.1.

- "Read by" the chat agent appears when the agent is given the message, before
  its answer. It used to appear with the answer. A message waiting behind a
  running turn stays "Sent" until its own turn starts.
- Ticks instead of the "Sent" / "Read by" words under the person's message:
  one tick when sent, two once an agent has read it. Hovering the ticks names
  who read it and when; a click or tap lists the same in a popover. Chat
  history gives `read_at` (each reader's first time) next to `read_by`.
- A message sent to colleagues only shows its ticks too, with every colleague
  it was sent to.
- Read receipts are one record, `sn_core.message_reads`, written by core-api
  when an agent is given a message, instead of being worked out again from
  answers, events and @call states on every history read. Fixed on the way:
  "not delivered" no longer shows as read; a colleague has read only what its
  call showed it; a wake that failed takes its read back. The gateway reports
  the hand-off to core-api (`POST /api/messages/record-read`) instead of
  writing the event log. Existing chats keep their receipts (one-time backfill
  when the table is created).
- A colleague whose wake fails is said to be failing in the chat: "<Name> could
  not start: the model provider is not answering. Next try at HH:MM", instead
  of "Waiting for <Name> to start" for as long as the provider refuses.
- Workflow pictures in the Studio are drawn as a flowchart: straight drops,
  rounded turns, one trunk for all the wires into the same step, loops that
  come back in through the top, no wire under a neighbouring step or through
  a label. They used to be curves that bunched together.
- Approvals: one place for everything waiting for the person's decision. The
  left menu "Approvals" shows cards of the person's HITL requests and of the
  planner tasks waiting for approval, with a count that changes by itself;
  each decision is the same card opened at `/approvals/<id>`. A task is
  approved or rejected there, with who will do it shown beside the buttons as a
  face and changeable from the agent picker; a decided one offers Back where
  the buttons were. Requests are kept in `sn_core.approvals`, reported by the
  HITL delivery worker; the node says `approval.changed` on the live stream.
- Answer an agent's question in the Studio (`SN_HITL_MODE=studio`, the
  default; `device` keeps the separate signing page). An ordinary request is
  confirmed by the person's sign-in: one tap. An important one (assurance
  `fresh`: money, deleting, access, publishing in the person's name) asks for
  that very answer to be confirmed again with a passkey, or the password where
  passwords sign in, good for 120 s; a decline ("cancel") needs no such check.
  Authum tells the node how the person signed in (`Remote-Auth-Method`,
  `Remote-Reconfirm`), believed only beside the proxy proof. The asking agent
  learns the answer and how it was confirmed. Requests default to ordinary.
- A HITL request is a form: an agent gives `ask_human` content blocks (text, a
  quote of a post with its link, HTML) and answer fields (text, number, date,
  a choice from a list shown as options to tap, several choices, a checkbox),
  and each option may carry a note said under it. The Studio draws the request
  with the HITL engine's own renderer (`hitl-form.js`, served from the HITL
  install), so it looks and reads as on the signing page, in light and dark,
  on a phone too. The answer carries the fields, checked by the engine's own
  rules (`caller/hitl_schema.py`, shared by the caller, the bridge and
  core-api); an important answer's confirmation covers the fields too. The
  node itself shows a new request to the person: a card in their chat with the
  asking agent and a short notice from that agent's own Telegram bot, once;
  agents no longer send links.
- Sign-in: the client address is the right-most forwarded entry that is not a
  trusted proxy (`SMART_NODE_TRUSTED_PROXIES`, `cloudflare` or ranges); it was
  the left-most, which a client could write. Password tries are limited per
  name as well as per address. Ten one-time recovery codes, made on the
  settings page, sign in only to add a new passkey. An update keeps password
  sign-in off when it was switched off. Signing in with no page to return to
  lands in the Studio.
- Chat: the reply being written is drawn as markdown, as the finished one, and
  a card or a table appears only when the reply is complete (its raw block no
  longer flashes). A chat list says a card in the last message by what it is
  ("Approval request") instead of its source. The Studio opens the chat you
  were last in on this device.
- The sign-in page puts the way in first and the ways back in under it; a node
  with password sign-in off no longer offers a password reset there. Authum
  image 1.0.21.
- The agent picker (New chat, who does a task) leaves out service identities,
  agent rows with no runtime.
- Three answers or more stack on a phone, so no button label breaks into two
  lines.
- An agent can show a table, a video, a Google document, a picture, a task or an
  approval in a chat with a ```` ```sn-object ```` block; the Studio draws it.
- The agent that asked for a HITL decision learns the answer within about 10 s
  (it could take 40 s): the bridge asks every 5 s and the delivery pass runs
  every 5 s (`HITL_WATCH_SECONDS`, `HITL_DELIVERY_SECONDS`).

## [1.15.0] - 2026-11-28

Upgrade notes: [docs/upgrade/1.15.0.md](docs/upgrade/1.15.0.md).

A Studio chat is now a group chat. What the person sees and what the node
promises are written in [docs/chat-contract.md](docs/chat-contract.md).

- Agents speak in the chat itself. A colleague's answer is shown under its own
  name, not as a copy headed "Answer from". Any agent in a chat can call a
  colleague with @name, the person sees the question and the answer, and the
  agent that asked is woken by the answer and goes on with the person's request.
  Each direction (X calls Y) wakes once until the person writes again, at most
  five names per message, so agents cannot call each other in a loop.
- An agent's @name in any message is a link to that agent's menu.
- The chat's agent is told what arrived in the chat since it last saw it
  (colleagues' answers, reminders, messages sent to one colleague): the newest
  10 rows, at most 8,000 characters, fenced and marked as other people's words.
- Every chat turn is on the bus: the person's message is written when it is
  sent, the answer when the turn ends, however long it ran. Before, a turn that
  outlived the sync window was never recorded (on one node, 47 of 303 turns in
  30 days). The chat is read from the bus alone, so the Studio shows what the
  node holds.
- Sending is accepted at once and the answer arrives on the chat's live events;
  the 285 s wait no longer applies to chats.
- Under the person's message: "Sent", or "Read by" and the agents that took it.
- The live line names the agent and what it does, every second or two:
  "Writing the answer", "Thinking: <its last reasoning line>", the tool in
  words, "Compacting context". Stop is part of the line.
- Every person message gets one outcome: an answer, silence, stopped, error,
  cancelled, or "not delivered". A message dropped because its session was
  renewed while it waited is sent again once. A delivery guard in core-api marks
  a message "not delivered" when it has no outcome after two minutes and nothing
  works on it; a real answer that comes later replaces the mark.
- A turn that answered through its tools, with no words, is no longer shown as
  an error. A quick NO_REPLY is not drawn as text.
- Once a day core-api writes `chat.daily_numbers` to the event log: messages,
  messages without an outcome, "not delivered", duplicates, and the time from a
  message to its turn's start.
- "Thinking" ends when the node says the work ended, checked again every 15 s
  for the chat agent and for colleagues, so a lost event cannot leave it on.
- The chat thread and the message field are 980 px wide (760 px before).
- New permission `internal.desks.tail.read` (a node service, never granted to
  agents) and two partial indexes on `sn_core.messages` for the chat's reads.
- The release gate runs the chat suites of Studio, brin, gateway and core-api
  (`tests/chat-group-590.test.sh`), and a merge request runs the gate in GitLab
  CI.

Not yet: end-to-end scenario tests on a stand with a stub model.

## [1.14.1] - 2026-11-09

Documentation only; nothing on a node changes.

- The quick-start install command in the README and in
  `docs/install-from-github.md` now passes `--node-fqdn`, `--node-domain` and
  `--no-vpn`. Without a node domain Studio has no address, and a clean install
  that followed the old command ended with an error after every check passed.
- The README says where questions and ideas go: GitHub Discussions.

## [1.14.0] - 2026-11-08

Upgrade notes: [docs/upgrade/1.14.0.md](docs/upgrade/1.14.0.md). A node installed as `office` is
not moved by the update; move it by hand first, as that note shows.

- Source is English only. Message and task search stem words with the English
  dictionary for every query (Russian stemming is gone), the failed-turn notice
  is always in English, and voice language aliases are the English and native
  Latin-script names.
- The end-user app is called Studio everywhere, inside as well: the component
  is `companions/studio` (`studio.sh`, `studio.manifest.json`), the service
  `smart-node-studio` in `/opt/smart-node/studio`, logs in
  `/var/log/smart-node/studio`, Traefik files `70-studio.yml` and
  `71-studio-internal.yml`, and the voice setting `SN_STUDIO_URL`. The interface
  says Studio where it said Workspace. Data keys follow: `studio_user` in
  message metadata and the desk API, mesh sources `studio`, `studio-upload`,
  `studio-gdrive`, `studio-chat`, session reason `studio_manual_clean`, and
  the browser draft key `sn-studio-drafts`.
- No compatibility with the office name is kept: `office.<domain>` no longer
  redirects, and a node installed under the old name is not migrated by an
  update. Reinstall such a node, or move it by hand.
- Removed the unused office prototypes `public/next/` and `public/mock/`, the
  old Studio shell (`public/index.html`, `public/js/`, `public/css/`), which
  the server had stopped serving, and the unlinked `public/tasks.html`. The
  tests that read the old shell now read the one that is served
  (`public/next2/`), and describe how it does things: tabs per agent, Start
  clean on the agent page, agent state read on live events, tool words from
  the registry. Studio has no button to start a voice call yet; `/api/me`
  still carries `voiceUrl` for one.
- `studio.sh --uninstall` no longer ends on a helper that does not exist
  (`stage_clear`); a test checks that installers call only defined helpers.
- Removed `companions/screenbox/`: a compose file for a desktop companion whose
  installer and images were never part of this repository.
- `companions/README.md` lists the companions that exist, from their manifests.
  READMEs for core-api, hitl, hitl-upstream, tools, tracking and `_shared`.
  NOTICE lists the approvals service and adapter.
- The memory demo GIF is half the size (3.3 MB).
- The web installer installs what was chosen: Simple, Full or Custom reached the page but
  not the installer, which installed every module. A test now checks the arguments it gets.
- Running the installer again over a container it created says how to continue the install
  in it (`--provider existing --force`), instead of only offering to delete it.
- The source-install runbook says how to put a node on your own computer, WSL included.
- Removed `companions/mesh-image/` and `companions/planner-image/`: memory and
  tracking run as native services and load no image. The update runbook and
  planner's VENDORED no longer send you to copy them.
- CONTRIBUTING says how to run the whole source suite without a node (Linux,
  PostgreSQL binaries, jq, two Python environments, the variables that point
  the tests at them); run that way, all of `tests/run-source.sh` passes.
  Studio's `npm test` runs on Node 22 as well as 20.
- `tools/revendor.sh` no longer defaults to a machine-local source path;
  `--from DIR` is required.
