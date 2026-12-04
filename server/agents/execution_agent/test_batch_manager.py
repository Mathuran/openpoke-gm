from server.agents.execution_agent.batch_manager import ExecutionBatchManager
from server.agents.execution_agent.runtime import ExecutionResult


def test_batch_payload_hides_aliases_line_from_talker():
    manager = ExecutionBatchManager()
    payload = manager._format_batch_payload(
        [
            ExecutionResult(
                agent_name="Email Alice",
                success=True,
                response="Sent the invoice to Alice.\nALIASES: alice, invoice, billing",
            ),
            ExecutionResult(agent_name="Only Aliases", success=True, response="ALIASES: x, y"),
        ]
    )
    assert "ALIASES" not in payload
    assert "[SUCCESS] Email Alice: Sent the invoice to Alice." in payload
    assert "[SUCCESS] Only Aliases: (no response provided)" in payload
