"""When has the caller finished? Smart Turn plus a word check for Indian languages.

Smart Turn v3 (the audio model Pipecat ships) hears most turn ends, but on
Hindi it often calls a finished line like "Haan, boliye." unfinished, and
then waits out its 3 s safety silence. The caller hears a 5 s gap.

Hindi (like Telugu, Tamil, Kannada) puts the verb last, so the last word of
the transcript says a lot: "...boliye", "...hai", "...milega kya?" end a
turn; "...ko", "...aur", "...ki" don't. WordEnd ends the turn as soon as the
final transcript arrives if its last word is a clear ending, and otherwise
caps the wait at `max_wait_s` (instead of 3 s). Smart Turn still runs first
(strategies combine with FIRST), so whichever is sure first wins. A lone
"haan" or "achha" is not a clear ending: callers say it before going on.
"""

from __future__ import annotations

from pipecat.frames.frames import TranscriptionFrame
from pipecat.turns.user_stop import TurnAnalyzerUserTurnStopStrategy
from pipecat.turns.user_stop.speech_timeout_user_turn_stop_strategy import (
    SpeechTimeoutUserTurnStopStrategy,
)
from pipecat.turns.user_turn_strategies import (
    StrategyMode,
    UserTurnStrategies,
    UserTurnStrategiesParams,
)

from call_engine.fast.words import clear_ending


class WordEnd(SpeechTimeoutUserTurnStopStrategy):
    """Ends the turn on a clearly finished last word, or after max_wait_s of silence."""

    def __init__(self, *, language: str, max_wait_s: float = 1.2, **kwargs):
        super().__init__(user_speech_timeout=max_wait_s, **kwargs)
        self._language = language
        self._last_piece = ""

    async def _handle_transcription(self, frame: TranscriptionFrame):
        self._last_piece = frame.text
        await super()._handle_transcription(frame)

    async def _handle_transcription_finalized(self):
        await super()._handle_transcription_finalized()
        if self._vad_stopped and not self._vad_user_speaking and clear_ending(self._last_piece, self._language):
            if self._user_speech_timeout_task:
                await self.task_manager.cancel_task(self._user_speech_timeout_task)
                self._user_speech_timeout_task = None
            self._user_speech_wait_done = True
            await self._maybe_report_user_turn_stopped()


def strategies(language: str, max_wait_s: float) -> tuple[UserTurnStrategies, UserTurnStrategiesParams]:
    from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import (
        LocalSmartTurnAnalyzerV3,
    )

    stop = [
        TurnAnalyzerUserTurnStopStrategy(turn_analyzer=LocalSmartTurnAnalyzerV3()),
        WordEnd(language=language, max_wait_s=max_wait_s),
    ]
    return UserTurnStrategies(stop=stop), UserTurnStrategiesParams(stop_mode=StrategyMode.FIRST)
