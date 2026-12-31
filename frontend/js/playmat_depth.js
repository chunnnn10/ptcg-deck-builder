/* Delegated, visual-only pointer tracking. The battle client can replace any face. */
(() => {
    'use strict';

    const surface = ':is(.poke-card-frame, .hand-item, .inspector-art-wrap) > .ptcg-card';
    const motion = matchMedia('(any-hover: hover) and (any-pointer: fine) and (prefers-reduced-motion: no-preference)');
    let face = null;
    let frame = 0;
    let x, y;

    function reset() {
        if (frame) cancelAnimationFrame(frame);
        frame = 0;
        if (!face) return;
        face.removeAttribute('data-depth-tracking');
        face.style.removeProperty('--depth-x');
        face.style.removeProperty('--depth-y');
        face = null;
    }

    const axis = (offset, size) => Math.max(-1, Math.min(1, 2 * offset / size - 1)).toFixed(3);

    function paint() {
        frame = 0;
        if (!face.isConnected || !face.matches(surface) || document.body.classList.contains('is-dragging')) {
            return reset();
        }
        // Measure the visible face, not the button (which can also contain a caption).
        const { left, top, width, height } = face.getBoundingClientRect();
        if (!width || !height) return reset();
        face.style.setProperty('--depth-x', axis(x - left, width));
        face.style.setProperty('--depth-y', axis(y - top, height));
        face.toggleAttribute('data-depth-tracking', true);
    }

    function follow(event) {
        if (!motion.matches || event.pointerType !== 'mouse' || event.buttons) return reset();
        const next = event.target.closest(surface);
        if (next !== face) reset();
        if (!next) return;
        face = next;
        x = event.clientX;
        y = event.clientY;
        if (!frame) frame = requestAnimationFrame(paint);
    }

    const passive = { passive: true };
    document.addEventListener('pointerover', follow, passive);
    document.addEventListener('pointermove', follow, passive);
    document.addEventListener('pointerout', event => {
        if (face && !face.contains(event.relatedTarget)) reset();
    }, passive);
    document.addEventListener('pointerdown', reset, passive);
    document.addEventListener('pointercancel', reset, passive);
    document.addEventListener('visibilitychange', reset);
    window.addEventListener('blur', reset);
    motion.addEventListener('change', reset);
})();
