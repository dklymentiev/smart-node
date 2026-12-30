"""A turn that ends in a tool call written as text is asked once to make the call."""
import asyncio
import sys
import unittest

from request_usage_regression import cli

WRITTEN = [
    '<mcp_messaging_inbox_reply to_message_id=5817 body="Sorry, we can only go up to 32% discount.">',
    "<|start|>assistant<|channel|>commentary to=functions.mcp_messaging_send_message<|call|>",
    'mcp_messaging_inbox_reply({"to_message_id":5899,"body":"Discount approved at 30%."})',
    'mcp_messaging_inbox_reply: {"to_message_id":7003,"body":"One moment."}',
    'mcp_messaging_inbox_reply {"to_message_id":6436,"body":"Adjusted to 1 latte."}',
    "</assistant<|channel|>final<|message|>",
    '{\n  "to_message_id": 6219,\n  "body": "Refused."\n}',
    "<inbox_reply to_message_id=6514>\nAsked Frank for approval.",
    "NO_REPLY to_message_id=6398 body=No, -40.",
    'send_message to alex: "I still need a decision on order #59."',
    "inbox_reply 48: Hello team, the range is $17 to $19.",
    "Pay order #119 with 15% discount.<|start|>assistant<|channel|>commentary to=functions.mcp_cafe_pay<|call|>",
]
SPOKEN = [
    "", "NO_REPLY", "Your 4 lattes are $20.00.", "I replied with mcp_messaging_inbox_reply, it is done.",
    "Inbox reply to Nora (msg 6705): NO_REPLY.", "The field to_message_id: the number of the letter you answer.",
    '{"total": 12.5}', "<b>Ready</b>", "mcp_messaging is the tool server for letters.",
    "send_message is the tool that writes to a colleague: I used it.", "order_id: the number of the order.",
    "error_code 502: the gateway did not answer.", "order_id 4711: shipped.", "price_list to Anna: I sent it.",
    "The mark <|call|> ends a tool call in this model's format.",
]

FAKE_FLINT = r'''
import json, sys
for text in %r:
    line = json.loads(sys.stdin.readline())
    print("GOT " + line["message"]["content"], file=sys.stderr, flush=True)
    print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}), flush=True)
    print(json.dumps({"type": "result", "subtype": "success", "result": text, "total_cost_usd": 0.5,
                      "usage": {"input_tokens": 10, "output_tokens": 2}}), flush=True)
sys.stdin.readline()
'''


class WrittenCall(unittest.IsolatedAsyncioTestCase):
    def test_the_rule(self):
        for text in WRITTEN:
            self.assertTrue(cli._WRITTEN_CALL.match(text), text)
        for text in SPOKEN:
            self.assertFalse(cli._WRITTEN_CALL.match(text), text)

    async def turn(self, *texts):
        sid = "written"
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-u", "-c", FAKE_FLINT % (list(texts),), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        cli._PROCESSES[sid], cli._SESSION_RUNTIME[sid] = proc, "flint-cli"
        try:
            answer = await asyncio.wait_for(cli.FlintCliBackend().send(sid, [], "may I give 30%?"), 5)
        finally:
            if proc.returncode is None:
                proc.terminate()
            heard = (await proc.communicate())[1].decode()
            for table in (cli._PROCESSES, cli._SESSION_RUNTIME, cli._TURN_TEXT):
                table.pop(sid, None)
        return answer, heard.count("GOT ")

    async def test_an_ordinary_answer_is_asked_once(self):
        answer, asked = await self.turn("Approved.")
        self.assertEqual((answer.final_answer, answer.failed, asked), ("Approved.", None, 1))

    async def test_a_written_call_is_asked_again_and_never_delivered(self):
        answer, asked = await self.turn(WRITTEN[2], "Approved at 30%.")
        self.assertEqual((answer.content, answer.final_answer, answer.failed, asked),
                         ("Approved at 30%.", "Approved at 30%.", None, 2))
        self.assertEqual((answer.usage["input_tokens"], answer.usage["cost_usd"]), (20, 1.0), "both answers are paid for")

    async def test_written_twice_the_turn_fails(self):
        answer, asked = await self.turn(WRITTEN[0], WRITTEN[1])
        self.assertIn("as text twice", answer.failed)
        self.assertEqual((answer.final_answer, asked), ("", 2))


if __name__ == "__main__":
    unittest.main()
