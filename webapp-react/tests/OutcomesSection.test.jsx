import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { OutcomesSection } from '../src/components/OutcomesSection.jsx';

afterEach(cleanup);

const T = Date.UTC(2026, 11, 5, 19, 52);
const sig = (id, symbol = 'EURUSD', action = 'LONG', timestamp = T) => ({ id, symbol, action, timestamp });
const httpError = (status, detail) => Object.assign(new Error(`HTTP ${status}`), { status, detail });

/** A fake of App.jsx's omniFetch: GET returns `stored`, POST is handled by `onPost`. */
function fakeRequest({ stored = [], onPost, loadFails } = {}) {
  return vi.fn(async (path, _timeout, options) => {
    if (options?.method === 'POST') return onPost ? onPost(options.body) : { ok: true, outcome: { ...options.body, closedAt: '2026-12-06T10:00:00' } };
    if (loadFails) throw loadFails;
    return { ok: true, outcomes: stored, count: stored.length };
  });
}

const posts = (request) => request.mock.calls.filter(([, , o]) => o?.method === 'POST');
const rowFor = (symbolText) => screen.getAllByRole('listitem').find((li) => li.textContent.includes(symbolText));

async function mount(props = {}) {
  const request = props.request || fakeRequest();
  render(<OutcomesSection signals={props.signals ?? [sig('s1')]} request={request} enabled={props.enabled} />);
  if (props.enabled !== false) await waitFor(() => expect(screen.queryByText('Loading outcomes…')).toBeNull());
  return request;
}

const choose = (name) => fireEvent.click(screen.getByRole('radio', { name }));
const type = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const record = () => fireEvent.click(screen.getByRole('button', { name: 'Record' }));

describe('loading and what is shown', () => {
  it('renders nothing and makes no request when disabled (demo mode)', () => {
    const request = fakeRequest();
    const { container } = render(<OutcomesSection signals={[sig('s1')]} request={request} enabled={false} />);
    expect(container.innerHTML).toBe('');
    expect(request).not.toHaveBeenCalled();
  });

  it('loads recorded outcomes once, from the right endpoint', async () => {
    const request = await mount();
    expect(request).toHaveBeenCalledTimes(1);
    expect(request).toHaveBeenCalledWith('/api/outcomes?limit=200');
  });

  it('says it is loading, and does not claim "nothing waiting" before it knows', async () => {
    let release;
    const request = vi.fn(() => new Promise((res) => { release = res; }));
    render(<OutcomesSection signals={[sig('s1')]} request={request} />);
    expect(screen.getByText('Loading outcomes…')).toBeTruthy();
    expect(screen.queryByText(/No fired signals/)).toBeNull();
    release({ ok: true, outcomes: [] });
    await screen.findByLabelText('Signals waiting for a result');
  });

  it('shows a failed load as a failure, not as "nothing waiting"', async () => {
    const request = fakeRequest({ loadFails: httpError(503) });
    render(<OutcomesSection signals={[sig('s1')]} request={request} />);
    expect(await screen.findByText(/Could not load recorded outcomes/)).toBeTruthy();
    expect(screen.queryByText(/No fired signals/)).toBeNull();
    expect(screen.queryByText('Record')).toBeNull();
  });

  it('offers only fired signals that have no result and have an id', async () => {
    const signals = [sig('s1'), sig('s2', 'GBPUSD', 'SHORT'), sig('w', 'XAUUSD', 'WAIT'), sig('done', 'USOIL'), { symbol: 'NOID', action: 'LONG' }];
    await mount({ signals, request: fakeRequest({ stored: [{ signalId: 'done', outcome: 'WIN', symbol: 'USOIL', pnlPct: 1 }] }) });
    const waiting = within(screen.getByLabelText('Signals waiting for a result')).getAllByRole('listitem');
    expect(waiting).toHaveLength(2);
    expect(waiting.map((li) => li.textContent).join(' ')).not.toMatch(/XAUUSD|USOIL|NOID/);
  });

  it('says when nothing is waiting', async () => {
    render(<OutcomesSection signals={[]} request={fakeRequest()} />);
    expect(await screen.findByText('No fired signals are waiting for a result.')).toBeTruthy();
  });

  it('summarises results, with the win rate unknown until a trade is decided', async () => {
    const stored = [{ signalId: 'a', outcome: 'WIN', symbol: 'EURUSD', pnlPct: 1.5 }, { signalId: 'b', outcome: 'LOSS', symbol: 'GBPUSD', pnlPct: -1 }, { signalId: 'c', outcome: 'BE' }];
    const { unmount } = render(<OutcomesSection signals={[]} request={fakeRequest({ stored })} />);
    expect(await screen.findByText(/3 recorded · 1W 1L 1BE · win rate 50%/)).toBeTruthy();
    unmount();
    render(<OutcomesSection signals={[]} request={fakeRequest({ stored: [{ signalId: 'c', outcome: 'BE' }] })} />);
    expect(await screen.findByText(/1 recorded · 0W 0L 1BE · win rate —/)).toBeTruthy();
  });

  it('shows recorded rows with a dash for anything unknown, never 0', async () => {
    await mount({ signals: [], request: fakeRequest({ stored: [{ signalId: 'old', outcome: 'LOSS', closedAt: '2026-12-05T19:52:36.492000' }] }) });
    const row = within(screen.getByLabelText('Recorded results')).getByRole('listitem');
    expect(row.textContent).toBe('LOSS——12-05 19:52 UTC');
  });
});

