import assert from 'node:assert/strict';
import { it } from 'node:test';
import { IDLE_VIEW, MIN_DWELL_MS, SILENCE_MS, SUCCESS_MS, ERROR_MS, nextWakeMs, onEvent, onTick } from './reducer.ts';
import type { AvatarView } from './reducer.ts';
import type { AgentEvent, AgentEventType } from './types.ts';

const ev = (type: AgentEventType, tool?: string, label?: string): AgentEvent => ({
  id: '1',
  ts: '2026-12-07T00:00:00Z',
  type,
  tool,
  label,
});

function play(steps: [number, AgentEvent | 'tick'][], from: AvatarView = IDLE_VIEW): AvatarView {
  return steps.reduce((view, [t, step]) => (step === 'tick' ? onTick(view, t) : onEvent(view, step, t)), from);
}

void it("a run starting shows thinking with the event's words", () => {
  const view = onEvent(IDLE_VIEW, ev('run_started', undefined, 'Getting started…'), 1000);
  assert.deepEqual([view.state, view.caption], ['thinking', 'Getting started…']);
});

void it('success goes back to idle after 2 s, with no caption', () => {
  const done = play([[0, ev('run_finished', undefined, 'All done')]]);
  assert.equal(done.state, 'success');
  assert.equal(onTick(done, SUCCESS_MS - 1), done);
  const idle = onTick(done, SUCCESS_MS);
  assert.deepEqual([idle.state, idle.caption], ['idle', '']);
});

void it('an error stays for 8 s, then idle', () => {
  const failed = play([[0, ev('error', undefined, "That didn't work")]]);
  assert.equal(onTick(failed, ERROR_MS - 1).state, 'error');
  assert.equal(onTick(failed, ERROR_MS).state, 'idle');
});

void it('a tool finishing changes nothing but the clock the silence timer reads', () => {
  const searching = play([[0, ev('tool_started', 'search_email', 'Searching your inbox…')]]);
  const after = onEvent(searching, ev('tool_finished', 'search_email'), 4000);
  assert.deepEqual(
    [after.state, after.caption, after.at, after.heard],
    ['searching', 'Searching your inbox…', 0, 4000],
  );
});

void it('a second working pose within half a second waits, and the newest one wins', () => {
  let view = play([
    [0, ev('thinking')],
    [100, ev('tool_started', 'search_email', 'Searching your inbox…')],
  ]);
  assert.equal(view.state, 'thinking');
  view = onEvent(view, ev('tool_started', 'gmail_get_contacts', 'Looking up contacts…'), 200);
  assert.equal(view.pending?.state, 'reading');
  assert.equal(onTick(view, MIN_DWELL_MS - 1).state, 'thinking');
  const next = onTick(view, MIN_DWELL_MS);
  assert.deepEqual([next.state, next.caption, next.pending], ['reading', 'Looking up contacts…', null]);
});

void it('a working pose after the dwell, success and error are shown at once', () => {
  assert.equal(
    play([
      [0, ev('thinking')],
      [MIN_DWELL_MS, ev('tool_started', 'search_email')],
    ]).state,
    'searching',
  );
  assert.equal(
    play([
      [0, ev('thinking')],
      [10, ev('run_finished')],
    ]).state,
    'success',
  );
  assert.equal(
    play([
      [0, ev('thinking')],
      [10, ev('error')],
    ]).state,
    'error',
  );
});

void it('a new run during the success pose starts at once', () => {
  assert.equal(
    play([
      [0, ev('run_finished')],
      [500, ev('run_started')],
    ]).state,
    'thinking',
  );
});

void it('the same pose with new words updates the caption without restarting the pose', () => {
  const view = play([
    [0, ev('tool_started', 'search_email', 'Searching your inbox…')],
    [3000, ev('tool_started', 'gmail_search_people', 'Looking up contacts…')],
  ]);
  assert.deepEqual([view.state, view.caption, view.at], ['searching', 'Looking up contacts…', 0]);
});

void it('a run that goes quiet for 60 s goes back to idle', () => {
  const view = play([[0, ev('thinking')]]);
  assert.equal(onTick(view, SILENCE_MS - 1), view);
  assert.equal(onTick(view, SILENCE_MS).state, 'idle');
});

void it('nextWakeMs says when to tick next, and null when idle', () => {
  assert.equal(nextWakeMs(IDLE_VIEW, 0), null);
  const done = play([[0, ev('run_finished')]]);
  assert.equal(nextWakeMs(done, 500), SUCCESS_MS - 500);
  const working = play([
    [0, ev('thinking')],
    [100, ev('tool_started', 'search_email')],
  ]);
  assert.equal(nextWakeMs(working, 100), MIN_DWELL_MS - 100);
  assert.equal(nextWakeMs(play([[0, ev('thinking')]]), 0), SILENCE_MS);
});
