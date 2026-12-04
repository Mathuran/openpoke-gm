from server.agents.interaction_agent.runtime import unwrap_leaked_tool_call as u


def test_plain_text_untouched():
    assert u("nice try.") == "nice try."
    assert u("") == ""


def test_colon_form():
    assert u('send_message_to_user: "nice try. i\'m staying as me"') == "nice try. i'm staying as me"


def test_json_call_form():
    assert u('send_message_to_user({"message": "np. bob\'s quiet"})') == "np. bob's quiet"
