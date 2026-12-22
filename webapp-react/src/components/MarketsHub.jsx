import React, { useState } from 'react';
import MarketsTab from './MarketsTab.jsx';
import { Regime, RiskDeskPanel } from './IntelTab.jsx';
import './scanner.css';
import './intel.css';

const VIEWS = [['map', 'Map'], ['regime', 'Regime'], ['risk', 'Risk desk']];

/** Markets tab: how markets relate (map), what regime they are in (sessions, risk appetite, strength,
 *  volatility) and what a position should cost you (risk desk). One tab, one switch, phone to desktop. */
export default function MarketsHub({ fetcher, labelOf = (s) => s, now }) {
  const [view, setView] = useState('map');
  return (
    <div className="mh">
      <div className="in mh-nav">
        <div className="sc-views mh-views" role="tablist" aria-label="Markets views">
          {VIEWS.map(([k, l]) => <button key={k} type="button" role="tab" aria-selected={view === k} className={view === k ? 'on' : ''} onClick={() => setView(k)}>{l}</button>)}
        </div>
      </div>
      {view === 'map' && <MarketsTab fetcher={fetcher} labelOf={labelOf} />}
      {view === 'regime' && <Regime fetcher={fetcher} labelOf={labelOf} now={now} />}
      {view === 'risk' && <RiskDeskPanel fetcher={fetcher} labelOf={labelOf} />}
    </div>
  );
}
