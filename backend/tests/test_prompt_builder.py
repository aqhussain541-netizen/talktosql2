import datetime

from app.prompt_builder import build_messages


def test_build_messages_shape_unchanged():
    messages = build_messages("SYSTEM", "SCHEMA CONTEXT", "how many customers")
    assert len(messages) == 2
    assert messages[0] == {"role": "system", "content": "SYSTEM"}
    assert messages[1]["role"] == "user"
    assert "SCHEMA CONTEXT" in messages[1]["content"]
    assert "QUESTION:\nhow many customers" in messages[1]["content"]


def test_build_messages_includes_provided_current_date():
    fixed_now = datetime.datetime(2026, 3, 15, 9, 30, 0)
    messages = build_messages("SYSTEM", "SCHEMA CONTEXT", "sales this month", now=fixed_now)
    user_content = messages[1]["content"]
    assert "CURRENT DATE (UTC): 2026-03-15 09:30:00" in user_content


def test_build_messages_current_date_appears_before_question():
    fixed_now = datetime.datetime(2026, 3, 15, 9, 30, 0)
    messages = build_messages("SYSTEM", "SCHEMA CONTEXT", "sales this month", now=fixed_now)
    user_content = messages[1]["content"]
    assert user_content.index("CURRENT DATE") < user_content.index("QUESTION:")


def test_build_messages_defaults_to_real_current_time_when_now_omitted():
    before = datetime.datetime.utcnow()
    messages = build_messages("SYSTEM", "SCHEMA CONTEXT", "sales this month")
    after = datetime.datetime.utcnow()

    user_content = messages[1]["content"]
    assert "CURRENT DATE (UTC): " in user_content
    date_str = user_content.split("CURRENT DATE (UTC): ")[1].split("\n")[0]
    parsed = datetime.datetime.strptime(date_str, "%Y-%m-%d %H:%M:%S")
    # Sanity bound rather than exact equality -- avoids flakiness from the
    # seconds ticking over between `before` and the call itself.
    assert before - datetime.timedelta(seconds=2) <= parsed <= after + datetime.timedelta(seconds=2)
