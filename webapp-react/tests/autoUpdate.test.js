import { describe, expect, it, vi } from 'vitest';
import { startAutoUpdate } from '../src/autoUpdate';

const run = async (served, typing = false) => {
  let onChange;
  const doc = {
    scripts: [{ src: 'https://a.test/assets/index-old.js' }],
    visibilityState: 'visible',
    activeElement: { matches: () => typing },
    addEventListener: (name, fn) => { if (name === 'visibilitychange') onChange = fn; },
    removeEventListener: () => {},
  };
  const reload = vi.fn();
  const store = { getItem: () => null, setItem: () => {} };
  const stop = startAutoUpdate({ doc, reload, store, fetcher: async () => ({ ok: true, text: async () => `<script src="/assets/${served}"></script>` }) });
  await onChange();
  stop();
  return reload;
};

describe('auto update', () => {
  it('reloads when the app is reopened after a new deploy', async () => {
    expect(await run('index-new.js')).toHaveBeenCalledOnce();
  });
  it('leaves the app alone when nothing changed or someone is typing', async () => {
    expect(await run('index-old.js')).not.toHaveBeenCalled();
    expect(await run('index-new.js', true)).not.toHaveBeenCalled();
  });
});
