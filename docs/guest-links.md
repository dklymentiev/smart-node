# Guest links

A guest link lets people from outside talk to one agent in a browser, without an account. Each of them gets
a chat of their own and sees nothing else of the node.

It is off by default. Turning it on opens a page **without sign-in** to the internet, so do it on purpose.

## Turn it on

1. Point the DNS name `guest.<domain>` at the node, like the other names in [public-domain.md](public-domain.md).
2. Run the installer with `--guest-links`. Later updates keep it.
3. In the panel turn on "Accepts strangers" for the agent, and give it only the tools a stranger may cause it to
   use. A guest's turn is trusted least, whatever the guest says about themselves.
4. As the owner make a link: `POST /api/guest-links` with `{"agent": "<slug>", "name": "<what it is for>"}`.
   The answer has the address. It is shown once: the node keeps only its digest.

## Limits of one link

| Field | Default | Meaning |
|---|---|---|
| `days` | 7 | how long the link works |
| `max_guests` | 30 | how many people it lets in |
| `messages_per_day` | 500 | of all its guests together |
| `messages_per_minute` | 6 | of one guest |
| `message_length` | 1000 | letters in one message |

Every message runs the agent and costs what its model costs, so `messages_per_day` is also the limit of the bill.

## Look and close

- `GET /api/guest-links` lists the links with their guests and today's messages. The chats are in the Studio.
- `DELETE /api/guest-links/<id>` closes one: nobody comes in, nobody inside can write, a running turn is stopped.
  The chats stay.
- `sudo bash guest.sh --verify` on the node checks the page; `sudo bash guest.sh --uninstall` closes it for good.
