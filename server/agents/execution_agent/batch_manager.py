"""Coordinate execution agents and batch their results for the interaction agent.

Executions whose results belong in one reply share a batch, which is delivered
when its last member finishes:
- calls made in the same interaction agent turn, unless one asks for its own (``separate``);
- a call to an agent that is already working joins that agent's batch;
- calls made outside a turn (``current_turn()`` is None) share one batch.

``replaces_running`` and ``cancel_agent`` stop an agent's running work. A stopped
run is dropped without a word unless it had already changed something.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime

from ...logging_config import logger
from ...services.avatar import get_avatar_bus
from ...utils.turn_context import current_turn
from .runtime import ExecutionAgentRuntime, ExecutionResult, changes_note


@dataclass
class PendingExecution:
    """Track a pending execution request."""

    request_id: str
    agent_name: str
    instructions: str
    batch_id: str
    created_at: datetime = field(default_factory=datetime.now)
    task: asyncio.Task | None = None
    asked_name: str = ""  # who the interaction agent named; agent_name differs if history search moved it
    cancelled: bool = False  # stopped by us, as opposed to a shutdown cancelling the task

    def answers_to(self, agent_name: str) -> bool:
        """Whether this is live work for ``agent_name``."""

        return not self.cancelled and agent_name in (self.agent_name, self.asked_name)


@dataclass
class _BatchState:
    """Collect the results that belong in one reply."""

    batch_id: str
    turn: str | None = None
    joinable: bool = True  # False for a ``separate`` call: its turn's other calls don't join it
    created_at: datetime = field(default_factory=datetime.now)
    pending: int = 0
    results: list[ExecutionResult] = field(default_factory=list)


class ExecutionBatchManager:
    """Run execution agents and deliver their combined outcome."""

    # Initialize batch manager with timeout and coordination state for execution agents
    def __init__(self, timeout_seconds: float = 90, kind: str = "execution") -> None:
        self.timeout_seconds = timeout_seconds
        self.kind = kind  # "execution" or "trigger": the kind of the event this manager queues
        self._pending: dict[str, PendingExecution] = {}
        self._batches: dict[str, _BatchState] = {}

    # Run execution agent with timeout handling and batch coordination for interaction agent
    async def execute_agent(
        self,
        agent_name: str,
        instructions: str,
        request_id: str | None = None,
        separate: bool = False,
        replaces_running: bool = False,
        resolve: Callable[[], Awaitable[str]] | None = None,
    ) -> ExecutionResult:
        """Execute an agent asynchronously and buffer the result for batch dispatch."""

        if not request_id:
            request_id = str(uuid.uuid4())

        # No await between stopping the old run and registering this one, so the
        # old batch cannot drain (and be delivered) in between.
        replaced_batch = self.cancel_agent(agent_name) if replaces_running else None
        batch_id = self._register_pending_execution(agent_name, instructions, request_id, separate, replaced_batch)
        entry = self._pending[request_id]
        runtime = None
        avatar = get_avatar_bus()
        avatar.work_started()
        failed = True  # until the run says otherwise: an unexpected exception or a shutdown leaves it so

        try:
            if resolve is not None:  # registered already, so a correction can stop it during the search
                agent_name = entry.agent_name = await resolve()
            logger.info(f"[{agent_name}] Execution started")
            runtime = ExecutionAgentRuntime(agent_name=agent_name)
            result = await asyncio.wait_for(
                runtime.execute(instructions),
                timeout=self.timeout_seconds,
            )
            status = "SUCCESS" if result.success else "FAILED"
            logger.info(f"[{agent_name}] Execution finished: {status}")
            failed = not result.success
        except TimeoutError:
            logger.error(f"[{agent_name}] Execution timed out after {self.timeout_seconds}s")
            note = self._record_unfinished(runtime, f"Execution timed out after {self.timeout_seconds} seconds")
            result = ExecutionResult(agent_name=agent_name, success=False, response=note, error="Timeout")
        except asyncio.CancelledError:
            if not entry.cancelled:
                raise
            if hasattr(entry.task, "uncancel"):
                entry.task.uncancel()
            logger.info(f"[{agent_name}] Execution stopped")
            result = self._stopped_result(agent_name, runtime)
            failed = False  # replaced by a newer request: not a failure to show
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception(f"[{agent_name}] Execution failed unexpectedly")
            note = self._record_unfinished(runtime, f"Execution failed: {exc}")
            result = ExecutionResult(agent_name=agent_name, success=False, response=note, error=str(exc))
        finally:
            self._pending.pop(request_id, None)
            avatar.work_finished(failed=failed)

        await self._complete_execution(batch_id, result, agent_name)
        return result

    def cancel_agent(self, agent_name: str) -> str | None:
        """Stop an agent's running work. Returns the batch it was in, or None if idle."""

        batch_id = None
        for entry in self._pending.values():
            if entry.answers_to(agent_name) and entry.task is not None:
                entry.cancelled = True
                entry.task.cancel()
                batch_id = entry.batch_id
        return batch_id

    # What a run that timed out or crashed reports: the cause, and what it had already changed or was in the middle of.
    # The same text goes into the agent's own history so a later request can see it.
    def _record_unfinished(self, runtime: ExecutionAgentRuntime | None, cause: str) -> str:
        if runtime is None:
            return cause
        note = changes_note(runtime.changes, runtime.in_flight)
        if not note:
            return cause  # nothing was changed: report the bare cause, as before
        text = f"{cause}.{note}"
        try:
            runtime.agent.record_response(text)
        except Exception:  # pragma: no cover - history is best effort
            pass
        return text

    # What a stopped run reports: nothing, unless it had already changed something
    def _stopped_result(self, agent_name: str, runtime: ExecutionAgentRuntime | None) -> ExecutionResult:
        changes = list(runtime.changes) if runtime else []
        note = "Stopped: replaced by a newer request."
        if changes:
            note += f" Before stopping it had already: {', '.join(changes)}."
        if runtime:  # the agent's own history should say why this request has no answer
            try:
                runtime.agent.record_response(note)
            except Exception:  # pragma: no cover - history is best effort
                pass
        return ExecutionResult(agent_name=agent_name, success=False, response=note if changes else "", cancelled=True)

    # Add execution request to the batch it belongs to, creating one when required
    def _register_pending_execution(
        self,
        agent_name: str,
        instructions: str,
        request_id: str,
        separate: bool = False,
        replaced_batch: str | None = None,
    ) -> str:
        turn = current_turn()
        state = self._batches.get(replaced_batch)
        if state is None and not separate:
            running = [e.batch_id for e in self._pending.values() if e.answers_to(agent_name)]
            same_turn = [b.batch_id for b in self._batches.values() if b.joinable and b.turn == turn]
            state = self._batches.get((running or same_turn or [None])[-1])
        if state is None:
            state = _BatchState(batch_id=str(uuid.uuid4()), turn=turn, joinable=not separate)
            self._batches[state.batch_id] = state

        state.pending += 1
        self._pending[request_id] = PendingExecution(
            request_id=request_id,
            agent_name=agent_name,
            instructions=instructions,
            batch_id=state.batch_id,
            task=asyncio.current_task(),
            asked_name=agent_name,
        )
        return state.batch_id

    # Store execution result and send combined batch to interaction agent when complete
    async def _complete_execution(
        self,
        batch_id: str,
        result: ExecutionResult,
        agent_name: str,
    ) -> None:
        """Record the execution result and dispatch when the batch drains."""

        results: list[ExecutionResult] = []

        state = self._batches.get(batch_id)
        if state is None:
            logger.warning(f"[{agent_name}] Dropping result for unknown batch")
            return

        if not result.cancelled or result.response:
            state.results.append(result)
        state.pending -= 1

        if state.pending == 0:
            results = state.results
            del self._batches[batch_id]

        if results:
            agent_names = [entry.agent_name for entry in results]
            logger.info(f"Execution batch completed: {', '.join(agent_names)}")
            await self._dispatch_to_interaction_agent(self._format_batch_payload(results), tuple(agent_names))

    # Return list of currently pending execution requests for monitoring purposes
    def get_pending_executions(self) -> list[dict[str, str]]:
        """Expose pending executions for observability."""

        return [
            {
                "request_id": pending.request_id,
                "agent_name": pending.agent_name,
                "batch_id": pending.batch_id,
                "created_at": pending.created_at.isoformat(),
                "elapsed_seconds": (datetime.now() - pending.created_at).total_seconds(),
            }
            for pending in self._pending.values()
        ]

    # Clean up all pending executions and batch state on shutdown
    async def shutdown(self) -> None:
        """Clear pending bookkeeping (no background work remains)."""

        self._pending.clear()
        self._batches.clear()

    # Format multiple execution results into single message for interaction agent
    def _format_batch_payload(self, results: list[ExecutionResult]) -> str:
        """Render execution results into the interaction-agent format."""

        entries: list[str] = []
        for result in results:
            status = "STOPPED" if result.cancelled else "SUCCESS" if result.success else "FAILED"
            response_text = (result.response or "(no response provided)").strip()
            # The ALIASES line is for the agent directory, never for the interaction agent.
            from ...services.execution.directory import split_aliases

            response_text = split_aliases(response_text)[0].strip() or "(no response provided)"
            entries.append(f"[{status}] {result.agent_name}: {response_text}")
        return "\n".join(entries)

    # Forward combined execution results to the conversation event queue (one interaction agent at a time)
    async def _dispatch_to_interaction_agent(self, payload: str, agents: tuple = ()) -> None:
        """Queue the aggregated execution summary for the interaction agent."""

        from ...services.conversation.event_queue import InboundEvent, submit

        await submit(InboundEvent(kind=self.kind, text=payload, agents=agents))  # type: ignore[arg-type]
