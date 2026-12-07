import assert from 'node:assert/strict';
import { test } from 'node:test';
import { stateForEvent, toolCategory } from './mapping.ts';
import type { AgentEvent, AgentEventType } from './types.ts';

const event = (type: AgentEventType, tool?: string): AgentEvent => ({ id: '1', ts: '2026-12-07T00:00:00Z', type, tool });

test('a run starting, or the helper thinking, shows thinking', () => {
  assert.equal(stateForEvent(event('run_started')), 'thinking');
  assert.equal(stateForEvent(event('thinking')), 'thinking');
});

test('text_delta shows writing, run_finished success, error error', () => {
  assert.equal(stateForEvent(event('text_delta')), 'writing');
  assert.equal(stateForEvent(event('run_finished')), 'success');
  assert.equal(stateForEvent(event('error')), 'error');
});

test('a tool finishing asks for no change of pose', () => {
  assert.equal(stateForEvent(event('tool_finished', 'task_email_search')), null);
});

test('searching tools show searching', () => {
  for (const tool of ['task_email_search', 'gmail_fetch_emails', 'gmail_search_people']) {
    assert.equal(stateForEvent(event('tool_started', tool)), 'searching', tool);
  }
});

test('lookup tools show reading', () => {
  for (const tool of ['gmail_get_contacts', 'gmail_get_people', 'gmail_list_drafts', 'listTriggers']) {
    assert.equal(stateForEvent(event('tool_started', tool)), 'reading', tool);
  }
});

test('searching the helper\'s own history counts as searching', () => {
  assert.equal(toolCategory('search_agent_history'), 'search');
});

test('drafting, replying and sending tools show writing', () => {
  for (const tool of ['gmail_create_draft', 'gmail_update_draft', 'gmail_execute_draft', 'gmail_reply_to_thread', 'gmail_forward_email']) {
    assert.equal(stateForEvent(event('tool_started', tool)), 'writing', tool);
  }
});

test('other tools, an unknown tool and a missing tool show thinking', () => {
  for (const tool of ['createTrigger', 'updateTrigger', 'gmail_delete_draft', 'something_new', undefined]) {
    assert.equal(stateForEvent(event('tool_started', tool)), 'thinking', String(tool));
  }
});

test('an event type the UI does not know asks for no change of pose', () => {
  assert.equal(stateForEvent({ ...event('thinking'), type: 'from_the_future' as AgentEventType }), null);
});
