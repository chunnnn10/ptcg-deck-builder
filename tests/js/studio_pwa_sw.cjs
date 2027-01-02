'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {runInNewContext} = require('node:vm');
const source = require('node:fs').readFileSync('frontend/pwa/sw.js','utf8');

function retirement(deny = false) {
    const events = {}, log = [];
    runInNewContext(source, {
        self: {
            addEventListener: (event, fn) => events[event] = fn,
            skipWaiting: async () => log.push('skip'),
            registration: {unregister: async () => log.push('unregister')}
        },
        caches: {
            keys: async () => {
                if (deny) throw Error('storage disabled');
                return ['ptcg-hub:studio-kit:v1', 'other', 'ptcg-hub:studio-kit2:v3', 'ptcg-hub:studio-kit:v2'];
            },
            delete: async key => log.push(key)
        }
    });
    assert.deepEqual(Object.keys(events), ['install','activate']);
    return {log, emit: key => events[key]({waitUntil: pending => pending})};
}
test('retirement deletes only matching shell caches without fetching or navigating', async () => {
    const {log, emit} = retirement();
    await emit('install'); await emit('activate');
    assert.deepEqual(log,['skip','ptcg-hub:studio-kit:v1','ptcg-hub:studio-kit:v2','unregister']);
});
test('cache access denial cannot prevent deregistration', async () => {
    const {log, emit} = retirement(true);
    await assert.rejects(emit('activate'),/storage disabled/);
    assert.deepEqual(log,['unregister']);
});
