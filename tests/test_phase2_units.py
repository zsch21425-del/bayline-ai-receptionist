"""Phase 2 building blocks: the OpenAI-compatible LLM client, memory, guard, departments, texts."""
import asyncio
import json
import unittest
from datetime import date

from openai.types.chat import ChatCompletionChunk

from agent import departments as DEP
from agent.config import Config
from agent.guard import Guard
from agent.llm import NotConfigured, OpenAICompatLLM, chat_tools
from agent.memory import CustomerMemory, phone_key
from agent.session import norm_ref
from agent.sms import confirmation_text
from agent.tools import RELAY_TOOLS, SMS_TOOLS
from tests.helpers import CALLER, NOW


def chunk(i, content=None, tool_calls=None, finish=None):
    return ChatCompletionChunk.model_validate({
        "id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m",
        "choices": [{"index": 0, "delta": {"content": content, "tool_calls": tool_calls}, "finish_reason": finish}]})


class FakeStream:
    def __init__(self, chunks):
        self.chunks, self.closed = list(chunks), False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.chunks:
            raise StopAsyncIteration
        return self.chunks.pop(0)

    async def close(self):
        self.closed = True


class FakeOpenAI:
    def __init__(self, chunks):
        self.kw, self.stream = None, FakeStream(chunks)
        outer = self

        class Completions:
            async def create(self, **kw):
                outer.kw = kw
                return outer.stream

        self.chat = type("Chat", (), {"completions": Completions()})()


class LLMClient(unittest.IsolatedAsyncioTestCase):
    async def test_streams_text_and_assembles_tool_call_deltas(self):
        fake = FakeOpenAI([
            chunk(0, content="One moment "), chunk(1, content="while I check."),
            chunk(2, tool_calls=[{"index": 0, "id": "call_a", "type": "function",
                                  "function": {"name": "find_", "arguments": "{\"date\": "}}]),
            chunk(3, tool_calls=[{"index": 0, "function": {"name": "times", "arguments": "\"2027-01-07\"}"}}]),
            chunk(4, finish="tool_calls")])
        llm = OpenAICompatLLM("https://api.x.ai/v1", "k", "grok-fast", client=fake, temperature=0.2, max_tokens=99)
        out = [ev async for ev in llm.stream([{"role": "user", "content": "hi"}], RELAY_TOOLS)]
        self.assertEqual(out[:2], [{"type": "text", "text": "One moment "}, {"type": "text", "text": "while I check."}])
        self.assertEqual(out[2], {"type": "tool_calls", "calls": [
            {"id": "call_a", "name": "find_times", "arguments": "{\"date\": \"2027-01-07\"}"}]})
        self.assertTrue(fake.stream.closed)
        self.assertEqual((fake.kw["model"], fake.kw["stream"], fake.kw["temperature"], fake.kw["max_tokens"]),
                         ("grok-fast", True, 0.2, 99))
        self.assertEqual(fake.kw["tools"][0]["function"]["name"], "find_times")

    async def test_no_key_no_call(self):
        llm = OpenAICompatLLM("https://api.x.ai/v1", "", "m")
        with self.assertRaises(NotConfigured):
            [ev async for ev in llm.stream([], [])]

    def test_chat_tools_shape(self):
        t = chat_tools(SMS_TOOLS)
        self.assertEqual([x["function"]["name"] for x in t],
                         ["find_times", "book_service", "move_booking", "cancel_booking", "take_message"])
        self.assertEqual(t[0]["type"], "function")
        self.assertIn("properties", t[0]["function"]["parameters"])
        self.assertEqual(chat_tools(t), t)                        # already chat-shaped passes through


class MemoryStore(unittest.TestCase):
    def test_remember_upcoming_greeting_and_persistence(self):
        import tempfile
        d = tempfile.mkdtemp()
        m = CustomerMemory(d)
        self.assertEqual(m.greeting(CALLER, NOW.date(), "Bayline Auto Care", "default"), "default")
        m.remember_booking("5555550142", "Sam", "Rivera", {"ref": "BAC-11111", "date": "2027-01-07",
                                                            "time": "10:30 AM", "service": "Brake Inspection",
                                                            "status": "confirmed"})
        m.remember_booking(CALLER, "Sam", "Rivera", {"ref": "BAC-22222", "date": "2026-12-01", "time": "9:00 AM",
                                                      "service": "Oil & Filter Change", "status": "confirmed"})
        m2 = CustomerMemory(d)                                     # survives a restart
        self.assertEqual([b["ref"] for b in m2.upcoming(CALLER, NOW.date())], ["BAC-11111"])
        g = m2.greeting(CALLER, NOW.date(), "Bayline Auto Care", "default")
        self.assertTrue(g.startswith("Hi Sam, thanks for calling Bayline Auto Care. I'm Ava, the shop's AI assistant."))
        self.assertIn("brake inspection on Thursday, January 7th at 10:30 AM", g)
        block = m2.prompt_block(CALLER, NOW.date())
        self.assertIn("Returning customer: Sam Rivera", block)
        self.assertIn("BAC-11111", block)
        m2.update_booking("BAC-11111", status="cancelled")
        self.assertEqual(m2.upcoming(CALLER, NOW.date()), [])
        self.assertEqual(phone_key("(555) 555-0142"), CALLER)
        self.assertEqual(phone_key("12"), "")


