// PCTG Web icon paths, as SVG primitives (no markup parser).
const paths = {
    sound: [["path", {"d": "M3 9h4l5-4v14l-5-4H3z", "fill": "currentColor"}], ["path", {"d": "M16 8q4 4 0 8m3-11q7 7 0 14"}]],
    mute: [["path", {"d": "M3 9h4l5-4v14l-5-4H3z", "fill": "currentColor"}], ["path", {"d": "m16 9 6 6m0-6-6 6"}]],
    gear: [["path", {"d": "M9.4 2h5.2l.8 3 1.6.9 3-.6 2.4 4.4-2.2 2.2v1.2l2.1 2-2.5 4.3-3-.7-1.6 1-.6 2.3H9.4l-.8-2.5-1.7-1-2.9.7-2.4-4.4L4 12.7v-1.5L1.7 9l2.5-4.1 3.1.7 1.5-.9ZM12 7.7a4.3 4.3 0 1 0 0 8.6 4.3 4.3 0 1 0 0-8.6", "fill-rule": "evenodd", "fill": "currentColor", "stroke-width": ".8"}]],
    full: [["path", {"d": "M3 9V4h6m6 0h6v5m0 6v5h-6m-6 0H3v-5", "stroke-width": "2.4"}]],
    shrink: [["path", {"d": "M9 3v6H3m12-6v6h6M3 15h6v6m6 0v-6h6", "stroke-width": "2.4"}]],
    clock: [["circle", {"cx": "12", "cy": "12", "r": "9.2"}], ["path", {"d": "M12 6.5V12l4 2.5"}]],
    hand: [["path", {"d": "M4 20 1.5 8l3-1M7 19 6 5l4-.5M10 18.5 13 3l9.5 2-3 15.5Z"}]],
    deck: [["path", {"d": "M2 7.5 12 2l10 5.5L12 13z", "fill": "currentColor"}], ["path", {"d": "m2 12 10 5.5L22 12M2 16.5 12 22l10-5.5"}]],
    discard: [["path", {"d": "m2 11 4 1m16-1-5 1M2 11v9h20v-9M6 6l8-4 5 9-7 4Z"}]],
    lost: [["circle", {"cx": "12", "cy": "12", "r": "9"}], ["path", {"d": "M8 12a4 4 0 1 0 8 0 4 4 0 0 0-8 0m-3.5 0H8m8 0h3.5"}]],
    trophy: [["path", {"d": "M6 3h12l-1 7q-1 5-5 6-4-1-5-6Z", "fill": "currentColor"}], ["path", {"d": "M6 5H2q0 7 6 7m10-7h4q0 7-6 7m-4 3v6m-5 0h10m-8-2h6"}]],
    pokeball: [["circle", {"cx": "12", "cy": "12", "r": "9.5"}], ["path", {"d": "M2.5 12h6.3m6.4 0h6.3"}], ["circle", {"cx": "12", "cy": "12", "r": "3.2"}]],
    log: [["path", {"d": "M17 4h2a1 1 0 0 1 1 1v16H4V5a1 1 0 0 1 1-1h2m2-2h6v4H9zM8 11h8m-8 5h6"}]],
    smile: [["path", {"d": "M21 11.5a9 9 0 0 1-9 9 11 11 0 0 1-4-.8l-5 1.6L4.4 17A9.5 9.5 0 1 1 21 11.5Z"}], ["path", {"d": "M8 13q3.8 4 8 0m-7-4h.1m5.8 0h.1", "stroke-width": "2.4"}]],
    next: [["path", {"fill": "currentColor", "stroke": "none", "d": "M4 4 14 12 4 20V14.5L7.5 12 4 9.5ZM12 4 22 12 12 20V14.5L15.5 12 12 9.5Z"}]],
    close: [["path", {"d": "M5 5l14 14M19 5 5 19", "stroke-width": "2.6"}]],
    swap: [["path", {"d": "m16 3 5 5H4m4 13-5-5h17", "stroke-width": "2.4"}]],
    reset: [["path", {"d": "M4 11a8 8 0 1 1 2 7M4 4v7h7"}]],
    arrow: [["path", {"d": "M3 12h17m-7-7 7 7-7 7"}]],
    chevL: [["path", {"d": "m15 5-7 7 7 7", "stroke-width": "2.6"}]],
    chevR: [["path", {"d": "m9 5 7 7-7 7", "stroke-width": "2.6"}]],
    check: [["path", {"d": "m4 12 5.5 5.5L20 6.5", "stroke-width": "2.6"}]],
    plus: [["path", {"d": "M12 5v14M5 12h14", "stroke-width": "2.4"}]],
    field: [["path", {"d": "M3 20 11 5l4 6.5 2-3L21 20H3Z"}]],
    eye: [["path", {"d": "M2 12s3.8-6.5 10-6.5S22 12 22 12s-3.8 6.5-10 6.5S2 12 2 12Z"}], ["circle", {"cx": "12", "cy": "12", "r": "3"}]],
    eyeOff: [["path", {"d": "M3 3l18 18M10.6 10.7a3 3 0 0 0 4 4M9.9 5.2A10.7 10.7 0 0 1 12 5.5c6.2 0 10 6.5 10 6.5a18 18 0 0 1-3.4 4.1M6.5 6.8A18 18 0 0 0 2 12s3.8 6.5 10 6.5a10 10 0 0 0 3.7-.7"}]],
    spark: [["path", {"fill": "currentColor", "stroke": "none", "d": "M12 2 14.4 9.6 22 12 14.4 14.4 12 22 9.6 14.4 2 12 9.6 9.6Z"}]],
    copy: [["rect", {"x": "9", "y": "9", "width": "11", "height": "11", "rx": "2"}], ["path", {"d": "M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"}]],
    flag: [["path", {"d": "M5 21V4m0 0h11l-2.5 4.5L16 13H5"}]],
    coin: [["circle", {"cx": "12", "cy": "12", "r": "9"}], ["path", {"d": "M12 7v10m-3-7h6"}]],
};

export function icon(name) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    const attrs = { viewBox: '0 0 24 24', class: 'ico', fill: 'none', stroke: 'currentColor',
        'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round', 'aria-hidden': true };
    for (const [k, v] of Object.entries(attrs)) svg.setAttribute(k, v);
    for (const [tag, attributes] of paths[name] || paths.spark) {
        const node = document.createElementNS(ns, tag);
        for (const [k, v] of Object.entries(attributes)) node.setAttribute(k, v);
        svg.append(node);
    }
    return svg;
}
