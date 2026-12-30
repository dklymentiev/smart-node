#!/usr/bin/env bash
#
# While an agent asks a colleague the chat shows a sign, not an English sentence.
#
# THE PROPERTIES, run on the real drawStored of the Studio:
#   1. a row the node marks as checking is drawn as a state, without its words
#   2. the sign goes away with the next words of an agent, and only with them: the
#      person writing on, or a report nobody is shown, leaves it
#
#   tests/studio-chat-checking-sign.test.sh
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
D=$(mktemp -d); trap "rm -rf \"$D\"" EXIT
cat > "$D/run.js" <<"JS"
const fs = require("fs"), src = fs.readFileSync(process.argv[2], "utf8");
const i = src.indexOf("function drawStored("), body = src.slice(i, src.indexOf("\nasync function loadHistory", i));
const kids = [], node = (cls) => ({ className: cls, textContent: "", dataset: {}, remove() { kids.splice(kids.indexOf(this), 1); } });
const thread = { appendChild: (e) => (kids.push(e), e),
  querySelectorAll: (q) => kids.filter((e) => e.className.split(" ").includes(q.slice(1))) };
const bubble = (role, html) => { const e = node("sn-msg--" + role); e.textContent = html; return thread.appendChild(e); };
const draw = new Function("thread", "document", "bubble", "window", "esc", "userHtml", "stampTime", "usedLine", "readLine", "stoppedNote",
  body + "; return drawStored;")(thread, { createElement: () => node("") }, bubble, {}, String, String, () => {}, () => {}, () => {}, () => "");
const signs = () => kids.filter((e) => e.className.includes("is-checking")).length;
const bad = [], want = (ok, what) => { if (!ok) bad.push(what); };
draw({ role: "user", content: "Fifty lattes?" });
draw({ role: "assistant", content: "One moment, I am checking.", checking: true });
want(signs() === 1 && kids[1].className.includes("sn-status--work"), "the sign is not drawn as a state");
want(!kids.some((e) => e.textContent.includes("One moment")), "the sentence is on the screen");
draw({ role: "user", content: "Hello?" });
want(signs() === 1, "the person writing on took the sign away");
draw({ role: "assistant", content: "Waiting for Nora.", silent: true });
want(signs() === 1, "a report nobody is shown took the sign away");
draw({ role: "assistant", content: "One moment, I am checking.", checking: true });
want(signs() === 1, "two signs at once");
draw({ role: "assistant", content: "You get 15%." });
want(signs() === 0, "the sign stays after the answer");
bad.forEach((b) => console.log("  FAIL " + b));
process.exit(bad.length ? 1 : 0);
JS
if node "$D/run.js" "$REPO/companions/studio/public/next2/js/app.js"; then echo "PASS"; else echo "FAIL"; exit 1; fi
