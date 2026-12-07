const assert = require('node:assert/strict');

const { SuspendPolicy } = require('../web/js/suspend-policy.js');

const d = (o) => SuspendPolicy.decide({ hidden: false, suspended: false, active: false, busy: false, ...o });

// Active tasks' tabs are never touched.
assert.equal(d({}), null);
assert.equal(d({ active: true }), null);

// Parked task's tab off screen: ask to suspend; on screen: leave it running.
assert.equal(d({ hidden: true }), 'suspend');
assert.equal(d({ hidden: true, active: true }), null);

// Suspended: stays while parked and off screen; wakes when the task comes back or it is opened.
assert.equal(d({ hidden: true, suspended: true }), null);
assert.equal(d({ hidden: false, suspended: true }), 'wake');
assert.equal(d({ hidden: true, suspended: true, active: true }), 'wake');

// A call in flight: nothing.
assert.equal(d({ hidden: true, busy: true }), null);
assert.equal(d({ suspended: true, busy: true }), null);

// savedTabWaiting reads the same link keys App.linkOf uses.
const workItems = {
    items: [
        { id: 'wi_park', workflow_state: 'waiting' },
        { id: 'wi_live', workflow_state: 'active' },
        { id: 'wi_done', workflow_state: 'waiting', done: true },
    ],
    session_links: {
        'claude-parked': { wi_id: 'wi_park' },
        'key-parked': { wi_id: 'wi_park' },
        'claude-live': { wi_id: 'wi_live' },
        'claude-done': { wi_id: 'wi_done' },
    },
};
assert.equal(SuspendPolicy.savedTabWaiting({ claude_session_id: 'claude-parked' }, workItems), true);
assert.equal(SuspendPolicy.savedTabWaiting({ claude_session_id: 'x', session_key: 'key-parked' }, workItems), true);
assert.equal(SuspendPolicy.savedTabWaiting({ claude_session_id: 'claude-live' }, workItems), false);
assert.equal(SuspendPolicy.savedTabWaiting({ claude_session_id: 'claude-done' }, workItems), false);
assert.equal(SuspendPolicy.savedTabWaiting({ claude_session_id: 'unlinked' }, workItems), false);
assert.equal(SuspendPolicy.savedTabWaiting({ claude_session_id: 'claude-parked' }, null), false);

console.log('suspend-policy tests passed');
