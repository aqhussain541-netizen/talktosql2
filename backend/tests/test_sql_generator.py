from app.sql_generator import format_result_for_chat


def test_format_result_for_chat_lists_small_row_results():
    columns = ["teacher_name", "amount"]
    rows = [["Amit Sharma", 45000], ["Priya Patel", 52000]]

    text = format_result_for_chat("show salary details", columns, rows)

    assert "Amit Sharma" in text
    assert "45000" in text
    assert "Priya Patel" in text
    assert "52000" in text


def test_format_result_for_chat_uses_hinglish_intro_for_hinglish_question():
    columns = ["teacher_name", "amount"]
    rows = [["Amit Sharma", 45000]]

    text = format_result_for_chat("salary details dikhao", columns, rows)

    assert "Yeh raha result" in text
    assert "Amit Sharma" in text
