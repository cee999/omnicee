import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

// A removed tab once left a comment open and silently commented out ~300 lines of App.jsx, including the
// Signals tab and the install helpers. The build passed; the app crashed on start. These guard against that.
const src = readFileSync(resolve(process.cwd(), 'src/App.jsx'), 'utf8');

describe('App.jsx integrity', () => {
  it('has no block comment large enough to be hiding code', () => {
    const big = [...src.matchAll(/\/\*[\s\S]*?\*\//g)].filter((m) => m[0].split('\n').length > 40);
    expect(big.map((m) => m[0].slice(0, 60))).toEqual([]);
  });
  it('declares every helper it calls at top level', () => {
    for (const name of ['isStandalonePwa', 'SignalsTab', 'InstallBanner', 'LoginGate', 'TopBar', 'NavBar']) {
      expect(src, name).toMatch(new RegExp(`^(?:export )?function ${name}\\(`, 'm'));
    }
  });
  it('lists only tabs that are rendered', () => {
    const keys = [...src.matchAll(/\{ key: '([A-Z]+)', label:/g)].map((m) => m[1]);
    for (const k of keys) expect(src, k).toContain(`activeTab === '${k}'`);
    expect(keys).not.toContain('OPPS');
  });
});