class GuardLimits(unittest.TestCase):
    def test_caller_and_total_limits(self):
        t = [1000.0]
        g = Guard(Config(calls_per_caller_per_hour=2, calls_per_caller_per_day=3, calls_per_day_total=5,
                         max_concurrent_calls=10), clock=lambda: t[0])
        self.assertEqual([g.allow_call(CALLER)[0] for _ in range(3)], [True, True, False])
        self.assertEqual(g.allow_call(CALLER), (False, "caller hourly limit"))
        t[0] += 3700                                               # next hour: 3rd call of the day is fine
        self.assertTrue(g.allow_call(CALLER)[0])
        t[0] += 3700
        self.assertEqual(g.allow_call(CALLER), (False, "caller daily limit"))
        self.assertTrue(g.allow_call("+15555550177")[0])
        self.assertTrue(g.allow_call("+15555550178")[0])
        self.assertEqual(g.allow_call("+15555550179"), (False, "daily cap"))

    def test_concurrency_sms_callbacks_blocklist(self):
        g = Guard(Config(max_concurrent_calls=1, sms_per_number_per_hour=2, callbacks_per_number_per_day=1,
                         blocked_numbers="+15555550166, 5555550167"))
        self.assertTrue(g.allow_call(CALLER, "CA1")[0])
        self.assertEqual(g.allow_call("+15555550177", "CA2"), (False, "busy"))
        g.call_ended("CA1")
        self.assertTrue(g.allow_call("+15555550177", "CA2")[0])
        self.assertEqual(g.allow_call("+15555550167"), (False, "blocked"))
        self.assertEqual([g.allow_sms(CALLER) for _ in range(3)], [True, True, False])
        self.assertFalse(g.allow_sms("+15555550166"))
        self.assertEqual([g.allow_callback(CALLER) for _ in range(2)], [True, False])


class Departments(unittest.TestCase):
    def test_directory_is_an_allow_list_of_valid_numbers(self):
        cfg = Config(dept_sales_number="+15555550111", dept_parts_number="555-0112", dept_service_number="")
        self.assertEqual(DEP.directory(cfg), {"sales": "+15555550111"})      # bad / empty numbers dropped
        self.assertEqual(DEP.normalize("Sales Team"), "sales")
        self.assertEqual(DEP.normalize("manager"), "service_manager")
        self.assertIsNone(DEP.normalize("+15555550199"))

    def test_summary_whisper_and_dial(self):
        cfg = Config(public_base_url="https://bayline.example.com", twilio_phone_number="+15555550100")
        h = DEP.HandoffStore().create(department="service_manager", number="+15555550113", caller=CALLER,
                                      caller_name="Sam Rivera", reason="Car still pulls after an alignment",
                                      mood="upset", done=["checked open times for Thursday"],
                                      note="Second visit for this", call_sid="CA1")
        s = h.summary()
        self.assertEqual(s, "Sam Rivera, calling from a number ending 0142. Needs: Car still pulls after an "
                            "alignment. Mood: upset. Done so far: checked open times for Thursday. Second visit for this.")
        self.assertIn("transferring a caller to Service Manager", h.whisper_text("Bayline Auto Care"))
        x = DEP.dial_twiml(h, cfg)
        self.assertIn('callerId="+15555550100"', x)
        self.assertIn('timeout="20"', x)
        self.assertIn('answerOnBridge="true"', x)
        self.assertIn(f'url="https://bayline.example.com/twilio/whisper?h={h.id}"', x)
        self.assertEqual(DEP.mask_phone(CALLER), "(•••) •••-0142")


class Texts(unittest.TestCase):
    def test_confirmation_texts(self):
        b = {"ref": "BAC-12345", "date": "2027-01-07", "time": "10:30 AM", "service": "Brake Inspection"}
        t = confirmation_text("Bayline Auto Care", "booked", b)
        self.assertEqual(t, "Bayline Auto Care: you're booked for Brake Inspection on Thursday, January 7th at 10:30 AM. "
                            "Confirmation BAC-12345. Reply here to change or cancel. Reply STOP to opt out.")
        self.assertLessEqual(len(t), 160 * 2)
        self.assertIn("moved to Thursday", confirmation_text("Bayline Auto Care", "moved", b))
        self.assertIn("is cancelled", confirmation_text("Bayline Auto Care", "cancelled", b))

    def test_norm_ref(self):
        for raw in ("BAC-12345", "bac 12345", "B-A-C, 1-2-3-4-5", "12345"):
            self.assertEqual(norm_ref(raw), "BAC-12345", raw)
        self.assertEqual(norm_ref("1234"), "")


class ConversationEdges(unittest.IsolatedAsyncioTestCase):
    async def test_tools_after_a_hangup_are_answered_not_run(self):
        from agent.conversation import Conversation
        from agent.llm import ScriptedLLM
        from agent.session import CallSession
        from tests.helpers import StoreBooking, make_store

        class T:
            name, plays_out = "t", True
            hung = False

            async def hangup(self, reason):
                self.hung = True

        calls = [{"id": "a", "name": "end_call", "arguments": "{}"},
                 {"id": "b", "name": "find_times", "arguments": json.dumps({"service": "Oil", "date": "soonest"})}]
        llm = ScriptedLLM(lambda m: [{"type": "tool_calls", "calls": calls}])
        s = CallSession(Config(), StoreBooking(make_store()), T(), now_fn=lambda: NOW)
        conv = Conversation(s, llm, "sys", RELAY_TOOLS)
        out = await conv.collect("bye")
        self.assertEqual(out, "Thanks for calling. Goodbye.")
        self.assertTrue(s.t.hung)
        self.assertEqual(s.booking.calls, [])                    # find_times after end_call never ran
        tool_ids = [m["tool_call_id"] for m in conv.history if m["role"] == "tool"]
        self.assertEqual(tool_ids, ["a", "b"])                   # every tool call still gets an answer
        await asyncio.sleep(0)


if __name__ == "__main__":
    unittest.main()
