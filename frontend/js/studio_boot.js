// Avoid a flash of the default skin before Vue mounts. Whitelist only device
// appearance options; no identity, ruleset or deck information is read here.
(() => {
    try {
        const stored = JSON.parse(localStorage.getItem('ptcg.studio.appearance') || '{}');
        const root = document.documentElement.dataset;
        if (stored.palette === 'blue') root.palette = 'blue';
        if (stored.density === 'compact') root.density = 'compact';
        if (stored.motion === 'reduced') root.motion = 'reduced';
    } catch { /* private browsing or malformed preference: use the defaults */ }
})();
