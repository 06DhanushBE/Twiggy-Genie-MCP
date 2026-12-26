"""Genie real-time voice worker (LiveKit Agents), modelled on reference/lauki-voice-agent-main.

Run from the backend folder (the backend must be running too, Genie calls /mcp):
    python voice_agent.py download-files    # once: downloads the Silero VAD model
    python voice_agent.py dev

Pipeline per turn: browser mic -> LiveKit -> Deepgram STT (LiveKit Inference) -> the SAME Genie graph as
text chat (run_and_save: MCP tools, guardrails, confirmation gate, saved to the chat in Supabase)
-> Inworld TTS (LiveKit Inference) -> browser speaker. Tool calls, cart updates and transcripts are sent to
the page on the "genie" data topic, so the chat log and cart panel update live while you talk.
"""
import asyncio
import json
import logging
import re

from livekit import agents
from livekit.agents import Agent, AgentServer, AgentSession, inference, llm
from livekit.plugins import silero

from app.genie import chat as genie_chat
from app.core.config import (VOICE_AGENT_NAME, VOICE_STT_LANGUAGE, VOICE_STT_MODEL, VOICE_TTS_MODEL,
                        VOICE_TTS_VOICE)

log = logging.getLogger("genie.voice")
DATA_TOPIC = "genie"
MAX_PACKET = 12_000   # LiveKit reliable data packets are limited to about 15 KB


class GenieOnly(llm.LLM):
    """Placeholder so the session runs its reply pipeline. Replies come from GenieVoice.llm_node."""

    def chat(self, **kwargs):
        raise RuntimeError("Genie voice replies are produced by llm_node, not by this LLM")


def speakable(text: str) -> str:
    """Strips markdown and symbols TTS would read out."""
    text = re.sub(r"\*\*|__|`|#+ ", "", text)
    text = re.sub(r"(?m)^\s*[-*•]\s+", "", text)
    return re.sub(r"\bRs\.?\s?(\d[\d,]*)", r"\1 rupees", text)


class GenieVoice(Agent):
    def __init__(self, user_id: int, thread_id: str, room) -> None:
        super().__init__(instructions="Genie voice. Replies are produced by the Genie graph in llm_node.")
        self.user_id, self.thread_id, self.room = user_id, thread_id, room
        self.turns = 0

    async def publish(self, event: dict) -> None:
        payload = json.dumps(event, ensure_ascii=False, default=str)
        if len(payload) > MAX_PACKET and event.get("type") == "tool_end":
            event = {**event, "result": {"note": "large result, see the saved chat"}}
            payload = json.dumps(event, ensure_ascii=False, default=str)
        if len(payload) <= MAX_PACKET:
            try:
                await self.room.local_participant.publish_data(payload, reliable=True, topic=DATA_TOPIC)
            except Exception:  # the page may have left; the turn is still saved
                log.debug("publish failed", exc_info=True)

    async def llm_node(self, chat_ctx: llm.ChatContext, tools, model_settings):
        text = next((m.text_content for m in reversed(chat_ctx.items)
                     if getattr(m, "type", "") == "message" and m.role == "user" and m.text_content), "")
        text = fix_transcript(text)
        if not text:
            return
        # Every event carries this turn's id, so the page puts each reply in the right bubble even when the user
        # speaks again before the previous answer has finished.
        self.turns += 1
        turn = self.turns
        await self.publish({"type": "user_text", "text": text, "turn": turn})
        spoken: asyncio.Queue = asyncio.Queue()

        async def emit(event: dict) -> None:
            await self.publish({**event, "turn": turn})
            if event["type"] == "token":
                await spoken.put(event["text"])
            elif event["type"] == "error":
                await spoken.put(event["message"])

        async def work():
            try:
                await genie_chat.run_and_save(self.user_id, self.thread_id, text, emit, voice=True)
            finally:
                await spoken.put(None)
                await self.publish({"type": "done", "turn": turn})

        # Not cancelled if the user interrupts: the answer still finishes and is saved to the chat.
        asyncio.create_task(work())
        while (chunk := await spoken.get()) is not None:
            yield speakable(chunk)


# Speech-to-text often hears "two" as "too", "to" or "true" in short ordering phrases ("make it two").
_TWO = re.compile(r"\b(make it|for|order|get me|add)\s+(too|to|true|tu)\b", re.IGNORECASE)


def fix_transcript(text: str) -> str:
    return _TWO.sub(lambda m: f"{m.group(1)} two", text.strip())


server = AgentServer()


@server.rtc_session(agent_name=VOICE_AGENT_NAME)
async def entrypoint(ctx: agents.JobContext):
    # Set by /genie/api/voice/token inside a token signed with our LiveKit secret, so it can be trusted.
    meta = json.loads(ctx.job.metadata or "{}")
    user_id, thread_id = int(meta["user_id"]), str(meta["thread_id"])
    await ctx.connect()
    session = AgentSession(
        stt=inference.STT(model=VOICE_STT_MODEL, language=VOICE_STT_LANGUAGE),
        tts=inference.TTS(model=VOICE_TTS_MODEL, voice=VOICE_TTS_VOICE),
        vad=silero.VAD.load(),
        llm=GenieOnly(),
        turn_detection="stt",
        min_endpointing_delay=1.2,   # wait a little longer before ending a sentence, so one sentence isn't split
        max_endpointing_delay=6.0,
    )
    await session.start(agent=GenieVoice(user_id, thread_id, ctx.room), room=ctx.room)
    await session.say("Hi, I'm Genie. Tell me what you'd like to eat.", allow_interruptions=True)


if __name__ == "__main__":
    agents.cli.run_app(server)
