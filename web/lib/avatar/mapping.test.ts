import assert from 'node:assert/strict';
import { it } from 'node:test';
import { stateForEvent, toolCategory } from './mapping.ts';
import type { AgentEvent, AgentEventType } from './types.ts';

const event = (type: AgentEventType, tool?: string): AgentEvent => ({
  id: '1',
  ts: '2026-12-07T00:00:00Z',
  type,
  tool,
});

void it('a run starting, or an execution agent thinking, shows thinking', () => {
  assert.equal(stateForEvent(event('run_started')), 'thinking');
  assert.equal(stateForEvent(event('thinking')), 'thinking');
});

void it('text_delta shows writing, run_finished success, error error', () => {
  assert.equal(stateForEvent(event('text_delta')), 'writing');
  assert.equal(stateForEvent(event('run_finished')), 'success');
  assert.equal(stateForEvent(event('error')), 'error');
});

void it('a tool finishing asks for no change of pose', () => {
  assert.equal(stateForEvent(event('tool_finished', 'search_email')), null);
});

void it('searching tools show searching', () => {
  for (const tool of ['search_email', 'gmail_fetch_emails', 'gmail_search_people']) {
    assert.equal(stateForEvent(event('tool_started', tool)), 'searching', tool);
  }
});

void it('lookup tools show reading', () => {
  for (const tool of ['gmail_get_contacts', 'gmail_get_people', 'gmail_list_drafts', 'list_triggers']) {
    assert.equal(stateForEvent(event('tool_started', tool)), 'reading', tool);
  }
});

void it("searching an execution agent's own history counts as searching", () => {
  assert.equal(toolCategory('search_agent_history'), 'search');
});

void it('drafting, replying and sending tools show writing', () => {
  for (const tool of [
    'gmail_create_draft',
    'gmail_update_draft',
    'gmail_send_draft',
    'gmail_reply_to_thread',
    'gmail_forward_email',
  ]) {
    assert.equal(stateForEvent(event('tool_started', tool)), 'writing', tool);
  }
});

void it('other tools, an unknown tool and a missing tool show thinking', () => {
  for (const tool of ['create_trigger', 'update_trigger', 'gmail_delete_draft', 'something_new', undefined]) {
    assert.equal(stateForEvent(event('tool_started', tool)), 'thinking', String(tool));
  }
});

void it('an event type the UI does not know asks for no change of pose', () => {
  assert.equal(stateForEvent({ ...event('thinking'), type: 'from_the_future' as AgentEventType }), null);
});