describe('validation: nothing is sent until the form is valid', () => {
  it.each([
    ['no result chosen', () => {}, 'Choose WIN, LOSS or BE'],
    ['a loss with no P&L', () => choose('LOSS'), 'P&L % is required'],
    ['a win with a negative P&L', () => { choose('WIN'); type('P&L % of account', '-1'); }, 'P&L % must be above 0 for a WIN'],
    ['a loss with a positive P&L', () => { choose('LOSS'); type('P&L % of account', '1'); }, 'P&L % must be below 0 for a LOSS'],
    ['text instead of a number', () => { choose('WIN'); type('P&L % of account', 'lots'); }, 'Enter a number, e.g. 1.5 or -0.8'],
    ['a bad R', () => { choose('WIN'); type('P&L % of account', '1'); type('R multiple (optional)', 'x'); }, 'Enter a number, e.g. 1.5 or -0.8'],
  ])('%s', async (_name, act, message) => {
    const request = await mount();
    act();
    record();
    expect((await screen.findAllByRole('alert')).map((a) => a.textContent)).toContain(message);
    expect(posts(request)).toHaveLength(0);
  });

  it('marks the offending field invalid for assistive technology', async () => {
    await mount();
    choose('LOSS');
    record();
    await screen.findByRole('alert');
    expect(screen.getByLabelText('P&L % of account').getAttribute('aria-invalid')).toBe('true');
  });

  it('clears the error as soon as the person edits', async () => {
    await mount();
    choose('LOSS');
    record();
    await screen.findByRole('alert');
    type('P&L % of account', '-1');
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

describe('recording a result', () => {
  it('sends exactly the validated payload, once', async () => {
    const request = await mount();
    choose('LOSS');
    type('P&L % of account', '-1,2');
    record();
    await waitFor(() => expect(posts(request)).toHaveLength(1));
    expect(posts(request)[0]).toEqual(['/api/outcomes', 12000, { method: 'POST', body: { signalId: 's1', outcome: 'LOSS', pnlPct: -1.2 } }]);
  });

  it('includes R only when it was entered', async () => {
    const request = await mount();
    choose('WIN');
    type('P&L % of account', '2');
    type('R multiple (optional)', '1.5');
    record();
    await waitFor(() => expect(posts(request)).toHaveLength(1));
    expect(posts(request)[0][2].body).toEqual({ signalId: 's1', outcome: 'WIN', pnlPct: 2, pnlR: 1.5 });
  });

  it('moves the signal from "waiting" to "recorded" and updates the summary', async () => {
    await mount();
    choose('WIN');
    type('P&L % of account', '1.5');
    record();
    expect(await screen.findByText(/1 recorded · 1W 0L 0BE · win rate 100%/)).toBeTruthy();
    expect(screen.getByText('No fired signals are waiting for a result.')).toBeTruthy();
    const row = within(screen.getByLabelText('Recorded results')).getByRole('listitem');
    expect(row.textContent).toContain('WIN');
    expect(row.textContent).toContain('+1.5%');
  });

  it('only the row that was recorded moves', async () => {
    await mount({ signals: [sig('s1', 'EURUSD'), sig('s2', 'GBPUSD', 'SHORT', T + 1000)] });
    const second = rowFor('EURUSD');
    fireEvent.click(within(second).getByRole('radio', { name: 'LOSS' }));
    fireEvent.change(within(second).getByLabelText('P&L % of account'), { target: { value: '-1' } });
    fireEvent.click(within(second).getByRole('button', { name: 'Record' }));
    await waitFor(() => expect(within(screen.getByLabelText('Signals waiting for a result')).getAllByRole('listitem')).toHaveLength(1));
    expect(within(screen.getByLabelText('Signals waiting for a result')).getByText('GBPUSD')).toBeTruthy();
  });

  it('shows the server warning when a result was recorded without P&L', async () => {
    const request = fakeRequest({ onPost: (b) => ({ ok: true, outcome: { ...b, closedAt: '2026-12-06T10:00:00' }, warning: 'pnlPct not supplied: the daily and weekly loss limits were not updated' }) });
    await mount({ request });
    choose('BE');
    record();
    expect(await screen.findByRole('status')).toHaveProperty('textContent', 'pnlPct not supplied: the daily and weekly loss limits were not updated');
  });

  it('says a repeat was not counted twice', async () => {
    const request = fakeRequest({ onPost: (b) => ({ ok: true, duplicate: true, outcome: { ...b, closedAt: '2026-12-06T10:00:00' } }) });
    await mount({ request });
    choose('WIN');
    type('P&L % of account', '1');
    record();
    expect(await screen.findByRole('status')).toHaveProperty('textContent', 'That result was already recorded; it was not counted twice.');
  });

  it('blocks a second click while saving, so one tap cannot send two reports', async () => {
    let release;
    const request = fakeRequest({ onPost: (b) => new Promise((res) => { release = () => res({ ok: true, outcome: { ...b, closedAt: '2026-12-06T10:00:00' } }); }) });
    await mount({ request });
    choose('WIN');
    type('P&L % of account', '1');
    record();
    const button = await screen.findByRole('button', { name: 'Saving…' });
    expect(button.disabled).toBe(true);
    expect(screen.getByLabelText('P&L % of account').disabled).toBe(true);
    fireEvent.click(button);
    fireEvent.click(button);
    expect(posts(request)).toHaveLength(1);
    release();
    await screen.findByText(/1 recorded/);
  });
});

describe('when saving fails, nothing looks recorded', () => {
  async function failWith(onPost) {
    const request = fakeRequest({ onPost });
    await mount({ request });
    choose('LOSS');
    type('P&L % of account', '-1');
    record();
    return request;
  }

  it('keeps the row and the typed values, and says why (rejected values)', async () => {
    await failWith(() => { throw httpError(422, 'pnlPct is positive (1) but the outcome is LOSS'); });
    expect(await screen.findByText(/The server rejected these values: pnlPct is positive/)).toBeTruthy();
    expect(screen.getByLabelText('P&L % of account').value).toBe('-1');
    expect(screen.getByRole('button', { name: 'Record' }).disabled).toBe(false);
    expect(screen.queryByLabelText('Recorded results')).toBeNull();
  });

  it('treats ok:false from the server as a failure (HTTP 200, nothing stored)', async () => {
    await failWith(() => ({ ok: false, outcome: null }));
    expect(await screen.findByText(/could not store the outcome\. Nothing was recorded/)).toBeTruthy();
    expect(screen.queryByLabelText('Recorded results')).toBeNull();
  });

  it('a timeout says a retry is safe', async () => {
    await failWith(() => { throw new Error('The operation was aborted'); });
    expect(await screen.findByText(/safe to try again/)).toBeTruthy();
  });

  it('persistence off is explained', async () => {
    await failWith(() => { throw httpError(503); });
    expect(await screen.findByText(/persistence turned off/)).toBeTruthy();
  });

  it('a conflict shows the stored result and reloads so the list is right', async () => {
    const request = fakeRequest({ onPost: () => { throw httpError(409, 'outcome for s1 is already recorded as WIN'); } });
    await mount({ request });
    request.mockClear();
    choose('LOSS');
    type('P&L % of account', '-1');
    record();
    expect(await screen.findByText(/already recorded as WIN\. Recorded results cannot be changed/)).toBeTruthy();
    await waitFor(() => expect(request).toHaveBeenCalledWith('/api/outcomes?limit=200'));
  });

  it('lets the person fix the value and try again', async () => {
    let calls = 0;
    const request = await failWith((b) => {
      calls += 1;
      if (calls === 1) throw httpError(422, 'bad');
      return { ok: true, outcome: { ...b, closedAt: '2026-12-06T10:00:00' } };
    });
    await screen.findByText(/The server rejected/);
    record();
    await screen.findByText(/1 recorded · 0W 1L/);
    expect(posts(request)).toHaveLength(2);
  });
});

describe('accessibility', () => {
  it('result buttons form a labelled radio group with one selection', async () => {
    await mount();
    const group = screen.getByRole('radiogroup', { name: /EURUSD LONG/ });
    expect(within(group).getAllByRole('radio').map((r) => r.getAttribute('aria-checked'))).toEqual(['false', 'false', 'false']);
    choose('LOSS');
    expect(within(group).getAllByRole('radio').map((r) => r.getAttribute('aria-checked'))).toEqual(['false', 'true', 'false']);
    choose('WIN');
    expect(within(group).getAllByRole('radio').map((r) => r.getAttribute('aria-checked'))).toEqual(['true', 'false', 'false']);
  });
});
