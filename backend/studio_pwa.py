"""Home-screen metadata and one-way retirement of the old offline worker."""
from pathlib import Path

from flask import Response, abort, request, send_file


_ASSETS = Path(__file__).resolve().parents[1] / 'frontend' / 'pwa'
_ICONS = {'hub-180.png', 'hub-192.png', 'hub-512.png'}


def register(app):
    worker = (_ASSETS / 'sw.js').read_bytes()

    @app.get('/sw.js')
    def studio_worker():
        # Existing installations check this URL for updates. New clients do
        # not register a worker; a 404 here would strand the old one.
        return Response(worker, mimetype='text/javascript', headers={
            'Cache-Control': 'no-store', 'Service-Worker-Allowed': '/',
            'Content-Security-Policy': "default-src 'none'; script-src 'self'",
            'X-Content-Type-Options': 'nosniff',
        })

    @app.get('/static/pwa/<name>')
    def studio_asset(name):
        if name not in _ICONS and name != 'manifest.webmanifest':
            abort(404)
        mime = 'image/png' if name in _ICONS else 'application/manifest+json'
        response = send_file(_ASSETS / name, mimetype=mime)
        response.headers['Cache-Control'] = 'public, max-age=0, must-revalidate'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response

    @app.after_request
    def studio_no_store(response):
        if request.path.startswith('/api/') or response.mimetype == 'text/html':
            if not response.cache_control.no_store:
                response.headers['Cache-Control'] = 'private, no-store'
        return response
