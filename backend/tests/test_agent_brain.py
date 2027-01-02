"""The agent brain's pure parts: opening lines, prompt, reply checks, search."""
import pytest

from agent_brain import (
    AgentSpec,
    KnowledgeIndex,
    build_runtime,
    guard_reply,
    safety_net,
)
from agent_brain.guard import numbers_in, shorten, wants_a_person, wants_no_more_calls
from agent_brain.runtime import opening_line
from agent_brain.tools import for_llm

FACTS = [{"label": "Consultation fee", "value": "Rs 500"}, {"label": "2BHK price", "value": "Rs 45,00,000"}]


def spec(**kw):
    base = dict(business_name="Sri Clinic", language="en", instructions="Book visits.", facts=FACTS)
    base.update(kw)
    return AgentSpec(**base)


def test_every_opening_line_discloses_ai_in_every_language():
    from agent_brain.languages import LOCALES

    for lang in LOCALES:
        for direction in ("inbound", "outbound"):
            line = opening_line(spec(language=lang), direction)
            assert "AI" in line and "Sri Clinic" in line, (lang, direction)


def test_custom_opening_without_ai_gets_the_disclosure_in_front():
    line = opening_line(spec(first_line="Hi, Ravi here from {business}."), "outbound")
    assert line.startswith("I am an AI assistant for Sri Clinic.")
    assert "Ravi here from Sri Clinic" in line


def test_recording_notice_is_said_when_recording():
    assert "recorded" in opening_line(spec(record_calls=True), "inbound")
    assert "recorded" not in opening_line(spec(), "inbound")


def test_runtime_shape_and_tools():
    rt = build_runtime(spec(transfer_number="+919812345678"), "inbound")
    names = [t["function"]["name"] for t in rt["tools"]]
    assert names[:3] == ["transfer_to_human", "end_call", "record_outcome"]
    assert rt["handover_number"] == "+919812345678"
    assert "Rs 45,00,000" in rt["system_prompt"]
    assert rt["opening_line"] in rt["system_prompt"]
    assert all("x_sangam" not in t for t in for_llm(rt["tools"]))
    assert "No one can take a live transfer" not in rt["system_prompt"]
    assert "No one can take a live transfer" in build_runtime(spec(), "inbound")["system_prompt"]


def test_long_knowledge_is_searched_not_inlined():
    rt = build_runtime(spec(knowledge="Parking is free. " * 300), "inbound")
    assert "search_knowledge" in [t["function"]["name"] for t in rt["tools"]]
    assert "Parking is free. Parking" not in rt["system_prompt"]


def test_connector_tools_are_merged_once():
    extra = {"type": "function", "function": {"name": "calendar_book_slot", "parameters": {}},
             "x_sangam": {"filler": "One moment."}}
    rt = build_runtime(spec(), "outbound", connector_tools=[extra, extra])
    assert [t["function"]["name"] for t in rt["tools"]].count("calendar_book_slot") == 1


@pytest.mark.parametrize("reply", [
    "The fee is Rs 500. Shall I book you for tomorrow?",
    "फीस ₹५०० है।",
    "The 2BHK is Rs 45,00,000.",
    "We have 2 doctors.",
])
def test_guard_keeps_true_numbers(reply):
    result = guard_reply(reply, FACTS, [], "en")
    assert not result.unverified


@pytest.mark.parametrize("reply,bad", [
    ("The fee is Rs 450.", "450"),
    ("It costs only 5 rupees.", "5"),
    ("You get a 10% discount.", "10"),
    ("Call us on 9876543210.", "9876543210"),
    ("The 2BHK is Rs 44,00,000.", "4400000"),
])
def test_guard_replaces_made_up_numbers(reply, bad):
    result = guard_reply(reply, FACTS, [], "en")
    assert bad in result.unverified
    assert "confirm" in result.text
    assert bad not in result.text.replace(",", "")


def test_numbers_from_the_caller_or_a_tool_are_allowed():
    assert not guard_reply("Booked for 4:30 on 28 December.", FACTS, ["slot 4:30 on 28 Dec"], "en").unverified


def test_guard_shortens_and_strips_markup():
    long = "**Sure!** We are open all week. We have parking. We take cards. We have a lift. Shall I book?"
    out = guard_reply(long, FACTS, [], "en")
    assert out.shortened and "*" not in out.text and out.text.endswith("Shall I book?")


def test_shorten_keeps_whole_sentences():
    text, cut = shorten("We open at nine. We close at eight. Sunday is closed.", max_sentences=2)
    assert cut and text == "We open at nine. We close at eight."
    text, _ = shorten("Sure! The fee is Rs 500. We have parking.", max_sentences=1)
    assert text == "Sure! The fee is Rs 500."


def test_indic_digits_compare_equal():
    assert numbers_in("₹४५०") == numbers_in("Rs 450") == {"450"}


def test_person_and_opt_out_requests():
    assert wants_a_person("Mujhe kisi se baat karni hai")
    assert wants_a_person("मुझे किसी से बात करनी है")
    assert wants_no_more_calls("Please don't call me again")
    assert wants_no_more_calls("दोबारा कॉल मत करना")
    assert not wants_a_person("What is the fee?")
    assert safety_net("stop calling me", [])[0][1]["opt_out"] is True
    assert safety_net("talk to a person please", ["transfer_to_human"]) == []


def test_knowledge_search_finds_the_right_passage():
    index = KnowledgeIndex.build(
        "Timings\nWe open 9 am to 8 pm, Sunday closed.\n\nParking\nFree parking in the basement.",
        FACTS,
    )
    assert "basement" in index.search("is there parking")[0]
    assert "500" in index.search("consultation fee")[0]
    assert index.search("") == []


def test_caller_language_follows_the_caller():
    from agent_brain.languages import caller_language, reply_language_hint

    allowed = ["hi", "en"]
    assert caller_language("Is there parking?", allowed) == "en"
    assert caller_language("Achha, Sunday ko khula hai kya?", allowed) == "hi"
    assert caller_language("फीस कितनी है?", allowed) == "hi"
    assert caller_language("ఫీజు ఎంత?", allowed) is None
    assert caller_language("ఫీజు ఎంత?", ["te", "en"]) == "te"
    assert "English" in reply_language_hint("How much is it?", allowed)
    assert "mixed" in reply_language_hint("kitna hai?", allowed)


@pytest.mark.parametrize(
    "row,fact",
    [
        ("Consultation fee: Rs 500", ("Consultation fee", "Rs 500")),
        ("  • Root canal - Rs 3,000 ", ("Root canal", "Rs 3,000")),
        ("- Walk-in visit: 200", ("Walk", "in visit: 200")),
        ("Timings = 9:30 to 18:00", ("Timings", "9:30 to 18:00")),
        ("We are open all week", None),
        ("Parking: free", None),
        ("9-6pm", None),
        ("x" * 61 + ": 5", None),
    ],
)
def test_fact_lines_are_split_word_for_word(row, fact):
    from app.core.agent_service import _fact_line

    assert _fact_line(row) == fact
